#!/usr/bin/env bash
# Build a consistent SQLite snapshot and publish an immutable data release.
# Usage: bash scripts/release/publish_data_pack.sh data-YYYYMMDD[-N]
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TAG="${1:-data-$(date -u +%Y%m%d)}"
OUT_DIR="$REPO_ROOT/dist/data/$TAG"
PYTHON="${PYTHON_BIN:-$REPO_ROOT/backend/.venv/bin/python}"
cd "$REPO_ROOT"
if gh release view "$TAG" --repo Xiao-John/OpenRailFanAI >/dev/null 2>&1; then
  echo "Release $TAG already exists; use a new data version." >&2
  exit 1
fi
export PYTHONPATH="$REPO_ROOT/backend${PYTHONPATH:+:$PYTHONPATH}"
"$PYTHON" -m app.updates.packaging "$REPO_ROOT/backend/data/dict.db" "$OUT_DIR" "$TAG"
"$PYTHON" - "$OUT_DIR/manifest.json" "$OUT_DIR/notes.md" <<'PYNOTES'
import json,sys
from pathlib import Path
m=json.loads(Path(sys.argv[1]).read_text())
lines=[f"独立离线铁路数据包 {m['version']}", '', '各数据集版本、时间、记录数及内容哈希见 manifest.json。', '']
for dataset,info in m['datasets'].items():
    lines.append(f"- {dataset}: "+', '.join(f'{k}={v}' for k,v in info['counts'].items()))
Path(sys.argv[2]).write_text(chr(10).join(lines)+chr(10))
PYNOTES
gh release create "$TAG" "$OUT_DIR/dict.db.gz" "$OUT_DIR/dict.db.gz.sha256" "$OUT_DIR/manifest.json" \
  --repo Xiao-John/OpenRailFanAI --latest=false --title "离线铁路数据包 $TAG" --notes-file "$OUT_DIR/notes.md"
