# -*- coding: utf-8 -*-
"""Регрессионные тесты ES2016-хвоста: regex-литералы, Object/Array, методы строк/массивов."""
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


# --- Regex-литералы: лексер и разбор ----------------------------------------
t("regex test true", '/a+/.test("aaa")', True)
t("regex test false", '/a+/.test("bbb")', False)
t("regex flags i", '/HELLO/.test("hello")', False)
t("regex flags i+literal", '/hello/i.test("HeLLo")', True)
t("regex в return", 'function f(s){ return /\\d/.test(s); } f("a1")', True)
t("regex как аргумент", '"x1y2".split(/\\d/)', ["x", "y", ""])
t("regex после присваивания", 'var r = /ab/; r.test("cab")', True)
t("regex после оператора", '"a-b".split(/-/)', ["a", "b"])
t("regex после return (метод)", 'function g(){ return /z/.test("az"); } g()', True)
t("regex после typeof", 'typeof /x/', "object")
t("regex после case", 'switch("a1"){ case /\\d/.test("a1") ? "y" : "n": } "ok"', "ok")
t("regex с классом символов", '/[a-c]/.test("d")', False)
t("regex экранированный слэш", '/a\\/b/.test("a/b")', True)
t("regex флаг g в literals", '/a/g.flags', "g")
t("regex source", '/ab+c/.source', "ab+c")

# деление — не regex
t("деление чисел", "10 / 2 / 5", 1)
t("деление после скобки", "(8) / (4)", 2)
t("деление после ]", "[8][0] / 4", 2)
t("деление после ++-какого", "var i = 8; i++ / 4", 2)

# exec / match
t("exec группы", 'var m = /(\\d+)-(\\d+)/.exec("abc 12-34"); m[0]', "12-34")
t("exec группы 2", 'var m = /(\\d+)-(\\d+)/.exec("abc 12-34"); m[1]', "12")
t("exec index", 'var m = /b/.exec("abc"); m.index', 1)
t("exec input", 'var m = /b/.exec("abc"); m.input', "abc")
t("exec no match", '/z/.exec("abc")', None)
t("match без g", '"a1b2".match(/\\d/)', ["1"])
t("match с g", '"a1b2".match(/\\d/g)', ["1", "2"])
t("match с g без совпадений", '"abc".match(/\\d/g)', None)
t("match строка-паттерн", '"abc".match("b")', ["b"])
t("search", '"abc".search(/b/)', 1)
t("search нет", '"abc".search(/z/)', -1)
t("regex lastIndex (g)", 'var r = /a/g; r.test("aa"); r.test("aa")', True)

# replace
t("replace строка (первое)", '"banana".replace("an", "AN")', "bANana")
t("replace regex", '"banana".replace(/an/, "AN")', "bANana")
t("replace regex g", '"banana".replace(/an/g, "AN")', "bANANa")
t("replace $1", '"2026-12-06".replace(/(\\d+)-(\\d+)-(\\d+)/, "$3/$2/$1")', "06/12/2026")
t("replace $&", '"abc".replace("b", "[$&]")', "a[b]c")
t("replace $$", '"abc".replace("b", "$$")', "a$c")
t("replace функция", '"a1b2".replace(/\\d/g, function(d){ return "#" + d; })', "a#1b#2")
t("replace функция offset", '"abc".replace("b", function(m, off, s){ return off + ":" + s; })', "a1:abcc")

# --- Методы строк -----------------------------------------------------------
t("toUpperCase", '"abc".toUpperCase()', "ABC")
t("toLowerCase", '"ABC".toLowerCase()', "abc")
t("trim", '"  x  ".trim()', "x")
t("trimStart", '"  x  ".trimStart()', "x  ")
t("trimEnd", '"  x  ".trimEnd()', "  x")
t("charAt", '"abc".charAt(1)', "b")
t("charAt вне диапазона", '"abc".charAt(9)', "")
t("charCodeAt", '"A".charCodeAt(0)', 65)
t("indexOf", '"abcabc".indexOf("b")', 1)
t("indexOf со сдвигом", '"abcabc".indexOf("b", 2)', 4)
t("lastIndexOf", '"abcabc".lastIndexOf("b")', 4)
t("includes", '"abcdef".includes("cd")', True)
t("includes со сдвигом", '"abcdef".includes("cd", 3)', False)
t("startsWith", '"abcdef".startsWith("abc")', True)
t("endsWith", '"abcdef".endsWith("def")', True)
t("slice отрицательный", '"abcdef".slice(-3)', "def")
t("slice диапазон", '"abcdef".slice(1, 3)', "bc")
t("slice за границей", '"abc".slice(0, 99)', "abc")
t("substring", '"abcdef".substring(2, 4)', "cd")
t("substring меняет местами", '"abcdef".substring(4, 2)', "cd")
t("split без аргумента", '"abc".split()', ["abc"])
t("split limit", '"a,b,c".split(",", 2)', ["a", "b"])
t("split limit 0", '"a,b".split(",", 0)', [])
t("concat строк", '"a".concat("b", "c")', "abc")
t("repeat", '"ab".repeat(3)', "ababab")
t("padStart нет — не ломается", '"7".length', 1)

