"""
Synthetic Rubrik RSC environment generator -- Rubrik Reporting Intelligence Agent (PILOT)

All names, sizes and errors are INVENTED. Column layouts mimic the real RSC reports
(Protection Report, Object Capacity Overview, Protection Task Detail, SLA Compliance).
Run:  python generate_data.py   ->  writes CSVs into ./data
Seeded, so every run produces identical data. "Today" is fixed at 2026-11-21.
"""
import os, random
from datetime import datetime, timedelta
import numpy as np
import pandas as pd

random.seed(7)
np.random.seed(7)
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
os.makedirs(OUT, exist_ok=True)

TODAY = datetime(2026, 11, 21)
DAYS = 30
DAYLIST = [TODAY - timedelta(days=i) for i in range(DAYS - 1, -1, -1)]  # oldest -> today
FMT = "%Y-%m-%d %H:%M"
def dago(n): return TODAY - timedelta(days=n)
def U(a, b): return random.uniform(a, b)

CC = "rubrik-cc-avs-eus-01"           # Rubrik Cloud Cluster (CDM) in Azure, protects AVS/SQL/NAS/filesets
EXO = "RSC-Exocompute-Azure-EUS"      # cloud-native protection via Exocompute, managed by RSC
VC = "avs-vcenter-eus-01"
SUB = "azure-sub-prod-eus"

# ------------------------------------------------------------------ SLA domains
SLA_ROWS = [
    # name, applies_to, freq_hours, retention_days, archival, window_min, last_modified, change_note
    ("pr_sql_32d", "SQL Server DB", 24, 32, True, 300, dago(120), ""),
    ("np_sql_14d", "SQL Server DB", 24, 14, False, 300, dago(120), ""),
    ("pr_avsvm_30d", "vSphere VM", 24, 30, True, 360, dago(150), ""),
    ("np_avsvm_14d", "vSphere VM", 24, 14, False, 360, dago(150), ""),
    ("np_avsvm_14d_weekly", "vSphere VM", 168, 14, False, 360, dago(90), ""),
    ("pr_azurevm_30d", "Azure VM", 24, 30, True, 90, dago(5),
     "Backup window narrowed from 360 to 90 minutes; effective from the next backup cycle"),
    ("np_azurevm_14d", "Azure VM", 24, 14, False, 360, dago(150), ""),
    ("np_azurevm_14d_weekly", "Azure VM", 168, 14, False, 360, dago(90), ""),
    ("pr_nas_90d", "NAS Share", 24, 90, True, 360, dago(200), ""),
    ("pr_fileset_30d", "Fileset", 24, 30, False, 360, dago(200), ""),
]
SLA = {r[0]: dict(applies_to=r[1], freq=r[2], ret=r[3], arch=r[4], window=r[5]) for r in SLA_ROWS}

# ------------------------------------------------------------------ workload inventory
W = []
def add(name, otype, env, app, cluster, location, logical, sla, state="Active", prot="Protected",
        dedup=None, change=None, host=None):
    W.append(dict(object=name, object_type=otype, env=env, owner_app=app, cluster=cluster,
                  location=location, logical_gb=float(logical), sla_domain=sla, object_state=state,
                  protection_status=prot, dedup=dedup, change_pct=change, host=host))

APPS = {"CLM": "Claims", "ELG": "Eligibility", "PRV": "Provider", "RPT": "Reporting",
        "AUT": "Authorization", "INT": "Integration", "FIN": "Finance"}

# --- AVS VMs (35): 25 prod, 10 non-prod
AVS_RELIC = {"NPR-FIN-WEB02", "NPR-INT-WEB02", "NPR-AUT-UTL01"}
AVS_WEEKLY = {"NPR-CLM-WEB02", "NPR-ELG-WEB02", "NPR-PRV-WEB02", "NPR-RPT-WEB02"}
AVS_UNPROT = {"PRD-AUT-APP02", "PRD-INT-WEB01", "PRD-RPT-UTL01"}
SLOW4 = ["PRD-CLM-APP01", "PRD-CLM-APP02", "PRD-ELG-APP01", "PRD-PRV-APP01", "PRD-RPT-APP01"]
avs = []
for i, a in enumerate(APPS):
    for role in ("APP01", "APP02", "WEB01"):
        avs.append((f"PRD-{a}-{role}", "prod", APPS[a]))
    if i < 4: avs.append((f"PRD-{a}-UTL01", "prod", APPS[a]))
    avs.append((f"NPR-{a}-WEB02", "nonprod", APPS[a]))
    if i >= 4: avs.append((f"NPR-{a}-UTL01", "nonprod", APPS[a]))

