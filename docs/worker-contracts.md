# Worker contracts and one-shot batches

Workers root imports use only the standard library through lazy loading. This does not make Workers independent of Events: the distribution requires Events, and persistence uses Events-owned contracts. Events itself must remain usable without Workers.

These pure interfaces provide explicit handler lookup, immutable execution observations, bounded acquisition arguments and application-owned source hooks. The explicit `modkit_workers.runtime.run_batch` operation below can run one synchronous application-owned batch. `JobWorker` is available only through the [experimental DB-local profile](native-worker-runtime.md). No `EventWorker` or automatic service is supplied. Root imports require only the standard library; constructing `JobContext` or `AcquireRequest` explicitly uses the actual `modkit-events` pure shared contracts.

## Explicit handler registration

```python
from modkit_workers import HandlerKind, HandlerRegistration, HandlerRegistry


def send(context):
    # Application-owned source must authorize and establish its execution boundary first.
    pass


registry = HandlerRegistry([
    HandlerRegistration(command_type="send", schema_version=1,
                        handler=send, kind=HandlerKind.SYNC),
])
registration = registry.get("send", 1)  # Lookup only: no handler call.
assert registration.handler is send
```

`SyncJobHandler(context, /) -> None` describes synchronous callbacks; `AsyncJobHandler` describes native `async def` callbacks returning None when awaited. `HandlerKind` must match the actual direct or callable-instance entrypoint. Coroutine functions cannot register as SYNC, and generator/async-generator entrypoints cannot register in either mode. ASYNC requires a native coroutine entrypoint; a synchronous function producing an awaitable needs an explicit supported wrapper. Registration inspects entrypoints without invoking them. Exact built-in `functools.partial` wrappers are transparent to these shape checks, including when they bind arguments to callable instances; the original wrapper remains the registered callback. This additional unwrapping applies only to exact built-in partial wrappers, including partial-backed `__call__` entrypoints. Partial-linked callable chains are limited to 64 inspected callable/partial objects; cycles or longer chains fail with `InvalidWorkerConfiguration` without invoking the callback. Arbitrary decorators are not followed, and custom partial subclasses are outside this transparency guarantee. Dynamic descriptors can raise their original programmer errors.

The registry never calls handlers, validates return values, awaits/closes coroutines or chooses an executor. A source explicitly obtains a registration and calls its callback in the chosen execution environment. Synchronous calls run where called; blocking handlers require the application's explicit bounded executor policy. Applications enforce return/exception policy during execution. Callback state and thread safety remain application-owned.

Each registry belongs to one logical source/subscription. Independent subscribers use separate registries and can bind different callbacks for the same name/version. It snapshots at most4096 registrations, preserves registration order, and returns exact capabilities as a frozenset of `(command_type, schema_version)` pairs. Duplicates raise `DuplicateHandlerError`, including duplicate identical callbacks. All versions of a command require the same route (including None); conflicts raise `ConflictingHandlerRouteError`. Different commands may share routes. Jobs can omit route; Event preflight below requires matching named routes and exact capabilities. No Event runtime is supplied.

Identifiers are exact strings, nonblank, strict UTF8 and1..256 bytes without NUL; no trimming/normalization occurs. Logical versions are positive Python ints (bool rejected), including wide versions. Lookup distinguishes malformed configuration (`InvalidWorkerConfiguration`), unknown name (`UnknownCommandType`) and missing version of a known name (`UnsupportedHandlerVersion`). Registry capabilities are logical manifest entries, not automatically persistable acquisition capabilities.

## Pure preflight validation

`registry.validate_acquisition(request)` reconstructs an exact `AcquireRequest` through its existing constructor, then checks every selected name/version through `registry.get`. It returns a fresh canonical request with exactly the selected pairs and bounds. Unknown names raise `UnknownCommandType`; an unregistered version of a known name raises `UnsupportedHandlerVersion`. Selection can be a subset of the registry. There is no automatic capability selection, pair crossproduct, int4 conversion or dropping of wide logical versions.

For Events, construct shared `Subscription` and `ContractRegistry` values and register matching named Worker routes:

