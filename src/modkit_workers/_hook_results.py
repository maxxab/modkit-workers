"""Dispose only new, unstarted Python objects accidentally returned by a hook."""

import inspect
from types import CoroutineType, GeneratorType


def close_unstarted(value: object) -> None:
    # Closing a suspended object can run application code inside a transaction.
    if type(value) is CoroutineType and inspect.getcoroutinestate(value) == inspect.CORO_CREATED:
        value.close()
    elif type(value) is GeneratorType and inspect.getgeneratorstate(value) == inspect.GEN_CREATED:
        value.close()
