# -*- coding: utf-8 -*-
"""Регрессионные тесты: break/continue, throw/try/catch/finally, switch, for-in, do-while."""
import viengine_js as m
from viengine_js_else import JavaScriptError, UNDEFINED

eng = m.JavaScriptEngine()
failed = []


def t(label, src, want):
	try:
		got = eng.execute(src)
	except Exception as ex:
		got = f"ERR:{type(ex).__name__}:{ex}"
	ok = got == want
	print(("OK  " if ok else "FAIL"), label, "->", repr(got), ("" if ok else f"(want {want!r})"))
	if not ok:
		failed.append(label)


def t_err(label, src, fragment):
	try:
		got = eng.execute(src)
		print("FAIL", label, "-> no error, got", repr(got))
		failed.append(label)
	except JavaScriptError as ex:
		ok = fragment in str(ex)
		print(("OK  " if ok else "FAIL"), label, "-> JavaScriptError:", str(ex)[:70])
		if not ok:
			failed.append(label)
	except Exception as ex:
		print("FAIL", label, "-> wrong exception", type(ex).__name__, str(ex)[:60])
		failed.append(label)


# --- break / continue -------------------------------------------------------
t("while+break", "var i=0; while(true){ i++; if(i>3) break; } i", 4.0)
t("for+continue", "var s=0; for(var i=0;i<5;i++){ if(i%2==0) continue; s+=i; } s", 4.0)
t("do+continue", "var i=0; do { i++; if(i==2) continue; } while(i<3); i", 3.0)
t("do+break", "var i=0; do { i++; if(i==2) break; } while(true); i", 2.0)
t("for+break", "var s=0; for(var i=0;i<10;i++){ if(i==4) break; s+=i; } s", 6.0)
t("nested loops", "var n=0; for(var i=0;i<3;i++){ for(var j=0;j<3;j++){ if(j==1) break; n++ } } n", 3.0)
t("continue hits update", "var s=''; for(var i=0;i<4;i++){ if(i==1) continue; s=s+i } s", "023")
t_err("break outside loop", "break", "Illegal break")
t_err("continue outside loop", "continue", "Illegal continue")
t_err("break in fn in loop", "while(true){ (function(){ break; })() }", "Illegal break")
t_err("labeled break", "a: while(true){ break a }", "Unexpected token ':'")
t_err("break with label token", "while(true){ break a }", "Labeled break")
t_err("continue in fn", "function f(){ continue } f()", "Illegal continue")

# --- switch -----------------------------------------------------------------
t("switch match+break", "var r=0; switch(2){ case 1: r=1; break; case 2: r=2; break; default: r=3 } r", 2.0)
t("switch fallthrough", "var r=''; switch(1){ case 1: r=r+'a'; case 2: r=r+'b'; break; case 3: r=r+'c' } r", "ab")
t("switch default", "var r=0; switch(9){ case 1: r=1; break; default: r=7 } r", 7.0)
t("switch no match no default", "var r=0; switch(5){ case 1: r=1 } r", 0.0)
t("switch break in if", "var r=0; switch(1){ case 1: if(true){ break } r=99 } r", 0.0)
t("continue through switch", "var n=0; for(var i=0;i<3;i++){ switch(i){ case 0: continue } n++ } n", 2.0)
t("switch string", "var r=''; switch('b'){ case 'a': r='A'; break; case 'b': r='B' } r", "B")

# --- throw / try / catch / finally -----------------------------------------
t("throw+catch", "try { throw 42 } catch(e) { e }", 42.0)
t("throw string", "try { throw 'x' } catch(e) { e + 'y' }", "xy")
t("try+finally only", "var r=''; try { r+='t' } finally { r+='f' } r", "tf")
t("catch+finally", "var r=''; try { throw 1 } catch(e){ r+='c' } finally { r+='f' } r", "cf")
t("finally on return", "var r=''; function f(){ try { return 1 } finally { r+='f' } } var v=f(); v+r", "1f")
t("return through try", "function f(){ try { return 1 } catch(e){ } } f()", 1.0)
t("catch catches JS error", "try { nosuchvar } catch(e) { 'caught' }", "caught")
t("throw in catch", "try { try { throw 1 } catch(e){ throw 2 } } catch(e){ e }", 2.0)
t("catch without binding", "try { throw 1 } catch { 5 }", 5.0)
t("break through finally", "var i=0; while(true){ i++; try { if(i>2) break } finally { } } i", 3.0)
t("nested try", "try { try { throw 'deep' } finally { } } catch(e){ e+'!' }", "deep!")
t("catch var scoped", "var e='outer'; try { throw 'inner' } catch(e) { } e", "outer")
t("try body normal", "try { 1+1 } catch(e){ 0 }", 2.0)

# --- for...in ---------------------------------------------------------------
t("for-in object", "var o={a:1,b:2}; var k=''; for (var x in o) { k = k + x } k", "ab")
t("for-in array idx", "var a=[10,20]; var s=0; for (var i in a) { s = s + a[i] } s", 30.0)
t("for-in string", "var s=''; for (var c in 'abc') { s = s + c } s", "012")
t("for-in no var", "var o={x:1}; var k=''; for (k in o) { k = k } k", "x")
t("for-in break", "var k=''; for (var x in {a:1,b:2,c:3}) { if(x=='b') break; k=k+x } k", "a")
t("for-in empty", "var n=0; for (var x in {}) { n++ } n", 0.0)

# --- do...while -------------------------------------------------------------
t("do-while basic", "var i=0; do { i++ } while (i<5); i", 5.0)
t("do-while once", "var i=0; do { i++ } while (i<0); i", 1.0)

# --- строковые литералы не должны ломать парсер ------------------------------
t("str dot", "var p='a'; p + '.'", "a.")
t("str excl", "'!'", "!")
t("str dash", "'x' + '-'", "x-")
t("str paren", "'('", "(")
t("str keyword", "'var'", "var")
t("return semicolon str", "function f(){ return ';' } f()", ";")
t("member after str concat", "var s='a'; (s + '.') + 'b'", "a.b")

# --- throw uncaught ---------------------------------------------------------
t_err("uncaught throw", "throw 'boom'", "boom")

print()
if failed:
	print("FAILED:", len(failed), failed)
	raise SystemExit(1)
print("RESULT: ALL OK")
