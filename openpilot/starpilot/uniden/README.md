# Uniden R4/R8 integration

## Setup

Pair an R4/R8 in Galaxy → Bluetooth → Add a device → Search, then open the
**Uniden** tab, select it and choose **Use this detector**. The model is
inferred from the paired device name. The Uniden page (`#/bluetooth/uniden`)
shows connection status, **Change detector**, preferences, colors, frequency
rules and lockouts. Settings require the selected detector to remain paired;
edits require Park. Settings are stored in `UnidenConfig`. Widget size,
position, background transparency and *Hide when no alert* are in the theme
maker layout.

While the large driving UI is active, the feed polls every 100 ms after the
previous exchange completes when the integration is enabled (one second when
off), even with the widget hidden or covered by an openpilot alert. Leaving the
driving UI stops it. Both local Bluetooth and the StarPort owner run the same
exchange.

**Detector notifications (experimental)** subscribes to the alert
characteristic instead: each exchange uses the newest value the detector sent,
and reads it only once a second as a check. Every exchange still reads until the
detector has sent a value, after a mute is written, and when a sent value does
not parse. A refused subscription falls back to reading and is retried after
10 s. The owning process logs `uniden_notify` counts each minute: sent, read,
unparsed, and missed (a check read that differed from the last sent value).

## Rules

- **Frequency rules.** Up to 32 rules with a label, X/K/KA band, frequency in GHz
  and tolerance in MHz. For a 34.313 GHz head unit use KA / 34.313 / 0 MHz; 2 MHz
  would match 34.311–34.315 GHz. Rules apply everywhere and cannot tell apart
  transmitters on the same frequency. They are stored on the comma, not in the
  detector's mute memory.
- **Mute delivery.** The detector has one general mute command (`BTreqMUTE:1`),
  not a per-signal mute. Automatic mute (rules, lockouts, Quiet Ride, timed mute)
  is sent in the same exchange as the snapshot, only when every active alert
  qualifies, and retried at most every 500 ms. A write is never treated as
  confirmation; only a later alert packet confirms a mute. Tap-to-mute requires
  a fresh snapshot of the same alerts.
- **Hold to lock out.** Holding a live alert for about a second locks it out
  within 300 m of where you are (at the pass point if the car just passed it).
  Remove lockouts under Uniden → Lockouts, including while driving.
