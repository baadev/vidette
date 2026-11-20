"""Anonymous identities: faces nobody enrolled, recognized when they come back.

ADR-0014, amended by ADR-0016 and ADR-0034. With `people.track_unknown`, a person the
check found who is not enrolled is offered to the store, shown as "stranger #12" once
they have an identity: a readable face is compared with the identities seen before and
joins the one it clearly matches; it starts a new one only when it is at least
`start_min_face_px` tall, big enough to be recognised when they come back. A face too
small or blurred to compare never starts or joins one: it is an "unclear" person of
that clip, never a numbered stranger (before ADR-0034 it started a *weak* identity;
those that remain, and weak ones a person makes by hand, are kept and merged by hand).
Nobody is named: a household member may give an identity a name, mark it suspicious or
familiar ("a neighbour, do not alert"), merge identities that are one person, move a
sighting to another identity, or promote an identity to a known person, and take any of
that back.

    <people.identities.dir>/          0700, never inside a git work tree
      identities.db                   0600, SQLite: identities, sightings, embeddings
      crops/<sighting>.jpg            0600: the best aligned face crop of each sighting

What is kept, and for how long:

- per sighting: when, which camera, which clip, how many faces and how big, how close
  the face came to someone enrolled, the best face crop and up to three embeddings (the
  best moments of the face, mutually different); embeddings of unclear faces are kept as
  *weak*: a hint for suggesting merges, never used to match;
- an identity nobody named or flagged, and everything it holds, is deleted
  `retention_days` (30) after it was last seen; named, suspicious, familiar and promoted
  identities stay until someone deletes them;
- deleting an identity or a sighting removes its embeddings and crops; SQLite runs with
  `secure_delete` and the write-ahead log is truncated after a delete, so the bytes are
  overwritten, not just unlinked.

Matching is conservative on purpose: two strangers merged into one identity make a
recurrence that never happened, while one person split in two only undercounts and is
fixed with a merge. A sighting joins an identity at `match` (0.5) or above and only when
no other identity is within `margin`; a face that close to two identities joins neither
and starts its own. A face closer than `near_known` to someone enrolled still gets an
identity, marked as probably that person: it never raises a level (vidette.people.
recurrence) until a household member says who it is.

Appearance is never used: no age, gender, skin or clothing attribute exists anywhere in
this module, only the face embedding the engine computes, time, camera and counts.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import sys
import time
from array import array
from collections import Counter, deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import get_args

from vidette.paths import git_work_tree, private_dir, too_open, write_private
from vidette.people.report import IdentityBrief, IdentityStatus
from vidette.people.store import NewFace, PeopleStore, StoreError
from vidette.people.vectors import Vector, cosine

logger = logging.getLogger(__name__)

DB_FILE = "identities.db"
CROPS_DIR = "crops"
STATUSES: tuple[str, ...] = get_args(IdentityStatus)
SETTABLE: frozenset[str] = frozenset({"unknown", "suspicious", "familiar"})  # known: promote
RECENT_S = 7 * 86400.0  # what a brief lists, for recurrence rules
MAX_RECENT = 50
DIVERSE = 0.92  # two faces of one sighting this alike are one reference
EXPIRE_EVERY_S = 3600.0

_V1 = """
CREATE TABLE IF NOT EXISTS identities (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,   -- AUTOINCREMENT: numbers never reused
    name        TEXT,
    status      TEXT NOT NULL DEFAULT 'unknown',
    person      TEXT,                                -- the enrolled person it was promoted to
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sightings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    identity    INTEGER NOT NULL REFERENCES identities(id) ON DELETE CASCADE,
    at          REAL NOT NULL,
    camera      TEXT NOT NULL,
    source      TEXT NOT NULL,
    source_id   TEXT NOT NULL,
    clip        TEXT,
    faces       INTEGER NOT NULL,
    face_px     INTEGER NOT NULL,
    crop        TEXT,                                -- file under crops/, or NULL
    UNIQUE (identity, source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_sightings_identity ON sightings(identity, at);
CREATE INDEX IF NOT EXISTS idx_sightings_source ON sightings(source, source_id);
CREATE TABLE IF NOT EXISTS refs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    identity    INTEGER NOT NULL REFERENCES identities(id) ON DELETE CASCADE,
    sighting    INTEGER NOT NULL REFERENCES sightings(id) ON DELETE CASCADE,
    embedding   BLOB NOT NULL,                       -- float32, little-endian
    face_px     INTEGER NOT NULL,
    best        INTEGER NOT NULL DEFAULT 0           -- the face the sighting's crop shows
);
CREATE INDEX IF NOT EXISTS idx_refs_identity ON refs(identity);
CREATE TABLE IF NOT EXISTS checked (                 -- clips the backfill has looked at
    source      TEXT NOT NULL,
    source_id   TEXT NOT NULL,
    at          REAL NOT NULL,
    PRIMARY KEY (source, source_id)
);
"""

_V2 = """
-- ADR-0016: weak references (unclear faces: suggestions only, never a match), how close a
-- sighting came to someone enrolled, sightings a person added by hand, a promotion that
-- can be taken back, and "ignored" renamed to what it means: familiar, do not alert.
ALTER TABLE refs ADD COLUMN weak INTEGER NOT NULL DEFAULT 0;
ALTER TABLE refs ADD COLUMN quality REAL NOT NULL DEFAULT 0;
ALTER TABLE sightings ADD COLUMN known_score REAL NOT NULL DEFAULT 0;
ALTER TABLE sightings ADD COLUMN manual INTEGER NOT NULL DEFAULT 0;
ALTER TABLE identities ADD COLUMN promoted_faces TEXT;
ALTER TABLE identities ADD COLUMN promoted_from TEXT;
UPDATE identities SET status = 'familiar' WHERE status = 'ignored';
"""

_V3 = """
-- ADR-0018: what the merge pass did, each merge with what it takes to undo it (the
-- identity it removed, as it was, and the sightings it moved), and sightings a person
-- said are two people (a split, an undone merge), which the pass never joins again.
CREATE TABLE IF NOT EXISTS merges (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run         TEXT NOT NULL,
    at          REAL NOT NULL,
    source      INTEGER NOT NULL,
    target      INTEGER NOT NULL,
    rule        TEXT NOT NULL,
    score       REAL NOT NULL,
    identity    TEXT NOT NULL,
    sightings   TEXT NOT NULL,
    undone_at   REAL
);
CREATE INDEX IF NOT EXISTS idx_merges_source ON merges(source);
CREATE INDEX IF NOT EXISTS idx_merges_run ON merges(run);
CREATE TABLE IF NOT EXISTS apart (
    a           INTEGER NOT NULL REFERENCES sightings(id) ON DELETE CASCADE,
    b           INTEGER NOT NULL REFERENCES sightings(id) ON DELETE CASCADE,
    PRIMARY KEY (a, b)
);
"""

MIGRATIONS = [_V1, _V2, _V3]  # append-only
SCHEMA_VERSION = len(MIGRATIONS)


class IdentityError(Exception):
    """The identity store cannot do what was asked; the message says what to do."""


@dataclass(frozen=True)
class IdentitySettings:
    match: float = 0.5  # a sighting joins an identity at this similarity or above
    margin: float = 0.06  # ...and only when no other identity is this close to it
    min_face_px: int = 40  # readable faces smaller than this are not compared at all
    start_min_face_px: int = 64  # ...and none smaller than this starts one (ADR-0034)
    near_known: float = 0.3  # this close to someone enrolled: probably them, never raises
    retention_days: int = 30  # unnamed, unflagged identities go this long after last seen
    refs_per_sighting: int = 3
    max_refs: int = 40  # per identity, best faces first, for matching


@dataclass(frozen=True)
class GroupFace:
    """One face of a person in a clip (from the face check)."""

    embedding: Vector
    face_px: int
    score: float = 1.0
    crop: bytes | None = None  # aligned JPEG
    quality: float = 0.0  # how good a picture of the person (engine.moment_score)


@dataclass(frozen=True)
class SightingContext:
    """Where and when: the incident the faces come from."""

    at: float
    camera: str
    source: str
    source_id: str
    clip: str | None = None


@dataclass(frozen=True)
class IdentityRow:
    id: int
    name: str | None
    status: str
    person: str | None
    created_at: float
    sightings: int
    days: int
    first_seen: float | None
    last_seen: float | None
    cameras: list[str]
    cover: int | None  # the sighting whose crop shows the best face
    weak: bool = False  # no face clear enough to match: joined only by hand
    near_known: bool = False  # some sighting came close to someone enrolled


@dataclass(frozen=True)
class SightingRow:
    id: int
    identity: int
    at: float
    camera: str
    source: str
    source_id: str
    clip: str | None
    faces: int
    face_px: int
    has_crop: bool
    known_score: float = 0.0
    manual: bool = False  # added by a person, not by matching
    weak: bool = False  # only unclear faces


@dataclass(frozen=True)
class Similar:
    id: int
    score: float
    weak: bool = False  # the score involves unclear faces: a hint only


@dataclass(frozen=True)
class MergeRow:
    """One merge the merge pass made (vidette.people.merge), as the audit keeps it."""

    id: int
    run: str
    at: float
    source: int  # the identity merged away; its number is never given to anyone else
    target: int  # the identity it went into
    rule: str  # "clear" or "same_moment"
    score: float
    sightings: int  # how many sightings it moved
    undone_at: float | None


@dataclass(frozen=True)
class MergeCandidate:
    """What the merge planner reads about one identity (embeddings, never crops)."""

    id: int
    status: str
    named: bool
    near_known: bool
    # (sighting id, at, camera, "source:source_id" of the clip or event)
    sightings: list[tuple[int, float, str, str]]
    clear: list[Vector]  # clear faces: what live matching compares
    every: list[Vector]  # clear and unclear faces


@dataclass(frozen=True)
class Duplicate:
    """Two identities that may be one person, for a person to decide."""

    a: int
    b: int
    score: float
    weak: bool


@dataclass
class Assignment:
    """What `assign` did, for logs and the backfill's summary."""

    brief: IdentityBrief | None
    # "joined", "new", "unreadable" (no face clear enough to compare), "too small" (none
    # big enough to compare), "too small to start" (matched nobody, none big enough to
    # start an identity: ADR-0034), "past retention"
    reason: str
    scores: list[tuple[int, float]] = field(default_factory=list)  # closest identities
    face_px: int = 0  # the sighting's largest face
    known_score: float = 0.0  # its best similarity to anyone enrolled


def _pack(vector: Vector) -> bytes:
    data = array("f", vector)
    if sys.byteorder != "little":  # pragma: no cover - big-endian only
        data.byteswap()
    return data.tobytes()


def _unpack(blob: bytes) -> Vector:
    data = array("f")
    data.frombytes(blob)
    if sys.byteorder != "little":  # pragma: no cover
        data.byteswap()
    return tuple(float(value) for value in data)


def clean_name(name: str | None) -> str | None:
    if name is None:
        return None
    name = " ".join(name.split())
    if not name:
        return None
    if len(name) > 40 or not name.isprintable():
        raise IdentityError("a name is 1 to 40 printable characters")
    return name


def _best_pairs(
    vectors: dict[int, list[Vector]],
) -> dict[tuple[int, int], float]:  # pragma: no cover - numpy path, exercised when present
    """Best cosine between any face of identity a and any of b, every pair, with numpy."""
    import numpy as np

    ids = [i for i, refs in vectors.items() if refs]
    owner = [i for i in ids for _ in vectors[i]]
    matrix = np.array([v for i in ids for v in vectors[i]], dtype=np.float32)
    sims = matrix @ matrix.T
    best: dict[tuple[int, int], float] = {}
    for x, a in enumerate(owner):
        for y in range(x + 1, len(owner)):
            b = owner[y]
            if a == b:
                continue
            key = (a, b) if a < b else (b, a)
            value = float(sims[x, y])
            if value > best.get(key, -2.0):
                best[key] = value
    return best


class IdentityStore:
    """One identities folder. Every call opens its own connection, so the server's worker
    thread, its API and a command-line backfill can all use it; SQLite serialises the
    writes."""

    def __init__(
        self,
        root: Path,
        settings: IdentitySettings | None = None,
        *,
        clock: Callable[[], float] = time.time,
        allow_inside_git: bool = False,
    ) -> None:
        self.root = root.expanduser().resolve()
        self.settings = settings or IdentitySettings()
        self._clock = clock
        self._last_expire = 0.0
        self.counts: Counter[str] = Counter()  # what `assign` did, by reason
        self.recent: deque[Assignment] = deque(maxlen=50)  # the last few, for the CLI
        repo = git_work_tree(self.root)
        if repo is not None and not allow_inside_git:
            raise IdentityError(
                f"{self.root} is inside the git work tree {repo}; face embeddings and crops "
                "are biometric data and must never be committed. Choose a folder outside any "
                "repository (people.identities.dir, default ~/vidette-data/identities)"
            )

    # --- files -----------------------------------------------------------------------

    @property
    def db_path(self) -> Path:
        return self.root / DB_FILE

    @property
    def crops_dir(self) -> Path:
        return self.root / CROPS_DIR

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        private_dir(self.root)
        if not self.db_path.exists():
            fd = os.open(self.db_path, os.O_WRONLY | os.O_CREAT, 0o600)
            os.close(fd)
        conn = sqlite3.connect(self.db_path, timeout=15.0, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA secure_delete=ON")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version < SCHEMA_VERSION:
                conn.execute("BEGIN IMMEDIATE")
                version = int(conn.execute("PRAGMA user_version").fetchone()[0])
                for step in range(version, SCHEMA_VERSION):
                    for statement in MIGRATIONS[step].split(";"):
                        if statement.strip():
                            conn.execute(statement)
                    conn.execute(f"PRAGMA user_version={step + 1}")
                conn.execute("COMMIT")
            for suffix in ("-wal", "-shm"):
                side = self.db_path.with_name(DB_FILE + suffix)
                if side.exists() and too_open(side):
                    side.chmod(0o600)
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def _crop_file(self, name: str | None) -> Path | None:
        if not name:
            return None
        path = (self.crops_dir / name).resolve()
        if not path.is_relative_to(self.crops_dir.resolve()) or not path.is_file():
            return None
        return path

    def _remove_crops(self, names: list[str]) -> None:
        for name in names:
            path = self._crop_file(name)
            if path is not None:
                path.unlink(missing_ok=True)

    def permission_warnings(self) -> list[str]:
        if not self.root.is_dir():
            return []
        loose = [p for p in [self.root, *self.root.rglob("*")] if too_open(p)]
        if not loose:
            return []
        return [
            f"{len(loose)} item(s) under {self.root} are readable by other users (e.g. "
            f"{loose[0]}); run: chmod -R go-rwx {self.root}"
        ]

    # --- matching ----------------------------------------------------------------------

    def _references(
        self, conn: sqlite3.Connection, *, weak: bool = False
    ) -> dict[int, list[Vector]]:
        """Each identity that can still be matched (not promoted), its best faces; with
        `weak`, unclear faces too (for suggestions, never for matching)."""
        rows = conn.execute(
            "SELECT r.identity, r.embedding FROM refs r JOIN identities i ON i.id = r.identity"
            " WHERE i.status != 'known' AND (r.weak = 0 OR ?)"
            " ORDER BY r.identity, r.weak, r.quality DESC, r.face_px DESC, r.id DESC",
            (int(weak),),
        ).fetchall()
        refs: dict[int, list[Vector]] = {}
        for row in rows:
            kept = refs.setdefault(int(row["identity"]), [])
            if len(kept) < self.settings.max_refs:
                kept.append(_unpack(row["embedding"]))
        return refs

    @staticmethod
    def _score(probes: list[Vector], refs: list[Vector]) -> float:
        return max((cosine(p, r) for p in probes for r in refs), default=-1.0)

    def _probes(self, faces: list[GroupFace], *, floor: int) -> list[GroupFace]:
        """The best faces of the sighting (by quality, then size), skipping near-copies."""
        chosen: list[GroupFace] = []
        for face in sorted(faces, key=lambda f: (-f.quality, -f.face_px, -f.score)):
            if face.face_px < floor:
                continue
            if any(cosine(face.embedding, c.embedding) >= DIVERSE for c in chosen):
                continue
            chosen.append(face)
            if len(chosen) >= self.settings.refs_per_sighting:
                break
        return chosen

    def assign(
        self,
        faces: list[GroupFace],
        context: SightingContext,
        *,
        known_score: float = 0.0,
        weak: bool = False,
    ) -> Assignment:
        """Add one sighting of an unknown person: to the identity it clearly matches, or
        to a new one when a face is big enough to start one (`start_min_face_px`).
        `known_score`: the face's best similarity to anyone enrolled. `weak` faces (too
        small or blurred to compare) never start or join one (ADR-0034)."""
        result = self._assign(faces, context, known_score, weak)
        result.face_px = max((f.face_px for f in faces), default=0)
        result.known_score = round(known_score, 3)
        self.counts[result.reason] += 1
        self.recent.append(result)
        return result

    def _assign(
        self, faces: list[GroupFace], context: SightingContext, known_score: float, weak: bool
    ) -> Assignment:
        if weak:
            return Assignment(None, "unreadable")
        probes = self._probes(faces, floor=self.settings.min_face_px)
        if not probes:
            return Assignment(None, "too small")
        if context.at < self._clock() - self.settings.retention_days * 86400.0:
            return Assignment(None, "past retention")  # a backfill of old clips
        self.expire_now_and_then()
        vectors = [p.embedding for p in probes]
        big_enough = max(p.face_px for p in probes) >= self.settings.start_min_face_px
        with self._write() as conn:
            references = self._references(conn)
            scored = sorted(
                ((i, self._score(vectors, refs)) for i, refs in references.items()),
                key=lambda item: -item[1],
            )
            top = [(i, round(score, 3)) for i, score in scored[:3]]
            clear = scored and scored[0][1] >= self.settings.match
            tied = len(scored) > 1 and scored[0][1] - scored[1][1] < self.settings.margin
            if clear and not tied:
                identity, new = scored[0][0], False
            elif not big_enough:
                return Assignment(None, "too small to start", top)
            else:
                identity, new = self._new_identity(conn), True
            sighting = self._add_sighting(
                conn, identity, probes, faces, context, known_score=known_score
            )
            brief = self._brief(conn, identity, context.at, new=new, sighting=sighting)
        return Assignment(brief, "new" if new else "joined", top)

    def _new_identity(
        self,
        conn: sqlite3.Connection,
        *,
        name: str | None = None,
        status: str = "unknown",
    ) -> int:
        now = self._clock()
        cursor = conn.execute(
            "INSERT INTO identities (name, status, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (name, status, now, now),
        )
        assert cursor.lastrowid is not None
        return int(cursor.lastrowid)

    def _add_sighting(
        self,
        conn: sqlite3.Connection,
        identity: int,
        probes: list[GroupFace],
        faces: list[GroupFace],
        context: SightingContext,
        *,
        known_score: float = 0.0,
        weak: bool = False,
        manual: bool = False,
    ) -> int:
        best = probes[0]
        row = conn.execute(
            "SELECT id, crop, face_px FROM sightings"
            " WHERE identity = ? AND source = ? AND source_id = ?",
            (identity, context.source, context.source_id),
        ).fetchone()
        if row is not None and int(row["face_px"]) > best.face_px:
            # the same clip again with a smaller face (a second group of one person, or a
            # poorer check): the sighting keeps what it has
            conn.execute(
                "UPDATE sightings SET faces = MAX(faces, ?) WHERE id = ?", (len(faces), row["id"])
            )
            return int(row["id"])
        if row is not None:  # the same clip checked again: replace what it gave
            sighting = int(row["id"])
            conn.execute("DELETE FROM refs WHERE sighting = ?", (sighting,))
            conn.execute(
                "UPDATE sightings SET at = ?, camera = ?, clip = ?, faces = ?, face_px = ?,"
                " known_score = ? WHERE id = ?",
                (context.at, context.camera, context.clip, len(faces), best.face_px,
                 round(known_score, 3), sighting),
            )  # fmt: skip
            old_crop = row["crop"]
        else:
            cursor = conn.execute(
                "INSERT INTO sightings (identity, at, camera, source, source_id, clip, faces,"
                " face_px, known_score, manual) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (identity, context.at, context.camera, context.source, context.source_id,
                 context.clip, len(faces), best.face_px, round(known_score, 3), int(manual)),
            )  # fmt: skip
            assert cursor.lastrowid is not None
            sighting = int(cursor.lastrowid)
            old_crop = None
        for index, probe in enumerate(probes):
            conn.execute(
                "INSERT INTO refs (identity, sighting, embedding, face_px, best, weak, quality)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (identity, sighting, _pack(probe.embedding), probe.face_px, int(index == 0),
                 int(weak), round(probe.quality, 4)),
            )  # fmt: skip
        crop = None
        if best.crop is not None:
            crop = f"{sighting}.jpg"
            write_private(self.crops_dir / crop, best.crop)
        elif old_crop:
            self._remove_crops([old_crop])
        conn.execute("UPDATE sightings SET crop = ? WHERE id = ?", (crop, sighting))
        conn.execute("UPDATE identities SET updated_at = ? WHERE id = ?", (self._clock(), identity))
        return sighting

    def _brief(
        self,
        conn: sqlite3.Connection,
        identity: int,
        at: float,
        *,
        new: bool = False,
        sighting: int | None = None,
    ) -> IdentityBrief:
        row = conn.execute("SELECT * FROM identities WHERE id = ?", (identity,)).fetchone()
        if row is None:
            raise IdentityError(f"there is no identity #{identity}")
        counts = conn.execute(
            "SELECT COUNT(*) AS n, MIN(at) AS first, MAX(known_score) AS near,"
            " COUNT(DISTINCT date(at, 'unixepoch', 'localtime')) AS days"
            " FROM sightings WHERE identity = ? AND at <= ?",
            (identity, at),
        ).fetchone()
        recent = conn.execute(
            "SELECT at, camera FROM sightings WHERE identity = ? AND at <= ? AND at >= ?"
            " ORDER BY at DESC LIMIT ?",
            (identity, at, at - RECENT_S, MAX_RECENT),
        ).fetchall()
        strong = conn.execute(
            "SELECT 1 FROM refs WHERE identity = ? AND weak = 0 LIMIT 1", (identity,)
        ).fetchone()
        return IdentityBrief(
            id=identity,
            name=row["name"],
            status=row["status"],
            new=new,
            at=at,
            sightings=max(1, int(counts["n"])),
            days=max(1, int(counts["days"])),
            first_seen=float(counts["first"] if counts["first"] is not None else at),
            recent=[(float(r["at"]), str(r["camera"])) for r in recent],
            sighting=sighting,
            weak=strong is None,
            near_known=float(counts["near"] or 0.0) >= self.settings.near_known,
        )

    def brief(
        self, identity: int, at: float | None = None, *, sighting: int | None = None
    ) -> IdentityBrief:
        with self._connect() as conn:
            when = self._clock() if at is None else at
            return self._brief(conn, identity, when, sighting=sighting)

    # --- reading -------------------------------------------------------------------------

    def _row(self, conn: sqlite3.Connection, row: sqlite3.Row) -> IdentityRow:
        identity = int(row["id"])
        counts = conn.execute(
            "SELECT COUNT(*) AS n, MIN(at) AS first, MAX(at) AS last, MAX(known_score) AS near,"
            " COUNT(DISTINCT date(at, 'unixepoch', 'localtime')) AS days"
            " FROM sightings WHERE identity = ?",
            (identity,),
        ).fetchone()
        cameras = [
            str(r["camera"])
            for r in conn.execute(
                "SELECT camera, COUNT(*) AS n FROM sightings WHERE identity = ?"
                " GROUP BY camera ORDER BY n DESC, camera",
                (identity,),
            )
        ]
        cover = conn.execute(
            "SELECT s.id FROM sightings s LEFT JOIN refs r ON r.sighting = s.id AND r.best = 1"
            " WHERE s.identity = ? AND s.crop IS NOT NULL"
            " ORDER BY COALESCE(r.weak, 1), COALESCE(r.quality, 0) DESC, s.face_px DESC,"
            " s.at DESC LIMIT 1",
            (identity,),
        ).fetchone()
        strong = conn.execute(
            "SELECT 1 FROM refs WHERE identity = ? AND weak = 0 LIMIT 1", (identity,)
        ).fetchone()
        return IdentityRow(
            id=identity,
            name=row["name"],
            status=str(row["status"]),
            person=row["person"],
            created_at=float(row["created_at"]),
            sightings=int(counts["n"]),
            days=int(counts["days"]),
            first_seen=counts["first"],
            last_seen=counts["last"],
            cameras=cameras,
            cover=None if cover is None else int(cover["id"]),
            weak=strong is None,
            near_known=float(counts["near"] or 0.0) >= self.settings.near_known,
        )

    def entries(self, *, status: str | None = None) -> list[IdentityRow]:
        """Every identity, most recently seen first (retention applied first, hourly)."""
        if not self.db_path.exists():
            return []
        self.expire_now_and_then()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT i.* FROM identities i LEFT JOIN sightings s ON s.identity = i.id"
                " GROUP BY i.id ORDER BY MAX(s.at) DESC NULLS LAST, i.id DESC"
            ).fetchall()
            out = [self._row(conn, row) for row in rows]
        return [row for row in out if status is None or row.status == status]

    def get(self, identity: int) -> IdentityRow | None:
        if not self.db_path.exists():
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM identities WHERE id = ?", (identity,)).fetchone()
            return None if row is None else self._row(conn, row)

    def require(self, identity: int) -> IdentityRow:
        row = self.get(identity)
        if row is None:
            raise IdentityError(f"there is no identity #{identity} (deleted or merged?)")
        return row

    @staticmethod
    def _sighting_row(r: sqlite3.Row) -> SightingRow:
        return SightingRow(
            id=int(r["id"]),
            identity=int(r["identity"]),
            at=float(r["at"]),
            camera=str(r["camera"]),
            source=str(r["source"]),
            source_id=str(r["source_id"]),
            clip=r["clip"],
            faces=int(r["faces"]),
            face_px=int(r["face_px"]),
            has_crop=r["crop"] is not None,
            known_score=float(r["known_score"]),
            manual=bool(r["manual"]),
            weak=not bool(r["strong"]),
        )

    _SIGHTINGS = (
        "SELECT s.*, EXISTS (SELECT 1 FROM refs r WHERE r.sighting = s.id AND r.weak = 0)"
        " AS strong FROM sightings s"
    )

    def sightings(self, identity: int) -> list[SightingRow]:
        """Newest first."""
        with self._connect() as conn:
            rows = conn.execute(
                f"{self._SIGHTINGS} WHERE s.identity = ? ORDER BY s.at DESC, s.id DESC",
                (identity,),
            ).fetchall()
        return [self._sighting_row(r) for r in rows]

    def sighting(self, sighting: int) -> SightingRow | None:
        if not self.db_path.exists():
            return None
        with self._connect() as conn:
            row = conn.execute(f"{self._SIGHTINGS} WHERE s.id = ?", (sighting,)).fetchone()
        return None if row is None else self._sighting_row(row)

    def sighting_for(self, source: str, source_id: str) -> list[SightingRow]:
        """The sightings one clip or event gave (any identity)."""
        if not self.db_path.exists():
            return []
        with self._connect() as conn:
            rows = conn.execute(
                f"{self._SIGHTINGS} WHERE s.source = ? AND s.source_id = ?", (source, source_id)
            ).fetchall()
        return [self._sighting_row(r) for r in rows]

    def same_face(self, source: str, source_id: str, embedding: Vector, floor: float) -> int | None:
        """The sighting this clip already gave for this face (an event checked before
        it was tracked, then backfilled): the one whose faces are closest, at `floor` or
        above."""
        if not self.db_path.exists():
            return None
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT r.sighting, r.embedding FROM refs r JOIN sightings s ON s.id = r.sighting"
                " WHERE s.source = ? AND s.source_id = ?",
                (source, source_id),
            ).fetchall()
        best: tuple[float, int] | None = None
        for row in rows:
            score = cosine(embedding, _unpack(row["embedding"]))
            if score >= floor and (best is None or score > best[0]):
                best = (score, int(row["sighting"]))
        return None if best is None else best[1]

    def sighting_crop(self, sighting: int) -> Path | None:
        with self._connect() as conn:
            row = conn.execute("SELECT crop FROM sightings WHERE id = ?", (sighting,)).fetchone()
        return None if row is None else self._crop_file(row["crop"])

    def similar(self, identity: int, *, floor: float = 0.3, limit: int = 5) -> list[Similar]:
        """Other identities whose faces are this close: candidates for a merge. Unclear
        faces count too, flagged `weak`: a hint for a person, never a match."""
        with self._connect() as conn:
            strong = self._references(conn)
            every = self._references(conn, weak=True)
        own = every.get(identity, [])
        own_strong = strong.get(identity, [])
        if not own:
            return []
        scored: list[Similar] = []
        for other, vectors in every.items():
            if other == identity:
                continue
            score = self._score(own, vectors)
            sure = self._score(own_strong, strong.get(other, [])) if own_strong else -1.0
            if score >= floor:
                scored.append(Similar(other, round(score, 3), weak=sure < score - 1e-6))
        return sorted(scored, key=lambda s: -s.score)[:limit]

    def duplicates(self, *, floor: float = 0.35, limit: int = 30) -> list[Duplicate]:
        """Pairs of identities that may be one person, most alike first: what the list
        offers to merge. Promoted identities are left out."""
        if not self.db_path.exists():
            return []
        with self._connect() as conn:
            strong = self._references(conn)
            every = self._references(conn, weak=True)
        try:
            pairs = _best_pairs(every)
        except ImportError:  # no numpy: the plain loop, fine for a few hundred identities
            pairs = {}
            ids = sorted(every)
            for x, a in enumerate(ids):
                for b in ids[x + 1 :]:
                    pairs[(a, b)] = self._score(every[a], every[b])
        found = []
        for (a, b), score in pairs.items():
            if score < floor:
                continue
            sure = self._score(strong.get(a, []), strong.get(b, [])) if a in strong else -1.0
            found.append(Duplicate(a, b, round(score, 3), weak=sure < score - 1e-6))
        return sorted(found, key=lambda d: (d.weak, -d.score))[:limit]  # clear faces first

    def was_checked(self, source: str, source_id: str) -> bool:
        if not self.db_path.exists():
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM checked WHERE source = ? AND source_id = ?", (source, source_id)
            ).fetchone()
        return row is not None

    def mark_checked(self, source: str, source_id: str) -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO checked (source, source_id, at) VALUES (?, ?, ?)",
                (source, source_id, self._clock()),
            )

    def stats(self) -> dict[str, int]:
        if not self.db_path.exists():
            return {"identities": 0, "sightings": 0, "references": 0, "weak": 0}
        with self._connect() as conn:
            weak = conn.execute(
                "SELECT COUNT(*) FROM identities i WHERE NOT EXISTS"
                " (SELECT 1 FROM refs r WHERE r.identity = i.id AND r.weak = 0)"
            ).fetchone()[0]
            return {
                "identities": int(conn.execute("SELECT COUNT(*) FROM identities").fetchone()[0]),
                "sightings": int(conn.execute("SELECT COUNT(*) FROM sightings").fetchone()[0]),
                "references": int(conn.execute("SELECT COUNT(*) FROM refs").fetchone()[0]),
                "weak": int(weak),
            }

    # --- changes -------------------------------------------------------------------------

    def rename(self, identity: int, name: str | None) -> IdentityRow:
        cleaned = clean_name(name)
        with self._write() as conn:
            self._exists(conn, identity)
            conn.execute(
                "UPDATE identities SET name = ?, updated_at = ? WHERE id = ?",
                (cleaned, self._clock(), identity),
            )
        return self.require(identity)

    def set_status(self, identity: int, status: str) -> IdentityRow:
        if status not in SETTABLE:
            raise IdentityError(
                f"status is one of {', '.join(sorted(SETTABLE))}; 'known' comes from promoting "
                "the identity to an enrolled person"
            )
        with self._write() as conn:
            row = self._exists(conn, identity)
            if row["status"] == "known":
                raise IdentityError(
                    f"#{identity} is a known person now; take that back first (demote)"
                )
            conn.execute(
                "UPDATE identities SET status = ?, updated_at = ? WHERE id = ?",
                (status, self._clock(), identity),
            )
        return self.require(identity)

    @staticmethod
    def _exists(conn: sqlite3.Connection, identity: int) -> sqlite3.Row:
        row: sqlite3.Row | None = conn.execute(
            "SELECT * FROM identities WHERE id = ?", (identity,)
        ).fetchone()
        if row is None:
            raise IdentityError(f"there is no identity #{identity} (deleted or merged?)")
        return row

    def merge(self, source: int, into: int) -> IdentityRow:
        """Move every sighting of `source` to `into` and delete `source`. A name or a
        status `into` lacks is taken from `source`; the same clip in both is kept once."""
        if source == into:
            raise IdentityError("an identity cannot be merged into itself")
        with self._write() as conn:
            moving = self._exists(conn, source)
            target = self._exists(conn, into)
            both_known = moving["status"] == "known" and target["status"] == "known"
            if both_known and moving["person"] != target["person"]:
                raise IdentityError("both are known as different people; demote one first")
            duplicates = conn.execute(
                "SELECT s.id, s.crop FROM sightings s JOIN sightings t ON t.identity = ?"
                " AND t.source = s.source AND t.source_id = s.source_id WHERE s.identity = ?",
                (into, source),
            ).fetchall()
            for row in duplicates:
                conn.execute("DELETE FROM sightings WHERE id = ?", (row["id"],))
            conn.execute("UPDATE sightings SET identity = ? WHERE identity = ?", (into, source))
            conn.execute("UPDATE refs SET identity = ? WHERE identity = ?", (into, source))
            name = target["name"] or moving["name"]
            status, person = target["status"], target["person"]
            if status == "unknown" and moving["status"] != "unknown":
                status, person = moving["status"], moving["person"]
            conn.execute(
                "UPDATE identities SET name = ?, status = ?, person = ?, updated_at = ?"
                " WHERE id = ?",
                (name, status, person, self._clock(), into),
            )
            conn.execute("DELETE FROM identities WHERE id = ?", (source,))
        self._remove_crops([str(r["crop"]) for r in duplicates if r["crop"]])
        self._checkpoint()
        return self.require(into)

    def merge_many(self, identities: list[int], into: int) -> IdentityRow:
        """Merge every one of `identities` into `into` (the list's bulk merge)."""
        row = self.require(into)
        for identity in identities:
            if identity != into:
                row = self.merge(identity, into)
        return row

    def split(self, identity: int, sightings: list[int]) -> IdentityRow:
        """Move these sightings (with their faces) to a new identity."""
        wanted = sorted(set(sightings))
        if not wanted:
            raise IdentityError("choose the sightings that are someone else")
        with self._write() as conn:
            self._exists(conn, identity)
            marks = ",".join("?" * len(wanted))
            found = [
                int(r["id"])
                for r in conn.execute(
                    f"SELECT id FROM sightings WHERE identity = ? AND id IN ({marks})",
                    (identity, *wanted),
                )
            ]
            if len(found) != len(wanted):
                raise IdentityError(f"identity #{identity} does not have all those sightings")
            total = conn.execute(
                "SELECT COUNT(*) FROM sightings WHERE identity = ?", (identity,)
            ).fetchone()[0]
            if len(found) == total:
                raise IdentityError("that is every sighting; nothing would be left to split from")
            staying = [
                int(r["id"])
                for r in conn.execute(
                    f"SELECT id FROM sightings WHERE identity = ? AND id NOT IN ({marks})",
                    (identity, *found),
                )
            ]
            new = self._new_identity(conn)
            conn.execute(f"UPDATE sightings SET identity = ? WHERE id IN ({marks})", (new, *found))
            conn.execute(f"UPDATE refs SET identity = ? WHERE sighting IN ({marks})", (new, *found))
            self._keep_apart(conn, found, staying)  # a person said so: never merged back
        return self.require(new)

    # --- the merge pass's merges (ADR-0018): audited, reversible ---------------------------

    @staticmethod
    def _keep_apart(conn: sqlite3.Connection, these: list[int], those: list[int]) -> None:
        conn.executemany(
            "INSERT OR IGNORE INTO apart (a, b) VALUES (?, ?)",
            [(min(x, y), max(x, y)) for x in these for y in those if x != y],
        )

    def candidates(self) -> list[MergeCandidate]:
        """Every identity the merge pass may consider (not promoted to a known person),
        with its sightings and face embeddings."""
        if not self.db_path.exists():
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT i.id, i.status, i.name, COALESCE(MAX(s.known_score), 0) AS near"
                " FROM identities i LEFT JOIN sightings s ON s.identity = i.id"
                " WHERE i.status != 'known' GROUP BY i.id ORDER BY i.id"
            ).fetchall()
            sightings: dict[int, list[tuple[int, float, str, str]]] = {}
            for r in conn.execute(
                "SELECT id, identity, at, camera, source, source_id FROM sightings ORDER BY at"
            ):
                sightings.setdefault(int(r["identity"]), []).append(
                    (int(r["id"]), float(r["at"]), str(r["camera"]),
                     f"{r['source']}:{r['source_id']}")
                )  # fmt: skip
            clear: dict[int, list[Vector]] = {}
            every: dict[int, list[Vector]] = {}
            for r in conn.execute("SELECT identity, embedding, weak FROM refs ORDER BY id"):
                vector = _unpack(r["embedding"])
                every.setdefault(int(r["identity"]), []).append(vector)
                if not r["weak"]:
                    clear.setdefault(int(r["identity"]), []).append(vector)
        return [
            MergeCandidate(
                id=int(r["id"]),
                status=str(r["status"]),
                named=r["name"] is not None,
                near_known=float(r["near"]) >= self.settings.near_known,
                sightings=sightings.get(int(r["id"]), []),
                clear=clear.get(int(r["id"]), []),
                every=every.get(int(r["id"]), []),
            )
            for r in rows
        ]

    def apart_pairs(self) -> set[tuple[int, int]]:
        """Sighting pairs (smaller id first) that a person said are different people."""
        if not self.db_path.exists():
            return set()
        with self._connect() as conn:
            return {(int(r[0]), int(r[1])) for r in conn.execute("SELECT a, b FROM apart")}

    def auto_merge(self, source: int, target: int, *, rule: str, score: float, run: str) -> int:
        """The merge pass's merge: every sighting of `source` moves to `target` and
        `source` is removed, with an audit row that `unmerge` undoes exactly. Refused for
        anything a person decided: `source` must be unnamed and unmarked, `target` not a
        known person, the two must share no clip and hold no sightings a person kept
        apart. `target` keeps its own name and status. Returns the merge's id."""
        if source == target:
            raise IdentityError("an identity cannot be merged into itself")
        with self._write() as conn:
            moving = self._exists(conn, source)
            into = self._exists(conn, target)
            if moving["status"] != "unknown" or moving["name"] is not None:
                raise IdentityError(f"#{source} was named or marked by a person; never moved")
            if into["status"] == "known":
                raise IdentityError(f"#{target} is a known person; the merge pass never adds to it")
            shared = conn.execute(
                "SELECT 1 FROM sightings s JOIN sightings t ON t.source = s.source"
                " AND t.source_id = s.source_id WHERE s.identity = ? AND t.identity = ? LIMIT 1",
                (source, target),
            ).fetchone()
            if shared is not None:
                raise IdentityError(f"#{source} and #{target} were seen in one clip: two people")
            apart = conn.execute(
                "SELECT 1 FROM apart p JOIN sightings s ON s.id IN (p.a, p.b)"
                " JOIN sightings t ON t.id IN (p.a, p.b) AND t.id != s.id"
                " WHERE s.identity = ? AND t.identity = ? LIMIT 1",
                (source, target),
            ).fetchone()
            if apart is not None:
                raise IdentityError(f"a person kept #{source} and #{target} apart")
            moved = [
                int(r["id"])
                for r in conn.execute("SELECT id FROM sightings WHERE identity = ?", (source,))
            ]
            kept = {key: moving[key] for key in moving.keys()}  # noqa: SIM118 - sqlite3.Row
            conn.execute("UPDATE sightings SET identity = ? WHERE identity = ?", (target, source))
            conn.execute("UPDATE refs SET identity = ? WHERE identity = ?", (target, source))
            conn.execute(
                "UPDATE identities SET updated_at = ? WHERE id = ?", (self._clock(), target)
            )
            conn.execute("DELETE FROM identities WHERE id = ?", (source,))
            cursor = conn.execute(
                "INSERT INTO merges (run, at, source, target, rule, score, identity, sightings)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (run, self._clock(), source, target, rule, round(score, 4), json.dumps(kept),
                 json.dumps(moved)),
            )  # fmt: skip
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)

    def unmerge(self, merge: int) -> tuple[int, int]:
        """Undo one merge of the merge pass: the identity comes back with its number, name
        and status, with the sightings the merge moved that are still where merges put
        them (one a person moved since stays where they put it). Those sightings and the
        rest of the identity are then kept apart, so the pass does not merge them again.
        Returns (identity, sightings moved back)."""
        with self._write() as conn:
            row = conn.execute("SELECT * FROM merges WHERE id = ?", (merge,)).fetchone()
            if row is None:
                raise IdentityError(f"there is no merge {merge}")
            if row["undone_at"] is not None:
                raise IdentityError(f"merge {merge} was undone already")
            source = int(row["source"])
            if conn.execute("SELECT 1 FROM identities WHERE id = ?", (source,)).fetchone():
                raise IdentityError(f"#{source} exists again; nothing to restore")
            where = self._merged_into(conn, int(row["target"]))
            wanted = [int(s) for s in json.loads(row["sightings"])]
            marks = ",".join("?" * len(where))
            back = [
                int(r["id"])
                for r in conn.execute(
                    f"SELECT id FROM sightings WHERE identity IN ({marks})", tuple(where)
                )
                if int(r["id"]) in set(wanted)
            ]
            kept = json.loads(row["identity"])
            conn.execute(
                "INSERT INTO identities (id, name, status, person, created_at, updated_at,"
                " promoted_faces, promoted_from) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (source, kept.get("name"), kept.get("status") or "unknown", kept.get("person"),
                 float(kept.get("created_at") or self._clock()), self._clock(),
                 kept.get("promoted_faces"), kept.get("promoted_from")),
            )  # fmt: skip
            if back:
                ids = ",".join("?" * len(back))
                holders = {
                    int(r["identity"])
                    for r in conn.execute(
                        f"SELECT DISTINCT identity FROM sightings WHERE id IN ({ids})", tuple(back)
                    )
                }
                conn.execute(f"UPDATE sightings SET identity = ? WHERE id IN ({ids})",
                             (source, *back))  # fmt: skip
                conn.execute(f"UPDATE refs SET identity = ? WHERE sighting IN ({ids})",
                             (source, *back))  # fmt: skip
                others = [
                    int(r["id"])
                    for r in conn.execute(
                        "SELECT id FROM sightings WHERE identity IN"
                        f" ({','.join('?' * len(holders))})",
                        tuple(holders),
                    )
                ]
                self._keep_apart(conn, back, others)  # taken back: never merged again
            conn.execute("UPDATE merges SET undone_at = ? WHERE id = ?", (self._clock(), merge))
        return source, len(back)

    def _merged_into(self, conn: sqlite3.Connection, identity: int) -> list[int]:
        """`identity` and every identity later merges carried its sightings to."""
        chain = [identity]
        current = identity
        for _ in range(1000):
            row = conn.execute(
                "SELECT target FROM merges WHERE source = ? AND undone_at IS NULL"
                " ORDER BY id DESC LIMIT 1",
                (current,),
            ).fetchone()
            if row is None or int(row["target"]) in chain:
                break
            current = int(row["target"])
            chain.append(current)
        return chain

    def undo_run(self, run: str) -> list[tuple[int, int]]:
        """Undo every merge of one pass, newest first."""
        with self._connect() as conn:
            ids = [
                int(r["id"])
                for r in conn.execute(
                    "SELECT id FROM merges WHERE run = ? AND undone_at IS NULL ORDER BY id DESC",
                    (run,),
                )
            ]
        if not ids:
            raise IdentityError(f"no merges to undo in run {run}")
        return [self.unmerge(merge) for merge in ids]

    def resolve(self, identity: int) -> int | None:
        """The identity `identity` is now: itself, or where the merge pass put it (an
        alert or an event card may name a number that a merge removed). None when
        neither exists."""
        if not self.db_path.exists():
            return None
        with self._connect() as conn:
            for current in reversed(self._merged_into(conn, identity)):
                if conn.execute("SELECT 1 FROM identities WHERE id = ?", (current,)).fetchone():
                    return current
        return None

    def merge_log(self, *, run: str | None = None, limit: int = 200) -> list[MergeRow]:
        """The merge pass's merges, newest first."""
        if not self.db_path.exists():
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM merges WHERE (? IS NULL OR run = ?) ORDER BY id DESC LIMIT ?",
                (run, run, limit),
            ).fetchall()
        return [
            MergeRow(
                id=int(r["id"]), run=str(r["run"]), at=float(r["at"]), source=int(r["source"]),
                target=int(r["target"]), rule=str(r["rule"]), score=float(r["score"]),
                sightings=len(json.loads(r["sightings"])), undone_at=r["undone_at"],
            )
            for r in rows
        ]  # fmt: skip

    def last_sighting_id(self) -> int:
        """The newest sighting's id (0 when none): the merge pass runs when it grows."""
        if not self.db_path.exists():
            return 0
        with self._connect() as conn:
            row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM sightings").fetchone()
        return int(row[0])

    def backup(self, keep: int = 5) -> Path:
        """A consistent copy of the database under `backups/` (0600), newest `keep` kept:
        taken before the merge pass first changes anything."""
        folder = private_dir(self.root / "backups")
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self._clock()))
        target = folder / f"identities-{stamp}.db"
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.close(fd)
        with self._connect() as conn:
            copy = sqlite3.connect(target)
            try:
                conn.backup(copy)
            finally:
                copy.close()
        for old in sorted(folder.glob("identities-*.db"))[:-keep]:
            old.unlink(missing_ok=True)
        return target

    def _prune_merges(self, conn: sqlite3.Connection) -> None:
        """Audit rows whose sightings are all gone (deleted, expired) undo nothing."""
        alive = {int(r[0]) for r in conn.execute("SELECT id FROM sightings")}
        dead = [
            int(r["id"])
            for r in conn.execute("SELECT id, sightings FROM merges")
            if not alive.intersection(int(s) for s in json.loads(r["sightings"]))
        ]
        conn.executemany("DELETE FROM merges WHERE id = ?", [(i,) for i in dead])

    def move_sighting(
        self,
        sighting: int,
        into: int | None,
        *,
        name: str | None = None,
        status: str = "unknown",
    ) -> tuple[int, bool]:
        """Move one sighting (its faces and crop) to identity `into`, or to a new identity
        with `name` and `status`. Returns (identity, whether it was created). The identity
        it left stays, even empty, until retention, so a move can be taken back."""
        if status not in SETTABLE:
            raise IdentityError(f"status is one of {', '.join(sorted(SETTABLE))}")
        with self._write() as conn:
            row = conn.execute("SELECT * FROM sightings WHERE id = ?", (sighting,)).fetchone()
            if row is None:
                raise IdentityError(f"there is no sighting {sighting}")
            created = into is None
            if into is None:
                into = self._new_identity(conn, name=clean_name(name), status=status)
            else:
                self._exists(conn, into)
            if int(row["identity"]) == into:
                return into, False
            clash = conn.execute(
                "SELECT id FROM sightings WHERE identity = ? AND source = ? AND source_id = ?",
                (into, row["source"], row["source_id"]),
            ).fetchone()
            if clash is not None:
                raise IdentityError(
                    f"#{into} already has a sighting of this clip; merge the identities instead"
                )
            conn.execute("UPDATE sightings SET identity = ? WHERE id = ?", (into, sighting))
            conn.execute("UPDATE refs SET identity = ? WHERE sighting = ?", (into, sighting))
            conn.execute(
                "UPDATE identities SET updated_at = ? WHERE id IN (?, ?)",
                (self._clock(), into, row["identity"]),
            )
        return into, created

    def add_manual(
        self,
        context: SightingContext,
        face: GroupFace,
        *,
        into: int | None = None,
        name: str | None = None,
        status: str = "unknown",
        weak: bool = False,
        known_score: float = 0.0,
    ) -> tuple[int, int, bool]:
        """A sighting a person added by hand (a face on an event card): to identity `into`
        or a new one with `name` and `status`, whatever its size. Returns (identity,
        sighting, whether the identity was created)."""
        if status not in SETTABLE:
            raise IdentityError(f"status is one of {', '.join(sorted(SETTABLE))}")
        with self._write() as conn:
            created = into is None
            if into is None:
                into = self._new_identity(conn, name=clean_name(name), status=status)
            else:
                self._exists(conn, into)
            sighting = self._add_sighting(
                conn, into, [face], [face], context, known_score=known_score, weak=weak,
                manual=True,
            )  # fmt: skip
        return into, sighting, created

    def delete_sighting(self, sighting: int) -> bool:
        """Remove one sighting with its faces and crop (False when it is already gone)."""
        with self._write() as conn:
            row = conn.execute("SELECT crop FROM sightings WHERE id = ?", (sighting,)).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM sightings WHERE id = ?", (sighting,))
        if row["crop"]:
            self._remove_crops([str(row["crop"])])
        self._checkpoint()
        return True

    def delete_if_empty(self, identity: int) -> bool:
        with self._connect() as conn:
            left = conn.execute(
                "SELECT COUNT(*) FROM sightings WHERE identity = ?", (identity,)
            ).fetchone()[0]
            exists = conn.execute("SELECT 1 FROM identities WHERE id = ?", (identity,)).fetchone()
        if exists is None or left:
            return False
        self.delete(identity)
        return True

    def delete(self, identity: int) -> int:
        """Delete an identity with every embedding, crop and sighting it holds; returns
        how many sightings went."""
        with self._write() as conn:
            self._exists(conn, identity)
            crops = [
                str(r["crop"])
                for r in conn.execute(
                    "SELECT crop FROM sightings WHERE identity = ? AND crop IS NOT NULL",
                    (identity,),
                )
            ]
            count = conn.execute(
                "SELECT COUNT(*) FROM sightings WHERE identity = ?", (identity,)
            ).fetchone()[0]
            conn.execute("DELETE FROM identities WHERE id = ?", (identity,))
            self._prune_merges(conn)
        self._remove_crops(crops)
        self._checkpoint()
        return int(count)

    def unstartable(
        self, *, since: float | None = None, camera: str | None = None
    ) -> list[IdentityRow]:
        """Identities today's rules would not have started (ADR-0034) and that nobody
        decided anything about: unnamed, unmarked, not promoted, no sighting added by
        hand or kept apart by a person, and no face of theirs readable and at least
        `start_min_face_px` tall (all weak, or all small). `since`: made at or after
        this time; `camera`: every sighting on this camera. Oldest first."""
        if not self.db_path.exists():
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT i.* FROM identities i"
                " WHERE i.status = 'unknown' AND i.name IS NULL AND i.created_at >= ?"
                " AND EXISTS (SELECT 1 FROM sightings s WHERE s.identity = i.id)"
                " AND NOT EXISTS (SELECT 1 FROM sightings s WHERE s.identity = i.id"
                "   AND (s.manual = 1 OR (? IS NOT NULL AND s.camera != ?)"
                "   OR EXISTS (SELECT 1 FROM apart p WHERE s.id IN (p.a, p.b))))"
                " AND NOT EXISTS (SELECT 1 FROM refs r WHERE r.identity = i.id"
                "   AND r.weak = 0 AND r.face_px >= ?)"
                " ORDER BY i.id",
                (since or 0.0, camera, camera, self.settings.start_min_face_px),
            ).fetchall()
            return [self._row(conn, r) for r in rows]

    def _checkpoint(self) -> None:
        """Fold the write-ahead log into the database and truncate it, so a deleted
        embedding is not left behind in the log file."""
        with self._connect() as conn, contextlib.suppress(sqlite3.OperationalError):
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def expire(self, now: float | None = None) -> int:
        """Delete identities nobody named or flagged that were last seen more than
        `retention_days` ago, and empty ones as old. Returns how many."""
        if not self.db_path.exists():
            return 0
        now = self._clock() if now is None else now
        cutoff = now - self.settings.retention_days * 86400.0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT i.id FROM identities i LEFT JOIN sightings s ON s.identity = i.id"
                " WHERE i.status = 'unknown' AND i.name IS NULL"
                " GROUP BY i.id HAVING COALESCE(MAX(s.at), i.updated_at) < ?",
                (cutoff,),
            ).fetchall()
        gone = 0
        for row in rows:
            with contextlib.suppress(IdentityError):
                self.delete(int(row["id"]))
                gone += 1
        self._sweep_crops()
        return gone

    def expire_now_and_then(self) -> None:
        now = self._clock()
        if now - self._last_expire < EXPIRE_EVERY_S:
            return
        self._last_expire = now
        try:
            gone = self.expire(now)
        except (sqlite3.Error, OSError) as exc:
            logger.warning("identity retention could not run: %s", exc)
            return
        if gone:
            logger.info("identity retention: %d identities expired", gone)

    def _sweep_crops(self) -> None:
        """Crop files no sighting points to (a write that failed half way)."""
        if not self.crops_dir.is_dir():
            return
        with self._connect() as conn:
            rows = conn.execute("SELECT crop FROM sightings WHERE crop IS NOT NULL").fetchall()
        used = {str(row[0]) for row in rows}
        for path in self.crops_dir.glob("*.jpg"):
            if path.name not in used and path.stat().st_mtime < self._clock() - 3600:
                path.unlink(missing_ok=True)

    # --- promotion -----------------------------------------------------------------------

    def faces_for_promotion(self, identity: int) -> list[tuple[Vector, bytes, int, int]]:
        """(embedding, crop, face px, sighting) of each sighting's best clear face, best
        first: what becomes an enrolled person's references. Unclear faces never do."""
        with self._connect() as conn:
            self._exists(conn, identity)
            rows = conn.execute(
                "SELECT r.embedding, r.face_px, s.id AS sighting, s.crop FROM refs r"
                " JOIN sightings s ON s.id = r.sighting"
                " WHERE r.identity = ? AND r.best = 1 AND r.weak = 0 AND s.crop IS NOT NULL"
                " ORDER BY r.quality DESC, r.face_px DESC",
                (identity,),
            ).fetchall()
        out = []
        for row in rows:
            path = self._crop_file(row["crop"])
            if path is not None:
                embedding = _unpack(row["embedding"])
                out.append(
                    (embedding, path.read_bytes(), int(row["face_px"]), int(row["sighting"]))
                )
        return out

    def mark_known(
        self, identity: int, person: str, name: str, faces: list[str] | None = None
    ) -> IdentityRow:
        """The identity is `person` now; `faces` are the references that added to them
        (what `demote` takes back)."""
        with self._write() as conn:
            row = self._exists(conn, identity)
            previous = row["promoted_from"] if row["status"] == "known" else row["status"]
            kept = json.loads(row["promoted_faces"] or "[]") if row["status"] == "known" else []
            conn.execute(
                "UPDATE identities SET status = 'known', person = ?, name = ?, updated_at = ?,"
                " promoted_faces = ?, promoted_from = ? WHERE id = ?",
                (person, row["name"] or name, self._clock(),
                 json.dumps([*kept, *(faces or [])]), previous, identity),
            )  # fmt: skip
        return self.require(identity)

    def demote(self, identity: int, people: PeopleStore | None) -> IdentityRow:
        """Take a promotion back: the faces it added to the person are removed from their
        references and the identity gets its earlier status again."""
        with self._write() as conn:
            row = self._exists(conn, identity)
            if row["status"] != "known":
                raise IdentityError(f"#{identity} is not a known person")
            faces = json.loads(row["promoted_faces"] or "[]")
            person = row["person"]
            conn.execute(
                "UPDATE identities SET status = ?, person = NULL, promoted_faces = NULL,"
                " promoted_from = NULL, updated_at = ? WHERE id = ?",
                (row["promoted_from"] or "unknown", self._clock(), identity),
            )
        if people is not None and person:
            for face in faces:
                with contextlib.suppress(StoreError):
                    people.remove_face(person, face)
        return self.require(identity)


def promote(
    identities: IdentityStore,
    identity: int,
    people: PeopleStore,
    person: str,
    *,
    limit: int = 20,
) -> tuple[IdentityRow, int]:
    """Make an identity a known person: its sightings' best clear faces become `person`'s
    references in the people store (best first, at most `limit`), and the identity is
    marked known, so it is no longer matched as a stranger. `demote` takes it back.
    Returns (row, faces added)."""
    target = people.require(person)
    faces = [
        NewFace(embedding, crop, px, f"identity:{identity}#sighting-{sighting}")
        for embedding, crop, px, sighting in identities.faces_for_promotion(identity)[:limit]
    ]
    added: list[str] = []
    if faces:
        result = people.add_faces(target.id, faces, kind="confirmed", check_outliers=False)
        added = result.added
    row = identities.mark_known(identity, target.id, target.name, added)
    return row, len(added)
