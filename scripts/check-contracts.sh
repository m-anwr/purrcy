#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "[check-contracts] Re-exporting OpenAPI and WebSocket JSON Schema contracts..."
uv run --directory "${ROOT_DIR}/backend" purrcy export-contracts --output-dir "${ROOT_DIR}/shared"

echo "[check-contracts] Re-running TypeScript codegen in web-client..."
pnpm --dir "${ROOT_DIR}/web-client" run codegen

echo "[check-contracts] Validating exported mascot manifest against MascotState..."
uv run --directory "${ROOT_DIR}/backend" purrcy validate-mascot --manifest "${ROOT_DIR}/assets/mascot/exported/manifest.json"

echo "[check-contracts] Checking for contract or generated type drift..."
git -C "${ROOT_DIR}" diff --exit-code -- shared web-client/app/types/generated
UNTRACKED="$(git -C "${ROOT_DIR}" ls-files --others --exclude-standard -- shared web-client/app/types/generated)"
if [ -n "${UNTRACKED}" ]; then
  echo "Untracked generated contract files detected:"
  echo "${UNTRACKED}"
  exit 1
fi

echo "[check-contracts] All contracts, generated types, and mascot assets are in sync."
