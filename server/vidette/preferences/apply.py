"""Apply: one `digest_only` rule written into a policy of the config file (ADR-0033).

Only ever on the household's tap (Telegram's Apply under a suggestion) or a command.
The file is edited as text, so its comments and layout stay as they were:

1. a copy of the file is kept next to it, `<name>.bak-<YYYYmmdd-HHMMSS>-preference`
   (same permissions);
2. the rule goes in as one line under the policy's `digest_only:` (created right under
   the policy's `- name:` line when missing);
3. the new text must parse, validate as a whole config (with the process's environment,
   as at start) and contain the rule where it was put; otherwise the file is left as it
   was and the error says why;
4. it replaces the file atomically. The caller logs it and keeps the record.

A file whose policies or `digest_only` are written in a flow style (`[...]`, `{...}`)
is not edited: the error says to add the rule by hand.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from collections.abc import Mapping
from pathlib import Path

import yaml

from vidette.core.config import DigestRuleConfig, validate_config_text

BACKUP_SUFFIX = "preference"


class ApplyError(Exception):
    """The rule could not be written; the file is as it was. The message says why."""


def rule_line(rule: DigestRuleConfig) -> str:
    """The rule as one YAML flow mapping, the way a person would write it."""
    data = rule.model_dump(mode="json", exclude_none=True)
    if data.get("cameras") == "all":
        data.pop("cameras")
    parts = []
    for key, value in data.items():
        parts.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
    return "{" + ", ".join(parts) + "}"


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _meaningful(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith("#")


def _policy_span(lines: list[str], policy: str) -> tuple[int, int, int]:
    """(the policy's `- name:` line, the line after its block, its item indent)."""
    top = next((i for i, line in enumerate(lines) if re.match(r"^policies:\s*(#.*)?$", line)), None)
    if top is None:
        raise ApplyError("no block-style `policies:` section in the config: edit it by hand")
    name_re = re.compile(rf"^(\s*)- name:\s*['\"]?{re.escape(policy)}['\"]?\s*(#.*)?$")
    for index in range(top + 1, len(lines)):
        line = lines[index]
        if _meaningful(line) and _indent(line) == 0:
            break  # the next top-level section
        found = name_re.match(line.rstrip("\r\n"))
        if found:
            item_indent = len(found.group(1))
            end = next(
                (
                    i
                    for i in range(index + 1, len(lines))
                    if _meaningful(lines[i]) and _indent(lines[i]) <= item_indent
                ),
                len(lines),
            )
            return index, end, item_indent
    raise ApplyError(f"policy '{policy}' is not in the config as `- name: {policy}`")


MARKER = "# rules applied from suggestions (ADR-0033)"


def insert_rule(text: str, policy: str, rule: DigestRuleConfig) -> str:
    """The config text with the rule added to `policy` (see the module docs)."""
    lines = text.splitlines(keepends=True)
    start, end, item_indent = _policy_span(lines, policy)
    key_indent = item_indent + 2
    newline = "\r\n" if lines[start].endswith("\r\n") else "\n"
    key_re = re.compile(rf"^ {{{key_indent}}}digest_only:\s*(.*)$")
    for index in range(start + 1, end):
        found = key_re.match(lines[index].rstrip("\r\n"))
        if not found:
            continue
        rest = found.group(1).split("#", 1)[0].strip()
        if rest == "[]":
            lines[index] = " " * key_indent + "digest_only:" + newline
            rest = ""
        if rest:
            raise ApplyError(
                f"policy '{policy}': digest_only is written inline; add the rule by hand"
            )
        last = index
        item = key_indent + 2
        for inner in range(index + 1, end):
            line = lines[inner]
            if not _meaningful(line):
                continue
            if _indent(line) <= key_indent:
                break
            if line.lstrip().startswith("- ") and last == index:
                item = _indent(line)
            last = inner
        lines.insert(last + 1, " " * item + "- " + rule_line(rule) + newline)
        return "".join(lines)
    added = [
        " " * key_indent + "digest_only:  " + MARKER + newline,
        " " * (key_indent + 2) + "- " + rule_line(rule) + newline,
    ]
    lines[start + 1 : start + 1] = added
    return "".join(lines)


def remove_rule_text(text: str, policy: str, rule: DigestRuleConfig) -> str:
    """The config text without the line `insert_rule` added for this rule; the
    `digest_only:` key goes too when Vidette added it and nothing is left under it."""
    lines = text.splitlines(keepends=True)
    start, end, _item_indent = _policy_span(lines, policy)
    wanted = "- " + rule_line(rule)
    found = next((i for i in range(start + 1, end) if lines[i].strip() == wanted), None)
    if found is None:
        raise ApplyError("the rule is not in the config any more (edited by hand?)")
    del lines[found]
    end -= 1
    for index in range(start + 1, end):
        if lines[index].strip().startswith("digest_only:") and MARKER in lines[index]:
            own = _indent(lines[index])
            below = []
            for line in lines[index + 1 : end]:
                if not _meaningful(line):
                    continue
                if _indent(line) <= own:
                    break
                below.append(line)
            if not below:
                del lines[index]
            break
    return "".join(lines)


def _landed(text: str, policy: str, rule: DigestRuleConfig) -> bool:
    raw = yaml.safe_load(text) or {}
    policies = raw.get("policies") if isinstance(raw, Mapping) else None
    found = next(
        (p for p in policies or [] if isinstance(p, Mapping) and p.get("name") == policy), None
    )
    rules = found.get("digest_only") if isinstance(found, Mapping) else None
    if not isinstance(rules, list) or not rules:
        return False
    try:
        return any(DigestRuleConfig.model_validate(r) == rule for r in rules)
    except ValueError:
        return False


def add_rule(
    path: Path,
    policy: str,
    rule: DigestRuleConfig,
    *,
    env: Mapping[str, str] | None = None,
    now: float | None = None,
) -> Path:
    """Write the rule into the config file at `path`; returns the backup's path.
    Raises ApplyError (the file untouched) when it cannot be done safely."""
    text = _read(path)
    updated = insert_rule(text, policy, rule)
    try:
        if not _landed(updated, policy, rule):
            raise ApplyError("the edited file does not hold the rule where it was put")
    except yaml.YAMLError as exc:
        raise ApplyError(f"the edited file would not parse: {exc}") from exc
    return _write(path, updated, env=env, now=now)


def remove_rule(
    path: Path,
    policy: str,
    rule: DigestRuleConfig,
    *,
    env: Mapping[str, str] | None = None,
    now: float | None = None,
) -> Path:
    """Take a rule `add_rule` wrote back out of the file; returns the backup's path."""
    text = _read(path)
    updated = remove_rule_text(text, policy, rule)
    try:
        if _landed(updated, policy, rule):
            raise ApplyError("the rule is still in the edited file")
    except yaml.YAMLError as exc:
        raise ApplyError(f"the edited file would not parse: {exc}") from exc
    return _write(path, updated, env=env, now=now)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ApplyError(f"cannot read {path.name}: {exc}") from exc


def _write(path: Path, updated: str, *, env: Mapping[str, str] | None, now: float | None) -> Path:
    report = validate_config_text(updated, env if env is not None else dict(os.environ))
    if not report.valid:
        raise ApplyError("the edited config would not be valid: " + "; ".join(report.errors)[:500])
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    backup = path.with_name(f"{path.name}.bak-{stamp}-{BACKUP_SUFFIX}")
    number = 2
    while backup.exists():  # two changes in one second: never overwrite a copy
        backup = path.with_name(f"{path.name}.bak-{stamp}-{BACKUP_SUFFIX}-{number}")
        number += 1
    try:
        shutil.copy2(path, backup)
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(updated, encoding="utf-8")
        shutil.copymode(path, tmp)
        tmp.replace(path)
    except OSError as exc:
        raise ApplyError(f"cannot write {path.name}: {exc}") from exc
    return backup