- **Learned lockouts** (off by default). A pass of a fixed source (the R8's
  front → side → rear flip, or an R4's strength peak) passed again on separate
  trips at least 10 minutes apart becomes a lockout: 3 passes for X and K, 5 for
  Ka and Laser, for the chosen bands. Drive-bys where the signal is missing count
  as misses; a source is learned only if misses are at most half its passes, and
  a learned lockout whose misses outnumber its passes is removed. A signal more
  than two levels stronger than any seen there still alerts. Unseen learned
  lockouts expire after 90 days.
- **Quiet Ride** (off by default). Mutes the chosen bands while at or under the
  posted limit plus a margin. Needs a fresh GPS fix and a valid limit. A signal
  that appears at strength 5 or more is never quieted.
- **Timed mute** (off by default). Each new X, K or Ka signal beeps for its
  band's delay, then is muted. Laser and suddenly strong signals are not. If the
  signal reaches the band's warn-again strength it stays loud until it clears,
  and StarPilot sends `BTreqMUTE:0` to undo a mute the timer sent (never the
  driver's own), at most three times per set of alerts. *Never* keeps it muted.
- **Full-screen warning.** A segmented line inside the engagement border, with
  optional chevrons toward the signal, glow and veil, for live alerts in the
  chosen bands (Ka and Laser by default), each in its own color. Muted alerts dim
  it to the chosen brightness.
- **Offline badge.** If the selected detector is not connected for 10 seconds
  while driving, a DETECTOR OFFLINE badge replaces the card, or shows at the top
  of the view when the widget is off or covered.

Lockouts and learned sources stay on the comma in
`/data/starpilot/uniden/locks.json`. Nothing goes into route logs or cereal;
cloudlog records only failures, never positions.

## Lockouts, Quiet Ride and warnings

All of this lives on the comma. Nothing is written to route logs, there is no cereal message, and nothing is logged
through cloudlog. Lockouts and learned sources are kept in `/data/starpilot/uniden/locks.json`.

- **Hold to lock out.** Hold a live alert on the driving screen for about a second. It is locked out where you are, for
  X, K, Ka or Laser, within 300 m. If the car just passed the source, the lockout is placed at the pass point instead.
  A tap still mutes. Locked-out alerts follow *Auto-mute saved frequencies* and *Hide filtered alerts*. Remove them under
  Uniden → Saved lockouts; this works while driving.
- **Learned lockouts** (off by default). The R8's front → side → rear arrow flip, or an R4's strength peak, marks a fixed
  source at the position of the pass. The same source passed on separate trips at least 10 minutes apart becomes a lockout
  (3 passes for X and K, 5 for Ka and Laser). Choose which bands may be learned. A signal more than two levels stronger
  than any seen at that place is not locked out. Each drive-by of a known place where the signal never appears counts as a
  miss; a source is learned only if misses are at most half its passes, and a learned lockout whose misses outnumber its
  passes is removed. A source that really does repeat at one place, such as a regular patrol spot, can still be learned, so
  review Saved lockouts now and then. Unseen learned lockouts expire after 90 days.
- **Quiet Ride at the posted limit** (off by default). The comma sends mute while the car is at or under the posted limit plus
  a margin, for the chosen bands (X and K by default). The beep is muted and the alert stays on screen. It needs a fresh GPS fix
  and a valid limit; with either missing nothing is quieted. A new signal that appears at a strength of 5 or more is treated
  as sudden and is never quieted. Mute is sent only when every active alert qualifies.
- **Timed mute** (off by default). Each new X, K or Ka signal beeps normally for a set number of seconds (5 by default), then
  the comma sends mute. The alert stays on screen. Laser is never muted this way, and neither is a signal that appeared suddenly
  strong. If the strength reaches the chosen level (6 of 8 by default) the signal stays loud until it clears: the card says
  Strong signal and the frame lights up even though the detector is muted. *Unmute at that strength* additionally sends the
  detector's unmute (`BTreqMUTE:0`, from the Uniden app's constants and untested on hardware). It only undoes a mute the timer
  sent, never one the driver pressed, and tries at most three times per set of alerts. Try it parked before relying on it.
- **Full-screen warning.** A colored frame drawn on top of the engagement border (green, blue or grey stays visible around it) and any openpilot alert, for live Ka, K or Laser
  alerts that are not locked out, quiet or muted (Ka and Laser by default). Each band has its own color and style (solid, pulse, a chase
  that speeds up with signal strength, or corners). Pulse and chase hold still when reduce motion is on. Colors are limited to purple, violet, yellow and white, since openpilot already uses green, blue, cyan, pink, orange, red and grey.
- **Offline badge.** If the selected detector is not connected for 10 seconds while driving, a small DETECTOR OFFLINE badge
  replaces the hidden card. It also shows at the top of the view when the widget is off or an openpilot alert covers it.

Hardware validation still needed: whether `BTreqMUTE:0` actually unmutes an R4 or R8 and how quickly; whether a new signal after a mute (including Laser or a sudden Ka after a quiet mute)
sounds before the detector's own transition; the R4 strength-peak pinpoint on a real drive; and the R8 arrow flip on a
real fixed source.

## Checks

- `./dev pytest openpilot/starpilot/uniden/tests openpilot/starpilot/galaxy/tests/test_uniden_http.py -q`
- `node --test openpilot/starpilot/galaxy/tests/test_uniden.mjs`
- `node openpilot/starpilot/galaxy/tests/browser/uniden.cjs` (Playwright; supports
  `PLAYWRIGHT_MODULE` and `PLAYWRIGHT_EXECUTABLE_PATH` overrides).
