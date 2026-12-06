#!/usr/bin/env bash
# One-time setup for a fresh clone. Safe to run again: it never overwrites your files.
set -euo pipefail
cd "$(dirname "$0")/.."

mkdir -p state output seeds secrets
chmod 700 secrets

if [ ! -f config.yaml ]; then
  cp config.example.yaml config.yaml
  echo "Created config.yaml. Set http.user_agent_contact in it before any live run."
else
  echo "config.yaml already exists; left as is."
fi

if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  echo "Created .env. Put your ANTHROPIC_API_KEY and TAVILY_API_KEY in it (or type them when a run asks)."
else
  echo ".env already exists; left as is."
fi

if command -v docker >/dev/null 2>&1; then
  docker compose build
  echo
  echo "Try the offline demo (no keys, no network):"
  echo "  docker compose run --rm warekits run --offline --dry-run"
else
  echo "Docker not found. Install Docker Desktop, then run: docker compose build"
fi
