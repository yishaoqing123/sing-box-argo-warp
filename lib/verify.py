#!/usr/bin/env python3
"""部署后验证：用临时 sing-box 客户端逐个节点访问 cloudflare trace，核对出口。

- WARP 节点（名字含 WARP）：应看到 warp=on
- 直出节点（名字含 直出）：应看到 warp=off 且 ip 等于本机公网 IP
默认每个后端只测一个入口（按 WS path 去重），--all 可测订阅里全部链接。
"""

import argparse
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import common

TRACE_URL = "https://www.cloudflare.com/cdn-cgi/trace"


def parse_vmess(link):
    body = link[len("vmess://") :].strip()
    body += "=" * (-len(body) % 4)
    return json.loads(base64.b64decode(body).decode("utf-8"))


def link_name(link):
    if link.startswith("vmess://"):
        return parse_vmess(link).get("ps", "")
    return urllib.parse.unquote(urllib.parse.urlsplit(link).fragment)


def link_to_outbound(link):
    """把 url.txt 里的一行链接转成 sing-box outbound 字典。"""
    if link.startswith("vmess://"):
        d = parse_vmess(link)
        return {
            "type": "vmess",
            "tag": "proxy",
            "server": d["add"],
            "server_port": int(d["port"]),
            "uuid": d["id"],
            "security": d.get("scy") or "auto",
            "alter_id": 0,
            "tls": {
                "enabled": True,
                "server_name": d.get("sni") or d.get("host"),
                "utls": {"enabled": True, "fingerprint": d.get("fp") or "chrome"},
            },
            "transport": {
                "type": "ws",
                "path": d.get("path") or "/",
                "headers": {"Host": d.get("host") or ""},
                "early_data_header_name": "Sec-WebSocket-Protocol",
            },
        }

    u = urllib.parse.urlsplit(link)
    q = urllib.parse.parse_qs(u.query)
    q1 = lambda k, d="": (q.get(k) or [d])[0]  # noqa: E731
    scheme = u.scheme.lower()
    if scheme == "vless":
        return {
            "type": "vless",
            "tag": "proxy",
            "server": u.hostname,
            "server_port": u.port or 443,
            "uuid": urllib.parse.unquote(u.username or ""),
            "flow": q1("flow", "xtls-rprx-vision"),
            "tls": {
                "enabled": True,
                "server_name": q1("sni"),
                "utls": {"enabled": True, "fingerprint": q1("fp", "chrome")},
                "reality": {
                    "enabled": True,
                    "public_key": q1("pbk"),
                    "short_id": q1("sid"),
                },
            },
        }
    if scheme == "hysteria2":
        return {
            "type": "hysteria2",
            "tag": "proxy",
            "server": u.hostname,
            "server_port": u.port or 443,
            "password": urllib.parse.unquote(u.username or ""),
            "tls": {
                "enabled": True,
                "server_name": q1("sni", common.HY2_SNI),
                "insecure": q1("insecure", "0") in ("1", "true"),
                "alpn": [x for x in q1("alpn", "h3").split(",") if x],
            },
        }
    if scheme == "tuic":
        return {
            "type": "tuic",
            "tag": "proxy",
            "server": u.hostname,
            "server_port": u.port or 443,
            "uuid": urllib.parse.unquote(u.username or ""),
            "password": urllib.parse.unquote(u.password or ""),
            "congestion_control": q1("congestion_control", "bbr"),
            "udp_relay_mode": q1("udp_relay_mode", "native"),
            "tls": {
                "enabled": True,
                "server_name": q1("sni", common.HY2_SNI),
                "insecure": q1("insecure", q1("allow_insecure", "0")) in ("1", "true"),
                "alpn": [x for x in q1("alpn", "h3").split(",") if x],
            },
        }
    raise ValueError("不支持的链接协议: " + link[:24])


