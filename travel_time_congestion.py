"""Standalone road travel-time observations; times are caller-supplied seconds.

Only traffic waits belong in wait tracking. Completed traversals may subtract
scheduled dwell and impact-recovery time before contributing a sample. Callers
must clear a vehicle's waits when it leaves a road or is no longer observed.
Expired observations and stopped waits are pruned as simulation time advances.
"""

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class TravelTime:
    seconds: float
    source: str
    age: float
    confidence: float
    congested: bool


@dataclass
class _Observation:
    seconds: float
    at: float
    confidence: float


@dataclass
class _Wait:
    started: float | None
    accumulated: float
    updated: float


def _number(value: float, name: str, *, positive: bool = False) -> float:
    try:
        valid = (not isinstance(value, bool) and isinstance(value, (int, float))
                 and math.isfinite(value) and value >= 0 and (not positive or value > 0))
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f"{name} must be a {'positive' if positive else 'non-negative'} finite number")
    return float(value)


class TravelTimeCongestion:
    """Keep independent directed-road observations and hysteretic congestion states.

    All calls must use nondecreasing simulation timestamps. A query returns None
    when no fresh evidence exists, rather than inventing a free-flow observation.
    """

    def __init__(self, *, expiry: float = 120, smoothing: float = .5,
                 enter_ratio: float = 1.5, exit_ratio: float = 1.2):
        self.expiry = _number(expiry, "expiry", positive=True)
        self.smoothing = _number(smoothing, "smoothing", positive=True)
        self.enter_ratio = _number(enter_ratio, "enter_ratio", positive=True)
        self.exit_ratio = _number(exit_ratio, "exit_ratio", positive=True)
        if self.smoothing > 1 or self.exit_ratio >= self.enter_ratio:
            raise ValueError("smoothing must be at most 1 and exit_ratio below enter_ratio")
        self._time = 0.0
        self._measured: dict[object, _Observation] = {}
        self._estimated: dict[object, _Observation] = {}
        self._waits: dict[tuple[object, object], _Wait] = {}
        self._congested: dict[object, tuple[bool, float]] = {}
        self._next_prune = self.expiry
        self.revision = 0

    def _advance(self, now: float) -> float:
        now = _number(now, "now")
        if now < self._time:
            raise ValueError("timestamps must be nondecreasing")
        if now >= self._next_prune:
            for observations in (self._measured, self._estimated):
                for road, observation in list(observations.items()):
                    if now - observation.at >= self.expiry:
                        del observations[road]
            for key, wait in list(self._waits.items()):
                if wait.started is None and now - wait.updated >= self.expiry:
                    del self._waits[key]
            for road, (_, updated) in list(self._congested.items()):
                if now - updated >= self.expiry:
                    del self._congested[road]
            self._next_prune = now + self.expiry
        self._time = now
        return now

    def observe(self, road: object, seconds: float, now: float, *,
                excluded: float = 0) -> None:
        """Record one completed traversal, excluding non-traffic delay."""
        seconds = _number(seconds, "seconds", positive=True)
        excluded = _number(excluded, "excluded")
        if excluded >= seconds:
            raise ValueError("excluded time must be less than traversal time")
        now = self._advance(now)
        seconds -= excluded
        previous = self._measured.get(road)
        if previous is not None and now - previous.at < self.expiry:
            seconds = self.smoothing * seconds + (1 - self.smoothing) * previous.seconds
        self._measured[road] = _Observation(seconds, now, 1.0)
        self.revision += 1

    def estimate(self, road: object, seconds: float, now: float, *,
                 confidence: float) -> None:
        """Record an aggregate estimate, never a fabricated measured journey."""
        seconds = _number(seconds, "seconds", positive=True)
        confidence = _number(confidence, "confidence", positive=True)
        if confidence > 1:
            raise ValueError("confidence must be at most 1")
        now = self._advance(now)
        previous = self._estimated.get(road)
        if previous is not None and now - previous.at < self.expiry:
            seconds = self.smoothing * seconds + (1 - self.smoothing) * previous.seconds
        self._estimated[road] = _Observation(seconds, now, confidence)
        self.revision += 1

    def start_wait(self, road: object, vehicle: object, now: float) -> None:
        """Start or resume a traffic wait without losing earlier stopped waits."""
        key = (road, vehicle)
        wait = self._waits.get(key)
        if wait is not None and wait.started is not None:
            raise ValueError("vehicle is already waiting on this road")
        now = self._advance(now)
        if wait is None or (wait.started is None and now - wait.updated >= self.expiry):
            self._waits[key] = _Wait(now, 0.0, now)
        else:
            wait.started = now
            wait.updated = now
        self.revision += 1

    def stop_wait(self, road: object, vehicle: object, now: float) -> None:
        """Stop the clock while retaining accumulated traffic delay."""
        key = (road, vehicle)
        wait = self._waits.get(key)
        if wait is None or wait.started is None:
            raise ValueError("vehicle is not waiting on this road")
        now = self._advance(now)
        wait.accumulated += now - wait.started
        wait.started = None
        wait.updated = now
        self.revision += 1

    def clear_wait(self, road: object, vehicle: object) -> None:
        if self._waits.pop((road, vehicle), None) is not None:
            self.revision += 1

    def get(self, road: object, free_flow: float, now: float) -> TravelTime | None:
        """Return the freshest usable evidence with age, confidence and state.

        Completed measurements take precedence over estimates. A wait supplies a
        conservative free-flow-plus-delay lower bound, not an extra penalty on
        top of a completed sample that may already include the same delay.
        """
        free_flow = _number(free_flow, "free_flow", positive=True)
        now = self._advance(now)
        result = None
        for source, observations in (("measured", self._measured),
                                     ("estimated", self._estimated)):
            observation = observations.get(road)
            if observation is not None:
                age = now - observation.at
                if age < self.expiry:
                    result = (observation.seconds, source, age,
                              observation.confidence * (1 - age / self.expiry))
                    break
                del observations[road]
        for key, wait in list(self._waits.items()):
            if key[0] != road:
                continue
            age = 0.0 if wait.started is not None else now - wait.updated
            if age >= self.expiry:
                del self._waits[key]
                continue
            delay = wait.accumulated + (now - wait.started if wait.started is not None else 0)
            if delay > 0 and (result is None or free_flow + delay > result[0]):
                result = (free_flow + delay, "wait", age, .8 * (1 - age / self.expiry))
        if result is None:
            self._congested.pop(road, None)
            return None
        seconds, source, age, confidence = result
        state = self._congested.get(road)
        was_congested = state is not None and now - state[1] < self.expiry and state[0]
        effective_seconds = free_flow + max(0.0, seconds - free_flow) * confidence
        ratio = effective_seconds / free_flow
        congested = ratio > self.exit_ratio if was_congested else ratio >= self.enter_ratio
        self._congested[road] = (congested, now)
        return TravelTime(seconds, source, age, confidence, congested)
