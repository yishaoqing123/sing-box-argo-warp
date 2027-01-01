#!/usr/bin/env python3
"""生成 sing-box 多文件配置、url.txt、sub.txt。

首次运行会创建 sbaw-state.json（UUID、密码、REALITY 密钥、订阅路径等），
之后可重复运行：只按 state 重新生成配置与订阅，不会改变已有秘密。
"""

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import uuid as uuidlib

import common


def gen_reality_keypair(singbox_bin):
    p = subprocess.run(
        [singbox_bin, "generate", "reality-keypair"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    text = (p.stdout or "") + "\n" + (p.stderr or "")
    priv = re.search(r"PrivateKey:\s*(\S+)", text)
    pub = re.search(r"PublicKey:\s*(\S+)", text)
    if not (priv and pub):
        raise SystemExit("无法用 sing-box generate reality-keypair 生成密钥: " + text[:200])
    return priv.group(1), pub.group(1)


def new_state(singbox_bin, public_ip):
    priv, pub = gen_reality_keypair(singbox_bin)
    return {
        "version": 1,
        "uuid": str(uuidlib.uuid4()),
        "hy2_password": secrets.token_urlsafe(18),
        "tuic_uuid": str(uuidlib.uuid4()),
        "tuic_password": secrets.token_urlsafe(18),
        "reality_private_key": priv,
        "reality_public_key": pub,
        "reality_short_id": secrets.token_hex(4),
        "sub_path": "/" + secrets.token_urlsafe(16),
        "public_ip": public_ip,
        "cf_ips": [],
        "warp_peers": list(common.DEFAULT_WARP_PEERS),
        "quick": {"warp": ["", "", "", ""], "direct": ["", "", "", ""]},
        "named": None,
    }


def parse_wgcf_profile(path):
    """解析 wgcf generate 生成的 wgcf-profile.conf。"""
    out = {"address": [], "private_key": "", "peer_public_key": "", "mtu": 1280}
    section = None
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("["):
                section = line.strip("[]").strip().lower()
                continue
            if "=" not in line:
                continue
            key, val = [x.strip() for x in line.split("=", 1)]
            if section == "interface":
                if key == "PrivateKey":
                    out["private_key"] = val
                elif key == "Address":
                    out["address"] = [a.strip() for a in val.split(",") if a.strip()]
                elif key == "MTU":
                    try:
                        out["mtu"] = int(val)
                    except ValueError:
                        pass
            elif section == "peer":
                if key == "PublicKey":
                    out["peer_public_key"] = val
                elif key == "Endpoint":
                    out["endpoint"] = val
                elif key == "Reserved":
                    try:
                        out["reserved"] = [int(x) for x in val.split(",")]
                    except ValueError:
                        pass
    if not out["private_key"] or not out["peer_public_key"] or not out["address"]:
        raise SystemExit("wgcf profile 不完整: " + path)
    return out


def load_warp_profiles(state_dir):
    profiles = []
    for i in range(1, 5):
        path = os.path.join(state_dir, "warp-%d" % i, "wgcf-profile.conf")
        if not os.path.isfile(path):
            raise SystemExit("缺少 WARP 账号配置: " + path)
        profiles.append(parse_wgcf_profile(path))
    return profiles


def build_endpoints(state, profiles):
    eps = []
    for i, tag in enumerate(common.WARP_TAGS):
        prof = profiles[i]
        peer = {
            "address": state["warp_peers"][i],
            "port": 2408,
            "public_key": prof["peer_public_key"],
            "allowed_ips": ["0.0.0.0/0", "::/0"],
        }
        if prof.get("reserved"):
            peer["reserved"] = prof["reserved"]
        eps.append(
            {
                "type": "wireguard",
                "tag": tag,
                "mtu": 1280,
                "address": prof["address"],
                "private_key": prof["private_key"],
                "peers": [peer],
            }
        )
    return {"endpoints": eps}


def vmess_inbound(tag, port, path, uuid):
    return {
        "type": "vmess",
        "tag": tag,
        "listen": "127.0.0.1",
        "listen_port": port,
        "users": [{"uuid": uuid}],
        "transport": {
            "type": "ws",
            "path": path,
            "early_data_header_name": "Sec-WebSocket-Protocol",
        },
    }


def build_inbounds(state):
    u = state["uuid"]
    out = []

    out.append(
        {
            "type": "vless",
            "tag": "vless-reality",
            "listen": "::",
            "listen_port": common.PORT_VLESS,
            "users": [{"uuid": u, "flow": "xtls-rprx-vision"}],
            "tls": {
                "enabled": True,
                "server_name": common.REALITY_SNI,
                "reality": {
                    "enabled": True,
                    "handshake": {"server": common.REALITY_SNI, "server_port": 443},
                    "private_key": state["reality_private_key"],
                    "short_id": [state["reality_short_id"]],
                },
            },
        }
    )

    out.append(
        {
            "type": "hysteria2",
            "tag": "hysteria2",
            "listen": "::",
            "listen_port": common.PORT_HY2,
            "users": [{"name": "user", "password": state["hy2_password"]}],
            "masquerade": "https://bing.com",
            "tls": {
                "enabled": True,
                "server_name": common.HY2_SNI,
                "certificate_path": os.path.join(common.SB_DIR, "cert.pem"),
                "key_path": os.path.join(common.SB_DIR, "private.key"),
                "alpn": ["h3"],
            },
        }
    )

    out.append(
        {
            "type": "tuic",
            "tag": "tuic",
            "listen": "::",
            "listen_port": common.PORT_TUIC,
            "users": [
                {
                    "name": "user",
                    "uuid": state["tuic_uuid"],
                    "password": state["tuic_password"],
                }
            ],
            "congestion_control": "bbr",
            "tls": {
                "enabled": True,
                "server_name": common.HY2_SNI,
                "certificate_path": os.path.join(common.SB_DIR, "cert.pem"),
                "key_path": os.path.join(common.SB_DIR, "private.key"),
                "alpn": ["h3"],
            },
        }
    )

    for i in range(4):
        out.append(
            vmess_inbound(
                "warp-argo-in-%d" % (i + 1),
                common.QUICK_WARP_PORTS[i],
                "/vmess-argo-%d" % (i + 1),
                u,
            )
        )
    for i in range(4):
        out.append(
            vmess_inbound(
                "direct-argo-in-%d" % (i + 1),
                common.QUICK_DIRECT_PORTS[i],
                "/vmess-direct-%d" % (i + 1),
                u,
            )
        )
    for i in range(4):
        out.append(
            vmess_inbound(
                "warp-argo-in-%d" % (5 + i),
                common.NAMED_WARP_PORTS[i],
                "/vmess-argo-%d" % (5 + i),
                u,
            )
        )
    out.append(
        vmess_inbound("direct-argo-in-5", common.NAMED_DIRECT_PORT, "/vmess-direct-5", u)
    )
    return {"inbounds": out}


def build_route():
    rules = []
    for i in range(1, 5):
        rules.append({"inbound": ["direct-argo-in-%d" % i], "outbound": "direct"})
    for i in range(1, 5):
        rules.append({"inbound": ["warp-argo-in-%d" % i], "outbound": common.WARP_TARGETS[i - 1]})
    for i in range(5, 9):
        rules.append({"inbound": ["warp-argo-in-%d" % i], "outbound": common.WARP_TARGETS[i - 5]})
    rules.append({"inbound": ["direct-argo-in-5"], "outbound": "direct"})
    rules.append({"ip_is_private": True, "outbound": "direct"})
    return {"route": {"rules": rules, "final": "wireguard-out"}}


def build_simple(state):
    return {
        "outbounds": {"outbounds": [{"type": "direct", "tag": "direct"}]},
        "dns": {
            "dns": {
                "servers": [{"tag": "local", "type": "local"}],
                "strategy": "prefer_ipv4",
            }
        },
        "log": {
            "log": {
                "disabled": False,
                "level": "error",
                "output": os.path.join(common.SB_DIR, "sb.log"),
                "timestamp": True,
            }
        },
        "ntp": {
            "ntp": {
                "enabled": True,
                "server": "time.apple.com",
                "server_port": 123,
                "interval": "60m",
            }
        },
    }


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def write_configs(state, profiles):
    conf = common.CONF_DIR
    os.makedirs(conf, exist_ok=True)
    os.chmod(conf, 0o700)
    write_json(os.path.join(conf, "inbounds.json"), build_inbounds(state))
    write_json(os.path.join(conf, "endpoints.json"), build_endpoints(state, profiles))
    write_json(os.path.join(conf, "route.json"), build_route())
    simple = build_simple(state)
    for name in ("outbounds", "dns", "log", "ntp"):
        write_json(os.path.join(conf, name + ".json"), simple[name])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=common.SB_DIR)
    ap.add_argument("--state-dir", default="/var/lib/sbaw")
    ap.add_argument("--sing-box", default=None)
    ap.add_argument("--public-ip", default=None)
    ap.add_argument("--warp-peers", default=None, help="4 个 WARP 对端 IP，逗号分隔")
    ap.add_argument("--cf-ips", default=None, help="Cloudflare 优选 IP，逗号分隔")
    args = ap.parse_args()

    # 允许 --dir 覆盖（本地测试用）
    common.SB_DIR = args.dir
    common.CONF_DIR = os.path.join(args.dir, "conf")
    common.STATE_FILE = os.path.join(args.dir, "sbaw-state.json")
    common.URL_FILE = os.path.join(args.dir, "url.txt")
    common.SUB_FILE = os.path.join(args.dir, "sub.txt")

    singbox_bin = args.sing_box or os.path.join(args.dir, "sing-box")

    state = None
    if os.path.isfile(common.STATE_FILE):
        state = common.load_state()
    if state is None:
        if not args.public_ip:
            raise SystemExit("首次运行需要 --public-ip")
        state = new_state(singbox_bin, args.public_ip)

    if args.public_ip:
        state["public_ip"] = args.public_ip
    if args.warp_peers:
        peers = [x.strip() for x in args.warp_peers.split(",") if x.strip()]
        if len(peers) != 4:
            raise SystemExit("--warp-peers 需要正好 4 个 IP")
        state["warp_peers"] = peers
    if args.cf_ips is not None:
        state["cf_ips"] = [x.strip() for x in args.cf_ips.split(",") if x.strip()]

    profiles = load_warp_profiles(args.state_dir)
    write_configs(state, profiles)
    common.save_state(state)
    n = common.write_url_files(state)
    print("CONFIG_WRITTEN inbounds=%d urls=%d" % (len(build_inbounds(state)["inbounds"]), n))


if __name__ == "__main__":
    main()
