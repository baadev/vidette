"""`vidette eval alerts`: replay the rated alerts through today's pipeline (eval/alerts.py).

    vidette eval alerts --config serve.yaml --env-file bot.env
    vidette eval alerts --config serve.yaml --set understanding.camera_ai.enabled=true
    vidette eval alerts --config serve.yaml --judge stub      # no model: the pre-filter only
    vidette eval alerts --config serve.yaml --cloud-judge claude-haiku-5-5
        # the local model filters, Claude judges the candidates (docs/cloud-judge.md)
    vidette eval alerts --config serve.yaml --rebuild --opinions
        # no replay: the two judges' opinions the service kept (mode compare), side by side
    vidette eval alerts --config serve.yaml --device reolink --quality good
        # only alerts on clips from these cameras (labels.yaml devices:, docs/label.md)

The set (`set.json`) and the cached replays live in `--dir` (default
`~/vidette-data/eval-alerts`), outside any repository: they hold event ids, clip paths
and what the judge wrote about real footage.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from vidette.core.config import ConfigError, VidetteConfig, VlmBackend, load_config_with
from vidette.envfile import EnvFileError
from vidette.eval.alerts import (
    RatedAlert,
    Replayed,
    Replayer,
    build_set,
    fingerprint,
    read_set,
    recorded_pairs,
    render,
    render_json,
    render_side_by_side,
    render_usefulness,
    replay_all,
    write_set,
)
from vidette.eval.devices import QUALITIES, DeviceFilter, clip_device
from vidette.verdicts.base import Case, Judge, PolicyText, Verdict

DEFAULT_DIR = Path("~/vidette-data/eval-alerts")
JUDGES = ("live", "stub")
DEFAULT_KEY_FILE = "~/.config/vidette/anthropic.key"


class StubJudge:
    """A judge that never alerts and costs nothing: what the pre-filter and routing do
    alone, or a check of the harness when the model server cannot be reached."""

    name = "stub"
    description = "never alerts (no model)"

    async def judge(self, case: Case, policy: PolicyText) -> Verdict:
        return Verdict(alert=False, label="other", confidence=1.0, rationale="stub", persons=0)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vidette eval alerts",
        description="Replay the alerts the household rated (👍 useful / 👎 not useful, or "
        "right/wrong before) through the pipeline the config describes now, and count which "
        "would still go out (docs/eval.md).",
    )
    p.add_argument("--config", type=Path, default=None, help="the service's config")
    p.add_argument(
        "--env-file", type=Path, action="append", default=[],
        help="KEY=VALUE file for the config's ${VAR}s (repeatable), as `vidette serve` reads",
    )  # fmt: skip
    p.add_argument("--db", type=Path, default=None, help="database (default: the config's)")
    p.add_argument("--dir", type=Path, default=DEFAULT_DIR, help=f"default {DEFAULT_DIR}")
    p.add_argument("--rebuild", action="store_true", help="build the set again from the database")
    p.add_argument(
        "--judge", choices=JUDGES, default="live",
        help="live: the config's model, as the service calls it; stub: never alerts, no model",
    )  # fmt: skip
    p.add_argument(
        "--set", dest="overrides", action="append", default=[], metavar="KEY=VALUE",
        help="replace a config key for this run (dotted path, YAML value), e.g. "
        "understanding.triage.enabled=false; the replay is cached under its own fingerprint",
    )  # fmt: skip
    p.add_argument(
        "--cloud-judge", metavar="MODEL", default=None,
        help="route like understanding.judge.mode: cloud (or compare, when the config says "
        "so), with this Anthropic model as the cloud judge (e.g. claude-haiku-5-5); the "
        "config's cloud section is used when it is the anthropic preset, else one is added "
        f"with the key in {DEFAULT_KEY_FILE}. --set applies after it (prices, effort, "
        "max_image_side, understanding.judge.mode=compare)",
    )  # fmt: skip
    p.add_argument(
        "--opinions", action="store_true",
        help="replay nothing: score the cloud and the local judge side by side from the "
        "opinions the service kept on each rated alert (understanding.judge.mode: compare), "
        "and each way of deciding (either, cloud decides, local decides); no model is called",
    )  # fmt: skip
    p.add_argument("--refresh", action="store_true", help="replay again, ignoring the cache")
    p.add_argument("--only", action="append", default=[], help="these event ids only")
    p.add_argument("--quality", action="append", choices=QUALITIES, default=[],
                   help="only alerts on clips from cameras of this picture quality")
    p.add_argument("--device", action="append", default=[], metavar="VENDOR|MODEL",
                   help="only alerts on clips recorded by this vendor or model")  # fmt: skip
    p.add_argument("--json", action="store_true")
    p.add_argument(
        "--compare", action="append", default=[], metavar="FINGERPRINT",
        help="also score these cached pipelines on the same set",
    )  # fmt: skip
    return p


def _overrides(items: list[str]) -> dict[str, object]:
    found: dict[str, object] = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise ValueError(f"--set {item}: expected KEY=VALUE")
        found[key.strip()] = yaml.safe_load(value)
    return found


def _config(args: argparse.Namespace) -> VidetteConfig:
    from vidette.telegram.cli import load_env_files

    load_env_files(args.env_file)
    path = args.config
    if path is None:
        from vidette.vlm.setup import cli_config

        config, source = cli_config(None)
        if source is None:
            raise ConfigError("no config: pass --config (the service's config file)")
        path = source
    path = path.expanduser()
    overrides: dict[str, object] = {}
    if args.cloud_judge:
        overrides.update(_cloud_judge(path, args.cloud_judge))
    overrides.update(_overrides(args.overrides))
    config, _warnings = load_config_with(path, overrides)
    return config


def _cloud_judge(path: Path, model: str) -> dict[str, object]:
    """`--cloud-judge MODEL` as config overrides: the candidates routed to Anthropic."""
    base, _warnings = load_config_with(path, {})
    cloud = base.understanding.vlm.cloud
    mode = "compare" if base.understanding.judge.mode == "compare" else "cloud"
    found: dict[str, object] = {"understanding.judge.mode": mode}
    if cloud is not None and cloud.api == "anthropic":
        found["understanding.vlm.cloud.model"] = model
    else:
        found["understanding.vlm.cloud"] = {
            "preset": "anthropic", "model": model, "api_key_file": DEFAULT_KEY_FILE,
        }  # fmt: skip
    return found


def _live_judge(config: VidetteConfig) -> Any:
    """The judge as `vidette serve` builds it (runtime `_make_judge`, routed the same way),
    with a ledger of its own: an eval never spends the service's daily budget."""
    from vidette.verdicts.routed import routed
    from vidette.verdicts.vlm import vlm_judge
    from vidette.vlm.budget import FileLedger, default_ledger_path
    from vidette.vlm.clients import make_client
    from vidette.vlm.endpoint import endpoint_for

    def make(backend: VlmBackend) -> Judge:
        endpoint = endpoint_for(config, backend)
        client = make_client(endpoint, ledger=FileLedger(default_ledger_path()))
        return vlm_judge(config, backend, client)

    return lambda backend: routed(config, backend, make)


