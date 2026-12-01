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

## Experimental StarPilot model conversion

The SNPE 1.59.0.3230 converter and quantizer produced DLCs that execute under the device's 1.61.0.3358 runtime. The conversion experiment used the [1.59 SDK snapshot](https://github.com/augsh/snpe/tree/d029f5972657b3c1ead215b9438dcc8bd85d2ed6), with Python 3.6 and ONNX 1.11 on Linux x86-64. SDK binaries are staged outside this tree.

1. Run `prepare_onnx.py SOURCE OUTPUT` with Python 3.11, onnxsim 0.4.36, ONNX 1.16 and ONNX Runtime. It folds fixed-shape calculations, lowers activation operators and adapts constant splits for the older importer. For the numeric sign classifier it also exports the original logits used by the live reader.
2. For each traffic sign detector, run `split_sign_detector.py OUTPUT HEADS DECODER` in the same environment. Convert HEADS to DLC. The CPU decoder consumes those spatial outputs in NCHW order and the original preprocessed image for STOP rejection.
3. In the SDK environment run `snpe-onnx-to-dlc -i INPUT.onnx -o MODEL.dlc` and then `snpe-dlc-quantize --input_dlc MODEL.dlc --input_list input_list.txt --output_dlc MODEL_q.dlc` from the calibration directory, with appropriate model paths. Use calibration tensors from the particular model's production preprocessing.
4. With the offroad listener running, use `snpe-net-run --use_dsp --container MODEL_q.dlc --input_list TEST_INPUTS --set_output_tensors OUTPUT_NAMES`. Supply the comma-separated graph output names, including intermediate classifier logits. SNPE's default output list omitted required heads in the experiment. Check the SNPE diagnostic log for accelerator execution.

Single-input accelerator smoke tests on AGNOS 20.6.1 produced the following SNPE total inference times. These exclude CPU preprocessing, detector decoding, and any subsequent model calls.

| Model | Total inference |
| --- | ---: |
| V-ASM | 20.9 ms |
| Joint speed and STOP spatial heads | 25.1 ms |
| STOP-only spatial heads | 14.4 ms |
| Numeric speed classifier | 6.4 ms |
| Sign identity verifier | 6.5 ms |

The joint nine-head outputs and STOP-only two-head outputs decoded to finite arrays with the production shapes. These are experimental conversions. On the **320 calibration crops**, the initial V-ASM DLC disagreed with the original ONNX car-score thresholds on 6 crops at 0.79 and 7 crops at 0.94. Per-axis weight quantization with 32-bit biases reduced the 95th percentile absolute error from 0.203 to 0.147, with 7 and 6 disagreements respectively. Enhanced quantization increased error. These samples do not establish warning transitions on held-out drives or sign parity.

## Offroad decision replay

Build the persistent worker in the device staging directory.

```sh
clang++ -O2 -std=c++14 -Ithird_party/snpe/include vision_runner.cc -L. -lSNPE -ldl -o vision_runner
export PYTHONPATH=/data/openpilot
/usr/local/venv/bin/python record_vasm_reference.py reference /path/to/segment/dcamera.hevc
./with_listener.sh /usr/local/venv/bin/python replay_vasm.py ./vision_runner MODEL.dlc EXPECTED_SHA256 reference/reference.json results.json
```

The recorder uses the configured vehicle polygons and writes the original OpenCV scores, timestamps, warning states and input tensors. The comparison replays those timestamps to isolate model differences. It does not measure changes in follow-up scheduling caused by DSP predictions.

For sign replay, put the joint detector DLC, numeric classifier DLC, identity DLC and split decoder ONNX together in STAGE. On the conversion host, generate a manifest from the prepared graphs and copy it with the models to the device staging directory.

```sh
python tools/dsp/sign_manifest.py STAGE PREPARED_ONNX_DIR DETECTOR.dlc CLASSIFIER.dlc IDENTITY.dlc
```

