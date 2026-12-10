"""Model catalogue and the pure formatting/aggregation glue behind the "Models" tab.

Rows come from the service's metrics module (see service_api.py). Field names are read
tolerantly (normalize_call) because the metrics store is owned by the service. Nothing
here ever handles prompts or the API key.
"""
from __future__ import annotations

import csv
import datetime as _dt
import math
from dataclasses import dataclass
from typing import Iterable, Optional

OFFLINE = "offline"


@dataclass(frozen=True)
class Model:
    label: str
    id: str
    usd_in_per_mtok: Optional[float]
    usd_out_per_mtok: Optional[float]


MODELS = (
    Model("Opus 5.5", "claude-opus-5-5", 4.0, 20.0),
    Model("Sonnet 5.5", "claude-sonnet-5-5", 2.0, 10.0),
    Model("Haiku 5.5", "claude-haiku-5-5", 0.10, 0.50),
    Model("Offline (no AI)", OFFLINE, None, None),
)
DEFAULT_MODEL = MODELS[0].id
BY_ID = {m.id: m for m in MODELS}

FAILURE_TYPES = ("invalid_output", "refusal", "timeout", "api_error")
_FAILURE_ALIASES = {
    "invalid": "invalid_output", "invalid_output": "invalid_output", "validation": "invalid_output",
    "schema": "invalid_output", "parse_error": "invalid_output",
    "refusal": "refusal", "refused": "refusal",
    "timeout": "timeout", "timed_out": "timeout", "deadline": "timeout",
    "api_error": "api_error", "error": "api_error", "http_error": "api_error", "rate_limit": "api_error",
    "auth": "api_error", "network": "api_error",
}


def _money(x: float) -> str:
    return f"${x:g}" if x >= 1 else f"${x:.2f}"


def dropdown_label(m: Model) -> str:
    if m.usd_in_per_mtok is None:
        return f"{m.label} - free, runs on this PC"
    return f"{m.label} - {_money(m.usd_in_per_mtok)} / {_money(m.usd_out_per_mtok)} per million tokens (in/out)"


def model_from_label(label: str) -> Model:
    for m in MODELS:
        if label == dropdown_label(m) or label == m.label:
            return m
    raise KeyError(label)


def model_label(model_id: Optional[str]) -> str:
    m = BY_ID.get(model_id or "")
    return m.label if m else (model_id or "?")


def cost_usd(model_id: str, tokens_in: float, tokens_out: float) -> Optional[float]:
    m = BY_ID.get(model_id)
    if m is None or m.usd_in_per_mtok is None:
        return 0.0 if model_id == OFFLINE else None
    return (tokens_in * m.usd_in_per_mtok + tokens_out * m.usd_out_per_mtok) / 1e6


# --------------------------------------------------------------------------- rows

def _first(row: dict, *keys, default=None):
    for k in keys:
        if k in row and row[k] is not None:
            return row[k]
    return default


def _time(v) -> Optional[_dt.datetime]:
    if v is None:
        return None
    if isinstance(v, _dt.datetime):
        return v if v.tzinfo else v.astimezone()
    if isinstance(v, (int, float)):
        return _dt.datetime.fromtimestamp(v / 1000 if v > 1e11 else v).astimezone()
    try:
        t = _dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return t if t.tzinfo else t.astimezone()
    except ValueError:
        return None


def failure_type(outcome: str) -> Optional[str]:
    return _FAILURE_ALIASES.get((outcome or "").lower())