# --- Методы массивов --------------------------------------------------------
t("map", "[1,2,3].map(function(x){return x*2})", [2.0, 4.0, 6.0])
t("map с индексом", "[10,20].map(function(x,i){return i})", [0, 1])
t("filter", "[1,2,3,4].filter(function(x){return x%2==0})", [2.0, 4.0])
t("forEach + замыкание", "var s=0; [1,2,3].forEach(function(x){s+=x}); s", 6)
t("reduce", "[1,2,3].reduce(function(a,b){return a+b})", 6)
t("reduce с начальным", "[1,2,3].reduce(function(a,b){return a+b}, 10)", 16)
t("reduceRight", "[1,2,3].reduceRight(function(a,b){return a+b})", 6)
t("find", "[1,2,3].find(function(x){return x>1})", 2.0)
t("find нет", "[1].find(function(x){return x>5})", UNDEFINED)
t("findIndex", "[1,2,3].findIndex(function(x){return x>1})", 1)
t("some true", "[1,2].some(function(x){return x==2})", True)
t("every true", "[1,2].every(function(x){return x>0})", True)
t("every false", "[1,2].every(function(x){return x>1})", False)
t("slice массива", "[1,2,3,4].slice(1,3)", [2.0, 3.0])
t("slice отрицательный", "[1,2,3].slice(-2)", [2.0, 3.0])
t("indexOf в массиве", "[10,20,30].indexOf(20)", 1)
t("indexOf нет", "[10].indexOf(99)", -1)
t("includes ES2016", "[10,20].includes(20)", True)
t("includes нет", "[10,20].includes(99)", False)
t("includes со сдвигом", "[10,20,30].includes(30, 2)", True)
t("join", "[1,2,3].join('-')", "1-2-3")
t("join по умолчанию", "[1,2,3].join()", "1,2,3")
t("join null/undefined → пусто", "[1,null,2].join(',')", "1,,2")
t("concat массивов", "[1].concat([2,3], 4)", [1.0, 2.0, 3.0, 4])
t("reverse", "[1,2,3].reverse()", [3.0, 2.0, 1.0])
t("sort по строкам", "[10,9,1].sort()", [1, 10, 9])
t("sort с компаратором", "[10,9,1].sort(function(a,b){return a-b})", [1.0, 9.0, 10.0])
t("push", "var a=[1]; a.push(2,3); a", [1.0, 2.0, 3.0])
t("push длину", "var a=[1]; a.push(2)", 2)
t("pop", "var a=[1,2]; a.pop()", 2)
t("pop пустого", "var a=[]; a.pop()", UNDEFINED)
t("shift", "var a=[1,2]; a.shift()", 1)
t("unshift", "var a=[2]; a.unshift(1); a", [1.0, 2.0])
t("splice удаление", "var a=[1,2,3]; a.splice(1,1); a", [1.0, 3.0])
t("splice вставка", "var a=[1,4]; a.splice(1,0,2,3); a", [1.0, 2.0, 3.0, 4.0])
t("splice возвращает удалённое", "var a=[1,2,3]; a.splice(1,1)", [2.0])
t("length массива", "[1,2,3].length", 3)
t("индекс массива", "[7,8][1]", 8.0)

# --- Object / Array ---------------------------------------------------------
t("Object.keys", 'Object.keys({a:1,b:2})', ["a", "b"])
t("Object.values", 'Object.values({a:1,b:2})', [1, 2])
t("Object.entries", 'Object.entries({a:1})', [["a", 1]])
t("Object.assign", 'var o=Object.assign({a:1},{b:2}); o.b', 2)
t("Object.assign не ломает цель", 'Object.assign({a:1},{b:2}).a', 1)
t("Object.freeze", 'Object.freeze({a:1}).a', 1)
t("Array.isArray true", "Array.isArray([1])", True)
t("Array.isArray false", 'Array.isArray("ab")', False)
t("Array.of", "Array.of(1,2,3)", [1, 2, 3])
t("Array.from массив", "Array.from([1,2])", [1, 2])
t("Array.from строку", 'Array.from("ab")', ["a", "b"])
t("Array.from с маппером", "Array.from([1,2], function(x){return x*10})", [10.0, 20.0])
t("new Array(n)", "new Array(3)", [UNDEFINED, UNDEFINED, UNDEFINED])
t("new Array() пустой", "new Array()", [])
t("Array() без new", "Array(2)", [UNDEFINED, UNDEFINED])

# --- typeof / вызовы --------------------------------------------------------
t("typeof regex", "typeof /x/", "object")
t("typeof массива", "typeof []", "object")
t("JSON не сломан", 'JSON.parse("[1,2]").length', 2)

# --- ошибки -----------------------------------------------------------------
t_err("reduce пустого без начального", "[].reduce(function(a,b){return a})", "Reduce of empty array")
t_err("вызов не-функции", '"abc".map(1)', "not callable")

print()
print("RESULT:", "ALL OK" if not failed else f"{len(failed)} FAILED: {failed}")
