"""Offline checks for cross-bench conversion routing. No DB or Redis needed.

Run from ``backend``::

    PYTHONPATH=. python3 -m unittest discover -s tests -v
"""

import unittest

import numpy as np

from src.business.algorithm import analyze
from src.business.conversion import (
    HOLD_DISAGREEMENT,
    HOLD_NO_ROUTE,
    BenchRouter,
    Route,
    routing_config,
)
from src.business.demo import demo_rows
from src.business.features import CHANNELS, MAIN_BENCH, groups, matrix
from src.business.recompute import recompute_held

SCALE = {key: 10.0 for key in CHANNELS}


def pair(connector, split, bench, values):
    return {
        "sample_id": f"{connector}-{bench}", "connector_id": connector, "split": split,
        "bench": bench, "batch": "PAIR",
        **{key: float(value) for key, value in zip(CHANNELS, values, strict=True)},
    }


def reference_rows(count=60, seed=1):
    rng = np.random.default_rng(seed)
    rows = []
    for index in range(count):
        values = (rng.normal(20, 3), rng.normal(5, 0.6), rng.normal(0.7, 0.1), rng.normal(30, 3))
        rows.append({
            "sample_id": f"R{index:03}", "connector_id": "", "split": "reference", "bench": "",
            "batch": "REF", **{key: value for key, value in zip(CHANNELS, values, strict=True)},
        })
    for index in range(count // 4):
        values = (rng.normal(20, 3), rng.normal(5, 0.6), rng.normal(0.7, 0.1), rng.normal(30, 3))
        rows.append({
            "sample_id": f"V{index:03}", "connector_id": "", "split": "validation", "bench": "",
            "batch": "HOLD", **{key: value for key, value in zip(CHANNELS, values, strict=True)},
        })
    return rows


def pending_row(sample, bench, values):
    return {
        "sample_id": sample, "connector_id": sample, "split": "pending", "bench": bench,
        "batch": "B", **{key: float(value) for key, value in zip(CHANNELS, values, strict=True)},
    }


class RouteMathTests(unittest.TestCase):
    def test_route_applies_composed_coefficients_once(self):
        route = Route([MAIN_BENCH], slope=[2.0] * 4, intercept=[1.0] * 4)
        result = route.apply([1, 1, 1, 1])
        self.assertTrue(np.allclose(result, [3, 3, 3, 3]))

    def test_router_recovers_affine_edge_and_rejects_unchecked_hop(self):
        rows = []
        for index in range(4):
            main_values = [20 + index, 5, 0.7, 30]
            bench_values = [1.5 * value + 2 for value in main_values]
            split = "pair_fit" if index < 3 else "pair_check"
            rows.append(pair(f"C{index}", split, MAIN_BENCH, main_values))
            rows.append(pair(f"C{index}", split, "巡A", bench_values))
        settings = routing_config({"error_limit_percent": 1.0, "min_fit_pairs": 2, "min_check_pairs": 1})
        router = BenchRouter(rows, settings, SCALE)
        routes, attempted = router.routes_for("巡A")
        self.assertTrue(routes, attempted)
        converted = routes[0].apply([1.5 * 20 + 2, 1.5 * 5 + 2, 1.5 * 0.7 + 2, 1.5 * 30 + 2])
        self.assertTrue(np.allclose(converted, [20, 5, 0.7, 30], atol=1e-6))

    def test_check_rows_never_enter_fit(self):
        rows = []
        for index in range(4):
            main_values = [20 + index, 5, 0.7, 30]
            bench_values = [1.5 * value + 2 for value in main_values]
            rows.append(pair(f"C{index}", "pair_fit", MAIN_BENCH, main_values))
            rows.append(pair(f"C{index}", "pair_fit", "巡A", bench_values))
        # A single wild check row must not shift the fitted slope.
        rows.append(pair("OUT", "pair_check", MAIN_BENCH, [20, 5, 0.7, 30]))
        rows.append(pair("OUT", "pair_check", "巡A", [999, 999, 999, 999]))
        settings = routing_config({"error_limit_percent": 100.0, "min_fit_pairs": 2, "min_check_pairs": 1})
        router = BenchRouter(rows, settings, SCALE)
        slope = router._edges[("巡A", MAIN_BENCH)]["slope"][0]
        self.assertAlmostEqual(slope, 1 / 1.5, places=6)

    def test_same_connector_cannot_be_both_fit_and_check(self):
        rows = [
            pair("C1", "pair_fit", MAIN_BENCH, [20, 5, 0.7, 30]),
            pair("C1", "pair_check", "巡A", [32, 9.5, 3.05, 47]),
        ]
        with self.assertRaises(ValueError):
            BenchRouter(rows, routing_config({}), SCALE)

    def test_edge_without_check_pair_is_not_qualified(self):
        rows = []
        for index in range(3):
            main_values = [20 + index, 5, 0.7, 30]
            rows.append(pair(f"C{index}", "pair_fit", MAIN_BENCH, main_values))
            rows.append(pair(f"C{index}", "pair_fit", "巡X", [2 * value + 1 for value in main_values]))
        router = BenchRouter(rows, routing_config({}), SCALE)
        routes, attempted = router.routes_for("巡X")
        self.assertFalse(routes)
        self.assertIn("验算件", attempted[0]["reason"])

    def test_multi_hop_error_composes_conservatively(self):
        rows = []
        for index in range(4):
            main_values = [20 + index, 5, 0.7, 30]
            b_values = [1.1 * value + 1 for value in main_values]
            c_values = [0.9 * value - 1 for value in b_values]
            split = "pair_fit" if index < 3 else "pair_check"
            rows.append(pair(f"C{index}", split, "巡B", b_values))
            rows.append(pair(f"C{index}", split, MAIN_BENCH, main_values))
            rows.append(pair(f"D{index}", split, "巡C", c_values))
            rows.append(pair(f"D{index}", split, "巡B", b_values))
        # Note: 巡C->巡B uses D-connectors, 巡B->主台 uses C-connectors, so the
        # composed 巡C route combines two independently fitted hops.
        router = BenchRouter(rows, routing_config({"error_limit_percent": 50.0}), SCALE)
        routes, attempted = router.routes_for("巡C")
        self.assertTrue(routes, attempted)
        composed = routes[0]
        self.assertEqual(composed.benches, ["巡C", "巡B", MAIN_BENCH])
        self.assertEqual(composed.validation, "逐跳验算合成")
        self.assertGreater(len(composed.hop_errors), 0)


class DemoRoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = analyze(demo_rows(), 10)
        cls.rows = {row["sample_id"]: row for row in cls.result["rows"]}

    def test_main_bench_samples_still_dispatch(self):
        self.assertEqual(self.rows["IC-P01"]["decision"], "屏蔽连续性返检")
        self.assertEqual(self.rows["IC-P02"]["status"], "routine")
        self.assertEqual(self.rows["IC-P03"]["channel"], "contact_milliohm")

    def test_direct_conversion_route(self):
        row = self.rows["IC-P10"]
        self.assertEqual(row["status"], "flagged")
        self.assertEqual(row["route_text"], "巡B→主台")
        self.assertLessEqual(row["route_error_percent"], 3.0)

    def test_multi_hop_route_reaches_main_bench(self):
        row = self.rows["IC-P11"]
        self.assertEqual(row["route_text"], "巡C→巡A→主台")
        self.assertNotEqual(row["status"], "held")

    def test_unpaired_bench_is_held_for_no_route(self):
        row = self.rows["IC-P12"]
        self.assertEqual(row["status"], "held")
        self.assertEqual(row["hold_reason"], HOLD_NO_ROUTE)
        self.assertIn("没有", row["routing_basis"])

    def test_split_routes_are_held_for_disagreement(self):
        row = self.rows["IC-P13"]
        self.assertEqual(row["status"], "held")
        self.assertEqual(row["hold_reason"], HOLD_DISAGREEMENT)
        self.assertGreaterEqual(len(row["route_candidates"]), 2)

    def test_every_row_states_its_basis(self):
        for row in self.result["rows"]:
            self.assertTrue(row["routing_basis"])
            if row["status"] == "held":
                self.assertIsNone(row["route"])
            else:
                self.assertIsNotNone(row["route"])

    def test_error_ceiling_is_enforced(self):
        tight = analyze(demo_rows(), 10, error_limit=0.05)
        rows = {row["sample_id"]: row for row in tight["rows"]}
        self.assertEqual(rows["IC-P10"]["status"], "held")
        self.assertEqual(rows["IC-P10"]["hold_reason"], HOLD_NO_ROUTE)

    def test_without_pairings_main_bench_still_dispatches(self):
        rows = [row for row in demo_rows() if row["split"] in ("reference", "validation", "pending")]
        result = analyze(rows, 10)
        by_id = {row["sample_id"]: row for row in result["rows"]}
        self.assertEqual(by_id["IC-P01"]["status"], "flagged")
        self.assertEqual(by_id["IC-P02"]["status"], "routine")
        self.assertEqual(by_id["IC-P09"]["status"], "held")
        self.assertEqual(by_id["IC-P09"]["hold_reason"], HOLD_NO_ROUTE)


class RecomputeTests(unittest.TestCase):
    def test_recompute_only_touches_held_rows(self):
        rows = demo_rows()
        previous = analyze(rows, 10)
        expected = {row["sample_id"]: row for row in previous["rows"]}
        # Late pairings close 巡D's gap so the held connector can resolve.
        for index in range(4):
            main_values = [20 + index, 5, 0.7, 30]
            bench_values = [1.07 * value + 0.4 for value in main_values]
            split = "pair_fit" if index < 3 else "pair_check"
            rows.append(pair(f"LATE{index}", split, MAIN_BENCH, main_values))
            rows.append(pair(f"LATE{index}", split, "巡D", bench_values))
        recomputed = recompute_held(rows, 10, previous)
        merged = {row["sample_id"]: row for row in recomputed["rows"]}
        self.assertIn("IC-P12", recomputed["recomputed_holds"])
        # Dispatched rows are carried over untouched.
        for sample, row in expected.items():
            if row["status"] != "held":
                self.assertEqual(merged[sample]["status"], row["status"])
                self.assertEqual(merged[sample]["decision"], row["decision"])

    def test_recompute_is_idempotent(self):
        rows = demo_rows()
        previous = analyze(rows, 10)
        first = recompute_held(rows, 10, previous)
        second = recompute_held(rows, 10, first)
        self.assertEqual(
            [(row["sample_id"], row["status"], row["decision"]) for row in first["rows"]],
            [(row["sample_id"], row["status"], row["decision"]) for row in second["rows"]],
        )


if __name__ == "__main__":
    unittest.main()
