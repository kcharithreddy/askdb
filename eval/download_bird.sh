#!/usr/bin/env bash
# Download the BIRD dev set (1,534 questions, 11 SQLite databases + column descriptions) into data/bird/.
# Source: https://bird-bench.github.io/
set -euo pipefail
cd "$(dirname "$0")/.."
DEST=data/bird
mkdir -p "$DEST" data/_downloads
if [ -f "$DEST/dev.json" ]; then echo "BIRD already in $DEST"; exit 0; fi
ZIP=data/_downloads/bird_dev.zip
[ -f "$ZIP" ] || curl -fL --retry 3 -o "$ZIP" https://bird-bench.oss-cn-beijing.aliyuncs.com/dev.zip
TMP=$(mktemp -d)
unzip -q "$ZIP" -d "$TMP"
SRC=$(dirname "$(find "$TMP" -name dev.json | head -1)")
cp "$SRC"/dev.json "$DEST"/
if [ -f "$SRC/dev_databases.zip" ]; then unzip -q "$SRC/dev_databases.zip" -d "$DEST"; else cp -r "$SRC"/dev_databases "$DEST"/; fi
rm -rf "$TMP" "$DEST"/__MACOSX
echo "BIRD ready: $(ls "$DEST"/dev_databases | wc -l) databases in $DEST"