On the device, use chronologically ordered saved road images from one segment. Specify the time between consecutive samples in seconds. Add `--cpu-identity` to run the original identity verifier while testing the DSP detector and numeric classifier.

```sh
PYTHONPATH=/data/openpilot ./with_listener.sh /usr/local/venv/bin/python replay_signs.py sign-manifest.json signs.json --interval 0.5 frames/*.png
```

### Observations on held-out recordings

On three cabin segments excluded from calibration, the per-axis V-ASM DLC with 32-bit biases disagreed with OpenCV on the displayed warning state for 124 of 336 sampled frames. Median DSP round-trip time was approximately 28 ms. An experimental channel grouping of the first two convolution stages reduced disagreements to 88. Extending grouping to 18 stages produced 120 disagreements. These are development measurements on the same three segments.

On a 60-frame road replay without sign observations, the complete sign pipeline took a median 58 ms on DSP and 392 ms on OpenCV. On recorded STOP examples, the initial calibration capped the detector and verifier logits at zero. To reproduce the range experiment, pass the matching file from `encodings/` to the converter with `--quantization_overrides FILE`, then quantize with `--override_params --axis_quant --bias_bitwidth 32`. The detector can then propose STOP signs above the production confidence threshold.

On nine selected diagnostic frames, OpenCV reported seven STOP positives. With the revised encodings and the CPU identity verifier, the DSP pipeline reproduced six positives and both negatives. With the DSP identity verifier it missed all seven positives, including after additional calibration on a separate route. This sample does not establish speed-value parity, STOP recall on independent routes, or suitability for live alerts.

The identity preparation now preserves the input channel reversal by reordering the normalization constants and first convolution weights. It also expresses each spatial mean as global average pooling followed by flattening. With the old graph, the 1.59 floating-point converter altered the STOP logits on six of seven identical positive patches. After fixing the channel order, the floating-point DLC reproduced the OpenCV STOP logit on all seven. On v65, a layer comparison on one patch isolated a second error at spatial pooling. Replacing those reductions increased the pooled feature cosine similarity from 0.113 to 0.997 against ONNX Runtime. The corrected DSP verifier recovered the same six of seven STOP detections as the CPU-verifier replay and matched both negatives. Detector localization and numeric speed readings still require independent verification.

Rebuilding the corrected DLC from this converter and replaying 16 event-adjacent frames from two additional routes reproduced 11 of 12 OpenCV STOP positives and all four negatives. The comparison used the original CPU thresholds, detector decoder and verifier decision code. Multiple frames can show the same sign, so these counts measure frame agreement.

### V-ASM worker failure replay

With the branch Python code available on the device, the following check runs the first three frames of a recorded cabin video through the normal NV12 inference entry point. It loads the verified OpenCV model and an offroad DSP worker, interrupts the worker after frame one, and compares both subsequent results against a separate OpenCV instance. Run once with each fault.

```sh
export PYTHONPATH=/data/openpilot
./with_listener.sh /usr/local/venv/bin/python check_vasm_fallback.py ./vision_runner MODEL.dlc EXPECTED_SHA256 /path/to/segment/dcamera.hevc --fault exit
./with_listener.sh /usr/local/venv/bin/python check_vasm_fallback.py ./vision_runner MODEL.dlc EXPECTED_SHA256 /path/to/segment/dcamera.hevc --fault stall
```

On AGNOS the worker exit and the one-second inference timeout both triggered same-frame recovery. The two following CPU scores, including the recovered frame, matched the independent reference exactly in both runs. The instance logs the first DSP failure and stays on CPU across reloads. The default runtime constructs the CPU backend.

### Reproduce the V-ASM channel grouping experiment

Run `python tools/dsp/equalize_vasm_stem.py PREPARED.onnx calibration/input_list.txt STEM.onnx` in the ONNX preparation environment. The script groups channels in each of the first two convolutions using every seventh calibration crop, compensates the downstream convolution weights, and checks floating-point outputs before saving. Convert the result and quantize it on the full calibration list with `--axis_quant --bias_bitwidth 32`.

