# Operations, safety and troubleshooting

## Safety and persistence

- **DRY-RUN by default:** fresh installs start with no joins and no additions. Private invite links stay *pending* until live mode is enabled; pending targets are resolved automatically afterwards.
- **User-controlled mode switch:** `/mode on` (with confirmation), `/mode off`, the LIVE button in `/setup`, or `python -m app.cli mode on --confirm|off` toggles real actions for the running process and persists to `.env` immediately - no restart or manual file editing needed. The CLI refuses `mode on` without `--confirm`. Turning it off is always immediate.
- **Consent and source authorization (required):** collection and migration refuse to start until at least one registered source has been explicitly authorized (`authorize-source <ref> --basis "<evidence>"`) and active member consents exist (`record-consent <user_id> --evidence "<evidence>"`). Collection skips any sender without an active consent; migration queues only consenting members and re-checks consent immediately before each invite. These commands are intentionally CLI-only local operations, so the Telegram bot cannot authorize collection or consent by itself. Revoking consent (`revoke-consent`) or authorization (`revoke-source`) immediately blocks further collection/migration for that person/source.
- **Ownership check:** with `OWNED_TARGET_ONLY=true` (default), migration requires at least one connected account to administer the target.
- **Anti-flood:** global and per-account delays with jitter, hourly/daily quotas, and permanent skips for privacy-restricted/deactivated users. On `FloodWait`, `SlowModeWait` or `PeerFlood` the account is put in cooldown and the running stage stops immediately; there is no retry loop or automatic account rotation to continue a restricted operation. Resume later after the cooldown expires.
- **Resumable:** SQLite in WAL mode stores accounts, chats, members, consents, backups, jobs, and job items. Interrupted migrations resume on the next `/migrate` or `/run`; `pause`/`resume`/`stop` survive restarts.
- **Logs and local files:** console and rotating file logs redact phone numbers, `API_HASH`, bot tokens, and every invite-link form (including `joinchat` and `c/<id>/<hash>`). `.env`, sessions, `data/state.db` (with its WAL/SHM sidecars), and logs are restricted to the current OS user (POSIX `0600`/`0700` / Windows NTFS owner-only ACL with `(OI)(CI)` inheritance). Protection fails closed: if the owner-only ACL/permission cannot be applied and verified, the operation stops with an error instead of writing secrets to an unprotected path. Existing `.env` is re-protected at startup.
- **Data minimization and retention:** only public profile fields needed for migration (user ID, username, name, activity score, source chat IDs) and activity events are stored - never phone numbers or message contents. `MEMBER_RETENTION_DAYS` (default 90) is applied automatically at every startup (bot, CLI or wizard) and after each collection. The purge removes expired members together with their events, consents, related job items/log entries, old pending links, old terminal jobs and expired managed backups. For deletion requests use `python -m app.cli purge-member <user_id> --yes` (removes the member, events, job items, consents, related activity-log entries and all managed backups); `purge-members --older-than N --yes` applies the retention purge with a custom age. Both commands preview counts unless `--yes` is passed. Deleting a member permanently stops that person from being collected or invited again until a new consent is recorded.
- **Backups:** `python -m app.cli backup [path]` writes a WAL-consistent copy confined to the database directory, applies owner-only permissions before and after copying, verifies `PRAGMA integrity_check`, records the backup in the `backups` table, and deletes partial files on failure. Backup files contain the same local member data and are removed by retention/erasure. Never copy the database or a backup to a shared or cloud-synced folder.
- **Session export and credentials:** `export-session <phone> --out <path>` writes a `StringSession` only to an owner-only file (never to stdout and no longer persisted in the database); treat that file like a password. CLI output masks phone numbers and hides bot tokens/API hashes.
- **Installer supply chain:** both installers install the exact dependency set from `requirements.lock` with `--require-hashes`; `install.bat` downloads a pinned, SHA-256-verified `uv` and a managed Python 3.12, and `install.sh` requires Python 3.12+ and runs with `umask 077`. The standalone exe is built from audited sources only (the build refuses secrets or author identity in `app/`) and can print its third-party notices with `--licenses`.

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
- The standalone `.exe` build is a self-contained single file built from `app/` + locale catalogs + third-party notices after a source scan that refuses anything resembling a real secret or author identity; no `.env`, sessions, database, logs or real account data are included. It is a PyInstaller bundle: Python bytecode is extractable, so treat it as obfuscation, not DRM.

## Known limitations and remaining risks

- The standalone exe is self-signed for local testing; until it is signed with a CA-issued OV/EV code-signing certificate, Windows SmartScreen and some antivirus engines will warn about an unknown publisher.
- Consent is only as reliable as the evidence the operator records locally; the application cannot verify a person's real-world consent. Operators must follow Telegram's Terms of Service and applicable privacy law (e.g. GDPR) and keep the evidence they enter.
- Local backups and exported session files are protected only by OS permissions; anyone who controls the same OS user account or the disk can read them. Use full-disk encryption and do not sync the program folder to cloud storage.
- The installer/self-hosted Python path downloads packages from PyPI and checks them against the hashes in `requirements.lock`; the standalone exe is rebuilt on the publisher's machine and its integrity depends on the publisher's build machine and signing key.
