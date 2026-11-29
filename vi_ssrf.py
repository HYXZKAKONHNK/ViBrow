# -*- coding: utf-8 -*-
"""ViBrow SSRF-guard: центральная проверка URL перед любым сетевым запросом.

Только стандартная библиотека (ipaddress, socket, urllib.parse, time).
Философия: fail-closed — любая неопределённость (нет DNS, кривой URL,
нераспознанный адрес) означает блокировку.

Что блокируем:
  * схемы кроме http/https (file, ftp, gopher, dict и т.д.);
  * loopback / private / link-local / CGNAT / reserved / multicast /
    unspecified адреса IPv4 и IPv6 (включая 169.254.169.254, 0.0.0.0,
    100.64.0.0/10, ::1, fc00::/7, fe80::/10, 6to4 2002::/16,
    IPv4-mapped ::ffff:a.b.c.d);
  * обфусцированные литералы ("2130706433", "127.1", "0x7f000001") — их
    пропускает через getaddrinfo(), результат тоже проверяется;
  * внутренние имена: localhost, *.local, *.internal, metadata.google и т.д.;
  * "частично приватный" DNS (если хотя бы один из A/AAAA-ответов
    приватный — блокируем весь хост, это защита от round-robin обхода).

Единственное исключение (allow_local=True): свой же bridge-сервер
ViBrow на 127.0.0.1:8765 / localhost:8765 — иначе браузер не откроет
собственную стартовую страницу.
"""

import socket
import time
from ipaddress import ip_address, ip_network
from urllib.parse import urlsplit

__all__ = ["SsrfBlocked", "SsrfDnsError", "guard_url", "guard_host"]

ALLOWED_SCHEMES = {"http", "https"}

# Свой локальный bridge-сервер (viengine.py, LOCAL_SERVER_PORT).
BRIDGE_PORT = 8765
BRIDGE_HOSTS = {"127.0.0.1", "localhost", "::1"}

BLOCKED_HOSTS = {
    "localhost",
    "ip6-localhost",
    "ip6-loopback",
    "ip6-allnodes",
    "ip6-allrouters",
    "broadcasthost",
    "metadata",
    "kubernetes",
    "kubernetes.default",
    "kubernetes.default.svc",
}

# Suffix-правила: имя заканчивается на ... → блок.
BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".localdomain",
    ".internal",
    ".intranet",
    ".corp",
    ".private",
    ".home.arpa",
    ".lan",
    ".srv",
    ".consul",
)

# Дополнительные сети к встроенным свойствам ipaddress
# (страховка: поведение is_global/is_private менялось между версиями Python).
_EXTRA_BLOCK = [
    ip_network(net)
    for net in (
        # IPv4
        "100.64.0.0/10",   # CGNAT (операторские сети)
        "192.0.0.0/24",    # IETF protocol assignments
        "192.0.2.0/24",    # TEST-NET-1
        "198.18.0.0/15",   # benchmarking
        "198.51.100.0/24", # TEST-NET-2
        "203.0.113.0/24",  # TEST-NET-3
        "240.0.0.0/4",     # reserved + broadcast
        "255.255.255.255/32",
        # IPv6
        "64:ff9b::/96",    # NAT64
        "64:ff9b:1::/48",  # NAT64 local
        "100::/64",        # discard-only
        "2001::/32",       # Teredo (туннель, можно пробиться к внутреннему)
        "2001:20::/28",    # ORCHID
        "2001:db8::/32",   # documentation
        "2002::/16",       # 6to4: в IPv4-части может быть приватный адрес
        "3fff::/20",       # documentation (RFC 9637)
        "5f00::/16",       # SRv6 SIDs (RFC 9602)
        "fc00::/7",        # unique local
        "fe80::/10",       # link-local
        "ff00::/8",        # multicast
    )
]


class SsrfBlocked(Exception):
    """URL заблокирован SSRF-guard (наследуется от Exception,
    чтобы не ломать существующие generic except)."""


class SsrfDnsError(SsrfBlocked):
    """Хост не резолвится (NXDOMAIN / нет сети / кривое имя).

    Это НЕ атака: запрос всё равно не смог бы соединиться. Отдельный
    класс нужен, чтобы UI показывал «сайт не найден» и предлагал поиск,
    а не пугал диалогом про SSRF. Наследуется от SsrfBlocked, поэтому
    все существующие generic except продолжают работать."""


def _ip_is_blocked(ip) -> bool:
    """True, если адрес не является публичным интернет-адресом."""
    # IPv4-mapped / IPv4-compatible IPv6: смотрим на вложенный IPv4.
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        return _ip_is_blocked(mapped)
    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return True
    if not ip.is_global:
        return True
    for net in _EXTRA_BLOCK:
        if ip in net:
            return True
    return False


