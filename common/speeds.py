"""Speeds (target / source time) between (source, target) pairs of matched frames."""

import itertools
import statistics

# a segment this much faster than the typical speed of the pairs is a target
# scene the source lacks, not a speed change: real speed changes between two
# versions are a few percent at most
GAP_SPEED_FACTOR = 1.15
# and at least this much (s) longer in the target: shorter ones are the pairs'
# timing error on short segments
MIN_GAP_S = 0.5


def typical_speed(pairs):
    """Median speed of the segments between pairs."""
    speeds = [(t2 - t1) / (s2 - s1) for (s1, t1), (s2, t2) in itertools.pairwise(pairs)]
    return statistics.median(speeds) if speeds else 1


def is_missing_scene(pair, next_pair, typical, min_gap):
    """Whether the target has a scene the source lacks between two pairs: the
    segment is GAP_SPEED_FACTOR faster than the typical speed and at least min_gap
    longer in the target (in the unit of the pairs)."""
    (source, target), (next_source, next_target) = pair, next_pair
    speed = (next_target - target) / (next_source - source)
    extra = (next_target - target) - (next_source - source) * typical
    return speed > typical * GAP_SPEED_FACTOR and extra >= min_gap


def end_speed(pairs, min_gap=0):
    """Speed to keep after the last pair, until the end.

    It is measured from the last pair back to the first one with no missing scene
    in between: over a few seconds only, the frame timing of two pairs alone would
    put it off by several per mille, and minutes of tail would drift by more than
    a second. Right after a missing scene it is the typical speed."""
    typical = typical_speed(pairs)
    first = len(pairs) - 1
    while first > 0 and not is_missing_scene(
        pairs[first - 1], pairs[first], typical, min_gap
    ):
        first -= 1
    if first == len(pairs) - 1:
        return typical
    (source, target), (last_source, last_target) = pairs[first], pairs[-1]
    return (last_target - target) / (last_source - source)
