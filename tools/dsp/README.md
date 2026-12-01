# Phase 0 device experiment, 2026-11-30

Tested as `comma` with `IsOffroad=1` on AGNOS 20.6.1. The laptop sysroot contains a 170,080-byte ARM64 `usr/lib/aarch64-linux-gnu/libcdsprpc.so`, SHA-256 `0b8494d6dc3423c0af53377b902c927e52a924f23e64e8ff21baee63c4a335a9`. Its dynamic dependencies resolved on the device. SNPE reported version **1.61.0.3358**. The probe used the historical driver-monitoring DLC and staged a resized saved driver-camera luma frame. This is a transport smoke test only.

To reproduce, run `python3 tools/dsp/prepare_probe.py <new-directory>` from the checkout root. The script stages historical headers, checks every downloaded LFS object against its Git pointer, and copies the local FastRPC candidate. Copy that directory to a temporary device directory and place a single 1440×960 grayscale frame there as `frame.raw`. From that directory, parked and offroad, run:

```sh
clang++ -std=c++14 -Ithird_party/snpe/include probe.cc -L. -lSNPE -o probe
LD_LIBRARY_PATH="$PWD" ADSP_LIBRARY_PATH="$PWD;/;/dsp/cdsp" \
  timeout -k 2 60 ./probe dmonitoring_model_q.dlc frame.raw
```

The kernel logged a compute-domain FastRPC open. A syscall trace showed the old loader prepending its search directories to an already absolute skeleton filename. Including `/` in the process-local search path advanced the loader past that lookup. FastRPC then logged an unsuccessful device-specific `testsig-*.so` lookup. That diagnostic alone does not establish the cause of the stall.

**Phase 0 is blocked.** With the corrected search path, the 60-second run exited with timeout status 124 inside `SNPEFactory::isRuntimeAvailable(DSP)`. Two threads were waiting in the kernel FastRPC invoke path. The probe never reached DLC loading or inference. DSP execution time, model accuracy, and CPU savings remain unmeasured. Resume model conversion after this probe returns 84 finite outputs on hardware.