```python
checked_request = registry.validate_subscription(
    subscription, event_contracts, request=request,
)
```

The request is required. This method reconstructs the subscription, validates acquisition, checks every Worker registration route against subscription.route, then calls the existing shared `Subscription.validate` twice: for the full logical registry and for the selected active pairs. Both manifests must be supported by the shared contracts, and every subscribed name must have an active selected pair. Registered versions need not all be active. Logical wide versions remain legal when the full shared manifest supports them and the explicit active subset uses representable versions. Separate subscribers use separate registries. Collection identity/group checks still require Events `validate_subscriptions`; this method does not create/reset consumer groups.

Both methods FIRST reject a nonexact `HandlerRegistry` receiver with fixed `InvalidWorkerConfiguration("Expected HandlerRegistry")`, before imports, reconstruction or overridden metadata methods. Acquisition requires an exact `AcquireRequest`; Event preflight requires exact shared `Subscription` and `ContractRegistry`. Wrong classes raise fixed `InvalidWorkerConfiguration`; local route mismatch raises `InvalidWorkerConfiguration("Handler route does not match subscription")`. Canonical request/subscription constructor errors and shared `UnsupportedCapabilityError` remain unchanged. Event order is exact receiver/shared types, subscription reconstruction, acquisition reconstruction/lookup, local route scan, full logical validation, then active validation. First failure among several invalid logical pairs is unspecified because capabilities are a frozenset.

Preflight revalidates caller request/subscription inputs without mutating them; caller iterator errors and BaseException propagate unchanged. It consumes bounded constructor collections and returns an immutable current request snapshot. Existing registries retain their constructor-validated immutable trust boundary. Deliberate private/index corruption or `object.__setattr__` changes to stored registrations/contracts/callbacks are unsupported; preflight does not reconstruct registries or reinspect application descriptors. Later deliberate bypass of frozen dataclasses invalidates the snapshot assumptions.

Preflight never invokes handlers, payload validators, source hooks/properties, providers, transactions or IO. It owns no resources to close. Request/subscription reconstruction may consume supplied iteration code; arbitrary user code is not generally sandboxed. Root imports remain stdlib-only, with shared imports deferred until the explicit operations need them. Successful preflight is configuration validation only: startup execution, transaction-ownership negotiation, actual capability-filtered claims, blocked-schema scheduling, health, deployment and resource readiness remain pending.

## Immutable execution context

```python
from modkit_events.persistence.scope import Scope
from modkit_workers import JobContext

context = JobContext(work_id="application-owned-id", command_type="send",
                     schema_version=1, scope=Scope("example"),
                     payload={"message": "hello"}, attempt=1)
```

Context requires work ID, command type, logical schema version, shared `Scope`, payload Mapping and attempt1..1000. Optional deadline is an exact aware datetime normalized to UTC. IDs use the managed identifier profile above; a custom source retains its application identifiers, while the built-in store separately requires canonical UUIDs. Attempts/deadlines are observations, not an attempt increment or deadline extension. Scope retains the shared byte-preserving scope rules, including its distinct NUL/normalization policy, and is copied/revalidated.

Payload snapshots use the existing shared `canonical_json`/`parse_canonical_json` codec. Nested mappings/arrays become immutable mappings/tuples, preserving typed numbers. This context uses the managed JSON profile: canonical bytes<=1MiB, depth<=32, nodes<=262144, container items<=65536, finite floats and integer decimal representation<=4096 digits. It is narrower than logical `JobInput` payload construction. No second freezer, MKPF decoder or public serializer is introduced.

Invalid local scalars raise fixed-message `InvalidWorkerConfiguration`. Shared scope failures preserve detached `ValueError("Invalid scope")`; shared codec failures preserve fixed-code `PersistenceError(LOCAL_INVALID_ARGUMENT, unconfirmed=False)`. Invalid shared `Capability` scalars similarly preserve `PersistenceError`. Cancellation/BaseException follows the existing shared boundary behavior. New local errors do not promise detached exception chains; applications must control traceback/error exposure.

