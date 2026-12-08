#!/usr/bin/env bash
# Package and publish standalone offline database pack (`dict.db.gz`) to GitHub Releases
# under a `data-YYYYMMDD` tag — completely decoupled from App APK/IPA releases.
#
# Usage:
#   bash scripts/release/publish_data_pack.sh [tag]
# Example:
#   bash scripts/release/publish_data_pack.sh data-20261208
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DB="$REPO_ROOT/backend/data/dict.db"
TAG="${1:-data-$(date -u +%Y%m%d)}"
OUT_DIR="$REPO_ROOT/dist/data"

if [ ! -s "$DB" ]; then
  echo "ERROR: $DB not found or empty" >&2
  exit 1
fi

mkdir -p "$OUT_DIR"
GZ="$OUT_DIR/dict.db.gz"
SHA="$OUT_DIR/dict.db.gz.sha256"

echo "[1/3] Stamping data_pack_version=$TAG and compressing $DB -> $GZ..."
python3 -c "
import sqlite3
conn = sqlite3.connect('$DB')
conn.execute('CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
conn.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('data_pack_version', '$TAG'))
conn.commit()
conn.close()
"
gzip -9 -c "$DB" > "$GZ"
shasum -a 256 "$GZ" > "$SHA"
ls -lh "$DB" "$GZ"
cat "$SHA"

NOTES="$(python3 -c "
import sqlite3, os
conn = sqlite3.connect('$DB')
def n(t):
    try: return conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]
    except Exception: return 0
print(f'''独立离线铁路数据包 **$TAG**（与软件版本解耦，可在 App 设置 → 更新与数据中一键更新，无需重装 App）。

### 本期数据覆盖
- **全国离线最短径路图谱**：{n('rail_graph_node'):,} 节点 / {n('rail_graph_edge'):,} 边（覆盖 96.2% 客运站）
- **全国线路沿线站序**：{n('line_station'):,} 条记录
- **全国动车组配属档案**：{n('emu_archive'):,} 组（EMU-Archive）
- **全国铁路车站档案**：{n('station_profile'):,} 站（含电报码、TMIS、路局）
- **双模型交叉校验机位**：{n('photo_spot_clean'):,} 个（覆盖全国 112 城，含封网/停用预警）
- **GTFS 时刻基准**：{n('g_stop'):,} 站 / {n('g_trip'):,} 车次
- **压缩包体积**：{os.path.getsize('$GZ')/1e6:.2f} MB（解压后 {os.path.getsize('$DB')/1e6:.2f} MB）''')
")"

echo "[2/3] Publishing GitHub Release $TAG..."
if gh release view "$TAG" >/dev/null 2>&1; then
  gh release upload "$TAG" "$GZ" "$SHA" --clobber
  gh release edit "$TAG" --notes "$NOTES"
else
  gh release create "$TAG" "$GZ" "$SHA" \
    --latest=false \
    --title "离线铁路数据包 $TAG" \
    --notes "$NOTES"
fi

echo "[3/3] Done! Published data pack $TAG."
