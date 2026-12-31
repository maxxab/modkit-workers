# Workers PostgreSQL composition CI

## Installed runtime checks

Each GitHub-hosted Linux job starts a fresh PostgreSQL 17.11 service on
loopback with synthetic fixture identities. The shared qualification profile
uses exact CPython 3.13.5. Workers repeats the checks on CPython 3.12.3. Both
jobs build the pinned Events and Workers wheels, verify their metadata and SQL
and install the native extra in a clean environment outside the source trees.

The fixture checks migration ordering, rollback, committed receipts,
least-privileged roles and denied operations. Its business table grants only
INSERT and SELECT to the runtime role. It then runs the following cases.

| Boundary | Required observation |
| --- | --- |
| Handler raises after writing | The business insert rolls back. E11 records failure. |
| Running handler and stop request | Another connection renews the lease during drain. A short wait reports incomplete shutdown. The effect and E10 commit together, then cleanup releases the registry. |
| Process dies after claim | E13 requeues the undispatched claim under a new revision. |
| Process dies during the handler | Uncommitted writes disappear and the expired dispatch becomes held. An evidence-backed E31 rejection replay returns the same receipt. |
| Process dies after database commit, before acknowledgement | W02 and the business table retain one success. Recovery leaves it unchanged. |
| Recovery dies after page commit | A fresh owner scans without replaying the committed transition. Both old lease renewals fail with PZ003. |
| Reconciler cancels a running handler | The old worker reports uncertainty and cannot commit its write. A new connection sees held work after child exit. |

These tests use actual child process exits, independent connections and database
time. They do not simulate a whole-cluster outage or qualify external calls.
See [operator procedure](native-worker-runtime.md#operator-procedure). The
standalone historic transport adapter and the following earlier results retain
their own evidence and scope.

## First hosted execution and correction

[Run 42770801673](https://github.com/maxxab/modkit-workers/actions/runs/42770801673)
passed all nine package/standards jobs. The new PostgreSQL job passed fresh fixture
setup and the missing-Events refusal, then failed while parsing the packaged
Workers grants script. Both preflight and postflight used an unparenthesized CASE
expression in an IF condition; PL/pgSQL treated the inner THEN as the end of the
condition. Parenthesizing each complete CASE expression preserves the same ACL
checks and permits parsing. The manifest resource hash and aggregate are updated
for these exact bytes. No grants or function contracts are weakened.

The same hosted PostgreSQL composition job is the end-to-end regression. Offline
parser red/green checks reproduce the syntax failure and verify the narrow grammar
correction; they do not replace actual PostgreSQL 17 execution. A new hosted result
is required before claiming this installation gate passes.

The follow-up [run 42771956699](https://github.com/maxxab/modkit-workers/actions/runs/42771956699)
passed the corrected syntax boundary but exposed a name collision: the private
function ACL subquery used `role_row` as a table alias, also the name of a
PL/pgSQL record last populated with only an `oid` field. PostgreSQL resolved
`role_row.rolname` to that record and raised UndefinedColumn. Both preflight and
postflight now use the distinct `checked_role` SQL alias. The privilege predicates
are unchanged; the resource hash and migration aggregate reflect this correction.
The complete hosted installation regression must still pass before qualification.

[Run 42773252132](https://github.com/maxxab/modkit-workers/actions/runs/42773252132)
passed the full installation/grants/receipt rollback and committed observer checks.
The remaining failure was in the checker: E33 takes a readiness profile, not a
component filter. The `workers` profile correctly returns Events followed by
Workers; the checker incorrectly expected only Workers. The corrected assertion
requires the exact ordered pair, while `events` still requires only Events.
Focused controls accept this contract and reject missing, reversed, additional or
wrong receipts. Product SQL and wheel bytes are unchanged by this checker fix.


## Verified hosted result

All ten jobs passed for commit `deec70d39473dabfa3724a1a416aca0fcf04d2fd` in
[run 42774247014](https://github.com/maxxab/modkit-workers/actions/runs/42774247014):
the nine package/standards jobs and the fresh PostgreSQL 17 composition job.
The database log confirms missing-Events refusal, full installation/grants/receipt
rollback with Events preserved, committed isolation checks, exact E33 profiles and
read/deny checks for runtime, reconciler and operator roles.

The qualified Workers migration aggregate is
`ac59c791bcd5841929b4048818df492b2cf0af70855a617698c4f953a98815f4`.
The locally rebuilt matching Workers wheel SHA-256 is
`8b021822a21c1f4daa757e77a83d46f01e7cdc999132ede8cdfceb9231000f87`;
Events stays pinned at `9362f0d318c762283f70b18c4f2907f1fda39f8b`.
Local final source verification passed 800 tests and 98 subtests, with 88 scalar
cases selected, no skips and three existing FutureWarnings. The five new readiness
controls passed independently. Earlier failed runs remain part of the evidence.

This closes only the stated installed-pair installation, receipt and ACL gate.
Managed native transport, job execution/recovery/fault cases, optional service
combinations, deployment, ERP integration and release readiness remain unqualified
by this lane. The older operational packets and grants are not reused.

## Current dependency

The exact Events commit, version and migration digest are recorded in
[ci_dependency.json](../scripts/ci_dependency.json). The workflow checks these
pins before building and exercises the installed pair from the same source.