Context contains no protected binding, sidecar/reference, key metadata, provider, transaction/session, ownership fence or public projection. It conveys no authorization or transaction authority. Context payload and scope may still contain sensitive application data; `repr=False` avoids normal field repr but does not prevent reflection, custom serialization or logging. There is no default API projection. Applications authorize first and explicitly allowlist public fields; never fall back to context or protected records when a public projection is missing or mismatched. Protected material is resolved separately through the application's authorized private provider path.

## Bounded acquisition and settings

```python
from modkit_events.persistence.models import Capability
from modkit_workers import AcquireRequest, WorkerSettings

settings = WorkerSettings(acquire_limit=1, discovery_budget=16)
request = AcquireRequest(capabilities=[Capability(command_type="send", schema_version=1)],
                         limit=settings.acquire_limit,
                         discovery_budget=settings.discovery_budget)
```

Both settings are required, with no default resource budget. Limits are exact ints (bool rejected): acquisition limit1..256 and discovery budget limit..4096. Unknown settings, including runtime knobs, fail TypeError. Settings are explicitly copied into a request by the caller; no runtime consumes them automatically.

AcquireRequest snapshots and sorts1..256 exact shared `Capability` values, rejecting duplicates. Persisted runnable versions are1..2147483647; the caller explicitly chooses this subset from potentially wider logical registry capabilities. There is no silent truncation or automatic dropping of unsupported versions. Unsupported stored work remains subject to the shared blocked-schema policy. Shared scalar revalidation never trusts a previously constructed but subsequently altered object.

These are logical request bounds, not physical IO, latency, peak-memory or database resource guarantees. Lease duration and durable cursor/page semantics remain source-owned. Execution slots, prefetch/tasks, thread queues/executor capacity, connection reservations, fairness, intervals, timeouts, shutdown drain, diagnostics and driver/profile capacities are held until a future runtime enforces their complete budgets before spawning work. Constructing settings is no startup/readiness certificate.

## Application-owned sources

`WorkSource[WorkT]` is synchronous; `AsyncWorkSource[WorkT]` has explicitly awaited hooks. Both are static structural protocols, not runtime readiness checks:

| Hook | Signature / responsibility |
| --- | --- |
| renewal_owner | property returning exactly `RenewalOwner.SOURCE` |
| acquire | `(request: AcquireRequest, /) -> tuple[WorkT, ...]`, at most request.limit opaque handles |
| execute | `(work: WorkT, /) -> None`, source-managed execution and durable outcome handling |
| cancel | `(work: WorkT, /) -> None`, cooperative cancellation request for that acquired handle |
| shutdown | `() -> None`, request drain/release of source-owned resources |

For async sources each hook except the property is `async def` with the same eventual return type. The protocols supply no implementation, invocation, offloading, controller or scheduler. Application handles need no package base class or duplicate ERP job record. Source owns cursor/scan progress; an empty acquisition tuple never proves queue/pass exhaustion. Built-in W05 complete-page/visited/cursor semantics stay inside its separately implemented source. The one-shot runners below validate source output before execution and delegate invalid/partial acquisition cleanup to source shutdown. Any future supervised engine must also enforce its complete resource and task bounds.

SOURCE explicitly identifies the one authoritative renewal path. ERP sources delegate to their existing executor/heartbeat. A common runtime must honor this negotiation and must not add another heartbeat. A future built-in source may use the existing shared lifecycle controller internally; this pure interface neither implements nor proves renewal. Alternative runtime delegation requires a separately reviewed contract.

The source/application owns actual authorization, fencing/deadline checks, provider access, credentials, quotas, dispatch intent/idempotency, authoritative attempts, transaction roots and uncertainty reconciliation. Native sync sources preserve caller-owned synchronous psycopg and paired business transactions; async sources choose their actual supported async driver/session explicitly. There are no hidden commits, fabricated receipts or new transaction authority. Current Events managed-root/factory requirements and qualification gates still apply.

On success, source owns observing its actual durable result. On business failure it rolls back the full business root before fenced failure recording in a separate caller-owned root. Uncertain commits/provider outcomes remain held for reconciliation. A returned None or raised exception is control flow, not commit/rollback proof or replay permission. No generic engine may infer provider replay safety from either.

