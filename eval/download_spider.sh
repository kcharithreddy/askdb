#!/usr/bin/env bash
# Download Spider 1.0 (dev + train + SQLite databases) into data/spider/.
# Source: https://yale-lily.github.io/spider (hosted on Google Drive). Needs `pip install gdown`.
set -euo pipefail
cd "$(dirname "$0")/.."
DEST=data/spider
mkdir -p "$DEST" data/_downloads
if [ -f "$DEST/dev.json" ]; then echo "Spider already in $DEST"; exit 0; fi
ZIP=data/_downloads/spider_data.zip
[ -f "$ZIP" ] || python -m gdown "https://drive.google.com/uc?id=1403EGqzIDoHMdQF4c9Bkyl7dZLZ5Wt6J" -O "$ZIP"
TMP=$(mktemp -d)
unzip -q "$ZIP" -d "$TMP"
SRC=$(dirname "$(find "$TMP" -name dev.json | head -1)")
cp "$SRC"/dev.json "$SRC"/train_spider.json "$SRC"/tables.json "$DEST"/
cp -r "$SRC"/database "$DEST"/
rm -rf "$TMP"
echo "Spider ready: $(ls "$DEST"/database | wc -l) databases in $DEST"
