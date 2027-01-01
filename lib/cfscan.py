#!/usr/bin/env python3
"""Cloudflare 边缘 IP 优选：TCP 延迟 + 用隧道域名做 TLS/HTTP 探测，写入 state["cf_ips"]。

默认从 Cloudflare 官方 IPv4 段随机抽样；扫描在服务器上执行，选出的 IP 代表
服务器到 Cloudflare 边缘的延迟。客户端在别的网络时可以重跑本脚本或手工改订阅里的 add。
"""

import argparse
import asyncio
import ipaddress
import os
import random
import ssl
import sys
import time
import urllib.request

import common

CF_V4_URL = "https://www.cloudflare.com/ips-v4"

FALLBACK_RANGES = [
    "173.245.48.0/20",
    "103.21.244.0/22",
    "103.22.200.0/22",
    "103.31.4.0/22",
    "141.101.64.0/18",
    "108.162.192.0/18",
    "190.93.240.0/20",
    "188.114.96.0/20",
    "197.234.240.0/22",
    "198.41.128.0/17",
    "162.158.0.0/15",
    "104.16.0.0/13",
    "104.24.0.0/14",
    "172.64.0.0/13",
    "131.0.72.0/22",
]


def load_ranges():
    try:
        with urllib.request.urlopen(CF_V4_URL, timeout=15) as r:
            text = r.read().decode("utf-8", "ignore")
        nets = [ipaddress.ip_network(x.strip()) for x in text.splitlines() if x.strip()]
        if nets:
            return nets
    except Exception:
        pass
    return [ipaddress.ip_network(x) for x in FALLBACK_RANGES]


def sample_ips(nets, n, rng):
    weights = [net.num_addresses for net in nets]
    out = set()
    tries = 0
    while len(out) < n and tries < n * 10:
        tries += 1
        net = rng.choices(nets, weights=weights, k=1)[0]
        addr = int(net.network_address) + rng.randrange(net.num_addresses)
        ip = ipaddress.IPv4Address(addr)
        if net.prefixlen < 31 and (ip == net.network_address or ip == net.broadcast_address):
            continue
        out.add(str(ip))
    return list(out)


async def tcp_probe(ip, sem, timeout):
    async with sem:
        t0 = time.perf_counter()
        try:
            _r, w = await asyncio.wait_for(asyncio.open_connection(ip, 443), timeout=timeout)
        except Exception:
            return None
        dt = (time.perf_counter() - t0) * 1000.0
        w.close()
        try:
            await w.wait_closed()
        except Exception:
            pass
        return (ip, dt)


async def scan_tcp(ips, timeout, conc):
    sem = asyncio.Semaphore(conc)
    tasks = [asyncio.create_task(tcp_probe(ip, sem, timeout)) for ip in ips]
    out = []
    for fut in asyncio.as_completed(tasks):
        r = await fut
        if r:
            out.append(r)
    return out


async def tls_probe(ip, sni, timeout=4.0):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    t0 = time.perf_counter()
    try:
        r, w = await asyncio.wait_for(
            asyncio.open_connection(ip, 443, ssl=ctx, server_hostname=sni), timeout=timeout
        )
    except Exception:
        return None
    t_tls = (time.perf_counter() - t0) * 1000.0
    try:
        req = (
            "GET / HTTP/1.1\r\nHost: %s\r\nUser-Agent: Mozilla/5.0\r\n"
            "Accept: */*\r\nConnection: close\r\n\r\n" % sni
        ).encode()
        w.write(req)
        await w.drain()
        line = await asyncio.wait_for(r.readline(), timeout=timeout)
        ttfb = (time.perf_counter() - t0) * 1000.0
        status = line.decode("utf-8", "ignore").strip()
        if not status.startswith("HTTP/"):
            return None
    except Exception:
        return None
    finally:
        w.close()
        try:
            await w.wait_closed()
        except Exception:
            pass
    return (ip, t_tls, ttfb, status)


def pick_sni(state):
    named = state.get("named") or {}
    hosts = named.get("hostnames") or {}
    for h in (hosts.get("warp") or []) + (hosts.get("direct") or []):
        if h:
            return h
    quick = state.get("quick") or {}
    for h in (quick.get("warp") or []) + (quick.get("direct") or []):
        if h:
            return h
    return None


async def run(args, state):
    sni = args.sni or pick_sni(state)
    if not sni:
        raise SystemExit("没有可用于 TLS 探测的隧道域名（先等快速隧道域名生效，或用 --sni 指定）")

    rng = random.Random(args.seed)
    nets = load_ranges()
    ips = sample_ips(nets, args.sample, rng)
    if args.extra_ips:
        ips += [x.strip() for x in args.extra_ips.split(",") if x.strip()]

    print("CF_SCAN sample=%d sni=%s" % (len(ips), sni))
    tcp = await scan_tcp(ips, timeout=args.tcp_timeout, conc=args.concurrency)
    tcp.sort(key=lambda x: x[1])
    print("CF_SCAN tcp_ok=%d/%d" % (len(tcp), len(ips)))
    if not tcp:
        raise SystemExit("没有可连通的 Cloudflare IP")

    candidates = tcp[: max(args.tls_candidates, args.count)]
    tls = await asyncio.gather(*[tls_probe(ip, sni) for ip, _ in candidates])
    ok = [x for x in tls if x]
    ok.sort(key=lambda x: x[2])
    print("CF_SCAN tls_ok=%d/%d" % (len(ok), len(candidates)))
    for i, (ip, t_tls, ttfb, status) in enumerate(ok[: args.count], 1):
        print("  %2d  %-16s tls=%7.1fms ttfb=%7.1fms %s" % (i, ip, t_tls, ttfb, status))
    if not ok:
        raise SystemExit("TLS 探测全部失败")

    chosen = [x[0] for x in ok[: args.count]]
    state["cf_ips"] = chosen
    common.save_state(state)
    n = common.write_url_files(state)
    print("CF_SCAN saved=%s urls=%d" % (",".join(chosen), n))
    return chosen


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=common.SB_DIR)
    ap.add_argument("--sample", type=int, default=300)
    ap.add_argument("--count", type=int, default=3)
    ap.add_argument("--concurrency", type=int, default=150)
    ap.add_argument("--tcp-timeout", type=float, default=1.2)
    ap.add_argument("--tls-candidates", type=int, default=25)
    ap.add_argument("--sni", default="")
    ap.add_argument("--extra-ips", default="")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    common.SB_DIR = args.dir
    common.STATE_FILE = os.path.join(args.dir, "sbaw-state.json")
    state = common.load_state()
    asyncio.run(run(args, state))
    return 0


if __name__ == "__main__":
    sys.exit(main())
