#!/usr/bin/env bash
# Download ledger + company records for a dataset (no token needed) and unzip the records.
# Usage: ./fetch_data.sh practice     (or: ./fetch_data.sh final  — available Sunday 09:00)
set -euo pipefail
DS="${1:-practice}"
mkdir -p "data/$DS" && cd "data/$DS"
for f in ledger records; do
  curl -fsS -OJ "https://audit-clue.exe.xyz/api/$DS/downloads/$f"
done
LEDGER=$(ls ledger* | head -1)
mkdir -p records && unzip -oq records*.zip -d records
echo "Ledger: data/$DS/$LEDGER   Records: data/$DS/records"
