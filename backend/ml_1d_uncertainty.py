"""Paired publication-day block resampling; descriptive sensitivity only.

No fitting, source access, promotion decision, or application I/O. Calendar gaps
are reported and disable intervals rather than being silently compressed.
"""
from collections import defaultdict
from datetime import date
import math
import random

import ml_1d_scoring as scoring

VERSION = 'daily_paired_moving_block_log_loss_v1'
BLOCK_DAYS = 7
RESAMPLES = 2000
SEED = 568
MINIMUM_DAYS = 2 * BLOCK_DAYS


def _draw_indices(rng, n):
    """Non-circular moving blocks; sample full starts then truncate to n days."""
    indices = []
    while len(indices) < n:
        start = rng.randrange(n - BLOCK_DAYS + 1)
        indices.extend(range(start, start + BLOCK_DAYS))
    return indices[:n]


def _percentile(sorted_values, p):
    position = (len(sorted_values)-1)*p
    low = int(position)
    fraction = position-low
    high = min(low+1, len(sorted_values)-1)
    return sorted_values[low]*(1-fraction) + sorted_values[high]*fraction


def compare(observations, *, candidate, baselines):
    # Reuse exact cohort and probability validation, including unmatched IDs.
    scores = scoring.compare(observations, candidate=candidate, baselines=baselines)
    by_day = defaultdict(list)
    for r in observations:
        by_day[r['publication_day']].append(r)
    days = sorted(by_day)
    gaps = []
    for before, after in zip(days, days[1:]):
        missing = (date.fromisoformat(after)-date.fromisoformat(before)).days-1
        if missing:
            gaps.append(dict(after_day=before, before_day=after, missing_days=missing))
    result = dict(version=VERSION, method='non_circular_moving_block_percentile',
        block_days=BLOCK_DAYS, resamples=RESAMPLES, seed=SEED,
        interval_level=.95, percentile_interpolation='linear_n_minus_one',
        rows=len(observations), publication_days=len(days), first_day=days[0], last_day=days[-1],
        gaps=gaps, missing_calendar_days=sum(g['missing_days'] for g in gaps),
        minimum_days=MINIMUM_DAYS, point_log_loss_improvement=scores['log_loss_improvement'],
        intervals=None, training_ready=False, inference_enabled=False,
        evidence_status='SENSITIVITY_ONLY_NOT_STATISTICAL_OR_TRADING_APPROVAL')
    if gaps:
        result['status'] = 'CALENDAR_GAPS_INTERVAL_UNAVAILABLE'
        return result
    if len(days) < MINIMUM_DAYS:
        result['status'] = 'TOO_FEW_DAYS_INTERVAL_UNAVAILABLE'
        return result
    # Aggregate paired losses within each day before resampling. Every pick in a
    # selected day stays together; busy publication days never gain extra weight.
    deltas = {}
    for name, predictions in baselines.items():
        deltas[name] = [math.fsum(
            math.log(max(scoring.LOG_EPSILON,candidate[r['signal_id']][r['actual']]))
            - math.log(max(scoring.LOG_EPSILON,predictions[r['signal_id']][r['actual']]))
            for r in by_day[day])/len(by_day[day]) for day in days]
    draws = {name: [] for name in baselines}
    rng = random.Random(SEED)  # Local generator; never changes global RNG state.
    for _ in range(RESAMPLES):
        indices = _draw_indices(rng, len(days))
        for name, delta in deltas.items():
            draws[name].append(math.fsum(delta[i] for i in indices)/len(days))
    intervals = {}
    for name, samples in draws.items():
        samples.sort()
        intervals[name] = dict(lower=_percentile(samples,.025), upper=_percentile(samples,.975))
    result.update(status='SENSITIVITY_INTERVAL_AVAILABLE', intervals=intervals,
        overlapping_block_starts=len(days)-BLOCK_DAYS+1,
        complete_nonoverlapping_blocks=len(days)//BLOCK_DAYS,
        limitations=['Intervals are conditional on the supplied fixed predictions; models are not refitted.',
                    'Seven-day blocks and a small number of days cannot guarantee interval coverage.',
                    'Non-circular blocks under-sample edge days; no wrap-around or endpoint correction is applied.',
                    'Intervals are separate descriptive comparisons, not simultaneous multiple-testing guarantees.'])
    return result
