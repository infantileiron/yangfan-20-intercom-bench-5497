"""Cross-bench conversion routing.

Normal reference and hold-out readings are taken on the main bench.  A pending
connector may arrive from a touring bench whose readings carry a bench-specific
offset; before it is scored it must be converted into main-bench space.

Pairings are the same physical connector measured on two benches.  Pairings in
``pair_fit`` are the only rows used to fit conversions.  Pairings in
``pair_check`` are the verification samples: they never enter any fit and are
used solely to validate a composed route against the route error ceiling.

Routes may hop through intermediate benches (e.g. ``巡C -> 巡A -> 主台``) as
long as every hop was fitted and the composed route passes its checks.  A
route's error is reported as a percentage of that channel's normal-reference
IQR, i.e. ``|converted - truth| / IQR * 100``.
"""

from collections import defaultdict, deque

import numpy as np

from src.business.features import (
    CHANNELS,
    MAIN_BENCH,
    SPLIT_PAIR_CHECK,
    SPLIT_PAIR_FIT,
    bench_of,
    connector_of,
    row_values,
)

DEFAULT_ERROR_LIMIT_PERCENT = 2.0
DEFAULT_MIN_FIT_PAIRS = 2
DEFAULT_MIN_CHECK_PAIRS = 1
DEFAULT_MAX_HOPS = 3

HOLD_NO_ROUTE = "no_valid_route"
HOLD_DISAGREEMENT = "route_disagreement"
HOLD_LABELS = {
    HOLD_NO_ROUTE: "没有合格的换算路线",
    HOLD_DISAGREEMENT: "合格路线分台有分歧",
}


def routing_config(config, error_limit=None):
    """Resolve routing settings, allowing a per-run error ceiling override."""
    config = config or {}
    limit = error_limit
    if limit is None:
        limit = config.get("error_limit_percent", DEFAULT_ERROR_LIMIT_PERCENT)
    return {
        "error_limit_percent": float(limit),
        "min_fit_pairs": int(config.get("min_fit_pairs", DEFAULT_MIN_FIT_PAIRS)),
        "min_check_pairs": int(config.get("min_check_pairs", DEFAULT_MIN_CHECK_PAIRS)),
        "max_hops": int(config.get("max_hops", DEFAULT_MAX_HOPS)),
    }


class Route:
    """One composed affine conversion from a source bench to the main bench."""

    def __init__(self, benches, slope, intercept):
        self.benches = list(benches)
        self.slope = np.asarray(slope, dtype=float)
        self.intercept = np.asarray(intercept, dtype=float)
        self.max_error_percent = None
        self.checks = 0
        self.validation = None
        self.hop_errors = []

    def apply(self, values):
        """Apply the composed per-channel affine conversion to one reading."""
        converted = np.asarray(values, dtype=float)
        return self.slope * converted + self.intercept

    def evidence(self):
        return {
            "route": list(self.benches),
            "route_text": "→".join(self.benches),
            "hops": len(self.benches) - 1,
            "coefficients": {
                key: {
                    "slope": round(float(self.slope[index]), 8),
                    "intercept": round(float(self.intercept[index]), 8),
                }
                for index, key in enumerate(CHANNELS)
            },
            "max_error_percent": round(float(self.max_error_percent or 0.0), 6),
            "check_samples": self.checks,
            "validation": self.validation,
        }


