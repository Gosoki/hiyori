#!/usr/bin/env bash
# 日和 Hiyori 一键部署（Debian/Ubuntu LXC 或裸机，root 运行）。
#
#   bash install.sh                        安装 / 升级（先自动 git pull）
#   bash install.sh --no-pull              不拉代码，用目录里现有的代码装
#   bash install.sh --uninstall [--purge]  卸载服务；加 --purge 连 backend/.venv 一起删
#
# 做四件事：git pull 拉最新代码 → 装 uv（自带独立 Python，不依赖系统 python）→ 建 .venv 装依赖 →
# 生成 systemd 服务并启动（uvicorn 同时托管 API + WebSocket + 前端静态页）。
#
# 幂等：任何一步失败会立刻停下并报错，修完重跑即可，不会留半成品。
# 路径全部由脚本自身位置推导，不写死，所以仓库克隆到哪都行。
set -euo pipefail

SVC=hiyori
PORT_DEFAULT=12345
PYVER=3.12

# ---- 1. 定位项目（脚本就在项目根目录，自我定位，无需 cd 或传参）----
APP="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND="$APP/backend"
[ -f "$BACKEND/main.py" ]          || { echo "❌ $BACKEND 下没有 main.py —— install.sh 必须放在 hiyori 项目根目录"; exit 1; }
[ -f "$BACKEND/requirements.txt" ] || { echo "❌ $BACKEND 下没有 requirements.txt"; exit 1; }
[ -d "$APP/frontend" ]             || { echo "❌ $APP 下没有 frontend/ —— 后端启动时要托管它"; exit 1; }
case "$APP" in *[[:space:]]*) echo "❌ 项目路径含空格（systemd ExecStart 不好处理）: $APP"; exit 1;; esac
[ "$(id -u)" -eq 0 ]               || { echo "❌ 需要 root（要写 /etc/systemd/system 并安装依赖）"; exit 1; }
echo "✔ 项目目录: $APP"

# ---- 1.2 参数 ----
NO_PULL=0; UNINSTALL=0; PURGE=0
for a in "$@"; do
  case "$a" in
    --no-pull)   NO_PULL=1 ;;
    --uninstall) UNINSTALL=1 ;;
    --purge)     PURGE=1 ;;
    *) echo "用法：bash install.sh [--no-pull]  |  bash install.sh --uninstall [--purge]"; exit 1 ;;
  esac
done
[ "$PURGE" = 0 ] || [ "$UNINSTALL" = 1 ] || { echo "❌ --purge 要和 --uninstall 一起用"; exit 1; }

# ---- 1.3 卸载：停掉并删除 systemd 服务；--purge 再删 backend/.venv（代码本身不删）----
if [ "$UNINSTALL" = 1 ]; then
  UNIT="/etc/systemd/system/${SVC}.service"
  if [ -f "$UNIT" ]; then
    # 指着别的目录的服务（另一份克隆装的）不归这一份管
    WD="$(sed -n 's/^WorkingDirectory=//p' "$UNIT" | head -1)"
    [ -z "$WD" ] || [ "$WD" = "$BACKEND" ] || { echo "❌ $UNIT 指着 $WD，不是这一份装的，没动"; exit 1; }
    systemctl disable --now "$SVC" >/dev/null 2>&1 || true
    rm -f "$UNIT"
    systemctl daemon-reload
    systemctl reset-failed "$SVC" >/dev/null 2>&1 || true
    echo "✔ 已停止并删除服务 $SVC"
  else
    echo "✔ 没有 $UNIT，服务没装过（或已经卸载）"
  fi
  if [ "$PURGE" = 1 ]; then
    rm -rf "$BACKEND/.venv"
    echo "✔ 已删除 backend/.venv"
  else
    echo "   保留了 backend/.venv；连它一起删：bash install.sh --uninstall --purge"
  fi
  echo "   uv 和它下载的 Python 是整台机器共用的，没动（确定不要了：rm -rf ~/.local/bin/uv* ~/.local/share/uv）"
  echo "   项目代码还在 $APP，不需要了直接删掉这个目录"
  exit 0
fi

# ---- 1.4 拉最新代码（--no-pull 跳过；不是 git 仓库或没装 git 也跳过）----
# 用仓库主人的身份跑 git：root 直接操作别人的仓库会被 git 拒绝（dubious ownership），
# 硬绕过去又会在 .git 里留下 root 的文件，主人之后自己 git pull 就没权限了。
# 拉到新提交就换新版 install.sh 从头跑，免得旧脚本装新代码。
if [ "$NO_PULL" = 0 ] && [ -d "$APP/.git" ] && command -v git >/dev/null 2>&1; then
  OWNER="$(stat -c %U "$APP")"
  if [ "$OWNER" = root ]; then
    g() { git -C "$APP" "$@"; }
  else
    OWNER_HOME="$(getent passwd "$OWNER" | cut -d: -f6)"
    g() { runuser -u "$OWNER" -- env HOME="$OWNER_HOME" git -C "$APP" "$@"; }
  fi
  OLD="$(g rev-parse HEAD)"
  g pull --ff-only -q || { echo "❌ git pull 失败（没联网、本地改过代码或和远端分叉了）。处理好再重跑；只想用现在的代码装：bash install.sh --no-pull"; exit 1; }
  NEW="$(g rev-parse HEAD)"
  if [ "$OLD" != "$NEW" ]; then
    echo "✔ 代码已更新 ${OLD:0:7} → ${NEW:0:7}，用新版 install.sh 重新开始"
    exec bash "$APP/install.sh" --no-pull
  fi
  echo "✔ 代码已是最新（${NEW:0:7}）"
