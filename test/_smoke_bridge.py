# -*- coding: utf-8 -*-
"""Smoke-тест vijs_bridge после миграции Zig 0.17 (не входит в релиз)."""
import time

import vijs_bridge  # noqa: F401
import viengine_js  # noqa: F401

b = vijs_bridge.get_bridge()
print("native =", b.is_native)
print("ex     =", b._has_ex)
print("path   =", b.library_path)

cases = [
    ("5 + 3", 8.0),
    ("10 * 2 - 5", 15.0),
    ("(3 + 7) * 2", 20.0),
    ("2 ** 10", 1024.0),
    ("7 % 3", 1.0),
    ("-5 + 3", -2.0),
    ("100 / 5 + 10", 30.0),
    ("1e3 + 1", 1001.0),
    ("0.5 * 4", 2.0),
    ("6 * 7", 42.0),
]
failed = 0
for src, want in cases:
    got = b.eval_arithmetic(src)
    ok = got == want
    failed += 0 if ok else 1
    print(("OK " if ok else "FAIL ") + repr(src), "->", got, "(want", want, ")")

# Неподдерживаемое выражение -> None (fallback на Python-движок)
bad = b.eval_arithmetic("window.location")
print("unsupported ->", bad, "(want None)", "OK" if bad is None else "FAIL")
if bad is not None:
    failed += 1

print("info:", b.info())

# Нормализация: "1 2" и "12" должны давать РАЗНЫЕ ключи
k1 = vijs_bridge._normalize_expression("1 2")
k2 = vijs_bridge._normalize_expression("12")
print("keys:", repr(k1), repr(k2), "OK" if k1 != k2 else "FAIL(collision!)")
if k1 == k2:
    failed += 1

# Raw fast-path: повторный вызов без regex/FFI
t0 = time.perf_counter()
for _ in range(10000):
    b.eval_arithmetic("123 * 456 + 7")
t1 = time.perf_counter()
print("raw fast-path 10k: %.2f ms" % ((t1 - t0) * 1000))

# Python-движок: + и - теперь ходят в нативный путь
eng = viengine_js.JavaScriptEngine()
r = eng.execute("var a = 20; var b = 22; a + b")
print("engine a+b ->", r, "OK" if r == 42 else "FAIL")
if r != 42:
    failed += 1
print("native_hits =", eng.native_hits, "native_misses =", eng.native_misses)

print("RESULT:", "ALL OK" if failed == 0 else "%d FAILED" % failed)
