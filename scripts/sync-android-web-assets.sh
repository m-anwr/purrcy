#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WEB_CLIENT_DIR="${ROOT_DIR}/web-client"
PUBLIC_DIR="${WEB_CLIENT_DIR}/.output/public"
ANDROID_ASSETS_DIR="${ROOT_DIR}/android/app/src/main/assets/web"

echo "[sync-android-web-assets] Running nuxt generate in web-client/..."
pnpm --dir "${WEB_CLIENT_DIR}" run generate

if [ ! -d "${PUBLIC_DIR}" ]; then
  echo "[sync-android-web-assets] Expected output directory not found: ${PUBLIC_DIR}" >&2
  exit 1
fi

echo "[sync-android-web-assets] Syncing ${PUBLIC_DIR} -> ${ANDROID_ASSETS_DIR}..."
rm -rf "${ANDROID_ASSETS_DIR}"
mkdir -p "${ANDROID_ASSETS_DIR}"
cp -R "${PUBLIC_DIR}/." "${ANDROID_ASSETS_DIR}/"

echo "[sync-android-web-assets] Done."
