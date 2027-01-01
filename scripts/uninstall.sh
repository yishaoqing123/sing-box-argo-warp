#!/usr/bin/env bash
# 卸载本脚本部署的全部组件（会删除配置、密钥、订阅与 systemd 单元）
# 用法: sudo bash scripts/uninstall.sh [--yes]

set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 root 运行: sudo bash scripts/uninstall.sh" >&2
  exit 1
fi

if [ "${1:-}" != "--yes" ]; then
  read -r -p "将删除 sing-box / WARP / Argo 的全部配置与单元，确定？[y/N] " ans
  case "$ans" in
    y|Y) ;;
    *) echo "已取消"; exit 0 ;;
  esac
fi

systemctl disable --now sing-box.service 2>/dev/null || true
for i in 1 2 3 4; do
  for k in warp direct; do
    systemctl disable --now "argo-$k-$i.service" 2>/dev/null || true
  done
done
systemctl disable --now argo-sub-sync.timer 2>/dev/null || true
systemctl disable --now argo-named.service 2>/dev/null || true

rm -f /etc/systemd/system/sing-box.service
rm -f /etc/systemd/system/argo-*.service /etc/systemd/system/argo-sub-sync.timer
rm -rf /etc/systemd/system/argo-*.service.d
systemctl daemon-reload

rm -rf /etc/sing-box /var/lib/sbaw /usr/local/lib/sbaw
rm -f /usr/local/bin/sbaw-gen /usr/local/bin/sbaw-sync /usr/local/bin/sbaw-scan \
      /usr/local/bin/sbaw-verify /usr/local/bin/sbaw-named \
      /usr/local/bin/cloudflared /usr/local/bin/wgcf

rm -f /etc/nginx/conf.d/sbaw-sub.conf
if command -v nginx >/dev/null 2>&1; then
  nginx -t >/dev/null 2>&1 && systemctl reload nginx 2>/dev/null || true
fi

echo "已卸载 sing-box-argo-warp。"
