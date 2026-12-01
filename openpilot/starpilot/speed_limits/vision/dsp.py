"""Install the driving DSP networks behind the sign reader's existing CPU decoders."""

import hashlib
import json
import logging

import cv2

from openpilot.starpilot.vision_dsp import ReplayNet


class DrivingSignNetworks:
  def __init__(self, directory):
    self.directory = directory
    self.workers = []
    self.failed = False

  def close(self):
    for worker in self.workers:
      worker.close()
    self.workers.clear()

  def disable(self, error):
    self.failed = True
    self.close()
    logging.getLogger(__name__).warning("Sign inference switched to OpenCV: %s", error)

  def install(self, core):
    # Mode changes recreate the CPU detector and classifier and share the identity net.
    self.close()
    if self.failed:
      return
    try:
      assets = self.directory / "signs"
      raw = (assets / "manifest.json").read_bytes()
      if hashlib.sha256(raw).hexdigest() != "2203adc1591ad14fccba11d426bcc1b5badae143ac5f27c4d965558f74173cd4":
        raise ValueError("Unexpected driving sign manifest")
      manifest = json.loads(raw)
      def wrap(cpu, key, decoder=None):
        cfg = manifest[key]
        worker = ReplayNet(self.directory / "vision_runner", assets / cfg["dlc"], cfg["digest"], cfg["image"],
                           cfg["outputs"], decoder=decoder, driving=True)
        self.workers.append(worker)
        return FallbackNet(cpu.cpu if isinstance(cpu, FallbackNet) else cpu, worker, self)

      cfg = manifest["decoder" if core.speed_enabled else "stop_decoder"]
      path = assets / cfg["file"]
      if hashlib.sha256(path.read_bytes()).hexdigest() != cfg["digest"]:
        raise ValueError("Unexpected sign decoder digest")
      detector = wrap(core.net.net, "detector" if core.speed_enabled else "stop_detector", cv2.dnn.readNetFromONNX(str(path)))
      classifier = wrap(core.classifier_net, "classifier") if core.speed_enabled else None
      identity = wrap(core._stop_face_filter.net, "identity")
      core.net.net = detector
      core.classifier_net = classifier
      core._stop_face_filter.net = identity
      if core._speed_face_filter is not None:
        core._speed_face_filter.net = identity
    except Exception as error:
      self.disable(error)


class FallbackNet:
  def __init__(self, cpu, worker, session):
    self.cpu = cpu
    self.worker = worker
    self.session = session

  def setInput(self, blob):
    self.blob = blob

  def forward(self, *outputs):
    if not self.session.failed:
      try:
        self.worker.setInput(self.blob)
        return self.worker.forward(*outputs)
      except Exception as error:
        self.session.disable(error)
    self.cpu.setInput(self.blob)
    return self.cpu.forward(*outputs)
