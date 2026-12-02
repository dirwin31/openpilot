package main

import (
	"errors"
	"math"
	"time"

	"pfeifer.dev/mapd/cereal/custom"
	"pfeifer.dev/mapd/cereal/log"
	"pfeifer.dev/mapd/maps"
	m "pfeifer.dev/mapd/math"
	ms "pfeifer.dev/mapd/settings"
	"pfeifer.dev/mapd/utils"
)

type CurrentWay struct {
	Way               maps.Way
	Distance          maps.DistanceResult
	OnWay             maps.OnWayResult
	StartPosition     m.Position
	EndPosition       m.Position
	ConfidenceCounter int
	LastChangeTime    time.Time
	StableDistance    float32
	SelectionType     custom.WaySelectionType
	// LimitWithheld: the road is matched, but a rival road is too plausible to publish its speed limit
	// (upstream's crossing rule, 122d1825e9, applied to the limit only).
	LimitWithheld bool
	maxSpeed      utils.Curry[float64]
}

func (w *CurrentWay) _maxSpeed() float64 {
	maxSpeed := w.Way.MaxSpeed()
	if w.OnWay.IsForward && w.Way.MaxSpeedForward() > 0 {
		maxSpeed = w.Way.MaxSpeedForward()
	} else if !w.OnWay.IsForward && w.Way.MaxSpeedBackward() > 0 {
		maxSpeed = w.Way.MaxSpeedBackward()
	}
	return maxSpeed
}

func (w *CurrentWay) MaxSpeed() float64 {
	return w.maxSpeed.Value(w._maxSpeed)
}

// the raw maxspeed:conditional tag for the direction of travel
func (w *CurrentWay) ConditionalMaxSpeedRaw() string {
	return w.Way.ConditionalMaxSpeedRaw(w.OnWay.IsForward)
}

// MaxSpeed with an applying conditional speed limit folded in when
// conditional speed limit control is enabled. Not memoized because the
// applying rule changes with the time of day.
func (w *CurrentWay) EffectiveMaxSpeed() float64 {
	if ms.Settings.ConditionalSpeedLimitControlEnabled {
		rules := w.Way.ConditionalSpeedRules(w.OnWay.IsForward)
		if conditional := maps.ConditionalSpeedAt(rules, time.Now()); conditional > 0 {
			return conditional
		}
	}
	return w.MaxSpeed()
}

// ErrAmbiguousWay means the loaded-tile candidates do not support keeping
// the current road or choosing a unique match.
var ErrAmbiguousWay = errors.New("multiple plausible road IDs")

// plausibleLoadedWays considers every way in the current tile before sticky or
// predicted selection. A conservative existing OnWay(..., 2) envelope admits
// candidates; direction/one-way constraints are applied inside OnWay. Duplicate
// records for the same OSM way ID do not create artificial ambiguity.
func plausibleLoadedWays(offlineMaps *maps.Offline, location log.GpsLocationData) []maps.Way {
	if offlineMaps == nil || !offlineMaps.Loaded {
		return nil
	}
	ways := make([]maps.Way, 0, 2)
	seen := make(map[int64]struct{})
	// The grid lists, in tile order, every way that could pass OnWay here.
	candidates, indexed := offlineMaps.WaysNear(m.NewPosition(location.Latitude(), location.Longitude()))
	count := len(candidates)
	if !indexed {
		count = offlineMaps.Ways.Len()
	}
	for c := range count {
		i := c
		if indexed {
			i = int(candidates[c])
		}
		if !offlineMaps.WayMayMatch(i, location, 2) {
			continue
		}
		way := offlineMaps.Ways.At(i)
		if way.Id() <= 0 || way.Nodes.Len() < 2 {
			continue
		}
		if _, exists := seen[way.Id()]; exists {
			continue
		}
		onWay, err := way.OnWay(location, 2)
		if err != nil || !onWay.OnWay {
			continue
		}
		seen[way.Id()] = struct{}{}
		ways = append(ways, way)
	}
	return ways
}

