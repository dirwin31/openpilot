# Offroad cDSP inference on AGNOS 20.6.1

SNPE 1.61.0.3358 executed the historical quantized driver-monitoring model on a saved driver-camera luma frame with CPU fallback disabled. The probe received 84 finite outputs. Three fresh process launches measured 27.0, 28.3, and 27.2 ms inside the execute call. These timings exclude listener startup and model loading.

The cDSP needs a default FastRPC listener during initialization. With just the ARM64 RPC library, SNPE stalled in the DSP availability check for 60 seconds. A trace showed that the firmware requested its signed v65 skeleton by absolute path and FastRPC prepended its search directories. Adding `/` to the process-local DSP path resolved the file lookup. Starting the matching listener before SNPE resolved the remaining stall. The missing optional testsig files also appeared in successful runs.

## Reproduce

From the repository root, run `python3 tools/dsp/prepare_probe.py <new-directory>`. The script verifies the SNPE binaries and reference DLC against their historical Git LFS pointers. It copies two ARM64 libraries from the local sysroot. To use another copy, pass `--rpc /path/to/libcdsprpc.so` with the matching listener in the same directory.

| Library tested | SHA-256 |
| --- | --- |
| libcdsprpc.so | 0b8494d6dc3423c0af53377b902c927e52a924f23e64e8ff21baee63c4a335a9 |
| libcdsp_default_listener.so | 9388de84cd804e3c74de51b911e52f5533c313c8b40502caf99a82759f7a5be2 |

Copy the staging directory to the device. Place one 1440×960, 8-bit luma frame from a saved recording in it as `frame.raw`. From that directory, as `comma`, parked and offroad, run:

```sh
clang++ -std=c++14 -Ithird_party/snpe/include probe.cc -L. -lSNPE -o probe
./run_probe.sh
```

The launcher hosts the ARM64 default listener in a temporary process and terminates it when the probe exits. Older AGNOS images packaged the equivalent service as a 32-bit daemon. This experiment only needs the ARM64 libraries, the existing DSP firmware, and the staged model.

## CPU baseline for the target models

On the offroad device checkout at `949e4a9638`, the first 32 decoded 1344×760 frames of one recorded segment were run single-threaded through OpenCV. The medians below exclude the first two frames and video decoding. V-ASM used saved side annotations and reconstructed NV12. The sign reader used both tasks and its existing detector and classifier forward counters.

| Path | Median network wall time | Median other measured work |
| --- | ---: | ---: |
| V-ASM | 346.5 ms | 7.6 ms crop, normalization and setInput |
| Sign reader | 326.0 ms counted detector/classifier forwards | 30.6 ms remainder of observe |

Network execution dominated this short replay. Offroad CPU power state, the recorded resolution, and the particular scenes limit comparisons with live driving. The historical DLC timing above cannot predict the DSP latency of either StarPilot model. Conversion, calibrated quantization, replay parity and shadow evaluation remain pending.

## V-ASM calibration inputs

Run from a checkout with the camera dependencies available. Supply saved cabin segments and the V-ASM preferences containing the vehicle's configured polygons.

```sh
PYTHONPATH="$PWD" python tools/dsp/vasm_calibration.py \
  /data/media/0/realdata /data/params/d/VASMPreferences /data/tmp/vasm-calibration
```

The sampler selects 160 segments spread across the sorted recording paths, decodes the first cabin frame of each, reconstructs NV12, and applies the production side-crop function. Each raw file contains normalized little-endian float32 RGB in NHWC order. The input list uses paths relative to the output directory. Reserve separate segments for replay parity. On the test vehicle this produced 320 inputs, all finite and within [0, 1].
