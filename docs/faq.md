# 常见问题（FAQ）

## 安装 / 环境

### 支持哪些系统？

Ubuntu 22.04+、Debian 12+，`x86_64` 或 `aarch64`，systemd，root。
其它发行版（CentOS/Alpine 等）脚本里的 `apt-get` 会失败，需要自己装依赖（curl、python3、openssl、nginx、systemd）再 `--skip-deps`。

### 脚本会不会覆盖我已有的 sing-box？

不会。`install.sh` 一开始就检查 `/etc/sing-box/sing-box` 和 `/etc/sing-box/conf/inbounds.json`，存在就直接退出。
它是给**全新机器**用的。要重装先 `sudo bash scripts/uninstall.sh`。

### 安装到一半失败了怎么办？

脚本用 `set -Eeuo pipefail`，失败时会打印出错的行号。修好原因后可以重新跑 `install.sh`：
- 二进制 / wgcf profile 已存在的会被跳过（不会重复注册 WARP 账号）
- `sbaw-state.json` 已存在就沿用已有 UUID/密码/订阅路径
- systemd 单元与 nginx 配置会被重写

### 需要多大的机器？

2 核 1GB 足够（本脚本在 Oracle ARM Ampere 1 OCPU / 1GB 与 AMD 1 OCPU / 1GB 上都跑过）。
内存小于 512MB 时 cloudflared × 8 + sing-box 可能吃紧。

---

## 端口 / 连不上

### 节点连不上，但服务器上 `ss -lntup` 显示在监听

99% 是云厂商安全组没放行。本项目需要对外 4 个端口：

| 端口 | 协议 |
| --- | --- |
| 17968 | TCP（VLESS-Reality） |
| 17969 | TCP（订阅 nginx） |
| 17970 | UDP（TUIC） |
| 17971 | UDP（Hysteria2） |

**Oracle Cloud**：实例 → 虚拟云网络 → 安全列表 → 添加入站规则：源 `0.0.0.0/0`、IP 协议 TCP/UDP、目的端口范围填上面的值。
Oracle 的 VCN 安全列表是**整个子网共用**的，如果多台 VPS 在同一子网，加一次就行。

### 本机 `ufw` 开着？

`install.sh` 检测到 `ufw status` 是 active 会自动放行这 4 个端口。
如果你有自定义 `nftables`/`iptables` 规则（比如只允许特定端口的 INPUT 链），需要自己把 4 个端口加进 accept 规则。

### 订阅能打开但客户端说节点超时

先 `sbaw-verify`，看是哪一个节点 FAIL、报什么错。常见：
- WARP 节点 `warp=off` 或 curl 超时 → 该 WARP 账号/端点有问题，看 `tail /etc/sing-box/sb.log`
- 直出节点也超时 → 端口/安全组问题
- 只有 `CF-Argo` 节点超时 → 隧道域名已过期或 DNS 还没生效，看 `sbaw-sync` 输出与 `tail /etc/sing-box/argo-warp-1.log`

---

## 快速隧道（trycloudflare.com）

### 安装完订阅里只有 3 个节点（没有 CF-Argo）？

cloudflared 的 `--url` 快速隧道拿到域名后，Cloudflare 的 DNS 生效可能很慢：实测 1 分钟到 20 分钟都有。
`install.sh` 默认最多等 300 秒，没等到就会结束并提示；`argo-sub-sync.timer` 每 2 分钟会自动重试，等域名解析成功就会写进订阅。
手动触发：`sbaw-sync`。看日志：`tail -n 30 /etc/sing-box/argo-warp-1.log`。

### 快速隧道域名会变吗？

会。cloudflared 每次重启都会拿到新的随机 `*.trycloudflare.com` 域名（日志里 `https://xxxx.trycloudflare.com`）。
`argo-sub-sync.timer` 每 2 分钟扫描 8 个 argo 单元的日志，把最新域名写回订阅。**客户端需要重新拉取订阅**才能拿到新域名。
这也是为什么推荐用命名隧道（固定域名）。

### 为什么每个 argo 单元都有个 `ExecStartPost` 调 `sbaw-sync`？

快速隧道启动后立刻解析日志里的域名，等 12 秒再同步一次（等域名可解析，最长 60 秒）。
这样新装/重启后不用等 timer 的 2 分钟周期。多个单元同时触发时 `sbaw-sync` 用文件锁串行执行。