Cancel requests do not prove persisted cancellation, authorization, rollback or that external work stopped. Shutdown does not prove threads stopped or shared application pools were released. A cancelled await cannot stop its backing thread; source and runtime must track real execution/drain and preserve uncertainty. Hooks must coordinate source-owned execution/renewal. The one-shot runner defines a limited lifecycle boundary below; broader resource admission and partial-startup cleanup still require supervised runtime/application integration. No timeout, cancellation token or drain deadline is implemented here.

The pure interfaces do not invoke callbacks or own resources. The explicit runners below invoke source hooks; they never close returned awaitables or log diagnostics. Applications own safe diagnostics; callback exception/traceback exposure must be controlled explicitly. Pure source examples are interface demonstrations, not real transaction, heartbeat, cancellation or shutdown qualification.

## Run one synchronous batch

`from modkit_workers.runtime import run_batch` opts into execution. The signature is
`run_batch(source: WorkSource[T], request: AcquireRequest, /) -> int`. The root
exports remain pure and unchanged; importing the runtime module starts no work
and does not import Events or optional drivers. Constructing/revalidating a request
still uses the actual Events shared contracts.

Give this call exclusive lifecycle ownership of a source suitable for one-shot
shutdown, usually an application-owned batch-scoped facade. Do not share that
source with another runner or shut it down concurrently. There is no global
registry, lock or second lifecycle controller policing callers.

The runner first reconstructs an exact AcquireRequest, before accessing the
source. It then requires `renewal_owner is RenewalOwner.SOURCE` and captures the
three used hooks: acquire, execute and shutdown. Each must be callable with a
synchronous entrypoint. Shape checks use the same direct, callable-instance and
exact built-in partial rules as handler registration above. Native coroutine,
generator and async-generator hooks are rejected before acquisition. The unused
cancel hook is never read or called. These checks do not certify the full
WorkSource protocol, resource readiness or transaction ownership.

After preflight the runner:
1. Calls acquire exactly once with the reconstructed request.
2. Requires an exact built-in tuple of at most request.limit handles before any
   execute call. Arbitrary iterables, tuple subclasses and oversized tuples are
   rejected without executing any handles; invalid output is not enumerated.
3. Calls execute sequentially in tuple order, stopping at the first failure.
   Handles are opaque and passed unchanged; no equality or deduplication policy
   is imposed. Each execute must return None.
4. Attempts shutdown exactly once after entering acquisition, on success, empty
   output, invalid output or any BaseException. Shutdown must return None.

The returned integer counts execute hooks that returned normally with None, and
is returned only when shutdown also succeeds. It does not count committed or
successful jobs. An empty tuple yields zero after shutdown, not proof of queue
exhaustion. There is no retry, replay, implicit cancellation, heartbeat, background
task, thread, executor offload, wait or automatic second acquisition.

The source must retain enough ownership information to drain/release **all**
partially acquired and unprocessed work during shutdown, including when acquire
raises or returns malformed output. The runner cannot recover unknown handles
by enumerating invalid output. It never calls cancel on ordinary execution
failure: cancellation could change business semantics. Source/application code
owns authorization, handler/provider dispatch, transactions, durable failure and
cancellation, uncertainty reconciliation, and the one authoritative renewal path.
A source facade must not close a shared application pool that it does not own.

Preflight failures leave lifecycle ownership with the caller and do not call
shutdown, including failures while reading source properties/descriptors.
Malformed request/owner/hook shape uses InvalidWorkerConfiguration; existing
request-constructor and descriptor exceptions propagate unchanged. Missing hooks
raise ordinary AttributeError. Wrong result types use TypeError; an oversized
tuple uses ValueError. These new error messages contain no application values.
Non-None execute/shutdown results, including awaitables, are invalid: the runner
neither awaits nor closes caller-owned values.

If acquisition/execution fails and shutdown succeeds, the original exception
object is re-raised. If only shutdown fails, that exact exception propagates.
If both fail, a standard BaseExceptionGroup with message
"WorkSource batch and shutdown failed" contains the exact primary and shutdown
exceptions in that order. Python narrows this to ExceptionGroup when both are
ordinary Exceptions. A cancellation, KeyboardInterrupt or SystemExit is preserved
as the original exception when alone and as an exact group member on dual failure;
the outer exception is then a group, not the original cancellation. Applications
must handle that grouped failure explicitly and control traceback exposure.

