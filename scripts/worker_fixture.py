"""Isolated installed-package test helpers for the disposable Workers database."""

from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Event
from time import monotonic, sleep
from uuid import UUID, uuid4

import psycopg
from check_postgres import connection_options
from modkit_events.persistence.bindings import ReadinessExpectation
from modkit_events.persistence.ledger import ExecutionLedger
from modkit_events.persistence.managed_lifecycle import LifecycleLimits, capacity_snapshot
from modkit_events.persistence.models import (
    Capability,
    CleanupPolicy,
    MaterialState,
    ProtectedBindingInput,
)
from modkit_events.persistence.native_sync import ManagedConnection
from modkit_events.persistence.observations import SchemaStatus
from modkit_events.persistence.scope import Scope
from psycopg.rows import dict_row

from modkit_workers import AcquireRequest, HandlerKind, HandlerRegistration, HandlerRegistry
from modkit_workers.native_contracts import (
    NativeJobConfig,
    NativeJobResources,
    NativeWorkerSettings,
    WorkerState,
)
from modkit_workers.native_setup import configure_native_job_profile
from modkit_workers.native_worker import create_job_worker
from modkit_workers.persistence import bindings, models
from modkit_workers.persistence.catalog import get_statement

SCOPE = Scope("worker-fixture")
RESULT = b"worker-complete"


def options():
    values = connection_options("modkit_ci_runtime_login")
    values["options"] += " -c role=modkit_runtime"
    return values


def readiness():
    from modkit_events.persistence import migrations as events

    from modkit_workers.persistence import migrations as workers

    return ReadinessExpectation(
        components=tuple(
            SchemaStatus(
                component=descriptor.component,
                version=descriptor.version,
                migration_digest=bytes.fromhex(descriptor.migration_digest),
                catalog_contract_id="modkit-pg-ab-2",
                scope_format_id="MKSC-1",
                intent_format_id="MKPF-1",
            )
            for descriptor in (*events.manifest(), *workers.manifest())
        )
    )


def submit(work_id: UUID, command: str, *, max_attempts=3):
    job = models.JobInput(
        work_id=str(work_id),
        command_type=command,
        schema_version=1,
        scope=SCOPE,
        payload={"value": 1},
        max_attempts=max_attempts,
        original_available_at=datetime(2020, 1, 1, tzinfo=UTC),
        protected=ProtectedBindingInput(
            material_state=MaterialState.ABSENT,
            codec=None,
            key_version=None,
            expires_at=None,
            cleanup_policy=CleanupPolicy.RETAIN,
            sidecar=None,
            reference=None,
            content_binding=b"",
            recovery_metadata=b"",
            projection_metadata={},
        ),
    )
    request = bindings.submit(models.JobSubmitRequest(job=job))
    arguments = psycopg.sql.SQL(",").join(
        psycopg.sql.SQL("%s::" + parameter.wire_type.value)
        for parameter in get_statement("W01").parameters
    )
    statement = psycopg.sql.SQL("SELECT * FROM modkit_workers.w01({})").format(arguments)
    with psycopg.connect(**options()) as connection:
        assert connection.execute(statement, request.parameters).fetchall() == [(work_id, True)]


def read_job(work_id: UUID):
    with psycopg.connect(**options(), row_factory=dict_row) as connection:
        return connection.execute("SELECT * FROM modkit_workers.w02(%s)", (work_id,)).fetchone()


def effects(work_id: UUID):
    with psycopg.connect(**options()) as connection:
        return connection.execute(
            "SELECT attempt FROM public.worker_effects WHERE work_id=%s", (work_id,)
        ).fetchall()


class Application:
    def __init__(self, command):
        self.command = command

    def validate_profile(self, request):
        assert request.limit == 1
        assert [item.command_type for item in request.capabilities] == [self.command]

    @contextmanager
    def bind(self, root, context):
        assert context.scope == SCOPE and context.command_type == self.command
        assert context.payload == {"value": 1} and context.schema_version == 1
        row = root.connection.execute(
            "INSERT INTO public.worker_effects(work_id, attempt) VALUES (%s,%s) RETURNING pg_current_xact_id()::text",
            (UUID(context.work_id), context.attempt),
        ).fetchone()
        assert int(row[0]) == root.root_xid
        yield self

    def result(self):
        return RESULT


