"""Cross-process locks and atomic JSON writes for local runtime files."""

import errno
import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class FileBusyError(TimeoutError):
    pass


@contextmanager
def lock_runtime_file(path: Path, timeout: float):
    """Lock a stable sidecar while the data file can be replaced atomically."""
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with path.with_name(path.name + ".lock").open("a+b") as handle:
        while True:
            try:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                # Windows reports a byte-range lock conflict as a sharing violation.
                busy = exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK)
                if not busy and getattr(exc, "winerror", None) not in (32, 33):
                    raise
                if time.monotonic() >= deadline:
                    raise FileBusyError from None
                time.sleep(0.1)
        yield
        # Closing the descriptor releases the OS lock, also on exception or process exit.


def replace_runtime_json(path: Path, data: dict) -> None:
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", suffix=".tmp", delete=False) as handle:
            temp_path = Path(handle.name)
            json.dump(data, handle, ensure_ascii=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
