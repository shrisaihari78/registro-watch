#!/usr/bin/env bash
# Publishes this folder as a GitHub repo, stores the secrets, uploads your existing data (encrypted), starts the bot.
# Safe to re-run (it also updates an existing repo).   Run it yourself:   bash setup.sh
set -euo pipefail
cd "$(dirname "$0")"
OLD=../Registro

command -v gh >/dev/null || { command -v brew >/dev/null || { echo "Install Homebrew first: https://brew.sh"; exit 1; }; brew install gh; }
gh auth status >/dev/null 2>&1 || gh auth login -w -p https
gh auth setup-git >/dev/null 2>&1 || true

read -r -p "Repo name [registro-watch]: " REPO; REPO=${REPO:-registro-watch}
envval() { grep -s "^$1=" "$OLD/.env" | cut -d= -f2- | tr -d "\"'" || true; }
TOKEN=$(envval TELEGRAM_BOT_TOKEN); [ -n "$TOKEN" ] || { read -r -s -p "Telegram bot token: " TOKEN; echo; }
SECRET=$(envval SECRET_KEY);        [ -n "$SECRET" ] || SECRET=$(python3 -c 'from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())')
echo "Optional: a free Gemini API key lets the bot understand normal sentences (get one at https://aistudio.google.com/apikey)."
read -r -s -p "Gemini API key (Enter to skip): " GEMINI; echo

[ -d .git ] || git init -q -b main
git add -A; git commit -qm "Telegram bot on GitHub Actions" 2>/dev/null || true
if gh repo view "$REPO" >/dev/null 2>&1; then
  git remote get-url origin >/dev/null 2>&1 || git remote add origin "$(gh repo view "$REPO" --json url -q .url).git"
  git push -q -u origin main
else
  gh repo create "$REPO" --public --source . --push
fi
FULL=$(gh repo view "$REPO" --json nameWithOwner -q .nameWithOwner)

# pause the bot so nothing overwrites the data while it is uploaded
gh workflow disable watch.yml -R "$FULL" >/dev/null 2>&1 || true
echo "Waiting for any running job to finish..."
while [ -n "$(gh run list -R "$FULL" --status in_progress --json databaseId -q '.[].databaseId')" ]; do sleep 5; done

gh secret set TELEGRAM_BOT_TOKEN -R "$FULL" --body "$TOKEN"
gh secret set SECRET_KEY -R "$FULL" --body "$SECRET"
[ -z "$GEMINI" ] || gh secret set GEMINI_API_KEY -R "$FULL" --body "$GEMINI"
gh secret delete USERS -R "$FULL" >/dev/null 2>&1 || true

if [ -f "$OLD/data/registro.db" ] && ! git ls-remote --exit-code --heads origin data >/dev/null 2>&1; then
  python3 -m venv .venv 2>/dev/null || true; .venv/bin/pip -q install -r requirements.txt
  .venv/bin/python - <<PY
import sqlite3
s=sqlite3.connect("$OLD/data/registro.db"); d=sqlite3.connect("/tmp/registro-seed.db"); s.backup(d); d.close()
PY
  SECRET_KEY="$SECRET" .venv/bin/python -m registro_notify seed /tmp/registro-seed.db; rm -f /tmp/registro-seed.db
fi

gh workflow enable watch.yml -R "$FULL"
gh workflow run watch.yml -R "$FULL"
echo "Done. The bot is live; message it on Telegram. Runs: https://github.com/$FULL/actions"
