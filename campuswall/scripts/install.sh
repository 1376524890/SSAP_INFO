#!/usr/bin/env bash
# 把仓库中的 campuswall/ 安装为采集服务目录，并注册为当前用户的 systemd 服务。
#
#   scripts/install.sh [服务目录]        默认 ~/apps/wechat/campuswall
#
# 只更新代码。配置、日志、采集结果和截图不被覆盖；微信自身的目录与登录状态不被触碰。
set -euo pipefail

SOURCE="$(cd "$(dirname "$0")/.." && pwd)"
TARGET="${1:-$HOME/apps/wechat/campuswall}"
PIP_INDEX="${PIP_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}"

for part in collector recovery vision; do
  mkdir -p "$TARGET/$part"
  rsync -a --delete --exclude __pycache__ "$SOURCE/$part/" "$TARGET/$part/"
done
mkdir -p "$TARGET/config" "$TARGET/scripts" "$TARGET/logs" "$TARGET/runtime" "$TARGET/storage"
if [ ! -f "$TARGET/config/campuswall.toml" ]; then
  install -m 600 "$SOURCE/config/campuswall.example.toml" "$TARGET/config/campuswall.toml"
  echo "已生成 $TARGET/config/campuswall.toml，请填入平台凭据（token 与学院）后重新运行本脚本。"
fi
install -m 755 "$SOURCE/scripts/campuswallctl" "$TARGET/scripts/campuswallctl"

# 系统自带的 Python 提供 GObject Introspection（访问辅助功能总线），venv 里只补 OCR。
if [ ! -x "$TARGET/runtime/venv/bin/python" ]; then
  python3 -m venv --system-site-packages "$TARGET/runtime/venv"
fi
if ! "$TARGET/runtime/venv/bin/python" -c "import gi" 2>/dev/null; then
  echo "系统 Python 缺少 python3-gi（AT-SPI 依赖），请先安装：sudo apt install python3-gi" >&2
  exit 1
fi
if ! "$TARGET/runtime/venv/bin/python" -c "import rapidocr_onnxruntime" 2>/dev/null; then
  "$TARGET/runtime/venv/bin/pip" install --no-input -i "$PIP_INDEX" rapidocr_onnxruntime
fi

mkdir -p "$HOME/.config/systemd/user"
sed "s|@HOME@|$TARGET|g" "$SOURCE/config/campuswall.service" > "$HOME/.config/systemd/user/campuswall.service"
systemctl --user daemon-reload
systemctl --user enable --now campuswall.service
echo "采集服务已安装：$TARGET"
echo "微信桌面沿用 ~/apps/wechat/start.sh 的 Xvfb :99 与 noVNC 127.0.0.1:6080，微信未登录时从那里扫码。"
"$TARGET/scripts/campuswallctl" status || true
