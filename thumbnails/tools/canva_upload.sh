#!/usr/bin/env bash
# Send a local file to a single-use Canva upload URL (from the Canva MCP tool create-upload-url).
# usage: bash tools/canva_upload.sh "<uploadUrl>" out/<file>.png
# prints the JSON reply, e.g. {"mediaId":"MAH..."}
set -euo pipefail
url="$1"; file="$2"
[ -f "$file" ] || { echo "no such file: $file" >&2; exit 1; }
curl -sS --fail-with-body -X POST -H "Content-Type: application/octet-stream" --data-binary @"$file" "$url"
echo
