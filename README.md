# Telegram Member Manager

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Tests: unittest](https://img.shields.io/badge/tests-unittest-brightgreen.svg)](tests/)

A self-hosted Telegram member manager: connect one or more user accounts (Telethon/MTProto), collect active members from source-group message history, and migrate them into a target group you administer under strict rate limits. Control it from a private aiogram 3 bot or the CLI.

> **Use only with groups and members you are permitted to manage.** Adding people without consent may breach Telegram's Terms of Service and lead to account restrictions. The application ships in **DRY-RUN** mode (`ENABLE_REAL_ACTIONS=false`) and never joins or adds anyone until you explicitly enable live actions.

## Contents

- [Quick start](#quick-start)
- [What you need](#what-you-need)
- [How it works](#how-it-works)
- [Bot commands](#bot-commands)
- [CLI](#cli)
- [Configuration](#configuration)
- [Safety and persistence](#safety-and-persistence)
- [Languages](#languages)
- [VS Code diagrams](#vs-code-diagrams)
- [Development](#development)
- [Troubleshooting](#troubleshooting)
- [Security](#security)
- [License](#license)

## Quick start

### Windows (no Python installation required)

1. Download the repository (**Code → Download ZIP**) or `git clone` it.
2. Double-click **`install.bat`** and pick a language (`1–29` or a code).
3. On first run the installer fetches the official Astral `uv` 0.14.0 binary (pinned, SHA-256 verified), installs a private Python 3.12, creates `.venv`, installs dependencies, writes `.env`, and starts the guided wizard.

No system Python, PATH edits, or administrator rights are needed.

### macOS / Linux

```bash
./install.sh          # prompts for a language
```

### Windows standalone `.exe` (double-click, no Python or ZIP extraction)

Build once with `python tools/build_exe.py` → `dist/MemberManager.exe` (≈8 MB). Copy only that `.exe` to any folder and double-click it:

1. It extracts the public application files into a `MemberManager\` folder next to the `.exe` (never overwriting your `.env`, sessions, or database).
2. On first run it launches `install.bat`: choose a language, then `uv` (SHA-256 verified) installs a private Python 3.12 and the wizard guides you through Telegram credentials. Internet is needed only for this first bootstrap.
3. Later runs start the bot directly.

No credentials, `.env`, sessions, or chat data are embedded in the binary. The build script audits the exact payload and refuses to compile if anything resembling a real secret is found. Antivirus tools may flag unsigned PyInstaller binaries; building locally from source avoids trusting a third-party release.

### Code signing (optional)

`python tools/sign_exe.py --pfx path\to\cert.pfx` applies a SHA-256 Authenticode signature with an RFC 3161 timestamp and verifies the chain with `signtool /pa`. Set the certificate password in the `MM_SIGNING_PASSWORD` environment variable — never pass it as an argument or store it in git. A genuine **OV/EV code-signing certificate from a trusted CA** is required for Windows to show a trusted publisher; `signtool.exe` is fetched from Microsoft's pinned, SHA-256-verified `Microsoft.Windows.SDK.BuildTools` NuGet package.

`python tools/sign_exe.py --self-signed` creates a local throwaway certificate and timestamped signature for testing only: the signature is cryptographically valid, but Windows still flags the publisher as untrusted. Certificate files (`*.pfx`, `*.cer`) and `.tools/` are git-ignored.

### Finish in Telegram

The wizard collects `API_ID`/`API_HASH`, `BOT_TOKEN`, `ADMIN_IDS`, your local login code, and optional source/target groups. Every value is validated in place and written only to local `.env`; secrets are masked while typing and never echoed back. **DRY-RUN is enforced throughout setup** — it ends with a read-only collection preview.

```bash
.\run.bat             # Windows
python -m app         # macOS / Linux
```

Send `/start` and `/setup` to your bot in Telegram. To re-run the wizard later:

```bash
.\.venv\Scripts\python.exe -m app.cli setup --lang fa    # Windows
.venv/bin/python -m app.cli setup --lang en              # macOS / Linux
```

> Telegram requires three credentials you must obtain yourself: Core API app (`API_ID`/`API_HASH`), a BotFather token, and the login code for your own account, entered **in your local terminal**. No installer can bypass them.

## What you need

| Item | Where to get it |
|---|---|
| `API_ID` + `API_HASH` | [my.telegram.org/apps](https://my.telegram.org/apps) → **Development Tools → Create application** |
| `BOT_TOKEN` | [@BotFather](https://t.me/BotFather) → `/newbot` |
| `ADMIN_IDS` (your numeric user ID) | [@userinfobot](https://t.me/userinfobot) |
| Connected user account(s) | Your own Telegram account(s), already in private source groups or able to join via invite link |

Manual setup requires Python 3.11+; `install.bat` provides its own Python 3.12 on Windows.

## How it works

```mermaid
flowchart TD
    B["Control bot (aiogram 3)<br/>admin-only"] --> O["Orchestrator"]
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

Pipeline: **join sources → collect active members → migrate to target**. Stages can run separately (`collect`, `migrate`) or together (`run`). Collection scans message history incrementally using a persisted per-chat cursor; it avoids `iter_participants`, which is restricted on large chats.

## Bot commands

| Command | Purpose |
|---|---|
| `/start`, `/help` | Status and help |
| `/setup` | Guided button menu (check state, add source, set target, preview, go-live steps) |
| `/addsource <link or ID>` | Register/join a source (`@name`, `t.me/...`, invite link, or numeric ID) |
| `/settarget <link or ID>` | Set your own target group |
| `/collect [days]` / `/migrate [limit]` / `/run [limit]` | Run a pipeline stage / full pipeline |
| `/status`, `/report` | Job progress, member stats, summary |
| `/pause`, `/resume`, `/stop` | Control a running job |
| `/accounts`, `/sources`, `/target` | Inspect state |
| `/lang <code>` | Change bot language (saved per admin) |
| `/mode [on\|off]` | Switch LIVE / DRY-RUN at runtime (`on` asks for confirmation; hidden from the `/` menu) |

Only `ADMIN_IDS` can control the bot. The `/` autocomplete menu is English (14 commands); replies and buttons follow the chosen language.

## CLI

```text
python -m app.cli setup [--lang <code>]                        # guided wizard
python -m app.cli login <phone> [--session-string "<STRING>"]  # interactive login
python -m app.cli export-session <phone>                       # portable session
python -m app.cli list-accounts                                # account status
python -m app.cli add-source <ref> [--no-join]                 # register source
python -m app.cli set-target <ref>                             # set target
python -m app.cli collect [--days N] [--wait]                  # collect
python -m app.cli migrate [--limit N] [--wait]                 # migrate
python -m app.cli run [--limit N] [--wait]                     # full pipeline
python -m app.cli mode [on|off|status]                         # LIVE / DRY-RUN toggle
python -m app.cli pause | resume | stop                        # job control
python -m app.cli backup [path]                                # WAL-consistent DB backup
python -m app.cli purge-member <user_id> [--yes]               # hard-delete one member
python -m app.cli purge-members [--older-than N] [--yes]       # hard-delete stale members
python -m app.cli status | check | reset-db --yes | bot        # ops
```

`--wait` blocks until the job finishes (useful in scripts). For headless use, export a `StringSession` and pass it to `login`. `purge-member` and `purge-members` only preview what would be deleted unless `--yes` is given.

## Configuration

Copy `.env.example` to `.env` (or let the wizard create it). Key settings:

| Variable | Default | Meaning |
|---|---|---|
| `API_ID`, `API_HASH` | *required* | Telegram Core credentials |
| `BOT_TOKEN` | *required* | Control bot token |
| `ADMIN_IDS` | *required* | Comma-separated numeric user IDs |
| `ENABLE_REAL_ACTIONS` | `false` | `false` = DRY-RUN; `true` = real joins/additions |
| `OWNED_TARGET_ONLY` | `true` | Require a connected account to administer the target |
| `DB_PATH`, `SESSION_DIR`, `LOG_DIR` | `data/state.db`, `sessions`, `logs` | Local state paths |
| `COLLECT_LOOKBACK_DAYS` | `30` | History scan window |
| `JOIN_DELAY_SECONDS`, `ADD_DELAY_SECONDS` | `25`, `6` | Global anti-flood pacing |
| `MAX_ADDS_PER_ACCOUNT_PER_HOUR` / `_DAY` | `20`, `80` | Per-account quotas |
| `MEMBER_RETENTION_DAYS` | `90` | Purge member profiles/events/job items not seen for N days (`0` = keep until manual purge) |

See `.env.example` for the full list (scan caps, jitter, `PeerFlood` cooldown, `FloodWait` threshold, log level).

## Safety and persistence

- **DRY-RUN by default:** fresh installs start with no joins and no additions. Private invite links stay *pending* until live mode is enabled; pending targets are resolved automatically afterwards.
- **User-controlled mode switch:** `/mode on` (with confirmation), `/mode off`, the LIVE button in `/setup`, or `python -m app.cli mode on|off` toggles real actions for the running process and persists to `.env` immediately — no restart or manual file editing needed. Turning it off is always immediate.
- **Ownership check:** with `OWNED_TARGET_ONLY=true` (default), migration requires at least one connected account to administer the target.
- **Anti-flood:** global and per-account delays with jitter, hourly/daily quotas, `FloodWait` handling, `PeerFlood` cooldowns with handoff between accounts, and permanent skips for privacy-restricted/deactivated users.
- **Resumable:** SQLite in WAL mode stores accounts, chats, members, jobs, and job items. Interrupted migrations resume on the next `/migrate` or `/run`; `pause`/`resume`/`stop` survive restarts.
- **Logs and local files:** console and rotating file logs redact phone numbers, `API_HASH`, bot tokens, and every invite-link form (including `joinchat` and `c/<id>/<hash>`); `.env`, sessions, `data/state.db`, and logs are restricted to the current OS user (POSIX `0600` / Windows NTFS owner-only ACL).
- **Data minimization and retention:** only public profile fields needed for migration (user ID, username, name, activity score, source chat IDs) and activity events are stored — never phone numbers or message contents. Members whose last source activity and initial collection are both older than `MEMBER_RETENTION_DAYS` (default 90) are purged automatically at bot startup and after each collection, together with their events and related job items. For deletion requests use `python -m app.cli purge-member <user_id> --yes`; `purge-members --older-than N --yes` removes records older than N days. Both commands preview counts unless `--yes` is passed.

## Languages

29 complete catalogs in `app/locales/` (131 keys each) cover the installer, wizard, bot replies/buttons, and errors: `en`, `fa`, `ar`, `tr`, `de`, `fr`, `es`, `it`, `pt`, `nl`, `pl`, `uk`, `hi`, `ur`, `bn`, `id`, `ms`, `th`, `vi`, `zh`, `ja`, `ko`, `sw`, `he`, `el`, `hy`, `fi`, `da`, `no`. Dutch, French, and German include Belgium/Switzerland labels. Russian is intentionally excluded.

Bot `/start` defaults to Persian (`fa`); switch with `/lang <code>` or the 🌐 button in `/setup`. Verify catalogs with `python -m app.i18n check`.

## VS Code diagrams

Generated Mermaid sources are committed under `docs/`: `module_graph.mmd`, `flow.mmd`, and `ARCHITECTURE.md`. Open `docs/ARCHITECTURE.md` in VS Code with the recommended **Markdown Preview Mermaid Support** extension (offered via `.vscode/extensions.json`), or run the **Generate Mermaid graphs** task after code changes (`python tools/gen_graph.py`).

## Development

```bash
python -m unittest discover -s tests -v    # full test suite
python tools/build_exe.py                  # build dist/MemberManager.exe (needs pyinstaller==6.22.3)
```

Layout: `app/` (core package — `cli.py`, `bot.py`, `runtime.py`, `orchestrator.py`, `account_manager.py`, `joiner.py`, `collector.py`, `migrator.py`, `db.py`, `control.py`, `rate_limiter.py`, `config.py`, `i18n.py`, `logging_setup.py`, `permissions.py`, `safety.py`, `session_lock.py`, `setup_wizard.py`, `locales/`), `tests/`, `docs/`, `tools/gen_graph.py`, `tools/exe_launcher.py`, `tools/build_exe.py`, `tools/sign_exe.py`, `install.bat`, `install.sh`, `run.bat`.

**One process per session file (enforced):** each account's Telethon session is guarded by an OS-level lock (Windows named mutex / POSIX `flock`). If the bot already owns a session, a CLI command or second bot instance skips that account with a clear "session is already in use" warning instead of risking `database is locked` or session corruption; the lock is released automatically when the owning process stops (including crashes).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `MISSING OR PLACEHOLDER` credentials | Fill real values from my.telegram.org / @BotFather. |
| `Too many attempts. Please try again later.` | `my.telegram.org` throttled your number; wait before retrying. |
| `account is NOT authorized` | Re-run `python -m app.cli login <phone>`; ensure no other process holds the session. |
| `Session is already in use by another process` | Another bot/CLI owns this session; stop it first. The account is skipped, not marked broken. |
| `No eligible account available` | Accounts are on cooldown or hit quota; inspect `/accounts`. |
| `ChatAdminRequiredError` | The acting account needs "Add members" permission in the target. |
| `Unsupported chat reference` | Use `https://t.me/...`, `@username`, or a numeric ID (6+ digits). |

## Security

Never share `BOT_TOKEN`, `API_HASH`, login codes, 2FA passwords, or `.session` files. Local login prompts are for your terminal only. `.env`, `.session*`, `sessions/`, `logs/`, and `data/*.db*` are git-ignored; no telemetry or cloud services are used. Run only on a machine you control.

## License

[MIT](LICENSE)
