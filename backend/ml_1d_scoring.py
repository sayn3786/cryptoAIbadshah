"""Offline metric primitives for supplied predictions; no fitting or application I/O.

Each publication day has equal total weight, shared among its picks. Scores do
not establish source correctness, profitability, significance or training consent.
"""
from collections import Counter
from datetime import date
import math

CLASSES = ('UP', 'DOWN', 'NEUTRAL')
VERSION = 'daily_equal_day_probability_scores_v1'
LOG_EPSILON = 1e-15


class InvalidScores(ValueError):
    pass


def _cohort(observations):
    if not isinstance(observations, list) or not 1 <= len(observations) <= 10000:
        raise InvalidScores('EXPECTED_1_TO_10000_OBSERVATIONS')
    seen = set()
    for row in observations:
        if not isinstance(row, dict):
            raise InvalidScores('INVALID_OBSERVATION')
        sid, day, actual = (row.get(k) for k in ('signal_id', 'publication_day', 'actual'))
        if not isinstance(sid, str) or not sid.strip() or sid in seen:
            raise InvalidScores('MISSING_OR_DUPLICATE_SIGNAL_ID')
        try:
            if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
                raise ValueError()
        except ValueError:
            raise InvalidScores('INVALID_PUBLICATION_DAY') from None
        if actual not in CLASSES:
            raise InvalidScores('INVALID_ACTUAL_CLASS')
        seen.add(sid)
    return seen, Counter(r['publication_day'] for r in observations)


def _probabilities(values):
    if not isinstance(values, dict) or set(values) != set(CLASSES):
        raise InvalidScores('EXPECTED_THREE_CLASS_PROBABILITIES')
    if any(isinstance(p, bool) or not isinstance(p, (int, float))
           or not math.isfinite(p) or not 0 <= p <= 1 for p in values.values()):
        raise InvalidScores('INVALID_PROBABILITY')
    if not math.isclose(math.fsum(values.values()), 1, rel_tol=0, abs_tol=1e-9):
        raise InvalidScores('PROBABILITIES_MUST_SUM_TO_ONE')
    return values


def score(observations, predictions):
    """Score exact ID-matched predictions. Brier is the unscaled class sum [0,2].

    Log loss clips only the actual-class probability at 1e-15. Argmax ties use
    fixed CLASSES order and are counted. Balanced accuracy is null if any class
    is absent. Calibration uses fixed ten equal-width bins, separately per class.
    """
    ids, days = _cohort(observations)
    if not isinstance(predictions, dict) or set(predictions) != ids:
        raise InvalidScores('PREDICTION_COHORT_MISMATCH')
    losses, briers = [], []
    mass = {c: 0.0 for c in CLASSES}
    correct = {c: 0.0 for c in CLASSES}
    bins = {c: [dict(weight=0.0, probability_sum=0.0, actual_sum=0.0) for _ in range(10)]
            for c in CLASSES}
    ties = 0
    for row in observations:
        sid, actual = row['signal_id'], row['actual']
        p = _probabilities(predictions[sid])
        weight = 1 / (len(days) * days[row['publication_day']])
        losses.append(-weight * math.log(max(LOG_EPSILON, p[actual])))
        briers.append(weight * math.fsum((p[c] - int(c == actual))**2 for c in CLASSES))
        best = max(p.values())
        ties += sum(p[c] == best for c in CLASSES) > 1
        predicted = next(c for c in CLASSES if p[c] == best)
        mass[actual] += weight
        correct[actual] += weight * (predicted == actual)
        for c in CLASSES:
            b = bins[c][min(9, int(p[c] * 10))]
            b['weight'] += weight
            b['probability_sum'] += weight * p[c]
            b['actual_sum'] += weight * (c == actual)
    recalls = {c: correct[c] / mass[c] if mass[c] else None for c in CLASSES}
    calibration = {}
    for c in CLASSES:
        calibration[c] = [dict(bin_lower=i/10, bin_upper=(i+1)/10,
            weight=b['weight'],
            mean_probability=b['probability_sum']/b['weight'] if b['weight'] else None,
            observed_frequency=b['actual_sum']/b['weight'] if b['weight'] else None)
            for i, b in enumerate(bins[c])]
    return dict(version=VERSION, rows=len(observations), publication_days=len(days),
        log_loss=math.fsum(losses), brier_score=math.fsum(briers),
        class_day_weight=mass, class_recall=recalls,
        balanced_accuracy=math.fsum(recalls.values())/3 if all(mass.values()) else None,
        argmax_tie_rows=ties, calibration=calibration,
        training_ready=False, inference_enabled=False)


def compare(observations, *, candidate, baselines):
    """Paired descriptive comparisons only; no CI, significance or promotion gate."""
    if not isinstance(baselines, dict) or not baselines:
        raise InvalidScores('EXPECTED_NAMED_BASELINES')
    if any(not isinstance(name, str) or not name.strip() for name in baselines):
        raise InvalidScores('INVALID_BASELINE_NAME')
    candidate_score = score(observations, candidate)
    baseline_scores = {name: score(observations, p) for name, p in baselines.items()}
    return dict(version=VERSION, candidate=candidate_score, baselines=baseline_scores,
        log_loss_improvement={name: s['log_loss']-candidate_score['log_loss']
                              for name, s in baseline_scores.items()},
        evidence_status='DESCRIPTIVE_ONLY_NO_INFERENCE',
        training_ready=False, inference_enabled=False)
