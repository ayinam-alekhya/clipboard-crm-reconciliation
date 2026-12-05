"""Serialize pipeline runs and reviewer writes for a shared local database."""
import fcntl
from contextlib import contextmanager

from .sources import SourceError


@contextmanager
def workflow_lock(database):
    database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with database.with_suffix(".lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SourceError("Another pipeline run or approval is in progress.") from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
