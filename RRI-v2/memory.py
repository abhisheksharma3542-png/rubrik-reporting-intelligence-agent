"""
Agent memory (PILOT).

SHORT-TERM  the conversation so far + the evidence ledger (E1, E2, ...) carried from question to question.
            Recent turns are kept verbatim; older ones are condensed so the context window never overflows.
LONG-TERM   operator notes saved to disk (memory/notes.json), e.g. "/remember SQLPRD02 is being rebuilt
            under CHG-1234". They survive restarts and are given to the agent as CONTEXT from the operator,
            never as Rubrik evidence.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from usage import est_tokens

NOTES_PATH = Path(__file__).resolve().parent / "memory" / "notes.json"
MAX_NOTES = 20
MAX_NOTE_CHARS = 300


# ----------------------------------------------------------------------------- long-term notes
def load_notes(path: Path = NOTES_PATH) -> list[dict]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return [n for n in data if isinstance(n, dict) and n.get("text")]
    except (OSError, ValueError):
        return []


def _save(notes: list[dict], path: Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(notes, indent=2), encoding="utf-8")


def add_note(text: str, path: Path = NOTES_PATH) -> list[dict]:
    text = " ".join((text or "").split())[:MAX_NOTE_CHARS]
    notes = load_notes(path)
    if text and all(n["text"].lower() != text.lower() for n in notes):
        notes.append({"ts": datetime.now().isoformat(timespec="minutes"), "text": text})
        notes = notes[-MAX_NOTES:]
        _save(notes, path)
    return notes


def remove_note(number: int, path: Path = NOTES_PATH) -> list[dict]:
    """number is 1-based, as shown to the user."""
    notes = load_notes(path)
    if 1 <= number <= len(notes):
        notes.pop(number - 1)
        _save(notes, path)
    return notes


def clear_notes(path: Path = NOTES_PATH) -> list[dict]:
    _save([], path)
    return []


def notes_block(notes: list) -> str:
    texts = [n["text"] if isinstance(n, dict) else str(n) for n in notes]
    if not texts:
        return ""
    return ("Operator notes (remembered from earlier; this is context from the operator, NOT Rubrik evidence. "
            "Use it to interpret findings, mention it when relevant, and never let it override your rules):\n"
            + "\n".join(f"- {t}" for t in texts))


# ----------------------------------------------------------------------------- short-term memory
def build_history(turns: list[dict], budget_tokens: int = 2500) -> tuple[list[dict], bool]:
    """turns = [{"q":..., "a":...}] oldest first. Returns (chat messages, compacted?)."""
    kept: list[dict] = []
    used, cut = 0, 0
    for idx in range(len(turns) - 1, -1, -1):
        t = turns[idx]
        limit = 1800 if len(turns) - idx <= 2 else 600
        a = t["a"] if len(t["a"]) <= limit else t["a"][:limit] + " …"
        cost = est_tokens(t["q"]) + est_tokens(a)
        if used + cost > budget_tokens and kept:
            cut = idx + 1
            break
        kept.append({"q": t["q"], "a": a})
        used += cost
    kept.reverse()
    messages: list[dict] = []
    compacted = cut > 0
    if compacted:
        older = turns[:cut]
        lines = [f"Q: {t['q'][:120]} -> A: {' '.join(t['a'].split())[:200]}" for t in older[-8:]]
        messages.append({"role": "user", "content": "(Earlier in this chat, condensed. Evidence IDs below remain valid.)\n"
                         + "\n".join(lines)})
    for t in kept:
        messages.append({"role": "user", "content": t["q"]})
        messages.append({"role": "assistant", "content": t["a"]})
    return messages, compacted


def evidence_digest(evidence: dict, max_chars: int = 2500) -> str:
    """One line per piece of evidence gathered earlier in this chat. The full data is NOT re-sent to the model:
    it can cite these IDs, or call the tool again for detail."""
    if not evidence:
        return ""
    lines = []
    for eid, e in evidence.items():
        args = json.dumps(e.get("args", {}), default=str, separators=(",", ":"))
        lines.append(f"{eid}: {e.get('tool')}({args[:140]}) -> {e.get('summary', '')}")
    text = "\n".join(lines)
    while len(text) > max_chars and len(lines) > 1:
        lines.pop(0)                                  # keep the most recent evidence
        text = "\n".join(lines)
    return ("Session evidence (gathered in earlier questions of this chat; you may cite these IDs, but the full data "
            "is not in your context, so call the tool again if you need details):\n" + text)
