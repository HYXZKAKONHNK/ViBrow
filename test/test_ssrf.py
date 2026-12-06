# -*- coding: utf-8 -*-
"""Тесты SSRF-guard'а ViBrow. Запуск: python test_ssrf.py"""
import sys
import traceback

from vi_ssrf import SsrfBlocked, guard_url, clear_cache

FAILS = []


def ok(name, fn):
    try:
        fn()
        print("[OK]  %s" % name)
    except Exception:
        print("[FAIL] %s" % name)
        traceback.print_exc()
        FAILS.append(name)


def expect_block(url, allow_local=False):
    def _run():
        try:
            result = guard_url(url, allow_local=allow_local)
        except SsrfBlocked:
            return
        raise AssertionError("должен быть заблокирован, но прошёл: %r" % result)
    return _run


def expect_pass(url, allow_local=False):
    def _run():
        result = guard_url(url, allow_local=allow_local)
        assert result == url, "%r != %r" % (result, url)
    return _run


# --- Блокировки -------------------------------------------------------------
BLOCKED = [
    ("loopback ip", "http://127.0.0.1/"),
    ("loopback ip :port", "http://127.0.0.1:80/admin"),
    ("loopback name", "http://localhost:8080/"),
    ("loopback name с точкой", "http://localhost./"),
    ("obfuscated ip", "http://2130706433/"),          # 127.0.0.1 в decimal
    ("short ip", "http://127.1/"),
    ("hex ip", "http://0x7f000001/"),
    ("metadata", "http://169.254.169.254/latest/meta-data/"),
    ("metadata dns", "http://metadata.google.internal/"),
    ("metadata suffix", "http://metadata.google.internal./computeMetadata/v1/"),
    ("link-local", "http://169.254.1.1/"),
    ("private 10.x", "http://10.0.0.1/"),
    ("private 172.x", "http://172.16.5.5/"),
    ("private 192.168.x", "http://192.168.1.1/router"),
    ("cgnat", "http://100.64.0.1/"),
    ("0.0.0.0", "http://0.0.0.0:22/"),
    ("unspecified name", "http://0.0.0.0/"),
    ("ipv6 loopback", "http://[::1]/"),
    ("ipv6 link-local", "http://[fe80::1]/"),
    ("ipv6 ula", "http://[fd00::1]/"),
    ("ipv4-mapped private", "http://[::ffff:192.168.1.1]/"),
    ("ipv4-mapped loopback", "http://[::ffff:127.0.0.1]/"),
    ("6to4 private", "http://[2002:c0a8:101::1]/"),   # 192.168.1.1 через 6to4
    ("file scheme", "file:///C:/Windows/System32/config/SAM"),
    ("ftp scheme", "ftp://ftp.example.com/"),
    ("gopher scheme", "gopher://127.0.0.1:70/"),
    ("dict scheme", "dict://127.0.0.1:6379/info"),
    ("no host", "http:///path"),
    ("credentials", "http://user:pass@127.0.0.1/"),
    ("localhost suffix", "http://foo.localhost/"),
    ("local suffix", "http://nas.local/"),
    ("internal suffix", "http://db.internal/"),
    ("huge url", "http://example.com/" + "a" * 9000),
    ("not a string", 12345),
    ("empty", ""),
]

for name, url in BLOCKED:
    ok("block: %s (%s)" % (name, str(url)[:50]), expect_block(url))

# allow_local НЕ спасает чужие внутренние адресы
ok(
    "allow_local не пускает на 192.168.1.1",
    expect_block("http://192.168.1.1/", allow_local=True),
)
ok(
    "allow_local не пускает localhost:8080",
    expect_block("http://localhost:8080/", allow_local=True),
)

# --- Разрешённые ------------------------------------------------------------
PASSED = [
    ("https", "https://example.com/"),
    ("http", "http://example.com/page?q=1"),
    ("unicode host", "https://пример.рф/"),
]

for name, url in PASSED:
    ok("pass: %s" % name, expect_pass(url))

ok(
    "bridge со стартовой страницы (allow_local)",
    expect_pass("http://127.0.0.1:8765/", allow_local=True),
)
ok(
    "bridge localhost (allow_local)",
    expect_pass("http://localhost:8765/message?open_URL=x", allow_local=True),
)
ok(
    "bridge БЕЗ allow_local блокируется",
    expect_block("http://127.0.0.1:8765/"),
)

# --- Редиректы через кэш DNS ------------------------------------------------
def test_cache():
    clear_cache()
    expect_block("http://127.0.0.1/")()
    expect_block("http://127.0.0.1/")()  # из кэша — тоже блок
    clear_cache()


ok("dns-кэш не ломает блок", test_cache)


# --- DNS-ошибка отделена от SSRF-блокировки ---------------------------------
def test_dns_error_is_blocked_subclass():
    from vi_ssrf import SsrfDnsError

    assert issubclass(SsrfDnsError, SsrfBlocked), (
        "SsrfDnsError должен наследоваться от SsrfBlocked"
    )


ok("SsrfDnsError — подкласс SsrfBlocked (generic except работают)",
   test_dns_error_is_blocked_subclass)


def test_dns_error_for_missing_domain():
    from vi_ssrf import SsrfDnsError

    clear_cache()
    try:
        guard_url("http://no-such-host-xyz12345.invalid/")
    except SsrfDnsError:
        return
    except SsrfBlocked:
        raise AssertionError("неожиданно: классический SSRF-блок вместо DNS-ошибки")
    raise AssertionError("несуществующий домен должен блокироваться (fail-closed)")


ok("несуществующий домен -> SsrfDnsError (не SSRF-диалог)",
   test_dns_error_for_missing_domain)

print()
if FAILS:
    print("ПРОВАЛЕНО: %d -> %s" % (len(FAILS), ", ".join(FAILS)))
    sys.exit(1)
print("Все тесты пройдены.")
