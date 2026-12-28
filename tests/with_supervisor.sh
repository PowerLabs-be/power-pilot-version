#!/usr/bin/env bash
# Let the official Supervisor read our files: every version we offer, and the
# oldest one a device may still run, because that one has to find the way up.
set -euo pipefail
cd "$(dirname "$0")/.."

case "$(uname -m)" in
  x86_64) arch=amd64 ;;
  arm64 | aarch64) arch=aarch64 ;;
  *) echo "No Supervisor for $(uname -m)" >&2; exit 1 ;;
esac

versions=$(
  jq -er '.supervisor // .supervisor_at_least' \
    stable.json beta.json dev.json power-pilot.json | sort -u
)
for version in $versions; do
  docker run --rm --network none --volume "$PWD:/repo:ro" --entrypoint python3 \
    "ghcr.io/home-assistant/$arch-hassio-supervisor:$version" /repo/tests/in_supervisor.py
done