class BenchRouter:
    """Fit bench-to-bench conversions and expose validated routes to the main bench."""

    def __init__(self, rows, settings, scale):
        self.settings = settings
        self.scale = {key: max(float(scale.get(key, 1.0)), 1e-9) for key in CHANNELS}
        self._fit = defaultdict(dict)
        self._check = defaultdict(dict)
        self._collect(rows)
        self._edges = {}
        self._routes = {}
        self._attempts = {}
        self._fit_edges()

    # -- pairing data -----------------------------------------------------
    def _collect(self, rows):
        fit_connectors = set()
        check_connectors = set()
        for row in rows:
            if row["split"] not in (SPLIT_PAIR_FIT, SPLIT_PAIR_CHECK):
                continue
            connector = connector_of(row)
            bench = bench_of(row)
            target = self._fit if row["split"] == SPLIT_PAIR_FIT else self._check
            if bench in target[connector]:
                raise ValueError(f"接头 {connector} 在「{bench}」有多条重复配对记录。")
            values = np.asarray(row_values(row), dtype=float)
            if not np.all(np.isfinite(values)):
                raise ValueError(f"接头 {connector} 的配对读数无效。")
            target[connector][bench] = values
            if row["split"] == SPLIT_PAIR_FIT:
                fit_connectors.add(connector)
            else:
                check_connectors.add(connector)
        overlap = fit_connectors & check_connectors
        if overlap:
            names = "、".join(sorted(overlap)[:5])
            raise ValueError(f"验算件不能参与任何拟合：{names} 同时出现在配对拟合与验算记录中。")

    def _fit_edges(self):
        benches = {MAIN_BENCH}
        for group in (self._fit, self._check):
            for readings in group.values():
                benches.update(readings)
        ordered = sorted(benches)
        for source in ordered:
            for target in ordered:
                if source == target:
                    continue
                pairs = [
                    (readings[source], readings[target])
                    for readings in self._fit.values()
                    if source in readings and target in readings
                ]
                if len(pairs) < self.settings["min_fit_pairs"]:
                    continue
                x = np.asarray([pair[0] for pair in pairs], dtype=float)
                y = np.asarray([pair[1] for pair in pairs], dtype=float)
                slope = []
                intercept = []
                for index in range(len(CHANNELS)):
                    sx = x[:, index]
                    sy = y[:, index]
                    variance = float(np.var(sx))
                    if variance <= 1e-18:
                        slope.append(1.0)
                        intercept.append(float(np.mean(sy - sx)))
                        continue
                    factor = float(np.cov(sx, sy, bias=True)[0, 1] / variance)
                    if not np.isfinite(factor):
                        factor = 1.0
                    slope.append(factor)
                    intercept.append(float(np.mean(sy) - factor * np.mean(sx)))
                self._edges[(source, target)] = {
                    "slope": tuple(slope),
                    "intercept": tuple(intercept),
                    "pairs": len(pairs),
                }

    # -- route discovery --------------------------------------------------
    def _paths(self, source):
        if source == MAIN_BENCH:
            return [[MAIN_BENCH]]
        adjacency = defaultdict(list)
        for (start, target) in sorted(self._edges):
            adjacency[start].append(target)
        hops = max(1, self.settings["max_hops"])
        found = []
        queue = deque([(source, [source])])
        while queue:
            bench, path = queue.popleft()
            if len(path) - 1 >= hops:
                continue
            for target in adjacency.get(bench, []):
                if target in path:
                    continue
                next_path = path + [target]
                if target == MAIN_BENCH:
                    found.append(next_path)
                elif len(next_path) - 1 < hops:
                    queue.append((target, next_path))
        found.sort(key=lambda item: (len(item), item))
        return found

    def _compose(self, path):
        slope = np.ones(len(CHANNELS), dtype=float)
        intercept = np.zeros(len(CHANNELS), dtype=float)
        for source, target in zip(path[:-1], path[1:], strict=True):
            edge = self._edges[(source, target)]
            edge_slope = np.asarray(edge["slope"], dtype=float)
            edge_intercept = np.asarray(edge["intercept"], dtype=float)
            slope = edge_slope * slope
            intercept = edge_slope * intercept + edge_intercept
        return slope, intercept

    def _error(self, predicted, truth):
        worst = 0.0
        for index, key in enumerate(CHANNELS):
            delta = abs(float(predicted[index]) - float(truth[index])) / self.scale[key]
            worst = max(worst, delta)
        return worst * 100

    def _check_pairs(self, left, right):
        return [
            (readings[left], readings[right])
            for readings in self._check.values()
            if left in readings and right in readings
        ]

    def _validate(self, route):
        source = route.benches[0]
        if source == MAIN_BENCH:
            route.max_error_percent = 0.0
            route.checks = 0
            route.validation = "主台读数直接使用"
            return None
        end_to_end = self._check_pairs(source, MAIN_BENCH)
        if len(end_to_end) >= self.settings["min_check_pairs"]:
            worst = max(
                self._error(route.apply(readings), truth)
                for readings, truth in end_to_end
            )
            route.max_error_percent = worst
            route.checks = len(end_to_end)
            route.validation = "端到端验算"
            route.hop_errors = [round(worst, 6)]
            if worst > self.settings["error_limit_percent"]:
                return (
                    f"端到端验算误差 {worst:.3f}% 超过上限 "
                    f"{self.settings['error_limit_percent']:.3f}%"
                )
            return None

        # No end-to-end verification samples: verify every hop separately and
        # compose the errors conservatively (relative errors multiply).
        composed = 1.0
        checks = 0
        hop_errors = []
        for left, right in zip(route.benches[:-1], route.benches[1:], strict=True):
            pairs = self._check_pairs(left, right)
            if len(pairs) < self.settings["min_check_pairs"]:
                return (
                    f"缺少 {left}→{right} 的验算件（{len(pairs)} 条，至少需要 "
                    f"{self.settings['min_check_pairs']} 条）"
                )
            edge = self._edges[(left, right)]
            edge_slope = np.asarray(edge["slope"], dtype=float)
            edge_intercept = np.asarray(edge["intercept"], dtype=float)
            hop_error = max(
                self._error(edge_slope * readings + edge_intercept, truth)
                for readings, truth in pairs
            )
            hop_errors.append(round(hop_error, 6))
            composed *= 1.0 + hop_error / 100.0
            checks += len(pairs)
        worst = (composed - 1.0) * 100.0
        route.max_error_percent = worst
        route.checks = checks
        route.validation = "逐跳验算合成"
        route.hop_errors = hop_errors
        if worst > self.settings["error_limit_percent"]:
            return (
                f"逐跳合成误差 {worst:.3f}% 超过上限 "
                f"{self.settings['error_limit_percent']:.3f}%"
            )
        return None

    def routes_for(self, bench):
        """Return ``(qualified_routes, attempted)`` for a source bench."""
        bench = bench or MAIN_BENCH
        if bench in self._routes:
            return self._routes[bench], self._attempts[bench]
        qualified = []
        attempted = []
        for path in self._paths(bench):
            route = Route(path, *self._compose(path))
            failure = self._validate(route)
            attempted.append({
                "route": list(path),
                "route_text": "→".join(path),
                "hops": len(path) - 1,
                "error_percent": None if route.max_error_percent is None else round(route.max_error_percent, 6),
                "check_samples": route.checks,
                "validation": route.validation,
                "qualified": failure is None,
                "reason": failure,
            })
            if failure is None:
                qualified.append(route)
        qualified.sort(
            key=lambda item: (len(item.benches), item.max_error_percent or 0.0, item.benches)
        )
        self._routes[bench] = qualified
        self._attempts[bench] = attempted
        return qualified, attempted
