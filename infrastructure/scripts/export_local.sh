#!/usr/bin/env bash
# Fallback if uploads to the central store fail: dump this account's tick log to a file you can send.
set -euo pipefail
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}"
OUT="${1:-finops-ticks.json}"
aws dynamodb scan --region "$REGION" --table-name finops-lab-state --output json > "$OUT"
echo "Wrote $OUT. Send this file to the project owner."
