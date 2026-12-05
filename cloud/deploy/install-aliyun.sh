#!/usr/bin/env bash
# WeLearn 云端控制台 —— 阿里云 ECS 一键部署
#
# 用法（在 ECS 上以 root 执行）：
#   curl -fsSL https://raw.githubusercontent.com/DawnTau/Auto_WeLearn-Mod/main/cloud/deploy/install-aliyun.sh | bash
#   或先把仓库传上去再跑：  bash cloud/deploy/install-aliyun.sh
#
# 幂等：重复执行只会更新代码并重启服务，不会丢账号数据。
#
# 支持：Ubuntu 22.04/24.04、Debian 12、Alibaba Cloud Linux 3、CentOS Stream 9
set -euo pipefail

APP_DIR=/opt/auto-welearn
DATA_DIR=/var/lib/auto-welearn
RUN_USER=welearn
PORT="${AUTOWL_PORT:-8848}"
REPO="${AUTOWL_REPO:-https://github.com/DawnTau/Auto_WeLearn-Mod.git}"
SERVICE=auto-welearn

log()  { printf '\033[32m[+]\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[!]\033[0m %s\n' "$*"; }
die()  { printf '\033[31m[x]\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 root 执行（sudo -i 或 sudo bash $0）"

# --------------------------------------------------------------------------
# 1. 系统依赖
# --------------------------------------------------------------------------
log "安装系统依赖…"
if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq git curl ca-certificates python3 python3-venv python3-pip >/dev/null
elif command -v dnf >/dev/null 2>&1; then
    dnf install -y -q git curl ca-certificates python3 python3-pip >/dev/null
elif command -v yum >/dev/null 2>&1; then
    yum install -y -q git curl ca-certificates python3 python3-pip >/dev/null
else
    die "不认识的包管理器，请手动装 git/curl/python3"
fi

PY=python3
$PY -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' \
    || die "python3 版本低于 3.8（当前 $($PY -V 2>&1)），请换 Ubuntu 22.04+ 镜像"
log "python: $($PY -V 2>&1)"

# --------------------------------------------------------------------------
# 2. 用户与目录
# --------------------------------------------------------------------------
if ! id "$RUN_USER" >/dev/null 2>&1; then
    log "创建运行用户 $RUN_USER"
    useradd -r -m -d "$APP_DIR" -s /usr/sbin/nologin "$RUN_USER" 2>/dev/null \
        || useradd -r -m -d "$APP_DIR" -s /sbin/nologin "$RUN_USER"
fi
mkdir -p "$DATA_DIR"
chown "$RUN_USER:$RUN_USER" "$DATA_DIR"
chmod 700 "$DATA_DIR"

# --------------------------------------------------------------------------
# 3. 代码
# --------------------------------------------------------------------------
# 脚本自身所在的源码目录（从 tarball 部署时可能等于 APP_DIR）
SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." 2>/dev/null && pwd || echo '')"
APP_REAL="$(cd "$APP_DIR" 2>/dev/null && pwd || echo '')"

if [ -d "$APP_DIR/.git" ]; then
    log "更新代码（git）…"
    git -C "$APP_DIR" fetch --depth 1 origin main
    git -C "$APP_DIR" reset --hard origin/main
elif [ -n "$SELF_DIR" ] && [ -f "$SELF_DIR/cloud/server.py" ] && [ "$SELF_DIR" != "$APP_REAL" ]; then
    log "从本地目录复制代码：$SELF_DIR"
    mkdir -p "$APP_DIR"
    # 必须排除账号文件和备份，否则真实学生密码会落到服务器 /opt 下
    tar -C "$SELF_DIR" \
        --exclude=.git --exclude=__pycache__ --exclude=.venv --exclude=.pytest_cache \
        --exclude='11-19accounts.txt' --exclude='accounts.txt' --exclude='accounts.csv' \
        --exclude='*.bak' --exclude='*.bak_*' --exclude='*.log' \
        -cf - . | tar -C "$APP_DIR" -xf -
elif [ -f "$APP_DIR/cloud/server.py" ]; then
    # 已经在目标目录里了（tarball 直接解到 /opt），不重复复制，否则 tar 会把自己打进自己
    log "代码已在 $APP_DIR，跳过复制"
else
    log "克隆仓库…"
    mkdir -p "$APP_DIR"
    git clone --depth 1 "$REPO" "$APP_DIR" \
        || die "git clone 失败。阿里云到 GitHub 可能不稳，请本地打包上传：
        tar czf awl.tgz --exclude=.git --exclude=__pycache__ --exclude='11-19accounts.txt' --exclude='*.bak*' -C <项目目录> .
        scp awl.tgz root@<ECS_IP>:/root/ && ssh root@<ECS_IP> 'mkdir -p $APP_DIR && tar xzf /root/awl.tgz -C $APP_DIR'"
fi

# --------------------------------------------------------------------------
# 4. 虚拟环境
# --------------------------------------------------------------------------
log "创建 venv 并安装依赖…"
if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
    $PY -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/cloud/requirements-cloud.txt"
"$APP_DIR/.venv/bin/python" -c "import fastapi, uvicorn, requests; print('[+] 依赖 OK: fastapi', fastapi.__version__)"

chown -R "$RUN_USER:$RUN_USER" "$APP_DIR"

# --------------------------------------------------------------------------
# 5. 访问令牌
# --------------------------------------------------------------------------
ENV_FILE=/etc/default/$SERVICE
if [ -f "$ENV_FILE" ] && grep -q AUTOWL_TOKEN "$ENV_FILE"; then
    TOKEN=$(grep '^AUTOWL_TOKEN=' "$ENV_FILE" | cut -d= -f2-)
    log "沿用已有令牌"
else
    TOKEN=$(head -c 32 /dev/urandom | base64 | tr -d '/+=' | head -c 24)
    log "生成新令牌"
fi

cat > "$ENV_FILE" <<EOF
AUTOWL_HOST=0.0.0.0
AUTOWL_PORT=$PORT
AUTOWL_DATA=$DATA_DIR
AUTOWL_TOKEN=$TOKEN
EOF
chmod 600 "$ENV_FILE"

# --------------------------------------------------------------------------
# 6. systemd
# --------------------------------------------------------------------------
log "写入 systemd 单元…"
cat > /etc/systemd/system/$SERVICE.service <<EOF
[Unit]
Description=WeLearn 云端控制台
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
Group=$RUN_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
ExecStart=$APP_DIR/.venv/bin/python -m cloud.server
Restart=on-failure
RestartSec=3

NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$DATA_DIR
StateDirectory=$(basename $DATA_DIR)
StateDirectoryMode=0700

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now $SERVICE >/dev/null
sleep 2
systemctl restart $SERVICE
sleep 2

# --------------------------------------------------------------------------
# 7. 防火墙（云上还要在安全组放行）
# --------------------------------------------------------------------------
if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
    firewall-cmd --permanent --add-port=$PORT/tcp >/dev/null && firewall-cmd --reload >/dev/null
    log "firewalld 已放行 $PORT/tcp"
elif command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q active; then
    ufw allow $PORT/tcp >/dev/null
    log "ufw 已放行 $PORT/tcp"
fi

# --------------------------------------------------------------------------
# 8. 自检
# --------------------------------------------------------------------------
log "健康检查…"
HEALTH=$(curl -fsS --max-time 5 "http://127.0.0.1:$PORT/health" || true)
if [ -z "$HEALTH" ]; then
    echo "----- journalctl -u $SERVICE -n 30 -----"
    journalctl -u $SERVICE -n 30 --no-pager || true
    die "服务未起来，日志见上"
fi

PUBLIC_IP=$(curl -fsS --max-time 3 https://api.ipify.org 2>/dev/null || curl -fsS --max-time 3 http://100.100.100.200/latest/meta-data/eipv4 2>/dev/null || echo '<ECS公网IP>')

cat <<EOF

============================================================
 部署完成
============================================================
 健康检查 : $HEALTH
 访问地址 : http://$PUBLIC_IP:$PORT
 访问令牌 : $TOKEN

 第一次打开页面会提示输入令牌，粘贴上面这串即可。
 令牌存在 $ENV_FILE（0600），改了要 systemctl restart $SERVICE。

 数据目录 : $DATA_DIR/accounts.json （0600，明文密码）
 服务状态 : systemctl status $SERVICE
 实时日志 : journalctl -u $SERVICE -f

 如果打不开，检查阿里云「安全组」是否放行了 $PORT/tcp。
============================================================

EOF
