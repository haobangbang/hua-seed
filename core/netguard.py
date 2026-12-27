#!/usr/bin/env python3
"""netguard.py —— 上网的五步检查（防 SSRF + 显式出口模式 + 请求级连接器）。

按五步执行：
    1. 校验协议（只准 http/https）
    2. 解析目标地址（域名 → 全部 IP）
    3. 拒绝不允许的网络地址（环回/私网/链路本地/CGNAT/保留段/字面量 fake-IP）
    4. 确保实际连接用的是已校验的地址（direct 模式每请求独立连接器直连已审数字 IP；
       proxy 模式仅经已核准的 trusted_proxy 转发，禁止盲走环境代理）
    5. 重定向逐跳重新校验（最多 3 跳，跨源自动剥离敏感头）

用法：
    ok, why, info = netguard.check_url(url)
    data = netguard.fetch(url, headers=..., timeout=20, max_bytes=1_500_000)
"""
from __future__ import annotations

import contextlib
import http.client
import ipaddress
import json
import os
import socket
import ssl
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


# fake-ip 代理段（RFC 2544 benchmarking / RFC 5180 IPv6 benchmarking）
FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")
FAKE_IP_NET6 = ipaddress.ip_network("2001:2::/48")
POLICY = None
_POLICY_LOCK = threading.Lock()
_POLICY_DISK_OBJ = None
_POLICY_MTIME = None
_MISSING_MTIME = -1
_POLICY_GEN = 0


def _policy_path() -> str:
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "data",
        "net_policy.json",
    )


def _fallback_config_policy() -> dict:
    try:
        from core import config as _cfg
        net_cfg = _cfg.load_config().get("network") or {}
        out = {}
        if "allow_fake_ip_range" in net_cfg:
            out["allow_fake_ip_range"] = net_cfg.get("allow_fake_ip_range")
        if "egress_mode" in net_cfg:
            out["egress_mode"] = net_cfg.get("egress_mode")
        if "trusted_proxy" in net_cfg:
            out["trusted_proxy"] = net_cfg.get("trusted_proxy")
        return out
    except Exception:
        return {"allow_fake_ip_range": False}


def reload_policy() -> dict:
    """强制从磁盘重新读取 data/net_policy.json，并递增策略代际号。"""
    global POLICY, _POLICY_DISK_OBJ, _POLICY_MTIME, _POLICY_GEN
    p = _policy_path()
    with _POLICY_LOCK:
        try:
            st = os.stat(p)
            with open(p, encoding="utf-8") as f:
                raw = json.load(f)
            POLICY = raw if isinstance(raw, dict) else {}
            _POLICY_MTIME = st.st_mtime_ns
        except OSError:
            POLICY = _fallback_config_policy()
            _POLICY_MTIME = _MISSING_MTIME
        except Exception:
            POLICY = {}
            _POLICY_MTIME = st.st_mtime_ns if "st" in locals() else _MISSING_MTIME
        _POLICY_DISK_OBJ = POLICY
        _POLICY_GEN += 1
        return POLICY


def _policy_snapshot() -> tuple:
    """原子返回 (策略副本, 策略代际号)；支持策略文件热刷新，同时尊重测试显式注入 POLICY。"""
    global POLICY, _POLICY_DISK_OBJ, _POLICY_MTIME, _POLICY_GEN
    p = _policy_path()
    with _POLICY_LOCK:
        if POLICY is not None and POLICY is not _POLICY_DISK_OBJ:
            return dict(POLICY), _POLICY_GEN
        try:
            st = os.stat(p)
            mtime = st.st_mtime_ns
        except OSError:
            if POLICY is None or _POLICY_MTIME != _MISSING_MTIME:
                POLICY = _fallback_config_policy()
                _POLICY_DISK_OBJ = POLICY
                _POLICY_MTIME = _MISSING_MTIME
                _POLICY_GEN += 1
            return dict(POLICY), _POLICY_GEN
        if POLICY is not None and _POLICY_MTIME == mtime:
            return dict(POLICY), _POLICY_GEN
        try:
            with open(p, encoding="utf-8") as f:
                raw = json.load(f)
            POLICY = raw if isinstance(raw, dict) else {}
        except Exception:
            POLICY = {}
        _POLICY_DISK_OBJ = POLICY
        _POLICY_MTIME = mtime
        _POLICY_GEN += 1
        return dict(POLICY), _POLICY_GEN


