#!/usr/bin/env bash
# sing-box + Cloudflare WARP + Cloudflare Argo Tunnel 一键部署
#
#   curl -fsSL https://raw.githubusercontent.com/yishaoqing123/sing-box-argo-warp/main/install.sh | sudo bash
#
# 可选参数（传给 bash）：
#   ... | sudo bash -s -- --token <CF_API_TOKEN> --domain example.com
#
# 详见 README.md / docs/ 目录。

set -Eeuo pipefail

REPO="yishaoqing123/sing-box-argo-warp"
BRANCH="${SBAW_BRANCH:-main}"
SINGBOX_VERSION="${SINGBOX_VERSION:-1.12.12}"
WGCF_VERSION="${WGCF_VERSION:-2.3.1}"

SB_DIR=/etc/sing-box
STATE_DIR=/var/lib/sbaw
LIB_DIR=/usr/local/lib/sbaw
BIN_DIR=/usr/local/bin

PUBLIC_IP=""
WARP_PEERS=""
CF_IPS=""
TOKEN=""
TOKEN_FILE=""
DOMAIN=""
PREFIX=""
SKIP_VERIFY=0
SKIP_DEPS=0
WAIT_SECONDS="${SBAW_WAIT_SECONDS:-300}"

log() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
sing-box + WARP + Argo Tunnel 一键部署（全新 Debian/Ubuntu 机器）

用法: sudo bash install.sh [选项]

  --ip IP              本机公网 IPv4（默认自动探测）
  --warp-peers "a,b,c,d"  4 个 WARP 对端 IP（默认使用内置优选）
  --cf-ips "a,b,c"     命名隧道节点用的 Cloudflare 优选 IP（可选）
  --token TOKEN        Cloudflare API Token（启用命名隧道）
  --token-file FILE    从文件读 Cloudflare API Token
  --domain DOMAIN      域名，如 example.com（与 --token 一起用）
  --prefix PREFIX      命名隧道主机名前缀，如 sba-（可选）
  --wait-seconds N     等待快速隧道域名生效的最长秒数（默认 300）
  --skip-deps          跳过 apt 安装依赖
  --skip-verify        跳过部署后验证
  -h, --help           显示帮助
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --ip) PUBLIC_IP="$2"; shift 2 ;;
    --warp-peers) WARP_PEERS="$2"; shift 2 ;;
    --cf-ips) CF_IPS="$2"; shift 2 ;;
    --token) TOKEN="$2"; shift 2 ;;
    --token-file) TOKEN_FILE="$2"; shift 2 ;;
    --domain) DOMAIN="$2"; shift 2 ;;
    --prefix) PREFIX="$2"; shift 2 ;;
    --wait-seconds) WAIT_SECONDS="$2"; shift 2 ;;
    --skip-deps) SKIP_DEPS=1; shift ;;
    --skip-verify) SKIP_VERIFY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数: $1（--help 查看用法）" ;;
  esac
done

if [ -n "$TOKEN" ] && [ -n "$TOKEN_FILE" ]; then die "--token 与 --token-file 只能给一个"; fi
if [ -z "$TOKEN" ] && [ -n "$TOKEN_FILE" ]; then TOKEN="$(cat "$TOKEN_FILE")"; fi
if [ -n "$TOKEN" ] && [ -z "$DOMAIN" ]; then die "启用命名隧道需要 --domain"; fi
if [ -n "$DOMAIN" ] && [ -z "$TOKEN" ]; then die "启用命名隧道需要 --token 或 --token-file"; fi

[ "$(id -u)" -eq 0 ] || die "请用 root 运行（sudo bash install.sh）"

case "$(uname -m)" in
  x86_64|amd64) ARCH=amd64 ;;
  aarch64|arm64) ARCH=arm64 ;;
  *) die "不支持的架构: $(uname -m)（支持 x86_64 / aarch64）" ;;
esac

if [ -e "$SB_DIR/sing-box" ] || [ -f "$SB_DIR/conf/inbounds.json" ]; then
  die "检测到已有 sing-box 部署（$SB_DIR）。本脚本面向全新机器，不会覆盖现有配置；如需重装请先运行 scripts/uninstall.sh。"
fi

