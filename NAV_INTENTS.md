# Phone navigation → driving intents

Branch `StarPort-NavIntents` (worktree `../openpilot-nav-intents`), based on `StarPort-SoftwareSpeed` @ 208fb11a92.

## What StarPilot already does with phone guidance

Feeds (all end up in the same handoff, `/dev/shm/starpilot_phone_navigation.json`, then `starpilotNavigation`):

- **CarPlay** (`phone_projection/guidance.py: CarPlayGuidance`): iAP2 route + maneuver + lane guidance. Every maneuver is kept by index, along with exit number, road, lanes and distance.
- **Android Auto** (`HeadUnitGuidance`): NAV_STATE/NAV_POSITION, with maneuver type, road, lanes and distance/remaining.
- **Companion / iPhone notifications** (`navigation/notification*.py`): parsed text ("Use the right 3 lanes to take exit 76B").

Control, all in `navigation/intent.py`, and only when `controlValid` (the local map confirmed the junction):

| Feature | Where | Scope |
|---|---|---|
| Turn desire (turnLeft/Right) | `turn_desire`, `TurnIntent.select` → modeld | `maneuverType == 'turn'`, < 14 m/s, driver's blinker matches the instructed side |
| Turn slowing (cruise ceiling) | `cruise_ceiling` → `longitudinal_planner` | turns, U-turns, roundabouts only |
| Lane change vs. turn arbitration | `desire_helper` `navigation_turn/route_turn` | blinker near a route turn is a turn, not a lane change |
| Display cue | `turn_cue` → card chip | assist / ready / blind spot / signal / slowing |

## Gaps found

1. **Exits, forks and merges get nothing from control.** `turn_target` has no ramp case (correct: slowing belongs on the ramp, where curve speed and SLC already act). `turn_desire` is turns only.
2. **Unconfirmed phone exits never reach `current_instruction`.** Ramps the map can't place come through `controlValid=False` and only get a display distance (`exit_display_distance`). Any exit-aware feature must read the display path, or improve map matching for ramps first.
3. **Android Auto lanes were dropped.** `parse_lanes` used its own shape, and `payload()` never sent `lanes`. *Fixed on this branch* (`wire_lanes`).
4. **Phone guidance has no "then" step.** `select_navigation` hard-codes `nextManeuver: {}`. CarPlay holds every maneuver by index and AA's NAV_STATE has `steps[1]`; both could fill it.
5. **The car's own lane is unknown.** Model lane lines give adjacent-lane evidence (`adjacent_lane_evidence`), not "lane 2 of 4". So lane advice is phrased as an instruction ("Use the right 2 lanes"), never "you're in the wrong lane".
6. **Nothing changes lanes without the driver's blinker.** `DesireHelper` only enters `preLaneChange` on a blinker edge; auto lane change only removes the nudge.

## Built on this branch (display only)

- `navigation/driving_intent.py`: a pure function from `NavigationDisplay` (+ openpilot lane-change phase, blind spots and turn cue) to *headline / detail / side / tone*:
  - Each card leads with whose move it is: "openpilot is" (doing), "openpilot wants to" (next), "openpilot needs you to" (driver action; openpilot never takes a ramp or starts a lane change itself).
  - far exit: wants to "Move right in 1.2 mi" / "Exit 76B in 2.6 mi". The window is speed × 75 s, clamped to 400 m–4 km.
  - in window: needs you to "Signal right to move over" / "Get in the right 2 lanes" (amber)
  - ≤300 m: needs you to "Take Exit 76B" / "openpilot stays on this road" (red); unassisted turns: "Turn left" / "openpilot will not turn"
  - is "Changing lanes right" / "For Exit 76B in 0.7 mi" (green), only during openpilot's lane change; is "Waiting to move right" / "Nudge the wheel to go now"; is "Waiting: car on the right" (red)
  - turn cues: is "Slowing for the turn", is "Turning left", needs you to "Signal left"
  - unsided forks take their side from the lanes ("Signal right to move over", then "Keep right at the fork")
- Card (`onroad_navigation.py`): the intents mode swaps the distance line for the headline (shrinks to fit), shows the detail as one line (shrinks to fit), and tints the border by tone. The lane strip, ETA and progress are unchanged.
- Setting `navIntents` in the OnroadCustomizations doc: Off / With phone screen (`phone`) / Always (`always`).
  - "With phone screen" means the onroad view's `split` is set: the phone shares the comma screen (`runtime_app`) or the car screen (`current_car_ui`). The car screen inherits the native document's `navIntents` through `projection_customization`'s deep copy.
  - Wired into the native Visuals / Onroad HUD row `TurnByTurnIntents`, the Galaxy nav-card widget editor, both validators and setting descriptions.
- `runtime_snapshot.navigation_lane_change`: puts modelV2 lane-change phase/direction and carState blind spots on `NavigationDisplay`.

## Proposals for control (not built; each needs a yes)

1. **Exit lane-change desire.** When guidance says off ramp/fork on side S inside the move-over window, and the driver signals S, let auto lane change skip its delay/nudge even with "Auto lane change" off. Hook: `DesireHelper.update(... route_lane=S)` next to `route_turn`, fed from modeld with a helper beside `matching_turn_signal`. It still needs the blinker, so the driver keeps ownership.
2. **Prompted lane change (no blinker).** Truly nudgeless "move right for exit": modeld raises `preLaneChange` itself when the exit is in window, lanes say the target lane is to the right, `adjacent_lane_available` agrees, and there's no blind spot. That's a big behavior change (openpilot initiating lateral moves); it should be opt-in, limited to cars with BSM, and announced on the card first ("Moving right for Exit 76B in 3 s… tap wheel to cancel").
3. **Stay-put / don't-leave-exit-lane.** Inside the window, suppress *driver-initiated* auto lane changes **away** from the exit side (require a nudge instead). Cheap, safe; hook in `DesireHelper` auto_ready.
4. **Ramp speed hand-off.** Leave the mainline alone; on the ramp, pre-arm curve speed (`curve_speed/host.py`) from the maneuver so it starts braking off the map's ramp curvature a few seconds earlier than vision does.
5. **Map-confirm ramps.** Teach `notification.Resolution` to match off-ramp links (`road_tiles` motorway_link) so exits become `controlValid`. That's the prerequisite for 1–4 using `current_instruction`.
6. **Fill `nextManeuver` for CarPlay/AA**, so "Then keep left" and back-to-back exit+turn slowing work.

## Not done / follow-ups

- Auto-hide (`navAutoHide`) and the compact pill still decide visibility by the 20 s turn window. In intents mode they should also open inside the move-over window.
- Wording is US/miles-first; metric paths are exercised through `distance_text` but not tuned.
- Compact profile renders unverified on Mac (raylib segfaults there, same as the base branch's compact tests).