// GetCurrentWay matches the fix to one road. When it cannot, a car too slow
// for its heading to count keeps the road it was tracked on while beside it.
func GetCurrentWay(currentWay CurrentWay, nextWays []maps.NextWayResult, offlineMaps *maps.Offline, location log.GpsLocationData, track *roadTrack, fixMonoTime uint64) (CurrentWay, error) {
	tracking := track.usable(fixMonoTime)
	way, err := matchWay(currentWay, nextWays, offlineMaps, location, track, tracking, fixMonoTime)
	if err == nil || !tracking {
		return way, err
	}
	held, onWay, ok := track.heldWhileSlow(offlineMaps, location)
	if !ok {
		return way, err
	}
	track.held = true
	start, end := held.GetStartEnd(onWay.IsForward)
	selection, confidence, lastChange := custom.WaySelectionType_extended, 1, time.Now()
	if currentWay.Way.Nodes.Len() > 1 && currentWay.Way.Id() == held.Id() {
		selection, confidence, lastChange = custom.WaySelectionType_current, currentWay.ConfidenceCounter+1, currentWay.LastChangeTime
	}
	// The road is held only because matching failed, so the limit follows the crossing rule here too.
	candidates := plausibleLoadedWays(offlineMaps, location)
	limitSelection := custom.WaySelectionType_fail
	if selection == custom.WaySelectionType_current {
		// Upstream's "current" also needs the fix inside the road's narrow envelope and short of either end.
		narrow, err := held.OnWay(location, held.DistanceMultiplier())
		if err == nil && narrow.OnWay && narrow.Distance.LinePosition.T != 0 && narrow.Distance.LinePosition.T != 1 {
			limitSelection = selection
		}
	}
	limitWithheld := len(candidates) > 1 && crossingRuleWithholdsLimit(candidates, held, limitSelection, location)
	return CurrentWay{Way: held, Distance: onWay.Distance, OnWay: onWay, StartPosition: start, EndPosition: end,
		ConfidenceCounter: confidence, LastChangeTime: lastChange, StableDistance: onWay.Distance.Distance, SelectionType: selection,
		LimitWithheld: limitWithheld}, nil
}

