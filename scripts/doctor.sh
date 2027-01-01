#!/usr/bin/env bash
# 部署体检：服务状态、监听端口、配置校验、订阅一致性、最近错误
# 用法: sudo bash scripts/doctor.sh [--verify]

set -u

SB_DIR=/etc/sing-box

echo "== systemd =="
for u in sing-box argo-warp-1 argo-warp-2 argo-warp-3 argo-warp-4 \
         argo-direct-1 argo-direct-2 argo-direct-3 argo-direct-4 \
         argo-sub-sync.timer argo-named nginx; do
  printf '  %-22s %s\n' "$u" "$(systemctl is-active "$u" 2>/dev/null || true)"
done

echo "== 监听端口 =="
ss -ltnup 2>/dev/null | grep -E ':(17968|17969|17970|17971|18081|18082|18083|18084|18085|18086|18087|18088|18091|18092|18093|18094|18095)\b' || echo "  （无匹配）"

echo "== 配置校验 =="
if [ -x "$SB_DIR/sing-box" ]; then
  "$SB_DIR/sing-box" check -C "$SB_DIR/conf" && echo "  CONFIG_OK"
else
  echo "  找不到 $SB_DIR/sing-box"
fi

echo "== 订阅一致性 =="
python3 - <<'EOF'
import base64
import json

url_raw = open("/etc/sing-box/url.txt", "rb").read()
sub_raw = open("/etc/sing-box/sub.txt", "rb").read()
print("  url.txt lines:", len([x for x in url_raw.splitlines() if x.strip()]))
print("  sub.txt == base64(url.txt):", base64.b64decode(sub_raw) == url_raw)
try:
    st = json.load(open("/etc/sing-box/sbaw-state.json"))
    print("  quick:", st.get("quick"))
    print("  named:", (st.get("named") or {}).get("hostnames"))
except Exception as e:
    print("  state 读取失败:", e)
EOF

echo "== 最近错误日志 =="
tail -n 20 "$SB_DIR/sb.log" 2>/dev/null || true

if [ "${1:-}" = "--verify" ] && command -v sbaw-verify >/dev/null 2>&1; then
  echo "== 节点验证 =="
  sbaw-verify
fi
