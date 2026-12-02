# Road tracking vs. upstream's crossing rule (ask firestar)

FixesTest's road tracking (`road_track.go`, commit "Mapd: Match through fixes that fit several roads") and upstream's
"Keep the current map road through crossings" (122d1825e9, `way.go` + `road_ambiguity_test.go`) both decide what mapd
does when a GPS fix fits more than one road. They disagree, so only one can be on.

FixesTest keeps road tracking. Upstream's second check in `matchWay` (fail unless the selection is `current` and the
chosen road's bearing alignment is <= 0.5) was removed, because with it in, seven road-tracking tests fail.

## Where they disagree

Five sub-cases of `TestPackedStickyRoadAtCrossings` are skipped (`roadTrackingKeepsRoad`). In each, road tracking keeps
matching the current road and publishes its limit (12) and lanes, where upstream expects `unknown`:

| Case | Upstream | Road tracking |
| --- | --- | --- |
| crossing and parallel rival (parallel road ~9 m away, limit 27) | unknown | keeps road 1 |
| crossing rival too aligned (shallow crossing) | unknown | keeps road 1 |
| current heading mismatch (bearing 35° off) | unknown | keeps road 1 |
| current at endpoint (road ends at the junction) | unknown | keeps road 1 |
| current only fits broad envelope | unknown | keeps road 1 |

The other four cases agree (both keep the road through plain crossings, and neither revives a road missing from the
loaded tile).

## Questions for firestar

1. Are these five deliberate safety lines for speed limits, i.e. never publish a limit while a rival road is this
   plausible? If so, should road tracking adopt them (at least for the published limit), even if it costs matches?
2. Or would upstream take road tracking (heading, last road, what joins it, a time-based confirmation before a limit
   change) in place of the crossing rule?
3. The 3D drive render now reads mapd's `lanes` for lane counts, so a match that is right for lanes but uncertain
   for the limit is still useful. Is publishing lanes with a held/unknown limit an option?
