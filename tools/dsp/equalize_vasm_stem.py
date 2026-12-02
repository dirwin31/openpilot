"""Group the first two V-ASM convolutions by calibrated channel magnitude before SNPE quantization."""

import argparse
from pathlib import Path

import numpy as np
import onnx
import onnxruntime as ort
from onnx import helper, numpy_helper


def group_channels(graph, stage, factors):
  prefix = f"/model.{stage}"
  nodes = {n.name: n for n in graph.node}
  conv = nodes[prefix + "/conv/Conv"]
  sigmoid = nodes[prefix + "/act/Sigmoid"]
  activation = nodes[prefix + "/act/Mul"]
  consumer, = [n for n in graph.node if activation.output[0] in n.input]
  if consumer.op_type != "Conv" or consumer.input[0] != activation.output[0]:
    raise ValueError(f"Expected one convolution after {prefix}")
  tensors = {t.name: t for t in graph.initializer}
  weights, bias = (numpy_helper.to_array(tensors[k]) for k in conv.input[1:])
  downstream = tensors[consumer.input[1]]
  downstream_weights = numpy_helper.to_array(downstream)
  replacements, outputs, order = [], [], []
  for factor in np.unique(factors):
    indices = np.flatnonzero(factors == factor)
    order.extend(indices)
    name = f"stem{stage}_group{int(factor)}"
    parameters = ((name + "_w", weights[indices]), (name + "_b", bias[indices]),
                  (name + "_scale", np.array([1 / factor], dtype=np.float32)))
    for key, value in parameters:
      graph.initializer.append(numpy_helper.from_array(value, key))
    branch = onnx.NodeProto()
    branch.CopyFrom(conv)
    branch.name = name + "_conv"
    branch.input[1:] = [name + "_w", name + "_b"]
    branch.output[0] = branch.name
    replacements.extend([
      branch,
      helper.make_node("Sigmoid", [branch.name], [name + "_sig"], name=name + "_sig"),
      helper.make_node("Mul", [branch.name, name + "_sig"], [name + "_act"], name=name + "_act"),
      helper.make_node("Mul", [name + "_act", name + "_scale"], [name + "_scaled"], name=name + "_scaled"),
    ])
    outputs.append(name + "_scaled")
  replacements.append(helper.make_node("Concat", outputs, list(activation.output), axis=1, name=activation.name))
  # Undo the grouping permutation and attenuation in the next convolution.
  compensated = downstream_weights[:, order] * factors[order][None, :, None, None]
  downstream.CopyFrom(numpy_helper.from_array(compensated.astype(np.float32), downstream.name))
  original = list(graph.node)
  del graph.node[:]
  for n in original:
    if n.name == conv.name:
      graph.node.extend(replacements)
    elif n.name not in (activation.name, sigmoid.name):
      graph.node.append(n)


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("prepared", type=Path)
  parser.add_argument("calibration_list", type=Path)
  parser.add_argument("output", type=Path)
  args = parser.parse_args()
  samples = args.calibration_list.read_text().splitlines()[::7]
  if not samples:
    parser.error("Calibration list is empty")
  model = onnx.shape_inference.infer_shapes(onnx.load(args.prepared))
  names = [f"/model.{stage}/act/Mul_output_0" for stage in range(2)]
  shapes = {v.name: v for v in model.graph.value_info}
  instrumented = onnx.ModelProto()
  instrumented.CopyFrom(model)
  instrumented.graph.output.extend([shapes[k] for k in names])
  options = ort.SessionOptions()
  options.intra_op_num_threads = 3
  reference = ort.InferenceSession(instrumented.SerializeToString(), options, providers=["CPUExecutionProvider"])
  peaks = [[], []]
  for filename in samples:
    raw = np.fromfile(args.calibration_list.parent / filename, dtype="<f4")
    image = raw.reshape(1, 352, 352, 3).transpose(0, 3, 1, 2)
    for buffer, activation in zip(peaks, reference.run(names, {"images": image}), strict=True):
      buffer.append(np.quantile(np.abs(activation[0]), 0.999, axis=(1, 2)))
  for stage, buffer in enumerate(peaks):
    factors = np.exp2(np.rint(np.log2(np.maximum(1, np.max(buffer, axis=0)))))
    group_channels(model.graph, stage, factors)
  del model.graph.value_info[:]
  model = onnx.shape_inference.infer_shapes(model)
  onnx.checker.check_model(model)
  candidate = ort.InferenceSession(model.SerializeToString(), options, providers=["CPUExecutionProvider"])
  for filename in samples[::5]:
    image = np.fromfile(args.calibration_list.parent / filename, dtype="<f4").reshape(1, 352, 352, 3).transpose(0, 3, 1, 2)
    actual = candidate.run(["output0"], {"images": image})[0]
    expected = reference.run(["output0"], {"images": image})[0]
    np.testing.assert_allclose(actual, expected, rtol=1e-5, atol=1e-5)
  onnx.save(model, args.output)


if __name__ == "__main__":
  main()
