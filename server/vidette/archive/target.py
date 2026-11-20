"""Where the archive goes: an SSH host or a local folder (a NAS mount, a USB disk).

On an SSH host only standard tools are used: sh, mkdir, cat, mv, rm, find, du, df and
sha256sum (or shasum). Nothing is installed there and nothing there can read the clips:
it receives ciphertext. One SSH connection is reused for the whole run (ControlMaster),
so the thousands of small commands of a night cost one handshake.

Every object is written as `.<name>.part`, its SHA-256 is computed where it landed and
compared with the one computed here while it was sent, and only then is it renamed into
place: a copy that was cut off or altered on the way is never taken for a copy.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Protocol

from vidette.paths import private_dir

CHUNK = 256 * 1024
DAY_RE = re.compile(r"^(?P<camera>[A-Za-z0-9_-]+)/(?P<day>\d{4}-\d{2}-\d{2})$")
KEPT_DIR = "kept"  # imports kept until deleted by hand: never pruned by keep_days
_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
SSH_TIMEOUT_S = 120.0
CONTROL_DIR = Path("~/.cache/vidette/ssh")


class ArchiveError(Exception):
    """A copy failed or the target cannot be used; the message says what to do."""


@dataclass(frozen=True)
class Space:
    free_bytes: int


@dataclass(frozen=True)
class StoredDay:
    camera: str
    day: str  # YYYY-MM-DD
    bytes: int

    @property
    def rel(self) -> str:
        return f"{self.camera}/{self.day}"


@dataclass(frozen=True)
class Sent:
    rel: str  # where it is, relative to the archive root
    bytes: int
    sha256: str


class Pacer(Protocol):
    def spend(self, n: int) -> None: ...


class Throttle:
    """At most `rate` bytes a second on average; idle time earns at most one second of
    credit (no burst after a pause). None: no limit."""

    def __init__(
        self,
        rate: float | None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        stop: threading.Event | None = None,
    ) -> None:
        self.rate = rate
        self._clock = clock
        self._sleep = sleep
        self._stop = stop
        self._start = clock()
        self._sent = 0.0

    def spend(self, n: int) -> None:
        if self._stop is not None and self._stop.is_set():
            raise ArchiveError("stopped")  # the object is dropped there; the run ends
        if not self.rate:
            return
        now = self._clock()
        if now - self._start - self._sent / self.rate > 1.0:  # idle: drop the old credit
            self._start = now - 1.0
            self._sent = 0.0
        self._sent += n
        ahead = self._sent / self.rate - (now - self._start)
        if ahead > 0:
            self._sleep(ahead)


def check_rel(rel: str) -> str:
    """A path inside the archive: names of letters, digits, '.', '_' and '-' only."""
    parts = rel.split("/")
    if not parts or any(not _NAME_RE.match(part) or part in (".", "..") for part in parts):
        raise ArchiveError(f"refusing an archive path that is not plain: {rel!r}")
    return rel


def copy_stream(source: IO[bytes], sink: IO[bytes], pacer: Pacer | None) -> tuple[int, str]:
    """Copy until EOF, paced; returns (bytes, sha256 of what was copied)."""
    digest = hashlib.sha256()
    total = 0
    while chunk := source.read(CHUNK):
        if pacer is not None:
            pacer.spend(len(chunk))
        sink.write(chunk)
        digest.update(chunk)
        total += len(chunk)
    sink.flush()
    return total, digest.hexdigest()


class Target(Protocol):
    label: str  # for logs: the target without anything secret
    fingerprint: str  # which target an archive manifest entry belongs to

    def space(self) -> Space: ...
    def send(self, rel_dir: str, name: str, source: IO[bytes], pacer: Pacer | None) -> Sent: ...
    def days(self) -> list[StoredDay]: ...
    def kept(self) -> list[StoredDay]: ...
    def names(self, rel_dir: str) -> list[str]: ...
    def remove(self, rel: str) -> None: ...
    def clean_parts(self) -> int: ...
    def open(self, rel: str) -> tuple[IO[bytes], Callable[[], None]]: ...


def parse_target(text: str, ssh_options: list[str] | None = None) -> Target:
    """`user@host:path`, `ssh://user@host:port/path` or a local folder."""
    value = text.strip()
    if value.startswith("ssh://"):
        rest = value[len("ssh://") :]
        authority, slash, path = rest.partition("/")
        host, port = authority, None
        if ":" in authority.rsplit("@", 1)[-1]:
            host, port_text = authority.rsplit(":", 1)
            if not port_text.isdigit():
                raise ArchiveError(f"archive.target: '{port_text}' is not a port")
            port = int(port_text)
        if not host or not slash or not path:
            raise ArchiveError("archive.target: ssh://user@host/path needs a host and a path")
        return SshTarget(host, path, port=port, options=ssh_options or [])
    head, colon, path = value.partition(":")
    if colon and head and "/" not in head and not re.fullmatch(r"[A-Za-z]", head):
        if not path:
            raise ArchiveError("archive.target: user@host:path needs a path after ':'")
        return SshTarget(head, path, options=ssh_options or [])
    return LocalTarget(Path(value).expanduser())


def _fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _parse_du(output: str) -> list[StoredDay]:
    found: list[StoredDay] = []
    for line in output.splitlines():
        size, _tab, rel = line.strip().partition("\t")
        if not size.isdigit():
            size, _space, rel = line.strip().partition(" ")
        rel = rel.strip().removeprefix("./")
        camera, _slash, day = rel.partition("/")
        if size.isdigit() and camera and day:
            found.append(StoredDay(camera, day, int(size) * 1024))
    return found


# --- SSH --------------------------------------------------------------------------------


_REMOTE_SEND = r"""set -e
umask 077
d="$1"; f="$2"
mkdir -p "$d"
cat > "$d/.$f.part"
( sha256sum "$d/.$f.part" 2>/dev/null || shasum -a 256 "$d/.$f.part" ) | cut -d' ' -f1
"""
_REMOTE_COMMIT = r"""set -e
mv -f "$1/.$2.part" "$1/$2"
"""
_REMOTE_DROP = r"""rm -f "$1/.$2.part" "$1/$2"
"""
_REMOTE_SPACE = r"""set -e
umask 077
mkdir -p "$1"
df -Pk "$1" | tail -n 1
"""
_REMOTE_DAYS = r"""cd "$1" 2>/dev/null || exit 0
for d in */[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]; do
  [ -d "$d" ] && du -sk "$d"