trap 'rc=$?; if [ $rc -ne 0 ]; then echo "[x] 第 $LINENO 行失败: $BASH_COMMAND" >&2; fi' ERR
TMP=""
trap 'rm -rf "${TMP:-}"' EXIT

# ---------------------------------------------------------------- 依赖
if [ "$SKIP_DEPS" -eq 0 ]; then
  if command -v apt-get >/dev/null 2>&1; then
    log "安装系统依赖 ..."
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -y -qq >/dev/null 2>&1 || warn "apt-get update 失败，继续尝试"
    apt-get install -y -qq --no-install-recommends \
      curl ca-certificates python3 tar gzip openssl nginx iproute2 >/dev/null 2>&1 \
      || die "apt-get install 失败"
  else
    warn "没有 apt-get，请自行确认 curl/python3/openssl/nginx 已安装"
  fi
fi
for c in curl python3 openssl; do
  command -v "$c" >/dev/null 2>&1 || die "缺少依赖: $c"
done

# ---------------------------------------------------------------- 源码
SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi
if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/lib/common.py" ]; then
  SRC="$SCRIPT_DIR"
else
  log "下载项目源码 ..."
  TMP="$(mktemp -d)"
  curl -fsSL "https://github.com/${REPO}/archive/refs/heads/${BRANCH}.tar.gz" -o "$TMP/src.tgz" \
    || die "下载源码失败，请检查网络"
  tar -xzf "$TMP/src.tgz" -C "$TMP" --strip-components=1
  SRC="$TMP"
fi
[ -f "$SRC/lib/common.py" ] || die "找不到 lib/common.py（源码不完整？）"

