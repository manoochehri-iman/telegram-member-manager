# Architecture & Diagrams

Open this file in **VS Code** and press **Ctrl+Shift+V** (Markdown Preview) to
see both Mermaid diagrams rendered inline. If diagrams do not render, install
the recommended extension `bierner.markdown-mermaid` (VS Code will prompt you).

## Pipeline & data flow

```mermaid
flowchart TD
    U["Admin (Telegram /setup or CLI)"] -->|credentials| W["Guided Setup Wizard / .env"]
    W -->|login code entered locally| A["AccountPool (Telethon sessions)"]
    U --> B["Control Bot (aiogram, admin-only)"]
    B --> O["Orchestrator"]
    CLI["CLI (app.cli)"] --> O
    O --> J["Joiner: join source groups"]
    O --> C["Collector: scan recent messages"]
    C -->|active users| DB[("SQLite state.db")]
    O --> M["Migrator: AddChatUser / InviteToChannel"]
    A --> J & C & M
    J & C & M --> R["RateLimiter (pacing + quotas)"]
    DB --> M
    M -->|only when ENABLE_REAL_ACTIONS=true| T["Target group you administer"]
    LOGS["logs/app.log (redacted)"] -.-> A & B & O & M
```

## Module dependency graph (generated from real imports)

```mermaid
flowchart LR
  subgraph app["app package"]
    __main__["__main__.py"]
    account_manager["account_manager.py"]
    bot["bot.py"]
    cli["cli.py"]
    collector["collector.py"]
    config["config.py"]
    control["control.py"]
    db["db.py"]
    i18n["i18n.py"]
    joiner["joiner.py"]
    logging_setup["logging_setup.py"]
    migrator["migrator.py"]
    models["models.py"]
    orchestrator["orchestrator.py"]
    permissions["permissions.py"]
    rate_limiter["rate_limiter.py"]
    runtime["runtime.py"]
    safety["safety.py"]
    session_lock["session_lock.py"]
    setup_wizard["setup_wizard.py"]
  __main__ --> bot
  __main__ --> runtime
  account_manager --> config
  account_manager --> db
  account_manager --> logging_setup
  account_manager --> models
  account_manager --> permissions
  account_manager --> session_lock
  bot --> account_manager
  bot --> config
  bot --> db
  bot --> i18n
  bot --> logging_setup
  bot --> models
  bot --> orchestrator
  bot --> safety
  cli --> bot
  cli --> config
  cli --> i18n
  cli --> logging_setup
  cli --> models
  cli --> runtime
  cli --> safety
  cli --> setup_wizard
  collector --> account_manager
  collector --> config
  collector --> control
  collector --> db
  collector --> logging_setup
  collector --> models
  db --> config
  db --> logging_setup
  db --> models
  db --> permissions
  joiner --> account_manager
  joiner --> config
  joiner --> db
  joiner --> logging_setup
  joiner --> models
  joiner --> rate_limiter
  logging_setup --> account_manager
  logging_setup --> config
  logging_setup --> permissions
  migrator --> account_manager
  migrator --> config
  migrator --> db
  migrator --> logging_setup
  migrator --> models
  migrator --> rate_limiter
  orchestrator --> account_manager
  orchestrator --> collector
  orchestrator --> config
  orchestrator --> control
  orchestrator --> db
  orchestrator --> i18n
  orchestrator --> joiner
  orchestrator --> logging_setup
  orchestrator --> migrator
  orchestrator --> models
  orchestrator --> rate_limiter
  rate_limiter --> config
  rate_limiter --> logging_setup
  runtime --> account_manager
  runtime --> config
  runtime --> db
  runtime --> logging_setup
  runtime --> orchestrator
  runtime --> rate_limiter
  safety --> config
  safety --> logging_setup
  safety --> permissions
  setup_wizard --> config
  setup_wizard --> i18n
  setup_wizard --> logging_setup
  setup_wizard --> permissions
  setup_wizard --> runtime
  end
  telethon["Telethon (MTProto)"]
  aiogram["aiogram 3 (Bot API)"]
  aiohttp["aiohttp (token check)"]
  sqlite["SQLite WAL (local state)"]
  env[".env (local secrets)"]
  telegram["Telegram servers"]
  account_manager -.-> telethon
  account_manager -.-> telegram
  collector -.-> telethon
  joiner -.-> telethon
  migrator -.-> telethon
  bot -.-> aiogram
  setup_wizard -.-> aiohttp
  db -.-> sqlite
  config -.-> env
  runtime -.-> config
```

## Regenerating the diagrams

After changing imports in `app/`, run:

```powershell
.\.venv\Scripts\python.exe tools\gen_graph.py
```

Or in VS Code: **Terminal → Run Task → Generate architecture graph**.

## Security boundaries

- Secrets live **only** in local `.env`, Telethon session files and `data/state.db` — all git-ignored.
- `app/logging_setup.py` redacts phone numbers, API hashes, bot tokens and invite hashes from every log line.
- Bot/CLI error messages use `safe_error()` (reason code only), never raw exception bodies.
- `ENABLE_REAL_ACTIONS=false` keeps the entire pipeline read-only until you explicitly flip it.
