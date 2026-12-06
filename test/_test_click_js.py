# -*- coding: utf-8 -*-
"""Тесты: клик по кнопке выполняет JS (заглушка messagebox убрана).

Проверяем:
1. EventTarget.dispatchEvent вызывает свойство onclick (el.onclick = fn).
2. _execute_page_scripts сохраняет движок страницы (даже без <script>).
3. Клик по кнопке с onclick="..." гонит код через наш JS-движок.
4. Кнопка без обработчика НЕ показывает messagebox (заглушка убрана).
5. event.preventDefault() в inline-onclick отменяет действие.
"""
import viengine
from viengine import SimpleBrowser, SimpleHTMLParser
from viengine_js_else import EventTarget, JSEvent

failed = []


def check(label, cond, detail=""):
	print(("OK  " if cond else "FAIL"), label, detail if not cond else "")
	if not cond:
		failed.append(label)


# --- 1. Свойство onclick вызывается при dispatch ----------------------------
calls = []
el = EventTarget()
el.onclick = lambda e: calls.append(e.type)
el.dispatchEvent(JSEvent("click", {"cancelable": True}))
check("dispatch вызывает el.onclick", calls == ["click"], calls)

EventTarget().dispatchEvent(JSEvent("click"))  # без обработчика — не падает
check("dispatch без обработчика не падает", True)

# --- 2. Движок страницы сохраняется -----------------------------------------
class _FakeRoot:
	def after(self, ms, callback):
		pass


class _FakeCanvas:
	def canvasy(self, y):
		return y

	def winfo_width(self):
		return 800

	def winfo_height(self):
		return 600


class _FakeBrowser:
	pass


fb = _FakeBrowser()
fb.session = None
fb.canvas = _FakeCanvas()
fb.root = _FakeRoot()
fb.render_generic_page = lambda parser: None
fb.js_engine = None
fb.js_globals = None
fb._execute_page_scripts = SimpleBrowser._execute_page_scripts.__get__(fb)
fb._run_inline_js = SimpleBrowser._run_inline_js.__get__(fb)

parser = SimpleHTMLParser()
parser.feed('<script>window.hits = 1</script><button id="b1">Go</button>')
fb._execute_page_scripts(parser, "https://example.com/")
check("движок сохранён после загрузки страницы", fb.js_engine is not None)
check("глобалы страницы сохранены", fb.js_globals is not None and fb.js_globals["window"].hits == 1,
      repr(getattr(fb.js_globals and fb.js_globals.get("window"), "hits", None)))

ran = fb._run_inline_js("window.hits = window.hits + 1", {"event": JSEvent("click")})
check("inline-JS выполнился на движке страницы", ran and fb.js_globals["window"].hits == 2,
      f"ran={ran} hits={getattr(fb.js_globals['window'], 'hits', None)}")
check("inline-JS без исходника -> False", fb._run_inline_js(None) is False)
check("inline-JS пустой -> False", fb._run_inline_js("   ") is False)
check("ошибка в inline-JS не роняет клик (True)", fb._run_inline_js("nosuch +") is True)

# --- Заглушка messagebox запрещена: падаем, если её вызовут ----------------
class _NoDialog:
	def __getattr__(self, name):
		def _fail(*args, **kwargs):
			raise AssertionError(f"messagebox.{name} всё ещё вызывается (заглушка осталась)")
		return _fail


viengine.messagebox = _NoDialog()


class _ClickEvent:
	def __init__(self, x, y):
		self.x = x
		self.y = y


def make_browser(html):
	"""Страница + фейковый браузер, готовый к on_canvas_click."""
	doc = viengine.parse_html(html, "https://example.com/")
	b = _FakeBrowser()
	b.canvas = _FakeCanvas()
	b.page_document = doc
	b.js_engine = fb.js_engine
	b.js_globals = fb.js_globals
	b.refreshed = []
	b._refresh_dom_page = lambda: b.refreshed.append(1)
	b._run_inline_js = SimpleBrowser._run_inline_js.__get__(b)
	return b


def click(browser, element_id, text="Btn"):
	browser.links = [{
		"x1": 0, "x2": 50, "y1": 0, "y2": 20,
		"text": text, "href": "", "tag": "button", "element_id": element_id,
	}]
	SimpleBrowser.on_canvas_click(browser, _ClickEvent(10, 10))


# --- 3. Клик по кнопке с inline-onclick выполняет JS -----------------------
b3 = make_browser('<button id="b3" onclick="window.hits = window.hits + 1">Go</button>')
hits_before = fb.js_globals["window"].hits
click(b3, "b3")
check("клик выполнил onclick через движок",
      fb.js_globals["window"].hits == hits_before + 1,
      f"hits={fb.js_globals['window'].hits} (was {hits_before})")
check("после inline-onclick DOM обновлён", b3.refreshed == [1], b3.refreshed)

# --- 4. Кнопка без обработчика: без messagebox, без падений -----------------
b4 = make_browser('<button id="b4">Plain</button>')
click(b4, "b4")
check("кнопка без обработчика: без messagebox и без падения", True)
check("кнопка без обработчика: refresh не вызывался", b4.refreshed == [], b4.refreshed)

# --- 5. el.onclick = fn (свойство) ------------------------------------------
b5 = make_browser('<button id="b5">Prop</button>')
prop_calls = []
b5.page_document.getElementById("b5").onclick = lambda e: prop_calls.append("prop")
click(b5, "b5")
check("el.onclick=fn вызван при клике", prop_calls == ["prop"], prop_calls)
check("свойство-обработчик: refresh вызван", b5.refreshed == [1], b5.refreshed)

# --- 6. event.preventDefault() в inline-onclick ----------------------------
b6 = make_browser('<button id="b6" onclick="event.preventDefault()">Stop</button>')
hits_before = fb.js_globals["window"].hits
click(b6, "b6")
check("preventDefault отработал (refresh, без further-веток)",
      b6.refreshed == [1] and fb.js_globals["window"].hits == hits_before,
      f"refreshed={b6.refreshed} hits={fb.js_globals['window'].hits}")

print()
if failed:
	print("FAILED:", len(failed), failed)
	raise SystemExit(1)
print("RESULT: ALL OK")
