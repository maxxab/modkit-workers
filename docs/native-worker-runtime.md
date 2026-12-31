# Restricted native job worker

This profile runs one synchronous database-local job at a time. The application
owns deployment, permissions, business SQL and recovery decisions.

## Operator procedure

### First deployment

1. Use the approved release pair in an isolated Linux x86_64 virtual environment.
   The shared qualification profile uses standard GIL-enabled CPython 3.13.5,
   PostgreSQL 17.11 and psycopg 3.3.8 binary with libpq 18.6. Workers also
   exercises Linux CPython 3.12.3. The runtime checks exact layout and driver
   details. An ordinary Python version match alone is insufficient.

   ```sh
   python -m pip install "modkit-events[native]==0.2.1" "modkit-workers[native]==0.1.1"
   python -m pip check
   ```

2. Follow [installation](installation.md) on an empty schema under the approved
   installation owner. Check both committed migration receipts and role grants
   independently. An installation already on the 0.1.0 and 0.2.0 schema pair
   uses the same SQL digests. Compare those digests before changing binaries.
   Never rerun initial SQL against existing data. For a mismatched schema stop
   admission and investigate the migration history.
3. Give the worker login only `modkit_runtime` and the minimum application table
   rights. Bind all business writes to the supplied `DbLocalRoot.connection`.
   Use a unique business key, such as the authorized work ID, and record enough
   information to reconcile a dispatch. Reject incompatible payloads before
   enqueue. No provider calls or independent commits belong in this handler.
4. Start a fresh worker interpreter using the construction sequence below.
   In a **separate fresh interpreter**, configure [recovery](native-recovery.md)
   with `modkit_reconciler` authority over the exact jobs namespace. Keep its
   privileges separate from execution. The disposable test code in
   [worker_fixture.py](../scripts/worker_fixture.py) and
   [check_process_loss.py](../scripts/check_process_loss.py) shows API wiring.
   Its credentials, test authority, injected exits and timeouts are fixture-only.

### Startup and health

- Require successful profile validation, verified E33 receipts on both worker
  connections and a ready worker snapshot before directing normal work to this
  instance. Check `owner.snapshot().startup_verified` and progress of
  `committed_pages` or `committed_sweeps` independently for recovery. Its
  readiness can be false during a scan.
- Alert on stalled progress, failed startup, held jobs, unresolved cleanup or
  unknown outcomes. Record the reason, attempt and identifiers without payloads
  or credentials. A transient false readiness signal alone cannot establish
  process death. Verify one representative transaction and its business row from
  a second connection before increasing capacity.

### Stop and restart

- On termination call `worker.request_stop()`, then `worker.stop(timeout=...)`.
  Keep the owner alive while admitted work drains. Allow enough time for
  renewals, settlement, cleanup and scheduling before host termination. For
  recovery set the stop event and wait for `run_recovery_host` to return.
- Only a clean stop with no unresolved ownership permits routine replacement.
  A caller timeout only ends the wait. Continue observing the retained owner.
  Do not force-close borrowed connections, issue new work with the same
  ownership, reset the registry or automatically replay a dispatch.
- Recovery host code 0 means clean stop, 78 indicates startup refusal and 70
  indicates runtime failure or uncertainty. Inspect snapshots and durable state
  before replacement. Correct configuration failures first. After process loss
  verify the original owner and database transaction have ended. Start a fresh
  authorized recovery interpreter with a new ledger and connection. Let E13
  rescan from its initial cursor. A killed process can lose a local cursor
  after committing a page.

### Reconcile uncertainty

Read the current record through W02 from an independent authorized transaction.
Compare its work ID, ownership revision, cycle, attempt and dispatch with the
transactional business evidence. Use database time to evaluate the lease.

| Observation | Action |
| --- | --- |
| Expired claim with no dispatch | Let E13 apply the queue policy. Accept a new claim only under a new fence. |
| Running after loss of the worker | Let E13 classify the expired dispatch. Keep ambiguous effects held. |
| Success with matching business evidence after a lost acknowledgement | Preserve the committed result. Do not run the handler again. |
| Held, missing or contradictory evidence | Isolate the job, retain identifiers and escalate for an authorized decision. |
| Stale fence or revoked ownership | Stop the old attempt. Re-read the durable state and disregard late completion. |

