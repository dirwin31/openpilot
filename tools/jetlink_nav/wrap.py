#!/usr/bin/env python3
"""Wrap a navigation-aware driving model so that a stock Jetlink server can run it.

Jetlink sizes a frame from the graph's new_img input and passes its bytes through. The wrapped graph takes a taller
new_img, whose bytes are the camera frame followed by the route map and the next maneuver, and splits them itself.
The layout is openpilot/starpilot/models/jetlink_nav_frame.py's. The model's own weights are not touched, and what it returns is the same.
"""
import argparse
import base64
import copy
import hashlib
import json
import mmap
import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from openpilot.starpilot.models import jetlink_nav_frame as layout

PREFIX = "jetlink_nav/"
INPUTS = {
  "new_img": (TensorProto.UINT8, layout.CAMERA_SHAPE),
  "nav_map": (TensorProto.FLOAT, (1, 1, layout.MAP_SIZE, layout.MAP_SIZE)),
  "navigation": (TensorProto.FLOAT, (1, layout.COMMANDS + 1)),
  "desire": (TensorProto.FLOAT, (layout.DESIRES,)),
}


def signature(value):
  tensor = value.type.tensor_type
  return tensor.elem_type, tuple(d.dim_value for d in tensor.shape.dim)


def prelude():
  """The nodes and constants that take new_img and desire apart, making the inputs the model was exported with."""
  nodes, constants = [], []

  def const(name, value, dtype):
    constants.append(numpy_helper.from_array(np.asarray(value, dtype=dtype), PREFIX + name))
    return PREFIX + name

  def node(op, inputs, output, **attributes):
    nodes.append(helper.make_node(op, inputs, [output], name=PREFIX + "node_" + output.removeprefix(PREFIX), **attributes))
    return output

  axis = const("axis", [0], np.int64)

  def cut(name, start, stop):
    return node("Slice", [flat, const(name + "_start", [start], np.int64), const(name + "_stop", [stop], np.int64), axis], PREFIX + name + "_bytes")

  def floats(name, start, stop):
    # by way of float16: Jetlink takes the image bytes only to one, and drops that cast when it feeds them as float16
    half = node("Cast", [cut(name, start, stop)], PREFIX + name + "_half", to=TensorProto.FLOAT16)
    return node("Cast", [half], PREFIX + name + "_float", to=TensorProto.FLOAT)

  flat = node("Reshape", ["new_img", const("flat_shape", [-1], np.int64)], PREFIX + "flat")
  node("Reshape", [cut("camera", 0, layout.CAMERA_BYTES), const("camera_shape", layout.CAMERA_SHAPE, np.int64)], PREFIX + "new_img")
  node("Reshape", [floats("map", layout.MAP_AT, layout.COMMAND_AT), const("map_shape", INPUTS["nav_map"][1], np.int64)], PREFIX + "nav_map")

  commands = floats("commands", layout.COMMAND_AT, layout.DISTANCE_AT)
  # weighted before they are summed: every step fits a float16, which a host may run the graph in
  weighted = node("Mul", [floats("distance", layout.DISTANCE_AT, layout.VALID_AT), const("distance_weights", layout.DISTANCE_WEIGHTS, np.float32)],
                  PREFIX + "distance_parts")
  distance = node("ReduceSum", [weighted, axis], PREFIX + "distance", keepdims=1)
  node("Reshape", [node("Concat", [commands, distance], PREFIX + "vector", axis=0), const("vector_shape", INPUTS["navigation"][1], np.int64)],
       PREFIX + "navigation")

  # with a map the model turns by the map: the turn and keep desires are not given to it as well
  turns = np.zeros(layout.DESIRES, dtype=np.float32)
  turns[list(layout.TURN_DESIRES)] = 1
  # In float16 where it leaves the vision half, for the same older servers as halve_pushes
  valid = node("Cast", [cut("valid", layout.VALID_AT, layout.END)], PREFIX + "valid_half", to=TensorProto.FLOAT16)
  masked = node("Mul", [valid, const("turn_desires", turns, np.float16)], PREFIX + "masked")
  kept = node("Sub", [const("one", [1], np.float16), masked], PREFIX + "kept")
  given = node("Mul", [node("Cast", ["desire"], PREFIX + "desire_half", to=TensorProto.FLOAT16), kept], PREFIX + "desire_kept")
  node("Cast", [given], PREFIX + "desire", to=TensorProto.FLOAT)
  return nodes, constants


