"""Exercise actual process death on a fresh, isolated PostgreSQL job fixture."""

import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID, uuid4

import psycopg
from modkit_events.persistence import managed_lifecycle, native_sync
from modkit_events.persistence.ledger import ExecutionLedger
from modkit_events.persistence.recovery_profile import recovery_requirements

from modkit_workers.native_job import JobWorkSource
from modkit_workers.native_recovery import create_job_recovery, run_recovery_host
from modkit_workers.native_recovery_contracts import (
    NativeRecoveryConfig,
    NativeRecoveryResources,
    required_recovery_source_material_bytes,
)
from modkit_workers.native_recovery_setup import (
    configure_native_recovery_profile,
    preflight_native_recovery,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_postgres as db
import worker_fixture as fixture

CLAIM_LOSS = 81
HANDLER_LOSS = 82
ACK_LOSS = 83
RECOVERY_LOSS = 84
CANCEL_OBSERVED = 85


def worker_child(command, mode):
    # Profile only the test child. No replacement driver, fake receipt or SQL shortcut.
    def lose_claim(frame, event, value):
        if event == "return" and frame.f_code is JobWorkSource.acquire.__code__ and value:
            os._exit(CLAIM_LOSS)

    def lose_ack(frame, event, value):
        if event == "call" and frame.f_code is managed_lifecycle.acknowledge_commit_result.__code__:
            os._exit(ACK_LOSS)

    def handler(context):
        if mode == "handler":
            # The application's INSERT is staged on the original business root.
            os._exit(HANDLER_LOSS)
        if mode == "ack":
            # Only this data thread can trigger the fault, never a renewal.
            sys.setprofile(lose_ack)

    worker = fixture.configured_worker(command, handler)
    if mode == "claim":
        threading.setprofile(lose_claim)
    worker.start()
    try:
        fixture.wait_for(worker, lambda snap: snap.source.confirmed_succeeded == 1)
    finally:
        stopped = worker.stop(timeout=5)
    assert mode == "finish" and stopped.clean_stop, stopped


def reconciler_options():
    opts = db.connection_options("modkit_ci_reconciler_login")
    opts["options"] += " -c role=modkit_reconciler"
    opts["autocommit"] = False
    return opts


def recover(*, interrupt=False):
    """Commit one complete sweep in a new recovery interpreter with independent authority."""
    stop = threading.Event()
    cfg = NativeRecoveryConfig(
        namespace=b"jobs",
        readiness=fixture.readiness(),
        source_material_bytes=required_recovery_source_material_bytes(),
        discovery_budget=1,
        turn_interval_seconds=0.005,
    )
    limits = recovery_requirements(readiness=cfg.readiness).lifecycle_minimum
    preflight_native_recovery(cfg, limits=limits)
    receipt = configure_native_recovery_profile(limits=limits)
    ledger = ExecutionLedger()
    connection = native_sync.ManagedConnection.connect(
        execution_ledger=ledger, **reconciler_options()
    )

    class Authority:
        def validate_profile(self, namespace):
            assert namespace == b"jobs"

        @contextmanager
        def authorize_root(self, actual, namespace):
            assert actual is connection and namespace == b"jobs"
            yield
            if owner.snapshot().committed_sweeps:
                stop.set()

    resources = NativeRecoveryResources(configuration=receipt, connection=connection, ledger=ledger)
    owner = create_job_recovery(config=cfg, resources=resources, application=Authority())

    def lose_recovery(frame, event, value):
        # Stop after PostgreSQL committed the first real transition but before
        # the owner can publish its local cursor or counts.
        if event == "call" and frame.f_code is type(owner)._publish_commit.__code__:
            change = owner._pending
            if change.queued or change.held:
                os._exit(RECOVERY_LOSS)

    if interrupt:
        sys.setprofile(lose_recovery)
    code = run_recovery_host(owner, stop_event=stop)
    snap = owner.snapshot()
    assert code == 0 and snap.clean_stop, (code, snap.phase, snap.reason)
    assert snap.committed_sweeps == 1 and not snap.unresolved
    assert connection.closed and not ledger.uncertainty.present
    assert not any(managed_lifecycle.capacity_snapshot(execution_ledger=ledger).values())
    owner.dispose()
    print(
        "PASS recovery sweep",
        snap.committed_pages,
        snap.committed_queued,
        snap.committed_held,
    )


def child(*args, expected=0):
    result = subprocess.run([sys.executable, "-I", "-B", __file__, *args], check=False, timeout=20)
    assert result.returncode == expected, (args, result.returncode)


def resolve(held):
    # This fixture only: the handler deliberately exited before completion, the only
    # effect was its rolled-back INSERT, and the test application rejects the job.
    # Retain one immutable decision across two separate transaction owners.
    request = (
        held["work_id"],
        held["ownership_revision"],
        held["cycle"],
        held["attempt_count"],
        held["dispatch_id"],
        uuid4(),
        "confirmed_rejection",
        None,
        None,
        b"fixture-explicit-rejection",
        b"worker-fixture",
    )
    receipts = []
    for _ in range(2):
        with psycopg.connect(**reconciler_options()) as con:
            rows = con.execute(
                "SELECT * FROM modkit_events.e31(%s,%s::int8,%s::int4,%s::int4,%s,%s,%s,%s,%s,%s,%s)",
                request,
            ).fetchall()
            assert len(rows) == 1 and rows[0][0] == request[5]
            receipts.append(rows[0])
    assert receipts[0] == receipts[1]


def reject_stale_renewal(previous, recovered):
    """An old process cannot extend ownership after E13 advances the revision."""
    with psycopg.connect(**fixture.options()) as connection:
        try:
            connection.execute(
                "SELECT * FROM modkit_events.e05(%s,%s,%s::int8,%s::int4,%s::int4,%s::float8)",
                (
                    previous["work_id"],
                    previous["token"],
                    previous["ownership_revision"],
                    previous["cycle"],
                    previous["attempt_count"],
                    60.0,
                ),
            )
        except psycopg.Error as error:
            if error.sqlstate != "PZ003":
                raise
        else:
            raise AssertionError("Stale lease was accepted")
    assert fixture.read_job(previous["work_id"]) == recovered


def cancellation_child(work_id):
    """Revoke an admitted worker while its uncommitted application write is live."""
    entered, release = threading.Event(), threading.Event()

    def handler(context):
        assert context.work_id == str(work_id)
        entered.set()
        assert release.wait(12)

    worker = fixture.configured_worker("cancel-active", handler)
    worker.start()
    try:
        fixture.wait_for(worker, lambda snap: entered.is_set())
        record = fixture.read_job(work_id)
        assert record["state"] == "running"
        with psycopg.connect(**reconciler_options()) as connection:
            row = connection.execute(
                "SELECT * FROM modkit_events.e12(%s,%s,%s::int8,%s)",
                (work_id, record["token"], record["ownership_revision"], "cancelled"),
            ).fetchone()
            assert row == ("held",)
    finally:
        release.set()
        stopped = worker.stop(timeout=8)
    assert not stopped.clean_stop and not stopped.ready
    assert stopped.source.unresolved and stopped.source.unknown_outcomes == 1
    assert stopped.source.confirmed_succeeded == stopped.source.confirmed_failed == 0
    assert fixture.effects(work_id) == []
    # Retire this disposable process with its unknown resources intact.
    os._exit(CANCEL_OBSERVED)


def exercise():
    claim, running, done = (uuid4() for _ in range(3))
    for work_id, mode, expected in (
        (claim, "claim", CLAIM_LOSS),
        (running, "handler", HANDLER_LOSS),
        (done, "ack", ACK_LOSS),
    ):
        command = "loss-" + mode
        fixture.submit(work_id, command)
        child(mode, command, expected=expected)
    before = fixture.read_job(claim)
    dispatched = fixture.read_job(running)
    completed = fixture.read_job(done)
    assert before["state"] == "claimed" and before["attempt_count"] == 0
    assert dispatched["state"] == "running" and dispatched["attempt_count"] == 1
    assert fixture.effects(claim) == fixture.effects(running) == []
    assert completed["state"] == "succeeded" and completed["result"] == fixture.RESULT
    assert completed["success_origin"] == "guarded" and fixture.effects(done) == [(1,)]
    deadline = monotonic() + 12
    with psycopg.connect(**fixture.options()) as con:
        while con.execute("SELECT clock_timestamp()").fetchone()[0] < max(
            before["lease_until"], dispatched["lease_until"]
        ):
            assert monotonic() < deadline, "database lease did not expire"
            sleep(0.05)
    child("lost-recovery", expected=RECOVERY_LOSS)
    intermediate = (fixture.read_job(claim)["state"], fixture.read_job(running)["state"])
    assert intermediate in (("queued", "running"), ("claimed", "held")), intermediate
    child("recover")
    queued = fixture.read_job(claim)
    held = fixture.read_job(running)
    assert queued["state"] == "queued" and queued["token"] is None
    assert queued["ownership_revision"] == before["ownership_revision"] + 1
    assert held["state"] == "held" and held["dispatch_id"] == dispatched["dispatch_id"]
    assert held["ownership_revision"] == dispatched["ownership_revision"] + 1
    reject_stale_renewal(before, queued)
    reject_stale_renewal(dispatched, held)
    child("finish", "loss-claim")
    child("recover")
    assert fixture.read_job(claim)["state"] == "succeeded" and fixture.effects(claim) == [(1,)]
    assert fixture.read_job(running) == held and fixture.effects(running) == []
    assert fixture.read_job(done) == completed and fixture.effects(done) == [(1,)]
    resolve(held)
    assert fixture.read_job(running)["state"] == "failed" and fixture.effects(running) == []
    print("PASS lost claim, interrupted handler, lost acknowledgement and resolution replay")

    cancelled = uuid4()
    fixture.submit(cancelled, "cancel-active")
    child("cancel", str(cancelled), expected=CANCEL_OBSERVED)
    assert fixture.read_job(cancelled)["state"] == "held" and fixture.effects(cancelled) == []
    print("PASS active cancellation fences the stale handler and prevents its business write")


if __name__ == "__main__":
    db.require_ci_environment(os.environ)
    if not sys.flags.isolated or sys.flags.optimize:
        raise RuntimeError("isolated non-optimized test interpreter required")
    if len(sys.argv) == 1:
        exercise()
    elif len(sys.argv) == 3 and sys.argv[1] == "cancel":
        cancellation_child(UUID(sys.argv[2]))
    elif sys.argv[1:] == ["lost-recovery"]:
        recover(interrupt=True)
    elif sys.argv[1:] == ["recover"]:
        recover()
    else:
        worker_child(sys.argv[2], sys.argv[1])