def _second_look(config: VidetteConfig) -> Judge | None:
    """The stronger model's look at an alert (ADR-0042) as `vidette serve` builds it, on
    the eval's own ledger under its own key."""
    settings = config.understanding.judge.second_look
    if settings is None or config.understanding.vlm.cloud is None:
        return None
    import dataclasses

    from vidette.verdicts.vlm import vlm_judge
    from vidette.vlm.budget import FileLedger, KeyedLedger, default_ledger_path
    from vidette.vlm.clients import make_client
    from vidette.vlm.endpoint import endpoint_for

    endpoint = dataclasses.replace(
        endpoint_for(config, VlmBackend.cloud), model=settings.model, prices=settings.prices
    )
    ledger = KeyedLedger(FileLedger(default_ledger_path()), "second-")
    return vlm_judge(config, VlmBackend.cloud, make_client(endpoint, ledger=ledger))


def _people(config: VidetteConfig) -> Any | None:
    if not config.people.enabled:
        return None
    from vidette.people.setup import check_for

    return check_for(config.people, download=False, say=lambda _line: None)


def _detector(config: VidetteConfig) -> Any | None:
    settings = config.understanding.triage
    if not settings.enabled or settings.detector != "yolox":
        return None
    from vidette.triage.detector import DetectorUnavailableError, load_detector

    try:
        return load_detector(
            settings.models_dir or config.people.models_dir, download=False,
            threads=settings.threads,
        )  # fmt: skip
    except DetectorUnavailableError as exc:
        print(f"warning: no pre-filter detector ({exc}); clips are not skipped", file=sys.stderr)
        return None


