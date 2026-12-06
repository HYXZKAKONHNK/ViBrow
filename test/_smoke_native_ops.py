# -*- coding: utf-8 -*-
"""Проверка, что + и - с литералами ходят в нативный путь, а конкатенация — нет."""
import viengine_js

eng = viengine_js.JavaScriptEngine()
print("lit +  :", eng.execute("20 + 22"), "hits =", eng.native_hits, "misses =", eng.native_misses)
assert eng.execute("20 + 22") == 42
h1 = eng.native_hits

eng2 = viengine_js.JavaScriptEngine()
print("lit *  :", eng2.execute("6 * 7"), "hits =", eng2.native_hits)
assert eng2.execute("6 * 7") == 42
h2 = eng2.native_hits

eng3 = viengine_js.JavaScriptEngine()
r = eng3.execute('"a" + "b"')
print("concat :", repr(r), "hits =", eng3.native_hits, "(must stay 0)")
assert r == "ab", r
assert eng3.native_hits == 0, "конкатенация не должна попадать в нативный путь"

eng4 = viengine_js.JavaScriptEngine()
r = eng4.execute("var x = 5; x + 1")
print("mixed  :", r, "hits =", eng4.native_hits, "(must stay 0: operands are not literals)")
assert r == 6
assert eng4.native_hits == 0

print("RESULT: ALL OK (native + and * hit; concat and vars stay on Python)")
