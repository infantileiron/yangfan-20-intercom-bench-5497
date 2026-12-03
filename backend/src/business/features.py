import numpy as np

FEATURES = {
    "contact_milliohm": "触点电阻",
    "ripple_mv": "电源纹波",
    "dropout_ms": "接触瞬断",
    "shield_milliohm": "屏蔽连续性",
}
CHANNELS = tuple(FEATURES)

# Normal reference and hold-out readings are taken on the main bench.  Pending
# connectors may come back from touring benches and are converted into main
# bench space before scoring.
MAIN_BENCH = "主台"
MAIN_BENCH_ALIASES = {"", "主台", "主", "MAIN", "main"}

SPLIT_REFERENCE = "reference"
SPLIT_VALIDATION = "validation"
SPLIT_PENDING = "pending"
SPLIT_PAIR_FIT = "pair_fit"
SPLIT_PAIR_CHECK = "pair_check"
SPLITS = (SPLIT_REFERENCE, SPLIT_VALIDATION, SPLIT_PENDING, SPLIT_PAIR_FIT, SPLIT_PAIR_CHECK)
PAIR_SPLITS = (SPLIT_PAIR_FIT, SPLIT_PAIR_CHECK)


def canonical_bench(value):
    """Return the canonical bench name, treating a blank value as the main bench."""
    text = (value or "").strip()
    return MAIN_BENCH if text in MAIN_BENCH_ALIASES else text


def bench_of(row):
    return canonical_bench(row.get("bench"))


def connector_of(row):
    """Physical connector identity used to pair readings across benches."""
    text = (row.get("connector_id") or "").strip()
    return text or row["sample_id"]


def row_values(row):
    return [row[key] for key in CHANNELS]


def groups(rows):
    reference = [row for row in rows if row["split"] == SPLIT_REFERENCE]
    validation = [row for row in rows if row["split"] == SPLIT_VALIDATION]
    pending = [row for row in rows if row["split"] == SPLIT_PENDING]
    if len(reference) < 40 or len(validation) < 15 or not pending:
        raise ValueError("至少需要 40 条正常参考记录、15 条正常留出记录和一条待检记录。")
    return reference, validation, pending


def matrix(rows):
    return np.asarray([[row[key] for key in CHANNELS] for row in rows], dtype=float)