func matchWay(currentWay CurrentWay, nextWays []maps.NextWayResult, offlineMaps *maps.Offline, location log.GpsLocationData, track *roadTrack, tracking bool, fixMonoTime uint64) (CurrentWay, error) {
	candidates := plausibleLoadedWays(offlineMaps, location)
	if len(candidates) == 0 {
		return CurrentWay{SelectionType: custom.WaySelectionType_fail}, errors.New("no plausible loaded-tile way")
	}
	// Use the loaded tile's representation, even when a prior sticky way has the
	// same ID. This prevents an old tile's geometry/limit from being republished.
	way := candidates[0]
	if len(candidates) > 1 {
		resolved, limit, ok, keep := resolveWay(candidates, location, track, tracking)
		if keep && !ok {
			track.unsure = true
			track.touch(fixMonoTime)
		}
		// A road with no history, one that changes the limit, or one after a near tie needs a second fix.
		if !ok {
			track.pending = 0
		}
		if ok && (!tracking || track.unsure || math.Abs(limit-track.limit) > trackLimitTolerance) && !track.confirmed(resolved.Id(), fixMonoTime) {
			if tracking {
				track.touch(fixMonoTime)
			}
			ok = false
		}
		if !ok {
			return CurrentWay{SelectionType: custom.WaySelectionType_fail}, ErrAmbiguousWay
		}
		way = resolved
	}
	onWay, err := way.OnWay(location, 2)
	if err != nil || !onWay.OnWay {
		return CurrentWay{SelectionType: custom.WaySelectionType_fail}, errors.New("sole way lost geographic match")
	}
	selection := custom.WaySelectionType_fail
	confidence := 1
	lastChange := time.Now()
	stableDistance := onWay.Distance.Distance
	narrow, narrowErr := way.OnWay(location, way.DistanceMultiplier())
	sameCurrent := currentWay.Way.Nodes.Len() > 1 && currentWay.Way.Id() == way.Id()
	if sameCurrent {
		lastChange = currentWay.LastChangeTime
		if narrowErr == nil && narrow.OnWay && narrow.Distance.LinePosition.T != 0 && narrow.Distance.LinePosition.T != 1 {
			selection = custom.WaySelectionType_current
			confidence = currentWay.ConfidenceCounter + 1
			onWay = narrow
		}
	}
	limitWithheld := len(candidates) > 1 && crossingRuleWithholdsLimit(candidates, way, selection, location)
	if selection == custom.WaySelectionType_fail && narrowErr == nil && narrow.OnWay {
		for _, next := range nextWays {
			if next.Way.Nodes.Len() > 1 && next.Way.Id() == way.Id() {
				selection = custom.WaySelectionType_predicted
				onWay = narrow
				break
			}
		}
	}
	if selection == custom.WaySelectionType_fail && narrowErr == nil && narrow.OnWay {
		selection = custom.WaySelectionType_possible
		onWay = narrow
	}
	if selection == custom.WaySelectionType_fail && sameCurrent {
		selection = custom.WaySelectionType_extended
		confidence = currentWay.ConfidenceCounter
		stableDistance = currentWay.StableDistance
	}
	if selection == custom.WaySelectionType_fail {
		return CurrentWay{SelectionType: custom.WaySelectionType_fail}, errors.New("sole broad-envelope way failed selection threshold")
	}
	start, end := way.GetStartEnd(onWay.IsForward)
	return CurrentWay{Way: way, Distance: onWay.Distance, OnWay: onWay,
		StartPosition: start, EndPosition: end, ConfidenceCounter: confidence,
		LastChangeTime: lastChange, StableDistance: stableDistance,
		SelectionType: selection, LimitWithheld: limitWithheld}, nil
}

// crossingRuleWithholdsLimit is upstream's crossing rule (122d1825e9), applied to the published speed limit only:
// with several plausible roads, the limit is shown only while the car stays on the road it was already on, heading
// along it, and every other plausible road crosses it rather than running alongside.
func crossingRuleWithholdsLimit(candidates []maps.Way, way maps.Way, selection custom.WaySelectionType, location log.GpsLocationData) bool {
	if selection != custom.WaySelectionType_current {
		return true
	}
	for _, candidate := range candidates {
		if candidate.Id() == way.Id() {
			continue
		}
		alignment, err := candidate.BearingAlignment(location)
		if err != nil || !(alignment >= 0.7) {
			return true
		}
	}
	alignment, err := way.BearingAlignment(location)
	return err != nil || !(alignment <= 0.5)
}

func NextWays(location log.GpsLocationData, currentWay CurrentWay, offlineMaps *maps.Offline, isForward bool) ([]maps.NextWayResult, error) {
	nextWays := []maps.NextWayResult{}
	dist := float32(0.0)
	wayIdx := currentWay.Way
	forward := isForward
	startPos := m.NewPosition(location.Latitude(), location.Longitude())
	for dist < ms.MIN_WAY_DIST {
		d, err := wayIdx.DistanceToEnd(startPos, forward)
		if err != nil || d <= 0 {
			break
		}
		dist += d
		nw, err := wayIdx.NextWay(offlineMaps, forward)
		if err != nil {
			break
		}
		nextWays = append(nextWays, nw)
		wayIdx = nw.Way

		startPos = nw.StartPosition
		forward = nw.IsForward
	}

	if len(nextWays) == 0 {
		nextWay, err := currentWay.Way.NextWay(offlineMaps, isForward)
		if err != nil {
			return []maps.NextWayResult{}, err
		}
		nextWays = append(nextWays, nextWay)
	}

	return nextWays, nil
}
