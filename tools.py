"""
Read-only tools for the Rubrik Reporting Intelligence Agent (PILOT, synthetic data).

Each tool is a plain Python function returning a small, capped, JSON-friendly dict.
In the real version these become thin wrappers around the Rubrik MCP server
(rsc_get_events, rsc_get_clusters, rsc_get_sla_domains, rsc_get_workloads, and
rsc_execute_operation for report data). The agent code does not change; only this file does.

PILOT RULES (these carry over to the real version):
  * READ-ONLY. No tool changes anything.
  * Results are aggregated and capped so the model never sees raw dumps.
  * Bad arguments return {"error": ...} with a helpful message so the agent can self-correct.
"""
from __future__ import annotations

import difflib
import json
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

import pandas as pd

DATA = Path(__file__).resolve().parent / "data"
NOW = datetime(2026, 11, 21, 8, 0)   # nightly backups just finished
MAX_ROWS = 15
MAX_CHARS = 5500                       # hard cap on any tool result sent to the model


# --------------------------------------------------------------------------- helpers
@lru_cache(maxsize=None)
def _load(name: str) -> pd.DataFrame:
    return pd.read_csv(DATA / f"{name}.csv")


def _clamp(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def _trunc(s, n=140):
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def _clean(df: pd.DataFrame) -> list[dict]:
    out = df.copy()
    num = out.select_dtypes("number").columns
    out[num] = out[num].round(2)
    out = out.astype(object).where(out.notna(), None)
    return out.to_dict(orient="records")


def _as_dict(filters) -> dict:
    if not filters:
        return {}
    if isinstance(filters, str):
        try:
            filters = json.loads(filters)
        except json.JSONDecodeError:
            raise ValueError("filters must be a JSON object like {\"status\": \"Failed\"}")
    if not isinstance(filters, dict):
        raise ValueError("filters must be an object of column -> value")
    return filters


def _norm_val(v):
    """Small models pass '*', 'all', or comma-separated lists. Treat wildcards as 'no filter' and commas as OR."""
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (list, tuple)):
        flat = []
        for i in v:
            n = _norm_val(i)
            if n is not None:
                flat.extend(n if isinstance(n, list) else [n])
        return flat or None
    if isinstance(v, str):
        t = v.strip()
        if t.lower() in ("", "*", "all", "any", "none", "null", "n/a"):
            return None
        if "," in t:
            return [p.strip() for p in t.split(",") if p.strip()]
        return t
    return v


def _apply_filters(df: pd.DataFrame, filters: dict) -> pd.DataFrame:
    for key, val in filters.items():
        if key == "object_contains":
            term = str(val).strip()
            if term and term != "*":
                df = df[df["object"].astype(str).str.contains(term, case=False, regex=False)]
            continue
        val = _norm_val(val)
        if val is None:
            continue
        if key not in df.columns:
            raise ValueError(f"Unknown filter column '{key}'. Valid columns: {', '.join(df.columns)} "
                             f"(plus 'object_contains').")
        if df[key].dtype == bool:
            want = str(val).strip().lower() in ("true", "1", "yes")
            df = df[df[key] == want]
        else:
            vals = val if isinstance(val, (list, tuple)) else [val]
            vals = {str(v).strip().lower() for v in vals}
            df = df[df[key].astype(str).str.strip().str.lower().isin(vals)]
    return df


def _window(df: pd.DataFrame, dataset: str, days: int) -> pd.DataFrame:
    if dataset == "task_detail":
        return df[pd.to_datetime(df["start_time"]) >= NOW - timedelta(days=days)]
    if dataset in ("sla_compliance", "capacity_daily"):
        cutoff = (NOW - timedelta(days=days)).date()
        return df[pd.to_datetime(df["date"]).dt.date > cutoff]
    return df


# --------------------------------------------------------------------------- report catalog
REPORT_DEFAULTS = {            # saved-report default filters (like the real report definitions)
    "46": {"object_type": ["vSphere VM"]},
    "57": {"object_type": ["vSphere VM", "Azure VM"]},
    "68": {"object_type": ["Azure VM"]},
}


def _catalog() -> pd.DataFrame:
    return _load("reports_catalog")


