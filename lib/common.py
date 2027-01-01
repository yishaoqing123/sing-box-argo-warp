#!/usr/bin/env python3
"""sing-box-argo-warp 公共函数：状态文件与订阅链接生成。"""

import base64
import json
import os
import urllib.parse

SB_DIR = "/etc/sing-box"
CONF_DIR = os.path.join(SB_DIR, "conf")
STATE_FILE = os.path.join(SB_DIR, "sbaw-state.json")
URL_FILE = os.path.join(SB_DIR, "url.txt")
SUB_FILE = os.path.join(SB_DIR, "sub.txt")

PORT_VLESS = 17968
PORT_SUB = 17969
PORT_TUIC = 17970
PORT_HY2 = 17971

QUICK_WARP_PORTS = [18081, 18082, 18083, 18084]
QUICK_DIRECT_PORTS = [18085, 18086, 18087, 18088]
NAMED_WARP_PORTS = [18091, 18092, 18093, 18094]
NAMED_DIRECT_PORT = 18095

# warp-argo-in-1..4 依次走这些出口，warp-argo-in-5..8 同理。
WARP_TARGETS = ["warp-out-1", "warp-out-2", "warp-out-3", "wireguard-out"]
# endpoints.json 中 4 个 WARP 账号的顺序（下标与 state["warp_peers"] 对齐）
WARP_TAGS = ["wireguard-out", "warp-out-1", "warp-out-2", "warp-out-3"]

DEFAULT_WARP_PEERS = [
    "188.114.97.5",
    "188.114.96.11",
    "162.159.195.5",
    "188.114.96.16",
]

REALITY_SNI = "www.apple.com"
HY2_SNI = "www.bing.com"


def load_state(path=None):
    path = path or STATE_FILE
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state, path=None):
    path = path or STATE_FILE
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _q(s):
    return urllib.parse.quote(s, safe="")


def _vmess(state, name, add, path, host):
    obj = {
        "v": "2",
        "ps": name,
        "add": add,
        "port": "443",
        "id": state["uuid"],
        "aid": "0",
        "scy": "auto",
        "net": "ws",
        "type": "none",
        "host": host,
        "path": path,
        "tls": "tls",
        "sni": host,
        "alpn": "",
        "fp": "chrome",
        "allowInsecure": "false",
    }
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "vmess://" + base64.b64encode(raw).decode("ascii")


def _vless(state):
    q = {
        "encryption": "none",
        "flow": "xtls-rprx-vision",
        "security": "reality",
        "sni": REALITY_SNI,
        "fp": "chrome",
        "pbk": state["reality_public_key"],
        "sid": state["reality_short_id"],
        "type": "tcp",
        "headerType": "none",
    }
    return (
        "vless://%s@%s:%d?%s#%s"
        % (
            state["uuid"],
            state["public_ip"],
            PORT_VLESS,
            urllib.parse.urlencode(q),
            _q("VPS-Reality\u2192WARP"),
        )
    )


def _hysteria2(state):
    q = {"sni": HY2_SNI, "insecure": "1", "alpn": "h3"}
    return (
        "hysteria2://%s@%s:%d?%s#%s"
        % (
            _q(state["hy2_password"]),
            state["public_ip"],
            PORT_HY2,
            urllib.parse.urlencode(q),
            _q("VPS-Hy2\u2192WARP"),
        )
    )


def _tuic(state):
    q = {
        "sni": HY2_SNI,
        "congestion_control": "bbr",
        "udp_relay_mode": "native",
        "alpn": "h3",
        "allow_insecure": "1",
    }
    return (
        "tuic://%s:%s@%s:%d?%s#%s"
        % (
            state["tuic_uuid"],
            _q(state["tuic_password"]),
            state["public_ip"],
            PORT_TUIC,
            urllib.parse.urlencode(q),
            _q("VPS-TUIC\u2192WARP"),
        )
    )


def _letters(count):
    return [chr(ord("A") + i) for i in range(count)]


def build_urls(state):
    """按当前 state 生成全部订阅链接（保持稳定顺序）。"""
    lines = [_vless(state), _hysteria2(state), _tuic(state)]

    cf_ips = state.get("cf_ips") or []
    quick = state.get("quick") or {}
    qw = list(quick.get("warp") or [])
    qd = list(quick.get("direct") or [])
    qw += [""] * (4 - len(qw))
    qd += [""] * (4 - len(qd))

    for i in range(4):
        host = qw[i]
        if not host:
            continue
        path = "/vmess-argo-%d?ed=2560" % (i + 1)
        base = "CF-Argo\u2192WARP-%d" % (i + 1)
        lines.append(_vmess(state, base, host, path, host))
        for letter, ip in zip(_letters(len(cf_ips)), cf_ips):
            lines.append(
                _vmess(state, "CF\u4f18\u9009\u2192WARP-%d-%s" % (i + 1, letter), ip, path, host)
            )

    for i in range(4):
        host = qd[i]
        if not host:
            continue
        path = "/vmess-direct-%d?ed=2560" % (i + 1)
        base = "CF-Argo\u2192VPS\u76f4\u51fa-%d" % (i + 1)
        lines.append(_vmess(state, base, host, path, host))
        for letter, ip in zip(_letters(len(cf_ips)), cf_ips):
            lines.append(
                _vmess(
                    state,
                    "CF\u4f18\u9009\u2192VPS\u76f4\u51fa-%d-%s" % (i + 1, letter),
                    ip,
                    path,
                    host,
                )
            )

    named = state.get("named") or {}
    hosts = named.get("hostnames") or {}
    nw = list(hosts.get("warp") or [])
    nd = list(hosts.get("direct") or [])
    nw += [""] * (4 - len(nw))
    nd += [""] * (1 - len(nd))

    for i in range(4):
        host = nw[i]
        if not host:
            continue
        path = "/vmess-argo-%d?ed=2560" % (5 + i)
        base = "CF-\u547d\u540d\u2192WARP-%d" % (i + 1)
        lines.append(_vmess(state, base, host, path, host))
        for letter, ip in zip(_letters(len(cf_ips)), cf_ips):
            lines.append(
                _vmess(
                    state,
                    "CF\u4f18\u9009\u2192\u547d\u540dWARP-%d-%s" % (i + 1, letter),
                    ip,
                    path,
                    host,
                )
            )

    if nd[0]:
        host = nd[0]
        path = "/vmess-direct-5?ed=2560"
        lines.append(_vmess(state, "CF-\u547d\u540d\u2192VPS\u76f4\u51fa-1", host, path, host))
        for letter, ip in zip(_letters(len(cf_ips)), cf_ips):
            lines.append(
                _vmess(state, "CF\u4f18\u9009\u2192\u547d\u540d\u76f4\u51fa-1-%s" % letter, ip, path, host)
            )

    return lines


def write_url_files(state, sb_dir=None):
    """重写 url.txt 和 sub.txt（sub = base64(url.txt 原样字节，含结尾换行)）。"""
    sb_dir = sb_dir or SB_DIR
    urls = build_urls(state)
    data = ("\n".join(urls) + "\n").encode("utf-8")
    url_path = os.path.join(sb_dir, "url.txt")
    sub_path = os.path.join(sb_dir, "sub.txt")
    with open(url_path, "wb") as f:
        f.write(data)
    with open(sub_path, "wb") as f:
        f.write(base64.b64encode(data))
    os.chmod(url_path, 0o644)
    os.chmod(sub_path, 0o644)
    return len(urls)
