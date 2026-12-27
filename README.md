# Telegram Member Manager

A Python-based control panel for managing and analyzing Telegram group members using **multiple user accounts** and a **Telegram bot command interface**.

## What it does

1. **Connect multiple accounts**: each user account is logged in with its own session (local `.session` file or portable `StringSession`). The account pool tracks status, quotas, and cooldowns per account.
2. **Join source groups**: joins source groups via public usernames or private invite links (`t.me/+...`) using available accounts.
3. **Collect active members**: identifies active users by scanning message history (not by dumping the full member list). Scanning is **incremental (cursor-based)**, deduplicated, and stores activity scores in SQLite.
4. **Migrate members to a target group**: runs a resumable migration job that distributes adds across accounts with rate limiting, quota control, and error handling.

---

## Architecture

```
┌────────────────────────────┐
│  Telegram Control Bot      │  aiogram 3 (admin-only)
│  /collect /migrate /run... │
└─────────────┬──────────────┘
              │ Job
┌─────────────▼──────────────┐
│      Orchestrator          │
│  Joiner → Collector →      │
│         Migrator           │
└──┬──────────┬──────────┬───┘
   │          │          │
┌──▼───┐  ┌───▼───┐  ┌───▼────┐
│Acc #1│  │Acc #2 │  │Acc #N  │  Telethon (MTProto)
└──┬───┘  └───┬───┘  └───┬────┘
   └──────────┼───────────┘
        ┌─────▼─────┐     ┌──────────────────┐
        │ RateLimiter│     │ SQLite (WAL)     │
        │ Global+Per │     │ accounts/chats/  │
        │  Account   │     │ members/jobs/    │
        └───────────┘     │ job_items/logs   │
                          └──────────────────┘
```

---

## Setup

### 1) Prerequisites
- **API_ID / API_HASH**: sign in at <https://my.telegram.org> (this is *Telegram Core*, not Telegram Web), open **Development Tools** (formerly "API development tools") and create an app; copy `App api_id` and `App api_hash`.
- **BOT_TOKEN**: create a bot via `@BotFather`.
- **ADMIN_IDS**: your numeric Telegram user ID (e.g. from `@userinfobot`).
- Phone numbers for the user accounts you want to connect.

### 2) Install dependencies

With `uv` (recommended):
```powershell
uv venv .venv --python 3.11
uv pip install -r requirements.txt
```

Or with pip:
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 3) Configure `.env`
```powershell
copy .env.example .env
```
Edit `.env` and fill in real values.

> **Safety note:** `ENABLE_REAL_ACTIONS` defaults to `false`. In this mode the system runs as a **DRY RUN** (no real joins/adds). Set it to `true` only after verifying your setup.

### 4) Add user accounts
```powershell
.\.venv\Scripts\python.exe -m app.cli login +1234567890
```
Enter the Telegram login code (and 2FA password if enabled). Repeat for each account.

To export a session for deployment:
```powershell
.\.venv\Scripts\python.exe -m app.cli export-session +1234567890
.\.venv\Scripts\python.exe -m app.cli login +1234567890 --session-string "<STRING>"
```

### 5) Run
```powershell
.\.venv\Scripts\python.exe -m app
```
Or:
```powershell
.\run.bat
```

---

## Bot commands

| Command | Description |
|---|---|
| `/start`, `/help` | Help and current mode (LIVE / DRY-RUN) |
| `/accounts` | Accounts, connection status, quotas, and flood cooldowns |
| `/sources` | Source groups + last scan/cursor |
| `/target` | Current target group |
| `/addsource <link>` | Register/join a source group |
| `/settarget <link>` | Set the target group (validates admin ownership) |
| `/collect [days]` | Collect active members from recent message history |
| `/migrate [limit]` | Migrate collected members to the target |
| `/run [limit]` | Full pipeline: join → collect → migrate |
| `/status` | Current job progress and member stats |
| `/pause` / `/resume` / `/stop` | Control execution without stopping the bot |
| `/report` | Summary report |

## CLI commands

```powershell
python -m app.cli check                      # validate config and connections
python -m app.cli add-source @group_link     # add a source
python -m app.cli set-target @target_group   # set target
python -m app.cli collect --days 30 --wait   # collect and wait
python -m app.cli migrate --limit 50 --wait  # migrate 50 members
python -m app.cli run --wait                 # full pipeline
python -m app.cli status
```

---

## Telegram limits & safeguards

| Limit / risk | Mitigation |
|---|---|
| **FloodWait** | Handled explicitly (`flood_sleep_threshold=0`): the account goes on cooldown, the item is rescheduled, and other accounts continue. |
| **PeerFlood** | Long account cooldown (`PEER_FLOOD_COOLDOWN_SECONDS`) and immediate handoff to another account. |
| **Per-account quotas** | Sliding hourly/daily counters in SQLite (`MAX_ADDS_PER_ACCOUNT_PER_HOUR` / `DAY`) + global/per-account delays + jitter. |
| **User privacy restrictions** | Errors like `UserPrivacyRestrictedError`, `UserNotMutualContactError`, `InputUserDeactivatedError` are marked as permanent skips (no retry loops). |
| **Member list access limits** | Active members are extracted from message history instead of `iter_participants` (more practical and lower risk). |
| **Target group permissions** | `OWNED_TARGET_ONLY=true` requires at least one connected account to be an admin of the target group. |
| **Interruptions / restarts** | Jobs and job items are persisted in SQLite; `/migrate` or `/run` resumes an incomplete job for the same target. `pause / resume / stop` are available. |
| **Private links during DRY-RUN** | Links registered before live mode are stored as pending and resolved automatically after `ENABLE_REAL_ACTIONS=true`. |
| **Duplicate scans** | `UNIQUE(user_id, chat_id, message_id)` and per-chat cursors prevent reprocessing. |

> **Important:** Adding users to groups without consent may violate Telegram policies and can lead to account restrictions or bans. The default rate settings are conservative; aggressive values are not recommended.

---

## Project structure

```
app/
├── __main__.py        # bot entrypoint
├── cli.py             # CLI + account login
├── runtime.py         # app lifecycle
├── config.py          # typed settings (pydantic-settings)
├── logging_setup.py   # console + rotating file logs
├── models.py          # domain models
├── db.py              # SQLite (WAL) persistence
├── rate_limiter.py    # global/per-account pacing
├── account_manager.py # account pool, quotas, error classification
├── joiner.py          # group joining
├── collector.py       # active member collection
├── migrator.py        # resumable migration worker
├── orchestrator.py    # pipeline orchestration & job control
└── bot.py             # Telegram control panel (aiogram)
config/
└── settings.example.json
tests/
├── test_db.py
├── test_flows.py
├── test_parsing.py
└── test_rate_limiter.py
```

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Troubleshooting

- **`No eligible account available`**: accounts are on cooldown or hit hourly/daily quotas; check `/accounts`.
- **`account is NOT authorized`**: run `python -m app.cli login <phone>` again.
- **`Target chat error: ChatAdminRequiredError`**: the acting account must be a target-group admin with "Add members" permission.
- **`Long FloodWait`**: wait for the reported cooldown; jobs are resumable.
