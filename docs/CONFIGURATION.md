# Configuration

Copy `.env.example` to `.env` (or let the wizard create it). `.env` is the authoritative configuration for a self-hosted deployment: values there take precedence over stale shell variables, so `/mode off` and other in-app changes persist immediately. `.env` is git-ignored and restricted to the current OS user.

## Required credentials

| Variable | Default | Meaning |
|---|---|---|
| `API_ID` | *required* | Telegram Core API app ID from [my.telegram.org/apps](https://my.telegram.org/apps) → **Development Tools → Create application** |
| `API_HASH` | *required* | Telegram Core API app hash (same page) |
| `BOT_TOKEN` | *required* | Control bot token from [@BotFather](https://t.me/BotFather) → `/newbot` |
| `ADMIN_IDS` | *required* | Comma-separated numeric Telegram user IDs allowed to control the bot (get yours from [@userinfobot](https://t.me/userinfobot)) |
| Connected user account(s) | — | Your own Telegram account(s), already in private source groups or able to join via invite link |

Manual setup requires Python 3.12+; `install.bat` provides its own Python 3.12 on Windows. Dependencies are installed from the hash-pinned `requirements.lock` (`--require-hashes`). Telegram requires these credentials to be obtained by you; no installer can bypass them, and login codes are entered only in your local terminal.

## Safety

| Variable | Default | Meaning |
|---|---|---|
| `ENABLE_REAL_ACTIONS` | `false` | `false` = DRY-RUN (no joining / no adding members, read-only preview); `true` = execute real actions |
| `OWNED_TARGET_ONLY` | `true` | Require a connected account to administer the target group |

## Paths

| Variable | Default | Meaning |
|---|---|---|
| `DB_PATH` | `data/state.db` | SQLite database (WAL mode) |
| `SESSION_DIR` | `sessions` | Telethon `.session` files |
| `LOG_DIR` | `logs` | Rotating redacted log files |

## Collection

| Variable | Default | Meaning |
|---|---|---|
| `COLLECT_LOOKBACK_DAYS` | `30` | Default history scan window (must be positive) |
| `MIN_MESSAGES` | `1` | Minimum messages a user must have in a source chat to qualify |
| `MAX_MESSAGES_PER_CHAT` | `50000` | Upper bound on messages scanned per chat |
| `MAX_ACTIVE_PER_SOURCE` | `0` | Cap on active members kept per source (`0` = unlimited) |
| `JOIN_ALL_ACCOUNTS_TO_SOURCES` | `false` | `true` = every account joins every source |
| `SKIP_BOTS` | `true` | Ignore bot accounts |
| `SKIP_CHANNEL_POSTS` | `true` | Ignore channel post authors |

## Rate limiting / anti-flood

| Variable | Default | Meaning |
|---|---|---|
| `JOIN_DELAY_SECONDS` | `25` | Global delay between join operations |
| `ADD_DELAY_SECONDS` | `6` | Global delay between add operations |
| `PER_ACCOUNT_ADD_DELAY_SECONDS` | `12` | Minimum gap per account |
| `MAX_ADDS_PER_ACCOUNT_PER_HOUR` | `20` | Hourly per-account quota |
| `MAX_ADDS_PER_ACCOUNT_PER_DAY` | `80` | Daily per-account quota |
| `JITTER_SECONDS` | `3` | Random extra delay |
| `PEER_FLOOD_COOLDOWN_SECONDS` | `1800` | Cooldown applied to an account after `PeerFlood`; the running stage stops (no handoff/rotation) |
| `FLOOD_WAIT_MAX_SLEEP` | `600` | Retry delay for a pending migration item when a `FloodWait` exceeds this value (the job stops either way) |
| `WORKER_CONCURRENCY` | `1` | Reserved; not read by the current pipeline (worker concurrency is fixed at one) |

## Data retention

| Variable | Default | Meaning |
|---|---|---|
| `MEMBER_RETENTION_DAYS` | `90` | Purge expired members (profiles, events, consents, related job items, activity-log entries and managed backups) plus old pending links and terminal jobs older than N days (`0` = keep until manual purge) |

Automatic purge runs at every application startup (bot, CLI or wizard) and after each collection. `purge-member` and `purge-members` are described in [USAGE.md](USAGE.md#cli).

## Runtime

| Variable | Default | Meaning |
|---|---|---|
| `LOG_LEVEL` | `INFO` | Log verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |

## Example file

`.env.example` documents every variable with inline comments; copy it and replace the placeholders. Placeholder values (`API_ID=123456`, `API_HASH=0123...`, `BOT_TOKEN=123456789:AAF...`) are rejected at runtime until replaced with real credentials.
