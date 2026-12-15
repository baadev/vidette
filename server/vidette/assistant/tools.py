"""What the assistant can look up and do, one function per tool (ADR-0017).

The same tools serve the Telegram conversation and the MCP endpoint. Each returns a short
JSON-able result for the model (times as local HH:MM:SS, camera ids, scenario titles,
identity numbers) and, for `send_clips`, the videos to send. Results are small on
purpose: a shared local model has about 2000 tokens a conversation.

Privacy: names of enrolled people appear in results only with `names=True`, names someone
gave an identity only with `identity_names` (default: the same as `names`). The caller
sets both for a local model with the household's `notifications.telegram.names` on, and
for a cloud model `names` only with `understanding.vlm.cloud.share_identities`
(ADR-0029, ADR-0044), never `identity_names`. An MCP client gets "one of us" and "#12".
Values are plain English for the model; errors a person may read are in the bot's
language (vidette.telegram.i18n). No tool returns a face crop, an embedding or a frame;
videos go to the chat, never to the model.
"""

from __future__ import annotations

import asyncio
import copy
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from vidette.core.config import OTHER_SCENARIO, PolicyConfig, VidetteConfig
from vidette.db import Database, EventRow
from vidette.ffmpeg import MediaToolError
from vidette.linked import (
    ArchiveSource,
    Linked,
    clock_text,
    describe,
    find_around,
    find_linked,
    find_stay,
    has_person,
    moment_of,
    mosaic,
    nearest_clips,
    originals,
    whole,
)
from vidette.people.identities import IdentityStore
from vidette.telegram import text as say
from vidette.telegram.i18n import t
from vidette.telegram.routing import alerting_verdict, said

MAX_EVENTS = 12
MAX_SIGHTINGS = 12
STAY_NEAR_S = 60.0  # a whole stay asked for by time: a person event at most this far from it
MAX_GAPS_SHOWN = 8  # skipped stretches listed in the whole stay's message, at most
SKIP_NOTED_S = 2.0  # a stretch left out of the whole stay is listed when it is longer
CURRENT = "current"  # an event id meaning "the event this conversation is about"

MarkCallback = Callable[[str, str, str | None], Awaitable[str]]
DigestCallback = Callable[[], Awaitable[str]]


@dataclass
class Media:
    path: Path
    caption: str
    size: tuple[int, int] | None = None


@dataclass
class Result:
    data: dict[str, Any]  # what the model reads
    media: list[Media] = field(default_factory=list)  # what the chat receives


class ToolError(Exception):
    """A tool could not do what was asked; the message is for the model and the person."""


# The tool list as the model sees it (OpenAI function calling). Short descriptions: every
# token here is spent on every call.
SPECS: list[dict[str, Any]] = [
    {
        "name": "find_events",
        "description": "Events in a period: time, camera, verdict, alert, faces.",
        "parameters": {
            "type": "object",
            "properties": {
                "since": {"type": "string", "description": "HH:MM, YYYY-MM-DD HH:MM or -3h"},
                "until": {"type": "string"},
                "camera": {"type": "string"},
                "scenario": {"type": "string"},
                "alerts_only": {"type": "boolean"},
                "identity": {"type": "integer", "description": "face number"},
            },
        },
    },
    {
        "name": "event_detail",
        "description": "One event: verdict, description, faces, owner's answer.",
        "parameters": {
            "type": "object",
            "properties": {"event_id": {"type": "string", "description": "id or current"}},
            "required": ["event_id"],
        },
    },
    {
        "name": "clips_at",
        "description": "What every camera recorded around a moment.",
        "parameters": {
            "type": "object",
            "properties": {
                "time": {"type": "string", "description": "HH:MM[:SS] or current"},
                "cameras": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["time"],
        },
    },
    {
        "name": "identity_sightings",
        "description": "Where and when a face number was seen.",
        "parameters": {
            "type": "object",
            "properties": {
                "identity": {"type": "integer"},
                "days": {"type": "integer"},
            },
            "required": ["identity"],
        },
    },
    {
        "name": "send_clips",
        "description": "Send video of an event or a time: all cameras in one mosaic; "
        "quality high or cameras: each camera's own video; whole: one video of the whole "
        "time a person was there, from arriving to leaving.",
        "parameters": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string", "description": "id or current"},
                "time": {"type": "string", "description": "HH:MM[:SS], instead of an event"},
                "before": {"type": "integer", "description": "seconds before, default {before}"},
                "after": {"type": "integer", "description": "seconds after, default {after}"},
                "cameras": {"type": "array", "items": {"type": "string"}},
                "quality": {"type": "string", "enum": ["normal", "high"]},
                "whole": {"type": "boolean", "description": "the whole stay, start to end"},
            },
        },
    },
    {
        "name": "mark_event",
        "description": "Mark an event like the alert buttons do; test: right, staged by us.",
        "parameters": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string"},
                "answer": {"type": "string", "enum": ["right", "wrong", "unsure", "test"]},
                "reason": {"type": "string", "description": "for wrong: passing, car_use, …"},
            },
            "required": ["event_id", "answer"],
        },
    },
    {
        "name": "today",
        "description": "Today's digest.",
        "parameters": {"type": "object", "properties": {}},
    },
]
READ_ONLY = ("find_events", "event_detail", "clips_at", "identity_sightings", "today")


