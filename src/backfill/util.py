# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Small, dependency-free helpers shared by every module (files, time, paths, environment)."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def iso_utc_now() -> str:
    """The current time in UTC as ``YYYY-MM-DDTHH:MM:SSZ`` (whole seconds), the format of every time stamp backfill stores."""
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def day_stamp() -> str:
    """Today's date in UTC as ``YYYY-MM-DD``; names the daily journal files."""
    return datetime.now(UTC).strftime("%Y-%m-%d")


def slugify(value: str) -> str:
    """A file-name-safe form of ``value`` (letters, digits, ``.``, ``_``, ``-``); ``unknown`` when nothing is left."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-")
    return slug or "unknown"


def truthy(value: str | None) -> bool:
    """Whether an environment value means yes: ``1``, ``true``, ``yes`` or ``on`` in any case; ``None`` and anything else is no."""
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def replace_with_retry(source: Path, target: Path, attempts: int = 8) -> None:
    """``os.replace`` that survives Windows' habit of refusing while another process (or a scanner) has the target open."""
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if os.name != "nt" or attempt == attempts - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


def write_text_atomic(path: Path, text: str) -> None:
    """Replace ``path`` by ``text`` without ever exposing a half-written file (unique temp name: sessions run in parallel)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        replace_with_retry(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None


@contextlib.contextmanager
def advisory_lock(path: Path, timeout_seconds: float = 15.0):
    """Exclusive cross-process lock on ``path`` (a small ``.lock`` file): ``flock`` on POSIX, ``msvcrt.locking`` on Windows.

    Async agent hooks (Codex runs most of them asynchronously) overlap; whoever holds the lock reads and extends a session's
    files, so each transcript line is processed exactly once. If the lock cannot be taken in time the caller proceeds
    unlocked rather than blocking an agent session.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    locked = False
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        deadline = time.monotonic() + timeout_seconds
        while True:
            try:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                elif msvcrt is not None:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
        yield locked
    finally:
        if locked:
            with contextlib.suppress(OSError):
                handle.seek(0)
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                elif msvcrt is not None:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        handle.close()


def env_paths(env: Mapping[str, str], *names: str) -> list[Path]:
    """Paths listed in environment variables (separated like ``PATH``; on Windows ``;``)."""
    found: list[Path] = []
    for name in names:
        for part in env.get(name, "").split(os.pathsep):
            part = part.strip().strip('"')
            if part:
                found.append(Path(part).expanduser())
    return found


def write_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Write ``payload`` as indented UTF-8 JSON, atomically (readers never see a half-written file)."""
    write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n")


def read_json(path: Path) -> dict[str, Any]:
    """Read a JSON object from ``path``; ``{}`` when the file is missing, unreadable, not JSON or not an object."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def append_jsonl(path: Path, payload: Mapping[str, Any]) -> None:
    """Append ``payload`` as one JSON line, creating the folder; one write per line so concurrent sessions never interleave inside a
    line.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False, default=str) + "\n"
    with path.open("a", encoding="utf-8", newline="") as handle:
        handle.write(line)  # a single write: concurrent sessions do not interleave inside a line


def iter_jsonl(path: Path):
    """Yield the JSON objects of a JSON-lines file, skipping blank lines, damaged lines and non-objects; nothing when the file cannot
    be read.
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    value = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(value, dict):
                    yield value
    except OSError:
        return


def same_path(first: Path, second: Path) -> bool:
    """Whether two paths name the same place, ignoring case and separators on systems where those do not matter (Windows)."""
    return os.path.normcase(str(first)) == os.path.normcase(str(second))


def is_within(path: Path, parent: Path) -> bool:
    """Whether ``path`` is ``parent`` or lies inside it, compared as text (no symlink resolution) with the same case rules as
    ``same_path``.
    """
    try:
        Path(os.path.normcase(str(path))).relative_to(os.path.normcase(str(parent)))
    except ValueError:
        return False
    return True