def policy() -> dict:
    """读 data/net_policy.json（不存在就回退 config.yaml / 默认全严；支持热刷新）。"""
    cfg, _gen = _policy_snapshot()
    return cfg


def _validate_proxy_url(proxy_url) -> str:
    """校验并规范化显式可信代理地址（仅允许 http/https，带合法主机与端口，禁止 path/query/fragment/userinfo）。"""
    if not isinstance(proxy_url, str):
        return ""
    u = proxy_url.strip()
    if not u or any(c in u for c in ("\r", "\n", " ", "\t")):
        return ""
    try:
        parsed = urllib.parse.urlsplit(u)
    except Exception:
        return ""
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return ""
    host = parsed.hostname or ""
    if not host:
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    if port is None or not (1 <= port <= 65535):
        return ""
    host_fmt = f"[{host}]" if ":" in host else host
    return f"{scheme}://{host_fmt}:{port}"


def egress_config() -> dict:
    """解析当前出口策略，返回 {mode, allow_fake_ip, trusted_proxy, generation, error}。

    两种显式出口：
    - direct（默认）：关闭隐式代理，禁用 fake-IP，每请求独立连接器直连已审数字 IP；
    - proxy：仅通过已核准的 trusted_proxy 出口，禁止盲走未知环境/系统代理。
    """
    cfg, gen = _policy_snapshot()
    raw_mode = cfg.get("egress_mode")
    raw_fake = cfg.get("allow_fake_ip_range")
    raw_proxy = cfg.get("trusted_proxy")
    trusted_proxy = _validate_proxy_url(raw_proxy)

    if raw_mode is None:
        if raw_fake is True:
            return {
                "mode": "proxy",
                "allow_fake_ip": True,
                "trusted_proxy": trusted_proxy,
                "generation": gen,
                "error": "" if trusted_proxy else "未配置合法的可信代理出口（trusted_proxy）",
                "legacy_fake_only": not bool(trusted_proxy),
            }
        return {
            "mode": "direct",
            "allow_fake_ip": False,
            "trusted_proxy": "",
            "generation": gen,
            "error": "",
            "legacy_fake_only": False,
        }

    if not isinstance(raw_mode, str) or raw_mode.strip().lower() not in ("direct", "proxy"):
        return {
            "mode": "invalid",
            "allow_fake_ip": False,
            "trusted_proxy": "",
            "generation": gen,
            "error": "出口模式 egress_mode 不合法（只允许 direct 或 proxy）",
            "legacy_fake_only": False,
        }

    mode = raw_mode.strip().lower()
    if mode == "direct":
        return {
            "mode": "direct",
            "allow_fake_ip": False,
            "trusted_proxy": "",
            "generation": gen,
            "error": "",
            "legacy_fake_only": False,
        }

    if not trusted_proxy:
        return {
            "mode": "proxy",
            "allow_fake_ip": False,
            "trusted_proxy": "",
            "generation": gen,
            "error": "代理模式未配置合法的可信代理出口（trusted_proxy）",
            "legacy_fake_only": False,
        }
    return {
        "mode": "proxy",
        "allow_fake_ip": (raw_fake is True),
        "trusted_proxy": trusted_proxy,
        "generation": gen,
        "error": "",
        "legacy_fake_only": False,
    }


SENSITIVE_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization", "host"})