def halve_pushes(graph):
  """Push what a queue remembers of the model's own outputs as the float16 it was made in, not the float32 it is returned
  in. Returns how many.

  For Jetlink servers without its commit 8595482 (v0.12.1 and older). Where they run the policy on the Neural Engine (the
  Mac and iPhone apps' Automatic) they read all that crosses to the policy as float16, but the vision half writes these as
  float32: the queues fill with noise, and nothing says so. A server with the fix gives the same answers with or without
  this. It has to stay while the older ones are in use: a server does not tell the comma its version."""
  makers = {name: node for node in graph.node for name in node.output}
  types = {value.name: value.type.tensor_type.elem_type for value in (*graph.value_info, *graph.input, *graph.output)}
  outputs = {value.name for value in graph.output}

  def returned(name):
    while name not in outputs:
      maker = makers.get(name)
      if maker is None or maker.op_type not in ("Slice", "Unsqueeze", "Squeeze", "Reshape", "Cast", "Contiguous"):
        return False
      name = maker.input[0]
    return not name.startswith("next_state_")

  done, nodes = 0, []
  for node in graph.node:
    name = node.output[0]
    if not (name in outputs and name.startswith("next_state_") and types[name] == TensorProto.FLOAT and any(map(returned, node.input))):
      nodes.append(node)
      continue
    if node.op_type != "Concat":
      raise ValueError(f"{name} is made by a {node.op_type}, not a Concat")
    halves = []
    for source in node.input:
      halves.append(f"{PREFIX}{source}_half")
      nodes.append(helper.make_node("Cast", [source], [halves[-1]], name=f"{PREFIX}node_{source}_half", to=TensorProto.FLOAT16))
      shape = next((value.type.tensor_type.shape for value in graph.value_info if value.name == source), None)
      if shape is None:
        raise ValueError(f"the model does not say what shape {source} is")
      graph.value_info.append(helper.make_tensor_value_info(halves[-1], TensorProto.FLOAT16, [d.dim_value for d in shape.dim]))
    whole = helper.make_node("Concat", halves, [f"{PREFIX}{name}_half"], name=f"{PREFIX}node_{name}_half", axis=helper.get_node_attr_value(node, "axis"))
    nodes += [whole, helper.make_node("Cast", list(whole.output), [name], name=node.name, to=TensorProto.FLOAT)]
    shape = next(value.type.tensor_type.shape for value in graph.output if value.name == name)
    graph.value_info.append(helper.make_tensor_value_info(whole.output[0], TensorProto.FLOAT16, [d.dim_value for d in shape.dim]))
    done += 1
  nodes = [copy.deepcopy(node) for node in nodes]
  del graph.node[:]
  graph.node.extend(nodes)
  return done


def wrap(model):
  graph = model.graph
  inputs = {value.name: value for value in graph.input}
  for name, expected in INPUTS.items():
    if name not in inputs or signature(inputs[name]) != expected:
      raise ValueError(f"{name} is {signature(inputs[name]) if name in inputs else 'missing'}, not {expected}")
  if any(name.startswith(PREFIX) for node in graph.node for name in node.output):
    raise ValueError("the model is already wrapped")
  if {value.name for value in graph.output} & set(INPUTS):
    raise ValueError("the model returns one of its inputs")

  if not halve_pushes(graph):
    raise ValueError("the model keeps no queue of its own outputs")
  for node in graph.node:
    for i, name in enumerate(node.input):
      if name in INPUTS:
        node.input[i] = PREFIX + name
  nodes, constants = prelude()
  original = list(graph.node)
  del graph.node[:]
  graph.node.extend(nodes + original)
  graph.initializer.extend(constants)
  # Jetlink cuts a model in two only where the file says what crosses
  graph.value_info.extend(onnx.shape_inference.infer_shapes(prelude_model(), strict_mode=True).graph.value_info)
  graph.value_info.extend(helper.make_tensor_value_info(PREFIX + name, *kind) for name, kind in INPUTS.items())

  kept = [value for value in graph.input if value.name not in ("nav_map", "navigation")]
  frame = helper.make_tensor_value_info("new_img", TensorProto.UINT8, layout.FRAME_SHAPE)
  kept = [frame if value.name == "new_img" else value for value in kept]
  del graph.input[:]
  graph.input.extend(kept)
  return model


