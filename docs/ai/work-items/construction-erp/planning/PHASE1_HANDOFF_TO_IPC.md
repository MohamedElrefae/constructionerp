# Phase 1 handoff for IPC planning

**Prepared** 2 December 2026  
**Repository** `MohamedElrefae/constructionerp`, `develop`  
**Released application baseline** `8d88b4148c04bab1d129a0985ccaa587ea30695d`  
**Sign-off and CI correction baseline** `ba73f9e1f986795f2914712e6da0ba05fa77b2ef`  
**Working site for this engagement** `v16.localhost` only

## Status and purpose

Phase 1 was signed off after public `develop` received the Phase 1 candidate and its checks passed. The subsequent owner sign-off for 19 reviewed SQL suppressions and the test correction are included in `ba73f9e`. The current document records the handoff to the team preparing the IPC plan. The [original Phase 1 plan](PHASE1_VO_STAGES_PROGRESS_PLAN.md) records the design and its original pre-execution baseline. Read this handoff for completion status.

The [Phase 1 user guide](PHASE1_USER_GUIDE.md) covers setup, revisions, stage plans, measurement, QS review and handoff use. The earlier [WBS and stages guide](../../WBS/wbs_stages_user_guide.md) covers execution locations and mappings. The [pilot plan](construction-erp-pilot-plan.md) records the wider construction ERP roadmap and the decisions requiring contract-specific confirmation.

## Delivered capability

- **Scope and pricing** — Government Direct drawing and instruction revisions retain the source, effective date, approval evidence and quantity. Scope approval and commercial pricing are separate. Pending pricing does not introduce newly recognized value. The banded valuation service records the approved rate basis and factor and feeds item, structure and header revised values.
- **Stage reconciliation** — A planner can prepare and apply a Stage Plan Revision against the effective planning quantity. Apply checks the current mapping and stage state under lock and records the allocation and over-plan evidence. Measured work remains visible when its plan is reduced or a stage is omitted.
- **Measurement ledger** — Dated measurements support staged and direct items, independent submission and project-authorized QS acceptance or rejection, accepted-only rollups, linked corrections and repeat-safe opening balances. Accepted history and submitted evidence are protected from ordinary edits.
- **Location entry and historical handoff** — Users can load eligible stages for an execution location. The cutoff API resolves accepted quantities, late activity, applicable scope and rates, and historical location data for authorized users. It fails closed when a complete BOQ handoff cannot be disclosed.
- **Access boundary** — The approved parent-read rule permits users with the applicable measurement role and scope to create and edit Draft measurements on a readable header. This includes editing another user's Draft within the permitted scope. QS review separately requires project authority and an independent reviewer. Deletion retains the header-write requirement.

## Evidence and deployment state

Public `develop` CI at `8d88b41` passed the Server and Stage-2 jobs. Linters passed separately on the same commit. The curated customer artifact passed on the candidate at that SHA. After the owner signed the SQL suppressions, public `develop` advanced to `ba73f9e`; [CI](https://github.com/MohamedElrefae/constructionerp/actions/runs/46912398251) and [Linters](https://github.com/MohamedElrefae/constructionerp/actions/runs/46912469231) passed. The curated artifact job is skipped on `develop`; the prior candidate result was compared with the later artifact and reported as 702 identical files. That is an equivalence assessment rather than an execution of the curated job at `ba73f9e`.

The Phase 1 evidence bundle is stored at `/home/mohamed/frappe-bench/phase1-evidence/4f291f8`. Its index was generated against an isolated temporary checkout, so preserving the bundle does not by itself preserve that checkout. The v16 pre-run BOQ comparison recorded 16 locked headers, 28 items, no stages and no Progress Measurement rows. The ledger flag was off after the test runs. These observations describe the reviewed test state and must be checked again before any site operation.

Code availability and site activation are separate. The two rollout flags are `enable_stage_plan_revisions` and `enable_progress_measurement_ledger` in Construction Settings. The measurement activation service performs site-wide opening reconciliation and enables the flag atomically. Existing data, cutover date, zero legacy balances, permissions and reconciliation results need a site-specific review before activation. Do not infer activation from the merged code.

## Interface for IPC planning

The current Phase 1 read-only endpoint is:

`GET /api/method/construction.api.progress_measurement_api.get_accepted_progress_as_of?boq_header=<name>&period_cutoff_date=<YYYY-MM-DD>`

The caller must have the project, BOQ and measurement visibility required for a complete handoff. The cutoff is the end of the requested date in the site timezone. Accepted rows must satisfy the measurement, assigned cutoff and acceptance-time conditions. Later acceptance for an earlier period is reported as late activity and becomes eligible in the next applicable cumulative result. The late-activity list is observed when the query runs and can grow after the cutoff. Preserve the returned observation time and payload with the IPC; do not assume every field in a later response is byte-identical. Corrections remain linked to accepted source lines. The response carries `observed_at`, `site_timezone`, completeness and pre-opening-history indicators, item quantities and prices, rate basis and bands, and stage/location breakdowns.

IPC planning must explicitly define how it consumes this data and freezes its own certification evidence. Confirm these questions against the pilot contract and signed commercial documents:

1. Certification workflow, authorized consultant or client roles, independent review, rejection and resubmission.
2. Period boundaries, late acceptance, corrections, prior certified quantities and reproducibility of each IPC.
3. Treatment of pending pricing, provisional rates, mixed rate bands, variations and quantities above approved scope.
4. The relationship between accepted measured work and consultant-certified quantities, including supporting evidence and audit trail.
5. Sales Invoice integration, reversals and accounting only after the applicable financial design is approved. Advance recovery, retention, tax and other deductions require their separate contract-specific decisions.

Use the current service and tests as the contract source. Review `construction/services/progress_measurement.py`, `construction/api/progress_measurement_api.py`, `construction/services/boq_valuation.py`, `construction/tests/test_progress_measurement.py` and `construction/tests/test_progress_measurement_transport_authorization.py` before designing an IPC consumer. Record any contract changes and migration needs in the IPC plan.

## Next engineering checkpoint

Prepare and review a Phase 2 IPC design before implementation. Include a pilot BOQ, sample measurement and certification documents, authorization matrix, examples for corrections and late acceptance, and the expected cutoff API payload. Specify acceptance tests and rollout/reconciliation evidence. The user has restricted site work to `v16.localhost`; any different site requires a new instruction.