def _resolve_report(report) -> tuple[str, dict, dict]:
    cat = _catalog()
    r = str(report).strip().lower()
    for _, row in cat.iterrows():
        if r in (str(row["id"]), str(row["name"]).lower(), str(row["dataset"]).lower()):
            return row["dataset"], row.to_dict(), REPORT_DEFAULTS.get(str(row["id"]), {})
    hits = cat[cat["name"].str.lower().str.contains(r, regex=False)]
    row = hits.iloc[0] if len(hits) == 1 else None
    if row is None:
        for kw, ds in (("capacity", "capacity_daily"), ("sla", "sla_compliance"), ("task", "task_detail"),
                       ("fail", "task_detail")):
            m = cat[cat["dataset"] == ds]
            if kw in r and len(m) == 1:
                row = m.iloc[0]
                break
    if row is None:
        close = difflib.get_close_matches(r, [n.lower() for n in cat["name"]], n=1, cutoff=0.6)
        if close:
            row = cat[cat["name"].str.lower() == close[0]].iloc[0]
    if row is not None:
        return row["dataset"], row.to_dict(), REPORT_DEFAULTS.get(str(row["id"]), {})
    valid = "; ".join(f"{int(i)} = {n}" for i, n in zip(cat["id"], cat["name"]))
    raise ValueError(f"Report '{report}' not found. Valid reports: {valid}")


# --------------------------------------------------------------------------- dataset handlers
def _h_tasks(df, group_by, sort_by, n, full):
    if not group_by:
        d = df.sort_values("start_time", ascending=False)
        cols = ["start_time", "object", "object_type", "location", "cluster", "task_type", "status",
                "error_code", "error_message", "duration_min"]
        rows = _clean(d[cols].head(n))
        for r in rows:
            r["error_message"] = _trunc(r["error_message"], 110)
        return dict(rows=rows, total_rows=len(df))
    # An object is "still failing" if its most recent BACKUP in the window failed; otherwise it recovered.
    bk = full[full["task_type"] == "Backup"].sort_values("start_time")
    latest = bk.groupby("object_id")["status"].last()
    still_failing = set(latest[latest == "Failed"].index)
    out = []
    for key, sub in df.groupby(group_by):
        f = sub[sub["status"] == "Failed"]
        ids = set(f["object_id"])
        n_still = len(ids & still_failing)
        # recurrence is measured PER OBJECT: scattered one-off failures on different objects are noise, not a pattern
        nights = int(round(float(f.groupby("object_id")["start_time"].apply(lambda x: x.str[:10].nunique()).median()))) if len(f) else 0
        if not ids: pattern = ""
        elif n_still == 0: pattern = "all affected objects recovered on a later run -> INFORMATIONAL"
        elif nights >= 3: pattern = f"RECURRING: same objects failed on {nights} nights and are still failing -> URGENT if production"
        else: pattern = f"failed on the latest run only ({nights} night so far) -> WATCH, confirm on the next run"
        row = {
            group_by: key, "tasks": len(sub), "failed": len(f),
            "distinct_objects_failed": len(ids), "objects_still_failing": n_still,
            "objects_recovered": len(ids) - n_still, "pattern": pattern,
            "typical_nights_failed_per_object": nights,
            "last_failure": f["start_time"].max() if len(f) else "",
            "top_error": f["error_code"].mode().iloc[0] if len(f) else "",
            "example_message": _trunc(f["error_message"].iloc[0], 80) if len(f) else "",
        }
        if len(f) and group_by not in ("object", "object_id"):
            # evidence the model (and the reviewer) can use to attribute each failure to the RIGHT hosts and objects
            locs, objs = f["location"].value_counts(), sorted(f["object"].unique())
            row["affected_locations"] = [f"{k} ({v})" for k, v in locs.head(6).items()]
            if n_still > 0:                                   # recovered groups do not need the object list
                row["affected_objects"] = objs[:12]
                if len(objs) > 12 or len(locs) > 6:
                    row["affected_truncated"] = True
        if len(ids) >= 3 and n_still > 0:
            row["sla_domains"] = sorted(f["sla_domain"].unique())[:3]
            row["scope_hint"] = ("Many objects share this failure. Check whether they share one host (group_by location "
                                 "with filters error_code). Call get_sla_domains only if they share an SLA domain ("
                                 + ", ".join(sorted(f["sla_domain"].unique())[:2]) + ") and failures started the same "
                                 "day; host-level errors (service unreachable) are not caused by SLA policy.")
        out.append(row)
    out.sort(key=lambda r: (-r["failed"], -r["tasks"]))
    return dict(groups=out[:n], total_groups=len(out))


