# modkit-workers

Python 3.12+ worker contracts and bounded execution for applications that own
their job queue. The MIT-licensed package requires `modkit-events>=0.2,<0.3`.
Events works independently of Workers.

## Install

When using GitHub release assets, download the wheels from
[Events 0.2.0](https://github.com/maxxab/modkit-events/releases/tag/v0.2.0)
and [Workers 0.1.0](https://github.com/maxxab/modkit-workers/releases/tag/v0.1.0)
into a clean virtual environment's working directory. Verify their SHA256 values
against the release notes and install both together.

```sh
python -m pip install --no-index modkit_events-0.2.0-py3-none-any.whl modkit_workers-0.1.0-py3-none-any.whl
python -m pip check
```

## Run one batch

```python
from modkit_events.persistence.models import Capability
from modkit_workers import AcquireRequest, RenewalOwner
from modkit_workers.runtime import run_batch


class LocalSource:
    renewal_owner = RenewalOwner.SOURCE

    def acquire(self, request):
        return ("first", "second")[:request.limit]

    def execute(self, item):
        print(item)

    def shutdown(self):
        pass


request = AcquireRequest(
    capabilities=[Capability(command_type="local", schema_version=1)],
    limit=2,
    discovery_budget=16,
)
assert run_batch(LocalSource(), request) == 2
```

The source above uses in-memory examples. `run_batch` and `run_batch_async`
acquire once, execute sequentially and attempt shutdown once after acquisition
begins. Their counts reflect normal execution returns. A second cancellation
can interrupt async cleanup. A hook accidentally returning an unstarted Python
coroutine raises a type error and the runner closes the coroutine.

Use [worker contracts](docs/worker-contracts.md) for registration, validation,
ownership and failure semantics. Applications supply durable storage, admission
and authorization, retry limits, lease renewal, cancellation and shutdown policy.
A Kubernetes restart can repeat a job. Fence stale attempts and reconcile any
uncertain external effect before retrying. This package supplies no automatic
external-effect recovery, EventWorker, cluster scheduler or exactly-once delivery.

## Optional integrations

The `native` extra requests Events' native profile. Install it in a separate
environment if the application uses a different driver. This version requires
psycopg 3.3.8 binary and libpq 18.6. Never bypass profile checks. The optional
`redis`, `sqlalchemy`, `postgresql-psycopg`, `postgresql-asyncpg` and `pydantic`
extras select dependencies. They do not provide a service or general PostgreSQL
support through the Events SQLite SQLAlchemy adapter.

The [native JobWorker](docs/native-worker-runtime.md) is an experimental,
single-slot synchronous worker restricted to database-local handlers and
absent protected material. [Recovery](docs/native-recovery.md) requires a
supported interpreter, driver and application-owned database authority.
External calls, GPU inference and automatic retries after an uncertain commit
are outside this profile. Production runtime and failure recovery qualification
remain open. Earlier checkpoints in the native guides describe specific test
revisions and bounded results.

[Migration resources](docs/installation.md) expose SQL to the application.
Importing Workers never installs a schema or starts a service. Windows tests
cover portable APIs and explicit refusal of the unsupported migration reader.
See the [PostgreSQL checks](docs/postgresql-ci.md) for installation, rollback,
receipt and role coverage.

## Verify a checkout

Use a clean Events checkout at the commit in `scripts/ci_dependency.json`,
Go Task and a Python virtual environment. Run `task setup` and then
`task check EVENTS_ROOT=/path/to/modkit-events`. The installed-wheel tests
create a fresh environment and require package-index access. GitHub Actions
runs the separate disposable PostgreSQL fixture.
