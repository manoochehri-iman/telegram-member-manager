#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"

msg() {
    python3 -c 'import json,sys; key=sys.argv[1]; lang=sys.argv[2]; print(json.load(open(f"app/locales/{lang}.json", encoding="utf-8"))[key])' "$1" "$MM_CODE"
}

resolve_lang() {
    python3 -c 'import sys; sys.path.insert(0,"."); from app.i18n import resolve_choice; c=resolve_choice(sys.argv[1]); print(c or "")' "$1"
}

echo
echo "  1) en  English                 16) id  Indonesian"
echo "  2) fa  Persian (Farsi)         17) ms  Malay"
echo "  3) ar  Arabic                  18) th  Thai"
echo "  4) tr  Turkish                 19) vi  Vietnamese"
echo "  5) de  German (DE/CH/BE)       20) zh  Chinese"
echo "  6) fr  French (FR/BE/CH)       21) ja  Japanese"
echo "  7) es  Spanish                 22) ko  Korean"
echo "  8) it  Italian                 23) sw  Swahili"
echo "  9) pt  Portuguese              24) he  Hebrew (Israel)"
echo " 10) nl  Dutch (NL/BE)           25) el  Greek"
echo " 11) pl  Polish                  26) hy  Armenian"
echo " 12) uk  Ukrainian               27) fi  Finnish"
echo " 13) hi  Hindi                   28) da  Danish"
echo " 14) ur  Urdu                    29) no  Norwegian"
echo " 15) bn  Bengali"
echo
printf 'Choose language (number or code) / زبان را انتخاب کنید (شماره یا کد): '
read -r MM_CHOICE
MM_CODE="$(resolve_lang "$MM_CHOICE")"
if [ -z "$MM_CODE" ] || [ ! -f "app/locales/${MM_CODE}.json" ]; then
    echo "Unknown language / زبان ناشناخته است. Choose 1-29 or a language code."
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "[!] Python 3.12+ is required: https://www.python.org/downloads/"
    exit 1
fi

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' || {
    echo "[!] Python 3.12+ is required: https://www.python.org/downloads/"
    exit 1
}

msg inst_header
echo
msg inst_ready

if [ ! -d .venv ]; then
    msg inst_venv
    python3 -m venv .venv
else
    msg inst_ready
fi

msg inst_deps
.venv/bin/python -m pip install --disable-pip-version-check --require-hashes -r requirements.lock

[ -f .env ] || cp .env.example .env
chmod 600 .env 2>/dev/null || true

echo
msg inst_wizard
echo
.venv/bin/python -m app.cli setup --lang "$MM_CODE"

echo
msg inst_done