def _sla_diagnosis(missed, sub) -> str:
    late = int((missed["reason"] == "completed_after_sla_window").sum())
    failed = int((missed["reason"] == "backup_failed").sum())
    if late and not failed:
        return (f"backups SUCCEED but finish after the SLA window (avg {round(float(sub['duration_min'].mean()))} min "
                f"vs {int(sub['sla_window_min'].median())} min window): a performance/capacity problem, not a failure")
    if failed and not late:
        return "backups are FAILING"
    if failed and late:
        return f"mixed: {failed} failed backup(s) and {late} that completed after the window"
    return ""


def _h_sla(df, group_by, sort_by, n, full):
    if not group_by:
        d = df[~df["in_compliance"]].sort_values("date", ascending=False)
        cols = ["date", "object", "object_type", "location" if "location" in d.columns else "cluster",
                "sla_domain", "reason", "duration_min", "sla_window_min"]
        return dict(rows=_clean(d[cols].head(n)), total_rows=len(d))
    out = []
    for key, sub in df.groupby(group_by):
        missed = sub[~sub["in_compliance"]]
        reasons = missed["reason"].value_counts()
        out.append({
            group_by: key, "days_checked": len(sub), "days_missed": len(missed),
            "miss_rate_pct": round(100 * len(missed) / max(len(sub), 1)),
            "reasons": ", ".join(f"{k}:{v}" for k, v in reasons.items()),
            "avg_duration_min": round(float(sub["duration_min"].mean())),
            "sla_window_min": int(sub["sla_window_min"].median()),
            "sla_domain": ", ".join(sorted(sub["sla_domain"].unique())[:2]),
            "diagnosis": _sla_diagnosis(missed, sub),
        })
    out.sort(key=lambda r: (-r["days_missed"], -r["days_checked"]))
    return dict(groups=out[:n], total_groups=len(out))


def _h_capacity(df, group_by, sort_by, n, full):
    dates = sorted(df["date"].unique())
    last = dates[-1]
    recent, earlier = dates[-3:], dates[:-3]
    if group_by in ("", "object", "object_id"):
        latest = df[df["date"] == last].set_index("object_id")
        m = latest[["object", "object_type", "location", "object_state", "env", "owner_app"]].copy()
        m["physical_gb"] = latest["physical_gb"]
        m["logical_gb"] = latest["object_logical_gb"]
        m["dedup_ratio"] = latest["dedup_ratio"]
        m["archive_storage_gb"] = latest["archive_storage_gb"]
        weekly = latest["sla_domain"].astype(str).str.contains("weekly")   # weekly SLAs have no meaningful daily trend
        m["transfer_recent_gb_per_day"] = df[df["date"].isin(recent)].groupby("object_id")["bytes_transferred_gb"].mean()
        if earlier:
            ear = df[df["date"].isin(earlier)].groupby("object_id")["bytes_transferred_gb"].mean()
            m["transfer_earlier_gb_per_day"] = ear
            m["growth_ratio"] = (m["transfer_recent_gb_per_day"] / ear.where(ear > 0)).round(2).where(~weekly)
        order = {"growth_ratio": ("growth_ratio", False), "physical_gb": ("physical_gb", False),
                 "dedup_ratio_low": ("dedup_ratio", True), "archive_storage_gb": ("archive_storage_gb", False),
                 "transfer_recent": ("transfer_recent_gb_per_day", False)}
        default = "growth_ratio" if earlier else "physical_gb"
        col, asc = order.get(sort_by or default, order[default])
        if col not in m.columns:
            col, asc = "physical_gb", False
        poor = m[(m["dedup_ratio"] < 1.5) & (m["physical_gb"] > 500)].sort_values("physical_gb", ascending=False).head(3)
        m = m.sort_values(col, ascending=asc, na_position="last")
        return dict(rows=_clean(m.head(n).reset_index(drop=True)), total_objects=len(m), sorted_by=col,
                    poor_dedup_large_objects=_clean(poor[["object", "object_type", "physical_gb", "dedup_ratio",
                                                         "archive_storage_gb"]].reset_index(drop=True)),
                    note="growth_ratio = recent 3-day avg daily transfer / earlier avg in the window. "
                         "poor_dedup_large_objects = storage-saving candidates (dedup below 1.5x).")
    latest = df[df["date"] == last]
    g = latest.groupby(group_by).agg(objects=("object_id", "nunique"), physical_gb=("physical_gb", "sum"),
                                     logical_gb=("object_logical_gb", "sum"),
                                     archive_storage_gb=("archive_storage_gb", "sum"))
    g["avg_daily_transfer_gb"] = df.groupby(group_by)["bytes_transferred_gb"].sum() / len(dates)
    g = g.sort_values("physical_gb", ascending=False).head(n).reset_index()
    return dict(groups=_clean(g), total_groups=int(latest[group_by].nunique()))