def _load_cached(folder: Path) -> list[Replayed]:
    found = []
    for path in sorted(folder.glob("*.json")):
        try:
            found.append(Replayed.from_json(json.loads(path.read_text(encoding="utf-8"))))
        except (ValueError, TypeError, KeyError):
            continue
    return found


def run(argv: list[str]) -> int:
    args = parser().parse_args(argv)
    try:
        config = _config(args)
    except (ConfigError, EnvFileError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    out = args.dir.expanduser()
    database = (args.db or config.storage.database).expanduser()
    try:
        if args.rebuild or not (out / "set.json").is_file():
            alerts = build_set(database)
            path = write_set(alerts, out)
            print(f"set: {len(alerts)} rated alert(s) from {database} → {path}", file=sys.stderr)
        alerts = read_set(out)
    except (OSError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.only:
        alerts = [a for a in alerts if a.event_id in set(args.only)]
    wanted = DeviceFilter.of(args.quality, args.device)
    if not wanted.is_open:
        alerts = [
            a for a in alerts
            if wanted.admits(clip_device(a.clip, a.camera, datetime.fromtimestamp(a.at, UTC)))
        ]  # fmt: skip
        print(f"set: {len(alerts)} alert(s) with {wanted.describe()}", file=sys.stderr)
    if args.opinions:
        from vidette.db import read_events

        pairs = recorded_pairs(config, alerts, read_events(database))
        print("\n".join(render_side_by_side(pairs, source="opinions kept live")))
        print("\n".join(["", *render_usefulness(alerts)]))
        return 0
    judge_key = "stub" if args.judge == "stub" else _judge_key(config)
    print_ = _stderr
    stamp = fingerprint(config, judge=judge_key)
    cache = out / "replays" / stamp
    (cache / "pipeline.txt").parent.mkdir(parents=True, exist_ok=True)
    (cache / "pipeline.txt").write_text(
        f"judge: {args.judge}\ncloud judge: {args.cloud_judge or '-'}\n"
        f"overrides: {json.dumps(_overrides(args.overrides))}\n",
        encoding="utf-8",
    )
    from vidette.db import read_events

    history = read_events(database)
    judges = (lambda _b: StubJudge()) if args.judge == "stub" else _live_judge(config)
    try:
        from vidette.vlm.setup import chosen_backend

        replayer = Replayer(
            config, judges=judges, work_dir=out / "work" / stamp, history=history,
            people=_people(config), detector=_detector(config),
            backend=chosen_backend(config, None),
            second_look=None if args.judge == "stub" else _second_look(config),
        )  # fmt: skip
    except Exception as exc:  # a missing face model, an unreadable store
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print_(f"replaying {len(alerts)} alert(s) with pipeline {stamp} ({args.judge})")
    results = asyncio.run(
        replay_all(alerts, replayer.replay, cache, refresh=args.refresh, say=print_)
    )
    compare = {f: _load_cached(out / "replays" / f) for f in args.compare}
    if args.json:
        report = render_json(alerts, results, fingerprint=stamp, judge=args.judge)
        print(json.dumps(report, indent=1, ensure_ascii=False))
    else:
        print(render(alerts, results, fingerprint=stamp, judge=judge_key, compare=compare), end="")
    return 0


def _judge_key(config: VidetteConfig) -> str:
    vlm = config.understanding.vlm
    if vlm.backend is VlmBackend.cloud and vlm.cloud is not None:
        return f"cloud:{vlm.cloud.resolved_model}"
    local = f"local:{Path(vlm.local.model).name}"
    route = config.understanding.judge
    if route.two_judges and vlm.cloud is not None:
        both = "candidates both" if route.mode == "compare" else "candidates"
        return f"{local}, {both} cloud:{vlm.cloud.resolved_model}, {route.decides} decides"
    return local


def _stderr(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


__all__ = ["RatedAlert", "run"]
