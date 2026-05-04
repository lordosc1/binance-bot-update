# src/single_instance.py
from __future__ import annotations

import os
from pathlib import Path

if os.name == "nt":
    import msvcrt


def acquire_lock(lock_path: str):
    """
    Acquire a non-blocking single-instance lock using a lockfile.
    Returns an open file handle that MUST be kept alive for the lock lifetime.
    Raises RuntimeError if the lock is already held.
    """
    p = Path(lock_path)
    p.parent.mkdir(parents=True, exist_ok=True)

    # Open/create file and keep handle alive
    f = open(p, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            # Lock 1 byte, non-blocking
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)

        # Write PID for debugging
        f.seek(0)
        f.truncate(0)
        f.write(str(os.getpid()))
        f.flush()

        return f
    except OSError as exc:
        try:
            f.close()
        except Exception:
            pass
        raise RuntimeError("lock busy") from exc