On the same 336-frame trace, the rebuilt stem model reduced the 95th percentile absolute car-score error from 0.510 to 0.294. It reproduced the earlier 88 warning-state disagreements, with a median round-trip time of 46.7 ms versus 28.1 ms for the baseline. Applying similar grouping to the final convolution as well gave 92 disagreements.

### V-ASM driving shadow and conditional CPU confirmation

The driving process supports an opt-in asynchronous V-ASM shadow. Set `STARPILOT_VASM_DSP_SHADOW_DIR` in the driving process environment to an absolute directory containing the worker, SNPE and FastRPC libraries, and the tested `v_asm_axis.dlc` (SHA-256 `65e96af30bd6564da3b9d313310ffc908d195e63610d22b7311b955104d73fb3`). The staging helper copies this converted V-ASM model from the repository. Use the Python code and worker from the same branch. In the staged AGNOS directory build the worker with:

```sh
clang++ -O2 -std=c++14 -Ithird_party/snpe/include vision_runner.cc -L. -lSNPE -ldl -o vision_runner
```

The process starts the worker on its first eligible V-ASM crop. The shadow worker owns a separate FastRPC listener process. Each completed comparison logs a `vasm.dsp_shadow` event with the frame ID, source timestamp, side, both scores, DSP latency and whether the hybrid policy would request CPU confirmation. If the worker is busy, the driving process skips that shadow sample. OpenCV supplies every driving warning during shadow operation. A worker failure disables the comparison for the rest of that process. Verify warning transitions against emitted observations, modeld timing and thermal behavior on shadow drives before enabling an authoritative hybrid path.

The offroad hybrid benchmark runs the DSP on every crop and requests OpenCV confirmation for DSP car scores in [0.05, 0.99]. The thresholds were selected on the original three segments, avoiding 115 of 336 OpenCV forwards with zero displayed-state disagreements. On two additional segments held out from that selection, it avoided 137 of 184 forwards with zero disagreements (84 samples with an active warning). The always-DSP baseline had two disagreements there. OpenCV consumed 63.98 CPU seconds. Conditional inference used 16.77 host CPU seconds and 0.61 worker CPU seconds. These process measurements cover network inference on prepared crops, exclude image preparation and the separate listener, and do not measure total driving CPU load.

```sh
PYTHONPATH=/data/openpilot ./with_listener.sh /usr/local/venv/bin/python replay_vasm_hybrid.py ./vision_runner v_asm_axis.dlc EXPECTED_SHA256 reference/reference.json hybrid-results.json
```

The nine-frame diagnostic sign replay used 5.25 CPU seconds with OpenCV and 1.04 CPU seconds with the DSP host and workers combined. Its DSP output still missed one of seven CPU STOP detections. This comparison includes the reader's CPU decoding and verification logic; it excludes camera capture and decoding.

### Driving configuration on this branch

Both active vision producers select the packaged DSP backend on a TICI device reporting SDM845. The V-ASM and sign feature settings still control whether their producers perform inference. The bundle in `starpilot/assets/vision_models` contains the AGNOS ARM64 worker, FastRPC and SNPE libraries, quantized DLCs and CPU sign decoders. The worker starts its own FastRPC listener and loads the DSP skeleton from that directory.

V-ASM uses its DSP score directly outside [0.05, 0.99] and confirms the other crops on OpenCV. The sign reader runs the joint or STOP-only detector, the identity verifier, and the numeric classifier when speed reading is enabled. It retains CPU box decoding and decision logic. A failed sign network causes all subsequent sign forwards in that producer to use OpenCV, including a retry of the interrupted call. V-ASM retains its independent CPU fallback.

Set `STARPILOT_DRIVING_DSP_DIR=off` in the manager environment to select CPU for both producers, or supply an absolute directory containing an equivalent staged bundle. A configured V-ASM shadow directory takes precedence over authoritative V-ASM DSP inference. The joint runtime and mode switching were exercised on parked hardware with recordings. Driving CPU load, thermals, modeld timing and sign accuracy still require road measurements.
