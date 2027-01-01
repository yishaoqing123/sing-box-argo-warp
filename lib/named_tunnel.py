#!/usr/bin/env python3
"""通过 Cloudflare API 创建命名隧道并自动部署 cloudflared。

需要 API Token 权限：
  Account -> Cloudflare Tunnel -> Edit
  Account -> Account Settings -> Read
  Zone    -> Zone -> Read
  Zone    -> DNS -> Edit

创建 5 个主机名（默认）：warp1..4.<域名>、direct1.<域名>
→ CNAME <tunnel_id>.cfargotunnel.com（橙云代理）
→ ingress 指向本机 18091..18095 的 sing-box 入站。
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import common

API = "https://api.cloudflare.com/client/v4"
DEFAULT_TUNNEL_NAME = "singbox-argo-warp"
UNIT_PATH = "/etc/systemd/system/argo-named.service"


class CFError(RuntimeError):
    pass


def cf(method, path, token, body=None):
    url = API + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            out = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "ignore")[:800]
        raise CFError("Cloudflare API %s %s -> HTTP %s: %s" % (method, path, e.code, detail))
    if not out.get("success", False):
        raise CFError("Cloudflare API %s %s -> %s" % (method, path, json.dumps(out.get("errors"))[:800]))
    return out.get("result")


def write_unit(sb_dir, token_path):
    unit = """[Unit]
Description=Cloudflare named tunnel (sing-box-argo-warp)
After=network-online.target sing-box.service
Wants=network-online.target

[Service]
Type=simple
NoNewPrivileges=yes
TimeoutStartSec=0
ExecStart=/bin/sh -c "/usr/local/bin/cloudflared tunnel --no-autoupdate --edge-ip-version auto --protocol http2 run --token-file %s > %s/argo-named.log 2>&1"
Restart=on-failure
RestartSec=5s

