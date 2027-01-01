#!/usr/bin/env python3
"""同步 Cloudflare 快速隧道域名到订阅。

cloudflared --url 每次启动会拿到一个随机的 *.trycloudflare.com 域名，写在日志里。
本脚本读取 8 个 argo-* 单元对应日志，解析域名、确认可解析后，写回 state 并重生成
url.txt / sub.txt。由 argo-sub-sync.timer 每 2 分钟执行一次。
"""

import argparse
import os
import re
import socket
import sys
import time

import common

# (unit name, inbound port, kind, index)
UNITS = []
for _i in range(4):
    UNITS.append(("argo-warp-%d" % (_i + 1), common.QUICK_WARP_PORTS[_i], "warp", _i))
for _i in range(4):
    UNITS.append(("argo-direct-%d" % (_i + 1), common.QUICK_DIRECT_PORTS[_i], "direct", _i))

DOMAIN_RE = re.compile(r"[a-z0-9][a-z0-9-]*\.trycloudflare\.com")


def log_path(sb_dir, unit):
    return os.path.join(sb_dir, unit + ".log")


def read_domain(path):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 65536))
            data = f.read().decode("utf-8", "ignore")
    except OSError:
        return ""
    found = DOMAIN_RE.findall(data)
    return found[-1] if found else ""


def resolves(host):
    try:
        socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        return True
    except OSError:
        return False


def collect(sb_dir, only_resolved=True):
    hosts = {}
    for unit, _port, kind, idx in UNITS:
        host = read_domain(log_path(sb_dir, unit))
        if not host:
            continue
        if only_resolved and not resolves(host):
            continue
        hosts[(kind, idx)] = host
    return hosts


def apply_hosts(state, hosts):
    quick = state.get("quick") or {}
    for kind in ("warp", "direct"):
        arr = list(quick.get(kind) or [])
        arr += [""] * (4 - len(arr))
        quick[kind] = arr[:4]
    for (kind, idx), host in hosts.items():
        quick[kind][idx] = host
    state["quick"] = quick


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=common.SB_DIR)
    ap.add_argument("--wait", type=int, default=0, help="等待域名可解析的最长秒数")
    ap.add_argument("--interval", type=int, default=5)
    args = ap.parse_args()

    sb_dir = args.dir
    common.SB_DIR = sb_dir
    common.STATE_FILE = os.path.join(sb_dir, "sbaw-state.json")

    # 多个 argo 单元的 ExecStartPost 可能同时触发，用文件锁串行化
    lock_file = None
    try:
        import fcntl

        lock_file = open("/run/sbaw-sync.lock", "w")
        fcntl.flock(lock_file, fcntl.LOCK_EX)
    except OSError:
        lock_file = None

    state = common.load_state()
    deadline = time.time() + args.wait
    while True:
        hosts = collect(sb_dir, only_resolved=True)
        if len(hosts) >= len(UNITS) or time.time() >= deadline:
            break
        time.sleep(args.interval)

    apply_hosts(state, hosts)
    common.save_state(state)
    n = common.write_url_files(state, sb_dir)

    missing = [unit for unit, _p, kind, idx in UNITS if (kind, idx) not in hosts]
    print("SYNC resolved=%d/%d urls=%d" % (len(hosts), len(UNITS), n))
    if missing:
        print("UNRESOLVED: " + ", ".join(missing))
    return 0


if __name__ == "__main__":
    sys.exit(main())
