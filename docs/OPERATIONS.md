# Operations, safety and troubleshooting

## Safety and persistence

- **DRY-RUN by default:** fresh installs start with no joins and no additions. Private invite links stay *pending* until live mode is enabled; pending targets are resolved automatically afterwards.
- **User-controlled mode switch:** `/mode on` (with confirmation), `/mode off`, the LIVE button in `/setup`, or `python -m app.cli mode on|off` toggles real actions for the running process and persists to `.env` immediately — no restart or manual file editing needed. Turning it off is always immediate.
- **Ownership check:** with `OWNED_TARGET_ONLY=true` (default), migration requires at least one connected account to administer the target.
- **Anti-flood:** global and per-account delays with jitter, hourly/daily quotas, `FloodWait` handling, `PeerFlood` cooldowns with handoff between accounts, and permanent skips for privacy-restricted/deactivated users.
- **Resumable:** SQLite in WAL mode stores accounts, chats, members, jobs, and job items. Interrupted migrations resume on the next `/migrate` or `/run`; `pause`/`resume`/`stop` survive restarts.
- **Logs and local files:** console and rotating file logs redact phone numbers, `API_HASH`, bot tokens, and every invite-link form (including `joinchat` and `c/<id>/<hash>`); `.env`, sessions, `data/state.db`, and logs are restricted to the current OS user (POSIX `0600` / Windows NTFS owner-only ACL).
- **Data minimization and retention:** only public profile fields needed for migration (user ID, username, name, activity score, source chat IDs) and activity events are stored — never phone numbers or message contents. Members whose last source activity and initial collection are both older than `MEMBER_RETENTION_DAYS` (default 90) are purged automatically at bot startup and after each collection, together with their events and related job items. For deletion requests use `python -m app.cli purge-member <user_id> --yes`; `purge-members --older-than N --yes` removes records older than N days. Both commands preview counts unless `--yes` is passed.
- **Backups:** `python -m app.cli backup [path]` writes a WAL-consistent copy of the database and verifies its integrity. Backup files contain the same local member data and must be protected like `data/state.db`.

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

- Secrets live **only** in local `.env`, Telethon session files and `data/state.db` — all git-ignored.
- Bot/CLI error messages use `safe_error()` (reason code only), never raw exception bodies.
- The standalone `.exe` build audits its exact payload and refuses to embed anything resembling a real secret; no `.env`, sessions, database or logs are included.