def folder_size(path: Path) -> int:
    """Total size in bytes of the regular files below ``path``; files that vanish or cannot be read count as zero."""
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def human_bytes(count: int) -> str:
    """A size for people: ``512 B``, ``1.5 KB``, ``3.2 MB`` or ``1.0 GB``."""
    size = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{count} B"


def backup_file(path: Path) -> Path | None:
    """Copy ``path`` to ``<name>.bak-<time>`` before it is changed."""
    if not path.exists():
        return None
    base = path.with_name(f"{path.name}.bak-{datetime.now().strftime('%Y%m%d%H%M%S')}")
    target, counter = base, 1
    while target.exists():
        target = base.with_name(f"{base.name}.{counter}")
        counter += 1
    target.write_bytes(path.read_bytes())
    return target


def backup_to(path: Path, folder: Path) -> Path | None:
    """Like ``backup_file`` but the copy goes into ``folder`` (so a project never gets stray ``.bak`` files)."""
    if not path.exists():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{path.name}.bak-{datetime.now().strftime('%Y%m%d%H%M%S%f')}"
    target.write_bytes(path.read_bytes())
    return target


def parse_time(value: Any) -> datetime | None:
    """Parse an ISO 8601 time stamp (``Z`` allowed) into an aware datetime, assuming UTC when it names no zone; ``None`` for anything
    else.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Context:
    """Where things live. Tests build one with temporary folders; hooks build one from the environment."""

    home: Path
    claude_home: Path
    codex_home: Path
    shared_root: Path
    env: Mapping[str, str]

    @classmethod
    def from_environment(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        home: Path | None = None,
        claude_home: Path | None = None,
        codex_home: Path | None = None,
        shared_root: Path | None = None,
    ) -> Context:
        """Build a ``Context`` from the environment. Explicit arguments win over ``CLAUDE_CONFIG_DIR``, ``CODEX_HOME`` and
        ``BACKFILL_HOME``, which win over the defaults (``~/.claude``, ``~/.codex``, ``~/.backfill``, or ``%LOCALAPPDATA%\backfill``
        on Windows). Tests pass folders explicitly and never touch the real ones.
        """
        env = os.environ if env is None else env
        home = (home or Path.home()).resolve()

        def pick(explicit: Path | None, key: str, default: Path) -> Path:
            if explicit is not None:
                return explicit.expanduser().resolve()
            configured = env.get(key, "").strip()
            return (Path(configured).expanduser() if configured else default).resolve()

        if os.name == "nt" and env.get("LOCALAPPDATA"):
            default_shared = Path(env["LOCALAPPDATA"]) / "backfill"
        else:
            default_shared = home / ".backfill"
        return cls(
            home=home,
            claude_home=pick(claude_home, "CLAUDE_CONFIG_DIR", home / ".claude"),
            codex_home=pick(codex_home, "CODEX_HOME", home / ".codex"),
            shared_root=pick(shared_root, "BACKFILL_HOME", default_shared),
            env=env,
        )

    @property
    def errors_log(self) -> Path:
        """``hook-errors.log`` in the data folder, where hooks write the problems they swallowed."""
        return self.shared_root / "hook-errors.log"

    @property
    def runtime_dir(self) -> Path:
        """The copy of the package that the hooks run (``runtime`` in the data folder)."""
        return self.shared_root / "runtime"

    @property
    def launcher(self) -> Path:
        """``run.py`` in the data folder: the stable command the hooks call, which imports the runtime copy."""
        return self.shared_root / "run.py"


def record_error(ctx: Context | None, exc: BaseException) -> None:
    """Append a problem to ``hook-errors.log``; a logger must never break a session, so this swallows I/O errors."""
    try:
        target = (ctx or Context.from_environment()).errors_log
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(f"{iso_utc_now()} {type(exc).__name__}: {exc}\n")
    except Exception:  # noqa: BLE001 - nothing may escape from here
        pass
