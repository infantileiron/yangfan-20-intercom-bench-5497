"""Late pairing intake and pending-hold recomputation.

Pairing records that arrive after a run can be imported as a new dataset
version.  Recomputing a held connector does not create a new handoff: the
existing review on the original run stays authoritative, and only the held
rows are re-evaluated.  A re-run is idempotent — running it again against the
same dataset returns the same result and never queues a second handoff.
"""

from src.business.algorithm import analyze

HELD_STATUS = "held"


def _sort_key(row):
    return (
        row["status"] == HELD_STATUS,
        row["margin"] if row["margin"] is not None else 0.0,
        row["sample_id"],
    )


def recompute_held(rows, parameter, previous_result, error_limit=None):
    """Re-evaluate only the previously held pending rows against new pairings.

    ``rows`` is the newest dataset version.  Rows that were dispatched in the
    previous result are returned untouched, so a late pairing never silently
    re-dispatches an already assigned connector.  The recomputed sample IDs are
    reported for audit; no new handoff is created.
    """
    result = analyze(rows, parameter, error_limit)
    newly = {row["sample_id"]: row for row in result["rows"]}
    merged = []
    recomputed = []
    for row in previous_result["rows"]:
        if row["status"] == HELD_STATUS and row["sample_id"] in newly:
            replacement = newly[row["sample_id"]]
            merged.append(replacement)
            recomputed.append(row["sample_id"])
        else:
            merged.append(row)
    result["rows"] = sorted(merged, key=_sort_key)
    result["routing"]["held"] = sum(1 for row in result["rows"] if row["status"] == HELD_STATUS)
    result["recomputed_holds"] = recomputed
    result["resolved_holds"] = [
        sample for sample in recomputed if newly[sample]["status"] != HELD_STATUS
    ]
    return result
