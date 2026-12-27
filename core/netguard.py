#!/usr/bin/env python3
"""netguard.py -- Five-step SSRF defense with explicit egress modes and per-request connectors.

Steps:
    1. Validate scheme (http/https only) and port (1..65535)
    2. Resolve target host to all IP addresses (reject empty sets)
    3. Reject non-public addresses (loopback, private, link-local, CGNAT, reserved, literal fake-IP)
    4. Connect via a per-request pinned numeric-IP connector (direct) or validated trusted_proxy (proxy)
    5. Re-validate every redirect hop (max 3) and strip sensitive headers across origins

Usage:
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
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


class Blocked(Exception):
    """Raised when a URL or egress target is blocked by security policy."""


# Benchmarking ranges used by fake-ip DNS proxies (RFC 2544 / RFC 5180)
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
        for k in ("allow_fake_ip_range", "egress_mode", "trusted_proxy"):
            if k in net_cfg:
                out[k] = net_cfg.get(k)
        return out
    except Exception:
        return {"allow_fake_ip_range": False}


def reload_policy() -> dict:
    """Reload `data/net_policy.json` from disk and increment policy generation."""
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
    """Atomically return `(policy_copy, generation)` with mtime hot-reload and test override support."""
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
    """Return active network policy (hot-reloaded from `data/net_policy.json`)."""
    cfg, _gen = _policy_snapshot()
    return cfg


def _validate_proxy_url(proxy_url) -> str:
    """Validate and normalize an explicit trusted proxy URL (http/https, host+port, no path/userinfo)."""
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
    """Resolve explicit egress mode (`direct` default or `proxy` with validated `trusted_proxy`)."""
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
                "error": "" if trusted_proxy else "trusted_proxy is required for proxy egress",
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
            "error": "invalid egress_mode (expected 'direct' or 'proxy')",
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
            "error": "proxy mode requires a valid trusted_proxy URL",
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
    """Parse IP and unwrap IPv4-mapped IPv6 addresses (e.g. `::ffff:127.0.0.1`)."""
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
    """Classify IP as public / private / loopback / link_local / multicast / reserved / unspecified / bad."""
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
    """Resolve host to a non-empty deduplicated list of IP strings."""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except Exception as e:
        raise Blocked("failed to resolve %s (%s)" % (host, type(e).__name__))
    ips = []
    for _fam, _t, _p, _c, sockaddr in infos:
        ip = sockaddr[0]
        if ip not in ips:
            ips.append(ip)
    if not ips:
        raise Blocked("no usable IP resolved for %s" % host)
    return ips


def _check_url(url: str, ec: dict) -> tuple:
    """Validate URL steps 1-3 against an immutable egress config snapshot."""
    if ec["error"] and not ec["legacy_fake_only"]:
        return False, ec["error"], {}
    u = (url or "").strip()
    if not u:
        return False, "empty URL", {}
    if u.startswith("//"):
        u = "https:" + u
    elif "://" not in u:
        u = "https://" + u
    try:
        parsed = urllib.parse.urlsplit(u)
    except Exception:
        return False, "malformed URL", {}
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        return False, "only http/https allowed, got %s" % (scheme or "empty"), {}
    host = parsed.hostname or ""
    if not host:
        return False, "missing hostname", {}
    try:
        raw_port = parsed.port
    except ValueError:
        return False, "invalid port", {"host": host}
    if raw_port is not None and not (1 <= raw_port <= 65535):
        return False, "port out of range", {"host": host}
    port = raw_port if raw_port is not None else (443 if scheme == "https" else 80)
    is_lit = _is_literal_ip(host)
    if is_lit and is_fake_ip(host):
        return False, "direct literal fake-IP access is blocked (%s)" % host, {"host": host}
    try:
        ips = resolve(host, port)
    except Blocked as e:
        return False, str(e), {"host": host}
    bad = [(ip, ip_kind(ip)) for ip in ips if ip_kind(ip) != "public"]
    if bad and not is_lit and all(fake_ip_allowed(ip, ec) for ip, _k in bad):
        return True, "", {"host": host, "ips": ips, "scheme": scheme, "url": u, "fake_ip": True}
    if bad:
        ip, kind = bad[0]
        if is_lit and is_fake_ip(ip):
            return False, "direct literal fake-IP access is blocked (%s)" % host, {"host": host, "ips": ips}
        return False, "blocked %s address (%s) for host %s" % (kind, ip, host), {"host": host, "ips": ips}
    return True, "", {"host": host, "ips": ips, "scheme": scheme, "url": u}


def check_url(url: str) -> tuple:
    """Validate URL steps 1-3. Returns `(ok, reason, info)`."""
    return _check_url(url, egress_config())


def check_redirect(base: str, location: str) -> str:
    """Resolve and re-validate a redirect target."""
    target = urllib.parse.urljoin(base, (location or "").strip())
    ok, why, info = check_url(target)
    if not ok:
        raise Blocked("redirect blocked (%s)" % why)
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
    """Legacy DNS pinning context (new `fetch` uses per-request pinned connectors)."""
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
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """Per-request HTTP connector bound strictly to pre-validated numeric IPs."""

    def __init__(
        self, host, port=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT,
        source_address=None, blocksize=8192, *, allowed_ips=(),
    ):
        super().__init__(host, port=port, timeout=timeout, source_address=source_address, blocksize=blocksize)
        self._allowed_ips = tuple(allowed_ips)

    def connect(self):
        if not self._allowed_ips:
            raise Blocked("no validated target IPs")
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
        raise last_err or Blocked("failed to connect to validated IPs")


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Per-request HTTPS connector: connects to validated numeric IPs with original SNI/hostname check."""

    def __init__(
        self, host, port=None, key_file=None, cert_file=None,
        timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None,
        *, context=None, check_hostname=None, blocksize=8192,
        allowed_ips=(), sni_host="",
    ):
        ctx = context if context is not None else ssl.create_default_context()
        super().__init__(
            host, port=port, key_file=key_file, cert_file=cert_file,
            timeout=timeout, source_address=source_address,
            context=ctx, check_hostname=check_hostname, blocksize=blocksize,
        )
        self._allowed_ips = tuple(allowed_ips)
        self._sni_host = (sni_host or self.host).strip("[]")

    def connect(self):
        if not self._allowed_ips:
            raise Blocked("no validated target IPs")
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
        raise last_err or Blocked("failed to connect to validated IPs")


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
    """Unconditionally routes through the validated trusted_proxy, ignoring no_proxy bypasses."""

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
    """Build an isolated per-request opener according to explicit egress mode."""
    if ec["error"]:
        raise Blocked(ec["error"])
    if ec["mode"] == "proxy":
        proxy = ec["trusted_proxy"]
        if not proxy:
            raise Blocked("trusted_proxy is required for proxy egress")
        return urllib.request.build_opener(
            _TrustedProxyHandler({"http": proxy, "https": proxy}),
            _NoAutoRedirect(),
        )
    ips = tuple(info.get("ips") or ())
    if not ips:
        raise Blocked("no validated target IPs")
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoAutoRedirect(),
        _PinnedHTTPHandler(ips),
        _PinnedHTTPSHandler(ips, sni_host=info["host"]),
    )


def _open_once(url: str, headers: dict, timeout: int, max_bytes: int) -> tuple:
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
    """Fetch a URL through all 5 SSRF checks. Returns `{'url', 'raw', 'charset'}` or raises `Blocked`."""
    h = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8"}
    h.update(headers or {})
    cur = url
    for _hop in range(MAX_REDIRECTS + 1):
        status, final, raw, charset, location = _open_once(cur, h, timeout, max_bytes)
        if status in (301, 302, 303, 307, 308):
            if not location:
                raise Blocked("redirect missing Location header")
            base = final or cur
            nxt = check_redirect(base, location)
            if _origin(nxt) != _origin(base):
                h = _strip_sensitive_headers(h)
            cur = nxt
            continue
        return {"url": final, "raw": raw, "charset": charset}
    raise Blocked("exceeded max redirects (%d)" % MAX_REDIRECTS)


if __name__ == "__main__":
    import sys
    for u in (sys.argv[1:] or ["https://example.com"]):
        ok, why, _info = check_url(u)
        print(("ALLOW " if ok else "BLOCK ") + u + ("" if ok else "  <- " + why))
