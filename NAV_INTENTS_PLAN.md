# Plan: deeper direction → intents integration

Branch `StarPort-NavIntents`. Nothing here is built yet. Tier 0 changes only what the card says; Tier 2 and Tier 3 change how the car drives and each needs a yes.

## The core change: control publishes its intent, the card renders it

Today `navigation/driving_intent.py` reconstructs "openpilot is / wants to / needs you to" in the UI from scattered signals (nav message, `meta.laneChangeState`, blind spots, `turn_cue`). Every new control feature would need a matching UI guess, and the two would drift.

Instead, have the code that decides, which is modeld (it owns `DesireHelper` and `TurnIntent`), publish one small **route intent** each frame:

```
RouteIntent { actor: doing|wants|you, action: changeLane|keepLane|turn|slow|takeRamp|none,
              side: left|right, reason: exit|fork|turn|merge, phase: planned|waitingForSignal|waitingForDelay|
              laneUnavailable|blindspot|active|done, targetDistance, maneuverKey }
```

- Where it goes: a new field on an existing StarPilot message or a sibling of `laneChangeAssistWire` (`starpilot/lateral/lane_change_status_wire.py`, built in `selfdrive/modeld/modeld.py:783-797`). Do the same thing turn_cue does for turns, but at the source.
- `driving_intent.py` becomes a pure renderer of `RouteIntent` and falls back to today's guesswork only when the message is missing or stale (older builds, phone-only display).
- The test target is that every card string traces to a published phase. Unit-test the publisher and `navigation/replay` routes.

## What the code already gives us (checked)

- **Auto lane-change status is already published.** `DesireHelper.auto_status` (manualRequired / waitingForDelay / laneUnavailable / blindspotBlocked) goes out in `laneChangeAssistWire` (`modeld.py:784-797`). The card does not read it yet.
- **`nextManeuver` already exists in the schema** (`cereal/custom.capnp:76`, `Navigation.nextManeuver`), and the card already draws "then" (`onroad_navigation.py:512`). Phone guidance hard-codes it empty (`navigation/phone.py:356`).
  - CarPlay keeps every maneuver by index (`phone_projection/guidance.py:452,521`), so `maneuvers[current+1]` is available.
  - Android Auto NAV_STATE carries `steps` (`guidance.py:131,210`); only `steps[0]` is used.
- **Every control consumer of `current_instruction` is turn-only** (`navigation/intent.py`):
  - `turn_desire` and `turn_side` require `maneuverType == 'turn'` (:64, :80).
  - `cruise_ceiling` goes through `turn_target`, which covers only turn, U-turn and roundabout (:90-99).
  - `matching_turn_signal` uses `turn_side` (:145).
  - So map-confirming ramps (`controlValid=True` for an off ramp) would not by itself start steering or slowing. `TurnIntent.select` (:200+) should be audited for its stop-hold path before relying on that.
- **Filling `nextManeuver` is NOT display-only.** `cruise_ceiling` loops over `(nav.instruction, nav.nextManeuver)` (:137), so a phone "then turn left" would start slowing for it once confirmed. It needs a distance that is correct for the second step (`instruction_distance` currently advances only the current step).

## Tier 0: display only

1. **Read `laneChangeAssistWire` on the card.** Replace the guessed "Waiting to move right / Nudge the wheel" with the real phase:
   - waitingForDelay → is "Moving right in 2 s"
   - laneUnavailable → needs you to "Move right yourself" / "No lane seen on the right"
   - blindspotBlocked → is "Waiting: car on the right"
   - manualRequired → needs you to "Nudge the wheel to move right"
   Hook: `runtime_snapshot.navigation_lane_change`. Test: the snapshot unit test plus `test_driving_intent`.
2. **Phone "then" step, display path only.** Fill `nextManeuver` from CarPlay `maneuvers[current+1]` and AA `steps[1]`, but send it on the display handoff only; keep it out of `cruise_ceiling` until Tier 2 (for example, a `controlValid`-gated copy, or a `then` field on the display side). Card: "Take Exit 76B" / "then keep left in 0.3 mi". Intents: back-to-back maneuvers ("Exit, then keep left") get one plan: "openpilot wants to: Move right, then left".
3. **Visibility follows the move-over window.** `navAutoHide` and the compact pill still use the 20 s turn window, so in intents mode they hide early exit advice. Open them while `distance <= move_over_window(speed)`.
4. **Compact profile check.** The lead-in adds a line, and the compact card is about half the height. Render it on device (it segfaults on the Mac) and drop the lead to a coloured dot plus a one-word label ("YOU", "NEXT") if it doesn't fit.
5. **Missed-exit and reroute intents.** When the phone reroutes right after a maneuver, say needs you to "Exit missed, rerouting" instead of silently swapping. Source: session/revision changes in `starpilotNavigation`.

## Tier 1: prerequisite, map-confirm ramps

6. Teach the phone-to-map match (`navigation/notification.py` `Resolution`, `road_tiles.py` link classes at :36-42) to resolve off-ramp links (`motorway_link` / `trunk_link`) at the reported distance and side, so exits become `controlValid`.
   - Gate: the audit above says nothing acts on a confirmed ramp today. Re-check `TurnIntent.select` and `RouteAgreement` (`phone.py:247`, which is turn-only) before merging.
   - Card gain: "openpilot is: Lined up for Exit 76B" once the model sees the ramp diverge on the confirmed side.
   - Test: `navigation/replay` routes with exits; compare how often `controlValid` is set before and after.

## Tier 2: control that still needs the driver's blinker (each needs a yes)

7. **Keep the exit lane.** Inside the move-over window, an *automatic* lane change away from the exit side requires a nudge. Hook: `DesireHelper.update` (`desire_helper.py:41,89`), add `route_lane=side` beside `route_turn` (`modeld.py:780`). Card: is "Keeping the right lane for Exit 76B". Safe: it only removes automation and never adds a movement.
8. **Exit-side signal skips the delay.** Inside the window, a blinker toward the exit side starts the change without the auto delay (blind spot and lane checks still apply). Card: is "Changing lanes right for Exit 76B".
9. **Ramp speed pre-arm.** Once on a confirmed ramp, pre-arm curve speed (`curve_speed/host.py`) from the maneuver so braking starts off the map's ramp curvature earlier than vision would. The mainline is never slowed. Card: is "Slowing for the ramp".
10. **Then-turn slowing.** Let `cruise_ceiling` use the phone `nextManeuver` once its distance is correct (back-to-back exit then turn at the end of the ramp).

## Tier 3: openpilot starts a lane change itself (big behavior change)

11. **Prompted lane change for exits.** modeld raises `preLaneChange` with no blinker when the exit is in the window, the lanes put the target on that side, `auto_evidence` agrees, there is no blind spot, and the car has BSM.
    - Opt-in setting, off by default.
    - Announced first on the card: is "Moving right for Exit 76B in 3 s", with a steering touch to cancel.
    - One change per prompt, and never inside the last 300 m.
    - This is the first time openpilot would move laterally without a driver input; treat it as its own review.

## Suggested order

Tier 0 items 1, 3 and 2 (display path), then Tier 1 item 6, then Tier 2 item 7, then the route-intent message. Moving to the message is easiest once Tier 2 gives control something real to publish. Tier 3 only after Tier 2 has drive time.
