#!/usr/bin/env bash
# 生成 release 签名密钥库（只需做一次；之后所有正式包都用它签名）。
#
# 为什么必须自己签名：release 包不能像 debug 包那样用自动生成的调试密钥，
# 否则无法升级安装（签名不一致会被系统拒绝），也无法上架任何应用商店。
#
# 产物（**都不进仓库**，.gitignore 已覆盖）：
#   .android-build/keystore/railfanai.jks   密钥库本体
#   android/keystore.properties             构建时读取的配置（含口令）
#
# ⚠️ 密钥库一旦丢失，已发布的包将**永远无法升级**（签名不同）。请自行备份。
#
# 用法：
#   bash scripts/android/make-keystore.sh                 # 交互式输入口令
#   STORE_PASS=xxx KEY_PASS=xxx bash scripts/android/make-keystore.sh
set -euo pipefail
umask 077

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
KEYTOOL="$ROOT/.android-build/jdk17/Contents/Home/bin/keytool"
OUT_DIR="$ROOT/.android-build/keystore"
STORE="$OUT_DIR/railfanai.jks"
PROPS="$ROOT/android/keystore.properties"
ALIAS="${KEY_ALIAS:-railfanai}"

[ -x "$KEYTOOL" ] || { echo "找不到 keytool，请先跑 scripts/android/setup-toolchain.sh" >&2; exit 1; }

mkdir -p "$OUT_DIR"
chmod 700 "$OUT_DIR"

if [ -e "$STORE" ] || [ -L "$STORE" ]; then
  echo "密钥库已存在：$STORE"
  echo "如需重建，请先自行备份并删除它（重建会导致已发布包无法升级）。"
  exit 0
fi

if [ -z "${STORE_PASS:-}" ]; then
  read -r -s -p "请输入密钥库口令（至少 6 位）: " store_password; echo
  read -r -s -p "请再次输入: " store_password_again; echo
  [ "$store_password" = "$store_password_again" ] || { echo "两次输入不一致" >&2; exit 1; }
else
  store_password="$STORE_PASS"
fi
key_password="${KEY_PASS:-$store_password}"

# Imported password variables may be exported. Keep their values only in
# non-exported shell variables before starting any child process.
unset STORE_PASS KEY_PASS store_password_again
export -n store_password key_password

# keytool's password-file format is line based; reject values it would
# otherwise silently reinterpret.
case "${store_password}${key_password}" in
  *$'\n'*|*$'\r'*) echo "口令不能包含换行符。" >&2; exit 1 ;;
esac

TMP_DIR=""
PROPS_TMP=""
STORE_PUBLISHED=0

cleanup() {
  status=$?
  trap - EXIT HUP INT TERM
  set +e
  if [ "$STORE_PUBLISHED" -eq 1 ]; then
    rm -f -- "$STORE"
  fi
  if [ -n "$PROPS_TMP" ]; then
    rm -f -- "$PROPS_TMP"
  fi
  if [ -n "$TMP_DIR" ]; then
    rm -rf -- "$TMP_DIR"
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

# The private staging directory keeps keytool's not-yet-published keystore on
# the destination filesystem, so the final move is atomic.
TMP_DIR="$(mktemp -d "$OUT_DIR/.make-keystore.XXXXXX")"
STORE_TMP="$TMP_DIR/railfanai.jks"
STORE_PASS_FILE="$(mktemp "$TMP_DIR/store-pass.XXXXXX")"
KEY_PASS_FILE="$(mktemp "$TMP_DIR/key-pass.XXXXXX")"
PROPS_TMP="$(mktemp "$ROOT/android/.keystore.properties.XXXXXX")"
chmod 600 "$STORE_PASS_FILE" "$KEY_PASS_FILE" "$PROPS_TMP"
printf '%s\n' "$store_password" > "$STORE_PASS_FILE"
printf '%s\n' "$key_password" > "$KEY_PASS_FILE"

"$KEYTOOL" -genkeypair -v \
  -keystore "$STORE_TMP" \
  -alias "$ALIAS" \
  -keyalg RSA -keysize 4096 -validity 10000 \
  -storepass:file "$STORE_PASS_FILE" -keypass:file "$KEY_PASS_FILE" \
  -dname "CN=OpenRailFanAI, OU=Community, O=OpenRailFanAI, L=, ST=, C=CN"

chmod 600 "$STORE_TMP"
rm -f -- "$STORE_PASS_FILE" "$KEY_PASS_FILE"

cat > "$PROPS_TMP" <<EOF
# 由 scripts/android/make-keystore.sh 生成 —— **含口令，已在 .gitignore 中**
storeFile=$STORE
storePassword=$store_password
keyAlias=$ALIAS
keyPassword=$key_password
EOF
chmod 600 "$PROPS_TMP"
unset store_password key_password

# Ignore termination signals only across the two atomic publications. If the
# second move fails, the EXIT trap removes the newly published keystore.
trap '' HUP INT TERM
mv "$STORE_TMP" "$STORE"
STORE_PUBLISHED=1
rmdir "$TMP_DIR"
TMP_DIR=""
mv "$PROPS_TMP" "$PROPS"
PROPS_TMP=""
STORE_PUBLISHED=0
trap - EXIT HUP INT TERM

echo
echo "✓ 密钥库：$STORE"
echo "✓ 配置  ：${PROPS}（权限 600）"
echo
echo "请务必自行备份这两个文件：丢失后将无法为已发布的包发布升级版本。"
