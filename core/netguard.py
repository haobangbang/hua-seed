#!/usr/bin/env python3
"""netguard.py —— 上网的五步检查（S3，防 SSRF）。

外审的原话：只检查 URL 里有没有 `127.0.0.1` 不够——域名可以解析到内网，
公开地址可以 302 到内网，检查完到真连上之间还能变。所以这里按五步来：

    1. 校验协议（只准 http/https）
    2. 解析目标地址（域名 → 全部 IP）
    3. 拒绝不允许的网络地址（环回/私网/链路本地/保留段）
    4. **确保实际连接用的是已校验的地址**（把 DNS 钉住，防重绑定）
    5. **重定向逐跳重新校验**（最多 3 跳，每跳都过一遍 1-4）

用法：
    ok, why, info = netguard.check_url(url)
    data = netguard.fetch(url, headers=..., timeout=20, max_bytes=1_500_000)
"""
from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request

ALLOWED_SCHEMES = ("http", "https")
MAX_REDIRECTS = 3
USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


class Blocked(Exception):
    """不许连。带上人能看懂的原因。"""


# fake-ip 代理段（RFC 2544 benchmarking）：这台机器上域名都解析到这里
FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")
# 这台 Mac 的 fake-ip DNS 也会返回 IPv6 benchmarking 段（RFC 5180，例如 2001:2::2a）。
FAKE_IP_NET6 = ipaddress.ip_network("2001:2::/48")
POLICY = None


def policy() -> dict:
    """读 data/net_policy.json（不存在就默认全严）。"""
    global POLICY
    if POLICY is not None:
        return POLICY
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "net_policy.json")
    try:
        with open(p, encoding="utf-8") as f:
            POLICY = json.load(f) or {}
    except Exception:
        try:
            from core import config as _cfg
            POLICY = {"allow_fake_ip_range": bool(_cfg.load_config().get("network", {}).get("allow_fake_ip_range", False))}
        except Exception:
            POLICY = {"allow_fake_ip_range": False}
    return POLICY


def is_fake_ip(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip.strip("[]"))
        return a in FAKE_IP_NET or a in FAKE_IP_NET6
    except Exception:
        return False


def fake_ip_allowed(ip: str) -> bool:
    return is_fake_ip(ip) and bool(policy().get("allow_fake_ip_range"))


def ip_kind(ip: str) -> str:
    """返回 public / private / loopback / link_local / multicast / reserved / unspecified / bad。"""
    try:
        a = ipaddress.ip_address(ip.strip("[]"))
    except Exception:
        return "bad"
    if a.is_unspecified:
        return "unspecified"
    if a.is_loopback:
        return "loopback"
    if a.is_link_local:
        return "link_local"
    if a.is_multicast:
        return "multicast"
    if a.is_private:
        return "private"
    if a.is_reserved:
        return "reserved"
    return "public"


def resolve(host: str, port: int = 443) -> list:
    """域名/字面量 IP → IP 列表（去重）。"""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except Exception as e:
        raise Blocked("解析不了 %s（%s）" % (host, type(e).__name__))
    ips = []
    for fam, _t, _p, _c, sockaddr in infos:
        ip = sockaddr[0]
        if ip not in ips:
            ips.append(ip)
    return ips


def check_url(url: str) -> tuple:
    """五步里的 1-3。返回 (ok, 原因, 信息)。"""
    u = (url or "").strip()
    if not u:
        return False, "地址是空的", {}
    if u.startswith("//"):
        u = "https:" + u
    parsed = urllib.parse.urlsplit(u if "://" in u else "https://" + u)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        return False, "只准 http/https，不许 %s" % (scheme or "空协议"), {}
    host = parsed.hostname or ""
    if not host:
        return False, "地址里没有主机名", {}
    try:
        ips = resolve(host, parsed.port or (443 if scheme == "https" else 80))
    except Blocked as e:
        return False, str(e), {"host": host}
    bad = [(ip, ip_kind(ip)) for ip in ips if ip_kind(ip) != "public"]
    if bad and all(fake_ip_allowed(ip) for ip, _k in bad):
        # 这台机器走 fake-ip 代理：域名解析到 198.18.0.x 是正常的，
        # 真连的时候是本地代理按域名转发。放行，但在信息里标明。
        return True, "", {"host": host, "ips": ips, "scheme": scheme, "url": u,
                          "fake_ip": True}
    if bad:
        ip, kind = bad[0]
        label = {"private": "内网地址", "loopback": "本机地址", "link_local": "链路本地地址",
                 "multicast": "组播地址", "reserved": "保留地址", "unspecified": "空地址",
                 "bad": "看不懂的地址"}.get(kind, kind)
        return False, "%s（%s）不给连：%s" % (label, ip, host), {"host": host, "ips": ips}
    return True, "", {"host": host, "ips": ips, "scheme": scheme, "url": u}


