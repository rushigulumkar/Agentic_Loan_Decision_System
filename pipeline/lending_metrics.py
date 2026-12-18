"""Default-probability diagnostics and retrospective lending-policy simulations."""
from __future__ import annotations

import numpy as np
from sklearn.metrics import average_precision_score, brier_score_loss, log_loss, roc_auc_score, roc_curve


def _inputs(y, probability, exposure):
    y, probability, exposure = (np.asarray(value, dtype=float) for value in (y, probability, exposure))
    if any(value.ndim != 1 for value in (y, probability, exposure)) or not (len(y) == len(probability) == len(exposure)) or not len(y):
        raise ValueError("Metrics require equally sized, nonempty vectors")
    if not np.isin(y, [0, 1]).all() or not np.isfinite(probability).all() or (probability < 0).any() or (probability > 1).any():
        raise ValueError("Expected binary defaults and finite default probabilities in [0, 1]")
    if not np.isfinite(exposure).all() or (exposure <= 0).any():
        raise ValueError("Exposure must be finite and positive")
    return y.astype(int), probability, exposure


def ratio(numerator, denominator):
    return float(numerator / denominator) if denominator else None


def probability_metrics(y, probability, bins=10):
    y, probability, _ = _inputs(y, probability, np.ones(len(y)))
    two_classes = len(np.unique(y)) == 2
    auc = float(roc_auc_score(y, probability)) if two_classes else None
    ks = None
    if two_classes:
        fpr, tpr, _ = roc_curve(y, probability)
        ks = float(np.max(tpr - fpr))
    reliability, ece = [], 0.0
    assignments = np.minimum((probability * bins).astype(int), bins - 1)
    for index in range(bins):
        selected = assignments == index
        n = int(selected.sum())
        observed = float(y[selected].mean()) if n else None
        predicted = float(probability[selected].mean()) if n else None
        if n:
            ece += n / len(y) * abs(observed - predicted)
        reliability.append({"lower": index / bins, "upper": (index + 1) / bins,
                            "rows": n, "mean_pd": predicted, "observed_default_rate": observed})
    return {"rows": len(y), "defaults": int(y.sum()), "default_rate": float(y.mean()),
            "roc_auc": auc, "gini": None if auc is None else 2 * auc - 1, "ks": ks,
            "average_precision": float(average_precision_score(y, probability)) if two_classes else None,
            "brier_score": float(brier_score_loss(y, probability)),
            "log_loss": float(log_loss(y, np.column_stack([1 - probability, probability]), labels=[0, 1])),
            "ece_uniform_10_bins": float(ece), "reliability": reliability}


def lending_metrics(y, probability, exposure, *, threshold, lgd, margin, approved=None):
    """Approval means PD <= threshold. All denominators are historical booked loans.

    Loss and margin figures are scenarios using fixed LGD/margin assumptions, not
    measured recovery losses, realized profit, or causal impact on all applicants.
    """
    y, probability, exposure = _inputs(y, probability, exposure)
    if not 0 < lgd <= 1 or not 0 <= margin <= 1:
        raise ValueError("Invalid LGD/margin assumptions")
    if threshold is not None and not 0 <= threshold <= 1:
        raise ValueError("Invalid PD threshold")
    policy_available = threshold is not None or approved is not None
    if approved is None:
        approved = np.zeros(len(y), dtype=bool) if threshold is None else probability <= threshold
    approved = np.asarray(approved, dtype=bool)
    if approved.shape != y.shape:
        raise ValueError("Approval mask has the wrong shape")
    n = int(approved.sum())
    accepted_exposure = float(exposure[approved].sum())
    bad = int(y[approved].sum())
    good = int(((y == 0) & approved).sum())
    expected_loss = float((probability[approved] * exposure[approved] * lgd).sum())
    default_exposure = float((y[approved] * exposure[approved]).sum())
    expected_margin = float(((1 - probability[approved]) * exposure[approved] * margin).sum())
    return {"pd_threshold": threshold, "approved": n, "not_approved": len(y) - n,
            "policy_action": "SIMULATED_APPROVAL_POLICY" if policy_available else "MANUAL_REVIEW_REQUIRED",
            "approval_rate": n / len(y), "approved_bad_rate": ratio(bad, n),
            "false_approvals_defaulted": bad,
            "false_rejections_nondefaulted": int((y == 0).sum()) - good if policy_available else None,
            "nondefaulted_not_approved": int((y == 0).sum()) - good,
            "good_capture_rate": ratio(good, int((y == 0).sum())),
            "bad_capture_rate": ratio(int(((y == 1) & ~approved).sum()), int(y.sum())) if policy_available else None,
            "approved_exposure_inr": accepted_exposure, "default_exposure_inr": default_exposure,
            "amount_weighted_bad_rate": ratio(default_exposure, accepted_exposure),
            "expected_loss_inr": expected_loss, "expected_loss_rate": ratio(expected_loss, accepted_exposure),
            "observed_default_loss_proxy_inr": default_exposure * lgd,
            "expected_net_margin_proxy_inr": expected_margin - expected_loss,
            "lgd_assumption": lgd, "margin_assumption": margin}


