# Development and packaging

## Tests

```bash
python -m unittest discover -s tests -v     # full test suite (unittest, no extra deps)
python -m compileall -q app tests tools     # syntax check
python -m app.i18n check                    # 29 languages, 131 keys each
```

`pytest` is declared as an optional dev dependency, but the suite is written for the standard-library `unittest` runner.

## Standalone exe and code signing

Build the launcher once with `python tools/build_exe.py` → `dist/MemberManager.exe` (≈8 MB; requires `pyinstaller==6.22.3`). The build script scans the exact public payload with `audit_payload()` and refuses to compile if anything resembling a real secret is found. The `.exe` embeds only public application files (`app/`, `docs/`, root config/installer/README/LICENSE files); `.env`, sessions, databases and logs are never included.

`python tools/sign_exe.py --pfx path\to\cert.pfx` applies a SHA-256 Authenticode signature with an RFC 3161 timestamp and verifies the chain with `signtool /pa`. Set the certificate password in the `MM_SIGNING_PASSWORD` environment variable — never pass it as an argument or store it in git. A genuine **OV/EV code-signing certificate from a trusted CA** is required for Windows to show a trusted publisher; `signtool.exe` is fetched from Microsoft's pinned, SHA-256-verified `Microsoft.Windows.SDK.BuildTools` NuGet package.

`python tools/sign_exe.py --self-signed` creates a local throwaway certificate and timestamped signature for testing only: the signature is cryptographically valid, but Windows still flags the publisher as untrusted. Certificate files (`*.pfx`, `*.cer`, `*.spc`) and `.tools/` are git-ignored.

Developer smoke test: `MemberManager.exe --check --target <temp-dir>` extracts the payload into a temporary folder without launching anything.

### Single-file self-contained build

`python tools/build_standalone.py` builds `dist/standalone/MemberManager.exe` (~20.5 MB on Windows): a one-file PyInstaller bundle containing Python, all runtime dependencies, application modules, locale catalogs and `THIRD_PARTY_NOTICES.txt`. Double-clicking it shows the language picker and guided setup wizard on first use, then starts the control bot. Local state (`.env`, `sessions/`, `data/`, `logs/`) is stored next to the executable. Command-line arguments are forwarded to the normal CLI (`MemberManager.exe login <phone>`, `MemberManager.exe mode`, `MemberManager.exe --help`), `MemberManager.exe --selftest` verifies bundled imports and all 29 catalogs without network access, and `MemberManager.exe --licenses` prints the bundled third-party license notices.

Dependencies are installed from the hash-pinned `requirements.lock` (`--require-hashes`). Regenerate it and the notices after changing `requirements.txt`:

```bash
uv pip compile requirements.txt --generate-hashes --python-version 3.12 --no-header -o requirements.lock
python tools/generate_notices.py
```

No source files are extracted next to the executable, and the build refuses sources containing secrets or the author's repository/name. The executable still contains Python bytecode inside the PyInstaller archive (not plain source), so treat it as obfuscation, not DRM. Sign it with `python tools/sign_exe.py --exe dist\standalone\MemberManager.exe --pfx ...` (or `--self-signed` for local testing).

## Project layout

`app/` (core package — `cli.py`, `bot.py`, `runtime.py`, `orchestrator.py`, `account_manager.py`, `joiner.py`, `collector.py`, `migrator.py`, `db.py`, `control.py`, `rate_limiter.py`, `config.py`, `i18n.py`, `logging_setup.py`, `permissions.py`, `safety.py`, `session_lock.py`, `setup_wizard.py`, `locales/`), `tests/`, `docs/`, `tools/gen_graph.py`, `tools/exe_launcher.py`, `tools/build_exe.py`, `tools/build_standalone.py`, `tools/standalone_entry.py`, `tools/sign_exe.py`, `install.bat`, `install.sh`, `run.bat`.

## One process per session file (enforced)

Each account's Telethon session is guarded by an OS-level lock (Windows named mutex / POSIX `flock`) implemented in `app/session_lock.py`. If the bot already owns a session, a CLI command or second bot instance skips that account with a clear "session is already in use" warning instead of risking `database is locked` or session corruption; the lock is released on close, auth error, cancelled connect, and automatically when the owning process exits (including crashes). `login` refuses a session held by another process.

## VS Code diagrams

Generated Mermaid sources are committed under `docs/`: `module_graph.mmd`, `flow.mmd`, and `ARCHITECTURE.md`. Open `docs/ARCHITECTURE.md` in VS Code with the recommended **Markdown Preview Mermaid Support** extension (offered via `.vscode/extensions.json`), or run the **Generate Mermaid graphs** task after code changes:

```bash
python tools/gen_graph.py
```