Only an authorized reconciler with **independent evidence** may resolve a held
job. Persist the immutable decision, operation ID and full
[Events E31 request](https://github.com/maxxab/modkit-events/blob/v0.2.1/docs/native-held-resolution.md)
before issuing it. Require commit acknowledgement and verify the receipt and
business state. If the acknowledgement was lost, reconcile using the same request
and operation ID. A retry needs positive evidence of replay safety, a compatible
policy and remaining budget. Elapsed time, a missing row or process exit alone
does not prove safety. Preserve uncertain states for review.

## Imports and construction

Use explicit leaves, not new root-package exports:

- native_contracts: NativeJobConfig, NativeJobResources, NativeWorkerSettings and
  the existing control observation/type identities.
- native_setup: configure_native_job_profile and its opaque
  NativeJobConfigurationReceipt.
- native_worker: create_job_worker and JobWorker.
- native_job: the actual JobWorkSource and application-owned binding contracts.

Importing these user-facing leaves must not connect, configure a resource domain,
start threads or import an optional driver merely to inspect pure definitions.
Explicit native resource validation/startup requires the supported Events native
profile and its optional driver. A missing driver is a real prerequisite failure,
not permission to install one or substitute a fake connection.

The construction order is:

1. Supply reviewed LifecycleLimits and call configure_native_job_profile once.
   It wraps the existing canonical Events configuration, not a second domain.
   A domain configured elsewhere without this receipt is unsupported. No reset
   or second configuration attempt recovers an uncertain or stopped domain.
2. Application creates exactly two fixed fresh/unpooled ManagedConnections and
   two distinct ExecutionLedgers. Both connections must target the SAME exact
   application database and authority. No automatic connection factory/pool or
   replacement connection is supplied.
3. Construct caller-pinned NativeJobConfig and inert NativeJobResources.
4. Call create_job_worker with the actual HandlerRegistry, application, config,
   resources, explicit AcquireRequest(limit=1), and NativeWorkerSettings.
   Factory construction is inert. _SupervisorCore is the sole source/renewal
   binder; the factory must not prebind those callbacks.
5. start begins the bounded supervised lifecycle. Startup validates application
   profile and resource facts, adopts resources at its explicit ownership point,
   checks E33 pins, then enables acquisition.

The public JobWorker wrapper exposes start(), request_stop(),
stop(timeout=...), and snapshot(). It is one-shot; it cannot restart a failed or
stopped source. Repeated stop calls observe/wait on the same retained owner.

## Application authority and protected material

DbLocalApplication.validate_profile(request) is pure preflight. Its successful
None return is the application's cooperative assertion that it currently has
claim/dispatch authority over the ENTIRE command/version capability population,
supports this DB-local ABSENT-only profile and requires no protected retrieval.
An exception, non-None return, generator or awaitable rejects startup.

This assertion does not grant or prove authorization. Application bind must
additionally authorize each actual acquired job Scope against current DB state,
bind the exact business connection/root, invoke the unchanged handler(context)
contract, and project a bounded exact bytes result. JobContext is observational;
neither it nor a ledger grants scope/transaction authority. Multiple actual job
Scopes may use the same fixed ledgers under those explicit authorization rules.

The binding entry must synchronously return an object with a callable result
method. Awaitable/generator or malformed entry results reject before handler
invocation. Binding exit must synchronously return None or an exact bool;
unsupported exit results prevent application success. Suppression never turns a
failed handler into success. A handler interruption remains unresolved even when
unbinding also fails. Accidentally returned unstarted Python coroutines
and generators are closed, not awaited; this does not cancel running async work.

Only MaterialState.ABSENT with the exact accepted absent-material shape is
supported. PRESENT, ERASED and required sidecar/reference retrieval fail closed
before E06/handler. Full-family transport capacity is not permission to execute
protected payloads. Applications must not silently drop protected dependencies.

Handler/binding code must not commit, roll back, open independent native
connections, mutate managed lifetime state, perform providers/outgoing events,
or retain borrowed business handles past their approved scope. Application
allocation and diagnostic retention are separate from the library's logical
resource envelope.

## Capacities and reservations

NativeJobConfig fields are exactly readiness, lease_seconds,
max_acquire_page_payload_bytes, max_payload_bytes, max_payload_depth,
max_result_bytes and source_material_bytes.

Q is the W05 all-variable-material allowance, independently configurable within
1..2**32. L and R each cover accepted canonical bytes within 1..1048576; depth is
1..32. An application-selected lower bound restricts support: capability
registration does not filter queued size or protected material. Q is not a
semantic-payload bound.

The accepted logical source formula is:

G(L) = 1024 * (1 + floor(L / 9)) + 8L
E(L,R) = 4G(L) + 16 * 33 * L + 262144 + 4R + 4096

source_material_bytes must be at least E(L,R). Full canonical L=R=1048576 needs
E=1068883968; a 1073741824-byte logical reservation suffices. This does not
allocate a GiB, bound application callbacks, or claim an RSS/allocator limit.

Setup enforces the accepted conservative full-family native vector even for a
smaller source profile: P/V/C/X=2, R=3, roots_per_checkout=2, A/B=2 with one
preparation per execution and one result per ticket, AB=1049857,
BB=44129507, K=2, KB=8192 and D=6. Existing LifecycleLimits field identities and
per-owner values remain authoritative. Inadequate capacity rejects before W05;
there is no silent fallback after claim.

Source reserves its detached-material envelope before copying a W05 page.
Native B and detached source bytes overlap while copying. All native borrowed
aliases/results/tickets/preparations must be released before acquisition COMMIT;
only its COMMITTED acknowledgement exposes work. Detached source charge remains
through execution, never an uncharged borrowed W05 payload.

## Resource ownership and readiness

The raw connections remain application-owned through pure factory construction
and rejected preflight. Source adoption publishes one receipt-plus-exact-carrier
association. After that point source owns partial startup and cleanup obligations.
A failed return does not establish that adoption did not happen; reconcile the
same association. No automatic retry, reset, reownership or refund is inferred.

Preflight checks supported current facts: exact distinct types/identities, idle
driver status, no current ledger uncertainty, receipt provenance, active domain
and accepted limits. Historical freshness is an explicit cooperative precondition,
not something pure preflight proves. Authoritative canonical reserve/attach
after adoption rejects prior-use violations. Such rejection retains post-adoption
partial-cleanup obligations and truthful NOT_READY state; it does not authorize
inspection/mutation of private Events history or closing another owner's object.

Matching E33 receipts do not prove both connections reach the same database.
Endpoint labels are not a universal identity test. The same-database/same-authority
condition remains application responsibility; native QA must establish it by
fixture construction and independent observation.

No acquisition is allowed before actual E33, source/profile/capacity validation
and live independent control. Direct source execution/run_batch without that
bound supervised lifecycle is unsupported. Generic run_batch behavior is unchanged.

## Dispatch, renewal and terminal outcomes

Acknowledged E06 commit is the durable replay barrier. Renewal activates only
after that commit with its returned dispatched fence; there is no predispatch
renewal or update_dispatch handoff. E08 still revalidates actual native authority
before binding/handler entry.

There are at most three owned non-daemon threads: coordinator, data lane and
independent source-owned renewal lane. A blocked handler does not occupy renewal's
execution lane or checkout. This does not guarantee progress against arbitrary
application SQL locks, CPU starvation or DB outage.

Before E10/E11, source closes renewal admission and waits for actual quiescence
and known disposition. RenewalQuiescence.domain_active is only the controller-side
nonfailure observation. Source must ALSO check the actual canonical Events
domain active/nonstopped before native terminal admission. Neither control state,
a completed Future nor timeout establishes native authority.

E10 and business writes commit in the exact guarded business root. A safely
acknowledged strict-original-root rollback followed by same-checkout E11 terminal
failure is an ordinary confirmed result: count failed once, retire lawfully and
return None. An aborted/replaced root or inferred rollback is insufficient proof.

Counters represent acknowledged durable outcomes, never handler returns or
staged rows. Confirmed success followed by uncertain cleanup remains success
with unresolved cleanup; it is not relabeled as business failure.

## Stop and uncertainty

Acquisition reservation and stop share one short lock. The retained in-flight
reservation is recorded BEFORE unlocking; no lock spans blocking W05. Stop
prevents NEW reservations. Already-reserved acquisition may physically send after
stop and remains admitted drain work. There is no promise of zero physical sends
after stop.

A confirmed returned handle drains E06/business/settlement while real authority
permits. The configured drain-admission deadline may bar a NEW E06 for unstarted
work, retaining that claim unresolved. Caller stop(timeout=0), or any expired
caller wait, only ends that wait. It does not stop a thread or disable lawful
renewal/settlement for an already-dispatched handler.

clean_stop requires actual thread/backend quiescence as applicable, legitimate
source cleanup and no unresolved obligations. Owners remain retained after an
unclean wait. Do not drop the worker, forcibly close its connections, refund
charges or assume interpreter exit cancels native operations. Non-daemon lanes
may intentionally keep the process alive while owned work remains in flight.

Known precommit rollback/no-claim uses the distinct refusal hook and preserves
PROFILE_UNSUPPORTED (or the truthful refusal reason). No durable outcome count
is invented; clean resource shutdown may eventually be true while worker state
is FAILED/not ready. Genuinely committed empty pages use normal empty publication.
Unknown acquisition/rollback/commit retains reservation/work and fails closed.

No domain reset, replacement-ledger escape, automatic retry/restart, E31 resolution,
automatic E13 recovery, or lossless cross-process incident handoff is promised.

## Evidence limits

The [installed runtime checks](postgresql-ci.md#installed-runtime-checks)
exercise real local transactions and process exits. They do not establish
throughput, a maximum recovery time, network partition behavior, provider
safety or the correctness of application authorization.

## Bound startup admission

The supported supervisor data lane must pass one-shot admit_startup before the
source consumes its startup flag or invokes application/resource/native work.
Foreign or unstarted calls cannot steal initialization. This pre-ready gate
grants no claim or execution lease. Stop winning the gate is orderly nonadmission;
startup already admitted may finish initialization and clean up its actual
ownership, without publishing ready or claiming jobs. Native-domain checks and
post-adoption uncertainty remain source obligations.
