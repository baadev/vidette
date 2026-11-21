"""One archive object: files → tar → age → a stream, without a copy on this disk.

    files ──(a thread writes a tar stream, hashing each file)──▶ age -r <recipient>
          ──▶ stdout: the ciphertext, read by whoever sends it

Nothing is written here: the clip is read once and leaves as ciphertext (an archive that
copied each clip to an encrypted file first would double the SSD writes it exists to
spare). Unencrypted (`encrypt: false`) the tar stream goes through a pipe as it is.

Restore runs the other way: ciphertext → age -d -i <key> → tar, extracted with the `data`
filter (no absolute paths, no `..`, no devices, no links out of the folder).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import subprocess
import tarfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from vidette.archive.target import CHUNK, ArchiveError

_TOOL_FOLDERS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")


def find_tool(name: str = "age") -> str:
    """A tool (age, age-keygen): a path, or a name looked up on PATH and in the usual
    places (a launchd job's PATH is short)."""
    if os.sep in name or name.startswith("~"):
        path = Path(name).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        raise ArchiveError(f"{path} is not an executable")
    found = shutil.which(name)
    if found:
        return found
    for folder in _TOOL_FOLDERS:
        path = Path(folder).expanduser() / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    raise ArchiveError(
        f"{name} is not installed (https://age-encryption.org): `brew install age`, "
        "`apt install age` or a release binary; or set archive.age to its path"
    )


def find_age(name: str = "age") -> str:
    return find_tool(name)


def find_keygen(age: str) -> str:
    """age-keygen next to the age binary, else on PATH."""
    beside = Path(age).with_name("age-keygen")
    if beside.is_file() and os.access(beside, os.X_OK):
        return str(beside)
    return find_tool("age-keygen")


@dataclass(frozen=True)
class Member:
    path: Path  # a file or a folder on this disk (a folder goes in whole)
    name: str  # its name in the archive (relative, '/' separated)


@dataclass
class Packed:
    """Filled while the stream is read: each file's SHA-256 and the bytes read."""

    hashes: dict[str, str] = field(default_factory=dict)
    plain_bytes: int = 0
    error: BaseException | None = None


class _HashingReader:
    def __init__(self, handle: IO[bytes], packed: Packed) -> None:
        self._handle = handle
        self._digest = hashlib.sha256()
        self._packed = packed

    def read(self, size: int = -1) -> bytes:
        data = self._handle.read(size)
        self._digest.update(data)
        self._packed.plain_bytes += len(data)
        return data

    def hexdigest(self) -> str:
        return self._digest.hexdigest()


def _files(members: list[Member]) -> Iterator[tuple[Path, str]]:
    for member in members:
        if member.path.is_symlink():
            continue
        if member.path.is_dir():
            for path in sorted(member.path.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    rel = path.relative_to(member.path).as_posix()
                    yield path, f"{member.name}/{rel}"
        elif member.path.is_file():
            yield member.path, member.name


def _write_tar(sink: IO[bytes], members: list[Member], packed: Packed) -> None:
    try:
        with tarfile.open(fileobj=sink, mode="w|", format=tarfile.PAX_FORMAT) as tar:
            for path, name in _files(members):
                try:
                    handle = path.open("rb")
                except FileNotFoundError:
                    continue  # pruned between the listing and now
                with handle:
                    st = os.fstat(handle.fileno())
                    info = tarfile.TarInfo(name)
                    info.size = st.st_size
                    info.mtime = int(st.st_mtime)
                    info.mode = 0o600
                    reader = _HashingReader(handle, packed)
                    tar.addfile(info, reader)  # type: ignore[arg-type,unused-ignore]
                    packed.hashes[name] = reader.hexdigest()
    except BaseException as exc:  # reported by the reader side
        packed.error = exc
    finally:
        with contextlib.suppress(OSError):
            sink.close()


@contextlib.contextmanager
def packed_stream(
    members: list[Member], *, age: str | None, recipient: str | None
) -> Iterator[tuple[IO[bytes], Packed]]:
    """The object's bytes as a readable stream (ciphertext when `age` and `recipient`).
    Raises ArchiveError on leaving when packing or encryption failed."""
    packed = Packed()
    proc: subprocess.Popen[bytes] | None = None
    if age is not None and recipient is not None:
        proc = subprocess.Popen(
            [age, "-r", recipient],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )  # fmt: skip
        assert proc.stdin is not None and proc.stdout is not None
        sink: IO[bytes] = proc.stdin
        source: IO[bytes] = proc.stdout
    else:
        read_fd, write_fd = os.pipe()
        sink = os.fdopen(write_fd, "wb")
        source = os.fdopen(read_fd, "rb")
    writer = threading.Thread(
        target=_write_tar, args=(sink, members, packed), name="archive-pack", daemon=True
    )
    writer.start()
    failed = False
    try:
        yield source, packed
    except BaseException:
        failed = True
        raise
    finally:
        if failed and proc is not None:
            proc.kill()
        with contextlib.suppress(OSError):
            while source.read(CHUNK):  # let the writer finish if the reader stopped early
                pass
        writer.join(timeout=60)
        with contextlib.suppress(OSError):
            source.close()
        err = b""
        if proc is not None:
            assert proc.stderr is not None
            err = proc.stderr.read()
            proc.wait()
        if not failed:
            if packed.error is not None:
                raise ArchiveError(f"packing failed: {packed.error}")
            if proc is not None and proc.returncode != 0:
                raise ArchiveError(f"age failed: {err.decode(errors='replace').strip()[-200:]}")


@dataclass
class Unpacked:
    hashes: dict[str, str]  # file name in the object → SHA-256 of its content
    cipher_sha256: str  # of the object as it was read (what was sent)
    bytes: int


def _pump(source: IO[bytes], sink: IO[bytes], digest: Any, count: list[int]) -> None:
    try:
        while chunk := source.read(CHUNK):
            digest.update(chunk)
            count[0] += len(chunk)
            sink.write(chunk)
    except (OSError, ValueError):
        pass  # the reader side reports what went wrong
    finally:
        with contextlib.suppress(OSError):
            sink.close()


def unpack(
    source: IO[bytes],
    dest: Path,
    *,
    age: str | None,
    identity: Path | None,
    extract: bool = True,
) -> Unpacked:
    """Decrypt (when `age`) and extract into `dest`, or with `extract=False` only hash
    each file (verification). Members are only regular files, kept inside `dest`."""
    digest = hashlib.sha256()
    count = [0]
    proc: subprocess.Popen[bytes] | None = None
    if age is not None:
        if identity is None:
            raise ArchiveError("reading an encrypted copy needs the private key "
                               "(archive.identity_file or --identity)")  # fmt: skip
        proc = subprocess.Popen(
            [age, "-d", "-i", str(identity.expanduser())],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )  # fmt: skip
        assert proc.stdin is not None and proc.stdout is not None
        pump = threading.Thread(target=_pump, args=(source, proc.stdin, digest, count),
                                name="archive-unpack", daemon=True)  # fmt: skip
        pump.start()
        stream: IO[bytes] = proc.stdout
    else:
        read_fd, write_fd = os.pipe()
        sink = os.fdopen(write_fd, "wb")
        stream = os.fdopen(read_fd, "rb")
        pump = threading.Thread(target=_pump, args=(source, sink, digest, count),
                                name="archive-unpack", daemon=True)  # fmt: skip
        pump.start()
    hashes: dict[str, str] = {}
    problem: str | None = None
    base = dest.resolve()
    try:
        with tarfile.open(fileobj=stream, mode="r|") as tar:
            for info in tar:
                if not info.isfile():
                    continue
                handle = tar.extractfile(info)
                if handle is None:
                    continue
                file_digest = hashlib.sha256()
                out: IO[bytes] | None = None
                if extract:
                    path = (base / info.name).resolve()
                    if not path.is_relative_to(base):
                        raise ArchiveError(f"refusing {info.name!r}: outside {dest}")
                    path.parent.mkdir(parents=True, exist_ok=True)
                    out = path.open("wb")
                try:
                    while chunk := handle.read(CHUNK):
                        file_digest.update(chunk)
                        if out is not None:
                            out.write(chunk)
                finally:
                    if out is not None:
                        out.close()
                hashes[info.name] = file_digest.hexdigest()
    except tarfile.TarError as exc:
        problem = f"not a readable archive object: {exc}"
    finally:
        with contextlib.suppress(OSError):
            while stream.read(CHUNK):
                pass
        pump.join(timeout=60)
        with contextlib.suppress(OSError):
            stream.close()
        err = b""
        if proc is not None:
            assert proc.stderr is not None
            err = proc.stderr.read()
            proc.wait()
    if proc is not None and proc.returncode != 0:
        raise ArchiveError(
            f"age could not decrypt it (wrong key?): {err.decode(errors='replace').strip()[-200:]}"
        )
    if problem is not None:
        raise ArchiveError(problem)
    return Unpacked(hashes=hashes, cipher_sha256=digest.hexdigest(), bytes=count[0])
