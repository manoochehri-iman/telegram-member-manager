# Telegram Member Manager

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Tests: unittest](https://img.shields.io/badge/tests-unittest-brightgreen.svg)](tests/)

A self-hosted Python control panel for **multi-account Telegram group management**. It connects one or more Telegram user accounts (MTProto via Telethon), collects **active members** from source-group message history, and performs **rate-limited, resumable member migration** into a target group you administer. A private **aiogram 3 bot** provides the command interface.

> **Ethical & legal notice:** Only use this tool with groups and members you have a legitimate reason and permission to manage. Adding people to groups without their consent may violate Telegram's Terms of Service and can result in account restrictions or bans. The default configuration is intentionally conservative and starts in **DRY-RUN** mode.

---

## Contents

- [Features](#features)
- [Guided setup (recommended)](#guided-setup-recommended)
- [How it works](#how-it-works)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [Configuration](#configuration)
- [Quick start](#quick-start)
- [Bot commands](#bot-commands)
- [CLI reference](#cli-reference)
- [Safety and rate limiting](#safety-and-rate-limiting)
- [Persistence and resumability](#persistence-and-resumability)
- [Operational notes](#operational-notes)
- [Tests](#tests)
- [Project structure](#project-structure)
- [Troubleshooting](#troubleshooting)
- [Security](#security)
- [License](#license)

---

## Features

- **Multi-account pool** — each Telegram user account uses its own local `.session` file or portable `StringSession`, with per-account status, quotas, and cooldowns.
- **Flexible source references** — public usernames (`@name`, `https://t.me/name`), private invite links (`https://t.me/+...`, `https://t.me/joinchat/...`), or numeric chat IDs for private groups without an invite link.
- **Active-member collection** — scans recent message history incrementally with a persisted per-chat cursor. Deduplicated by `UNIQUE(user_id, chat_id, message_id)`, with activity scoring, bot filtering, and channel-post filtering. Avoids `iter_participants`, which is restricted on large chats.
- **Resumable migration** — adds collected members to the target group through durable SQLite job queues, with automatic pause/resume/stop and handoff between accounts on flood errors.
- **Global + per-account rate limiting** — configurable delays, jitter, hourly/daily quotas, `FloodWait` handling, and `PeerFlood` cooldowns.
- **Ownership safeguard** — with `OWNED_TARGET_ONLY=true` (default), at least one connected account must administer the target group before migration can run.
- **DRY-RUN by default** — `ENABLE_REAL_ACTIONS=false` performs no joins and no member additions until you explicitly enable live execution.
- **Admin bot + CLI** — multilingual control bot for day-to-day operation and a full CLI for automation and unattended runs.
- **29-language UI** — complete catalogs in `app/locales/*.json` for the installer, guided wizard, bot messages/buttons, errors and help. Default bot language is Persian (`fa`); change it anytime with `/lang <code>`. Dutch, French and German (including Belgium/Switzerland labels) are included; Russian is intentionally excluded.
- **No system Python required on Windows** — `install.bat` downloads a pinned, SHA-256-verified `uv` bootstrapper and installs a private Python 3.12 automatically.

---

## How it works

```mermaid
flowchart TD
    B["Control bot (aiogram 3)<br/>admin-only commands"] --> O["Orchestrator"]
    C["CLI (app.cli)"] --> O
    O --> J["Joiner<br/>resolve / join sources"]
    O --> L["Collector<br/>incremental history cursor"]
    O --> M["Migrator<br/>resumable job worker"]
    J --> P["Account pool (Telethon MTProto)<br/>Acc #1 ... Acc #N"]
    L --> P
    M --> P
    M --> R["Rate limiter<br/>global + per-account"]
    O --> D[("SQLite WAL<br/>accounts / chats / members<br/>jobs / job_items")]
    R --> D
    P --> D
```

Pipeline stages: **Join sources → Collect active members → Migrate to target**. Each stage can be run independently (`collect`, `migrate`) or together (`run`).

---

## Guided setup (recommended)

New to Python or Telegram API setup? Use the one-click installer + guided wizard instead of editing `.env` by hand. The installer, wizard and bot all support the same **29 languages** (choose a number `1–29` or a code such as `fa`, `en`, `nl`, `fr`, `de`).

### Windows (no Python installation needed)

1. Download this repository (**Code → Download ZIP**, extract it) or `git clone` it.
2. Double-click **`install.bat`** and choose your language.
3. On first run the installer downloads the official Astral `uv` 0.14.0 bootstrapper (pinned and SHA-256 verified), installs a private Python 3.12, creates `.venv`, installs dependencies, creates `.env`, and starts the wizard. No system Python, PATH changes or administrator rights are needed.

### macOS / Linux

```bash
./install.sh         # prompts for a language (number or code)
```

### What the wizard asks (and links directly to each page)

| Step | What you need | Where to get it |
|---|---|---|
| 1 | `API_ID` + `API_HASH` | [my.telegram.org/apps](https://my.telegram.org/apps) → **Development Tools → Create application** |
| 2 | `BOT_TOKEN` | [@BotFather](https://t.me/BotFather) → `/newbot` (verified live via `getMe`) |
| 3 | `ADMIN_IDS` (your numeric Telegram ID) | [@userinfobot](https://t.me/userinfobot) |
| 4 | Your phone number | Login code is entered **locally in your terminal** — never shared with anyone |
| 5 | Source group + your own target group | `@username`, invite link, or numeric ID (optional; can be added later in the bot) |

Every value is validated immediately and saved safely into `.env`. Secrets are hidden while typing and are **never printed back** to the terminal or to any chat. **`ENABLE_REAL_ACTIONS=false` is enforced throughout setup** — the wizard finishes with a read-only collection preview showing how many active members were found, without adding anyone.

You can re-run it at any time:

```bash
.\.venv\Scripts\python.exe -m app.cli setup --lang fa   # Windows
.venv/bin/python -m app.cli setup --lang de             # macOS / Linux
```

### Continue inside Telegram

Start the bot with `run.bat` (Windows) or `python -m app`, then send **`/start`** and **`/setup`** to your bot. The `/setup` button menu guides you step by step:

1. Check accounts / source / target / active-member count
2. Add a source group
3. Set your own target group
4. Run a read-only collection preview
5. See the exact instructions for switching to LIVE mode

> **Telegram requires three credentials** (`API_ID`/`API_HASH`, a BotFather token, and your own login code). No tool can bypass these, but the installer and wizard reduce setup to copying three values and confirming each step. Only **you** can enable real actions by explicitly setting `ENABLE_REAL_ACTIONS=true` in `.env` and restarting.

---

## Prerequisites

1. **Python 3.11+** (only for manual installation; `install.bat` on Windows installs its own portable Python 3.12 automatically)
2. **Telegram API credentials** (`API_ID`, `API_HASH`):
   - Sign in at <https://my.telegram.org> — this is *Telegram Core*, not Telegram Web or Telegram Desktop.
   - Open **Development Tools** (formerly "API development tools") and create an application.
   - Copy `App api_id` and `App api_hash`.
3. **A control bot** created with [`@BotFather`](https://t.me/BotFather) (`/newbot`) — copy its token into `BOT_TOKEN`.
4. **Your numeric Telegram user ID** for `ADMIN_IDS` (for example from [`@userinfobot`](https://t.me/userinfobot)).
5. **Phone number(s)** of the Telegram user account(s) you will connect. These accounts must already be members of any private source group, or able to join it via invite link.

---

## Installation

> **Non-developers:** scroll up to [Guided setup (recommended)](#guided-setup-recommended) and run `install.bat` (Windows) or `./install.sh` (macOS / Linux). The manual steps below are for users who prefer configuring everything themselves.

```bash
git clone https://github.com/manoochehri-iman/telegram-member-manager.git
cd telegram-member-manager
```

Create a virtual environment and install dependencies:

```bash
# Windows (PowerShell)
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Alternatively, install the package metadata with `pip install -e .` (see `pyproject.toml`).

On Windows you can also launch the bot with `.\run.bat`.

---

## Configuration

Copy the example file and fill in real values:

```bash
copy .env.example .env     # Windows
cp .env.example .env       # macOS / Linux
```

| Variable | Description | Default |
|---|---|---|
| `API_ID`, `API_HASH` | Telegram Core API credentials | *required* |
| `BOT_TOKEN` | Control bot token from `@BotFather` | *required* |
| `ADMIN_IDS` | Comma-separated numeric Telegram user IDs allowed to control the bot | *required* |
| `ENABLE_REAL_ACTIONS` | `false` = DRY-RUN (safe preview); `true` = execute real actions | `false` |
| `OWNED_TARGET_ONLY` | Require a connected account to administer the target group | `true` |
| `DB_PATH`, `SESSION_DIR`, `LOG_DIR` | Local state paths | `data/state.db`, `sessions`, `logs` |
| `COLLECT_LOOKBACK_DAYS` | Message-history scan window | `30` |
| `MIN_MESSAGES`, `MAX_MESSAGES_PER_CHAT` | Activity threshold and scan cap | `1`, `50000` |
| `MAX_ACTIVE_PER_SOURCE` | Per-source member cap (`0` = unlimited) | `0` |
| `SKIP_BOTS`, `SKIP_CHANNEL_POSTS` | Exclude bot accounts / channel posts | `true`, `true` |
| `JOIN_DELAY_SECONDS`, `ADD_DELAY_SECONDS`, `PER_ACCOUNT_ADD_DELAY_SECONDS` | Anti-flood pacing | `25`, `6`, `12` |
| `MAX_ADDS_PER_ACCOUNT_PER_HOUR`, `MAX_ADDS_PER_ACCOUNT_PER_DAY` | Per-account quotas | `20`, `80` |
| `JITTER_SECONDS` | Random extra delay | `3` |
| `PEER_FLOOD_COOLDOWN_SECONDS` | Cooldown after `PeerFlood` | `1800` |
| `FLOOD_WAIT_MAX_SLEEP` | Sleep up to this many seconds; longer waits pause the account | `600` |
| `LOG_LEVEL` | Logging verbosity | `INFO` |

`.env` is git-ignored; never commit real credentials, session files, or the database.

---

## Quick start

### 1. Validate configuration

```bash
python -m app.cli check
```

Expected output once configured:

```text
API_ID/API_HASH: OK
BOT_TOKEN: OK
ADMIN_IDS: [123456789]
mode: DRY-RUN
accounts: 1 online: 1
target: NOT SET
```

### 2. Log in a user account

```bash
python -m app.cli login +989123456789
```

Enter the Telegram login code (and 2FA password if enabled) **in your own terminal**. Repeat for additional accounts. Sessions are stored under `sessions/`.

For headless deployment, export and re-import a portable session string:

```bash
python -m app.cli export-session +989123456789
python -m app.cli login +989123456789 --session-string "<STRING>"
```

### 3. Start the control bot

```bash
python -m app
```

Open a chat with your bot in Telegram and send `/start`. You should see `🔒 DRY-RUN` and the command list.

### 4. Register sources and target

In the bot chat:

```text
/addsource https://t.me/+invite_hash
/addsource @public_group
/addsource 1234567890
/settarget @your_target_group
```

The target group **must be administered by at least one connected account** when live mode is enabled.

> In DRY-RUN, private invite links are stored as *pending* (no join is performed), and public links are resolved read-only when possible. Pending links are resolved automatically after live mode is enabled.

### 5. Preview, then enable live execution

While `ENABLE_REAL_ACTIONS=false`, `/collect [days]` and `/migrate [limit]` run without joining groups or adding anyone. Once you are satisfied with the configuration, set `ENABLE_REAL_ACTIONS=true` in `.env`, restart the process, and run the pipeline in stages:

```bash
python -m app.cli add-source https://t.me/+invite_hash   # join source
python -m app.cli collect --days 30 --wait               # read-only collection
python -m app.cli status                                 # review member count
python -m app.cli migrate --limit 5 --wait               # small live batch first
```

---

## Bot commands

| Command | Description |
|---|---|
| `/start`, `/help` | Help and current mode (`LIVE` / `DRY-RUN`) |
| `/setup` | Step-by-step guided onboarding menu (buttons) |
| `/accounts` | Accounts, connection status, quotas, flood cooldowns |
| `/sources` | Registered source groups and scan cursors |
| `/target` | Current target group |
| `/addsource <link or ID>` | Register/join a source group |
| `/settarget <link or ID>` | Set the target group (validates admin in live mode) |
| `/collect [days]` | Collect active members from recent message history |
| `/migrate [limit]` | Migrate collected members to the target |
| `/run [limit]` | Full pipeline: join → collect → migrate |
| `/status` | Current job progress and member statistics |
| `/pause` / `/resume` / `/stop` | Control a running job without stopping the bot |
| `/report` | Summary report |
| `/lang <code>` | Switch bot language (e.g. `fa`, `en`, `nl`, `fr`, `de`), saved per admin |

Only users listed in `ADMIN_IDS` can issue commands. The `/` autocomplete menu is always English (14 commands), while every bot reply and button follows the selected language.

---

## CLI reference

```text
python -m app.cli setup [--lang <code>]                        # guided wizard (29 language codes)
python -m app.cli login <phone> [--session-string "<STRING>"]  # interactive account login
python -m app.cli list-accounts                                # account status
python -m app.cli export-session <phone>                       # export StringSession
python -m app.cli add-source <link or ID> [--no-join]          # register/join a source
python -m app.cli set-target <link or ID>                      # set target group
python -m app.cli collect [--days N] [--wait]                  # collect active members
python -m app.cli migrate [--limit N] [--wait]                 # migrate members
python -m app.cli run [--limit N] [--wait]                     # full pipeline
python -m app.cli status                                       # current state and last job
python -m app.cli check                                        # validate config and connectivity
python -m app.cli reset-db --yes                               # delete local state
python -m app.cli bot                                          # run bot + workers
```

`--wait` blocks until the asynchronous job finishes, which is convenient for scripts and cron jobs.

---

## Safety and rate limiting

| Risk | Mitigation |
|---|---|
| `FloodWait` / `SlowModeWait` | `flood_sleep_threshold=0`; short waits are slept, longer waits pause the account and reschedule remaining items. |
| `PeerFlood` | Account is placed on `PEER_FLOOD_COOLDOWN_SECONDS` cooldown and work hands off to another account. |
| Per-account quotas | Sliding hourly/daily counters in SQLite plus global and per-account delays with jitter. |
| Privacy restrictions | `UserPrivacyRestrictedError`, `UserNotMutualContactError`, `InputUserDeactivatedError` are permanent skips (no retry loops). |
| Target permissions | `OWNED_TARGET_ONLY=true` verifies admin rights on the target before migration. |
| Duplicate processing | `UNIQUE(user_id, chat_id, message_id)` and per-chat cursors. |

> The default pacing is deliberately conservative. Do not lower delays or raise quotas aggressively.

---

## Persistence and resumability

State lives in a local SQLite database in **WAL mode** (`data/state.db` by default): accounts, chats, pending links, members, activity events, jobs, job items, flags, and events log. If the process is interrupted, an incomplete migration job for the same target is resumed on the next `/migrate` or `/run`. `pause`, `resume`, and `stop` are persisted as flags so control is not lost across restarts.

---

## Operational notes

- **One process per session file.** Do not run the bot and a CLI command against the same `.session` file simultaneously — Telethon's session database can report `database is locked`. Stop the bot before running CLI commands, or run CLI-only deployments.
- **Numeric chat IDs** work for private groups that have no invite link (`parse_chat_link` accepts `-?\d{6,}`); the account must already be a member. Resolve the ID from your dialogs or with a Telegram client.
- **Windows consoles** may default to `cp1252`; the CLI reconfigures stdout/stderr to UTF-8 so Persian messages and status symbols print correctly.
- **DRY-RUN does not join chats.** Private invites stay pending until live mode is enabled; this is intentional so a dry run has zero side effects.
- **No cloud services required** beyond the Telegram API; everything else is local.

---

## Language support

There are 29 complete, key-for-key catalogs in `app/locales/` (124 keys each): `en`, `fa`, `ar`, `tr`, `de`, `fr`, `es`, `it`, `pt`, `nl`, `pl`, `uk`, `hi`, `ur`, `bn`, `id`, `ms`, `th`, `vi`, `zh`, `ja`, `ko`, `sw`, `he`, `el`, `hy`, `fi`, `da`, `no`. German, French and Dutch labels explicitly mention Germany/Switzerland/Belgium where relevant. Russian is intentionally not included.

- Installer: choose a language at the very start (`install.bat` / `install.sh`).
- Guided CLI wizard: `python -m app.cli setup --lang <code>`.
- Bot: `/start` defaults to Persian (`fa`); use `/lang <code>` or the 🌐 Language button inside `/setup` to switch. The choice is saved per admin in the local SQLite database.
- Validate all catalogs at any time: `python -m app.i18n check`.

## Architecture diagrams in VS Code

Mermaid diagrams are generated from the Python source and committed under `docs/`:

- `docs/module_graph.mmd` — module dependency graph
- `docs/flow.mmd` — setup / collect / migrate pipeline
- `docs/ARCHITECTURE.md` — human-readable overview embedding both diagrams

Open `docs/ARCHITECTURE.md` in VS Code with the recommended **Markdown Preview Mermaid Support** extension (offered automatically via `.vscode/extensions.json`), or run the **Generate Mermaid graphs** VS Code task (`.vscode/tasks.json`) to regenerate them after code changes:

```bash
python tools/gen_graph.py
```

---

## Tests

```bash
python -m unittest discover -s tests -v
```

38 unit and integration tests cover configuration validation, parsing, database persistence, rate limiting, secret redaction, 29-language catalog completeness, setup flows, and end-to-end job flows with mocked Telegram clients.

---

## Project structure

```text
app/
├── __init__.py           # package marker
├── __main__.py           # bot entrypoint
├── cli.py                # CLI administration and interactive login
├── runtime.py            # shared lifecycle container
├── config.py             # typed settings and placeholder validation (pydantic-settings)
├── logging_setup.py      # redacting console + rotating file logging
├── i18n.py               # 29-language catalog loader and CLI
├── locales/              # 29 JSON UI catalogs (124 keys each)
├── setup_wizard.py       # multilingual guided first-run wizard
├── models.py             # domain models and timestamp helpers
├── db.py                 # SQLite WAL persistence
├── rate_limiter.py       # global/per-account pacing and quotas
├── account_manager.py    # account pool, session handling, error classification
├── joiner.py             # chat reference parsing and joining
├── collector.py          # incremental active-member collection
├── migrator.py           # resumable migration worker
├── orchestrator.py       # pipeline orchestration and job control
└── bot.py                # aiogram 3 control panel
config/
└── settings.example.json # example config reference
tests/
├── test_config.py
├── test_db.py
├── test_flows.py
├── test_i18n.py
├── test_parsing.py
├── test_rate_limiter.py
├── test_security.py
└── test_setup.py
.vscode/                   # recommended VS Code extension & graph task
docs/                      # generated Mermaid graphs + ARCHITECTURE.md
tools/gen_graph.py         # Mermaid graph generator
.env.example               # documented environment template
install.bat                # Windows one-click installer (bundles Python via uv)
install.sh                 # macOS / Linux guided installer
pyproject.toml             # package metadata
requirements.txt           # runtime dependencies
run.bat                    # Windows launcher
```

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `API_ID/API_HASH: MISSING OR PLACEHOLDER` | Fill in real credentials from <https://my.telegram.org> → **Development Tools**. |
| `Too many attempts. Please try again later.` | `my.telegram.org` throttled your number; wait before retrying (hours up to 24h). |
| `No eligible account available` | Accounts are on cooldown or reached hourly/daily quota; inspect `/accounts`. |
| `account is NOT authorized` / `account #1 failed to connect` | Re-run `python -m app.cli login <phone>`; ensure no other process holds the same session. |
| `Could not find the input entity for ...` | Entity cache was empty; run `/collect` again (dialogs are refreshed automatically). |
| `Target chat error: ChatAdminRequiredError` | The acting account needs the "Add members" admin permission in the target group. |
| `Long FloodWait` | Wait out the cooldown; jobs resume automatically. |
| `Unsupported chat reference` | Use `https://t.me/...`, `@username`, or a numeric chat ID (6+ digits). |

---

## Security

- Never share `BOT_TOKEN`, `API_HASH`, login codes, 2FA passwords, or `.session` files. The interactive login prompts are meant for your local terminal only.
- `.env`, `.session*`, `sessions/`, `logs/`, and `data/*.db*` are excluded by `.gitignore`.
- Run the bot only on a machine you control; the database and sessions contain Telegram credentials.

---

## License

Released under the [MIT License](LICENSE).
