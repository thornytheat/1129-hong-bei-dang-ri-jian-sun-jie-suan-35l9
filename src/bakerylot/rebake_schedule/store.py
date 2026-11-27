"""Atomic, shift-idempotent persistence for supplementary bake orders."""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import RLock
from typing import Any

try:  # POSIX lock is available in the deployment and test environment.
    import fcntl
except ImportError:  # pragma: no cover - portability fallback
    fcntl = None


def canonical_fingerprint(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode("utf-8")).hexdigest()


def atomic_write_json(path: str | Path, document: Mapping | dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(document, handle, ensure_ascii=False, indent=2, allow_nan=False, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        try:
            directory_fd = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            # Some filesystems do not support directory fsync; rename is still
            # atomic on the same filesystem.
            pass
    except BaseException:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise


class RebakeOrderStore:
    """One current rebake order per shift, stored as atomically replaced JSON."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.lock = RLock()

    def _empty(self) -> dict[str, Any]:
        return {"version": 1, "orders": []}

    def load(self) -> dict[str, Any]:
        with self.lock:
            if not self.path.exists():
                return self._empty()
            try:
                document = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                # A torn direct overwrite should never occur because commits use
                # rename.  If an externally written file is unreadable, do not
                # silently overwrite it; callers can recover the previous file.
                raise
            if not isinstance(document, dict) or not isinstance(document.get("orders"), list):
                raise ValueError("REBAKE_STORE_CORRUPT")
            return document

    def list_orders(self) -> list[dict[str, Any]]:
        return list(self.load()["orders"])

    def get(self, shift: str) -> dict[str, Any] | None:
        key = str(shift)
        for order in self.load()["orders"]:
            if str(order.get("shift")) == key:
                return order
        return None

    @contextmanager
    def _exclusive_file_lock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_name(f"{self.path.name}.lock")
        with lock_path.open("a+", encoding="utf-8") as handle:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def commit(
        self,
        shift: str,
        schedule: dict[str, Any],
        *,
        fingerprint: str | None = None,
        source_fingerprint: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Create or idempotently update the one order for ``shift``.

        Returns ``(order, created_or_changed)``.  An exact same-shift rerun
        returns the stored order and ``False`` without writing another record.
        A changed schedule atomically replaces the current version; if the
        replace is interrupted/fails, the prior file remains untouched.
        """
        key = str(shift)
        schedule_fingerprint = fingerprint or canonical_fingerprint(schedule)
        with self.lock, self._exclusive_file_lock():
            document = self.load()
            orders = document["orders"]
            for position, existing in enumerate(orders):
                if str(existing.get("shift")) != key:
                    continue
                if existing.get("fingerprint") == schedule_fingerprint:
                    return existing, False
                previous = {
                    "revision": existing.get("revision", 1),
                    "fingerprint": existing.get("fingerprint"),
                    "schedule": existing.get("schedule"),
                }
                updated = {
                    **existing,
                    "revision": int(existing.get("revision", 1)) + 1,
                    "fingerprint": schedule_fingerprint,
                    "source_fingerprint": source_fingerprint or existing.get("source_fingerprint"),
                    "schedule": schedule,
                    "previous_version": previous,
                }
                orders[position] = updated
                atomic_write_json(self.path, document)
                return updated, True

            order = {
                "order_id": f"RB-{key}",
                "shift": key,
                "revision": 1,
                "status": "committed",
                "fingerprint": schedule_fingerprint,
                "source_fingerprint": source_fingerprint,
                "schedule": schedule,
            }
            orders.append(order)
            atomic_write_json(self.path, document)
            return order, True

    def count_for_shift(self, shift: str) -> int:
        key = str(shift)
        return sum(1 for order in self.list_orders() if str(order.get("shift")) == key)


atomic_save_json = atomic_write_json
save_atomic = atomic_write_json
write_json_atomic = atomic_write_json