mkdir -p "$LIB_DIR" "$BIN_DIR"
cp -f "$SRC"/lib/*.py "$LIB_DIR"/
chmod 755 "$LIB_DIR"/*.py

make_wrapper() {
  printf '#!/bin/sh\nexec python3 %s/%s "$@"\n' "$LIB_DIR" "$2" > "$BIN_DIR/$1"
  chmod 755 "$BIN_DIR/$1"
}
make_wrapper sbaw-gen gen_config.py
make_wrapper sbaw-sync argo_sync.py
make_wrapper sbaw-scan cfscan.py
make_wrapper sbaw-verify verify.py
make_wrapper sbaw-named named_tunnel.py

# ---------------------------------------------------------------- 二进制
log "安装 sing-box v${SINGBOX_VERSION} (linux-${ARCH}) ..."
mkdir -p "$SB_DIR"
chmod 755 "$SB_DIR"
if [ ! -x "$SB_DIR/sing-box" ]; then
  TMP="${TMP:-$(mktemp -d)}"
  curl -fsSL "https://github.com/SagerNet/sing-box/releases/download/v${SINGBOX_VERSION}/sing-box-${SINGBOX_VERSION}-linux-${ARCH}.tar.gz" \
    -o "$TMP/sing-box.tgz" || die "下载 sing-box 失败"
  tar -xzf "$TMP/sing-box.tgz" -C "$TMP"
  install -m 755 "$TMP/sing-box-${SINGBOX_VERSION}-linux-${ARCH}/sing-box" "$SB_DIR/sing-box"
fi

if [ ! -x "$BIN_DIR/cloudflared" ]; then
  log "安装 cloudflared ..."
  curl -fsSL "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${ARCH}" \
    -o "$BIN_DIR/cloudflared" || die "下载 cloudflared 失败"
  chmod 755 "$BIN_DIR/cloudflared"
fi

if [ ! -x "$BIN_DIR/wgcf" ]; then
  log "安装 wgcf v${WGCF_VERSION} ..."
  curl -fsSL "https://github.com/ViRb3/wgcf/releases/download/v${WGCF_VERSION}/wgcf_${WGCF_VERSION}_linux_${ARCH}" \
    -o "$BIN_DIR/wgcf" || die "下载 wgcf 失败"
  chmod 755 "$BIN_DIR/wgcf"
fi

# ---------------------------------------------------------------- WARP 账号
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR"
for i in 1 2 3 4; do
  d="$STATE_DIR/warp-$i"
  mkdir -p "$d"
  chmod 700 "$d"
  if [ ! -s "$d/wgcf-profile.conf" ]; then
    log "注册 WARP 账号 $i/4 ..."
    ( cd "$d" && "$BIN_DIR/wgcf" register --accept-tos >register.log 2>&1 && "$BIN_DIR/wgcf" generate >generate.log 2>&1 ) \
      || die "wgcf 注册失败（Cloudflare 可能限流，稍后重试）: $d/register.log"
    chmod 600 "$d/wgcf-profile.conf" "$d/wgcf-account.toml" 2>/dev/null || true
  fi
done

# ---------------------------------------------------------------- 公网 IP / 证书
if [ -z "$PUBLIC_IP" ]; then
  PUBLIC_IP="$(curl -4 -fsS --max-time 15 https://www.cloudflare.com/cdn-cgi/trace 2>/dev/null | awk -F= '/^ip=/{print $2; exit}' || true)"
fi
[ -n "$PUBLIC_IP" ] || die "无法自动探测公网 IPv4，请用 --ip 指定"
log "公网 IPv4: $PUBLIC_IP"

if [ ! -f "$SB_DIR/cert.pem" ] || [ ! -f "$SB_DIR/private.key" ]; then
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
    -keyout "$SB_DIR/private.key" -out "$SB_DIR/cert.pem" -days 3650 \
    -subj "/CN=www.bing.com" >/dev/null 2>&1 || die "生成自签证书失败"
  chmod 600 "$SB_DIR/private.key"
  chmod 644 "$SB_DIR/cert.pem"
fi

# ---------------------------------------------------------------- 生成配置
GEN_ARGS=(--dir "$SB_DIR" --state-dir "$STATE_DIR" --public-ip "$PUBLIC_IP")
if [ -n "$WARP_PEERS" ]; then GEN_ARGS+=(--warp-peers "$WARP_PEERS"); fi
if [ -n "$CF_IPS" ]; then GEN_ARGS+=(--cf-ips "$CF_IPS"); fi
python3 "$LIB_DIR/gen_config.py" "${GEN_ARGS[@]}"

"$SB_DIR/sing-box" check -C "$SB_DIR/conf" >/dev/null || die "sing-box check 失败"

# ---------------------------------------------------------------- systemd 单元
log "写入 systemd 单元 ..."
cat > /etc/systemd/system/sing-box.service <<EOF
[Unit]
Description=sing-box service
Documentation=https://sing-box.sagernet.org
After=network.target nss-lookup.target

[Service]
Type=simple
User=root
CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_BIND_SERVICE CAP_NET_RAW
AmbientCapabilities=CAP_NET_ADMIN CAP_NET_BIND_SERVICE CAP_NET_RAW
ExecStart=$SB_DIR/sing-box run -C $SB_DIR/conf
ExecReload=/bin/kill -HUP \$MAINPID
Restart=on-failure
RestartSec=10
LimitNOFILE=infinity

[Install]
WantedBy=multi-user.target
EOF

for i in 1 2 3 4; do
  for kind in warp direct; do
    if [ "$kind" = warp ]; then port=$((18080 + i)); else port=$((18084 + i)); fi
    unit="argo-$kind-$i"
    cat > "/etc/systemd/system/$unit.service" <<EOF
[Unit]
Description=Cloudflare quick tunnel ($kind $i)
After=network-online.target sing-box.service
Wants=network-online.target

[Service]
Type=simple
NoNewPrivileges=yes
TimeoutStartSec=0
ExecStart=/bin/sh -c "$BIN_DIR/cloudflared tunnel --url http://127.0.0.1:$port --no-autoupdate --edge-ip-version auto --protocol http2 > $SB_DIR/$unit.log 2>&1"
Restart=on-failure
RestartSec=5s

[Install]
WantedBy=multi-user.target
EOF
    mkdir -p "/etc/systemd/system/$unit.service.d"
    cat > "/etc/systemd/system/$unit.service.d/autosync.conf" <<EOF
[Service]
ExecStartPost=/bin/sh -c "sleep 12; $BIN_DIR/sbaw-sync --wait 60 --interval 5 || true"
EOF
  done
done

cat > /etc/systemd/system/argo-sub-sync.service <<EOF
[Unit]
Description=Refresh trycloudflare hostnames in subscription
After=network-online.target

[Service]
Type=oneshot
ExecStart=$BIN_DIR/sbaw-sync
EOF

cat > /etc/systemd/system/argo-sub-sync.timer <<EOF
[Unit]
Description=Refresh trycloudflare hostnames every 2 minutes

[Timer]
OnBootSec=45s
OnUnitActiveSec=2min
AccuracySec=15s
Unit=argo-sub-sync.service

[Install]
WantedBy=timers.target
EOF

# ---------------------------------------------------------------- nginx 订阅
SUB_PATH="$(python3 -c "import json;print(json.load(open('$SB_DIR/sbaw-state.json'))['sub_path'])")"
cat > /etc/nginx/conf.d/sbaw-sub.conf <<EOF
server {
    listen 17969;
    listen [::]:17969;
    server_name _;
    access_log off;

    location = $SUB_PATH {
        alias $SB_DIR/sub.txt;
        default_type text/plain;
        add_header Cache-Control "no-store";
    }
    location / { return 404; }
}
EOF
if command -v nginx >/dev/null 2>&1; then
  nginx -t >/dev/null 2>&1 || die "nginx 配置检查失败（/etc/nginx/conf.d/sbaw-sub.conf）"
  systemctl enable nginx >/dev/null 2>&1 || true
  systemctl reload nginx 2>/dev/null || systemctl restart nginx
fi

# ---------------------------------------------------------------- 启动
systemctl daemon-reload
systemctl enable --now sing-box.service
sleep 2
systemctl enable --now \
  argo-warp-1.service argo-warp-2.service argo-warp-3.service argo-warp-4.service \
  argo-direct-1.service argo-direct-2.service argo-direct-3.service argo-direct-4.service
systemctl enable --now argo-sub-sync.timer

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow 17968/tcp >/dev/null 2>&1 || true
  ufw allow 17969/tcp >/dev/null 2>&1 || true
  ufw allow 17970/udp >/dev/null 2>&1 || true
  ufw allow 17971/udp >/dev/null 2>&1 || true
fi

# ---------------------------------------------------------------- 等快速隧道域名
log "等待快速隧道域名生效（最多 ${WAIT_SECONDS}s）..."
python3 "$LIB_DIR/argo_sync.py" --dir "$SB_DIR" --wait "$WAIT_SECONDS" --interval 5 || true

# ---------------------------------------------------------------- 命名隧道（可选）
if [ -n "$TOKEN" ]; then
  log "通过 Cloudflare API 部署命名隧道 ($DOMAIN) ..."
  printf '%s\n' "$TOKEN" > "$SB_DIR/.cf-token.tmp"
  chmod 600 "$SB_DIR/.cf-token.tmp"
  NAMED_ARGS=(--dir "$SB_DIR" --token-file "$SB_DIR/.cf-token.tmp" --domain "$DOMAIN")
  if [ -n "$PREFIX" ]; then NAMED_ARGS+=(--prefix "$PREFIX"); fi
  python3 "$LIB_DIR/named_tunnel.py" "${NAMED_ARGS[@]}" || die "命名隧道部署失败"
  rm -f "$SB_DIR/.cf-token.tmp"
fi

# ---------------------------------------------------------------- 验证
if [ "$SKIP_VERIFY" -eq 0 ]; then
  log "部署后验证（临时 sing-box 客户端逐个节点访问 cloudflare trace）..."
  python3 "$LIB_DIR/verify.py" --dir "$SB_DIR" --workers 4 || warn "部分节点验证失败，详见上面的 FAIL 行"
fi

# ---------------------------------------------------------------- 汇总
SUB_PATH="$(python3 -c "import json;print(json.load(open('$SB_DIR/sbaw-state.json'))['sub_path'])")"
echo
log "部署完成"
echo "  订阅地址:  http://$PUBLIC_IP:17969$SUB_PATH"
echo "  订阅文件:  $SB_DIR/sub.txt （base64，与 url.txt 同步）"
echo "  备份/状态:  $SB_DIR/sbaw-state.json"
echo "  验证命令:  sbaw-verify"
echo "  刷新域名:  sbaw-sync"
echo "  优选 IP :  sbaw-scan"
echo
warn "请确认云厂商安全组已放行: TCP 17968（vless-reality）、TCP 17969（订阅）、UDP 17970（tuic）、UDP 17971（hysteria2）"
warn "未放行时节点无法连接。Oracle Cloud 需在 VCN 的安全列表里添加入站规则。"
