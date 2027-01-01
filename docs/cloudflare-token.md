# Cloudflare API Token 与命名隧道

命名隧道（named tunnel）用你自己的域名，域名固定、不随重启变化，走 Cloudflare 边缘的 443 端口。
`install.sh --token ... --domain ...` 会调用 `lib/named_tunnel.py` 全自动完成：

1. `GET /user/tokens/verify` 验证 token
2. `GET /accounts`、`GET /zones?name=<domain>` 找到 account id 与 zone id
3. 查找同名隧道 `singbox-argo-warp`，没有就 `POST /accounts/{id}/cfd_tunnel` 创建
4. `PUT .../configurations` 写入 ingress：

   | hostname | service |
   | --- | --- |
   | `warp1.<domain>` | `http://127.0.0.1:18091` |
   | `warp2.<domain>` | `http://127.0.0.1:18092` |
   | `warp3.<domain>` | `http://127.0.0.1:18093` |
   | `warp4.<domain>` | `http://127.0.0.1:18094` |
   | `direct1.<domain>` | `http://127.0.0.1:18095` |
   | （兜底） | `http_status:404` |

5. 在 zone 里给这 5 个主机名建 **CNAME → `<tunnel_id>.cfargotunnel.com`**，`proxied=true`
   （已存在同名 CNAME 且指向本隧道就复用；指向别的目标会报错退出）
6. `GET .../cfd_tunnel/{id}/token` 拿隧道 token → `/etc/sing-box/singbox-argo.token`（600）
7. 写 `/etc/systemd/system/argo-named.service` 并 `systemctl enable --now`
8. 把 hostname 写进 `sbaw-state.json` 的 `named`，重生成订阅

之后订阅里会多出 5 个（× cf_ips 个数）`CF-命名→…` 节点。

## 创建 API Token

Cloudflare 后台 → 右上角头像 → **My Profile** → **API Tokens** → **Create Token**
→ 最下方 **Create Custom Token**：

| 权限（Permissions） | 级别 |
| --- | --- |
| Account → Cloudflare Tunnel | Edit |
| Account → Account Settings | Read |
| Zone → Zone | Read |
| Zone → DNS | Edit |

- **Account Resources**：Include → 你的账号
- **Zone Resources**：Include → 你要用的域名（或 All zones）
- TTL 建议选一个过期时间

创建后把 token 复制下来（只显示一次）。

## 验证 token 是否可用

```bash
curl -s https://api.cloudflare.com/client/v4/user/tokens/verify \
  -H "Authorization: Bearer <TOKEN>" | python3 -m json.tool
# 期望: "status": "active", "success": true

curl -s "https://api.cloudflare.com/client/v4/accounts" \
  -H "Authorization: Bearer <TOKEN>" | python3 -m json.tool   # 需要 Account Settings:Read

curl -s "https://api.cloudflare.com/client/v4/zones?name=example.com" \
  -H "Authorization: Bearer <TOKEN>" | python3 -m json.tool   # 需要 Zone:Read
```

## 已经有域名 / 已经有隧道？

- **域名不在这个 Cloudflare 账号下**：需要先把域名接入 Cloudflare（NS 指向 CF），zone 才能查到。
- **已经有 `singbox-argo-warp` 同名隧道**：`named_tunnel.py` 会复用它（并覆盖它的 ingress 配置）。
- **已存在 `warp1.example.com` 的 DNS 记录**：如果不是指向该隧道的 CNAME，脚本会停下并提示，先自行处理这条记录。
- **不想用默认名字**：`sbaw-named --domain example.com --token-file ... --tunnel-name mytunnel`（`install.sh` 没有暴露这个参数，可装完后手动跑）。

## 手工重跑 / 换域名

```bash
# 把 token 存到文件（600）
install -m 600 /dev/null /root/cf-token.txt
nano /root/cf-token.txt

sbaw-named --domain new.example.com --token-file /root/cf-token.txt --prefix new-
sbaw-verify
```

`sbaw-named` 可以重复执行（幂等）：隧道存在就复用，DNS 存在且指向正确就跳过，unit 会重写并 `systemctl enable --now`。
旧的 hostname 会留在 `state["named"]` 里被新的替换（旧 DNS 记录不会自动删除，需要的话去 Cloudflare 后台删）。

## 命名隧道的日常

```bash
systemctl status argo-named
journalctl -u argo-named -n 30 --no-pager
tail -n 30 /etc/sing-box/argo-named.log
```

日志里应该能看到 `Registered tunnel connection`（通常是 KIX/日本节点，`--edge-ip-version auto`、`--protocol http2`）。

## 不用 API、手动在 Cloudflare 后台配（备选）

1. Zero Trust → Networks → Tunnels → Create a tunnel → Cloudflared → 起名 `singbox-argo-warp`
2. 复制页面给的 `cloudflared service install <TOKEN>` 里的 token（或者用 `cloudflared tunnel run --token <TOKEN>`）
3. 在 Public Hostnames 里加 5 条：
   `warp1.example.com → http://127.0.0.1:18091` … `warp4 → 18094`，`direct1 → 18095`
4. 把 token 写到 `/etc/sing-box/singbox-argo.token`，然后：

```bash
printf '%s\n' '<TOKEN>' > /etc/sing-box/singbox-argo.token
chmod 600 /etc/sing-box/singbox-argo.token
cat > /etc/systemd/system/argo-named.service <<'EOF'
[Unit]
Description=Cloudflare named tunnel (sing-box-argo-warp)
After=network-online.target sing-box.service
Wants=network-online.target

[Service]
Type=simple
NoNewPrivileges=yes
TimeoutStartSec=0
ExecStart=/bin/sh -c "/usr/local/bin/cloudflared tunnel --no-autoupdate --edge-ip-version auto --protocol http2 run --token-file /etc/sing-box/singbox-argo.token > /etc/sing-box/argo-named.log 2>&1"
Restart=on-failure
RestartSec=5s

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload && systemctl enable --now argo-named
```

5. 最后把主机名写进 state 并重生成订阅：

```bash
python3 - <<'EOF'
import json
p = "/etc/sing-box/sbaw-state.json"
s = json.load(open(p))
s["named"] = {
    "domain": "example.com",
    "hostnames": {
        "warp": ["warp1.example.com", "warp2.example.com", "warp3.example.com", "warp4.example.com"],
        "direct": ["direct1.example.com"],
    },
}
json.dump(s, open(p, "w"), ensure_ascii=False, indent=2)
EOF
sbaw-gen --dir /etc/sing-box --state-dir /var/lib/sbaw
systemctl restart sing-box
sbaw-verify
```

（`sbaw-gen` 会重新生成 config 和 url.txt/sub.txt，不会改 UUID/密码等秘密。）