def _normalize_ip(ip: str):
    """解析并规范化 IP（将 IPv4-mapped IPv6 如 ::ffff:127.0.0.1 还原为 IPv4）。"""
    a = ipaddress.ip_address(ip.strip("[]"))
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped is not None:
        return a.ipv4_mapped
    return a


def _is_literal_ip(host: str) -> bool:
    h = (host or "").strip("[]")
    if not h:
        return False
    try:
        ipaddress.ip_address(h)
        return True
    except Exception:
        pass
    try:
        socket.inet_aton(h)
        return True
    except OSError:
        return False


def _origin(url: str) -> tuple:
    p = urllib.parse.urlsplit(url)
    scheme = (p.scheme or "").lower()
    host = (p.hostname or "").lower()
    try:
        port = p.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if scheme == "https" else (80 if scheme == "http" else None)
    return (scheme, host, port)


def _strip_sensitive_headers(headers: dict) -> dict:
    return {k: v for k, v in headers.items() if k.lower() not in SENSITIVE_HEADERS}


def is_fake_ip(ip: str) -> bool:
    try:
        a = _normalize_ip(ip)
        return a in FAKE_IP_NET or a in FAKE_IP_NET6
    except Exception:
        return False


def fake_ip_allowed(ip: str, ec: dict = None) -> bool:
    ec = ec if ec is not None else egress_config()
    if ec["mode"] != "proxy":
        return False
    return is_fake_ip(ip) and (ec["allow_fake_ip"] is True)


def ip_kind(ip: str) -> str:
    """返回 public / private / loopback / link_local / multicast / reserved / unspecified / bad。"""
    try:
        a = _normalize_ip(ip)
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
    if not a.is_global:
        return "reserved"
    return "public"


def resolve(host: str, port: int = 443) -> list:
    """域名/字面量 IP → IP 列表（去重，空集拒绝）。"""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except Exception as e:
        raise Blocked("解析不了 %s（%s）" % (host, type(e).__name__))
    ips = []
    for fam, _t, _p, _c, sockaddr in infos:
        ip = sockaddr[0]
        if ip not in ips:
            ips.append(ip)
    if not ips:
        raise Blocked("解析不到可用地址：%s" % host)
    return ips


def _check_url(url: str, ec: dict) -> tuple:
    """使用指定策略快照执行五步里的 1-3，避免单次请求内策略热切换竞态。"""
    if ec["error"] and not ec["legacy_fake_only"]:
        return False, ec["error"], {}
    u = (url or "").strip()
    if not u:
        return False, "地址是空的", {}
    if u.startswith("//"):
        u = "https:" + u
    elif "://" not in u:
        u = "https://" + u
    try:
        parsed = urllib.parse.urlsplit(u)
    except Exception:
        return False, "地址格式不对", {}
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        return False, "只准 http/https，不许 %s" % (scheme or "空协议"), {}
    host = parsed.hostname or ""
    if not host:
        return False, "地址里没有主机名", {}
    try:
        raw_port = parsed.port
    except ValueError:
        return False, "地址端口不合法", {"host": host}
    if raw_port is not None and not (1 <= raw_port <= 65535):
        return False, "地址端口不合法", {"host": host}
    port = raw_port if raw_port is not None else (443 if scheme == "https" else 80)
    is_lit = _is_literal_ip(host)
    if is_lit and is_fake_ip(host):
        return False, "不许直接访问代理虚拟地址（%s）" % host, {"host": host}
    try:
        ips = resolve(host, port)
    except Blocked as e:
        return False, str(e), {"host": host}
    bad = [(ip, ip_kind(ip)) for ip in ips if ip_kind(ip) != "public"]
    if bad and not is_lit and all(fake_ip_allowed(ip, ec) for ip, _k in bad):
        return True, "", {"host": host, "ips": ips, "scheme": scheme, "url": u,
                          "fake_ip": True}
    if bad:
        ip, kind = bad[0]
        if is_lit and is_fake_ip(ip):
            return False, "不许直接访问代理虚拟地址（%s）" % host, {"host": host, "ips": ips}
        label = {"private": "内网地址", "loopback": "本机地址", "link_local": "链路本地地址",
                 "multicast": "组播地址", "reserved": "保留地址", "unspecified": "空地址",
                 "bad": "看不懂的地址"}.get(kind, kind)
        return False, "%s（%s）不给连：%s" % (label, ip, host), {"host": host, "ips": ips}
    return True, "", {"host": host, "ips": ips, "scheme": scheme, "url": u}