def parse_when(text: str, *, now: float) -> float:
    """`12:01`, `12:01:13`, `2026-11-15 12:01`, `-2h`, `-30m` → epoch seconds (local)."""
    raw = text.strip().lower()
    today = datetime.fromtimestamp(now)
    rel = re.fullmatch(r"-(\d+)\s*([mhd])", raw)
    if rel:
        unit = {"m": 60, "h": 3600, "d": 86400}[rel.group(2)]
        return now - int(rel.group(1)) * unit
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, pattern).timestamp()
        except ValueError:
            continue
    match = re.fullmatch(r"(\d{1,2})[:.](\d{2})(?:[:.](\d{2}))?", raw)
    if match:
        hour, minute, second = int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)
        at = today.replace(hour=hour, minute=minute, second=second, microsecond=0)
        if at.timestamp() > now + 600:  # "23:10" asked after midnight: yesterday
            at -= timedelta(days=1)
        return at.timestamp()
    raise ToolError(t("tool.bad_time", text=text))


def _seconds(value: object) -> float | None:
    """A number of seconds the model passed (an int, a float or digits), else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str) and re.fullmatch(r"\s*\d+(\.\d+)?\s*", value):
        return float(value)
    return None


def _hm(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def hms(ts: float, *, now: float | None = None) -> str:
    at = datetime.fromtimestamp(ts)
    if now is not None and datetime.fromtimestamp(now).date() != at.date():
        return at.strftime("%d.%m %H:%M:%S")
    return at.strftime("%H:%M:%S")


class Tools:
    def __init__(
        self,
        config: VidetteConfig,
        db: Database,
        *,
        identities: IdentityStore | None = None,
        camera_name: Callable[[str], str] | None = None,
        names: bool = False,
        identity_names: bool | None = None,
        mark: MarkCallback | None = None,
        digest: DigestCallback | None = None,
        clock: Callable[[], float] = time.time,
        archive: Callable[[], ArchiveSource | None] | None = None,
    ) -> None:
        self.config = config
        # the bot's reader of clips gone from here but in the archive (ADR-0040), for the
        # question being answered; only for videos that are sent
        self._archive = archive
        self.db = db
        self.identities = identities
        self.camera_name = camera_name or (lambda camera: camera)
        self.names = names  # of enrolled people
        self.identity_names = names if identity_names is None else identity_names
        self._mark = mark
        self._digest = digest
        self._clock = clock
        self.current: str | None = None  # the event the conversation is about

    def specs(self, *, read_only: bool = False) -> list[dict[str, Any]]:
        wanted = [s for s in SPECS if not read_only or s["name"] in READ_ONLY]
        if self._mark is None:
            wanted = [s for s in wanted if s["name"] != "mark_event"]
        return [self._with_defaults(s) for s in wanted]

    def _with_defaults(self, spec: dict[str, Any]) -> dict[str, Any]:
        """send_clips says this server's window (cross_camera.before/after), so "10 more
        seconds" can be counted from it."""
        if spec["name"] != "send_clips":
            return spec
        spec = copy.deepcopy(spec)
        cross = self.config.cross_camera
        defaults = {"before": cross.seconds("before"), "after": cross.seconds("after")}
        for key, seconds in defaults.items():
            prop = spec["parameters"]["properties"][key]
            prop["description"] = prop["description"].format(**{key: int(seconds)})
        return spec

    async def call(self, name: str, args: Mapping[str, Any]) -> Result:
        handlers: dict[str, Callable[[Mapping[str, Any]], Awaitable[Result]]] = {
            "find_events": self.find_events,
            "event_detail": self.event_detail,
            "clips_at": self.clips_at,
            "identity_sightings": self.identity_sightings,
            "send_clips": self.send_clips,
            "mark_event": self.mark_event,
            "today": self.today,
            "incident_clips": self.incident_clips,  # not offered to the model
        }
        handler = handlers.get(name)
        if handler is None:
            raise ToolError(t("tool.unknown", name=name))
        return await handler(args)

    # --- helpers -----------------------------------------------------------------------

    def _policy(self, name: str | None) -> PolicyConfig | None:
        return next((p for p in self.config.policies if p.name == name), None)

    def _title(self, row: EventRow) -> str:
        verdict = alerting_verdict(row.intent, row.policy)
        label = verdict.get("label")
        if not label:
            return "no verdict"
        if label == OTHER_SCENARIO:
            return "none of the rules"
        policy = self._policy(row.policy or verdict.get("policy"))
        found = policy.scenario_configs().get(str(label)) if policy is not None else None
        return found.title if found is not None and found.title else str(label)

    def _faces(self, row: EventRow) -> list[str]:
        people = (row.intent or {}).get("people")
        seen = people.get("seen") if isinstance(people, Mapping) else None
        out: list[str] = []
        for face in seen if isinstance(seen, list) else []:
            if not isinstance(face, Mapping):
                continue
            brief = face.get("identity")
            if face.get("status") == "known":
                name = face.get("name") if self.names else None
                out.append(f"one of us: {name}" if name else "one of us")
            elif isinstance(brief, Mapping) and isinstance(brief.get("id"), int):
                status = brief.get("status")
                word = {"familiar": "familiar", "suspicious": "suspicious"}.get(
                    str(status), "stranger"
                )
                name = brief.get("name") if self.identity_names else None
                out.append(f"{word} #{brief['id']}" + (f" ({name})" if name else ""))
            else:
                out.append("small face")
        return out

    async def _event(self, event_id: object) -> EventRow:
        wanted = self.current if event_id in (None, "", CURRENT) else str(event_id)
        if not wanted:
            raise ToolError(t("tool.no_event"))
        row = await self.db.get_event(wanted)
        if row is None:
            raise ToolError(t("tool.event_missing", id=wanted))
        return row

    def _brief(self, row: EventRow) -> dict[str, Any]:
        verdict = alerting_verdict(row.intent, row.policy)
        review = (row.intent or {}).get("review")
        brief: dict[str, Any] = {
            "id": row.id,
            "t": hms(row.started_at, now=self._clock()),
            "cam": self.camera_name(row.camera),
            "what": self._title(row),
            "alert": row.state == "confirmed",
        }
        if isinstance(verdict.get("persons"), int):
            brief["persons"] = verdict["persons"]
        faces = self._faces(row)
        if faces:
            brief["faces"] = faces
        if row.feedback:  # the household's rating (ADR-0033: useful or not)
            brief["owner"] = "useful" if row.feedback == "up" else "not useful"
            if isinstance(review, Mapping) and review.get("reason"):
                brief["owner"] += f" ({review['reason']})"
        return brief

    # --- the tools ---------------------------------------------------------------------

    async def find_events(self, args: Mapping[str, Any]) -> Result:
        now = self._clock()
        since = parse_when(str(args["since"]), now=now) if args.get("since") else now - 86400
        until = parse_when(str(args["until"]), now=now) if args.get("until") else now
        camera = args.get("camera")
        cameras = {f.camera for f in self.config.clip_folders}
        if isinstance(camera, str) and camera not in cameras:
            by_name = {self.camera_name(c).lower(): c for c in cameras}
            camera = by_name.get(camera.lower(), camera)
        rows = await self.db.list_events(
            camera=camera if isinstance(camera, str) else None, since_ts=since, limit=2000
        )
        rows = [r for r in rows if r.started_at <= until]
        if args.get("alerts_only"):
            rows = [r for r in rows if r.state == "confirmed"]
        scenario = args.get("scenario")
        if isinstance(scenario, str) and scenario:
            rows = [
                r for r in rows
                if alerting_verdict(r.intent, r.policy).get("label") == scenario
                or scenario.lower() in self._title(r).lower()
            ]  # fmt: skip
        identity = args.get("identity")
        if isinstance(identity, int):
            mark = re.compile(rf"#{identity}\b")
            rows = [r for r in rows if any(mark.search(f) for f in self._faces(r))]
        total = len(rows)
        listed = [self._brief(r) for r in rows[:MAX_EVENTS]]
        return Result({"total": total, "shown": len(listed), "events": listed})

    async def event_detail(self, args: Mapping[str, Any]) -> Result:
        row = await self._event(args.get("event_id"))
        verdict = alerting_verdict(row.intent, row.policy)
        detail = self._brief(row)
        detail["description"] = said(verdict)
        detail["level"] = verdict.get("level")
        stream = (row.intent or {}).get("stream")
        if isinstance(stream, Mapping) and stream.get("interrupted"):
            detail["recording"] = "interrupted"
        detail["clip"] = bool(row.clip_path and Path(row.clip_path).is_file())
        links = await self._incident_links(row)
        if links is not None:
            detail["incident"] = links
        return Result(detail)

    async def _incident_links(self, row: EventRow) -> list[dict[str, Any]] | None:
        """The other cameras' events tied to this one (ADR-0022), each with the plain line
        the alert said; None when the event has no incident record."""
        incident = (row.intent or {}).get("incident")
        if not isinstance(incident, Mapping):
            return None
        if incident.get("role") == "linked":  # this one was linked to an alert: that alert
            alert = await self.db.get_event(str(incident.get("alert")))
            if alert is None:
                return []
            record = {
                "event_id": alert.id, "camera": alert.camera,
                "at": moment_of(alert), "evidence": incident.get("evidence") or "time",
                "label": alerting_verdict(alert.intent, alert.policy).get("label"),
                "rationale": said(alerting_verdict(alert.intent, alert.policy)),
                "state": alert.state,
            }  # fmt: skip
            incident = {"role": "alert", "links": [record]}
        policy_of = self._policy
        lines = say.incident_lines(
            incident, camera_name=self.camera_name,
            titles=lambda label: self._label_title(policy_of(row.policy), label),
            now=self._clock(), limit=6,
        )  # fmt: skip
        links = [link for link in incident.get("links") or [] if isinstance(link, Mapping)]
        return [
            {
                "line": line, "event_id": link.get("event_id"),
                "cam": self.camera_name(str(link.get("camera"))),
                "same_person": link.get("evidence") in ("face", "look"),
            }
            for line, link in zip(lines, links, strict=False)
        ]  # fmt: skip

    def _label_title(self, policy: PolicyConfig | None, label: str | None) -> str:
        if not label:
            return ""
        found = policy.scenario_configs().get(label) if policy is not None else None
        return found.title if found is not None and found.title else label.replace("_", " ")

    async def incident_clips(self, args: Mapping[str, Any]) -> Result:
        """The clips of the other cameras' events tied to this one by a face or the
        clothes (at most two), for the chat; nothing for the model."""
        row = await self._event(args.get("event_id"))
        links = await self._incident_links(row) or []
        media: list[Media] = []
        for link in links:
            if not link.get("same_person") or len(media) >= 2:
                continue
            other = await self.db.get_event(str(link.get("event_id")))
            if other is None or not other.clip_path or not Path(other.clip_path).is_file():
                continue
            media.append(Media(Path(other.clip_path), str(link["line"])))
        return Result({"clips": len(media)}, media)

    def _linked_data(self, linked: Linked) -> dict[str, Any]:
        now = self._clock()
        clips = []
        for clip in linked.clips:
            item: dict[str, Any] = {
                "cam": self.camera_name(clip.camera),
                "from": hms(clip.started_at, now=now),
                "to": hms(clip.ended_at, now=now),
            }
            if clip.own:
                item["this_event"] = True
            if clip.same_person:
                item["same_person_by_face"] = True
            elif clip.persons:
                item["person"] = "yes, no face to compare"
            if clip.approximate:
                item["time"] = "approximate"
            if clip.restored:
                item["from_archive"] = True
            if clip.event_id:
                item["event_id"] = clip.event_id
            clips.append(item)
        configured = [f.camera for f in self.config.clip_folders]
        return {
            "window": f"{hms(linked.window.start, now=now)}–{hms(linked.window.end, now=now)}",
            "clips": clips,
            "nothing_from": [self.camera_name(c) for c in linked.silent_cameras(configured)],
        }

    def _camera_ids(self, raw: object) -> list[str] | None:
        """Cameras asked for, by id or by the name the bot shows (any case); None for all.
        An unknown one is a ToolError that lists the cameras, so the model can ask again."""
        if not isinstance(raw, list) or not raw:
            return None
        known: dict[str, str] = {}
        for folder in self.config.clip_folders:
            known[folder.camera.lower()] = folder.camera
            known[self.camera_name(folder.camera).lower()] = folder.camera
        ids: list[str] = []
        for item in raw:
            asked = str(item).strip().lower()
            camera = known.get(asked) or known.get(asked.replace(" ", "_"))
            if camera is None:
                names = ", ".join(self.camera_name(f.camera) for f in self.config.clip_folders)
                raise ToolError(t("tool.unknown_camera", name=str(item)[:40], cameras=names))
            if camera not in ids:
                ids.append(camera)
        return ids

    async def _linked(self, args: Mapping[str, Any], *, restore: bool = False) -> Linked:
        when = args.get("time")
        wanted = self._camera_ids(args.get("cameras"))
        before, after = _seconds(args.get("before")), _seconds(args.get("after"))
        archive = self._archive() if restore and self._archive is not None else None
        if when in (None, "", CURRENT) or args.get("event_id"):
            row = await self._event(args.get("event_id"))
            return await find_linked(
                row, self.config, self.db, cameras=wanted, before=before, after=after,
                archive=archive,
            )  # fmt: skip
        moment = parse_when(str(when), now=self._clock())
        return await find_around(
            moment, self.config, self.db, cameras=wanted, before=before, after=after,
            archive=archive,
        )  # fmt: skip

    async def clips_at(self, args: Mapping[str, Any]) -> Result:
        linked = await self._linked(args)
        data = self._linked_data(linked)
        await self._say_gap(data, linked, args)
        return Result(data)

    async def _say_gap(self, data: dict[str, Any], linked: Linked, args: Mapping[str, Any]) -> None:
        """A time asked for that a camera asked about has no clip for: `no_clip`, in the
        bot's language, says so, why a person may still have been there (a camera records
        on motion; someone standing still starts nothing) and that camera's nearest clips
        on either side. Only for a time asked for, not around an event."""
        if args.get("event_id") or args.get("time") in (None, "", CURRENT):
            return
        wanted = self._camera_ids(args.get("cameras"))
        folders = [f for f in self.config.clip_folders if wanted is None or f.camera in wanted]
        silent = set(linked.silent_cameras([f.camera for f in folders]))
        gaps = [f for f in folders if f.camera in silent]
        if not gaps:
            return
        start, end = linked.window.start, linked.window.end
        found = await asyncio.gather(
            *(asyncio.to_thread(nearest_clips, folder, start, end) for folder in gaps)
        )
        now = self._clock()

        def span(clip: tuple[float, float] | None) -> str:
            if clip is None:
                return t("tool.nearest_none")
            return f"{hms(clip[0], now=now)}–{hms(clip[1], now=now)}"

        nearest = "; ".join(
            t("tool.nearest", camera=self.camera_name(n.camera), before=span(n.before),
              after=span(n.after))
            for n in found
        )  # fmt: skip
        data["no_clip"] = t(
            "tool.no_clip",
            cameras=", ".join(self.camera_name(f.camera) for f in gaps),
            span=f"{hms(start, now=now)}–{hms(end, now=now)}",
            nearest=nearest,
        )

    async def identity_sightings(self, args: Mapping[str, Any]) -> Result:
        if self.identities is None:
            raise ToolError(t("tool.identities_off"))
        number = args.get("identity")
        if not isinstance(number, int):
            raise ToolError(t("tool.identity_number"))
        current_id = await asyncio.to_thread(self.identities.resolve, number)  # after merges
        row = (
            None if current_id is None else await asyncio.to_thread(self.identities.get, current_id)
        )
        if row is None:
            raise ToolError(t("tool.identity_missing", n=number))
        number = row.id
        days = args.get("days") if isinstance(args.get("days"), int) else 7
        since = self._clock() - float(days or 7) * 86400
        sightings = [
            s for s in await asyncio.to_thread(self.identities.sightings, number) if s.at >= since
        ]
        now = self._clock()
        current = await self.db.get_event(self.current) if self.current else None
        here = current.source_ref if current is not None else None
        shown = []
        for s in sightings[:MAX_SIGHTINGS]:
            item: dict[str, Any] = {
                "t": hms(s.at, now=now), "cam": self.camera_name(s.camera), "face_px": s.face_px,
            }  # fmt: skip
            if here is not None and s.source_id == here:
                item["this_event"] = True
            shown.append(item)
        data: dict[str, Any] = {
            "identity": number,
            "status": row.status,
            "sightings_total": row.sightings,
            "days_seen": row.days,
            "shown": shown,
        }
        if self.identity_names and row.name:
            data["name"] = row.name
        return Result(data)

    async def send_clips(self, args: Mapping[str, Any]) -> Result:
        if args.get("whole"):
            return await self._send_whole(args)
        linked = await self._linked(args, restore=True)
        data = self._linked_data(linked)
        await self._say_gap(data, linked, args)
        if linked.archive_error:
            data["archive"] = f"clips only in the archive, unreadable now: {linked.archive_error}"
        if args.get("quality") == "high" or self._camera_ids(args.get("cameras")):
            return await self._send_originals(linked, data)
        try:
            made = await mosaic(linked, self.config)
        except (MediaToolError, OSError, ValueError) as exc:
            data["video"] = f"not stitched: {exc}"[:200]
            return Result(data)
        if made is None:
            if not linked.clips:
                data["video"] = "nothing to send: no clip at this time (no_clip says why)"
            elif "no_clip" in data or not linked.event_id:  # a time asked for, one camera
                data["video"] = (
                    "nothing stitched: only one camera has clips then; send_clips with that "
                    "camera in cameras sends its own"
                )
            else:
                data["video"] = "nothing to stitch: the other cameras recorded nothing then"
            return Result(data)
        names = [self.camera_name(c) for c in made.cameras]
        data["video"] = f"sent: {', '.join(names)}"
        places = [made.place(i) for i in range(len(made.cameras))]
        approximate = {self.camera_name(c.camera) for c in linked.clips if c.approximate}
        configured = [f.camera for f in self.config.clip_folders]
        caption = say.mosaic_caption(
            linked.window.start, linked.window.end, list(zip(names, places, strict=True)),
            describe(linked, camera_name=self.camera_name, configured=configured), approximate,
        )  # fmt: skip
        media = [
            Media(path, caption if n == 1 else t("mosaic.part", n=n, total=len(made.files)),
                  (made.width, made.height))
            for n, path in enumerate(made.files, start=1)
        ]  # fmt: skip
        return Result(data, media)

    async def _send_originals(self, linked: Linked, data: dict[str, Any]) -> Result:
        """Each camera's own recording over the window, one video per clip (asked for in
        high quality, or from named cameras)."""
        try:
            made = await originals(linked, self.config, now=self._clock())
        except (MediaToolError, OSError, ValueError) as exc:
            data["video"] = f"not cut: {exc}"[:200]
            return Result(data)
        if not made:
            data["video"] = "nothing to send: no clip of the cameras asked for at this time"
            return Result(data)
        media, sent = [], []
        for video in made:
            name = self.camera_name(video.camera)
            span = f"{clock_text(video.started_at)}–{clock_text(video.ended_at)}"
            caption = (
                t("original.fitted", camera=name, span=span, height=video.height or "?")
                if video.fitted
                else t("original.caption", camera=name, span=span)
            )
            size = (video.width, video.height) if video.width and video.height else None
            media.append(Media(video.path, caption, size))
            sent.append(f"{name} {span}" + (" (made smaller)" if video.fitted else ""))
        data["video"] = "sent as recorded: " + "; ".join(sent)
        return Result(data, media)

    async def _stay_row(self, args: Mapping[str, Any]) -> EventRow:
        """The event a whole stay is built around: the one asked for, else the event with
        a person nearest the time asked for (any camera, within STAY_NEAR_S)."""
        when = args.get("time")
        if when in (None, "", CURRENT) or args.get("event_id"):
            return await self._event(args.get("event_id"))
        moment = parse_when(str(when), now=self._clock())
        rows = await self.db.list_events(
            since_ts=moment - STAY_NEAR_S - 3600, until_ts=moment + STAY_NEAR_S, limit=2000
        )

        def distance(row: EventRow) -> float:
            ended = row.ended_at or row.started_at
            return max(row.started_at - moment, moment - ended, 0.0)

        near = [r for r in rows if has_person(r) and distance(r) <= STAY_NEAR_S]
        if not near:
            raise ToolError(t("tool.whole_nobody", time=hms(moment, now=self._clock())))
        return min(near, key=distance)

    async def _send_whole(self, args: Mapping[str, Any]) -> Result:
        """One video of the whole time a person was there (ADR-0046): the alert camera's
        chain of person events, other cameras only by the same face, gaps dark; its
        consecutive parts when it is over Telegram's limit. `data["summary"]` is the one
        message about it (cameras, span, what was not recorded)."""
        row = await self._stay_row(args)
        archive = self._archive() if self._archive is not None else None
        linked, stay = await find_stay(row, self.config, self.db, archive=archive)
        data = self._linked_data(linked)
        try:
            made = await whole(linked, self.config, now=self._clock())
        except (MediaToolError, OSError, ValueError) as exc:
            data["video"] = f"not made: {exc}"[:200]
            return Result(data)
        names = [self.camera_name(c) for c in made.cameras]
        span = f"{_hm(linked.window.start)}–{_hm(linked.window.end)}"
        lines = [t("whole.caption", cameras=", ".join(names), span=span)]
        if stay.cut:
            lines.append(t("whole.cut", minutes=int((made.end - made.start) // 60)))
        skipped = [
            f"{clock_text(a)}–{clock_text(b)}" for a, b in made.skipped if b - a > SKIP_NOTED_S
        ]
        if skipped:
            key = "whole.skipped" if len(made.cameras) == 1 else "whole.skipped_all"
            lines.append(t(key, spans=", ".join(skipped[:MAX_GAPS_SHOWN])))
        if not made.sound:
            lines.append(t("whole.silent"))
        summary = "\n".join(lines)
        total = len(made.files)
        spans = made.spans or [(made.start, made.end)] * total
        media = [
            Media(
                path,
                t("whole.part", n=n, total=total, span=f"{_hm(a)}–{_hm(b)}") if total > 1
                else t("whole.one", cameras=", ".join(names), span=span),
                (made.width, made.height),
            )
            for n, (path, (a, b)) in enumerate(zip(made.files, spans, strict=True), start=1)
        ]  # fmt: skip
        data["video"] = f"sent the whole stay {span} in {total} part(s): {', '.join(names)}"
        data["summary"] = summary
        return Result(data, media)

    async def mark_event(self, args: Mapping[str, Any]) -> Result:
        if self._mark is None:
            raise ToolError(t("tool.mark_chat_only"))
        row = await self._event(args.get("event_id"))
        answer = str(args.get("answer") or "")
        if answer not in ("right", "wrong", "unsure", "test"):
            raise ToolError(t("tool.answer_values"))
        reason = args.get("reason")
        said = await self._mark(row.id, answer, str(reason) if reason else None)
        return Result({"done": said})

    async def today(self, _args: Mapping[str, Any]) -> Result:
        if self._digest is None:
            raise ToolError(t("tool.digest_chat_only"))
        return Result({"digest": await self._digest()})
