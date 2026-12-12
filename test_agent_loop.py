"""
Offline tests for the agent loop and tools. No Ollama needed: a scripted fake model stands in for the LLM.
These prove the guardrails, stop conditions and evidence logic work. They do NOT test answer quality
(that needs the real model -- see the answer key).

Run:  python test_agent_loop.py
"""
import json
from types import SimpleNamespace as NS

import agent
import tools


def call(_tool, **args):
    return NS(message=NS(content="", tool_calls=[NS(function=NS(name=_tool, arguments=args))]))


def say(text):
    return NS(message=NS(content=text, tool_calls=None))


def scripted(*responses):
    it = iter(responses)
    def chat(model, messages, use_tools=True):
        return next(it)
    return chat


BROAD = "What needs attention today?"
FAILS = dict(report=71, days=1, filters={"status": "Failed"}, group_by="error_code")
FAILS7 = dict(report=71, days=7, filters={"status": "Failed"}, group_by="error_code")
SLA7 = dict(report=72, days=7, filters={"in_compliance": False}, group_by="object")

# evidence ids: E1 failures, E2 sla, E3 gaps, E4 relics, E5 clusters, E6 capacity, E7 sla domains
FULL_SWEEP = [call("get_report_data", **FAILS7), call("get_report_data", **SLA7),
              call("get_workloads", protection_status="Unprotected,DoNotProtect"),
              call("get_workloads", object_state="Relic"), call("get_clusters"),
              call("get_report_data", report=7, days=14, top_n=5), call("get_sla_domains")]
ALL_FINDINGS = (
    "### Urgent\n"
    "- RBS_UNREACHABLE on SQLPRD02 [E1]\n"
    "- SLA_WINDOW_EXCEEDED hits azeus-clm-app01 after the pr_azurevm_30d window change [E1][E2][E7]\n"
    "- NAS_SMB_AUTH_FAILED is recurring [E1]\n"
    "- cluster rubrik-cc-avs-eus-01 has a short runway [E5]\n"
    "### Needs attention\n"
    "- unprotected production workloads [E3]\n"
    "- relics such as NPR-AUT-UTL01 still hold storage [E4]\n"
    "- ClaimsDB change rate is growing; NASFS03:/media_scans has poor dedup [E6]\n"
    "### Recommended actions\n1. Fix SQLPRD02 [E1]")
NO_POLICY = ALL_FINDINGS.replace("[E7]", "[E1]")      # cites only evidence that exists before get_sla_domains is called


# ------------------------------------------------------------------ loop mechanics
def test_normal_path():
    r = agent.run_agent("q", chat_fn=scripted(
        call("get_report_data", **FAILS), say("Urgent: SQLPRD02 databases fail with RBS_UNREACHABLE [E1].")))
    assert r.status == "answered" and len(r.steps) == 1 and "E1" in r.evidence


def test_invented_name_is_caught_and_fixed():
    r = agent.run_agent("q", chat_fn=scripted(
        call("get_report_data", **FAILS), say("Urgent: SQLPRD09 is down [E1]."),
        say("Urgent: SQLPRD02 is down [E1].")))
    assert r.status == "answered" and "SQLPRD02" in r.answer


def test_answer_without_tools_is_sent_back():
    r = agent.run_agent("q", chat_fn=scripted(
        say("Everything looks fine."), call("get_clusters"), say("Cluster rubrik-cc-avs-eus-01 is at 91% [E1].")))
    assert r.status == "answered" and len(r.steps) == 1


def test_missing_citation_is_sent_back():
    r = agent.run_agent("q", chat_fn=scripted(
        call("get_clusters"), say("The cluster is nearly full."), say("The cluster is 91% full [E1].")))
    assert r.status == "answered" and "[E1]" in r.answer


def test_bad_citation_is_sent_back():
    r = agent.run_agent("q", chat_fn=scripted(call("get_clusters"), say("Nearly full [E7]."), say("Nearly full [E1].")))
    assert r.status == "answered"


