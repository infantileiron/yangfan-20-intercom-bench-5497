from collections import defaultdict

HELD_STATUS = "held"


def bench_assignments(result):
    """Split the analysis into retest queues, routine connectors, and holds.

    Each retest queue entry carries the routing basis so the receiving bench can
    see how a touring-bench reading was converted (or why it was held).
    """
    queues = defaultdict(list)
    routine = []
    held = []
    for row in result["rows"]:
        if row["status"] == HELD_STATUS:
            held.append({
                "sample_id": row["sample_id"],
                "connector_id": row["connector_id"],
                "batch": row["batch"],
                "source_bench": row["source_bench"],
                "hold_reason": row["hold_reason"],
                "hold_label": row["hold_label"],
                "hold_detail": row["hold_detail"],
                "routing_basis": row["routing_basis"],
                "attempted_routes": row["attempted_routes"],
            })
        elif row["status"] == "flagged":
            queues[row["decision"]].append({
                "sample_id": row["sample_id"],
                "batch": row["batch"],
                "channel": row["channel"],
                "margin": row["margin"],
                "source_bench": row["source_bench"],
                "route_text": row["route_text"],
                "route_error_percent": row["route_error_percent"],
                "routing_basis": row["routing_basis"],
            })
        else:
            routine.append(row["sample_id"])
    return {
        "retest_queues": dict(queues),
        "routine_samples": routine,
        "held_samples": held,
        "samples": result["rows"],
        "score_threshold": result["threshold"],
        "routing": result.get("routing", {}),
    }
