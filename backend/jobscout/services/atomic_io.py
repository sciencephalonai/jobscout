"""Atomic file writes and a single-writer lockfile for sources tooling."""

from __future__ import annotations

import contextlib
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    """Write *text* via a same-directory temp file then ``os.replace``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


@contextmanager
def single_writer_lock(
    lock_path: Path,
    *,
    stale_after_s: float = 3600.0,
    poll_s: float = 0.05,
    timeout_s: float = 30.0,
) -> Iterator[None]:
    """Exclusive lockfile so two validate/extract runs cannot clobber YAML."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            try:
                os.write(fd, f"{os.getpid()}\n".encode())
            finally:
                os.close(fd)
            break
        except FileExistsError:
            try:
                age = time.time() - lock_path.stat().st_mtime
            except OSError:
                age = 0.0
            if age > stale_after_s:
                with contextlib.suppress(OSError):
                    lock_path.unlink()
                    continue
            if time.monotonic() >= deadline:
                raise TimeoutError(f"could not acquire lock {lock_path}") from None
            time.sleep(poll_s)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock_path.unlink()