This is a bound on invocations: one acquire, at most request.limit sequential
execute calls, and one shutdown attempt. It is not a memory, wallclock, IO, lease,
thread-drain or durable-outcome proof. A stuck source hook can block the caller.
Shutdown returning None is not proof that resources stopped or a transaction
committed. Full supervised-engine fairness, capacity admission, health, built-in stores,
JobWorker/EventWorker and deployment qualification remain pending. The separate
finite async operation below is not that supervised engine.

### Application-local example

This complete example performs actual in-process string transformations. It is
deliberately non-durable, has no provider/DB/Redis work, and is not a built-in store
or production transaction example. Application source code selects supported work,
performs the operation and returns unprocessed items to its own pending queue on
shutdown.

```python
from collections import deque
from dataclasses import dataclass

from modkit_events.persistence.models import Capability
from modkit_workers import AcquireRequest, RenewalOwner
from modkit_workers.runtime import run_batch


@dataclass(eq=False)
class Text:
    value: str


class LocalUppercaseSource:
    renewal_owner = RenewalOwner.SOURCE

    def __init__(self, texts):
        self.pending = deque(Text(text) for text in texts)
        self.acquired = deque()
        self.results = []

    def acquire(self, request, /):
        selected = {(c.command_type, c.schema_version) for c in request.capabilities}
        if ("uppercase", 1) not in selected:
            return ()
        for _ in range(min(request.limit, len(self.pending))):
            self.acquired.append(self.pending.popleft())
        return tuple(self.acquired)

    def execute(self, work, /):
        if not self.acquired or self.acquired[0] is not work:
            raise ValueError("Not the next acquired item")
        self.results.append(work.value.upper())
        self.acquired.popleft()

    def cancel(self, work, /):
        self.acquired.remove(work)  # Explicitly discard this local, unstarted item.

    def shutdown(self):
        self.pending.extendleft(reversed(self.acquired))
        self.acquired.clear()


source = LocalUppercaseSource(["one", "two", "three"])
request = AcquireRequest(
    capabilities=[Capability(command_type="uppercase", schema_version=1)],
    limit=2,
    discovery_budget=16,
)
assert run_batch(source, request) == 2
assert source.results == ["ONE", "TWO"]
assert [work.value for work in source.pending] == ["three"]
assert not source.acquired
```

On an execute failure, no later item is executed and shutdown returns the
remaining acquired items to this local queue. Returning them is not authorization
to replay an external effect. A durable application source must implement its own
fencing, outcome recording and uncertainty handling instead.


## Run one asynchronous batch

`from modkit_workers.runtime import run_batch_async` selects the explicit native
async counterpart: `async def run_batch_async(source: AsyncWorkSource[T], request:
AcquireRequest, /) -> int`. Await it in the application's existing async execution
context. The runtime does not run an event loop, offload sync hooks, create tasks
or threads, or export execution from the package root.

The same exclusive, one-shot source ownership and request/owner/output/error
contract applies as for run_batch. Creating this coroutine performs no preflight
or source access. If it never starts, including cancellation before the coroutine
first runs, lifecycle ownership remains with the caller. Once running, it
reconstructs the request before source access, saves the limit, and captures only
acquire, execute and shutdown. These hooks must expose native coroutine
entrypoints under the existing handler shape rules. Synchronous functions that
return awaitables, generators and async generators are not supported hooks.
Exact built-in partial and callable-instance handling is the same as registration;
arbitrary decorators are not unwrapped, and custom partial subclasses are outside
that transparency guarantee. Shape checks are not a proof of application code's
behavior or resource readiness.

