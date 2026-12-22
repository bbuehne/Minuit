"""Geometry for the SVG charts on the Insights page, drawn by templates/_insights.html.

Charts are drawn on the server: no front-end library, and they work in the
installed app offline. Colors come from CSS roles (app.css, .viz) so light and
dark each use their own checked steps. Every chart also has a table view, and
each week has a hover target whose <title> names all its values.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from typing import Any

WIDTH, HEIGHT = 640, 200
LEFT, RIGHT, TOP, BOTTOM = 34, 92, 10, 24
LABEL_GAP = 13  # px between end labels so they don't overlap
MAX_X_LABELS = 8


NICE_STEPS = (1, 1.2, 1.6, 2, 2.4, 3, 4, 5, 6, 8, 10)  # each divides into 4 ticks cleanly at 10^k >= 10


def nice_max(value: float) -> int:
    """The axis top: the first of NICE_STEPS x 10^k at or above value (at least 4), so the
    data fills most of the height and the four tick steps stay round numbers."""
    if value <= 4:
        return 4
    power = 10 ** math.floor(math.log10(value))
    for scale in (power, power * 10):
        for step in NICE_STEPS:
            top = step * scale
            if top >= value and float(top).is_integer() and (top / 4).is_integer():
                return int(top)
    return int(math.ceil(value / 4) * 4)  # not reached; a safe top all the same


def _ticks(top: int) -> list[int]:
    return [round(top * k / 4) for k in range(5)]


def _x_positions(n: int) -> list[float]:
    plot = WIDTH - LEFT - RIGHT
    if n == 1:
        return [LEFT + plot / 2]
    return [LEFT + plot * i / (n - 1) for i in range(n)]


def _y(value: float, top: int) -> float:
    return TOP + (HEIGHT - TOP - BOTTOM) * (1 - value / top)


def _x_labels(labels: Sequence[str], xs: Sequence[float]) -> list[dict[str, Any]]:
    step = max(1, math.ceil(len(labels) / MAX_X_LABELS))
    keep = list(range(0, len(labels), step))
    if keep[-1] != len(labels) - 1 and len(labels) > 1:
        keep[-1] = len(labels) - 1  # always show the latest week
    return [{"x": round(xs[i], 1), "text": labels[i]} for i in keep]


def _spread(points: list[dict[str, Any]]) -> None:
    """Move end labels apart vertically, keeping their order, so none overlap."""
    points.sort(key=lambda p: p["label_y"])
    for a, b in itertools.pairwise(points):
        if b["label_y"] - a["label_y"] < LABEL_GAP:
            b["label_y"] = a["label_y"] + LABEL_GAP
    overflow = points[-1]["label_y"] - (HEIGHT - BOTTOM) if points else 0
    if overflow > 0:
        for p in points:
            p["label_y"] -= overflow


def lines(labels: Sequence[str], series: Sequence[dict[str, Any]], tips: Sequence[str]) -> dict[str, Any]:
    """Cumulative lines. series: [{"key", "name", "values"}]; tips: one hover text per week."""
    n = len(labels)
    top = nice_max(max((v for s in series for v in s["values"]), default=0))
    xs = _x_positions(n)
    drawn = []
    for s in series:
        pts = [(xs[i], _y(v, top)) for i, v in enumerate(s["values"])]
        path = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(pts))
        last = s["values"][-1] if s["values"] else 0
        drawn.append({"key": s["key"], "name": s["name"], "path": path, "last": last,
                      "end_x": round(pts[-1][0], 1) if pts else LEFT, "end_y": round(pts[-1][1], 1) if pts else 0,
                      "label_y": (pts[-1][1] if pts else 0) + 4, "single": n == 1})
    _spread(drawn)
    band = (WIDTH - LEFT - RIGHT) / max(n - 1, 1)
    return {
        "width": WIDTH, "height": HEIGHT, "left": LEFT, "right": WIDTH - RIGHT, "bottom": HEIGHT - BOTTOM,
        "ticks": [{"value": t, "y": round(_y(t, top), 1)} for t in _ticks(top)],
        "x_labels": _x_labels(labels, xs),
        "series": drawn,
        "hits": [{"x": round(max(LEFT, x - band / 2), 1), "w": round(band if n > 1 else WIDTH - LEFT - RIGHT, 1),
                  "tip": tips[i]} for i, x in enumerate(xs)],
    }


def columns(labels: Sequence[str], groups: Sequence[Sequence[Sequence[dict[str, Any]]]],
            tips: Sequence[str]) -> dict[str, Any]:
    """Columns per week. groups[i] is week i's bars, side by side; each bar is a list of
    stacked parts [{"key", "value"}], bottom first. A 2px gap splits touching fills."""
    n = len(labels)
    bars_per_week = max((len(g) for g in groups), default=1) or 1
    top = nice_max(max((sum(p["value"] for p in bar) for g in groups for bar in g), default=0))
    plot = WIDTH - LEFT - RIGHT
    band = plot / max(n, 1)
    bar_w = max(2.0, min(28.0, (band * 0.7 - 2 * (bars_per_week - 1)) / bars_per_week))
    rects = []
    for i, group in enumerate(groups):
        center = LEFT + band * (i + 0.5)
        group_w = bars_per_week * bar_w + 2 * (bars_per_week - 1)
        for b, bar in enumerate(group):
            x = center - group_w / 2 + b * (bar_w + 2)
            base = 0.0
            for p in bar:
                if not p["value"]:
                    continue
                y_top, y_base = _y(base + p["value"], top), _y(base, top)
                gap = 2 if base else 0  # the surface gap between stacked parts
                rects.append({"key": p["key"], "x": round(x, 1), "y": round(y_top, 1), "w": round(bar_w, 1),
                              "h": round(max(1.0, y_base - y_top - gap), 1)})
                base += p["value"]
    centers = [LEFT + band * (i + 0.5) for i in range(n)]
    return {
        "width": WIDTH, "height": HEIGHT, "left": LEFT, "right": WIDTH - RIGHT, "bottom": HEIGHT - BOTTOM,
        "ticks": [{"value": t, "y": round(_y(t, top), 1)} for t in _ticks(top)],
        "x_labels": _x_labels(labels, centers),
        "rects": rects,
        "hits": [{"x": round(LEFT + band * i, 1), "w": round(band, 1), "tip": tips[i]} for i in range(n)],
    }


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def for_insights(data: dict[str, Any]) -> dict[str, Any]:
    """The Insights page's three charts from insights.insights(). Periods are days or
    weeks, as the range decides."""
    periods = data["flow"]["periods"]
    labels = [p["label"] for p in periods]
    any_dismissed = data["totals"]["dismissed"] > 0
    series = [{"key": "opened", "name": "Opened", "values": [p["total_opened"] for p in periods]},
              {"key": "resolved", "name": "Resolved", "values": [p["total_resolved"] for p in periods]}]
    if any_dismissed:
        series.append({"key": "dismissed", "name": "Dismissed", "values": [p["total_dismissed"] for p in periods]})
    totals_tips = [
        f"{p['tip']}, running totals: {p['total_opened']} opened, {p['total_resolved']} resolved"
        + (f", {p['total_dismissed']} dismissed" if any_dismissed else "") for p in periods]
    period_tips = [
        f"{p['tip']}: {p['opened']} opened, {p['resolved']} resolved"
        + (f", {p['dismissed']} dismissed" if any_dismissed else "") + f", {p['deferred']} deferred" for p in periods]
    flow_groups = [[[{"key": "opened", "value": p["opened"]}],
                    [{"key": "resolved", "value": p["resolved"]}, {"key": "dismissed", "value": p["dismissed"]}]]
                   for p in periods]

    types = data["types"]
    slot = {t: n + 1 for n, t in enumerate(types["columns"])}
    type_groups = [[[{"key": f"t{slot[t]}", "value": p["counts"][t]} for t in types["columns"]]]
                   for p in types["periods"]]
    type_tips = [f"{p['tip']}: " + (", ".join(f"{p['counts'][t]} {t}" for t in types["columns"] if p["counts"][t])
                                     or "nothing opened") for p in types["periods"]]
    return {
        "totals": lines(labels, series, totals_tips),
        "per_period": columns(labels, flow_groups, period_tips),
        "types": columns([p["label"] for p in types["periods"]], type_groups, type_tips),
        "type_slots": [{"type": t, "key": f"t{slot[t]}"} for t in types["columns"]],
        "any_dismissed": any_dismissed,
    }