def check_url(url: str) -> tuple:
    """五步里的 1-3。返回 (ok, 原因, 信息)。"""
    return _check_url(url, egress_config())


def check_redirect(base: str, location: str) -> str:
    """重定向目标要逐跳重新校验，并且拼成绝对地址。"""
    target = urllib.parse.urljoin(base, (location or "").strip())
    ok, why, info = check_url(target)
    if not ok:
        raise Blocked("重定向被拒（%s）" % why)
    return info.get("url") or target


_PIN: dict = {}
_PIN_LOCK = threading.Lock()
_ORIG_GETADDRINFO = None


def _dispatch(host, port, *args, **kwargs):
    key = str(host).strip("[]").lower()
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
    """兼容旧调用的 DNS 钉死上下文（新 fetch 路径使用请求级连接器）。"""
    if not ips:
        yield
        return
    key = str(host).strip("[]").lower()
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


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """请求级直连 HTTP 连接器：仅连接已核准的不可变数字 IP 集，绝不二次 DNS 解析。"""

    def __init__(self, host, port=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT,
                 source_address=None, blocksize=8192, *, allowed_ips=()):
        super().__init__(host, port=port, timeout=timeout,
                         source_address=source_address, blocksize=blocksize)
        self._allowed_ips = tuple(allowed_ips)

    def connect(self):
        if not self._allowed_ips:
            raise Blocked("无已核准的目标地址")
        last_err = None
        for ip in self._allowed_ips:
            fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
            sock = socket.socket(fam, socket.SOCK_STREAM)
            try:
                if self.timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                    sock.settimeout(self.timeout)
                if self.source_address:
                    sock.bind(self.source_address)
                addr = (ip, self.port, 0, 0) if fam == socket.AF_INET6 else (ip, self.port)
                sock.connect(addr)
                self.sock = sock
                return
            except OSError as e:
                sock.close()
                last_err = e
            except Exception:
                sock.close()
                raise
        raise last_err or Blocked("无法连接到已核准地址")


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """请求级直连 HTTPS 连接器：连已核准数字 IP，用原主机名做 TLS SNI 与证书主机名校验。"""

    def __init__(self, host, port=None, key_file=None, cert_file=None,
                 timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None,
                 *, context=None, check_hostname=None, blocksize=8192,
                 allowed_ips=(), sni_host=""):
        ctx = context if context is not None else ssl.create_default_context()
        super().__init__(host, port=port, key_file=key_file, cert_file=cert_file,
                         timeout=timeout, source_address=source_address,
                         context=ctx, check_hostname=check_hostname, blocksize=blocksize)
        self._allowed_ips = tuple(allowed_ips)
        self._sni_host = (sni_host or self.host).strip("[]")

    def connect(self):
        if not self._allowed_ips:
            raise Blocked("无已核准的目标地址")
        last_err = None
        for ip in self._allowed_ips:
            fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
            raw_sock = socket.socket(fam, socket.SOCK_STREAM)
            try:
                if self.timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                    raw_sock.settimeout(self.timeout)
                if self.source_address:
                    raw_sock.bind(self.source_address)
                addr = (ip, self.port, 0, 0) if fam == socket.AF_INET6 else (ip, self.port)
                raw_sock.connect(addr)
                self.sock = self._context.wrap_socket(raw_sock, server_hostname=self._sni_host)
                return
            except OSError as e:
                raw_sock.close()
                last_err = e
            except Exception:
                raw_sock.close()
                raise
        raise last_err or Blocked("无法连接到已核准地址")


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, allowed_ips):
        super().__init__()
        self._allowed_ips = tuple(allowed_ips)

    def http_open(self, req):
        ips = self._allowed_ips
        return self.do_open(
            lambda host, **kw: _PinnedHTTPConnection(host, allowed_ips=ips, **kw),
            req,
        )


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, allowed_ips, sni_host: str, context=None):
        ctx = context if context is not None else ssl.create_default_context()
        super().__init__(context=ctx)
        self._allowed_ips = tuple(allowed_ips)
        self._sni_host = sni_host
        self._ssl_ctx = ctx

    def https_open(self, req):
        ips = self._allowed_ips
        sni = self._sni_host
        ctx = self._ssl_ctx
        return self.do_open(
            lambda host, **kw: _PinnedHTTPSConnection(
                host, allowed_ips=ips, sni_host=sni, context=ctx, **kw
            ),
            req,
        )


