# API

> **Status (v0.2):** auth, events (with Frigate snapshots and clips), push, WebSocket,
> metrics and system are live. The v0.1 camera, stream, recording and export routes left with
> the NVR core (tag `nvr-core`, [ADR-0009](architecture/adr/0009-intent-layer-over-frigate.md))
> and now answer 404. Policies remain an honest `501 {"status": "designed", …}` stub until
> the verdict worker lands. Interactive OpenAPI docs are served at `/api/docs`.

## Principles

- REST + JSON; WebSocket for live event flow. `Content-Type: application/json; charset=utf-8`.
- Versioned base path `/api/v1`; additive changes only within a version.
- Timestamps: ISO 8601, UTC, milliseconds (`2026-07-07T21:14:03.412Z`).
- IDs: opaque strings, lexicographically time-sortable.
- Pagination: cursor-based (`?cursor=`, `limit` ≤ 200; response carries `next_cursor`).
- Errors: RFC 7807 problem+json (`type`, `title`, `status`, `detail`, `instance`) — and
  `detail` always says what to do next.
- Everything the UI can do, the API can do — the UI is an API client with no private routes.

## Authentication

| Method | Use | Status |
|---|---|---|
| Session cookie (httpOnly, SameSite=Lax, 14 d) | the web UI | ✅ |
| `Authorization: Bearer vd_…` — scoped personal access tokens | automations, scripts | ✅ |

Scopes: `read:events`, `read:streams`, `read:config`, `write:config`, `admin`. Tokens are
created in settings, shown once, revocable, and audit-logged.

## Surface

