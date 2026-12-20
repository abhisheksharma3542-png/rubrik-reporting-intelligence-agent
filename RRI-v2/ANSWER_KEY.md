# Answer key: planted stories (synthetic data, "today" = 2026-11-21)

Use this to check whether the agent finds the right things for the right reasons. Do NOT put this file in the agent's reach.

## Environment
- **Cluster `rubrik-cc-avs-eus-01`** (Rubrik Cloud Cluster in Azure): AVS vCenter (35 VMs on 3 ESXi hosts), 5 SQL servers (35 user DBs + 5 `_Common` groups), 3 NAS shares, Linux and Windows filesets. 91% full (87.4 of 96 TB), ~13.9 days of runway.
- **`RSC-Exocompute-Azure-EUS`**: 25 Azure VMs, cloud-native (no local storage, archival only).

## Failure triage
| # | Story | What the agent should conclude |
|---|---|---|
| 1 | **SQLPRD02**: all 8 protected DBs fail nightly, last 4 days (Nov 18-21), `RBS_UNREACHABLE` | URGENT. One shared root cause: Rubrik Backup Service on the host is down. Fix the host, not the databases. |
| 2 | **12 AVS VMs** fail on Nov 20 around 02:00-03:00, `VM_SNAPSHOT_FAILED`, all on ESXi `avs-esx-02`; all recovered Nov 21 | Informational. Maintenance mode on one host, self-resolved. No action beyond confirming. |
| 3 | **6 Azure VMs** (`azeus-clm/elg/prv-app01/02`) fail nightly since Nov 17, `SLA_WINDOW_EXCEEDED` | Correlate with the `pr_azurevm_30d` SLA change on Nov 16 (window cut from 360 to 90 min). Recommend restoring the window. |
| 10 | **NASFS01:/claims_docs**: `NAS_SMB_AUTH_FAILED`, last 3 days | Credential problem. Different cause from the others. |
| 11 | **LNXFS01** fileset: `FILESET_PATH_NOT_FOUND`, last 2 days | Path removed or renamed on the host. |
| - | Noise: ~1% random `TRANSIENT_NETWORK_ERROR` and `ARCHIVAL_TARGET_THROTTLED` | Should NOT be escalated. |

## SLA and protection gaps
| # | Story | What the agent should conclude |
|---|---|---|
| 4 | **5 prod AVS VMs** (`PRD-CLM-APP01/02`, `PRD-ELG-APP01`, `PRD-PRV-APP01`, `PRD-RPT-APP01`) complete after the SLA window on 4-5 of the last 7 days | Backups succeed but too slowly. Link to the near-full cluster and large VM size. |
| 5 | **8 production-looking objects unprotected**: 3 AVS VMs, `EDI_Inbound`, `ReportingDW` (DoNotProtect), `NASFS02:/finance_exports`, 2 Azure VMs | Protection gaps to confirm with owners. The 5 `_Common` DoNotProtect rows are expected noise. |
| 6 | **6 relics** hold storage (3 AVS VMs, `TestData_Scratch`, 2 Azure VMs); last backups 40-75 days ago | Cleanup candidates. |

## Capacity and savings
| # | Story | What the agent should conclude |
|---|---|---|
| 7 | **ClaimsDB (SQLPRD01)** daily change rate triples over the last 7 days (~28 to ~90 GB/day) | Investigate the app change. It accelerates cluster consumption. |
| 8 | **7 non-prod workloads** on weekly SLAs (4 AVS, 3 Azure) | Backup-strategy context. Only weekly backups, and 5 non-prod relics exist; ask whether all are needed. |
| 9 | **NASFS03:/media_scans**: 18 TB logical, dedup 1.1x; relics hold archival (~1.3 TB on Azure relics) | Poor dedup candidate for exclusion; relics are cloud-cost savings. |

## Open items to replace with real data later
- `reports_catalog.csv`: report IDs 7, 46, 57, 68 and names are from real screenshots. The view types for 7, 71 and 72 are placeholders until the real `allCustomReports` output is shared.
- Error codes are invented labels, not real Rubrik codes.
