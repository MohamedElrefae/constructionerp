# T3 integration handover

- [Owner report](OWNER_REPORT.md)
- [Developer report](DEVELOPER_REPORT.md)
- [Canonical source, cleanup and recovered-work record](CONSOLIDATION.md)

This branch contains work in progress. Production dashboard dispatch remains disabled until the outstanding engineering and operational checks are complete.

Local development continues in the existing bench app checkout. `t3-integration-review-20261117` remains the historical sanitized sharing copy for that T3 handover; it is no longer this repository's publication gate — `develop` on the public `MohamedElrefae/constructionerp` repository is the working branch and normal pushes to `origin/develop` are authorized (`AGENTS.md` §1.1, updated 2026-12-07). Runtime state, secrets, credentials, logs, database dumps and site configuration must still stay local and must never be pushed. See the consolidation record for the cleanup and runtime layout.