def normalize_call(row: dict) -> dict:
    """One metrics row (genesis_service.metrics.recent) -> the fields the Models tab uses."""
    outcome = str(_first(row, "outcome", "status", "result", default="")).lower()
    model = _first(row, "model", "model_id", default=OFFLINE)
    tin = _first(row, "inputTokens", "tokens_in", "input_tokens")
    tout = _first(row, "outputTokens", "tokens_out", "output_tokens")
    cost = _first(row, "costUsd", "cost_usd", "cost")
    if cost is None and tin is not None and tout is not None:
        cost = cost_usd(model, tin, tout)
    validation = str(_first(row, "validation", default="") or "").lower()
    failure = failure_type(outcome)
    if failure is None and outcome == "ok" and validation not in ("", "pass"):
        failure = "invalid_output"  # model answered, local validation rejected it
    if failure is None and outcome not in ("ok", "approved", "committed", "success", ""):
        failure = "api_error"
    approved = _first(row, "approved")
    return {
        "time": _time(_first(row, "ts", "time", "timestamp", "started_at")),
        "action": _first(row, "action", "role", default="") or "",
        "model": model,
        "outcome": outcome,
        "ok": failure is None,
        "failure": failure,
        "latency_ms": _first(row, "latencyMs", "latency_ms", "duration_ms"),
        "tokens_in": tin, "tokens_out": tout, "cost_usd": cost,
        "score": _first(row, "fitnessScore", "score", "fitness"),
        "approved": bool(approved) if approved is not None else outcome in ("approved", "committed"),
        "committed": bool(_first(row, "committed", default=outcome == "committed")),
        "rating": _first(row, "rating", "value"),
    }


def summary_to_agg(summary: dict) -> dict[str, dict]:
    """genesis_service.metrics.summary() -> the per-model dict used by the table and charts."""
    out: dict[str, dict] = {}
    per = (summary or {}).get("models", {}) or {}
    order = [m.id for m in MODELS]
    for model in sorted(per, key=lambda m: order.index(m) if m in order else 99):
        s = per[model]
        fails = {t: 0 for t in FAILURE_TYPES}
        for key, n in (s.get("failures") or {}).items():
            base = str(key).split(":", 1)[0].lower()
            t = "invalid_output" if base == "validation_failed" else (failure_type(base) or "api_error")
            fails[t] += int(n)
        jobs = s.get("jobs") or 0
        rate = s.get("approvalRate")
        approved = round(rate * jobs) if rate is not None and jobs else 0
        total = s.get("totalCostUsd")
        out[model] = {
            "model": model, "label": model_label(model), "calls": int(s.get("calls") or 0),
            "success_rate": s.get("successRate"), "failures": fails,
            "p50_ms": s.get("latencyMsP50"), "p95_ms": s.get("latencyMsP95"),
            "avg_tokens_in": s.get("avgInputTokens"), "avg_tokens_out": s.get("avgOutputTokens"),
            "total_cost": total,
            "cost_per_approved": (total / approved) if approved and total is not None else None,
            "avg_score": s.get("avgFitnessScore"), "approval_rate": rate,
            "avg_rating": s.get("avgRating"), "ratings": int(s.get("ratings") or 0),
        }
    return out


def window_start(window: str, now: _dt.datetime, session_start: _dt.datetime) -> Optional[_dt.datetime]:
    if window == "session":
        return session_start
    if window == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    return None


def filter_rows(rows: Iterable[dict], since: Optional[_dt.datetime]) -> list[dict]:
    if since is None:
        return list(rows)
    return [r for r in rows if r["time"] is not None and r["time"] >= since]


def percentile(values: list[float], p: float) -> Optional[float]:
    if not values:
        return None
    v = sorted(values)
    x = p * (len(v) - 1)
    lo = math.floor(x)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (x - lo)


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def aggregate(calls: list[dict], ratings: Iterable[dict] = ()) -> dict[str, dict]:
    """Per-model statistics for the Models table (calls already normalized + filtered)."""
    out: dict[str, dict] = {}
    by_model: dict[str, list[dict]] = {}
    for r in calls:
        by_model.setdefault(r["model"], []).append(r)
    rmap: dict[str, list[float]] = {}
    for r in ratings:
        if r.get("rating") is not None:
            rmap.setdefault(r.get("model") or "?", []).append(float(r["rating"]))
    for model in sorted(set(by_model) | set(rmap), key=lambda m: [x.id for x in MODELS].index(m)
                        if m in BY_ID else 99):
        rows = by_model.get(model, [])
        n = len(rows)
        ok = [r for r in rows if r["ok"]]
        lat = [float(r["latency_ms"]) for r in rows if r["latency_ms"] is not None]
        costs = [float(r["cost_usd"]) for r in rows if r["cost_usd"] is not None]
        approved = sum(1 for r in rows if r["approved"])
        total_cost = sum(costs) if costs else (0.0 if n == 0 else None)
        out[model] = {
            "model": model, "label": model_label(model), "calls": n,
            "success_rate": len(ok) / n if n else None,
            "failures": {t: sum(1 for r in rows if r["failure"] == t) for t in FAILURE_TYPES},
            "p50_ms": percentile(lat, 0.5), "p95_ms": percentile(lat, 0.95),
            "avg_tokens_in": _mean([r["tokens_in"] for r in rows]),
            "avg_tokens_out": _mean([r["tokens_out"] for r in rows]),
            "total_cost": total_cost,
            "cost_per_approved": (total_cost / approved) if approved and total_cost is not None else None,
            "avg_score": _mean([r["score"] for r in rows]),
            "approval_rate": approved / n if n else None,
            "avg_rating": _mean(rmap.get(model, [])),
            "ratings": len(rmap.get(model, [])),
        }
    return out