fi

# ---- 1.5 端口（只问一次，回车用默认；前端由后端同端口托管，无需第二个端口）----
# 非交互运行（管道/CI）不问，直接用默认；也可 PORT=xxxx bash install.sh 预设跳过询问。
# 升级时默认沿用现有服务的端口，免得自定义端口被悄悄改回 12345。
OLD_PORT="$(sed -n 's/^ExecStart=.*--port \([0-9][0-9]*\).*/\1/p' "/etc/systemd/system/${SVC}.service" 2>/dev/null | head -1 || true)"
PORT_DEFAULT="${OLD_PORT:-$PORT_DEFAULT}"
if [ -z "${PORT:-}" ] && [ -t 0 ]; then
  read -r -p "服务端口（前端+API 同一端口）[${PORT_DEFAULT}]: " PORT
fi
PORT="${PORT:-$PORT_DEFAULT}"
case "$PORT" in *[!0-9]*|'') echo "❌ 端口必须是数字: $PORT"; exit 1;; esac
[ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || { echo "❌ 端口超范围(1-65535): $PORT"; exit 1; }
echo "✔ 端口: $PORT"

# ---- 2. 确保 uv 可用（始终显式加 PATH，不依赖登录 shell 的 source）----
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  echo "→ 安装 uv …"
  apt-get update -qq
  apt-get install -y -qq curl ca-certificates
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi
command -v uv >/dev/null 2>&1 || { echo "❌ uv 安装失败，检查容器能否联网"; exit 1; }
echo "✔ uv $(uv --version)"

# ---- 3. 虚拟环境 + 依赖（uv 下载独立 CPython，与系统 python 版本无关）----
cd "$BACKEND"
uv python install "$PYVER"
# 【只在没有 venv、或它的 Python 版本不对时才重建】`uv venv` 会把已有目录整个换掉——
# 升级路径 git pull && bash deploy.sh 每次都这么干，等于在正在运行的服务脚下抽掉
# site-packages；而依赖有变化时 uv pip install 装进现有环境就够了。真要重建先停服务。
if [ ! -x "$BACKEND/.venv/bin/python" ] || ! "$BACKEND/.venv/bin/python" -V 2>/dev/null | grep -q " $PYVER"; then
  systemctl stop "$SVC" 2>/dev/null || true
  uv venv --clear --python "$PYVER"
fi
uv pip install -r requirements.txt

PY="$BACKEND/.venv/bin/python"
UVICORN="$BACKEND/.venv/bin/uvicorn"
[ -x "$PY" ]      || { echo "❌ 虚拟环境没建出来：$PY"; exit 1; }
[ -x "$UVICORN" ] || { echo "❌ uvicorn 没装上：$UVICORN"; exit 1; }
"$PY" -c "import fastapi, uvicorn, httpx, feedparser, websockets, PIL, segno" || { echo "❌ 依赖没装全"; exit 1; }
echo "✔ 依赖 OK（$("$PY" -V)）"

# ---- 4. systemd（路径用上面检测到的，杜绝写错）----
cat > "/etc/systemd/system/${SVC}.service" <<EOF
[Unit]
Description=Hiyori Dashboard
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=$BACKEND
ExecStart="$UVICORN" main:app --host 0.0.0.0 --port $PORT
Restart=always
RestartSec=5
# uvicorn 的访问日志走 stdout；systemd 下 stdout 不是终端，Python 会按 8KB 块缓冲，
# journalctl -f 里访问日志会一批一批地迟到。关掉缓冲。
Environment=PYTHONUNBUFFERED=1
# 只读取自己的代码 + 出网抓数据，不需要写系统任何位置，也不需要任何特权。
# 以下限制都不影响运行，但能把「万一被上游数据打穿」的后果限制住。
# ProtectHome 用 read-only：仓库常放在 /root 或 /home，只需要读（写不了 __pycache__ 时
# Python 会静默跳过缓存，不报错）。
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=read-only
ProtectKernelTunables=true
ProtectControlGroups=true
RestrictSUIDSGID=true
CapabilityBoundingSet=
AmbientCapabilities=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$SVC" >/dev/null 2>&1 || true
systemctl restart "$SVC"
sleep 3

# is-active 还不够：Restart=always 时崩溃重启循环里也可能瞬时是 active。
# 真去打一次接口，确认端口上确实是本服务在应答。
health_ok() {
  command -v curl >/dev/null 2>&1 || return 0     # 没 curl 就只信 is-active
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    curl -fsS --max-time 3 "http://127.0.0.1:${PORT}/api/config" >/dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}

if systemctl is-active --quiet "$SVC" && health_ok; then
  IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
  echo
  echo "✅ 部署完成 → http://${IP:-<机器IP>}:${PORT}"
  echo "   平板全屏打开上面地址即可（kiosk 快捷方式见 README §2）。"
  echo "   API 文档: http://${IP:-<机器IP>}:${PORT}/docs"
  echo "   想预览地震全屏：在 backend/config_local.py 里写一行 ENABLE_DEMO = True 并重启，"
  echo "   访问 /api/demo/quake 看完后删掉这一行（该接口无鉴权，开着谁都能触发假警报）。"
  echo
  echo "   日志: journalctl -u ${SVC} -f     重启: systemctl restart ${SVC}"
  echo "   升级: bash install.sh（会自动 git pull）     卸载: bash install.sh --uninstall"
else
  echo "❌ 启动失败或端口 ${PORT} 无应答（端口被占用？看下面日志）："
  journalctl -u "$SVC" -n 30 --no-pager
  exit 1
fi