def configured_worker(command, handler, *, lease=3.0, interval=0.4):
    receipt = configure_native_job_profile(
        limits=LifecycleLimits(
            retained_cells=2,
            admitted_live=2,
            checkouts=2,
            roots=3,
            roots_per_checkout=2,
            executions=2,
            preparations=2,
            preparations_per_execution=1,
            prepare_bytes=1049857,
            prepare_bytes_per_execution=1049857,
            results=2,
            results_per_ticket=1,
            result_bytes=44129507,
            result_bytes_per_ticket=44129507,
            cleanup_bundles=2,
            cleanup_bytes=8192,
            construction_slots=6,
        )
    )
    data, renewal = ExecutionLedger(), ExecutionLedger()
    settings = options()
    settings["autocommit"] = False
    return create_job_worker(
        registry=HandlerRegistry(
            [
                HandlerRegistration(
                    command_type=command, schema_version=1, handler=handler, kind=HandlerKind.SYNC
                )
            ]
        ),
        application=Application(command),
        config=NativeJobConfig(
            readiness=readiness(),
            lease_seconds=lease,
            max_acquire_page_payload_bytes=1048576,
            max_payload_bytes=4096,
            max_payload_depth=8,
            max_result_bytes=1024,
            source_material_bytes=8388608,
        ),
        resources=NativeJobResources(
            configuration=receipt,
            data_connection=ManagedConnection.connect(execution_ledger=data, **settings),
            renewal_connection=ManagedConnection.connect(execution_ledger=renewal, **settings),
            data_ledger=data,
            renewal_ledger=renewal,
        ),
        request=AcquireRequest(
            capabilities=[Capability(command_type=command, schema_version=1)],
            limit=1,
            discovery_budget=32,
        ),
        settings=NativeWorkerSettings(
            renewal_interval_seconds=interval, poll_interval_seconds=0.05, drain_timeout_seconds=10
        ),
    )


def wait_for(worker, predicate, timeout=8):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        snap = worker.snapshot()
        if predicate(snap):
            return
        if snap.state == WorkerState.FAILED:
            break
        sleep(0.02)
    raise AssertionError(worker.snapshot())


def exercise_worker():
    command = "local-check"
    failed_id, work_id = uuid4(), uuid4()
    submit(failed_id, command)
    entered, release = Event(), Event()
    calls = []

    def handler(context):
        calls.append(context.work_id)
        if context.work_id == str(failed_id):
            raise ValueError("synthetic handler error after business write")
        entered.set()
        assert release.wait(12)

    worker = configured_worker(command, handler)
    worker.start()
    try:
        wait_for(worker, lambda snap: snap.source.confirmed_failed == 1)
        failed = read_job(failed_id)
        assert failed["state"] == "failed" and failed["result"] is None
        assert failed["attempt_count"] == 1 and effects(failed_id) == []
        submit(work_id, command)
        wait_for(worker, lambda snap: entered.is_set() and snap.ready)
        assert effects(work_id) == []
        first = read_job(work_id)
        assert first["state"] == "running" and first["attempt_count"] == 1
        observed = worker.snapshot().source.renewal_commits
        wait_for(worker, lambda snap: snap.source.renewal_commits >= observed + 2)
        assert read_job(work_id)["lease_until"] > first["lease_until"]
        worker.request_stop()
        assert not worker.snapshot().ready
        timed_out = worker.stop(timeout=0)
        assert timed_out.stop_requested and not timed_out.clean_stop
        assert timed_out.execution_in_flight
        wait_for(
            worker, lambda snap: snap.source.renewal_commits > timed_out.source.renewal_commits
        )
        assert effects(work_id) == []
    finally:
        release.set()
        stopped = worker.stop(timeout=12)
    assert stopped.clean_stop and stopped.source.cleanup_complete, stopped
    assert stopped.source.confirmed_succeeded == 1 and stopped.source.confirmed_failed == 1
    assert calls == [str(failed_id), str(work_id)]
    row = read_job(work_id)
    assert row["state"] == "succeeded" and row["result"] == RESULT
    assert effects(work_id) == [(1,)]
    assert not any(capacity_snapshot(execution_ledger=ExecutionLedger()).values())
    print("PASS installed JobWorker dispatch, rollback, renewal, drain, commit and cleanup")
