# Road tracking vs. upstream's crossing rule (ask firestar)

Upstream commit: [122d1825e9 "Keep the current map road through crossings"](https://github.com/firestar5683/StarPilot/commit/122d1825e9f04b13555aa9553c17a6f708900735)
(firestar5683, on `testing`). It changed `way.go` and added `road_ambiguity_test.go`.

FixesTest's road tracking (`road_track.go`, 4902c6bd89 "Mapd: Match through fixes that fit several roads") and that
upstream commit both decide what mapd does when a GPS fix fits more than one road.

## How FixesTest combines them

Road tracking still decides which road the car is on. Upstream's crossing rule (both of its checks:
`crossingRuleWithholdsLimit` in `way.go`) now decides only whether that road's speed limit is shown. When the rule
would have failed the match, mapd still publishes the road (way id, name, lanes, curves, hazards) but sends
`roadStatus: unknown` with every limit field at 0, so speed-limit control sees the same "unknown" it gets from upstream.
This applies on both the normal match and the slow-speed hold.

All nine cases of `TestPackedStickyRoadAtCrossings` pass. In the five where upstream says `unknown`, FixesTest keeps
road 1 and its lanes and hides the limit:

| Case | Upstream | FixesTest |
| --- | --- | --- |
| crossing and parallel rival (parallel road ~9 m away, limit 27) | unknown | road 1, limit hidden |
| crossing rival too aligned (shallow crossing) | unknown | road 1, limit hidden |
| current heading mismatch (bearing 35° off) | unknown | road 1, limit hidden |
| current at endpoint (road ends at the junction) | unknown | road 1, limit hidden |
| current only fits broad envelope | unknown | road 1, limit hidden |

What this costs (road-tracking tests updated to match): next to a parallel road, the limit stays hidden even when both
roads have the same limit, including while stopped. And after road tracking picks one of several roads, the limit
shows one fix later, once it is the current road.

## Questions for firestar

1. When it's unclear which road the car is on (another road crosses close by, runs right next to it, or the road is
   ending), your change shows no speed limit. Is that on purpose, to be safe? My version now does the same for the
   speed limit but keeps the road itself, so lanes and the road name still show.
2. Next to a parallel road that has the same speed limit, would it be OK to show the limit, since it's right either way?