def pick_tests(urls, all_=False):
    if all_:
        return list(urls)
    seen = set()
    out = []
    for link in urls:
        if link.startswith("vmess://"):
            d = parse_vmess(link)
            key = ("vmess", (d.get("path") or "").split("?")[0])
        else:
            u = urllib.parse.urlsplit(link)
            key = (u.scheme, u.hostname, u.port)
        if key in seen:
            continue
        seen.add(key)
        out.append(link)
    return out


def wait_port(port, timeout=6.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def parse_trace(text):
    d = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip()
    return d


def test_one(singbox, link, port, timeout, workdir):
    name = link_name(link)
    outbound = link_to_outbound(link)
    cfg = {
        "log": {"level": "error", "timestamp": False},
        "inbounds": [{"type": "mixed", "listen": "127.0.0.1", "listen_port": port}],
        "outbounds": [outbound],
        "route": {"final": "proxy"},
    }
    cfg_path = os.path.join(workdir, "client-%d.json" % port)
    log_path = os.path.join(workdir, "client-%d.log" % port)
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f)

    t0 = time.time()
    with open(log_path, "wb") as logf:
        proc = subprocess.Popen(
            [singbox, "run", "-c", cfg_path],
            stdout=logf,
            stderr=subprocess.STDOUT,
        )
        try:
            if not wait_port(port):
                return name, False, "客户端未监听: " + log_tail(log_path)
            cp = subprocess.run(
                [
                    "curl",
                    "-sS",
                    "--max-time",
                    str(timeout),
                    "--socks5-hostname",
                    "127.0.0.1:%d" % port,
                    TRACE_URL,
                ],
                capture_output=True,
                text=True,
                timeout=timeout + 5,
            )
            elapsed = time.time() - t0
            if cp.returncode != 0 or "warp=" not in cp.stdout:
                detail = (cp.stderr or "").strip().replace("\n", " ")[:160]
                return name, False, "curl rc=%s %s %s" % (cp.returncode, detail, log_tail(log_path))
            d = parse_trace(cp.stdout)
            return name, True, (d.get("warp", "?"), d.get("ip", "?"), d.get("colo", "?"), elapsed)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def log_tail(path, n=300):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - n))
            return f.read().decode("utf-8", "ignore").strip().replace("\n", " ")[:300]
    except OSError:
        return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=common.SB_DIR)
    ap.add_argument("--sing-box", default=None)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--all", action="store_true", help="验证订阅里的全部链接（默认每个后端一条）")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    sb_dir = args.dir
    common.SB_DIR = sb_dir
    common.STATE_FILE = os.path.join(sb_dir, "sbaw-state.json")
    state = common.load_state()
    with open(os.path.join(sb_dir, "url.txt"), "r", encoding="utf-8") as f:
        urls = [x.strip() for x in f if x.strip()]

    tests = pick_tests(urls, args.all)
    singbox = args.sing_box or os.path.join(sb_dir, "sing-box")
    workdir = tempfile.mkdtemp(prefix="sbverify-")
    os.chmod(workdir, 0o700)

    failures = 0
    try:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = [
                pool.submit(test_one, singbox, link, 19000 + i, args.timeout, workdir)
                for i, link in enumerate(tests)
            ]
            for fut in futs:
                name, ok, info = fut.result()
                if not ok:
                    failures += 1
                    print("  FAIL  %-26s %s" % (name, info))
                    continue
                warp, ip, colo, elapsed = info
                direct = "\u76f4\u51fa" in name
                good = (warp == "off" and ip == state.get("public_ip")) if direct else (warp == "on")
                if not good:
                    failures += 1
                    print("  FAIL  %-26s warp=%s ip=%s colo=%s %.2fs" % (name, warp, ip, colo, elapsed))
                else:
                    print("  OK    %-26s warp=%-3s ip=%-15s colo=%s %.2fs" % (name, warp, ip, colo, elapsed))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    print("VERIFY %d/%d OK" % (len(tests) - failures, len(tests)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