def test_repeat_loop_escalates():
    r = agent.run_agent("q", chat_fn=scripted(*[call("get_clusters")] * 6))
    assert r.status == "escalated" and "repeating" in r.answer


def test_tool_error_then_recovery():
    r = agent.run_agent("q", chat_fn=scripted(
        call("get_report_data", report=71, filters={"stat": "Failed"}), call("get_report_data", **FAILS),
        say("RBS_UNREACHABLE is the top error [E2].")))
    assert r.status == "answered" and r.steps[0]["error"] and not r.steps[1]["error"]


def test_repeated_tool_errors_escalate():
    bad = lambda i: call("get_report_data", report=71, filters={f"bad{i}": 1})
    r = agent.run_agent("q", chat_fn=scripted(bad(1), bad(2), bad(3), bad(4)))
    assert r.status == "escalated" and "tool errors" in r.answer


def test_unknown_tool_is_blocked():
    r = agent.run_agent("q", chat_fn=scripted(
        call("delete_snapshot", id=1), call("get_clusters"), say("Cluster at 91% [E2].")))
    assert r.steps[0]["error"] and r.status == "answered"           # read-only allowlist holds


def test_step_limit_flags_for_human():
    seq = [call("get_clusters"), call("get_sla_domains"), call("get_events"), say("Partial: cluster at 91% [E1].")]
    r = agent.run_agent("q", max_steps=3, chat_fn=scripted(*seq))
    assert r.status == "escalated" and "Step limit" in r.answer


def test_model_unreachable_escalates():
    def boom(model, messages, use_tools=True):
        raise ConnectionError("refused")
    r = agent.run_agent("q", chat_fn=boom)
    assert r.status == "escalated" and "Ollama" in r.answer


# ------------------------------------------------------------------ completeness (broad questions)
def test_broad_question_requires_coverage():
    r = agent.run_agent(BROAD, chat_fn=scripted(
        call("get_report_data", **FAILS),
        say("SQLPRD02 fails [E1]."),                                # only failures covered -> sent back
        call("get_clusters"), call("get_workloads", protection_status="Unprotected,DoNotProtect"),
        call("get_workloads", object_state="Relic"),
        call("get_report_data", report=72, days=7, filters={"in_compliance": False}, group_by="object"),
        call("get_report_data", report=7, days=14, top_n=5),
        say("SQLPRD02 fails [E1]; cluster rubrik-cc-avs-eus-01 runway is short [E2]; unprotected workloads exist [E3]; "
            "relics such as NPR-AUT-UTL01 hold storage [E4]; azeus-clm-app01 misses SLA [E5]; "
            "ClaimsDB is growing and NASFS03:/media_scans has poor dedup [E6].")))
    assert r.status == "answered" and len(r.steps) == 6 and "Not checked" not in r.answer


def test_empty_evidence_does_not_count_as_coverage():
    ans = "SQLPRD02 fails [E1]; cluster runway is short [E3]."
    r = agent.run_agent(BROAD, chat_fn=scripted(
        call("get_report_data", **FAILS),
        call("get_workloads", object_state="Relic", protection_status="DoNotProtect"),   # matches nothing
        call("get_clusters"), say(ans), say(ans), say(ans)))                           # nudged twice, then flagged
    assert r.status == "answered" and "Not checked" in r.answer and "sla" in r.answer


def test_workloads_call_must_target_gaps_or_relics():
    protected_only = tools.run_tool("get_workloads", {"protection_status": "Protected", "object_type": "SQL Server DB"})
    ev = {"E1": dict(tool="get_workloads", raw="", has_data=True, data=protected_only)}
    assert not {"protection gaps", "relics"} & agent._coverage(ev)        # a random get_workloads call is not a gap check


def test_policy_check_required_for_multi_object_recurring_failures():
    r = agent.run_agent(BROAD, chat_fn=scripted(*FULL_SWEEP[:6], say(NO_POLICY), call("get_sla_domains"),
                                                say(ALL_FINDINGS)))
    assert r.status == "answered" and len(r.steps) == 7                 # sent back until get_sla_domains was called