eligible = [n for n, e, _ in avs if e == "prod" and n not in AVS_UNPROT and n not in SLOW4]
random.shuffle(eligible)
MAINT = set(eligible[:12])  # VMs on ESXi host avs-esx-02 (maintenance story)
rr = 0
for name, env, app in avs:
    if name in MAINT: host = "avs-esx-02"
    else:
        host = ["avs-esx-01", "avs-esx-03"][rr % 2]; rr += 1
    logical = U(700, 900) if name in SLOW4 else (U(80, 200) if "WEB" in name else U(150, 550))
    if name in AVS_UNPROT: sla, prot, state = "Unprotected", "Unprotected", "Active"
    elif name in AVS_RELIC: sla, prot, state = "np_avsvm_14d", "Protected", "Relic"
    elif name in AVS_WEEKLY: sla, prot, state = "np_avsvm_14d_weekly", "Protected", "Active"
    else: sla, prot, state = ("pr_avsvm_30d" if env == "prod" else "np_avsvm_14d"), "Protected", "Active"
    add(name, "vSphere VM", env, app, CC, f"{VC}/{host}", logical, sla, state, prot,
        dedup=U(2.0, 4.5), change=U(1, 3), host=host)

# --- SQL Server (5 servers, 40 objects incl. 5 _Common system groups)
SQL = {
    "SQLPRD01": ("prod", ["ClaimsDB", "ClaimsHistory", "ClaimsStage", "EligibilityDB", "EligibilityStage",
                          "MemberMaster", "MemberAudit", "EDI_Inbound"]),
    "SQLPRD02": ("prod", ["ProviderDB", "ProviderCredential", "ContractDB", "AuthorizationDB", "AuthWorkflow",
                          "ReferralDB", "ReferralAudit", "UtilMgmtDB"]),
    "SQLPRD03": ("prod", ["FinanceGL", "FinanceAP", "FinanceAR", "PaymentsDB", "ReportingDW", "ReportingStage",
                          "DataMart_Quality"]),
    "SQLNPR01": ("nonprod", ["ClaimsDB_UAT", "EligibilityDB_UAT", "ProviderDB_UAT", "AuthorizationDB_UAT",
                             "ReportingDW_UAT", "FinanceGL_UAT"]),
    "SQLNPR02": ("nonprod", ["ClaimsDB_DEV", "EligibilityDB_DEV", "ProviderDB_DEV", "IntegrationDB_DEV",
                             "ReportingDW_DEV", "TestData_Scratch"]),
}
DB_APP = {"Claims": "Claims", "Eligib": "Eligibility", "Member": "Eligibility", "EDI": "Integration",
          "Provider": "Provider", "Contract": "Provider", "Auth": "Authorization", "Referral": "Authorization",
          "UtilMgmt": "Authorization", "Finance": "Finance", "Payments": "Finance", "Reporting": "Reporting",
          "DataMart": "Reporting", "Integration": "Integration", "TestData": "Shared", "_Common": "Shared"}
def db_app(n):
    for k, v in DB_APP.items():
        if n.startswith(k): return v
    return "Shared"
for srv, (env, dbs) in SQL.items():
    add("_Common", "SQL Server DB", env, "Shared", CC, srv, 5, "Do Not Protect", prot="DoNotProtect",
        dedup=2.0, change=1.0)
    for db in dbs:
        sla = "pr_sql_32d" if env == "prod" else "np_sql_14d"
        prot, state = "Protected", "Active"
        if db == "ReportingDW" and srv == "SQLPRD03": sla, prot = "Do Not Protect", "DoNotProtect"
        if db == "EDI_Inbound": sla, prot = "Unprotected", "Unprotected"
        if db == "TestData_Scratch": state = "Relic"
        logical = 1200 if db == "ClaimsDB" else U(20, 700)
        add(db, "SQL Server DB", env, db_app(db), CC, srv, logical, sla, state, prot,
            dedup=U(1.8, 3.5), change=2.4 if db == "ClaimsDB" else U(1.5, 4))