def _parse_ip(text):
    try:
        return ip_address(text)
    except ValueError:
        return None


def _resolve_all(host, port):
    """getaddrinfo + проверка КАЖДОГО адреса. Ничего не резолвится? -> None."""
    try:
        infos = socket.getaddrinfo(
            host, port or 0, proto=socket.IPPROTO_TCP, type=socket.SOCK_STREAM
        )
    except (socket.gaierror, UnicodeError, OSError, ValueError):
        return None
    if not infos:
        return None
    addresses = []
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            return None
        raw = sockaddr[0]
        # Убираем зону IPv6 вида fe80::1%eth0
        raw = raw.split("%", 1)[0]
        ip = _parse_ip(raw)
        if ip is None:
            return None
        addresses.append(ip)
    return addresses


# TTL-кэш: не резолвить DNS по второму разу на каждый редирект.
_DNS_TTL = 10.0
_DNS_MAX = 512
_dns_cache = {}


def _dns_status(host, port):
    """True — ок, False — приватный/внутренний, None — DNS не ответил.
    Результат кэшируется (TTL), чтобы не резолвить на каждом редиректе."""
    now = time.monotonic()
    cached = _dns_cache.get(host)
    if cached is not None and cached[0] > now:
        return cached[1]
    addresses = _resolve_all(host, port)
    if addresses is None:
        status = None                      # DNS не резолвится
    else:
        status = not any(_ip_is_blocked(ip) for ip in addresses)
    if len(_dns_cache) >= _DNS_MAX:
        _dns_cache.clear()
    _dns_cache[host] = (now + _DNS_TTL, status)
    return status


def _local_bridge_url(host, port):
    if host not in BRIDGE_HOSTS:
        return None
    if (port or 80) != BRIDGE_PORT:
        return None
    return "http://%s:%d/" % ("127.0.0.1" if host == "::1" else host, BRIDGE_PORT)


def guard_host(host, port=None, allow_local=False):
    """Проверяет только хост (без схемы). Бросает SsrfBlocked."""
    if not host:
        raise SsrfBlocked("SSRF: URL без хоста")
    host = host.strip().strip("[]").rstrip(".").lower()
    if not host:
        raise SsrfBlocked("SSRF: пустой хост")

    if allow_local:
        bridge = _local_bridge_url(host, port)
        if bridge is not None:
            return host

    # 1. Известные внутренние имена (проверяем до DNS — дешевле).
    bare = host[4:] if host.startswith("www.") else host
    if host in BLOCKED_HOSTS or bare in BLOCKED_HOSTS:
        raise SsrfBlocked("SSRF: внутреннее имя '%s'" % host)
    for suffix in BLOCKED_SUFFIXES:
        if host.endswith(suffix):
            raise SsrfBlocked("SSRF: внутренний домен '%s'" % host)

    # 2. Литерал IP? (проверяем сразу, без DNS)
    ip = _parse_ip(host)
    if ip is not None:
        if _ip_is_blocked(ip):
            raise SsrfBlocked("SSRF: приватный/внутренний адрес %s" % host)
        return host

    # 3. Всё остальное — через DNS (ловит и обфускацию вида 2130706433,
    #    и hostname, который резолвится во внутреннюю сеть).
    status = _dns_status(host, port)
    if status is None:
        raise SsrfDnsError(
            "Хост '%s' не найден: адрес не существует или DNS недоступен."
            " Проверьте адрес или поищите этот запрос." % host
        )
    if not status:
        raise SsrfBlocked(
            "SSRF: хост '%s' резолвится во внутренний/приватный адрес"
            % host
        )
    return host


def guard_url(url, allow_local=False):
    """Проверяет URL целиком. Возвращает нормализованный URL
    или бросает SsrfBlocked. Fail-closed."""
    if not isinstance(url, str) or not url:
        raise SsrfBlocked("SSRF: пустой URL")
    if len(url) > 8192:
        raise SsrfBlocked("SSRF: URL длиннее 8 КиБ")
    try:
        parts = urlsplit(url)
        scheme = (parts.scheme or "").lower()
        host = parts.hostname
        port = parts.port  # ValueError на кривой порт
    except (ValueError, UnicodeError) as exc:
        raise SsrfBlocked("SSRF: некорректный URL (%s)" % exc)

    if scheme not in ALLOWED_SCHEMES:
        raise SsrfBlocked(
            "SSRF: схема '%s' запрещена (разрешены http/https)" % scheme
        )
    if not host:
        raise SsrfBlocked("SSRF: URL без хоста")

    guard_host(host, port, allow_local=allow_local)
    return url


def clear_cache():
    """Сброс DNS-кэша (для тестов)."""
    _dns_cache.clear()