def check_redirect(base: str, location: str) -> str:
    """重定向目标要逐跳重新校验，并且拼成绝对地址。"""
    target = urllib.parse.urljoin(base, location or "")
    ok, why, _info = check_url(target)
    if not ok:
        raise Blocked("重定向被拒（%s）" % why)
    return target


# 2026-10-29：钉 DNS 原来是"进入时换函数、退出时换回来"。两个请求的窗口一重叠，
# 退出顺序反了就会把补丁**永久留下**（实测两个线程就能复现：a.example 被钉在旧 IP 上）。
# 在跑 HTTP 服务的进程里，这会悄悄毒化后面所有抓取。改成：**装一次分派器 + 一张注册表**。
_PIN: dict = {}
_PIN_LOCK = threading.Lock()
_ORIG_GETADDRINFO = None


def _dispatch(host, port, *args, **kwargs):
    key = str(host).strip("[]")
    with _PIN_LOCK:
        ip = _PIN.get(key)
    if ip:
        return _ORIG_GETADDRINFO(ip, port, *args, **kwargs)
    return _ORIG_GETADDRINFO(host, port, *args, **kwargs)


def _install_dispatcher() -> None:
    global _ORIG_GETADDRINFO
    if _ORIG_GETADDRINFO is None:
        _ORIG_GETADDRINFO = socket.getaddrinfo
        socket.getaddrinfo = _dispatch


@contextlib.contextmanager
def pinned_dns(host: str, ips: list):
    """把 host 的解析钉死在校验过的 IP 上（第 4 步）。

    不钉的话：我们查的时候域名指向公网，真连的时候可能指向 127.0.0.1——
    这就是 DNS rebinding。钉住之后，连接只能去我们验过的那个地址。
    """
    if not ips:
        yield
        return
    key = str(host).strip("[]")
    _install_dispatcher()
    with _PIN_LOCK:
        _PIN[key] = ips[0]
    try:
        yield
    finally:
        with _PIN_LOCK:
            _PIN.pop(key, None)


class _NoAutoRedirect(urllib.request.HTTPRedirectHandler):
    """自己处理重定向：每跳都要重新校验，不能让 urllib 闷头跳。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _open_once(url: str, headers: dict, timeout: int, max_bytes: int) -> tuple:
    """抓一次，不跟重定向。返回 (status, final_url, raw, charset, location)。"""
    ok, why, info = check_url(url)
    if not ok:
        raise Blocked(why)
    req = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(_NoAutoRedirect())
    with pinned_dns(info["host"], info.get("ips") or []):
        try:
            with opener.open(req, timeout=timeout) as r:
                raw = r.read(max_bytes)
                return r.status, r.geturl(), raw, (r.headers.get_content_charset() or "utf-8"), ""
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                return e.code, url, b"", "utf-8", e.headers.get("Location") or ""
            raise


def fetch(url: str, headers: dict = None, timeout: int = 20, max_bytes: int = 1_500_000) -> dict:
    """按五步抓一个页面。返回 {"url","raw","charset"}，被拒时抛 Blocked。"""
    h = {"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    h.update(headers or {})
    cur = url
    for _hop in range(MAX_REDIRECTS + 1):
        status, final, raw, charset, location = _open_once(cur, h, timeout, max_bytes)
        if status in (301, 302, 303, 307, 308):
            if not location:
                raise Blocked("重定向没给目标地址")
            cur = check_redirect(cur, location)     # 第 5 步：逐跳重新校验
            continue
        return {"url": final, "raw": raw, "charset": charset}
    raise Blocked("重定向超过 %d 跳" % MAX_REDIRECTS)


if __name__ == "__main__":
    import sys
    for u in (sys.argv[1:] or ["https://example.com"]):
        ok, why, info = check_url(u)
        print(("可以 " if ok else "拒绝 ") + u + ("" if ok else "  ← " + why))
