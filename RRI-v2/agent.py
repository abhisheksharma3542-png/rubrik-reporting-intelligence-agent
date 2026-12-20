"""
Rubrik Reporting Intelligence Agent -- agent loop (PILOT).
Wired with MCP layer, Memory, and Usage tracking.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import tools
import usage
import memory
import mcp_layer

MODEL = os.environ.get("RUBRIK_AGENT_MODEL", "gpt-oss:20b")
MAX_STEPS = 16
MAX_REPEATS = 2
MAX_TOOL_ERRORS = 3
MAX_NUDGES = 2
MAX_COVERAGE_NUDGES = 2
MAX_REVIEW_NUDGES = 2
NUM_CTX = 16384
LOG_PATH = Path(__file__).resolve().parent / "logs" / "agent_trace.jsonl"

SYSTEM_PROMPT = f"""You are the Rubrik Reporting Intelligence Agent for Evolent's backup operations team.
You analyze Rubrik Security Cloud (RSC) report data to find what needs attention, explain why, and recommend next actions.
You are READ-ONLY: you cannot change anything in Rubrik. You only investigate and recommend; humans decide and act.

Current date/time: {tools.NOW:%Y-%m-%d %H:%M} (the nightly backup runs have just finished).

How to work:
- Decide each next step from what you have learned so far. Call tools, read the results, and keep investigating until you can answer with evidence. Then stop.
- Prefer grouped queries (group_by) to find patterns first, then drill into the top items with filters. Never group by a column you have already fixed with a filter.
- For a broad question such as "what needs attention", check ALL FOUR areas before answering: (1) job failures, (2) SLA compliance, (3) protection gaps and relics (get_workloads), (4) capacity (get_clusters and capacity growth).
- To find failure root causes, group the Protection Task Detail report by error_code first, then by location or object for the top error codes.
- Judge a failure's cause from its error_message text, not from the error code name alone.
- Do not run exploratory groupings you do not need (for example by object_type), and do not report the same finding twice with different numbers.
- When one error affects several objects, group that error by location to see whether it is a single host, and call get_sla_domains to check for a recent policy change before suggesting one.
- If a check returns nothing or an error, retry once with simpler arguments. If you still cannot check an area, say so explicitly. Never imply that an area is healthy just because you did not see data for it.
- NEVER state a name, number, date or cause that did not come from a tool result. If the data does not show it, say so.
- Name only the hosts and objects that the SAME tool result lists for that finding (see affected_locations and affected_objects). Never borrow names from other results.
- Every tool result has an evidence_id such as E3. Cite it in square brackets after each claim, like [E3].
- If a tool returns an error, fix your arguments using the error message and try again.
- Do not repeat a tool call you already made.

Triage guidance (use judgment; this is not a fixed script):
- Failure groups include objects_still_failing, objects_recovered and a pattern label. Failures that are still failing and repeating are urgent; failures where all objects recovered are INFORMATIONAL, even if there were many of them.
- URGENT: many failures sharing one root cause (same error code, host, or cluster); production failures repeating on several nights; production workloads unprotected; cluster storage runway under 30 days.
- NEEDS ATTENTION: repeated SLA misses; sharp capacity growth; relics (retired objects) still holding storage; poor dedup on large objects.
- INFORMATIONAL: one-off failures that recovered on the next run; failures clustered in a maintenance window on one host; background noise such as transient network errors or archival throttling.
- Correlate: compare failure start dates with SLA domain change dates, and look for shared host, location, cluster, or error text.