def varint(data, at):
  value = shift = 0
  while True:
    byte = data[at]
    value |= (byte & 0x7F) << shift
    at, shift = at + 1, shift + 7
    if byte < 0x80:
      return value, at


def fields(data, at, end):
  """(number, where the field starts, where its payload starts, where it ends) of each field of a message."""
  while at < end:
    start = at
    key, at = varint(data, at)
    if key & 7 == 0:
      body, (_, at) = at, varint(data, at)
    elif key & 7 == 2:
      length, body = varint(data, at)
      at = body + length
    else:
      raise ValueError(f"unexpected wire type {key & 7}")
    yield key >> 3, start, body, at


def pieces(data):
  """The file cut at every field of the model and, inside the graph, of the graph."""
  for number, start, body, end in fields(data, 0, len(data)):
    if number != 7:
      yield start, end
      continue
    yield start, body
    yield from ((a, b) for _, a, _, b in fields(data, body, end))


def recipe(source, output):
  """How to make `output` going once through `source`: [offset, length] to copy, or base64 of what `source` lacks."""
  where = {}
  for start, end in pieces(source):
    where.setdefault(hashlib.sha256(source[start:end]).digest(), []).append(start)
  parts, reached = [], 0
  for start, end in pieces(output):
    length = end - start
    found = [at for at in where.get(hashlib.sha256(output[start:end]).digest(), ()) if at >= reached]
    if not found:
      if parts and isinstance(parts[-1], bytes):
        parts[-1] += bytes(output[start:end])
      else:
        parts.append(bytes(output[start:end]))
      continue
    if parts and isinstance(parts[-1], list) and sum(parts[-1]) == found[0]:
      parts[-1][1] += length
    else:
      parts.append([found[0], length])
    reached = found[0] + length
  return [base64.b64encode(part).decode() if isinstance(part, bytes) else part for part in parts]


def main():
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("source", type=Path)
  parser.add_argument("output", type=Path)
  parser.add_argument("--build", type=Path, help="write what the comma makes the model from: openpilot/starpilot/models/jetlink_nav_builds/<id>.json")
  parser.add_argument("--url", help="where the source is published, for --build")
  parser.add_argument("--name", help="the model's name, for --build")
  parser.add_argument("--released", help="the model's date, for --build")
  args = parser.parse_args()
  if args.build and not (args.url and args.name and args.released):
    parser.error("--build needs --url, --name and --released")
  model = wrap(onnx.load(args.source))
  onnx.checker.check_model(prelude_model())
  onnx.save(model, args.output)
  with args.output.open("rb") as f:
    sha256, size = hashlib.file_digest(f, "sha256").hexdigest(), args.output.stat().st_size
  print(sha256, size)
  if args.build:
    with args.source.open("rb") as a, args.output.open("rb") as b:
      with mmap.mmap(a.fileno(), 0, access=mmap.ACCESS_READ) as source, mmap.mmap(b.fileno(), 0, access=mmap.ACCESS_READ) as output:
        parts = recipe(source, output)
    args.build.parent.mkdir(parents=True, exist_ok=True)
    args.build.write_text(json.dumps({"name": args.name, "released": args.released, "source_url": args.url,
                                      "sha256": sha256, "size": size, "parts": parts}, indent=1) + "\n")


def prelude_model():
  """The prelude alone, returning what the model would be given."""
  nodes, constants = prelude()
  inputs = [helper.make_tensor_value_info("new_img", TensorProto.UINT8, layout.FRAME_SHAPE),
            helper.make_tensor_value_info("desire", *INPUTS["desire"])]
  outputs = [helper.make_tensor_value_info(PREFIX + name, *kind) for name, kind in INPUTS.items()]
  return helper.make_model(helper.make_graph(nodes, "prelude", inputs, outputs, constants), opset_imports=[helper.make_opsetid("", 20)], ir_version=10)


if __name__ == "__main__":
  main()
