---
name: vidette-setup
description: Install and configure Vidette, a self-hosted layer that judges home camera clips against alert rules written in plain language with a local or cloud vision model and alerts in Telegram. Use when the user asks to install, set up or configure Vidette on their own Mac or Linux machine, with one camera that speaks RTSP. The user types every secret (camera password, bot token, API keys) into files themselves; the agent never reads them.
---

# Set up Vidette

You are helping the user run [Vidette](https://github.com/baadev/vidette) at home: a
recorder keeps clips from their camera, a vision model judges each clip against rules the
user wrote in plain words, and the alerts that matter arrive in Telegram with buttons.
This skill follows the command-line path of the README's quickstart
(`README.md`, "Your own camera, without Frigate"); when a step here and the docs in the
checkout disagree, the docs in the checkout win, and say so.

Status: Vidette's `v0.2` line is a development line. Tell the user that once, plainly, at
the start. Do not promise accuracy: no figure exists for their camera until they label
clips (`docs/eval.md`).

## Ground rules

- **Never truncate a file that may already hold a secret.** Create secret files with
  `touch` and `chmod 600`, as below, never with `>` or `install /dev/null`: a second run
  of this skill must not wipe a working setup.
- **Secrets stay with the user.** The camera's RTSP address (it holds the password), the
  Telegram bot token and any cloud API key go into files the user fills in an editor:
  `~/.config/vidette/rtsp-url`, `~/.config/vidette/telegram.env`, a key file. Give them
  the commands; do not write, `cat`, `grep`, `source`, copy or print these files, and do
  not ask for the values in chat. If the user pastes a secret into the chat anyway, do not
  repeat it; tell them to rotate it (BotFather `/revoke`, the camera's password, the
  provider's key page) once setup works.
- **Vidette's own commands are safe to run**: they read the files and scrub what they
  print (`vidette collect --check` shows `rtsp://***@host`, `vidette telegram check`
  prints counts, not ids or the token). If any output shows a secret anyway, stop and say
  so.
- **No scanning the network.** Ask the user for the camera's IP address.
- **Ask before anything heavy or lasting**: installing system packages, pulling a
  multi-gigabyte model, `npm ci`, installing launchd agents or services, opening the web
  app beyond `127.0.0.1`.
- **The cloud judge is opt-in.** It sends camera frames to the vendor. Offer it only after
  explaining that, and only if the user chooses it.
- **The user creates the admin account** in the browser. There are no default
  credentials; never put a password in a config file.
- Write only inside the checkout, `~/.config/vidette/` (the config, not the secret files)
  and the data folder (default `~/vidette-data/`).

## 0. Ask first

Ask these in one message, then plan with the answers:

1. Mac or Linux? How much free disk and memory? (A local 7B vision model wants about
   8 GB of free memory and ~6 GB of disk; clips want 15 GB or more.)
2. The camera: brand and model, battery (wakes on motion) or mains-powered (streams all
   the time), its IP address, and whether RTSP is already on with a username and password.
3. Where the judge runs: a local model on this machine (Ollama), an OpenAI-compatible
   server elsewhere on their network, or a cloud model (frames leave the house; costs
   money per call).
4. Telegram: who should get alerts (just them, or a household chat)? Russian or English
   messages?
5. What should wake them at night, what should only show up in the evening digest, and
   what never matters (passers-by, cats, couriers...)? Their words become the policy.

## 1. Tools

Check, and report what is missing:

```bash
git --version; uv --version; ffmpeg -version | head -1; node --version   # Node 20 or newer
```

Missing ones on a Mac: `brew install uv ffmpeg node` (ask first). On Linux, uv's own
installer (https://docs.astral.sh/uv/) and the distribution's ffmpeg and Node 20+.

## 2. The checkout, and a run without a camera

Ask where to put it (default: the home folder), then:

```bash
git clone -b v0.2 https://github.com/baadev/vidette && cd vidette/server
uv sync --locked
uv run vidette eval ../datasets/synthetic-sample
```

The eval prints a table for four baselines on five synthetic entries; its numbers mean
nothing, it proves the install works. Run every later `uv run vidette ...` from
`vidette/server`.

## 3. The judge

- **Local (Ollama):** if Ollama is missing, point to https://ollama.com. Then, with the
  user's yes (several GB): `ollama pull qwen2.5vl:7b`, and check
  `curl -s http://localhost:11434/v1/models` lists it. Vidette never downloads models.
- **Another machine:** its OpenAI-compatible `base_url` and model name go into the config
  as `understanding.vlm.local`.
- **Cloud:** read `docs/vlm.md` ("Configure") and `docs/cloud-judge.md` with the user:
  what leaves the house, prices, the daily cap. The key goes into a file the user fills:
  `touch ~/.config/vidette/<provider>.key && chmod 600 ~/.config/vidette/<provider>.key && ${EDITOR:-nano} ~/.config/vidette/<provider>.key`,
  or a `KEY=VALUE` line in `telegram.env` referenced as `${VAR}` in the config. The
  `anthropic` preset also needs `uv sync --locked --extra anthropic`.

## 4. The camera's address

The user enables RTSP in the camera's app if it is off (`docs/collect.md`, "Setup";
battery Eufy cameras: `docs/cameras/eufy.md`). Give them these commands to run in their
own terminal (in Claude Code they can type `! ` before a command):

```bash
mkdir -p ~/.config/vidette
touch ~/.config/vidette/rtsp-url && chmod 600 ~/.config/vidette/rtsp-url
${EDITOR:-nano} ~/.config/vidette/rtsp-url     # one line: rtsp://USER:PASSWORD@IP:554/path
```

Then check it, picking a short camera name such as `porch`:

```bash
uv run vidette collect ~/vidette-data/porch --camera porch --check
```

A battery camera may be asleep: ask the user to walk in front of it and run the check
again. Do not change the camera's settings yourself.

## 5. The Telegram bot

1. The user creates a bot with @BotFather (`/newbot`) and puts the token into the env
   file themselves:

   ```bash
   mkdir -p ~/.config/vidette
   touch ~/.config/vidette/telegram.env && chmod 600 ~/.config/vidette/telegram.env
   ${EDITOR:-nano} ~/.config/vidette/telegram.env   # VIDETTE_TELEGRAM_BOT_TOKEN=<token>
   ```

2. Everyone who should get alerts writes any message to the bot (in a group, mentions
   it). Then:

   ```bash
   uv run vidette telegram --env-file ~/.config/vidette/telegram.env chats
   ```

   It prints the chat ids and a ready `VIDETTE_TELEGRAM_ALLOWED_CHATS=...` line. The user
   adds that line to `telegram.env` in the editor. Topics are optional
   (`docs/telegram.md`, "Set up").

## 6. The config

Write `~/.config/vidette/serve.yaml` from the answers, following the README's example
(step 3 of its camera quickstart) and `deploy/config.example.yaml` for any other key:

- `storage` and `clip_folders` under the data folder, one folder per camera;
- `understanding.vlm` with the chosen backend;
- one policy with `levels` (`critical` / `elevated` / `none`) whose `description` and
  scenarios are the user's own words from step 0. Keep scenarios short and concrete
  ("someone tries the door handle"), not lists of objects. Read the scenarios back to the
  user before saving;
- `notifications.telegram` with `token: ${VIDETTE_TELEGRAM_BOT_TOKEN}` and
  `allowed_chats: ${VIDETTE_TELEGRAM_ALLOWED_CHATS}`, `language: ru` or `en`.

Secrets appear only as `${VAR}` references. Then:

```bash
uv run vidette validate ~/.config/vidette/serve.yaml --env-file ~/.config/vidette/telegram.env
uv run vidette telegram --config ~/.config/vidette/serve.yaml \
    --env-file ~/.config/vidette/telegram.env check
```

Fix every error; read the warnings to the user (for example `unless_known` without known
people).

## 7. Run it

With the user's yes for `npm ci` (downloads the web app's packages):

```bash
(cd ../web && npm ci && npm run build)
```

Two long-running processes. Ask the user to start them in two terminals of their own, or
run them in the background if your harness supports that and the user agrees:

```bash
VIDETTE_WEB_DIST="$PWD/../web/dist" uv run vidette serve --host 127.0.0.1 \
    --config ~/.config/vidette/serve.yaml --env-file ~/.config/vidette/telegram.env

uv run vidette collect ~/vidette-data/porch --camera porch --early 8s \
    --prune-oldest --max-size 15GB --serve-config ~/.config/vidette/serve.yaml
```

Add `--continuous` to `collect` for a mains-powered camera that streams all the time.
The user opens http://127.0.0.1:8642 and creates the admin account.

When the first clip lands in `~/vidette-data/porch/clips/`, send one test alert:

```bash
uv run vidette telegram --config ~/.config/vidette/serve.yaml \
    --env-file ~/.config/vidette/telegram.env try ~/vidette-data/porch/clips/<clip>.mp4
```

## 8. Keeping it running (optional, ask first)

On a Mac, `deploy/macos/` has launchd templates for `serve` and `collect`; each file's
header says how to fill it in (from the checkout's root) and how to load, stop and read
its log. Install them only with the user's yes. On Linux, Vidette ships no service unit
yet: say so, and suggest the user's own systemd unit only if they ask.

## Done when

- `vidette validate` says the config is valid and `vidette telegram check` names the bot;
- `vidette collect --check` reaches the camera, and clips appear in the folder;
- the test alert arrived in Telegram and its buttons answer;
- the user knows where to change the rules (`serve.yaml`, then restart `serve`) and that
  the 👍/👎 buttons teach the labels `vidette eval` measures with (`docs/telegram.md`).

Stuck: `docs/getting-started.md` (troubleshooting), `docs/collect.md`,
`docs/telegram.md`, or an issue at https://github.com/baadev/vidette/issues.
