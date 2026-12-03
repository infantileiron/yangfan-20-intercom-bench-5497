from random import Random

from src.business.features import FEATURES, MAIN_BENCH

# Forward bench transforms: a connector's true reading on a touring bench is an
# affine function of its main-bench reading.  The router has to recover this
# from same-connector pairings and compose multi-hop routes back to the main
# bench.
BENCH_TRANSFORMS = {
    "巡A": (1.03, (1.2, 0.28, 0.03, 2.0)),
    "巡B": (0.94, (-0.7, -0.18, -0.02, -1.4)),
    # 巡E is paired with both 主台 and 巡A, giving two qualified routes.  The two
    # fits disagree slightly, which is enough to split the verdict on a
    # connector that sits right on the retest boundary.
    "巡E": (1.00, (0.9, 0.10, 0.02, 1.1)),
}
# 巡C is only paired with 巡A, so it must reach the main bench via 巡A.
BENCH_C_PARENT = "巡A"
BENCH_C_FACTOR = 1.05
BENCH_C_OFFSET = (0.6, 0.10, 0.015, 0.8)
PAIR_NOISE = 0.0008


def record(sample, split, batch, measurements, bench=MAIN_BENCH, connector=""):
    return {
        "sample_id": sample, "connector_id": connector, "split": split,
        "bench": bench, "batch": batch,
        **{key: round(value, 3) for key, value in zip(FEATURES, measurements, strict=True)},
    }


def _forward(bench, main_values, rng, noise=PAIR_NOISE):
    """Map a main-bench reading onto a touring bench, adding a little noise."""
    factor, offset = BENCH_TRANSFORMS[bench]
    values = [factor * value + shift for value, shift in zip(main_values, offset, strict=True)]
    return [round(value * (1 + rng.gauss(0, noise)), 3) for value in values]


def _forward_c(main_values, rng, noise=PAIR_NOISE):
    a = [BENCH_TRANSFORMS[BENCH_C_PARENT][0] * value + shift
         for value, shift in zip(main_values, BENCH_TRANSFORMS[BENCH_C_PARENT][1], strict=True)]
    values = [BENCH_C_FACTOR * value + shift for value, shift in zip(a, BENCH_C_OFFSET, strict=True)]
    return [round(value * (1 + rng.gauss(0, noise)), 3) for value in values]


def _bench_reading(bench, main_values, rng):
    if bench == MAIN_BENCH:
        return [round(value + rng.gauss(0, 0.003), 3) for value in main_values]
    if bench == "巡D":
        # A touring bench with no pairing records: the connector must be held.
        return [round(value * 1.07 + 0.4 + rng.gauss(0, 0.05), 3) for value in main_values]
    if bench == "巡C":
        return _forward_c(main_values, rng)
    return _forward(bench, main_values, rng)


def _sample(rng):
    supply_shift = rng.gauss(0, 1)
    return (
        rng.gauss(21, 2.8), rng.gauss(4.9 + supply_shift * 0.33, 0.55),
        rng.gauss(0.68 + supply_shift * 0.08, 0.13), rng.gauss(31, 3.0),
    )


def _pairings(rng):
    """Same-connector readings on two benches, split into fit and check.

    Three fit pairings per edge are enough for a two-parameter fit; the two
    check pairings per edge are only ever used to validate routes.
    """
    rows = []
    layout = [
        ("主台", "巡A", "PA"),
        ("主台", "巡B", "PB"),
        ("巡A", "巡C", "PC"),
        ("主台", "巡E", "PE"),
        ("巡A", "巡E", "PF"),
    ]
    index = 0
    for left, right, prefix in layout:
        for slot in range(5):
            index += 1
            main_values = _sample(rng)
            split = "pair_fit" if slot < 3 else "pair_check"
            connector = f"IC-{prefix}{index:02}"
            left_values = _bench_reading(left, main_values, rng)
            right_values = _bench_reading(right, main_values, rng)
            if (left, right) == ("巡A", "巡E") and split == "pair_fit":
                # A stale mid-hop calibration on the 巡A→巡E fit.  It stays well
                # inside the error ceiling, but it is enough for the two 巡E
                # routes to split on a connector that sits on the boundary.
                right_values = list(right_values)
                right_values[0] = round(right_values[0] + 0.15, 3)
            rows.append(record(f"{connector}-{left}", split, "IC-PAIR", left_values, left, connector))
            rows.append(record(f"{connector}-{right}", split, "IC-PAIR", right_values, right, connector))
    return rows


def demo_rows():
    rng = Random(20261120)
    reference = []
    for index in range(150):
        tag = "reference" if index < 110 else "validation"
        reference.append(record(f"IC-H{index + 1:03}", tag, "IC-REF" if index < 110 else "IC-HOLD", _sample(rng)))
    # (main-bench reading, source bench).  The first eight stay on the main
    # bench to reproduce the original scenario; the rest come from touring
    # benches so conversion, multi-hop routing and holds are exercised.
    pending_specs = [
        ((21, 4.9, 0.68, 115), MAIN_BENCH),
        ((21, 4.9, 0.68, 31), MAIN_BENCH),
        ((90, 4.9, 0.68, 31), MAIN_BENCH),
        ((23, 16, 0.67, 33), MAIN_BENCH),
        ((19, 4.8, 0.69, 30), MAIN_BENCH),
        ((24, 4.7, 4.4, 31), MAIN_BENCH),
        ((22, 5.1, 0.75, 32), MAIN_BENCH),
        ((20, 5, 0.61, 29), MAIN_BENCH),
        ((22, 5.0, 0.70, 32), "巡A"),
        ((21, 4.9, 0.68, 110), "巡B"),
        ((95, 4.9, 0.68, 31), "巡C"),
        ((22, 5.0, 0.69, 31), "巡D"),
        ((29.8, 5.0, 0.72, 31), "巡E"),
    ]
    pending = []
    for index, (values, bench) in enumerate(pending_specs, 1):
        sample = f"IC-P{index:02}"
        pending.append(record(sample, "pending", "IC-B26", _bench_reading(bench, values, rng), bench, sample))
    return reference + _pairings(rng) + pending
