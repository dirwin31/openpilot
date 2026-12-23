import time

SECRET = "hunter2-AA:BB:CC"


def eventually(check, timeout=5.0):
  deadline = time.monotonic() + timeout
  while not (result := check()):
    assert time.monotonic() < deadline, "it never happened"
    time.sleep(0.002)
  return result