# --- NAS shares, filesets
add("NASFS01:/claims_docs", "NAS Share", "prod", "Claims", CC, "NASFS01", 6000, "pr_nas_90d", dedup=2.1, change=0.6)
add("NASFS02:/finance_exports", "NAS Share", "prod", "Finance", CC, "NASFS02", 3500, "Unprotected",
    prot="Unprotected", dedup=2.0, change=0.5)
add("NASFS03:/media_scans", "NAS Share", "prod", "Claims", CC, "NASFS03", 18000, "pr_nas_90d", dedup=1.1, change=0.4)
add("LNXFS01:linux_app_fs", "Linux Fileset", "prod", "Integration", CC, "LNXFS01", 450, "pr_fileset_30d", dedup=2.5, change=1.5)
add("WINFS01:win_data_fs", "Windows Fileset", "prod", "Finance", CC, "WINFS01", 600, "pr_fileset_30d", dedup=2.5, change=1.5)

# --- Azure VMs via Exocompute (25)
AZ_BIG = {"azeus-clm-app01", "azeus-clm-app02", "azeus-elg-app01", "azeus-elg-app02", "azeus-prv-app01", "azeus-prv-app02"}
AZ_WEEKLY = {"azeus-clm-web02", "azeus-elg-web02", "azeus-prv-web02"}
AZ_RELIC = {"azeus-rpt-web02", "azeus-aut-web02"}
AZ_UNPROT = {"azeus-fin-app02", "azeus-int-web01"}
az = [f"azeus-{a}-{r}" for a in ("clm", "elg", "prv", "rpt", "aut") for r in ("app01", "app02", "web01", "web02")]
az += ["azeus-int-web01", "azeus-int-app01", "azeus-fin-app01", "azeus-fin-app02", "azeus-fin-web01"]
AZ_APP = {"clm": "Claims", "elg": "Eligibility", "prv": "Provider", "rpt": "Reporting", "aut": "Authorization",
          "int": "Integration", "fin": "Finance"}
for n in az:
    env = "nonprod" if n.endswith("web02") else "prod"
    logical = U(800, 1000) if n in AZ_BIG else U(128, 500)
    if n in AZ_UNPROT: sla, prot, state = "Unprotected", "Unprotected", "Active"
    elif n in AZ_RELIC: sla, prot, state = "np_azurevm_14d", "Protected", "Relic"
    elif n in AZ_WEEKLY: sla, prot, state = "np_azurevm_14d_weekly", "Protected", "Active"
    else: sla, prot, state = ("pr_azurevm_30d" if env == "prod" else "np_azurevm_14d"), "Protected", "Active"
    add(n, "Azure VM", env, AZ_APP[n.split("-")[1]], EXO, SUB, logical, sla, state, prot,
        dedup=U(1.5, 3.0), change=U(1, 3))

for i, w in enumerate(W):
    w["object_id"] = f"OBJ-{i + 1:03d}"
    w["is_active_protected"] = (w["protection_status"] == "Protected" and w["object_state"] == "Active")
    w["weekly_offset"] = random.randint(0, 6)

# ------------------------------------------------------------------ task history (Protection Task Detail)
tasks = []
def add_task(start, dur, w, ttype, status, code="", msg="", gb=0.0):
    tasks.append(dict(
        task_id=f"T{len(tasks) + 100001}", start_time=start.strftime(FMT),
        end_time=(start + timedelta(minutes=dur)).strftime(FMT), duration_min=int(round(dur)),
        object_id=w["object_id"], object=w["object"], object_type=w["object_type"], cluster=w["cluster"],
        location=w["location"], sla_domain=w["sla_domain"], task_type=ttype, status=status,
        error_code=code, error_message=msg, data_transferred_gb=round(gb, 2),
        severity="Critical" if status == "Failed" else "Info", env=w["env"], owner_app=w["owner_app"]))

SLOW_DAYS = {6, 5, 3, 2, 0}                      # 5 of the last 7 days
CLAIMS_SPIKE = {6: 1.5, 5: 2.0, 4: 2.4, 3: 2.7, 2: 2.9, 1: 3.0, 0: 3.1}
SQL02_FAIL = {w["object"] for w in W if w["location"] == "SQLPRD02" and w["is_active_protected"]}