def _h_workloads(df, group_by, sort_by, n, full):
    if group_by:
        g = df.groupby(group_by).agg(objects=("object_id", "count"), local_storage_gb=("local_storage_gb", "sum"),
                                     archival_storage_gb=("archival_storage_gb", "sum"))
        g = g.sort_values("objects", ascending=False).head(n).reset_index()
        return dict(groups=_clean(g), total_groups=int(df[group_by].nunique()))
    d = df
    if sort_by in df.columns and pd.api.types.is_numeric_dtype(df[sort_by]):
        d = df.sort_values(sort_by, ascending=False)
    cols = ["object", "object_type", "object_state", "protection_status", "sla_domain", "last_successful_backup",
            "cluster", "location", "env", "owner_app", "local_storage_gb", "archival_storage_gb"]
    return dict(rows=_clean(d[cols].head(n)), total_rows=len(df))


HANDLERS = {"task_detail": _h_tasks, "sla_compliance": _h_sla, "capacity_daily": _h_capacity,
            "workloads": _h_workloads}


# --------------------------------------------------------------------------- the tools
def list_reports() -> dict:
    """Discover available reports, their columns, and what each is good for."""
    cat = _catalog()
    hints = {
        "task_detail": "Every backup/archival job: status, error_code, error_message, duration. Best for failures.",
        "sla_compliance": "One row per object per day: in_compliance, reason. Best for repeat SLA misses.",
        "capacity_daily": "Daily size, dedup, bytes transferred per object. Best for growth and storage savings.",
        "workloads": "Current inventory: protection_status, SLA, state (Active/Relic), storage. Best for gaps and relics.",
    }
    reports = []
    for _, r in cat.iterrows():
        cols = list(_load(r["dataset"]).columns)
        reports.append(dict(id=int(r["id"]), name=r["name"], category=r["report_category"],
                            good_for=hints[r["dataset"]], columns=cols))
    return dict(reports=reports)


def get_report_data(report, days=7, filters=None, group_by="", sort_by="", top_n=8) -> dict:
    """Pull aggregated rows from a report. Always returns a capped result."""
    try:
        dataset, entry, defaults = _resolve_report(report)
        days, top_n = _clamp(days, 1, 30, 7), _clamp(top_n, 1, MAX_ROWS, 8)
        if dataset == "capacity_daily":
            days = max(days, 14)          # a growth trend needs a baseline; short windows hide spikes
        full = _window(_load(dataset), dataset, days)
        merged = {**defaults, **_as_dict(filters)}
        df = _apply_filters(full, merged)
        res = dict(report=entry["name"], dataset=dataset,
                   window_days=days if dataset != "workloads" else "current inventory",
                   filters_applied=merged, rows_matched=len(df))
        if df.empty:
            res["note"] = "No rows matched. Loosen the filters or widen days."
            return res
        group_by = (group_by or "").strip()
        if group_by and group_by not in df.columns:
            raise ValueError(f"Unknown group_by '{group_by}'. Valid columns: {', '.join(df.columns)}")
        if group_by and group_by in merged and not isinstance(merged[group_by], (list, tuple)):
            raise ValueError(f"group_by '{group_by}' is already fixed to '{merged[group_by]}' by your filter, so it "
                             "would return a single useless group. Group by a different column, such as "
                             "error_code, location, object or cluster.")
        res.update(HANDLERS[dataset](df, group_by, (sort_by or "").strip(), top_n, full))
        return res
    except Exception as e:  # noqa: BLE001  (tool errors go back to the agent, not the user)
        return {"error": str(e)}