| Resource | Routes | Milestone |
|---|---|---|
| System | `GET /healthz` (public) · `GET /api/v1/system` (stage, config warnings, Frigate source and clip folder state) · `GET /api/v1/system/events` | ✅ |
| Settings | `GET /api/v1/settings/vlm` (read:config): the chosen VLM backend, each option's model, endpoint, where frames go and today's calls against the budget, the verdict worker's counters · `PUT /api/v1/settings/vlm {backend: none\|local\|cloud}` (write:config): stored, wins over the config; 409 with what to add when the backend is not configured; recorded as `vlm.backend_changed` · `GET /api/v1/settings/assistant` (read:config): who answers questions in the bot (local or cloud), from the database or the config, each option's model and where questions go · `PUT /api/v1/settings/assistant {backend: local\|cloud}` (write:config): stored (the bot's `/chat` stores the same), 409 when questions are off in the config or the cloud is not configured; recorded as `assistant.backend_changed` ([assistant.md](assistant.md), [ADR-0044](architecture/adr/0044-claude-answers-the-chat.md)) | ✅ |
| Calibration | `GET /api/v1/calibration` (read:config): the rule (marks, window, bar, protected bar, the protected scenarios) and the last 50 steps the marks made, with what is in force · `POST /api/v1/calibration/{id}/revert` (write:config): take a step back and the later steps of its scenario and camera; 404 when it is not in force; recorded as `calibration.changed` ([calibration.md](calibration.md)) | ✅ |
| Auth | `GET /api/v1/auth/status` (public) · `POST …/bootstrap` · `POST …/login` · `POST …/logout` · `GET …/me` · `POST/GET/DELETE …/tokens` | ✅ M1 |
| Config | `POST /api/v1/config/validate` | ✅ |
| Web push | `GET /api/v1/push/vapid-key` · `POST/DELETE /api/v1/push/subscriptions` | ✅ |
| Cameras | `GET /api/v1/cameras` (read:streams): every camera with its state, facts and problem codes, the disk, the makers · `POST /api/v1/cameras/discover` (write:config): what looks like a camera on the home network · `POST /api/v1/cameras/test {host, port?, username?, password?, vendor?, path?} \| {url}`: facts and a snapshot (data URL), or `code` (auth, path, refused, unreachable, no_video, no_ffmpeg, address) · `POST /api/v1/cameras {…login, name, mode?, rotate?}` · `PATCH /api/v1/cameras/{id} {name?, enabled?, rotate?}` · `DELETE /api/v1/cameras/{id}` · `GET /api/v1/cameras/{id}/snapshot`. Credentials go in, never out; 409 for an address on the never-touch list ([cameras-in-the-app.md](cameras-in-the-app.md)) | 🚧 |
| Setup | `GET /api/v1/setup` (read:config): the checklist steps with facts, the install's language, who is told | 🚧 |
| Streams, recordings, export | v0.1 only (tag `nvr-core`) | ❌ on v0.2 |
| Events | `GET /api/v1/events?since_ts=&camera=&favorite=&limit=` · `GET /api/v1/events/{id}` (with `source`, `upstream`) · media: `…/snapshot.jpeg` (cached from Frigate or a clip folder's key frame), `…/clip.mp4` (fetched from Frigate's recordings once and cached, or served from the clip folder) · `POST …/feedback {verdict: up\|down}` (also a review and a calibration check, [calibration.md](calibration.md)) · `POST …/favorite {favorite}` · `GET …/linked` (every clip-folder clip around the event's moment, the same person only by face, [other-cameras.md](other-cameras.md)) · `GET …/linked.mp4` (all those cameras as one mosaic video, made on request) | ✅ |
| MCP | `POST /api/v1/mcp` (read:events): the assistant's read-only tools over MCP's streamable HTTP, one JSON-RPC request per POST, no sessions; `GET` answers 405 ([assistant.md](assistant.md#mcp)) | 🚧 |
| People | `GET /api/v1/people` (read:config): state, enrolled people, their reference faces · `POST /api/v1/people {name}` · `DELETE /api/v1/people/{id}` · `POST /api/v1/people/{id}/photos` (raw JPEG/PNG/WebP body, ≤ 15 MB; every readable face is enrolled) · `GET …/faces/{face}.jpg` · `DELETE …/faces/{face}` · on events: `people` in `GET /api/v1/events/{id}`, `GET /api/v1/events/{id}/people/{n}.jpg`, `POST /api/v1/events/{id}/people/{n} {answer: name\|stranger\|unsure}`. Changes need write:config; 409 while `people.enabled` is false ([people.md](people.md)) | ✅ |
| Identities | `GET /api/v1/identities` (read:config): state, every anonymous identity (number, name, status, sightings, days, cameras, face URL, `weak`, `near_known`) and `duplicates` (pairs that may be one person) · `GET /api/v1/identities/{id}`: sightings with face and clip URLs, look-alikes · `PATCH /api/v1/identities/{id} {name?, clear_name?, status?: unknown\|suspicious\|familiar}` · `POST …/{id}/merge {into}` · `POST /api/v1/identities/merge {identities, into}` · `POST …/{id}/split {sightings}` · `POST /api/v1/identities/sightings/{s}/move {into? \| name?, status? \| person?}` · `POST …/{id}/promote {person}` (a known person; created if new) · `POST …/{id}/demote` · `DELETE /api/v1/identities/{id}` (every crop, embedding and sighting) · `GET /api/v1/identities/sightings/{s}.jpg` · `GET …/sightings/{s}/clip.mp4` (only from a configured clip folder or the media folder) · on events: `identity`, `identity_name`, `identity_status`, `identity_note`, `small` on faces; `POST /api/v1/events/{id}/people/{n}/identity {identity? \| name?, status?}` and `DELETE /api/v1/events/{id}/people/{n}` (take the answer back). Changes need write:config; 409 while `people.track_unknown` is off ([people.md](people.md#strangers-who-come-back), ADR-0014, ADR-0016) | ✅ |
| Policies | `GET/PUT /api/v1/policies` · `POST /api/v1/policies/{id}/dry-run` | 📐 v0.2 week 2 (policies live in the config file; they are judged live already) |
| Live events | `WS /api/v1/ws?topics=event.*,system.*`: JSON frames `{topic, payload}` (including `event.observed`); closes 4401 unauthenticated, 4400 on invalid topics | ✅ |
| Metrics | `GET /metrics` (Prometheus text; scrape with `Authorization: Bearer vd_…`) | ✅ |

### Example: what works today

```bash
curl -s localhost:8642/healthz
# {"status":"ok","version":"0.0.1"}

curl -s localhost:8642/api/v1/system | jq
# version, milestone, designed-feature warnings for the loaded config

curl -s -X POST localhost:8642/api/v1/config/validate \
  --data-binary @config/vidette.yaml -H "content-type: application/yaml" | jq
# {"valid": true, "errors": [], "warnings": ["policies: understanding.vlm.backend is none, ...", ...]}
```

### Example: designed route honesty

```bash
curl -s localhost:8642/api/v1/policies | jq
# {"status": "designed", "milestone": "v0.2",
#  "docs": "https://github.com/baadev/vidette/blob/main/ROADMAP.md"}   ← HTTP 501
```

## Outbound: webhooks

Vidette also *calls you* — signed webhooks with text + media links per event. Spec, payload
schema and signature verification snippets live in
[events-and-automations.md](events-and-automations.md), so automation authors have one page
to read.