def test_policy_check_requires_the_specific_sla_domain():
    r = agent.run_agent(BROAD, chat_fn=scripted(
        *FULL_SWEEP[:6], call("get_sla_domains", name="pr_sql_32d"),     # wrong domain: does not count
        say(NO_POLICY), call("get_sla_domains"), say(ALL_FINDINGS)))
    assert r.status == "answered" and len(r.steps) == 8


# ------------------------------------------------------------------ reviewer
def test_reviewer_demands_missing_findings():
    r = agent.run_agent(BROAD, chat_fn=scripted(
        *FULL_SWEEP, say("### Urgent\n- RBS_UNREACHABLE on SQLPRD02 [E1]"), say(ALL_FINDINGS)))
    assert r.status == "answered" and "Review addendum" not in r.answer


def test_reviewer_catches_misfiled_recurring_failure():
    misfiled = ALL_FINDINGS.replace("- NAS_SMB_AUTH_FAILED is recurring [E1]\n", "") + \
        "\n### Informational\n- NAS_SMB_AUTH_FAILED is recurring [E1]"
    r = agent.run_agent(BROAD, chat_fn=scripted(*FULL_SWEEP, say(misfiled), say(ALL_FINDINGS)))
    assert r.status == "answered" and "Review addendum" not in r.answer and "Informational" not in r.answer


def test_reviewer_flags_duplicates_and_misfiled_cluster():
    bad = (ALL_FINDINGS.replace("- cluster rubrik-cc-avs-eus-01 has a short runway [E5]\n", "")
           .replace("### Recommended actions", "- RBS_UNREACHABLE again [E1]\n### Informational\n"
                    "- cluster rubrik-cc-avs-eus-01 has a short runway [E5]\n### Recommended actions"))
    r = agent.run_agent(BROAD, chat_fn=scripted(*FULL_SWEEP, say(bad), say(ALL_FINDINGS)))
    assert r.status == "answered" and "Review addendum" not in r.answer and "Informational" not in r.answer


def test_short_runway_cluster_must_be_urgent():
    bad = (ALL_FINDINGS.replace("- cluster rubrik-cc-avs-eus-01 has a short runway [E5]\n", "")
           .replace("### Recommended actions", "- cluster rubrik-cc-avs-eus-01 has a short runway [E5]\n### Recommended actions"))
    r = agent.run_agent(BROAD, chat_fn=scripted(*FULL_SWEEP, say(bad), say(ALL_FINDINGS)))
    assert r.status == "answered" and "Review addendum" not in r.answer


def test_wrong_host_attribution_is_caught():
    """Real failure from the pilot: the agent blamed SQLPRD01 / ClaimsDB for an outage that is on SQLPRD02."""
    bad = ALL_FINDINGS.replace("RBS_UNREACHABLE on SQLPRD02 [E1]", "RBS_UNREACHABLE on SQLPRD01 hitting ClaimsDB [E1]")
    r = agent.run_agent(BROAD, chat_fn=scripted(*FULL_SWEEP, say(bad), say(ALL_FINDINGS)))
    assert r.status == "answered" and "SQLPRD01" not in r.answer and len(r.steps) == 7


def test_growth_must_be_mentioned_in_context():
    """Real failure: ClaimsDB was mentioned only as a failing DB, which wrongly satisfied the growth finding."""
    bad = ALL_FINDINGS.replace("ClaimsDB change rate is growing; ", "ClaimsDB also failed; ")
    r = agent.run_agent(BROAD, chat_fn=scripted(*FULL_SWEEP, say(bad), say(ALL_FINDINGS)))
    assert r.status == "answered" and "growing" in r.answer


def test_unresolved_review_findings_are_appended_not_hidden():
    bad = "### Urgent\n- RBS_UNREACHABLE on SQLPRD02 [E1]"
    r = agent.run_agent(BROAD, chat_fn=scripted(*FULL_SWEEP, say(bad), say(bad), say(bad)))   # two revisions, then addendum
    assert "Review addendum" in r.answer and "SLA_WINDOW_EXCEEDED" in r.answer and "not protected" in r.answer.lower()


