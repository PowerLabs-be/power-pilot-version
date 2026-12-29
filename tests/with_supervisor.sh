#!/usr/bin/env bash
# Let the real Supervisor read our files: every one we offer, official or our own,
# and the oldest one a device may still run, because that one has to find the way up.
set -euo pipefail
cd "$(dirname "$0")/.."

case "$(uname -m)" in
  x86_64) arch=amd64 ;;
  arm64 | aarch64) arch=aarch64 ;;
  *) echo "No Supervisor for $(uname -m)" >&2; exit 1 ;;
esac

images=$(
  jq -er --arg arch "$arch" '
    if .channel then "\(.images.supervisor | sub("{arch}"; $arch)):\(.supervisor)"
    else "ghcr.io/home-assistant/\($arch)-hassio-supervisor:\(.supervisor_at_least)" end' \
    stable.json beta.json dev.json power-pilot.json | sort -u
)
for image in $images; do
  docker run --rm --network none --volume "$PWD:/repo:ro" --entrypoint python3 \
    "$image" /repo/tests/in_supervisor.py
done