[Install]
WantedBy=multi-user.target
""" % (token_path, sb_dir)
    with open(UNIT_PATH, "w", encoding="utf-8") as f:
        f.write(unit)
    os.chmod(UNIT_PATH, 0o644)


def all_resolve(hosts, timeout=0):
    deadline = time.time() + timeout
    while True:
        ok = True
        for h in hosts:
            try:
                socket.getaddrinfo(h, 443, type=socket.SOCK_STREAM)
            except OSError:
                ok = False
        if ok or time.time() >= deadline:
            return ok
        time.sleep(2)


def main():
    ap = argparse.ArgumentParser(description="Cloudflare 命名隧道自动部署")
    ap.add_argument("--dir", default=common.SB_DIR)
    ap.add_argument("--token-file", required=True)
    ap.add_argument("--domain", required=True)
    ap.add_argument("--account-id", default="")
    ap.add_argument("--tunnel-name", default=DEFAULT_TUNNEL_NAME)
    ap.add_argument("--prefix", default="", help="主机名前缀，如 sba- -> sba-warp1.example.com")
    ap.add_argument("--no-service", action="store_true", help="只创建隧道/配置/订阅，不启动 systemd")
    args = ap.parse_args()

    sb_dir = args.dir
    common.SB_DIR = sb_dir
    common.STATE_FILE = os.path.join(sb_dir, "sbaw-state.json")

    token = open(args.token_file, "r", encoding="utf-8").read().strip()
    if not token:
        raise SystemExit("token 文件为空")

    v = cf("GET", "/user/tokens/verify", token)
    print("NAMED token_status=%s" % (v or {}).get("status"))

    accounts = cf("GET", "/accounts?per_page=50", token) or []
    if args.account_id:
        account_id = args.account_id
    elif len(accounts) == 1:
        account_id = accounts[0]["id"]
    elif len(accounts) > 1:
        names = ", ".join("%s(%s)" % (a.get("name"), a["id"]) for a in accounts)
        raise SystemExit("有多个 Cloudflare 账号，请用 --account-id 指定: " + names)
    else:
        raise SystemExit("没有可用的 Cloudflare 账号（token 权限是否包含 Account Settings: Read?）")

    zones = cf("GET", "/zones?name=" + urllib.parse.quote(args.domain), token) or []
    if not zones:
        raise SystemExit("找不到域名 %s 的 zone（token 是否包含 Zone:Read?）" % args.domain)
    zone_id = zones[0]["id"]

    existing = (
        cf(
            "GET",
            "/accounts/%s/cfd_tunnel?name=%s&is_deleted=false"
            % (account_id, urllib.parse.quote(args.tunnel_name)),
            token,
        )
        or []
    )
    if existing:
        tunnel_id = existing[0]["id"]
        print("NAMED reuse_tunnel=%s" % args.tunnel_name)
    else:
        t = cf(
            "POST",
            "/accounts/%s/cfd_tunnel" % account_id,
            token,
            {"name": args.tunnel_name, "config_src": "cloudflare"},
        )
        tunnel_id = t["id"]
        print("NAMED created_tunnel=%s" % args.tunnel_name)

    p = args.prefix
    hosts_warp = ["%swarp%d.%s" % (p, i + 1, args.domain) for i in range(4)]
    hosts_direct = ["%sdirect1.%s" % (p, args.domain)]

    ingress = []
    for i, h in enumerate(hosts_warp):
        ingress.append({"hostname": h, "service": "http://127.0.0.1:%d" % common.NAMED_WARP_PORTS[i]})
    ingress.append({"hostname": hosts_direct[0], "service": "http://127.0.0.1:%d" % common.NAMED_DIRECT_PORT})
    ingress.append({"service": "http_status:404"})

    cf(
        "PUT",
        "/accounts/%s/cfd_tunnel/%s/configurations" % (account_id, tunnel_id),
        token,
        {"config": {"ingress": ingress}},
    )

    content = tunnel_id + ".cfargotunnel.com"
    for h in hosts_warp + hosts_direct:
        recs = cf("GET", "/zones/%s/dns_records?name=%s" % (zone_id, urllib.parse.quote(h)), token) or []
        if recs:
            rec = recs[0]
            if rec.get("type") == "CNAME" and rec.get("content", "").rstrip(".") == content:
                continue
            raise SystemExit(
                "DNS 记录已存在且不是本隧道的 CNAME：%s (%s -> %s)，请先处理"
                % (h, rec.get("type"), rec.get("content"))
            )
        cf(
            "POST",
            "/zones/%s/dns_records" % zone_id,
            token,
            {"type": "CNAME", "name": h, "content": content, "proxied": True, "ttl": 1},
        )

    tunnel_token = cf("GET", "/accounts/%s/cfd_tunnel/%s/token" % (account_id, tunnel_id), token)
    if isinstance(tunnel_token, dict):
        tunnel_token = tunnel_token.get("token", "")
    if not tunnel_token:
        raise SystemExit("无法取得隧道 token")

    token_path = os.path.join(sb_dir, "singbox-argo.token")
    with open(token_path, "w", encoding="utf-8") as f:
        f.write(tunnel_token + "\n")
    os.chmod(token_path, 0o600)

    state = common.load_state()
    state["named"] = {
        "domain": args.domain,
        "hostnames": {"warp": hosts_warp, "direct": hosts_direct},
        "tunnel_id": tunnel_id,
        "zone_id": zone_id,
        "account_id": account_id,
    }
    common.save_state(state)
    n = common.write_url_files(state, sb_dir)
    print("NAMED hostnames=%s urls=%d" % (",".join(hosts_warp + hosts_direct), n))

    if not args.no_service:
        write_unit(sb_dir, token_path)
        subprocess.run(["systemctl", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "enable", "--now", "argo-named.service"], check=True)
        print("NAMED service=argo-named.service")

    if all_resolve(hosts_warp + hosts_direct, timeout=60):
        print("NAMED dns=ok")
    else:
        print("NAMED dns=pending (等待 1-2 分钟后再试)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
