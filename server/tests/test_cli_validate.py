"""`vidette validate`: a config whose secrets are `${VAR}`s checks out with the env file
the service reads, and the values never reach the output."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from vidette.__main__ import main

TOKEN = "123456789:test-token-not-a-real-one-0000000"
CONFIG = """\
storage:
  media_dir: {root}/media
  database: {root}/vidette.db
notifications:
  telegram:
    token: ${{VIDETTE_TELEGRAM_BOT_TOKEN}}
    allowed_chats: ${{VIDETTE_TELEGRAM_ALLOWED_CHATS}}
"""


@pytest.fixture
def clean_env() -> object:
    names = ("VIDETTE_TELEGRAM_BOT_TOKEN", "VIDETTE_TELEGRAM_ALLOWED_CHATS")
    for name in names:
        os.environ.pop(name, None)
    yield
    for name in names:
        os.environ.pop(name, None)


def test_validate_reads_the_env_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], clean_env: object
) -> None:
    config = tmp_path / "serve.yaml"
    config.write_text(CONFIG.format(root=tmp_path))
    assert main(["validate", str(config)]) == 1
    assert "VIDETTE_TELEGRAM_BOT_TOKEN" in capsys.readouterr().out

    env = tmp_path / "telegram.env"
    env.write_text(f"VIDETTE_TELEGRAM_BOT_TOKEN={TOKEN}\nVIDETTE_TELEGRAM_ALLOWED_CHATS=1001\n")
    env.chmod(0o600)
    assert main(["validate", str(config), "--env-file", str(env)]) == 0
    out = capsys.readouterr().out
    assert "is valid" in out and TOKEN not in out


def test_validate_refuses_a_missing_env_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], clean_env: object
) -> None:
    config = tmp_path / "serve.yaml"
    config.write_text(CONFIG.format(root=tmp_path))
    assert main(["validate", str(config), "--env-file", str(tmp_path / "nope.env")]) == 2
    assert "error:" in capsys.readouterr().err