### `argo-sub-sync.timer` 有没有跑？

```bash
systemctl list-timers | grep argo-sub-sync
journalctl -u argo-sub-sync -n 20 --no-pager
```

---

## 命名隧道

### 需要哪些 Cloudflare API 权限？

Account → Cloudflare Tunnel: Edit；Account → Account Settings: Read；Zone → Zone: Read；Zone → DNS: Edit。
详细步骤见 [cloudflare-token.md](cloudflare-token.md)。

### 脚本报「有多个 Cloudflare 账号，请用 --account-id 指定」

`/accounts` 返回了多个账号。直接调 `sbaw-named --domain ... --token-file ... --account-id <id>`。
（`install.sh` 没有暴露 `--account-id`，可以装完基础部分后手动跑 `sbaw-named`。）

### 命名隧道建立后 HTTP 404 / 502

- 404：这是 sing-box 的 VMess-WS 入站对普通 HTTPS GET 的正常响应（说明隧道 → sing-box 通了）。客户端用 VMess-WS 连接才会成功。
- 502：cloudflared 起来了但 127.0.0.1:18091..18095 没在监听（sing-box 没起来）。`systemctl status sing-box`。
- DNS 还没生效：等 1-2 分钟；`dig +short warp1.example.com`。

### 如何删除命名隧道？

在 Cloudflare 后台 Zero Trust → Networks → Tunnels 里删除 `singbox-argo-warp`，删掉 5 条 CNAME 记录，
然后 `systemctl disable --now argo-named`。`sbaw-state.json` 里的 `named` 置为 `null` 再 `sbaw-gen` 即可去掉订阅里的命名节点。

---

## WARP

### 为什么有 4 个 WARP 账号？

每个 WARP 账号可以有不同的出口 IP，分散请求；`warp-argo-in-1..4` 与 `5..8` 分别走 `warp-out-1/2/3` 和 `wireguard-out`。
**同一个 WARP 账号的 private_key 不能同时在两台机器上使用**（握手会互相挤掉，表现为 WARP 一直握手失败）。
所以本脚本在每台新机器上自己 `wgcf register` 4 个新账号，而不是照搬别的机器的账号。

### WARP 端点 IP 是哪来的？怎么换？

默认值来自对 Cloudflare WARP 公开端点的实测（延迟 + 带宽）：
`188.114.97.5`、`188.114.96.11`、`162.159.195.5`、`188.114.96.16`（端口 2408）。
换端点：

```bash
sbaw-gen --warp-peers "188.114.97.5,188.114.96.11,162.159.195.5,188.114.96.16"   # 4 个，按顺序
systemctl restart sing-box
sbaw-verify
```

或者重跑 `install.sh --warp-peers ...`（已有 state 会沿用，只改 peers）。
Cloudflare 的 WARP 端点段：`162.159.192.0/24`、`162.159.193.0/24`、`162.159.195.0/24`、`162.159.204.0/24`、
`188.114.96.0/24` ~ `188.114.99.0/24`，端口 2408（500/1701/4500 也常见）。

### WARP 节点 `warp=off`？

1. 先确认端点通不通：`nc -u -v -w 2 <ip> 2408` 或直接换端点重试。
2. 该 wgcf 账号被限流 → 删掉 `/var/lib/sbaw/warp-N`，重跑 `install.sh`（会重新注册该账号并重建配置）。
3. 查看 `tail /etc/sing-box/sb.log` 里是否有 `wireguard: handshake did not complete`。

### WARP 出口 IP 在哪看？

`sbaw-verify` 输出的 `ip=` 就是该节点访问 cloudflare trace 时的出口 IP，`colo=` 是 Cloudflare 边缘代码（如 KIX / NRT / SIN）。
本项目的节点都走 WARP（`warp=on`），直出节点是 `warp=off` 且 `ip=` 为本机公网 IP。

---

## 订阅 / 优选

### 订阅地址在哪？

`install.sh` 结束时打印：`http://<公网IP>:17969<sub_path>`。
`sub_path` 在 `/etc/sing-box/sbaw-state.json` 里（随机 16 字符）。也可以：

```bash
python3 -c "import json;print(json.load(open('/etc/sing-box/sbaw-state.json'))['sub_path'])"
```

订阅是 **base64** 的链接列表，通用客户端都能识别。`url.txt` 是明文，方便脚本处理。

### `sbaw-scan` 的优选 IP 是给谁用的？