# ------------------------------------------------------------------ tools
def test_group_by_fixed_column_is_rejected():
    res = tools.run_tool("get_report_data", {"report": 71, "filters": {"status": "Failed"}, "group_by": "status"})
    assert "error" in res and "error_code" in res["error"]


def test_failure_groups_show_recovery():
    r = tools.run_tool("get_report_data", FAILS7)
    g = {x["error_code"]: x for x in r["groups"]}
    assert g["RBS_UNREACHABLE"]["objects_still_failing"] == 8 and "RECURRING" in g["RBS_UNREACHABLE"]["pattern"]
    assert g["VM_SNAPSHOT_FAILED"]["objects_still_failing"] == 0 and "recovered" in g["VM_SNAPSHOT_FAILED"]["pattern"]
    assert g["SLA_WINDOW_EXCEEDED"]["objects_still_failing"] == 6
    assert "RECURRING" not in g["TRANSIENT_NETWORK_ERROR"]["pattern"]      # scattered noise must not look like an outage


def test_failure_groups_name_the_affected_hosts_and_objects():
    r = tools.run_tool("get_report_data", FAILS7)
    g = {x["error_code"]: x for x in r["groups"]}
    assert r["total_groups"] == len(r["groups"]) == 7 and not r.get("truncated")       # nothing silently trimmed
    assert g["RBS_UNREACHABLE"]["affected_locations"][0].startswith("SQLPRD02") and len(g["RBS_UNREACHABLE"]["affected_objects"]) == 8
    assert g["SLA_WINDOW_EXCEEDED"]["affected_locations"][0].startswith("azure-sub-prod-eus")
    assert "azeus-clm-app01" in g["SLA_WINDOW_EXCEEDED"]["affected_objects"]
    assert len(json.dumps(r, separators=(",", ":"))) <= tools.MAX_CHARS


def test_typical_nights_not_max():
    g = {x["error_code"]: x for x in tools.run_tool("get_report_data", FAILS7)["groups"]}
    assert g["RBS_UNREACHABLE"]["typical_nights_failed_per_object"] == 4
    assert g["SLA_WINDOW_EXCEEDED"]["sla_domains"] == ["pr_azurevm_30d"]


def test_forgiving_tool_arguments():
    assert len(tools.run_tool("get_clusters", {"name": "*"})["clusters"]) == 2
    all_types = "vSphere VM, Azure VM, SQL Server DB, NAS Share, Linux Fileset, Windows Fileset"
    assert tools.run_tool("get_workloads", {"object_type": all_types, "protection_status": "Unprotected"})["workloads_matched"] == 7
    assert tools.run_tool("get_report_data", {"report": "Capacity Usage_Daily", "days": 7})["dataset"] == "capacity_daily"
    err = tools.run_tool("get_report_data", {"report": "Banana"})["error"]
    assert "Valid reports" in err and "71 = " in err


def test_savings_and_dedup_signals_and_system_groups_hidden():
    cap = tools.run_tool("get_report_data", {"report": 7, "days": 14, "top_n": 3})
    assert cap["poor_dedup_large_objects"][0]["object"].startswith("NASFS03")
    w = tools.run_tool("get_workloads", {"protection_status": "Unprotected,DoNotProtect"})
    assert w["workloads_matched"] == 8 and "excluded_system_groups" in w   # 7 Unprotected + ReportingDW, no _Common noise


def test_sla_diagnosis_and_capacity_window():
    g = {x["object"]: x for x in tools.run_tool("get_report_data", SLA7 | {"top_n": 15})["groups"]}
    assert "SUCCEED but finish after" in g["PRD-CLM-APP01"]["diagnosis"]
    assert "FAILING" in g["azeus-clm-app01"]["diagnosis"]
    cap = tools.run_tool("get_report_data", {"report": 7, "days": 7, "top_n": 3})
    assert cap["window_days"] == 14 and cap["rows"][0]["object"] == "ClaimsDB"


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print("PASS", t.__name__)
    print(f"\n{len(tests)} tests passed")