def get_events(hours=24, status="Failed", object_name="", cluster="", error_code="", limit=8) -> dict:
    """Recent backup/archival job events in a time window (live-events style)."""
    try:
        hours, limit = _clamp(hours, 1, 720, 24), _clamp(limit, 1, MAX_ROWS, 8)
        df = _load("task_detail")
        df = df[pd.to_datetime(df["start_time"]) >= NOW - timedelta(hours=hours)]
        f = {}
        if _norm_val(status) is not None: f["status"] = status
        if _norm_val(cluster) is not None: f["cluster"] = cluster
        if _norm_val(error_code) is not None: f["error_code"] = error_code
        if _norm_val(object_name) is not None: f["object_contains"] = object_name
        df = _apply_filters(df, f)
        by_err = df[df["status"] == "Failed"]["error_code"].value_counts().head(8).to_dict()
        rows = _clean(df.sort_values("start_time", ascending=False)[
            ["start_time", "object", "location", "cluster", "task_type", "status", "error_code", "error_message"]
        ].head(limit))
        for r in rows:
            r["error_message"] = _trunc(r["error_message"], 110)
        return dict(window_hours=hours, filters_applied=f, events_matched=len(df), failures_by_error_code=by_err,
                    events=rows)
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def get_workloads(object_type="", protection_status="", object_state="", sla_domain="", cluster="",
                  search="", limit=8) -> dict:
    """Current protected-workload inventory (live-workloads style)."""
    try:
        limit = _clamp(limit, 1, MAX_ROWS, 8)
        f = {k: v for k, v in dict(object_type=object_type, protection_status=protection_status,
                                   object_state=object_state, sla_domain=sla_domain, cluster=cluster).items()
             if _norm_val(v) is not None}
        if _norm_val(search) is not None: f["object_contains"] = search
        df = _apply_filters(_load("workloads"), f)
        n_sys = 0
        if "_common" not in str(search).lower():
            n_sys = int((df["object"] == "_Common").sum())
            df = df[df["object"] != "_Common"]
        cols = ["object", "object_type", "object_state", "protection_status", "sla_domain", "last_successful_backup",
                "cluster", "location", "env", "owner_app", "local_storage_gb", "archival_storage_gb"]
        res = dict(filters_applied=f, workloads_matched=len(df), by_protection_status=df["protection_status"]
                   .value_counts().to_dict(), workloads=_clean(df[cols].head(limit)))
        if n_sys:
            res["excluded_system_groups"] = f"{n_sys} expected '_Common' SQL system groups (DoNotProtect by design) hidden"
        if df.empty:
            res["note"] = ("No workloads matched. protection_status and object_state are independent filters; "
                           "relics usually have protection_status Protected. To list relics use ONLY object_state=Relic; "
                           "to list gaps use ONLY protection_status=Unprotected (or DoNotProtect).")
        return res
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def get_clusters(name="") -> dict:
    """Cluster health, capacity and storage runway."""
    try:
        df = _load("clusters")
        note = None
        if _norm_val(name) is not None:
            sub = df[df["cluster"].str.contains(str(name), case=False, regex=False)]
            if sub.empty:
                note = f"No cluster name contains '{name}'; showing all clusters."
            else:
                df = sub
        res = dict(clusters=_clean(df))
        if note: res["note"] = note
        return res
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def get_sla_domains(name="", workload_type="") -> dict:
    """SLA domain definitions, including when each was last modified and what changed."""
    try:
        df = _load("sla_domains").fillna("")
        if name:
            df = df[df["sla_domain"].str.contains(name, case=False, regex=False)]
        if workload_type:
            df = df[df["applies_to"].str.contains(workload_type, case=False, regex=False)]
        return dict(sla_domains=_clean(df))
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


REGISTRY = {f.__name__: f for f in (list_reports, get_report_data, get_events, get_workloads,
                                    get_clusters, get_sla_domains)}


def _fn(name, desc, props=None, required=None):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props or {}, "required": required or []}}}