for w in W:
    if not w["is_active_protected"] or w["sla_domain"] not in SLA: continue
    sla = SLA[w["sla_domain"]]
    for day in DAYLIST:
        n = (TODAY - day).days
        if sla["freq"] == 168 and n % 7 != w["weekly_offset"]: continue
        ot, name = w["object_type"], w["object"]
        window = 90 if (w["sla_domain"] == "pr_azurevm_30d" and n <= 4) else sla["window"]
        offset = random.randint(0, 45)
        start = day + timedelta(minutes=offset)
        change_gb = w["logical_gb"] * w["change_pct"] / 100 * U(0.8, 1.2)
        if name == "ClaimsDB": change_gb *= CLAIMS_SPIKE.get(n, 1.0)
        if ot == "vSphere VM": dur = min(110, 15 + w["logical_gb"] / 12 * U(0.7, 1.3))
        elif ot == "SQL Server DB": dur = 10 + w["logical_gb"] / 20 * U(0.7, 1.3)
        elif ot == "Azure VM": dur = U(100, 160) if name in AZ_BIG else U(20, 40)
        elif ot == "NAS Share": dur = w["logical_gb"] / 200 * U(0.8, 1.2)
        else: dur = U(15, 30)

        if name in SQL02_FAIL and n <= 3:
            add_task(start, 1, w, "Backup", "Failed", "RBS_UNREACHABLE",
                     "Unable to connect to the Rubrik Backup Service on host SQLPRD02 (connection refused)")
        elif name in MAINT and n == 1:
            add_task(day + timedelta(minutes=random.randint(120, 170)), random.randint(2, 8), w, "Backup", "Failed",
                     "VM_SNAPSHOT_FAILED",
                     "vSphere snapshot task canceled: ESXi host avs-esx-02 entered maintenance mode")
        elif name in AZ_BIG and n <= 4:
            add_task(start, window - offset, w, "Backup", "Failed", "SLA_WINDOW_EXCEEDED",
                     "Backup canceled: exceeded SLA backup window of 90 minutes (window reduced by SLA policy update)",
                     change_gb * U(0.3, 0.6))
        elif name == "NASFS01:/claims_docs" and n <= 2:
            add_task(start, 2, w, "Backup", "Failed", "NAS_SMB_AUTH_FAILED",
                     "Access denied to share NASFS01:/claims_docs: SMB credentials rejected")
        elif name == "LNXFS01:linux_app_fs" and n <= 1:
            add_task(start, 3, w, "Backup", "Failed", "FILESET_PATH_NOT_FOUND",
                     "Fileset include path /var/app/exports not found on host LNXFS01")
        else:
            if name in SLOW4 and n in SLOW_DAYS: dur = U(330, 470)
            if random.random() < 0.012:
                add_task(start, random.randint(3, 10), w, "Backup", "Failed", "TRANSIENT_NETWORK_ERROR",
                         "Transient network timeout communicating with host; next cycle succeeded")
                continue
            add_task(start, dur, w, "Backup", "Succeeded", gb=change_gb)
            if sla["arch"] and w["env"] == "prod":
                astart = start + timedelta(minutes=int(dur) + 30)
                if random.random() < 0.04:
                    add_task(astart, random.randint(10, 40), w, "Archival", "Failed", "ARCHIVAL_TARGET_THROTTLED",
                             "Archival to Azure Blob throttled; will retry on next cycle")
                else:
                    add_task(astart, U(10, 60), w, "Archival", "Succeeded", gb=change_gb * 0.9)

tdf = pd.DataFrame(tasks).sort_values("start_time").reset_index(drop=True)
tdf.to_csv(f"{OUT}/task_detail.csv", index=False)

# ------------------------------------------------------------------ SLA compliance (derived from backup tasks)
bk = tdf[tdf.task_type == "Backup"].copy()
bk["start_dt"] = pd.to_datetime(bk.start_time)
bk["date"] = bk.start_dt.dt.strftime("%Y-%m-%d")
bk["offset"] = (bk.start_dt - bk.start_dt.dt.normalize()).dt.total_seconds() / 60
def _hist_window(r):
    if r.sla_domain == "pr_azurevm_30d":          # window was 360 min until the policy change took effect (4 days ago)
        return 90 if (TODAY - pd.Timestamp(r.date).to_pydatetime()).days <= 4 else 360
    return SLA[r.sla_domain]["window"]
