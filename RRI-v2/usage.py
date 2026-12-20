"""
Token, cost and time accounting. Works the same for the local pilot model and a production model.

* Tokens: measured per model call. Ollama reports prompt_eval_count / eval_count. Because Ollama can skip
  re-processing a cached prompt prefix, we also ESTIMATE the full prompt size (characters / 3.6) and use the
  larger of the two for cost, since hosted APIs bill the whole prompt on every call. Estimates are labelled.
* Cost: rates live in pricing.json (editable, nothing hard-coded). A local model is $0 by default.
  "Actual" = the model really used. "Projected" = the same tokens priced at any reference model's rates,
  e.g. the model you plan to use in production.
* In production, feed the provider's own usage fields into the same record shape and nothing else changes.
"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path

PRICING_PATH = Path(__file__).resolve().parent / "pricing.json"
CHARS_PER_TOKEN = 3.6

DEFAULT_PRICING = {
    "models": {
        "qwen3:8b (local)": {"input_per_mtok": 0.0, "output_per_mtok": 0.0,
                             "note": "Local model on this Mac: no per-token charge."},
        "Production model (enter your rates)": {"input_per_mtok": 0.0, "output_per_mtok": 0.0,
                                                "note": "Type your contracted USD rates per 1M tokens."},
    },
    "tool_call_usd": 0.0,
    "projection": {"runs_per_day": 1, "followups_per_run": 3},
}


def est_tokens(text: str) -> int:
    return int(math.ceil(len(text or "") / CHARS_PER_TOKEN))


# ----------------------------------------------------------------------------- pricing
def load_pricing(path: Path = PRICING_PATH) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        merged = copy.deepcopy(DEFAULT_PRICING)
        merged["models"].update(data.get("models", {}))
        merged["tool_call_usd"] = float(data.get("tool_call_usd", 0.0))
        merged["projection"].update(data.get("projection", {}))
        return merged
    except (OSError, ValueError):
        return copy.deepcopy(DEFAULT_PRICING)


def save_pricing(pricing: dict, path: Path = PRICING_PATH) -> None:
    Path(path).write_text(json.dumps(pricing, indent=2), encoding="utf-8")


def rates_for(pricing: dict, model: str) -> dict:
    """Rates of the model actually running: matches the first word of a pricing key to the model name."""
    for key, r in pricing["models"].items():
        if key.split(" ")[0] == model:
            return r
    return {"input_per_mtok": 0.0, "output_per_mtok": 0.0}


def cost_usd(input_tokens: int, output_tokens: int, rates: dict, tool_calls: int = 0, tool_call_usd: float = 0.0) -> float:
    return (input_tokens / 1e6 * float(rates.get("input_per_mtok", 0.0))
            + output_tokens / 1e6 * float(rates.get("output_per_mtok", 0.0))
            + tool_calls * float(tool_call_usd))


def money(x: float) -> str:
    return f"${x:,.2f}" if x >= 1 else f"${x:,.4f}"


# ----------------------------------------------------------------------------- accounting
def summarize_turn(model_calls: list[dict], tool_calls: list[dict]) -> dict:
    """One question's usage. input_tokens = per call max(estimated full prompt, Ollama-reported)."""
    in_cost_basis = sum(max(c.get("prompt_est", 0), c.get("prompt_reported", 0)) for c in model_calls)
    out = sum(c.get("completion", 0) for c in model_calls)
    model_ms = sum(c.get("ms", 0) for c in model_calls)
    return {
        "model_calls": len(model_calls), "tool_calls": len(tool_calls),
        "input_tokens": in_cost_basis,
        "input_reported": sum(c.get("prompt_reported", 0) for c in model_calls),
        "output_tokens": out, "total_tokens": in_cost_basis + out,
        "model_ms": model_ms, "tool_ms": sum(t.get("ms", 0) for t in tool_calls),
        "tool_result_tokens": sum(t.get("est_tokens", 0) for t in tool_calls),
        "peak_context": max([max(c.get("prompt_est", 0), c.get("prompt_reported", 0)) for c in model_calls] or [0]),
        "tokens_per_s": round(out / (model_ms / 1000), 1) if model_ms else 0.0,
    }


def session_totals(turns: list[dict]) -> dict:
    keys = ("model_calls", "tool_calls", "input_tokens", "output_tokens", "total_tokens", "model_ms", "tool_ms")
    tot = {k: sum(t.get(k, 0) for t in turns) for k in keys}
    tot["turns"] = len(turns)
    return tot


def project_monthly(turns: list[dict], rates: dict, tool_call_usd: float, runs_per_day: float,
                    followups_per_run: float, days: int = 30) -> dict:
    """What would this usage cost if run on a schedule? Uses measured averages from this session."""
    def avg_cost(kind):
        sel = [t for t in turns if t.get("kind") == kind]
        if not sel:
            return None
        return sum(cost_usd(t["input_tokens"], t["output_tokens"], rates, t["tool_calls"], tool_call_usd)
                   for t in sel) / len(sel)
    report, follow = avg_cost("report"), avg_cost("followup")
    basis = []
    if report is None and turns:
        report = sum(cost_usd(t["input_tokens"], t["output_tokens"], rates, t["tool_calls"], tool_call_usd)
                     for t in turns) / len(turns)
        basis.append("no full report measured yet: using the average of all questions")
    if follow is None:
        follow = 0.0
        if report is not None:
            basis.append("no follow-up measured yet: follow-ups counted as $0")
    report = report or 0.0
    per_run = report + follow * followups_per_run
    return {"per_report": report, "per_followup": follow, "per_run": per_run,
            "per_day": per_run * runs_per_day, "per_month": per_run * runs_per_day * days, "basis": basis}