Answer format:
- If the user asks a specific, direct question (e.g., "how many", "what is the hostname", "list the names"), ANSWER ONLY THAT DIRECT QUESTION concisely in one sentence. Do not use section headers.
- ONLY use the Urgent / Needs attention / Informational format if the user asks a broad question like "What needs attention today?" or "Give me a health summary."
- If you use the report format, list each finding ONCE under the most severe section. Keep it under 350 words. Cite evidence IDs for every claim."""

NAME_PATTERNS = [
    r"\b(?:PRD|NPR)-[A-Z]{3}-[A-Z]{3}\d{2}\b", r"\bazeus-[a-z]{3}-[a-z]{3}\d{2}\b",
    r"\bSQL(?:PRD|NPR)\d{2}\b", r"\b(?:NASFS|LNXFS|WINFS)\d{2}\b", r"\bavs-esx-\d{2}\b",
]

@dataclass
class AgentResult:
    answer: str
    status: str
    steps: list = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
    elapsed_s: float = 0.0
    session: str = ""
    usage_summary: dict = field(default_factory=dict)

def _get(o, key, default=None):
    return o.get(key, default) if isinstance(o, dict) else getattr(o, key, default)

def _calls(msg) -> list[tuple[str, dict]]:
    out = []
    for c in (_get(msg, "tool_calls") or []):
        fn = _get(c, "function")
        args = _get(fn, "arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {}
        out.append((_get(fn, "name"), dict(args)))
    return out

def _strip_think(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()

def _digest(res: dict) -> str:
    if "error" in res:
        return "ERROR: " + str(res["error"])[:160]
    bits = []
    for k in ("rows_matched", "events_matched", "workloads_matched", "total_objects", "total_groups"):
        if k in res:
            bits.append(f"{k}={res[k]}")
    for k in ("groups", "rows", "events", "workloads", "clusters", "sla_domains", "reports"):
        if k in res and isinstance(res[k], list):
            bits.append(f"{len(res[k])} {k} returned")
    return ", ".join(bits) or "ok"

def _log(session: str, kind: str, **data) -> None:
    try:
        LOG_PATH.parent.mkdir(exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), "session": session,
                                "kind": kind, **data}, default=str) + "\n")
    except OSError:
        pass

def _verify(text: str, evidence: dict) -> tuple[bool, str]:
    if not evidence:
        return False, "You have not used any tools yet. Gather evidence with the tools before answering."
    cited = set(re.findall(r"\bE(\d+)\b", text))
    if not cited:
        return False, "Your answer has no evidence citations. Revise it and cite evidence IDs like [E2] after each claim."
    bad = sorted(f"E{c}" for c in cited if f"E{c}" not in evidence)
    if bad:
        return False, f"You cited evidence that does not exist: {bad}. Fix the citations."
    blob = " ".join(e["raw"] for e in evidence.values())
    unknown = sorted({m for pat in NAME_PATTERNS for m in re.findall(pat, text) if m not in blob})
    if unknown:
        return False, (f"Your answer mentions {unknown}, which do not appear in any tool result. "
                       "Remove them, or call a tool to verify them first.")
    return True, ""

BROAD = re.compile(r"attention|overall|health|summar|priorit|anything|everything|morning|what should|what.{0,12}(wrong|failing)", re.I)
HOW_TO_CHECK = {
    "failures": "Protection Task Detail report grouped by error_code",
    "sla": "SLA Compliance report with filters {\"in_compliance\": false}, group_by object",
    "protection gaps": "get_workloads with protection_status='Unprotected,DoNotProtect' (one call)",
    "relics": "get_workloads with object_state='Relic' (one call, no other filters)",
    "cluster capacity": "get_clusters with no arguments",
    "capacity growth / savings": "the Object Capacity report (report 7), default sorting",
}

def _has_data(res: dict) -> bool:
    if "error" in res:
        return False
    for k in ("rows_matched", "events_matched", "workloads_matched"):
        if k in res:
            return res[k] > 0
    for k in ("clusters", "sla_domains", "reports"):
        if k in res:
            return bool(res[k])
    return True

KW = {"growth": ["grow", "spike", "increas", "change rate", "transfer", "ratio", "tripl", "doubl", "rapid"],
      "dedup": ["dedup"], "gap": ["unprotect", "not protected", "donotprotect", "do not protect", "no sla"],
      "relic": ["relic", "retired"], "cluster": ["runway", "utiliz", "capacity", "full", "storage"],
      "sla": ["sla", "window"], "policy": ["window", "polic", "modif", "chang"]}

def _coverage(evidence: dict) -> set:
    cov = set()
    for e in evidence.values():
        if not e.get("has_data"):
            continue
        raw, tool, d = e["raw"], e["tool"], e.get("data") or {}
        if tool == "get_events" or '"dataset":"task_detail"' in raw: cov.add("failures")
        if '"dataset":"sla_compliance"' in raw: cov.add("sla")
        if tool == "get_workloads" or d.get("dataset") == "workloads":
            fa = d.get("filters_applied") or {}
            ps = str(fa.get("protection_status", "")).lower()
            if "unprotected" in ps or "donotprotect" in ps: cov.add("protection gaps")
            if str(fa.get("object_state", "")).lower() == "relic": cov.add("relics")
        if tool == "get_clusters": cov.add("cluster capacity")
        if d.get("dataset") == "capacity_daily": cov.add("capacity growth / savings")
    return cov

def _signals(evidence: dict) -> list[dict]:
    out = []
    def add(eid, kind, tokens, label, **extra):
        out.append(dict(eid=eid, kind=kind, tokens=tokens, label=label, kws=KW.get(kind), **extra))
    for eid, e in evidence.items():
        d = e.get("data") or {}
        if not e.get("has_data"):
            continue
        for g in d.get("groups") or []:
            if "RECURRING" in str(g.get("pattern", "")):
                key = str(next(iter(g.values())))
                add(eid, "recurring", [key, str(g.get("top_error", ""))],
                    f"RECURRING failure {g.get('top_error')}" + ("" if key == g.get("top_error") else f" on {key}")
                    + f" ({g.get('objects_still_failing')} object(s) still failing)",
                    n_still=g.get("objects_still_failing", 0), slas=g.get("sla_domains", []))
        if d.get("dataset") == "sla_compliance" and d.get("groups"):
            bad = [g for g in d["groups"] if g.get("days_missed", 0) >= 4]
            if bad:
                add(eid, "sla", [str(next(iter(g.values()))) for g in bad],
                    f"repeated SLA misses (e.g. {next(iter(bad[0].values()))}: {bad[0].get('diagnosis')})")
        for c in d.get("clusters") or []:
            rw = c.get("storage_runway_days")
            if rw is not None and rw < 30:
                add(eid, "cluster", [c["cluster"], "runway"],
                    f"cluster {c['cluster']} at {c.get('utilization_pct')}% with {rw} days of storage runway")
        for r in d.get("sla_domains") or []:
            if r.get("change_note"):
                add(eid, "policy", [r["sla_domain"]],
                    f"SLA domain {r['sla_domain']} was modified on {r.get('last_modified')}: {r['change_note']}")
        rows = d.get("workloads") or d.get("rows") or []
        gaps = [r for r in rows if r.get("protection_status") in ("Unprotected", "DoNotProtect")
                and r.get("env") == "prod" and r.get("object") != "_Common"]
        if gaps:
            add(eid, "gap", ["unprotected", "donotprotect"] + [r["object"] for r in gaps],
                f"{len(gaps)} production workload(s) not protected, e.g. {gaps[0]['object']}")
        relics = [r for r in rows if r.get("object_state") == "Relic"]
        if relics:
            add(eid, "relic", ["relic"] + [r["object"] for r in relics],
                f"{len(relics)} relic(s) still holding storage, e.g. {relics[0]['object']}")
        if d.get("dataset") == "capacity_daily" and rows and (rows[0].get("growth_ratio") or 0) >= 1.8:
            add(eid, "growth", [rows[0]["object"]],
                f"capacity growth on {rows[0]['object']} (daily transfer x{rows[0]['growth_ratio']})")
        poor = d.get("poor_dedup_large_objects") or []
        if poor:
            add(eid, "dedup", ["dedup"] + [r["object"] for r in poor],
                f"poor dedup on large object(s) {', '.join(r['object'] for r in poor)} (savings candidates)")
    return out

def _entities(evidence: dict):
    allowed, universe = {}, set()
    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ("object", "location") and isinstance(v, str): universe.add(v)
                if k == "affected_objects": universe.update(v)
                if k == "affected_locations": universe.update(x.rsplit(" (", 1)[0] for x in v)
                walk(v)
        elif isinstance(o, list):
            for i in o: walk(i)
    for e in evidence.values():
        d = e.get("data") or {}
        if not e.get("has_data"):
            continue
        walk(d)
        for g in d.get("groups") or []:
            code = g.get("top_error")
            if code and "affected_objects" in g:
                if g.get("affected_truncated") or allowed.get(code, 0) is None:
                    allowed[code] = None
                else:
                    st = allowed.setdefault(code, set())
                    st.update(g["affected_objects"])
                    st.update(x.rsplit(" (", 1)[0] for x in g.get("affected_locations", []))
    return allowed, {u for u in universe if u and u != "_Common" and len(u) >= 5}

def _gaps(evidence: dict) -> list[tuple[str, str]]:
    cov = _coverage(evidence)
    gaps = [(d, how) for d, how in HOW_TO_CHECK.items() if d not in cov]
    involved = set()
    for sg in _signals(evidence):
        if sg["kind"] == "recurring" and (sg.get("n_still") or 0) >= 3:
            involved.update(sg.get("slas", []))
    seen = set()
    for e in evidence.values():
        if e["tool"] == "get_sla_domains" and e.get("has_data"):
            seen.update(r["sla_domain"] for r in (e["data"].get("sla_domains") or []))
    todo = sorted(involved - seen)
    if todo:
        gaps.append(("sla policy changes", "get_sla_domains with NO arguments, to see whether " + ", ".join(todo)
                     + " changed recently (look at last_modified and change_note)"))
    return gaps

def _section(text: str, name: str) -> str:
    m = re.search(r"(?ims)^[#*\s]*" + name + r"[^\n]*\n(.*?)(?=^[#*\s]*(?:urgent|needs attention|informational|recommended)|\Z)", text)
    return m.group(1) if m else ""

def _review(text: str, evidence: dict) -> list[str]:
    lines, issues, sigs = [ln.lower() for ln in text.splitlines()], [], _signals(evidence)
    def mentioned(sg) -> bool:
        kws = sg.get("kws")
        return any(any(t and t.lower() in ln for t in sg["tokens"]) and (not kws or any(k in ln for k in kws)) for ln in lines)
    def has(sec: str, sg) -> bool:
        return any(t and t.lower() in sec for t in sg["tokens"])
    for sg in sigs:
        if not mentioned(sg):
            issues.append(f"Evidence {sg['eid']} shows {sg['label']}, but the answer does not mention it (in context).")
    urgent, attn, info = (_section(text, n).lower() for n in ("urgent", "needs attention", "informational"))
    for sg in sigs:
        if sg["kind"] not in ("recurring", "cluster", "sla"): continue
        if has(info, sg) and not (has(urgent, sg) or has(attn, sg)):
            issues.append(f"{sg['label']} (evidence {sg['eid']}) is listed under Informational, but a finding like this belongs under Urgent (production) or Needs attention.")
        if sg["kind"] == "cluster" and has(attn, sg) and not has(urgent, sg):
            issues.append(f"{sg['label']} (evidence {sg['eid']}) belongs under Urgent: storage runway under 30 days.")
        if sg["kind"] in ("recurring", "cluster"):
            key = sg["tokens"][-1] if sg["kind"] == "recurring" else sg["tokens"][0]
            if sum(bool(key) and key.lower() in sec for sec in (urgent, attn, info)) > 1:
                issues.append(f"{sg['label']} (evidence {sg['eid']}) is listed in more than one severity section. List each finding once.")
    allowed, universe = _entities(evidence)
    for ln in text.splitlines():
        lo = ln.lower()
        for code, ok_set in allowed.items():
            if ok_set is None or code.lower() not in lo: continue
            ok_low = {x.lower() for x in ok_set}
            wrong = sorted(u for u in universe if u.lower() in lo and not any(u.lower() in o or o in u.lower() for o in ok_low))
            if wrong:
                issues.append(f"The line about {code} names {', '.join(wrong[:3])}, but the evidence shows {code} affects only: {', '.join(sorted(ok_set)[:8])}. Fix the attribution.")
    return list(dict.fromkeys(issues))

def _ollama_chat(model: str, messages: list, use_tools: bool = True):
    import ollama
    kwargs = dict(model=model, messages=messages, options={"temperature": 0.1, "num_ctx": NUM_CTX})
    if use_tools:
        kwargs["tools"] = tools.TOOL_SCHEMAS
    try:
        return ollama.chat(think=False, **kwargs)
    except TypeError:
        return ollama.chat(**kwargs)

def run_agent(question: str, history: list | None = None, model: str = MODEL, on_event=None,
              chat_fn=None, max_steps: int = MAX_STEPS) -> AgentResult:
    chat = chat_fn or _ollama_chat
    emit = on_event or (lambda e: None)
    session, t0 = uuid.uuid4().hex[:8], time.time()
    
    # Load long-term memory
    notes = memory.load_notes()
    notes_context = memory.notes_block(notes) if notes else ""
    sys_prompt = SYSTEM_PROMPT + ("\n\n" + notes_context if notes_context else "")

    messages = [{"role": "system", "content": sys_prompt}] + list(history or []) + [{"role": "user", "content": question}]
    evidence: dict[str, dict] = {}
    steps: list[dict] = []
    seen: dict[str, str] = {}
    repeats = errors = nudges = cov_nudges = review_nudges = 0
    
    # Initialize usage trackers
    model_calls = []
    tool_calls = []

    _log(session, "question", text=question, model=model)

    def finish(answer: str, status: str) -> AgentResult:
        turn_summary = usage.summarize_turn(model_calls, tool_calls)
        r = AgentResult(answer=answer, status=status, steps=steps, evidence=evidence,
                        elapsed_s=round(time.time() - t0, 1), session=session, usage_summary=turn_summary)
        _log(session, "final", status=status, steps=len(steps), seconds=r.elapsed_s, answer=answer)
        emit({"type": "final", "answer": answer, "status": status, "usage": turn_summary})
        return r

    for step in range(1, max_steps + 1):
        emit({"type": "step_start", "step": step})
        try:
            # Measure model call time
            m_t0 = time.time()
            resp = chat(model, messages)
            m_ms = int((time.time() - m_t0) * 1000)
            
            # Track usage from Ollama metadata
            prompt_est = usage.est_tokens(json.dumps(messages, default=str))
            prompt_reported = _get(resp, "prompt_eval_count", 0)
            completion = _get(resp, "eval_count", 0)
            model_calls.append({"prompt_est": prompt_est, "prompt_reported": prompt_reported, "completion": completion, "ms": m_ms})

        except Exception as e:
            return finish(f"Needs human review: could not reach the model ({e}). Is the Ollama app running?", "escalated")

        msg = _get(resp, "message")
        
        # --- FIXED SERIALIZATION BLOCK (V2) ---
        if hasattr(msg, "model_dump"):
            msg = msg.model_dump()
        elif hasattr(msg, "__dict__") and not isinstance(msg, dict):
            # Handles SimpleNamespace from tests
            msg = vars(msg) 
        elif not isinstance(msg, dict):
            msg = dict(msg)
            
        messages.append(msg)
        calls = _calls(msg) 

        if not calls:
            text = _strip_think(_get(msg, "content") or "")
            ok, why = _verify(text, evidence)
            emit({"type": "verify", "ok": ok, "message": why})
            if ok and BROAD.search(question):
                cov = _coverage(evidence)
                gaps = _gaps(evidence)
                if gaps and cov_nudges < MAX_COVERAGE_NUDGES:
                    cov_nudges += 1
                    missing = [d for d, _ in gaps]
                    why = (f"This is a broad health question, but you have only checked: {', '.join(sorted(cov)) or 'nothing yet'}. "
                           "Before answering, also check (with simple arguments): "
                           + "; ".join(f"{d} ({how})" for d, how in gaps) + ". Then give your complete answer.")
                    emit({"type": "verify", "ok": False, "message": why})
                    messages.append({"role": "user", "content": why})
                    continue
            if ok:
                if BROAD.search(question):
                    issues = _review(text, evidence)
                    if issues and review_nudges < MAX_REVIEW_NUDGES:
                        review_nudges += 1
                        why = ("A review of your answer against the evidence found problems:\n- "
                               + "\n- ".join(issues[:8]) + "\nRevise your complete answer to fix them. "
                               "Keep the same format and cite evidence IDs.")
                        emit({"type": "verify", "ok": False, "message": why})
                        messages.append({"role": "user", "content": why})
                        continue
                    if issues:
                        text += ("\n\n⚠️ Review addendum:\n" + "\n".join("- " + i for i in issues))
                    missing = [d for d, _ in _gaps(evidence)]
                    if missing:
                        text += ("\n\n⚠️ Not checked: " + ", ".join(missing) + ". Do not assume these areas are healthy.")
                return finish(text, "answered")
            if nudges >= MAX_NUDGES:
                return finish("Needs human review: could not produce a fully evidence-backed answer.\n\n" + text, "escalated")
            nudges += 1
            messages.append({"role": "user", "content": why})
            continue

        for name, args in calls:
            sig = name + json.dumps(args, sort_keys=True, default=str)
            emit({"type": "tool_call", "step": step, "tool": name, "args": args})
            if sig in seen:
                repeats += 1
                content = json.dumps({"error": f"Duplicate call. Result is in {seen[sig]}."})
                messages.append({"role": "tool", "tool_name": name, "content": content})
                if repeats >= MAX_REPEATS:
                    return finish("Needs human review: got stuck repeating the same tool calls.", "escalated")
                continue
            
            # Use MCP layer instead of direct tools
            res, meta = mcp_layer.SyntheticRubrikMcp().call(name, args)
            tool_calls.append({"ms": meta["ms"], "est_tokens": usage.est_tokens(json.dumps(res))})
            
            is_err = "error" in res
            errors = errors + 1 if is_err else 0
            eid = f"E{len(evidence) + 1}"
            raw = json.dumps({"evidence_id": eid, **res}, default=str, separators=(",", ":"))
            evidence[eid] = {"tool": name, "args": args, "summary": _digest(res), "raw": raw,
                             "has_data": _has_data(res), "data": res}
            seen[sig] = eid
            steps.append({"step": step, "tool": name, "args": args, "evidence_id": eid,
                          "summary": _digest(res), "error": is_err, "ms": meta["ms"]})
            emit({"type": "tool_result", "step": step, "evidence_id": eid, "summary": _digest(res), "error": is_err})
            messages.append({"role": "tool", "tool_name": name, "content": raw})
            
            if errors >= MAX_TOOL_ERRORS:
                return finish("Needs human review: repeated tool errors. Last error: " + str(res.get("error")), "escalated")

    messages.append({"role": "user", "content": "Step limit reached. Give your best answer using ONLY the evidence already gathered."})
    try:
        text = _strip_think(_get(_get(chat(model, messages, use_tools=False), "message"), "content") or "")
    except Exception as e:
        text = f"(model unavailable: {e})"
    return finish(text + "\n\n⚠️ Step limit reached: needs human review.", "escalated")

def _print_event(e: dict) -> None:
    t = e["type"]
    if t == "step_start": print(f"\n[step {e['step']}] thinking...")
    elif t == "tool_call": print(f"  -> {e['tool']}({json.dumps(e['args'])})")
    elif t == "tool_result": print(f"  <- {e['evidence_id']}: {e['summary']}")
    elif t == "verify" and not e["ok"]: print(f"  !! verification failed: {e['message']}")

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="?", default="What needs attention today?")
    ap.add_argument("--model", default=MODEL)
    a = ap.parse_args()
    r = run_agent(a.question, model=a.model, on_event=_print_event)
    print("\n" + "=" * 70 + f"\n{r.answer}\n" + "=" * 70)
    print(f"status={r.status}  tool_calls={len(r.steps)}  time={r.elapsed_s}s  log={LOG_PATH}")
    if r.usage_summary:
        print(f"📊 Tokens: {r.usage_summary.get('input_tokens')} in / {r.usage_summary.get('output_tokens')} out")