bk["window"] = bk.apply(_hist_window, axis=1)
bk["late"] = (bk.status == "Succeeded") & ((bk.offset + bk.duration_min) > bk.window)
bk["in_compliance"] = (bk.status == "Succeeded") & (~bk.late)
bk["reason"] = np.where(bk.status == "Failed", "backup_failed", np.where(bk.late, "completed_after_sla_window", ""))
comp = bk[["date", "object_id", "object", "object_type", "cluster", "sla_domain", "env", "owner_app",
           "in_compliance", "reason", "duration_min", "window"]].rename(columns={"window": "sla_window_min"})
comp.insert(6, "expected_snapshots", 1)
comp.insert(7, "successful_snapshots", comp.in_compliance.astype(int))
comp.to_csv(f"{OUT}/sla_compliance.csv", index=False)

# ------------------------------------------------------------------ storage + inventory (Protection Report columns)
for w in W:
    phys = w["logical_gb"] / w["dedup"]
    w["physical_gb"] = phys
    ret = SLA[w["sla_domain"]]["ret"] if w["sla_domain"] in SLA else 0
    if w["cluster"] == CC:
        w["local_raw"] = phys * (1 + ret * w["change_pct"] / 100 * 0.5) if ret else (phys * 1.2 if w["object_state"] == "Relic" else 0)
    else:
        w["local_raw"] = 0.0
cc_total_raw = sum(w["local_raw"] for w in W if w["cluster"] == CC)
CC_TOTAL_TB, CC_USED_TB, CC_GROWTH_TB = 96.0, 87.4, 0.62
scale = CC_USED_TB * 1024 / cc_total_raw
for w in W:
    w["local_storage_gb"] = round(w["local_raw"] * scale, 2)
    sla_arch = w["sla_domain"] in SLA and SLA[w["sla_domain"]]["arch"]
    if w["cluster"] == EXO:
        base = w["physical_gb"] * (1 + 30 * w["change_pct"] / 100 * 0.8) * (3 if w["object_state"] == "Relic" else 1)
        w["archival_storage_gb"] = round(base * 2.0, 2) if w["protection_status"] == "Protected" else 0.0
    elif sla_arch or w["object_state"] == "Relic":
        w["archival_storage_gb"] = round(w["local_storage_gb"] * U(0.6, 1.2), 2)
    else: w["archival_storage_gb"] = 0.0

last_ok = tdf[(tdf.task_type == "Backup") & (tdf.status == "Succeeded")].groupby("object_id").end_time.max()
last_arch = tdf[(tdf.task_type == "Archival") & (tdf.status == "Succeeded")].groupby("object_id").end_time.max()
inv = []
for w in W:
    oid = w["object_id"]
    if oid in last_ok.index: lsb = last_ok[oid]
    elif w["object_state"] == "Relic": lsb = (dago(random.randint(40, 75))).strftime(FMT)
    else: lsb = "N/A"
    if oid in last_arch.index: la = last_arch[oid]
    elif w["object_state"] == "Relic" and w["archival_storage_gb"] > 0: la = (dago(random.randint(40, 75))).strftime(FMT)
    else: la = "N/A"
    inv.append(dict(object_id=oid, object=w["object"], object_type=w["object_type"], object_state=w["object_state"],
                    protection_status=w["protection_status"], sla_domain=w["sla_domain"],
                    last_successful_backup=lsb, latest_archival=la, latest_replication="N/A",
                    cluster=w["cluster"], location=w["location"], env=w["env"], owner_app=w["owner_app"],
                    local_storage_gb=w["local_storage_gb"], archival_storage_gb=w["archival_storage_gb"]))
pd.DataFrame(inv).to_csv(f"{OUT}/workloads.csv", index=False)

# ------------------------------------------------------------------ daily capacity (Object Capacity Overview columns)
xfer = tdf[(tdf.task_type == "Backup") & (tdf.status == "Succeeded")].assign(d=lambda x: x.start_time.str[:10]) \
        .groupby(["object_id", "d"]).data_transferred_gb.sum()