It awaits acquire once, requires an exact tuple within the saved limit, awaits
execute sequentially on each exact handle, then attempts awaited shutdown once.
All hooks run in the **same caller task and context**, so task-local/session
ownership and ContextVar changes are preserved. Preflight failures do not enter
this lifecycle; failures after acquisition begins still attempt shutdown. The
unused cancel hook is never accessed. Execute and shutdown must eventually return
None; returned nested awaitables are invalid values, not awaited again or closed.
The count is returned only after shutdown succeeds and records normal hook
returns, never committed jobs, drained resources or durable outcomes.

### Cancellation and interrupted cleanup

A cancellation delivered while awaiting acquire or execute stops later executions
and enters the one shutdown attempt. Shutdown is awaited in that same task with
no shield, detached cleanup task, retry, timeout or uncancel. Under normal asyncio
task execution a previously delivered cancellation does not by itself prevent
cleanup awaits; another cancellation can interrupt them. The source remains
responsible for resources and uncertainty when shutdown cannot finish. Cancellation
during shutdown alone propagates unchanged. If a hook suppresses cancellation and
returns normally, the runner treats that as normal source control flow; it does
not infer failure or synthesize cancellation from the task's cancellation count.

Single failures preserve the exact exception object. A primary failure plus a
shutdown failure preserves both exact objects, in order, in BaseExceptionGroup
with message "WorkSource batch and shutdown failed", just like run_batch. This
includes a second CancelledError interrupting shutdown. When cancellation becomes
a group member, the outer exception is a group, so task.cancelled() may be false
and TaskGroup or timeout handling may surface the group instead of cancellation.
There is no special cancellation adapter hiding either failure.

These guarantees concern a normally awaited coroutine, with real asyncio task
cancellation covered by tests. They do not promise cleanup for manual driving or
closing of an already-suspended coroutine, event-loop/process teardown, cancellation
suppressed by a hook, or every framework's cancellation scopes. Level-triggered
scopes may immediately interrupt cleanup. Cancellation of an await is not proof
that a backing thread, external operation or transaction stopped. Blocking,
offloading, renewal, real drain and any partial/unknown acquired work remain
source-owned; this operation adds no resource admission, health or supervision.

### Application-local async example

This complete example uses native async hooks for in-process transformations and
source-owned partial-work cleanup. Its immediate local operations do not require
a scheduling point. It demonstrates neither durable effects nor a production
async driver/session or thread-drain policy. The application owns asyncio.run;
inside an existing event loop it would instead await main().

```python
import asyncio
from collections import deque
from dataclasses import dataclass

from modkit_events.persistence.models import Capability
from modkit_workers import AcquireRequest, RenewalOwner
from modkit_workers.runtime import run_batch_async


@dataclass(eq=False)
class Text:
    value: str


class LocalAsyncUppercaseSource:
    renewal_owner = RenewalOwner.SOURCE

    def __init__(self, texts):
        self.pending = deque(Text(text) for text in texts)
        self.acquired = deque()
        self.results = []

    async def acquire(self, request, /):
        selected = {(c.command_type, c.schema_version) for c in request.capabilities}
        if ("uppercase", 1) not in selected:
            return ()
        for _ in range(min(request.limit, len(self.pending))):
            self.acquired.append(self.pending.popleft())
        return tuple(self.acquired)

    async def execute(self, work, /):
        if not self.acquired or self.acquired[0] is not work:
            raise ValueError("Not the next acquired item")
        self.results.append(work.value.upper())
        self.acquired.popleft()

    async def cancel(self, work, /):
        self.acquired.remove(work)  # Explicitly discard this local, unstarted item.

    async def shutdown(self):
        self.pending.extendleft(reversed(self.acquired))
        self.acquired.clear()


async def main():
    request = AcquireRequest(
        capabilities=[Capability(command_type="uppercase", schema_version=1)],
        limit=2,
        discovery_budget=16,
    )
    source = LocalAsyncUppercaseSource(["one", "two", "three"])
    assert await run_batch_async(source, request) == 2
    assert source.results == ["ONE", "TWO"]
    assert [work.value for work in source.pending] == ["three"]
    assert not source.acquired


asyncio.run(main())
```

If an execute hook raises, later items are not executed and this source's shutdown
returns unprocessed items to its local queue. This is source behavior, not generic
replay permission or evidence that an external effect was reversed.
