# -*- coding: utf-8 -*-
"""Диагностика рендера vivweb.vercel.app.

1. Плоский список элементов: display:none (модалка, Выйти, title,
   «Виви думает») должен исчезнуть.
2. Рендер: координаты links, наложения кликабельных прямоугольников
   (надо: «Новый чат» больше не пересекается с футером).
"""
import sys
import tkinter as tk

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import requests

from viengine import SimpleBrowser, SimpleHTMLParser, parse_html

URL = "https://vivweb.vercel.app/"

resp = requests.get(URL, timeout=25, headers={"User-Agent": "Mozilla/5.0"})
resp.raise_for_status()
html = resp.text

# --- 1. Плоский список -----------------------------------------------------
parser = SimpleHTMLParser()
parser.feed(html)
print("=== ELEMENTS (%d) ===" % len(parser.elements))
for i, el in enumerate(parser.elements):
    print("%3d %-10s fl=%d  %s" % (
        i, el.get("tag"), 1 if el.get("inline_flow") else 0,
        (el.get("text") or el.get("placeholder") or "")[:60].replace("\n", " ")))

banned = ["Вход / Регистрация", "Имя пользователя", "Пароль", "Войти",
          "Зарегистрироваться", "Выйти", "Виви думает", "Виви - ИИ"]
texts = [(el.get("text") or "") + "|" + (el.get("placeholder") or "")
         for el in parser.elements]
leaks = [b for b in banned if any(b in t for t in texts)]
print("HIDDEN LEAKS:", leaks if leaks else "none (OK)")

# --- 2. Рендер -------------------------------------------------------------
root = tk.Tk()
root.geometry("1000x800")
canvas = tk.Canvas(root, width=980, height=760, bg="white")
canvas.pack(fill="both", expand=True)
root.update()

b = object.__new__(SimpleBrowser)
b.root = root
b.canvas = canvas
b.links = []
b.image_refs = []
b.form_fields = []
b.page_widgets = []
b.active_gifs = []
b.page_forms = {}
b.page_document = None
b.page_external_style_text = ""
b.page_menu_container_ids = set()

parser.dom_document = parse_html(html, URL)
rendered = b._renderer_parser(parser)
b.render_generic_page(rendered)

print("=== LINKS (%d) ===" % len(b.links))
for l in b.links:
    print("  %-8s %-26s x1=%6.1f y1=%6.1f x2=%6.1f y2=%6.1f" % (
        l.get("tag"), (l.get("text") or "")[:26],
        l["x1"], l["y1"], l["x2"], l["y2"]))


def inter(a, c):
    return not (a["x2"] <= c["x1"] or c["x2"] <= a["x1"]
                or a["y2"] <= c["y1"] or c["y2"] <= a["y1"])


overlaps = []
for i in range(len(b.links)):
    for j in range(i + 1, len(b.links)):
        if inter(b.links[i], b.links[j]):
            overlaps.append((b.links[i]["text"][:20], b.links[j]["text"][:20]))
print("LINK OVERLAPS:", overlaps if overlaps else "none (OK)")

# Ключевая проверка: «Новый чат» не должен пересекать кнопки футера
nc = [l for l in b.links if "Новый чат" in (l.get("text") or "")]
footer = [l for l in b.links if (l.get("text") or "") in
          ("Тех. поддержка", "Экспорт чата", "Переименовать", "Очистить")]
nc_hit = any(inter(nc[0], f) for f in footer) if nc else None
print("new-chat vs footer overlap:", nc_hit)

# Прямоугольники во всю ширину (кроме фоновых) — контроль «стопки»
cw = canvas.winfo_width()
offenders = []
for item in canvas.find_all():
    if canvas.type(item) != "rectangle":
        continue
    x1, y1, x2, y2 = canvas.coords(item)
    if 17 <= x1 <= 19 and x2 >= cw - 19:
        offenders.append((x1, y1, x2, y2))
print("FULL-WIDTH TEXT BOXES:", len(offenders))

# Позиции виджетов (поля ввода) и текстовых блоков по столбцам
print("=== WIDGETS ===")
for w in b.page_widgets:
    print("  widget x=%s y=%s" % (canvas.coords(canvas.find_withwindow(w))
                                  if False else "?", "?"))
wins = []
for item in canvas.find_all():
    if canvas.type(item) == "window":
        wins.append(canvas.coords(item))
print("window coords:", wins)

# Пересечение виджетов со списком ссылок (кнопки сайдбара)
widget_hits = []
for item in canvas.find_all():
    if canvas.type(item) != "window":
        continue
    wx, wy = canvas.coords(item)
    try:
        wname = canvas.itemcget(item, "window")
        wh = int(canvas.nametowidget(wname).winfo_height())
        ww = int(canvas.nametowidget(wname).winfo_width())
    except Exception:
        ww, wh = 300, 30
    for l in b.links:
        if not (wx + ww <= l["x1"] or l["x2"] <= wx
                or wy + wh <= l["y1"] or l["y2"] <= wy):
            widget_hits.append(((wx, wy, ww, wh), l["text"][:20]))
print("WIDGET vs LINK OVERLAPS:", widget_hits if widget_hits else "none (OK)")

root.destroy()

ok = (not leaks) and (not overlaps) and nc_hit is False and not widget_hits
print()
print("RESULT:", "ALL OK" if ok else "PROBLEMS FOUND")
raise SystemExit(0 if ok else 1)
