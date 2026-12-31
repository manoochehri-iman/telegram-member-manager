# Telegram Member Manager

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Tests: unittest](https://img.shields.io/badge/tests-unittest-brightgreen.svg)](tests/)

A self-hosted Telegram member manager: connect one or more user accounts (Telethon/MTProto), collect active members from source-group message history, and migrate them into a target group you administer under strict rate limits. Control it from a private aiogram 3 bot or the CLI.

> **Use only with groups and members you are permitted to manage.** Collection requires an explicitly authorized source chat, and only members with an active, recorded consent are stored and invited. The application ships in **DRY-RUN** mode (`ENABLE_REAL_ACTIONS=false`) and never joins or adds anyone until you explicitly enable live actions. When Telegram returns a flood/peer limit, the running stage stops; no retry loop or account rotation is used to bypass it.

## Highlights

- **Multi-account Telethon pool** with per-session OS locks (Windows named mutex / POSIX `flock`).
- **Incremental collection** from source-group message history with a persisted per-chat cursor (no `iter_participants`).
- **Resumable migration** into your own target group, with pause/resume/stop that survive restarts.
- **Anti-flood controls:** global and per-account delays with jitter, hourly/daily quotas, and an immediate stop of the running stage on `FloodWait`, `SlowModeWait` or `PeerFlood` - no retry or account rotation to continue a restricted operation.
- **Admin-only control bot + full CLI:** guided setup wizard, live job status, `/start` help in 29 languages.
- **Safe by default:** DRY-RUN default, `OWNED_TARGET_ONLY=true`, confirmation before `/mode on` (the CLI also requires `--confirm`), masked secrets.
- **Privacy-first:** explicit source authorization and per-member consent registry, redacted logs, owner-only file permissions that fail closed, confined and integrity-checked backups, automatic retention purge (members, consents, logs, jobs, pending links, managed backups), and hard-delete commands.

## Quick start

### Windows (no Python installation required)

1. Download the repository (**Code → Download ZIP**) or `git clone` it.
2. Double-click **`install.bat`** and pick a language (`1–29` or a code).
3. The installer fetches the official Astral `uv` 0.14.0 binary (pinned, SHA-256 verified), installs a private Python 3.12, creates `.venv`, installs the hash-pinned dependencies from `requirements.lock` (`--require-hashes`), writes `.env`, and starts the guided wizard.

No system Python, PATH edits, or administrator rights are needed.

### macOS / Linux

```bash
./install.sh          # prompts for a language
```

### Windows standalone `.exe` (single file)

Copy `dist/standalone/MemberManager.exe` (~20.5 MB) to an empty folder and double-click it. It is fully self-contained (Python, dependencies, app, 29 locale catalogs and third-party notices): it shows a language picker, runs the guided wizard on first use, then starts the control bot. No installer and no system Python are needed, and no source files are extracted next to the executable. Local state (`.env`, `sessions/`, `data/`, `logs/`) is stored next to the executable. `MemberManager.exe --selftest` checks the bundle, `MemberManager.exe --licenses` prints the third-party license notices, and other CLI arguments are forwarded (`MemberManager.exe --help`). No credentials, `.env`, sessions, or chat data are embedded. The build is self-signed for local testing only, so Windows SmartScreen may warn until it is signed with a CA-issued code-signing certificate. See [Standalone exe and code signing](docs/DEVELOPMENT.md#standalone-exe-and-code-signing).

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

Manual setup requires Python 3.12+; `install.bat` provides its own Python 3.12 on Windows.

## How it works

Pipeline: **join sources → authorize source + record consent → collect active members → migrate to target**. Stages can run separately (`collect`, `migrate`) or together (`run`). Collection scans message history incrementally using a persisted per-chat cursor.

Before any collection you must authorize the source chat (`authorize-source <ref> --basis "<permission evidence>"`) and record each member's explicit consent (`record-consent <user_id> --evidence "<opt-in evidence>"`). Without an authorized source and active consent records, collection and migration refuse to start; members without consent are skipped, and consent is re-checked immediately before each invite. See [docs/USAGE.md](docs/USAGE.md) and [docs/OPERATIONS.md](docs/OPERATIONS.md).

## Code signing (optional)

`tools/sign_exe.py` applies a SHA-256 Authenticode signature with an RFC 3161 timestamp: pass a certificate with `--pfx` and set `MM_SIGNING_PASSWORD` in the environment. A trusted OV/EV **code-signing certificate** is required for Windows SmartScreen trust; `--self-signed` creates a local test signature whose publisher stays untrusted.

## Documentation

| Document | Contents |
|---|---|
| [docs/USAGE.md](docs/USAGE.md) | Bot commands, CLI reference, setup re-run, languages |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Full environment-variable reference and paths |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | Safety model, persistence, retention, security, troubleshooting |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Tests, project layout, exe build/signing, session lock, diagrams |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Generated Mermaid pipeline/module diagrams and security boundaries |

## Security

Never share `BOT_TOKEN`, `API_HASH`, login codes, 2FA passwords, or `.session` files. Local login prompts are for your terminal only. `.env`, `.session*`, `sessions/`, `logs/`, and `data/*.db*` are git-ignored; no telemetry or cloud services are used. Run only on a machine you control. Full details: [docs/OPERATIONS.md](docs/OPERATIONS.md#security).

## License

The project is released under the [MIT License](LICENSE). Third-party components distributed with the program are listed, with their full license texts, in [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt) (also printable from the standalone executable with `--licenses`).
