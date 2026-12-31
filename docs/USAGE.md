# Usage

Day-to-day control happens through the private Telegram bot or the CLI. Both use the same local database and accounts.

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

## Languages

29 complete catalogs in `app/locales/` (131 keys each) cover the installer, wizard, bot replies/buttons, and errors: `en`, `fa`, `ar`, `tr`, `de`, `fr`, `es`, `it`, `pt`, `nl`, `pl`, `uk`, `hi`, `ur`, `bn`, `id`, `ms`, `th`, `vi`, `zh`, `ja`, `ko`, `sw`, `he`, `el`, `hy`, `fi`, `da`, `no`. Dutch, French, and German include Belgium/Switzerland labels. Russian is intentionally excluded.

Bot `/start` defaults to Persian (`fa`); switch with `/lang <code>` or the 🌐 button in `/setup`. Verify catalogs with `python -m app.i18n check`.