TOOL_SCHEMAS = [
    _fn("list_reports", "List available Rubrik reports with their columns and what each is good for. "
        "Call this first if you are unsure which report or column to use."),
    _fn("get_report_data",
        "Pull aggregated data from a Rubrik report. Use group_by to find patterns (e.g. group failures by "
        "error_code, location or object), then drill into the top items with filters.",
        {"report": {"type": "string", "description": "Report id or name, e.g. 71 or 'Protection Task Detail_Daily'"},
         "days": {"type": "integer", "description": "Look-back window in days (1-30). 1 = last 24 hours."},
         "filters": {"type": "object", "description": "Column -> value filters, e.g. {\"status\": \"Failed\", "
                     "\"object_type\": \"SQL Server DB\"}. Also supports 'object_contains'. Booleans: "
                     "{\"in_compliance\": false}."},
         "group_by": {"type": "string", "description": "Column to group by, e.g. error_code, location, object, "
                      "cluster, object_type, owner_app. Omit to get individual rows."},
         "sort_by": {"type": "string", "description": "Capacity report: growth_ratio, physical_gb, "
                     "dedup_ratio_low, archive_storage_gb. Inventory: any numeric column."},
         "top_n": {"type": "integer", "description": "Max rows or groups to return (default 8, max 15)."}},
        ["report"]),
    _fn("get_events", "Recent backup/archival job events in the last N hours. Defaults to failures only.",
        {"hours": {"type": "integer", "description": "Look-back window in hours (default 24)."},
         "status": {"type": "string", "description": "Failed (default), Succeeded, or All."},
         "object_name": {"type": "string", "description": "Substring of the object name."},
         "cluster": {"type": "string", "description": "Exact cluster name."},
         "error_code": {"type": "string", "description": "Exact error code."},
         "limit": {"type": "integer", "description": "Max events (default 8, max 15)."}}),
    _fn("get_workloads", "Current workload inventory with protection status, SLA, state (Active/Relic) and storage.",
        {"object_type": {"type": "string", "description": "vSphere VM, Azure VM, SQL Server DB, NAS Share, "
                         "Linux Fileset, Windows Fileset"},
         "protection_status": {"type": "string", "description": "Protected, Unprotected, or DoNotProtect. Do NOT combine "
                               "with object_state=Relic: relics normally have status Protected."},
         "object_state": {"type": "string", "description": "Active or Relic (retired objects still holding storage)"},
         "sla_domain": {"type": "string", "description": "Exact SLA domain name"},
         "cluster": {"type": "string", "description": "Exact cluster name"},
         "search": {"type": "string", "description": "Substring of the object name"},
         "limit": {"type": "integer", "description": "Max rows (default 8, max 15)."}}),
    _fn("get_clusters", "Cluster health, capacity utilization and storage runway in days.",
        {"name": {"type": "string", "description": "Leave empty: there are only two clusters. Never an SLA or workload name."}}),
    _fn("get_sla_domains", "SLA domain definitions: frequency, retention, backup window, last_modified date and "
        "change_note. Use it to correlate failures with recent policy changes.",
        {"name": {"type": "string", "description": "Optional SLA name substring."},
         "workload_type": {"type": "string", "description": "Optional: vSphere VM, Azure VM, SQL Server DB..."}}),
]


def run_tool(name: str, args: dict) -> dict:
    """Single entry point used by the agent. Enforces the read-only allowlist and the output size cap."""
    fn = REGISTRY.get(name)
    if fn is None:
        return {"error": f"Unknown tool '{name}'. Available: {', '.join(REGISTRY)}"}
    try:
        res = fn(**(args or {}))
    except TypeError as e:
        return {"error": f"Bad arguments for {name}: {e}"}
    txt = json.dumps(res, default=str, separators=(",", ":"))
    while len(txt) > MAX_CHARS:                                  # trim the longest list until it fits
        lists = [(k, v) for k, v in res.items() if isinstance(v, list) and len(v) > 1]
        if not lists:
            break
        k, v = max(lists, key=lambda kv: len(json.dumps(kv[1], default=str)))
        res[k] = v[:-1]                                              # drop the least important item, one at a time
        res["truncated"] = True
        txt = json.dumps(res, default=str, separators=(",", ":"))
    return res
