# Usage

Day-to-day control happens through the private Telegram bot or the CLI. Both use the same local database and accounts.

## Bot commands

| Command | Purpose |
|---|---|
| `/start`, `/help` | Status and help |
| `/setup` | Guided button menu (check state, add source, set target, preview, go-live steps) |
| `/addsource <link or ID>` | Register/join a source (`@name`, `t.me/...`, invite link, or numeric ID) |
| `/settarget <link or ID>` | Set your own target group |
| `/collect [days]` / `/migrate [limit]` / `/run [limit]` | Run a pipeline stage / full pipeline (requires an authorized source and recorded member consents) |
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
python -m app.cli export-session <phone> --out <path>          # write scope to an owner-only file
python -m app.cli list-accounts                                # account status (masked)
python -m app.cli add-source <ref> [--no-join]                 # register source
python -m app.cli authorize-source <ref> --basis "<evidence>"  # allow collection from a source
python -m app.cli revoke-source <ref>                          # stop collection from a source
python -m app.cli record-consent <user_id> --evidence "<evidence>"  # record explicit member consent
python -m app.cli revoke-consent <user_id>                     # withdraw consent (blocks collection/migration)
python -m app.cli list-consents                                # list active consents
python -m app.cli set-target <ref>                             # set target
python -m app.cli collect [--days N] [--wait]                  # collect (needs authorized source + consents)
python -m app.cli migrate [--limit N] [--wait]                 # migrate (consenting members only)
python -m app.cli run [--limit N] [--wait]                     # full pipeline
python -m app.cli mode [on --confirm|off|status]               # LIVE / DRY-RUN toggle (on needs --confirm)
python -m app.cli pause | resume | stop                        # job control
python -m app.cli backup [path]                                # WAL-consistent DB backup (inside the DB folder)
python -m app.cli purge-member <user_id> [--yes]               # hard-delete one member and related data
python -m app.cli purge-members [--older-than N] [--yes]       # hard-delete stale data
python -m app.cli status | check | reset-db --yes | bot        # ops
```

`--wait` blocks until the job finishes (useful in scripts). For headless use, export a `StringSession` with `export-session <phone> --out <path>` (written with owner-only permissions, never printed, and not stored in the database) and pass it to `login --session-string`. `purge-member` and `purge-members` only preview what would be deleted unless `--yes` is given. `mode on` refuses to switch without `--confirm`.

### Consent and source authorization

- `authorize-source` records a written basis (e.g. group-owner permission) for reading a registered source chat; `revoke-source` withdraws it. Collection from an unauthorized source is blocked.
- `record-consent` stores an individual's explicit opt-in evidence; `revoke-consent` withdraws it. Only members with an active consent are stored by collection or queued for migration, and consent is re-checked immediately before every invite.
- `backup [path]` only accepts paths inside the database directory, stores the backup with owner-only permissions, verifies its integrity and tracks it so retention/erasure can remove it.
- `purge-member --yes` removes the member's profile, events, consents, related log entries and job items, and managed backups. `purge-members --older-than N --yes` applies the retention policy to members, consents, logs, pending links, old jobs and managed backups.

## Languages

29 complete catalogs in `app/locales/` (131 keys each) cover the installer, wizard, bot replies/buttons, and errors: `en`, `fa`, `ar`, `tr`, `de`, `fr`, `es`, `it`, `pt`, `nl`, `pl`, `uk`, `hi`, `ur`, `bn`, `id`, `ms`, `th`, `vi`, `zh`, `ja`, `ko`, `sw`, `he`, `el`, `hy`, `fi`, `da`, `no`. Dutch, French, and German include Belgium/Switzerland labels. Russian is intentionally excluded.

Bot `/start` defaults to Persian (`fa`); switch with `/lang <code>` or the 🌐 button in `/setup`. Verify catalogs with `python -m app.i18n check`.
