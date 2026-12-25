#!/usr/bin/env bash
# Run from an interactive terminal. No application secrets are passed to Docker.
set -euo pipefail
cd -- "$(dirname -- "$0")"
docker compose version >/dev/null || { echo "Install Docker with the Compose plugin." >&2; exit 1; }
docker compose run --rm --build init
docker compose up --build -d tracker
echo "HTTPS dashboard address (use https:// before the address below)"
docker compose port tracker 8789
echo "Check readiness with docker compose ps. Compare the certificate fingerprint before signing in."
