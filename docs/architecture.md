# 架构说明

## 一图流

```
                 ┌────────────────────────── 你的 VPS ──────────────────────────┐
 客户端           │                                                              │
   │ VLESS-Reality │  sing-box  ── vless-reality :17968 (TCP)  ─┐                 │
   ├───────────────┤              hysteria2      :17971 (UDP)  ─┤                 │
   │ Hysteria2     │              tuic           :17970 (UDP)  ─┤                 │
   ├───────────────┤                                            ├─ route rules → 4 个 WARP endpoint
   │ TUIC          │  cloudflared 快速隧道 ×8 (18081-18088)      │                  │
   ├───────────────┤    └→ vmess ws 127.0.0.1 入站 ──────────────┤                  ↓
   │ VMess-WS      │  cloudflared 命名隧道 ×1 (18091-18095)      │            Cloudflare WARP
   └───────────────┘    └→ vmess ws 127.0.0.1 入站 ──────────────┘                 │
                                                                                   ↓
                                                                              互联网
```

客户端 → Cloudflare 边缘（橙云 / 任意 CF 优选 IP）→ cloudflared 隧道 → 本机 sing-box VMess-WS 入站
→ 按入站编号路由到 `warp-out-1/2/3` / `wireguard-out`（WARP）或 `direct`（VPS 直出）。

## 进程 / systemd 单元

| 单元 | 作用 |
| --- | --- |
| `sing-box.service` | 主进程：`/etc/sing-box/sing-box run -C /etc/sing-box/conf` |
| `argo-warp-1..4.service` | 4 条快速隧道 → `http://127.0.0.1:18081..18084`（WARP 出口） |
| `argo-direct-1..4.service` | 4 条快速隧道 → `http://127.0.0.1:18085..18088`（直出） |
| `argo-named.service` | 命名隧道（Cloudflare API 创建的 `singbox-argo-warp`）→ 18091..18095 |
| `argo-sub-sync.timer` | 每 2 分钟执行 `sbaw-sync`，刷新快速隧道域名到订阅 |
| `nginx.service` | 17969 端口提供 `/etc/sing-box/sub.txt`（路径 = state 的 `sub_path`） |

快速隧道的每个单元都有一个 drop-in：

```
/etc/systemd/system/argo-warp-1.service.d/autosync.conf
[Service]
ExecStartPost=/bin/sh -c "sleep 12; /usr/local/bin/sbaw-sync --wait 60 --interval 5 || true"
```

启动后等 12 秒，然后跑一次同步（等域名可解析，最长 60 秒）。

## 端口与入站

| 入站 tag | 监听 | 端口 | 传输 | 出口 |
| --- | --- | --- | --- | --- |
| `vless-reality` | `::` | 17968/tcp | VLESS + REALITY（sni/handshake `www.apple.com`，flow `xtls-rprx-vision`） | 最终 `wireguard-out`（WARP） |
| `hysteria2` | `::` | 17971/udp | Hysteria2 + 自签 TLS | 最终 `wireguard-out` |
| `tuic` | `::` | 17970/udp | TUIC v5 + 自签 TLS，bbr | 最终 `wireguard-out` |
| `warp-argo-in-1..4` | `127.0.0.1` | 18081..18084 | VMess-WS `/vmess-argo-N` | `warp-out-1`, `warp-out-2`, `warp-out-3`, `wireguard-out` |
| `direct-argo-in-1..4` | `127.0.0.1` | 18085..18088 | VMess-WS `/vmess-direct-N` | `direct` |
| `warp-argo-in-5..8` | `127.0.0.1` | 18091..18094 | VMess-WS `/vmess-argo-5..8` | 同上（命名隧道） |
| `direct-argo-in-5` | `127.0.0.1` | 18095 | VMess-WS `/vmess-direct-5` | `direct` |

路由顺序（`route.json`）：

1. `direct-argo-in-1..4` → `direct`
2. `warp-argo-in-1..4` → `warp-out-1..3`, `wireguard-out`（按 `WARP_TARGETS`）
3. `warp-argo-in-5..8` → 同上
4. `direct-argo-in-5` → `direct`
5. `ip_is_private` → `direct`
6. `final` → `wireguard-out`

> 注意：`route.rules` 里**不能**保留 `{"rule_set": []}` 这种空规则 —— sing-box 会把它当作「匹配所有但没给出站」的规则，导致 `outbound not found` 报错、所有连接失败。本项目的 `gen_config.py` 不会生成它。

## 出口（endpoints.json）

4 个 wireguard endpoint：`wireguard-out`、`warp-out-1`、`warp-out-2`、`warp-out-3`，
分别用 `/var/lib/sbaw/warp-1..4/wgcf-profile.conf` 里**各自的** WireGuard 私钥 / 地址 / 对端公钥。

