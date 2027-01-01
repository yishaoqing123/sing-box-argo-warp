# sing-box-argo-warp

一条命令，把一台全新的 VPS 变成一组带 Cloudflare WARP 出口的代理节点：

- **sing-box** 多协议入站：VLESS-Reality (TCP)、Hysteria2 (UDP)、TUIC (UDP)、VMess-WS
- **4 个独立的 Cloudflare WARP 账号**（wgcf 自动注册），4 个 WARP 出口，端点使用内置的优选 IP
- **Cloudflare Argo Tunnel**：8 条快速隧道（`trycloudflare.com`，免账号、开箱即用）+ 5 条命名隧道（自己域名，走 Cloudflare API 自动创建）
- **自动订阅**：`url.txt` / `sub.txt`（base64），nginx 在 17969 端口提供
- 快速隧道重启后域名会变 —— 一个 systemd timer 每 2 分钟自动抓取日志里的新域名并更新订阅

> 仅用于学习与自用，请遵守当地法律法规和云服务商条款。

---

## 环境要求

| 项目 | 要求 |
| --- | --- |
| 系统 | Ubuntu 22.04+ / Debian 12+（需要 `apt-get`、`systemd`） |
| 架构 | `x86_64` 或 `aarch64` |
| 权限 | root |
| 内存 | 512MB 以上（建议 1GB） |
| 网络 | 能访问 GitHub、Cloudflare API；有公网 IPv4 |
| 安全组 | 放行 **TCP 17968 / 17969**，**UDP 17970 / 17971**（详见[端口](#端口)） |

脚本假设这是一台**全新机器**：如果检测到 `/etc/sing-box/sing-box` 或 `/etc/sing-box/conf/inbounds.json` 已存在，会直接退出，不会覆盖现有部署。

---

## 快速开始

### 1. 只部署快速隧道（默认，零 Cloudflare 账号）

```bash
curl -fsSL https://raw.githubusercontent.com/yishaoqing123/sing-box-argo-warp/main/install.sh | sudo bash
```

装完后脚本会自动等待快速隧道域名生效并逐个验证节点。**首次拿到 `*.trycloudflare.com` 域名后，DNS 生效可能要等几分钟到二十分钟**；脚本最多等 300 秒，之后 `argo-sub-sync.timer` 每 2 分钟会自动再试。

### 2. 带命名隧道（推荐：自己的域名，固定不变）

在 Cloudflare 后台建一个 API Token（权限见[下文](#cloudflare-api-token-权限)），然后：

```bash
curl -fsSL https://raw.githubusercontent.com/yishaoqing123/sing-box-argo-warp/main/install.sh \
  | sudo bash -s -- --token <CF_API_TOKEN> --domain example.com
```

也可以把 token 放文件里：`--token-file /root/cf-token.txt`。
`--prefix sba-` 可给主机名加前缀（默认 `warp1.example.com` … `warp4.example.com`、`direct1.example.com`）。

### 3. 从仓库 clone 安装（可看源码）

```bash
git clone https://github.com/yishaoqing123/sing-box-argo-warp.git
cd sing-box-argo-warp
sudo bash install.sh            # 或者带 --token/--domain 参数
```

---

## 部署结果

以默认参数为例，订阅里有这些节点：

| 节点 | 入口 | 出口 |
| --- | --- | --- |
| `VPS-Reality→WARP` | `vless://…@<IP>:17968`（REALITY） | WARP |
| `VPS-Hy2→WARP` | `hysteria2://…@<IP>:17971` | WARP |
| `VPS-TUIC→WARP` | `tuic://…@<IP>:17970` | WARP |
| `CF-Argo→WARP-1…4` | `warpN.example.com` 或 `*.trycloudflare.com`，VMess-WS | WARP（4 个账号） |
| `CF-Argo→VPS直出-1…4` | 同上 | 本机直出 |
| `CF优选→WARP-1-A…` | 手动 `sbaw-scan` 后出现 | WARP |
| `CF-命名→WARP-1…4` | `warpN.<域名>`（命名隧道） | WARP |
| `CF-命名→VPS直出-1` | `direct1.<域名>` | 本机直出 |

- 订阅地址：`http://<公网IP>:17969/<随机路径>`（安装完会打印，路径存在 `/etc/sing-box/sbaw-state.json` 的 `sub_path`）
- 订阅文件：`/etc/sing-box/sub.txt`（base64）、`/etc/sing-box/url.txt`（明文链接，含凭据，**不要外传**）
- 状态文件：`/etc/sing-box/sbaw-state.json`（600，包含 UUID、密码、REALITY 私钥、订阅路径）

安装脚本结束时会对**每个后端各测一条**：起一个临时 sing-box 客户端，通过它访问 `https://www.cloudflare.com/cdn-cgi/trace`，确认 WARP 节点是 `warp=on`、直出节点是 `warp=off` 且 IP 等于本机公网 IP。

---

## 端口

| 端口 | 协议 | 用途 | 是否需要对外 |
| --- | --- | --- | --- |
| 17968 | TCP | VLESS-Reality 入站 | 是 |
| 17969 | TCP | nginx：订阅 `sub.txt` | 是 |
| 17970 | UDP | TUIC 入站 | 是 |
| 17971 | UDP | Hysteria2 入站 | 是 |
| 18081–18084 | TCP (127.0.0.1) | 快速隧道 → WARP 的 VMess-WS 入站 | 否 |
| 18085–18088 | TCP (127.0.0.1) | 快速隧道 → 直出的 VMess-WS 入站 | 否 |
| 18091–18095 | TCP (127.0.0.1) | 命名隧道 → WARP / 直出的 VMess-WS 入站 | 否 |

**云厂商安全组必须自己放行 4 个端口**（脚本无法替你改安全组）：

- **Oracle Cloud**：实例 → 虚拟云网络 → 安全列表 → 添加入站规则，源 `0.0.0.0/0`，分别放行 TCP 17968、TCP 17969、UDP 17970、UDP 17971。
- **AWS / 阿里云 / 腾讯云**：在对应的安全组 / 防火墙里加同样的 4 条规则。
- 本机 `ufw` 如果开着，脚本会自动 `ufw allow` 这 4 个端口；`nftables` 自定义规则需自己加。

没有放行的话，节点在服务端一切正常但外网连不上（表现为 `i/o timeout`）。

---

## 常用命令

安装后新增了 5 个命令（在 `/usr/local/bin`）：

| 命令 | 说明 |
| --- | --- |
| `sbaw-verify` | 起临时 sing-box 客户端逐个节点访问 cloudflare trace 验证（默认每个后端一条，`--all` 测全部链接） |
| `sbaw-sync` | 重新解析 8 个快速隧道日志里的 `trycloudflare.com` 域名，更新 `url.txt` / `sub.txt` |
| `sbaw-scan` | Cloudflare 边缘 IP 优选：随机抽 300 个官方 IP → TCP 延迟 → TLS+HTTP 探测 → 取前 3 个写入订阅（`--sample 500 --count 3` 可调） |
| `sbaw-named` | 用 Cloudflare API Token 创建/复用命名隧道、写 DNS、起 `argo-named.service`（`install.sh --token` 会调用它） |
| `sbaw-gen` | 按 `sbaw-state.json` 重新生成 `/etc/sing-box/conf/*.json` 与订阅 |

体检脚本（在仓库里）：

```bash
sudo bash scripts/doctor.sh          # 服务状态/端口/配置校验/订阅一致性/最近错误
sudo bash scripts/doctor.sh --verify # 再加上节点验证
```

---

## Cloudflare API Token 权限

在 Cloudflare 后台 **My Profile → API Tokens → Create Token → Create Custom Token**，给这几项权限：

| 范围 | 权限 |
| --- | --- |
| Account → Cloudflare Tunnel | Edit |
| Account → Account Settings | Read |
| Zone → Zone | Read |
| Zone → DNS | Edit |

**Zone Resources** 选你要用的那个域名（或 All zones）；**Account Resources** 选你的账号。

Token 用到的接口：

1. `GET /user/tokens/verify` 校验 token
2. `GET /accounts`、`GET /zones?name=…` 找到账号和 zone
3. `GET/POST /accounts/{id}/cfd_tunnel` 创建（或复用同名）隧道 `singbox-argo-warp`
4. `PUT /accounts/{id}/cfd_tunnel/{id}/configurations` 写 ingress：
   `warp1..4.<域名>` → `http://127.0.0.1:18091..18094`，`direct1.<域名>` → `http://127.0.0.1:18095`，兜底 404
5. `GET/POST /zones/{id}/dns_records` 建 5 条 CNAME → `<tunnel_id>.cfargotunnel.com`（橙云代理）
6. `GET /accounts/{id}/cfd_tunnel/{id}/token` 拿隧道 token，存 `/etc/sing-box/singbox-argo.token`（600）
7. 写 `argo-named.service` 并 `systemctl enable --now`

如果同名的 DNS 记录已存在（且不是指向这个隧道），脚本会报错退出，不会乱改。

---

## 工作原理

```
客户端 ──VLESS-Reality :17968──────────────┐
客户端 ──Hysteria2    :17971(UDP)──────────┤
客户端 ──TUIC         :17970(UDP)──────────┤
客户端 ──VMess-WS → Cloudflare 边缘 → 快速隧道(cloudflared) → 127.0.0.1:18081-18088 ─┤
客户端 ──VMess-WS → Cloudflare 边缘 → 命名隧道(cloudflared) → 127.0.0.1:18091-18095 ─┤
                                                                                   ↓
                                                      sing-box route
                                              ├─ direct-argo-in-* → direct（VPS 直出）
                                              └─ 其余 → 4 个 WARP endpoint 之一 → Cloudflare WARP
```

- **4 个 WARP 账号**：`/var/lib/sbaw/warp-1..4/wgcf-profile.conf`（`wgcf register` 注册），生成 `endpoints.json` 的 `wireguard-out`、`warp-out-1..3`，每个账号用自己的 WireGuard 密钥。
- **WARP 端点 IP**：默认用内置的 4 个实测低延迟 IP（`188.114.97.5`、`188.114.96.11`、`162.159.195.5`、`188.114.96.16`），可用 `--warp-peers "a,b,c,d"` 换。
- **路由**：`route.final = wireguard-out`（默认流量走 WARP），`ip_is_private → direct`；各 VMess 入站按编号分配到 `warp-out-1..3` / `wireguard-out` 或 `direct`。
- **快速隧道**：8 个 `argo-warp-N` / `argo-direct-N` systemd 服务，各跑一个 `cloudflared tunnel --url http://127.0.0.1:<端口>`，日志在 `/etc/sing-box/argo-*.log`。cloudflared 每次启动会给随机 `*.trycloudflare.com` 域名。
- **域名同步**：`argo-sub-sync.timer`（每 2 分钟）→ `sbaw-sync` 从日志里取最后一个 `trycloudflare.com` 域名，`getaddrinfo` 确认能解析后写进 `state["quick"]`，重新生成 `url.txt` / `sub.txt`。
- **命名隧道**：`argo-named.service` 用 `--token-file /etc/sing-box/singbox-argo.token` 运行 `cloudflared tunnel run`，域名固定，不依赖 timer。

更细的说明见 [docs/architecture.md](docs/architecture.md)、[docs/faq.md](docs/faq.md)、[docs/cloudflare-token.md](docs/cloudflare-token.md)。

---

## 目录结构

```
install.sh                  一键安装（下载二进制、注册 WARP、生成配置、写 systemd 单元、起服务、验证）
lib/common.py               状态文件、订阅链接生成
lib/gen_config.py           生成 /etc/sing-box/conf/*.json 和 url.txt/sub.txt
lib/argo_sync.py            解析快速隧道域名并更新订阅
lib/cfscan.py               Cloudflare 边缘 IP 优选（TCP + TLS/HTTP 探测）
lib/named_tunnel.py         用 Cloudflare API 创建命名隧道、DNS、启动 cloudflared
lib/verify.py               临时 sing-box 客户端逐个节点验证出口
scripts/doctor.sh           体检脚本
scripts/uninstall.sh        卸载
docs/                       架构、Cloudflare Token、常见问题
```

部署后的文件：

```
/etc/sing-box/sing-box         sing-box 二进制
/etc/sing-box/conf/*.json      多文件配置（inbounds/endpoints/route/outbounds/dns/log/ntp）
/etc/sing-box/url.txt, sub.txt 订阅
/etc/sing-box/sbaw-state.json  状态（600）
/etc/sing-box/cert.pem, private.key   自签证书（Hysteria2/TUIC）
/etc/sing-box/singbox-argo.token      命名隧道 token（600，仅命名隧道时存在）
/var/lib/sbaw/warp-1..4/       wgcf 账号与 profile（600）
/usr/local/lib/sbaw/           安装后的 python 模块
/usr/local/bin/sbaw-*          命令入口
/usr/local/bin/cloudflared, wgcf
```

---

## 常见问题

**Q: 安装完订阅里只有 3 个节点，没有 CF-Argo 节点？**
快速隧道域名的 DNS 生效可能很慢（实测 1–20 分钟）。脚本等 300 秒后如果还没全好，等 `argo-sub-sync.timer` 每 2 分钟自动重试，或手动跑 `sbaw-sync`。看日志：`journalctl -u argo-warp-1 -n 20` 或 `tail /etc/sing-box/argo-warp-1.log`。

**Q: 节点连不上，服务器上 `ss -lntup` 能看到端口？**
大概率是云厂商安全组没放行（Oracle 是 VCN 安全列表）。脚本最后也会提醒。

**Q: WARP 节点显示 `warp=off`？**
某个 WARP 账号被限流或端点不可用。可以 `--warp-peers` 换端点重装，或删掉 `/var/lib/sbaw/warp-N` 后重跑 `install.sh` 的部分流程（见 docs/faq.md）。正常情况验证脚本会直接指出哪个节点 FAIL。

**Q: 想让速度更好 / 换优选 IP？**
在服务器上跑 `sbaw-scan`（需要先有隧道域名）。它从 Cloudflare 官方 IPv4 段随机抽样、TCP 测延迟、TLS+HTTP 探测后取前 3 个写入 `state["cf_ips"]`，订阅里就会多出 `CF优选→…` 节点。注意优选 IP 是**你服务器到 CF 边缘**的延迟，客户端在别的网络时结果可能不同。

**Q: 想用 `install.sh` 的其它参数？**
`curl ... | sudo bash -s -- --help` 看全部参数（`--ip`、`--warp-peers`、`--cf-ips`、`--token`、`--token-file`、`--domain`、`--prefix`、`--wait-seconds`、`--skip-deps`、`--skip-verify`）。

**Q: 怎么卸载？**
`sudo bash scripts/uninstall.sh`（会停服务、删单元、删 `/etc/sing-box`、`/var/lib/sbaw` 等）。

**Q: 升级 / 重装？**
先 `scripts/uninstall.sh`，再重新跑 `install.sh`。`sbaw-state.json` 会被一起删掉（UUID、密码等会重新生成）。

更多见 [docs/faq.md](docs/faq.md)。

---

## 安全提醒

- `url.txt`、`sub.txt`、`sbaw-state.json`、`/var/lib/sbaw/` 里全是凭据（UUID、密码、私钥），**不要提交到 git、不要公开分享**。
- 订阅路径是随机 token（`sub_path`），知道 URL 的人就能拿到全部节点，泄露后可删除 `/etc/sing-box/sbaw-state.json` 里的 `sub_path` 并重新生成（重跑 `sbaw-gen` 会保留 state，需要手改 sub_path 再重启 nginx）。
- 命名隧道的 token 存在 `/etc/sing-box/singbox-argo.token`（600），权限请勿放开。
- 本项目默认使用自签证书 + `insecure` 的 Hysteria2/TUIC（客户端链接里带 `insecure=1` / `allow_insecure=1`），这是为了「一键」可用；如介意可自行换成正式证书并改 `sbaw-state.json` 对应的链接参数。

---

## License

[MIT](LICENSE)
