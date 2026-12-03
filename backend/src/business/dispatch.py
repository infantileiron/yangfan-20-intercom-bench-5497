"""Assign pending connectors to retest benches after bench conversion.

A pending reading is scored in main-bench space.  When a connector arrives from
another touring bench, every qualified route is used to convert it and the
resulting disposition is compared.  If the qualified routes disagree on the
assignment, the connector is held for verification instead of being dispatched.
"""

from src.business.conversion import (
    HOLD_DISAGREEMENT,
    HOLD_LABELS,
    HOLD_NO_ROUTE,
)
from src.business.features import CHANNELS, MAIN_BENCH, bench_of, connector_of, row_values
from src.business.recommendations import disposition


def _blank(row, bench):
    return {
        "sample_id": row["sample_id"],
        "connector_id": connector_of(row),
        "batch": row["batch"],
        "source_bench": bench,
        "sample_origin": row["split"],
        "score": None,
        "margin": None,
        "status": "held",
        "channel": None,
        "channel_label": None,
        "decision": "待核",
        "robust_deviation": None,
        "hold_reason": None,
        "hold_label": None,
        "hold_detail": None,
        "route": None,
        "route_text": None,
        "route_error_percent": None,
        "routing_basis": None,
        "attempted_routes": [],
        "route_candidates": [],
        "converted_readings": None,
    }


def _held(row, bench, reason, detail, attempted_routes):
    item = _blank(row, bench)
    item.update({
        "hold_reason": reason,
        "hold_label": HOLD_LABELS[reason],
        "hold_detail": detail,
        "routing_basis": f"{HOLD_LABELS[reason]}：{detail}",
        "attempted_routes": attempted_routes,
    })
    return item


def _evaluate(route, row, scaler, model, threshold):
    converted = route.apply(row_values(row))
    standardized = scaler.transform(converted.reshape(1, -1))[0]
    score = float(model.decision_function(standardized.reshape(1, -1))[0])
    return {
        "route": route,
        "converted": converted,
        "score": score,
        "threshold": threshold,
        "disposition": disposition(score, threshold, standardized),
    }


def _assigned(row, bench, chosen, alternatives):
    route = chosen["route"]
    error = round(float(route.max_error_percent or 0.0), 6)
    if bench == MAIN_BENCH:
        basis = "主台读数直接使用，无需换算"
    else:
        basis = f"按路线 {'→'.join(route.benches)} 换算，最大验算误差 {error}%"
        if alternatives:
            basis += f"；共 {len(alternatives) + 1} 条合格路线分台一致"
    result = chosen["disposition"]
    item = _blank(row, bench)
    item.update({
        "score": round(chosen["score"], 6),
        "margin": round(chosen["score"] - chosen["threshold"], 6),
        "status": result["status"],
        "channel": result["channel"],
        "channel_label": result["channel_label"],
        "decision": result["decision"],
        "robust_deviation": result["robust_deviation"],
        "route": list(route.benches),
        "route_text": "→".join(route.benches),
        "route_error_percent": error,
        "routing_basis": basis,
        "route_candidates": [
            {
                "route_text": "→".join(item["route"].benches),
                "max_error_percent": round(float(item["route"].max_error_percent or 0.0), 6),
                "status": item["disposition"]["status"],
                "decision": item["disposition"]["decision"],
            }
            for item in alternatives
        ],
        "converted_readings": {
            key: round(float(value), 6)
            for key, value in zip(CHANNELS, chosen["converted"], strict=True)
        },
    })
    return item


def evaluate(row, router, scaler, model, threshold):
    """Return a full result row: either dispatched or held for verification."""
    bench = bench_of(row)
    routes, attempted = router.routes_for(bench)
    if not routes:
        detail = "；".join(
            f"{item['route_text']}: {item['reason']}"
            for item in attempted
        ) or "没有可用的跨台配对换算"
        return _held(row, bench, HOLD_NO_ROUTE, detail, attempted)
    evaluations = [_evaluate(route, row, scaler, model, threshold) for route in routes]
    signatures = {
        (item["disposition"]["status"], item["disposition"]["decision"])
        for item in evaluations
    }
    if len(signatures) > 1:
        detail = "；".join(
            f"{'→'.join(item['route'].benches)} 判为 {item['disposition']['decision']}"
            for item in evaluations
        )
        held = _held(row, bench, HOLD_DISAGREEMENT, detail, attempted)
        held["route_candidates"] = [
            {
                "route_text": "→".join(item["route"].benches),
                "max_error_percent": round(float(item["route"].max_error_percent or 0.0), 6),
                "status": item["disposition"]["status"],
                "decision": item["disposition"]["decision"],
            }
            for item in evaluations
        ]
        return held
    best, *rest = evaluations
    return _assigned(row, bench, best, rest)
