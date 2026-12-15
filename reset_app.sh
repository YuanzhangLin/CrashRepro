#!/usr/bin/env bash
# 清空目标应用数据 → 卸载 → 用 configs/cases.json 里的 APK 重新安装。
# 用法（任意 cwd）:  bash /path/to/reset_app.sh
#
# 依赖: adb；APK/APK_PATH 可读；analyze 输出的 outputs/<CASE>.json 中有 process（包名）

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$SCRIPT_DIR"

# ============ 配置（按需修改）============
CASE_ID="${CASE_ID:-activitydiary_118}"
CONFIG_JSON="${CONFIG_JSON:-$ROOT/configs/cases.json}"
ANALYSIS_JSON="${ANALYSIS_JSON:-$ROOT/outputs/${CASE_ID}.json}"
DEVICE="" # 例: emulator-5554；空则 adb 默认设备

# 若拿不到包名时使用（一般不必填——会从 ANALYSIS_JSON 的 process 读）
PACKAGE_OVERRIDE="${PACKAGE_OVERRIDE:-}"

_adb_prefix() {
  if [[ -n "${DEVICE:-}" ]]; then
    echo adb -s "$DEVICE"
  else
    echo adb
  fi
}

ADB="$(_adb_prefix)"

if ! command -v adb >/dev/null 2>&1; then
  echo "❌ 未找到 adb，请配置 Android SDK platform-tools。"
  exit 1
fi

mapfile -t PY_RES < <(ROOT="$ROOT" CASE_ID="$CASE_ID" CONFIG_JSON="$CONFIG_JSON" ANALYSIS_JSON="$ANALYSIS_JSON" PACKAGE_OVERRIDE="$PACKAGE_OVERRIDE" python3 - <<'PY'
import json
import os
import sys
from pathlib import Path

root = Path(os.environ["ROOT"])
case = os.environ["CASE_ID"]
config_path = Path(os.environ["CONFIG_JSON"])
analysis_path = Path(os.environ["ANALYSIS_JSON"])

with open(config_path, encoding="utf-8") as f:
    cases = json.load(f)
if case not in cases:
    print("", "", file=sys.stderr)
    sys.stderr.write(f"❌ 在 {config_path} 中找不到 case {case!r}\n")
    sys.exit(2)

apk = (cases[case].get("apk_path") or "").strip()
pkg = (os.environ.get("PACKAGE_OVERRIDE") or "").strip()

if analysis_path.is_file():
    with open(analysis_path, encoding="utf-8") as f:
        data = json.load(f)
    pkg = pkg or (data.get("process") or "").strip()
else:
    if not pkg:
        sys.stderr.write(
            f"❌ 无包名且无 PACKAGE_OVERRIDE:\n"
            f"   缺少 {analysis_path}，请先 python3 run_case.py --case {case!r} -o outputs/{case}.json\n"
        )
        sys.exit(3)

apk_path = Path(apk)
if not apk_path.is_file():
    sys.stderr.write(f"❌ APK 不存在: {apk_path}\n")
    sys.exit(4)

print(pkg)
print(apk_path.resolve())
PY
)

PKG="${PY_RES[0]}"
APK="${PY_RES[1]}"

if [[ -z "$PKG" ]]; then
  echo "❌ 包名为空"
  exit 1
fi

echo "======== 重置应用 ========"
echo "Case:       $CASE_ID"
echo "Package:    $PKG"
echo "APK:        $APK"
echo "adb:        $ADB"
echo

echo "[1/3] 清除应用数据 (pm clear) …"
set +e
$ADB shell pm clear "$PKG" 2>/dev/null
_clear=$?
set -e
if [[ $_clear -eq 0 ]]; then
  echo "     已执行 pm clear。"
else
  echo "     （可能未安装或已清空，跳过）"
fi

echo "[2/3] 卸载 …"
set +e
$ADB uninstall "$PKG"
_un=$?
set -e
if [[ $_un -eq 0 ]]; then
  echo "     卸载成功。"
else
  echo "     （卸载失败或本未安装，继续安装）"
fi

echo "[3/3] 安装 APK …"
$ADB install -r "$APK"

echo
echo "✅ 完成: $CASE_ID → $PKG 已重装。"
