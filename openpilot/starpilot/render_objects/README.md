# Bird’s-eye view detections

Turn on **Detected objects in 3D view (experimental)** in Galaxy’s Developer page while parked. The next drive starts `render_objectsd`. The native and projected views share the latest result. An absent setting is off.

The detector uses the forward road camera. Positions come from camera calibration, ground contact and estimated object sizes. A car coasting past the camera edge is a tracked estimate. This view cannot establish clearance around the vehicle. No driving process consumes the detections.

## Runtime

`starpilot/assets/render_objects/runtime.json` records the model source and dependency hashes. The NEON encoder sources are in `tools/`.