# --------------------------------------------------------------------------- formatting

def fmt_pct(x) -> str:
    return "-" if x is None else f"{100 * x:.0f}%"


def fmt_ms(x) -> str:
    if x is None:
        return "-"
    return f"{x / 1000:.1f} s" if x >= 1000 else f"{x:.0f} ms"


def fmt_usd(x) -> str:
    if x is None:
        return "-"
    return f"${x:.4f}" if abs(x) < 0.01 and x != 0 else f"${x:.2f}"


def fmt_num(x, digits=0) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def fmt_rating(avg, n) -> str:
    if not n:
        return "-"
    return f"{avg:+.2f} ({n})"


MODEL_COLUMNS = (
    ("label", "Model"), ("calls", "Calls"), ("success", "Success"), ("failures", "Fail: inv/ref/tmo/api"),
    ("p50", "p50"), ("p95", "p95"), ("tok", "Avg tokens in/out"), ("cost", "Total cost"),
    ("cpa", "Cost / approved"), ("score", "Avg score"), ("approval", "Approved"), ("rating", "Rating (n)"),
)


def model_table_rows(agg: dict[str, dict]) -> list[tuple]:
    rows = []
    for s in agg.values():
        f = s["failures"]
        rows.append((
            s["label"], str(s["calls"]), fmt_pct(s["success_rate"]),
            "/".join(str(f[t]) for t in FAILURE_TYPES),
            fmt_ms(s["p50_ms"]), fmt_ms(s["p95_ms"]),
            f"{fmt_num(s['avg_tokens_in'])}/{fmt_num(s['avg_tokens_out'])}",
            fmt_usd(s["total_cost"]), fmt_usd(s["cost_per_approved"]), fmt_num(s["avg_score"], 2),
            fmt_pct(s["approval_rate"]), fmt_rating(s["avg_rating"], s["ratings"]),
        ))
    return rows


RECENT_COLUMNS = ("Time", "Action", "Model", "Outcome", "Latency", "Cost", "Score", "Committed")


def recent_table_rows(calls: list[dict], limit: int = 50) -> list[tuple]:
    rows = sorted(calls, key=lambda r: r["time"] or _dt.datetime.min.replace(tzinfo=_dt.timezone.utc),
                  reverse=True)[:limit]
    return [((r["time"].strftime("%H:%M:%S") if r["time"] else "-"), str(r["action"]), model_label(r["model"]),
             r["outcome"] or "-", fmt_ms(r["latency_ms"]), fmt_usd(r["cost_usd"]), fmt_num(r["score"], 2),
             "yes" if r["committed"] else "no") for r in rows]


def bar_values(agg: dict[str, dict], metric: str) -> list[tuple[str, float]]:
    """(label, value) pairs for a Canvas bar chart; models without a value are left out."""
    return [(s["label"], float(s[metric])) for s in agg.values() if s.get(metric) is not None]


CSV_FIELDS = ("time", "action", "model", "outcome", "ok", "failure", "latency_ms", "tokens_in", "tokens_out",
              "cost_usd", "score", "approved", "committed")


def write_csv(calls: list[dict], fileobj) -> int:
    w = csv.writer(fileobj)
    w.writerow(CSV_FIELDS)
    for r in calls:
        cells = []
        for k in CSV_FIELDS:
            v = r.get(k)
            if k == "time":
                v = v.isoformat() if v else ""
            cells.append("" if v is None else v)
        w.writerow(cells)
    return len(calls)