```json
{
  "type": "wireguard",
  "tag": "warp-out-1",
  "mtu": 1280,
  "address": ["172.16.0.2/32", "2606:4700:110:.../128"],
  "private_key": "...",
  "peers": [{
    "address": "188.114.96.11",
    "port": 2408,
    "public_key": "bmXOC+F1FxEMF9dyiK2H5/1SUtzH0JuVo51h2wPfgyo=",
    "allowed_ips": ["0.0.0.0/0", "::/0"]
  }]
}
```

- **每个 WARP 账号只能在一台机器上同时用**（同一个 private_key 在两个地方握手会互相挤掉）。
  所以本脚本在全新机器上用 `wgcf register` 注册 4 个新账号，不会复用旧机器的账号。
- 默认 peer IP 是实测的 Cloudflare 低延迟端点；换端点只改 `peers[0].address`（2408 端口）。
- `reserved` 字段只在 wgcf profile 里有 `Reserved = ...` 时才写入（新版 wgcf 通常没有，不需要）。

## 状态文件 `/etc/sing-box/sbaw-state.json`

600 权限，包含：

| 字段 | 含义 |
| --- | --- |
| `uuid` | VLESS / VMess 共用的 UUID |
| `hy2_password` | Hysteria2 密码 |
| `tuic_uuid`, `tuic_password` | TUIC 凭据 |
| `reality_private_key` / `reality_public_key` / `reality_short_id` | REALITY 密钥对（`sing-box generate reality-keypair`） |
| `sub_path` | 订阅 URL 的随机路径（`/` + 16 字符） |
| `public_ip` | 本机公网 IPv4 |
| `cf_ips` | `sbaw-scan` 选出的优选 IP（空数组 = 没有 CF优选 节点） |
| `warp_peers` | 4 个 WARP 端点 IP（顺序 = `wireguard-out`, `warp-out-1..3`） |
| `quick.warp` / `quick.direct` | 4+4 个 `*.trycloudflare.com` 域名（`sbaw-sync` 维护） |
| `named` | 命名隧道信息：`domain`、`hostnames.warp[4]`、`hostnames.direct[1]`、`tunnel_id`、`zone_id`、`account_id` |

`sbaw-gen` 按 state 重新生成全部配置和订阅；`sbaw-sync` 只更新 `quick` 并重写订阅；
`sbaw-scan` 只更新 `cf_ips` 并重写订阅；`sbaw-named` 写 `named` 并重写订阅。

## 订阅怎么生成

`common.build_urls(state)` 固定顺序生成：

1. `VPS-Reality→WARP`（vless）、`VPS-Hy2→WARP`（hysteria2）、`VPS-TUIC→WARP`（tuic）
2. 对 `quick.warp[i]`（i=1..4）：`CF-Argo→WARP-N` + `CF优选→WARP-N-A..`（若 cf_ips 非空）
3. 对 `quick.direct[i]`：`CF-Argo→VPS直出-N` + `CF优选→VPS直出-N-A..`
4. 对 `named.hostnames.warp[i]`：`CF-命名→WARP-N` + `CF优选→命名WARP-N-A..`
5. 对 `named.hostnames.direct[0]`：`CF-命名→VPS直出-1` + `CF优选→命名直出-1-A..`

- `url.txt`：每行一个链接（末行带换行）。
- `sub.txt`：`base64(url.txt 的原始字节)`，无额外换行。
- VMess 链接的 `path` 带 `?ed=2560`（early data 2560），`host`/`sni` 是隧道域名，`fp=chrome`。
- VLESS 链接带 `security=reality`、`pbk`、`sid`、`sni=www.apple.com`、`fp=chrome`、`flow=xtls-rprx-vision`。

## 为什么 REALITY 用 www.apple.com

REALITY 会拿一个真实站点做握手目标（`tls.reality.handshake.server`）。
实测 `www.iij.ad.jp` 有时握手失败（服务器日志 `REALITY: processed invalid connection`），
换成 `www.apple.com` 后稳定。想换目标就改 `lib/common.py` 的 `REALITY_SNI` 再 `sbaw-gen` + 重启，
同时确认该站点支持 TLS1.3 + HTTP/2、且从 VPS 能直连。

## 安全边界

- `/etc/sing-box/conf` 目录 700，配置文件 600；state 600；wgcf profile 600；token 600。
- `/etc/sing-box/url.txt` 与 `sub.txt` 是 644（nginx 要读）。
- 订阅只监听 17969（nginx）；**没有**对公网开放 sing-box 的 API/Clash API。
- `inbounds.json` 中 VMess 入站只监听 `127.0.0.1`，只能经 cloudflared 隧道进入。