是**服务器到 Cloudflare 边缘**的延迟（TCP 443 + 用隧道域名做 TLS/HTTP 探测）。
如果你客户端所在网络不同，结果未必最优 —— 但作为「给 Cloudflare 边缘优选 IP」的通用做法仍然有效：
订阅里 `CF优选→…` 节点是把 `add` 换成该 IP，`host`/`sni` 还是隧道域名。
`sbaw-scan --sample 500 --count 5` 可以扩大范围。扫完会自动重写订阅。

### 订阅里链接太多？

- `sbaw-verify` 默认每个后端只测一条（按 WS path 去重）；`sbaw-verify --all` 测全部 72+ 条。
- 想删掉某些节点：改 `sbaw-state.json` 的 `cf_ips`（清空 `[]` 就没有 CF优选 节点）、`quick`、`named`，再 `sbaw-gen`。
- 订阅顺序固定：先 3 个直连协议，再快速隧道（warp 4 + direct 4，每组后跟 cf_ips 个优选），最后命名隧道。

### 订阅链接安全吗？

`sub_path` 是随机 token，**知道 URL 就能拿到全部节点**。不要贴到公开场合。
泄露后可以：编辑 `sbaw-state.json` 的 `sub_path` 为一个新随机串，然后

```bash
python3 - <<'EOF'
import json, secrets
p="/etc/sing-box/sbaw-state.json"; s=json.load(open(p)); s["sub_path"]="/"+secrets.token_urlsafe(16)
json.dump(s, open(p,"w"), ensure_ascii=False, indent=2)
EOF
python3 - <<'EOF'
# 重写 nginx 的 location 路径
import json
p="/etc/sing-box/sbaw-state.json"; s=json.load(open(p))
c=open("/etc/nginx/conf.d/sbaw-sub.conf").read()
import re
c=re.sub(r"location = /\S+ \{", "location = %s {" % s["sub_path"], c, count=1)
open("/etc/nginx/conf.d/sbaw-sub.conf","w").write(c)
EOF
nginx -t && systemctl reload nginx
```

（改 `sub_path` 后 `url.txt`/`sub.txt` 内容不变，不需要重新生成。）

---

## 其它

### 想改 REALITY 的伪装目标（SNI）

编辑 `lib/common.py` 里的 `REALITY_SNI`（默认 `www.apple.com`），然后：

```bash
sudo sbaw-gen --dir /etc/sing-box --state-dir /var/lib/sbaw
sudo systemctl restart sing-box
sbaw-verify
```

要求：该站点支持 TLS 1.3 + HTTP/2，VPS 能直连（443），并且不是 Cloudflare 的域名。
`www.iij.ad.jp` 在实测中偶尔握手失败（`REALITY: processed invalid connection`），所以默认不用它。

### 时间不对导致 REALITY 失败？

REALITY 校验客户端时间差（默认最大 1 分钟级别）。确保服务器 NTP 正常：`timedatectl`（`System clock synchronized: yes`）。
配置里也启用了 sing-box 的 NTP（time.apple.com，60 分钟同步一次）。

### 日志在哪？

- sing-box：`/etc/sing-box/sb.log`（error 级别）
- 快速隧道：`/etc/sing-box/argo-warp-N.log`、`/etc/sing-box/argo-direct-N.log`
- 命名隧道：`/etc/sing-box/argo-named.log`
- systemd：`journalctl -u sing-box -n 50 --no-pager`

### 升级 sing-box / cloudflared？

- `SINGBOX_VERSION=1.13.0 sudo bash install.sh`（要全新机器）
- 已有部署升级：下载新二进制覆盖 `/etc/sing-box/sing-box`，`systemctl restart sing-box`，然后 `sbaw-verify`。
  **注意**：配置格式（尤其 1.12 之后）可能有变化，升级前先 `sing-box check -C /etc/sing-box/conf`。

### 怎么完全卸载？

```bash
sudo bash scripts/uninstall.sh        # 会二次确认；--yes 跳过
```

会停/删 systemd 单元（sing-box、argo-*、argo-sub-sync.timer、argo-named）、`/etc/sing-box`、`/var/lib/sbaw`、
`/usr/local/lib/sbaw`、`sbaw-*` 命令、cloudflared、wgcf、`/etc/nginx/conf.d/sbaw-sub.conf`。
Cloudflare 后台的隧道和 DNS 记录**不会**被删（如用命名隧道请手动清）。