done
exit 0
"""
_REMOTE_KEPT = r"""cd "$1" 2>/dev/null || exit 0
for d in kept/*; do [ -d "$d" ] && du -sk "$d"; done
exit 0
"""
_REMOTE_NAMES = r"""cd "$1/$2" 2>/dev/null || exit 0
ls -1
"""
_REMOTE_REMOVE = r"""rm -rf -- "$1/$2"
"""
_REMOTE_CLEAN = r"""[ -d "$1" ] || exit 0
find "$1" -type f -name '.*.part' -mmin +60 -print -exec rm -f {} + 2>/dev/null | wc -l
"""
_REMOTE_CAT = r"""cat "$1/$2"
"""


class SshTarget:
    def __init__(
        self, host: str, root: str, *, port: int | None = None, options: list[str] | None = None
    ) -> None:
        self.host = host
        self.root = root.removeprefix("~/") or "."  # relative paths start in the home
        self.port = port
        self.options = list(options or [])
        self.label = f"ssh {host}:{self.root}"
        self.fingerprint = _fingerprint(f"ssh {host} {port} {self.root}")
        self._control = private_dir(CONTROL_DIR.expanduser())

    def _argv(self, script: str, *args: str) -> list[str]:
        remote = "sh -c " + shlex.quote(script) + " sh " + " ".join(shlex.quote(a) for a in args)
        port = ["-p", str(self.port)] if self.port else []
        return [
            "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4",
            "-o", "ControlMaster=auto", "-o", f"ControlPath={self._control}/%C",
            "-o", "ControlPersist=120", *port, *self.options, self.host, remote,
        ]  # fmt: skip

    def _run(self, script: str, *args: str, timeout: float = SSH_TIMEOUT_S) -> str:
        try:
            done = subprocess.run(
                self._argv(script, *args), capture_output=True, text=True, timeout=timeout,
                stdin=subprocess.DEVNULL,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ArchiveError(f"{self.label}: {exc}") from None
        if done.returncode != 0:
            raise ArchiveError(f"{self.label}: {done.stderr.strip()[-300:] or done.returncode}")
        return done.stdout

    def space(self) -> Space:
        line = self._run(_REMOTE_SPACE, self.root).strip().splitlines()
        fields = line[-1].split() if line else []
        if len(fields) < 4 or not fields[3].isdigit():
            raise ArchiveError(f"{self.label}: cannot read the free space ({line})")
        return Space(free_bytes=int(fields[3]) * 1024)

    def send(self, rel_dir: str, name: str, source: IO[bytes], pacer: Pacer | None) -> Sent:
        folder = f"{self.root}/{check_rel(rel_dir)}"
        check_rel(name)
        try:
            proc = subprocess.Popen(
                self._argv(_REMOTE_SEND, folder, name),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )  # fmt: skip
        except OSError as exc:
            raise ArchiveError(f"{self.label}: {exc}") from None
        assert proc.stdin is not None
        try:
            size, local = copy_stream(source, proc.stdin, pacer)
        except (OSError, ValueError) as exc:
            proc.kill()
            proc.wait()
            raise ArchiveError(f"{self.label}: the copy was cut off: {exc}") from None
        finally:
            with contextlib.suppress(OSError):
                proc.stdin.close()
            proc.stdin = None  # communicate() must not flush it again
        try:
            out, err = proc.communicate(timeout=SSH_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise ArchiveError(f"{self.label}: no answer after the copy") from None
        remote = out.decode("ascii", errors="replace").strip()
        if proc.returncode != 0 or remote != local:
            with contextlib.suppress(ArchiveError):
                self._run(_REMOTE_DROP, folder, name)
            why = err.decode("utf-8", errors="replace").strip()[-300:]
            detail = f": {why}" if why else ""
            raise ArchiveError(
                f"{self.label}: {rel_dir}/{name} did not arrive intact "
                f"(sha256 here {local[:12]}…, there {remote[:12] or '-'}…){detail}"
            )
        self._run(_REMOTE_COMMIT, folder, name)
        return Sent(f"{rel_dir}/{name}", size, local)

    def days(self) -> list[StoredDay]:
        return [d for d in _parse_du(self._run(_REMOTE_DAYS, self.root)) if d.camera != KEPT_DIR]

    def kept(self) -> list[StoredDay]:
        return [
            StoredDay(KEPT_DIR, day.day, day.bytes)
            for day in _parse_du(self._run(_REMOTE_KEPT, self.root))
        ]

    def names(self, rel_dir: str) -> list[str]:
        out = self._run(_REMOTE_NAMES, self.root, check_rel(rel_dir))
        return [line for line in out.splitlines() if line and not line.startswith(".")]

    def remove(self, rel: str) -> None:
        self._run(_REMOTE_REMOVE, self.root, check_rel(rel))

    def clean_parts(self) -> int:
        out = self._run(_REMOTE_CLEAN, self.root).strip()
        return int(out) if out.isdigit() else 0

    def open(self, rel: str) -> tuple[IO[bytes], Callable[[], None]]:
        proc = subprocess.Popen(
            self._argv(_REMOTE_CAT, self.root, check_rel(rel)),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )  # fmt: skip
        assert proc.stdout is not None

        def close() -> None:
            with contextlib.suppress(OSError):
                proc.stdout.close()  # type: ignore[union-attr]
            try:
                _out, err = proc.communicate(timeout=SSH_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise ArchiveError(f"{self.label}: reading {rel} hung") from None
            if proc.returncode != 0:
                raise ArchiveError(f"{self.label}: cannot read {rel}: {err.decode()[-200:]}")

        return proc.stdout, close


# --- a local folder ----------------------------------------------------------------------


class LocalTarget:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.label = f"folder {root}"
        self.fingerprint = _fingerprint(f"local {root}")

    def _folder(self, rel_dir: str) -> Path:
        return self.root / check_rel(rel_dir)

    def space(self) -> Space:
        try:
            private_dir(self.root)
            return Space(free_bytes=shutil.disk_usage(self.root).free)
        except OSError as exc:
            raise ArchiveError(f"{self.label}: {exc}") from None

    def send(self, rel_dir: str, name: str, source: IO[bytes], pacer: Pacer | None) -> Sent:
        folder = self._folder(rel_dir)
        check_rel(name)
        part = folder / f".{name}.part"
        try:
            private_dir(folder)
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as sink:
                size, local = copy_stream(source, sink, pacer)
                os.fsync(sink.fileno())
            there = hashlib.sha256()
            with part.open("rb") as again:
                while chunk := again.read(CHUNK):
                    there.update(chunk)
        except OSError as exc:
            part.unlink(missing_ok=True)
            raise ArchiveError(f"{self.label}: {exc}") from None
        if there.hexdigest() != local:
            part.unlink(missing_ok=True)
            raise ArchiveError(f"{self.label}: {rel_dir}/{name} did not land intact")
        part.replace(folder / name)
        return Sent(f"{rel_dir}/{name}", size, local)

    def _sizes(self, base: Path, pattern: str) -> list[StoredDay]:
        found = []
        for path in sorted(base.glob(pattern)):
            if path.is_dir():
                size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
                found.append(StoredDay(path.parent.name, path.name, size))
        return found

    def days(self) -> list[StoredDay]:
        return [
            day for day in self._sizes(self.root, "*/????-??-??")
            if day.camera != KEPT_DIR and DAY_RE.match(day.rel)
        ]  # fmt: skip

    def kept(self) -> list[StoredDay]:
        return self._sizes(self.root, f"{KEPT_DIR}/*")

    def names(self, rel_dir: str) -> list[str]:
        folder = self._folder(rel_dir)
        if not folder.is_dir():
            return []
        return sorted(p.name for p in folder.iterdir() if not p.name.startswith("."))

    def remove(self, rel: str) -> None:
        path = self.root / check_rel(rel)
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)

    def clean_parts(self) -> int:
        count = 0
        cutoff = time.time() - 3600
        for part in self.root.rglob(".*.part"):
            with contextlib.suppress(OSError):
                if part.is_file() and part.stat().st_mtime < cutoff:
                    part.unlink()
                    count += 1
        return count

    def open(self, rel: str) -> tuple[IO[bytes], Callable[[], None]]:
        handle = (self.root / check_rel(rel)).open("rb")
        return handle, handle.close