class _TrustedProxyHandler(urllib.request.ProxyHandler):
    """无条件强制走已核准的可信代理，跳过 proxy_bypass，防止 no_proxy 绕过回落系统 DNS。"""

    def proxy_open(self, req, proxy, type):
        orig_type = req.type
        p = urllib.parse.urlsplit(proxy)
        proxy_type = (p.scheme or orig_type).lower()
        host = p.hostname or ""
        host_fmt = f"[{host}]" if ":" in host else host
        req.set_proxy(f"{host_fmt}:{p.port}", proxy_type)
        if orig_type == proxy_type or orig_type == "https":
            return None
        return self.parent.open(req, timeout=req.timeout)


def _build_opener(info: dict, ec: dict):
    """按显式出口模式构建请求专属 opener（互不共享连接与解析状态）。"""
    if ec["error"]:
        raise Blocked(ec["error"])
    if ec["mode"] == "proxy":
        proxy = ec["trusted_proxy"]
        if not proxy:
            raise Blocked("未配置可信代理出口（trusted_proxy），拒绝发起请求")
        return urllib.request.build_opener(
            _TrustedProxyHandler({"http": proxy, "https": proxy}),
            _NoAutoRedirect(),
        )
    ips = tuple(info.get("ips") or ())
    if not ips:
        raise Blocked("无已核准的目标地址")
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoAutoRedirect(),
        _PinnedHTTPHandler(ips),
        _PinnedHTTPSHandler(ips, sni_host=info["host"]),
    )


def _open_once(url: str, headers: dict, timeout: int, max_bytes: int) -> tuple:
    """抓一次，不跟重定向。返回 (status, final_url, raw, charset, location)。"""
    ec = egress_config()
    if ec["error"]:
        raise Blocked(ec["error"])
    ok, why, info = _check_url(url, ec)
    if not ok:
        raise Blocked(why)
    norm_url = info.get("url") or url
    req = urllib.request.Request(norm_url, headers=headers)
    opener = _build_opener(info, ec)
    try:
        with opener.open(req, timeout=timeout) as r:
            raw = r.read(max_bytes)
            return r.status, r.geturl(), raw, (r.headers.get_content_charset() or "utf-8"), ""
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            return e.code, norm_url, b"", "utf-8", e.headers.get("Location") or ""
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
            base = final or cur
            nxt = check_redirect(base, location)
            if _origin(nxt) != _origin(base):
                h = _strip_sensitive_headers(h)
            cur = nxt
            continue
        return {"url": final, "raw": raw, "charset": charset}
    raise Blocked("重定向超过 %d 跳" % MAX_REDIRECTS)


if __name__ == "__main__":
    import sys
    for u in (sys.argv[1:] or ["https://example.com"]):
        ok, why, info = check_url(u)
        print(("可以 " if ok else "拒绝 ") + u + ("" if ok else "  ← " + why))
