#!/usr/bin/env bash
# Runs ON the server, sent over SSH by .github/workflows/deploy.yml:
#
#     ssh ubuntu@SERVER "bash -s -- <commit>" < scripts/deploy.sh
#
# Moves ~/studiamo to <commit> (a fast-forward of main only), installs the locked packages and
# restarts the service, which runs new migrations as it starts. If the site does not answer
# within a minute, it goes back to the commit it had and restarts again. Code is rolled back;
# a migration that already ran is not (migrations only add, so the old code keeps working).
set -euo pipefail

SHA="${1:?usage: deploy.sh <commit>}"
APP="$HOME/studiamo"
UV="$HOME/.local/bin/uv"
URL="http://localhost:3000/join"

cd "$APP"
before=$(git rev-parse HEAD)
git fetch -q origin main
git merge -q --ff-only "$SHA"
echo "studiamo: $(git rev-parse --short "$before") -> $(git rev-parse --short HEAD)"

start() {
  "$UV" sync -q --frozen --no-dev
  sudo systemctl restart studiamo
  for _ in $(seq 1 60); do
    if curl -fsS -o /dev/null -m 2 "$URL"; then return 0; fi
    sleep 1
  done
  return 1
}

if start; then
  echo "studiamo is up on $(git log --oneline -1)"
  exit 0
fi

echo "studiamo did not come back; the last log lines:" >&2
sudo journalctl -u studiamo -n 40 --no-pager >&2 || true
echo "rolling back to $(git rev-parse --short "$before")" >&2
git reset -q --hard "$before"
start || echo "the previous version did not come back either: look at the server now" >&2
exit 1
