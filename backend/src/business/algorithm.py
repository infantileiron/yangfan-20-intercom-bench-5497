import numpy as np

from src.business.boundary import calibrate
from src.business.conversion import BenchRouter, routing_config
from src.business.dispatch import evaluate
from src.business.features import (
    CHANNELS,
    MAIN_BENCH,
    SPLIT_PAIR_CHECK,
    SPLIT_PAIR_FIT,
    groups,
    matrix,
)
from src.business.profile import PROFILE


def _scale(reference):
    """Channel centre of the main-bench normal reference.

    Route errors are expressed as a percentage of this centre, so the ceiling
    means the same thing on every channel regardless of unit and spread.
    """
    values = matrix(reference)
    centre = np.median(values, axis=0)
    fallback = np.maximum(np.abs(centre), np.std(values, axis=0))
    return {
        key: float(fallback[index] if fallback[index] > 1e-9 else 1.0)
        for index, key in enumerate(CHANNELS)
    }


def _pairing_rows(rows):
    return [row for row in rows if row["split"] in (SPLIT_PAIR_FIT, SPLIT_PAIR_CHECK)]


def _sort_key(row):
    held = row["status"] == "held"
    margin = row["margin"] if row["margin"] is not None else 0.0
    return (held, margin, row["sample_id"])


def analyze(rows, parameter, error_limit=None):
    reference, validation, pending = groups(rows)
    scaler, model, threshold, validation_scores = calibrate(
        matrix(reference), matrix(validation), parameter,
    )
    settings = routing_config(PROFILE.get("routing"), error_limit)
    router = BenchRouter(_pairing_rows(rows), settings, _scale(reference))
    report = [evaluate(row, router, scaler, model, threshold) for row in pending]
    report.sort(key=_sort_key)

    benches = sorted({row["source_bench"] for row in report})
    route_evidence = {}
    route_attempts = {}
    for bench in benches:
        routes, attempted = router.routes_for(bench)
        route_evidence[bench] = [route.evidence() for route in routes]
        route_attempts[bench] = attempted
    held = sum(1 for row in report if row["status"] == "held")
    return {
        "rows": report,
        "threshold": round(threshold, 6),
        "routing": {
            "main_bench": MAIN_BENCH,
            "error_limit_percent": settings["error_limit_percent"],
            "max_hops": settings["max_hops"],
            "min_fit_pairs": settings["min_fit_pairs"],
            "min_check_pairs": settings["min_check_pairs"],
            "benches": benches,
            "held": held,
            "qualified_routes": route_evidence,
            "attempted_routes": route_attempts,
        },
        "metrics": [
            {"label": "正常参考件", "value": len(reference)},
            {"label": "独立正常留出件", "value": len(validation)},
            {"label": "留出告警比例", "value": round(float(np.mean(validation_scores < threshold)), 4)},
            {"label": "支持向量", "value": int(model.support_.size)},
            {"label": "阈值", "value": round(threshold, 6)},
            {"label": "待核接头", "value": held},
            {"label": "换算误差上限 %", "value": settings["error_limit_percent"]},
        ],
    }
