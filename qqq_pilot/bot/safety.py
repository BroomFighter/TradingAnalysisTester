"""Crash-safety helpers: single-instance lock, STOP file, controls and flatten.

The STOP file is a simple emergency brake: if runtime/STOP exists, the bot pauses
new entries and closes any open trade. `python -m bot flatten` creates it, and
also closes positions directly when the bot is not running.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from .clock import dual_time, ensure_utc, utc_now
from .errors import LockError

if os.name == "nt":  # pragma: no cover - platform branch
    import msvcrt
else:  # pragma: no cover - platform branch
    import fcntl

_HELD_PATHS: set[str] = set()
_HELD_GUARD = threading.Lock()


class InstanceLock:
    """An OS-level exclusive file lock so two bot instances cannot run.

    The operating system releases the lock when the process exits, so a crash
    does not leave the bot permanently locked. The file itself is left in place.
    """

    def __init__(self, path: str | Path, pid: Optional[int] = None):
        self.path = Path(path)
        self.pid = int(pid) if pid is not None else os.getpid()
        self._fh = None
        self._key: Optional[str] = None

    def acquire(self) -> "InstanceLock":
        key = str(self.path.resolve())
        with _HELD_GUARD:
            if key in _HELD_PATHS:
                raise LockError(
                    f"Another QQQ Pilot bot is already running in this folder (lock file {self.path})."
                )
            _HELD_PATHS.add(key)
        self._key = key
        fh = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                fh = open(self.path, "r+", encoding="utf-8")
            except FileNotFoundError:
                fh = open(self.path, "w+", encoding="utf-8")
            fh.seek(0)
            if not fh.read(1):
                fh.write(" ")
                fh.flush()
            fh.seek(0)
            if os.name == "nt":  # pragma: no cover - platform branch
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover - platform branch
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            payload = {"pid": self.pid, "started_at": utc_now().isoformat(), "mode": "paper"}
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps(payload))
            fh.flush()
            self._fh = fh
            return self
        except OSError as exc:
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass
            if self._key is not None:
                with _HELD_GUARD:
                    _HELD_PATHS.discard(self._key)
                self._key = None
            raise LockError(
                f"Another QQQ Pilot bot is already running (lock file {self.path}). "
                "Only one bot may run in a runtime folder."
            ) from exc

    def release(self) -> None:
        fh = self._fh
        self._fh = None
        if fh is not None:
            try:
                fh.seek(0)
                if os.name == "nt":  # pragma: no cover - platform branch
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:  # pragma: no cover - platform branch
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            finally:
                try:
                    fh.close()
                except OSError:
                    pass
        if self._key is not None:
            with _HELD_GUARD:
                _HELD_PATHS.discard(self._key)
            self._key = None

    def __enter__(self) -> "InstanceLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def stop_file_path(runtime_dir: str | Path) -> Path:
    return Path(runtime_dir) / "STOP"


def create_stop_file(runtime_dir: str | Path, reason: str, now: Optional[datetime] = None) -> Path:
    runtime = Path(runtime_dir)
    runtime.mkdir(parents=True, exist_ok=True)
    path = stop_file_path(runtime)
    if not path.exists():
        moment = ensure_utc(now) if now is not None else utc_now()
        path.write_text(
            "STOP\n"
            f"Requested by: {reason}\n"
            f"Time (New York / Dubai): {dual_time(moment)}\n"
            "This file pauses new entries and closes any open trade.\n"
            "Delete this file only after you have checked Alpaca and want entries again.\n",
            encoding="utf-8",
        )
    return path


def write_control_command(
    runtime_dir: str | Path,
    command: str,
    *,
    source: str = "cli",
    payload: Optional[dict] = None,
    now: Optional[datetime] = None,
) -> Path:
    control_dir = Path(runtime_dir) / "control"
    control_dir.mkdir(parents=True, exist_ok=True)
    moment = ensure_utc(now) if now is not None else utc_now()
    body = {"command": command, "source": source, "ts": moment.isoformat(), **(payload or {})}
    final_path = control_dir / f"{moment.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}.json"
    temp_path = control_dir / f".{final_path.name}.tmp"
    temp_path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    os.replace(temp_path, final_path)
    return final_path


@dataclass
class FlattenResult:
    ok: bool
    bot_running: bool
    stop_path: Path
    message: str
    closed_symbols: list[str] = field(default_factory=list)
    canceled_orders: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def perform_flatten(
    settings,
    *,
    broker=None,
    journal=None,
    lock_path: Optional[str | Path] = None,
    now_fn: Callable[[], datetime] = utc_now,
) -> FlattenResult:
    """Create STOP, then either queue a command for the running bot or close directly."""
    runtime = Path(settings.runtime_dir)
    runtime.mkdir(parents=True, exist_ok=True)
    now = ensure_utc(now_fn())
    stop_path = create_stop_file(runtime, "python -m bot flatten", now=now)

    probe = InstanceLock(Path(lock_path) if lock_path else runtime / "bot.lock")
    bot_running = False
    try:
        probe.acquire()
        probe.release()
    except LockError:
        bot_running = True

    if bot_running:
        control_path = write_control_command(runtime, "flatten", source="cli", now=now)
        return FlattenResult(
            ok=True,
            bot_running=True,
            stop_path=stop_path,
            message=(
                f"A running bot was found. STOP file created at {stop_path} and flatten command queued "
                f"({control_path.name}). The bot will close its position on its next tick, within about one second."
            ),
        )

    if broker is None:
        return FlattenResult(
            ok=False,
            bot_running=False,
            stop_path=stop_path,
            message=(
                f"STOP file created at {stop_path}, so entries are paused. No Alpaca keys are set, so "
                "positions could not be checked or closed directly. Add paper keys to .env and run flatten again."
            ),
        )

    errors: list[str] = []
    canceled: list[str] = []
    closed: list[str] = []
    try:
        open_orders = broker.get_open_orders()
        positions = broker.get_positions()
    except Exception as exc:
        return FlattenResult(
            ok=False,
            bot_running=False,
            stop_path=stop_path,
            message=f"STOP file created, but Alpaca positions and orders could not be read: {exc}",
            errors=[str(exc)],
        )

    for order in open_orders:
        try:
            broker.cancel_order(order.id)
            canceled.append(order.id)
        except Exception as exc:
            errors.append(f"cancel order {order.id}: {exc}")

    for position in positions:
        try:
            order = broker.close_position(position.symbol)
            closed.append(position.symbol)
            if journal is not None:
                payload = order.to_dict()
                payload["role"] = "FLATTEN_CLOSE"
                payload["detail"] = {"note": "Direct flatten command while the bot was not running."}
                journal.record_order(None, now, payload)
                journal.log_jsonl("external_order", payload)
        except Exception as exc:
            errors.append(f"close position {position.symbol}: {exc}")

    if journal is not None:
        journal.record_command(
            now,
            "flatten",
            source="cli",
            status="executed" if not errors else "partial",
            detail={
                "direct": True,
                "orders_canceled": canceled,
                "positions_closed": closed,
                "errors": errors,
            },
        )

    if errors:
        message = (
            f"STOP file created at {stop_path}. Direct flatten had problems: canceled {len(canceled)} order(s), "
            f"closed {len(closed)} position(s). " + " | ".join(errors) + " Check Alpaca and run flatten again."
        )
    elif not positions and not open_orders:
        message = f"STOP file created at {stop_path}. The bot was not running. No open positions or orders were found."
    else:
        message = (
            f"STOP file created at {stop_path}. The bot was not running. Direct flatten canceled {len(canceled)} "
            f"open order(s) and closed {len(closed)} position(s): {', '.join(closed) if closed else 'none'}."
        )
    return FlattenResult(
        ok=not errors,
        bot_running=False,
        stop_path=stop_path,
        message=message,
        closed_symbols=closed,
        canceled_orders=canceled,
        errors=errors,
    )
