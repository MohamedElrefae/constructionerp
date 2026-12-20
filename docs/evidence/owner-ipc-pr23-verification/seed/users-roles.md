# Seeded verification users and roles (synthetic, NO passwords)

- Source manifest: `seed-manifest.json` (5-app site `verify5app.localhost`); 3-app variant: `seed-manifest-3app.json`.
- Deterministic seed script: `scripts/seed_owner_ipc_verification.py` (repository root).
- Passwords are never stored or logged: the script reads them only from the `OWNER_IPC_SEED_PASSWORD` environment variable.

| Persona key | Username | Roles | Scope | Enabled | Location permissions |
|---|---|---|---|---|---|
| `commercial_approver` | `cm_approve_e2e@example.com` | `Construction Owner`, `Contracts Manager`, `Projects User` | e2e_project: `PROJ-0001` / `ZZ-FD11-REH Contracting (SYNTHETIC)` | 1 | — |
| `commercial_preparer` | `cm_prep_e2e@example.com` | `Contracts Manager`, `Projects User` | e2e_project: `PROJ-0001` / `ZZ-FD11-REH Contracting (SYNTHETIC)` | 1 | — |
| `finance` | `fin_e2e@example.com` | `Accountant`, `Accounts Manager`, `Accounts User`, `Projects User` | e2e_project: `PROJ-0001` / `ZZ-FD11-REH Contracting (SYNTHETIC)` | 1 | — |
| `fixture_approver` | `verify23.fixture.approve@example.test` | `Construction Owner`, `Contracts Manager`, `Projects User` | test_project: `PROJ-0002` / `_Test Company` | 1 | — |
| `fixture_finance` | `verify23.fixture.finance@example.test` | `Accountant`, `Accounts Manager`, `Accounts User`, `Projects User` | test_project: `PROJ-0002` / `_Test Company` | 1 | — |
| `fixture_preparer` | `verify23.fixture.prep@example.test` | `Contracts Manager`, `Projects User` | test_project: `PROJ-0002` / `_Test Company` | 1 | — |
| `qs` | `qs_e2e@example.com` | `Projects User`, `QS Engineer` | e2e_project: `PROJ-0001` / `ZZ-FD11-REH Contracting (SYNTHETIC)` | 1 | — |
| `site_a` | `site_a_e2e@example.com` | `Projects User`, `Site Engineer` | e2e_project: `PROJ-0001` / `ZZ-FD11-REH Contracting (SYNTHETIC)` | 1 | `SA-001` (`PLOC-00001`), `SA-002` (`PLOC-00002`) |
| `site_b` | `site_b_e2e@example.com` | `Project Manager`, `Projects User`, `Site Engineer` | e2e_project: `PROJ-0001` / `ZZ-FD11-REH Contracting (SYNTHETIC)` | 1 | — |

Distinct roles exercised by the seed: `Site Engineer`, `Project Manager`, `QS Engineer`, `Contracts Manager`, `Construction Owner`, `Accountant`, `Accounts Manager`, `Accounts User`, `Projects User`.

The seed also records refusal probes for SoD self-activation and QS self-acceptance in `seed-manifest.json` (`sod_proofs`).