cap = []
for w in W:
    for day in DAYLIST:
        n = (TODAY - day).days
        d = day.strftime("%Y-%m-%d")
        gr = 0.002 if w["object"] == "ClaimsDB" else 0.0006
        logical = w["logical_gb"] * (1 - gr * n)
        dd = w["dedup"] * U(0.98, 1.02)
        cap.append(dict(date=d, object_id=w["object_id"], object=w["object"], object_type=w["object_type"],
                        object_state=w["object_state"], protection_status=w["protection_status"],
                        sla_domain=w["sla_domain"], cluster=w["cluster"], location=w["location"], env=w["env"],
                        owner_app=w["owner_app"], object_logical_gb=round(logical, 2),
                        physical_gb=round(logical / dd, 2),
                        bytes_transferred_gb=round(float(xfer.get((w["object_id"], d), 0.0)), 2),
                        dedup_ratio=round(dd, 2), logical_dedup_ratio=round(dd * 1.3, 2),
                        data_reduction_pct=round((1 - 1 / dd) * 100),
                        archive_storage_gb=round(w["archival_storage_gb"] * (1 - 0.001 * n), 2)))
pd.DataFrame(cap).to_csv(f"{OUT}/capacity_daily.csv", index=False)

# ------------------------------------------------------------------ clusters, SLA domains, report catalog
pd.DataFrame([
    dict(cluster=CC, cluster_type="Rubrik Cloud Cluster (CDM) in Azure", location="Azure East US (AVS)", status="Connected",
         node_count=4, total_capacity_tb=CC_TOTAL_TB, used_capacity_tb=CC_USED_TB,
         utilization_pct=round(CC_USED_TB / CC_TOTAL_TB * 100, 1), daily_growth_tb=CC_GROWTH_TB,
         storage_runway_days=round((CC_TOTAL_TB - CC_USED_TB) / CC_GROWTH_TB, 1)),
    dict(cluster=EXO, cluster_type="RSC Exocompute (cloud-native)", location="Azure East US", status="Connected",
         node_count=None, total_capacity_tb=None, used_capacity_tb=None, utilization_pct=None,
         daily_growth_tb=None, storage_runway_days=None),
]).to_csv(f"{OUT}/clusters.csv", index=False)

pd.DataFrame([dict(sla_domain=r[0], applies_to=r[1], frequency_hours=r[2], retention_days=r[3], archival=r[4],
                   backup_window_minutes=r[5], last_modified=r[6].strftime("%Y-%m-%d"), change_note=r[7])
              for r in SLA_ROWS]).to_csv(f"{OUT}/sla_domains.csv", index=False)

pd.DataFrame([
    dict(id=7, name="Object Capacity Overview_Daily", report_category="CAPACITY_MANAGEMENT",
         report_view_type="OBJECT_CAPACITY (placeholder)", scheduled_reports_count=1, dataset="capacity_daily"),
    dict(id=46, name="Protection Report_VMware_Infra", report_category="HEALTH_AND_PERFORMANCE",
         report_view_type="PROTECTION_REPORT", scheduled_reports_count=1, dataset="workloads"),
    dict(id=57, name="VM Protection Report", report_category="HEALTH_AND_PERFORMANCE",
         report_view_type="PROTECTION_REPORT", scheduled_reports_count=0, dataset="workloads"),
    dict(id=68, name="Daily_Protection Report_Azure_VMs", report_category="HEALTH_AND_PERFORMANCE",
         report_view_type="PROTECTION_REPORT", scheduled_reports_count=1, dataset="workloads"),
    dict(id=71, name="Protection Task Detail_Daily", report_category="HEALTH_AND_PERFORMANCE",
         report_view_type="PROTECTION_TASK_DETAIL (placeholder)", scheduled_reports_count=1, dataset="task_detail"),
    dict(id=72, name="SLA Compliance_Daily", report_category="SLA_COMPLIANCE (placeholder)",
         report_view_type="SLA_COMPLIANCE (placeholder)", scheduled_reports_count=1, dataset="sla_compliance"),
]).to_csv(f"{OUT}/reports_catalog.csv", index=False)

print(f"workloads={len(W)} tasks={len(tdf)} compliance_rows={len(comp)} capacity_rows={len(cap)}")