def select_threshold(y, probability, exposure, policy):
    """Maximize approved count subject to validation bad-rate and volume constraints.

    Score ties stay together. No feasible policy is represented explicitly, rather
    than pretending a reject-all policy satisfies the business objective.
    """
    y, probability, exposure = _inputs(y, probability, exposure)
    order = np.argsort(probability, kind="stable")
    sorted_pd, sorted_y = probability[order], y[order]
    end = np.r_[np.flatnonzero(np.diff(sorted_pd) != 0), len(y) - 1]
    counts, bads = end + 1, np.cumsum(sorted_y)[end]
    selection_limit=policy.max_bad_rate-policy.selection_bad_rate_buffer
    feasible = (counts >= policy.min_approved) & (counts / len(y) >= policy.min_approval_rate) & (bads / counts <= selection_limit)
    threshold = float(sorted_pd[end[np.flatnonzero(feasible)[-1]]]) if feasible.any() else None
    display = set(np.linspace(0, len(end) - 1, min(101, len(end))).astype(int))
    if feasible.any():
        display.add(int(np.flatnonzero(feasible)[-1]))
    curve = [{"pd_threshold": float(sorted_pd[end[j]]), "approved": int(counts[j]),
              "approved_bad_rate": float(bads[j] / counts[j]), "feasible": bool(feasible[j])} for j in sorted(display)]
    return {"status": "FEASIBLE" if threshold is not None else "NO_FEASIBLE_THRESHOLD",
            "selection_bad_rate_limit":selection_limit,
            "objective": "maximum_approval_count_at_validation_bad_rate",
            "threshold": threshold, "constraints": policy.model_dump(), "curve": curve,
            "evaluated_thresholds": len(end), "feasible_thresholds": int(feasible.sum()),
            "lending": lending_metrics(y, probability, exposure, threshold=threshold,
                                       lgd=policy.lgd_assumption, margin=policy.margin_assumption)}


def cluster_intervals(y, probability, exposure, borrower_ids, *, threshold, lgd, margin, samples, seed):
    """Percentile intervals resampling borrowers, keeping their loans together."""
    y, probability, exposure = _inputs(y, probability, exposure)
    borrowers = np.asarray(borrower_ids).astype(str)
    if len(borrowers) != len(y):
        raise ValueError("Borrower IDs do not match metric vectors")
    _, inverse = np.unique(borrowers, return_inverse=True)
    ordering = np.argsort(inverse, kind="stable")
    groups = np.split(ordering, np.cumsum(np.bincount(inverse))[:-1])
    metrics = {name: [] for name in ("roc_auc", "brier_score", "approval_rate", "approved_bad_rate", "expected_loss_rate")}
    rng = np.random.RandomState(seed)
    for _ in range(samples):
        rows = np.concatenate([groups[i] for i in rng.randint(0, len(groups), len(groups))])
        labels, pd_values, amounts = y[rows], probability[rows], exposure[rows]
        quality = probability_metrics(labels, pd_values)
        lending = lending_metrics(labels, pd_values, amounts, threshold=threshold, lgd=lgd, margin=margin)
        for key in metrics:
            value = quality.get(key) if key in quality else lending[key]
            if value is not None:
                metrics[key].append(value)
    return {"method": "borrower_cluster_percentile_bootstrap", "level": 0.95,
            "requested_samples": samples, "borrowers": len(groups),
            "intervals": {key: {"lower": float(np.quantile(values, 0.025)) if values else None,
                                "upper": float(np.quantile(values, 0.975)) if values else None,
                                "valid_samples": len(values)} for key, values in metrics.items()}}
