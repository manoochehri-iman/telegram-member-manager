"""Generate Mermaid architecture diagrams from the real Python source tree.

Usage:
    python tools/gen_graph.py

Outputs:
    docs/module_graph.mmd  — internal module import graph (AST-derived)
    docs/flow.mmd          — pipeline & data flow diagram
    docs/ARCHITECTURE.md   — human-readable guide embedding both diagrams
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
DOCS = ROOT / "docs"


def module_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("app"):
                    found.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app"):
            found.add(node.module)
    return found


def build_module_graph() -> str:
    modules = {p.stem: p for p in sorted(APP.glob("*.py")) if p.stem != "__init__"}
    lines = ["flowchart LR", "  subgraph app[\"app package\"]"]
    for name in modules:
        lines.append(f"    {name}[\"{name}.py\"]")
    edges: set[tuple[str, str]] = set()
    for name, path in modules.items():
        for target in module_imports(path):
            short = target.split(".")[-1]
            if short in modules and short != name:
                edges.add((name, short))
    for src, dst in sorted(edges):
        lines.append(f"  {src} --> {dst}")
    lines.append("  end")
    for external, label in [
        ("telethon", "Telethon (MTProto)"),
        ("aiogram", "aiogram 3 (Bot API)"),
        ("aiohttp", "aiohttp (token check)"),
        ("sqlite", "SQLite WAL (local state)"),
        ("env", ".env (local secrets)"),
        ("telegram", "Telegram servers"),
    ]:
        lines.append(f'  {external}["{label}"]')
    for src, ext in [
        ("account_manager", "telethon"),
        ("account_manager", "telegram"),
        ("collector", "telethon"),
        ("joiner", "telethon"),
        ("migrator", "telethon"),
        ("bot", "aiogram"),
        ("setup_wizard", "aiohttp"),
        ("db", "sqlite"),
        ("config", "env"),
        ("runtime", "config"),
    ]:
        lines.append(f"  {src} -.-> {ext}")
    return "\n".join(lines) + "\n"


FLOW_MMD = """flowchart TD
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
"""


ARCHITECTURE_MD = """# Architecture & Diagrams

Open this file in **VS Code** and press **Ctrl+Shift+V** (Markdown Preview) to
see both Mermaid diagrams rendered inline. If diagrams do not render, install
the recommended extension `bierner.markdown-mermaid` (VS Code will prompt you).

## Pipeline & data flow

```mermaid
{flow}
```

## Module dependency graph (generated from real imports)

```mermaid
{graph}
```

## Regenerating the diagrams

After changing imports in `app/`, run:

```powershell
.\\.venv\\Scripts\\python.exe tools\\gen_graph.py
```

Or in VS Code: **Terminal → Run Task → Generate architecture graph**.

## Security boundaries

- Secrets live **only** in local `.env`, Telethon session files and `data/state.db` — all git-ignored.
- `app/logging_setup.py` redacts phone numbers, API hashes, bot tokens and invite hashes from every log line.
- Bot/CLI error messages use `safe_error()` (reason code only), never raw exception bodies.
- `ENABLE_REAL_ACTIONS=false` keeps the entire pipeline read-only until you explicitly flip it.
"""


def _write_lf(path: Path, content: str) -> None:
    # Always emit LF to match .gitattributes (eol=lf), even on Windows.
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)


def main() -> None:
    DOCS.mkdir(exist_ok=True)
    graph = build_module_graph()
    _write_lf(DOCS / "module_graph.mmd", graph)
    _write_lf(DOCS / "flow.mmd", FLOW_MMD)
    _write_lf(
        DOCS / "ARCHITECTURE.md",
        ARCHITECTURE_MD.format(flow=FLOW_MMD.strip(), graph=graph.strip()),
    )
    print("Generated docs/module_graph.mmd, docs/flow.mmd, docs/ARCHITECTURE.md")


if __name__ == "__main__":
    main()
