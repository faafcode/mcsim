#!/usr/bin/env bash
# Downloads CesiumJS from the official npm registry and puts the prebuilt bundle into web/vendor/cesium/,
# so McSim Lab works without a CDN (offline globe; only the OpenStreetMap layer still needs internet).
# Without this step index.html falls back to the jsDelivr CDN.
#
#   ./setup.sh            install (skipped if the right version is already there)
#   ./setup.sh --force    download again
set -euo pipefail

VERSION="1.148.1"   # keep in step with the CDN fallback in web/index.html
# Checksum published by the npm registry (dist.integrity of cesium@1.148.1)
INTEGRITY="sha512-Lvx3l9KRI6QiPf8E/lkL869a/JzfjOVNeTEtmaqPsOo2Z2jXKets8LrsASCP5D9NgiFa0MCKKOQYGSgbRzWN3g=="
URL="https://registry.npmjs.org/cesium/-/cesium-${VERSION}.tgz"

cd "$(dirname "$0")"
DEST="web/vendor/cesium"

if [[ "${1:-}" != "--force" && -f "$DEST/VERSION" && "$(cat "$DEST/VERSION")" == "$VERSION" ]]; then
    echo "CesiumJS $VERSION is already installed in $DEST"
    exit 0
fi

for tool in curl tar openssl base64; do
    command -v "$tool" >/dev/null || { echo "error: '$tool' is missing" >&2; exit 1; }
done

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "Downloading CesiumJS $VERSION from the npm registry ..."
curl -fL --progress-bar -o "$TMP/cesium.tgz" "$URL"

actual="sha512-$(openssl dgst -sha512 -binary "$TMP/cesium.tgz" | base64 | tr -d '\n')"
if [[ "$actual" != "$INTEGRITY" ]]; then
    echo "error: checksum mismatch, download discarded" >&2
    exit 1
fi

tar -xzf "$TMP/cesium.tgz" -C "$TMP" package/Build/Cesium package/LICENSE.md
rm -rf "$DEST"
mkdir -p "$(dirname "$DEST")"
mv "$TMP/package/Build/Cesium" "$DEST"
cp "$TMP/package/LICENSE.md" "$DEST/LICENSE.md"   # Apache-2.0, ships with the copy
echo "$VERSION" > "$DEST/VERSION"

echo "CesiumJS $VERSION installed in $DEST ($(du -sh "$DEST" | cut -f1))"
