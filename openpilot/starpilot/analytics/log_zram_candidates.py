"""Sample background-service memory on AGNOS. All memory sizes are in KiB."""
import json
import logging
import os
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

PROC = Path("/proc")
SERVICES = {
  "openpilot.starpilot.galaxy.managed",
  "openpilot.starpilot.system.starport.daemon",
  "openpilot.starpilot.analytics.runtime",
  "openpilot.starpilot.maps.operation_owner",
  "openpilot.system.updated.updated",
  "openpilot.system.loggerd.uploader",
  "openpilot.system.athena.athenad",
  "openpilot.system.timed",
}


def counters(path, names):
  values = {}
  with path.open("rb") as stream:
    lines = stream.read(65536).decode().splitlines()
  for line in lines:
    items = line.split()
    if len(items) < 2:
      continue
    key = items[0].rstrip(":")
    if key in names:
      values[key] = int(items[1])
  return values


def snapshot():
  processes = []
  for path in PROC.glob("[0-9]*"):
    try:
      with (path / "cmdline").open("rb") as stream:
        name = stream.read(256).split(b"\0", 1)[0].strip().decode(errors="replace")
      if name not in SERVICES:
        continue
      # Linux stat fields after the parenthesized comm start at field 3.
      with (path / "stat").open("rb") as stream:
        stat = stream.read(4096).rsplit(b")", 1)[-1].split()
      if len(stat) < 20:
        continue
      processes.append({
        "name": name, "pid": int(path.name), "start_ticks": int(stat[19]),
        "cpu_ticks": int(stat[11]) + int(stat[12]), "major_faults": int(stat[9]),
        **counters(path / "status", {"RssAnon", "VmSwap", "VmLck"}),
      })
    except (OSError, ValueError):
      continue
  offroad = Path("/data/params/d/IsOffroad")
  try:
    with offroad.open("rb") as stream:
      state = {b"1": True, b"0": False}.get(stream.read(2))
  except OSError:
    state = None
  return {
    "time": time.time_ns() // 1_000_000_000, "uptime_s": int(time.monotonic()), "offroad": state,
    "mem_kib": counters(PROC / "meminfo", {"MemAvailable", "Active(anon)", "Inactive(anon)", "SwapTotal", "SwapFree"}),
    "vm": counters(PROC / "vmstat", {"pswpin", "pswpout", "pgmajfault", "pgscan_direct", "pgsteal_direct",
                                     "allocstall_normal", "oom_kill", "workingset_refault"}),
    "processes": processes,
  }


if __name__ == "__main__":
  os.nice(15)
  directory = Path("/data/diagnostics")
  directory.mkdir(exist_ok=True)
  handler = RotatingFileHandler(directory / "zram-candidates.jsonl", maxBytes=4 * 1024**2, backupCount=3)
  logger = logging.getLogger("zram-candidates")
  logger.setLevel(logging.INFO)
  logger.addHandler(handler)
  while True:
    try:
      logger.info(json.dumps(snapshot(), separators=(",", ":")))
    except (OSError, ValueError) as exc:
      logger.warning(json.dumps({"time": time.time_ns() // 1_000_000_000, "error": type(exc).__name__}))
    time.sleep(60)
