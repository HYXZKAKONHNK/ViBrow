# -*- coding: utf-8 -*-
"""Скриншот отрендеренной vivweb-страницы для визуальной проверки."""
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import tkinter as tk

from PIL import ImageGrab

from viengine import SimpleBrowser, SimpleHTMLParser, parse_html

with open("_vivweb.html", encoding="utf-8") as fh:
    html = fh.read()

root = tk.Tk()
root.geometry("1000x800+0+0")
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

parser = SimpleHTMLParser()
parser.feed(html)
parser.dom_document = parse_html(html, "https://vivweb.vercel.app/")
b.render_generic_page(b._renderer_parser(parser))
root.update()
time.sleep(0.4)
root.update()

cw = canvas.winfo_width()
maxx = 0
for item in canvas.find_all():
    if canvas.type(item) == "text":
        bb = canvas.bbox(item)
        if bb and bb[2] > maxx:
            maxx = bb[2]
            worst = (canvas.itemcget(item, "text")[:40], bb)
print("canvas:", cw, "widest text:", worst)

x, y = root.winfo_rootx(), root.winfo_rooty()
w, h = root.winfo_width(), root.winfo_height()
img = ImageGrab.grab(bbox=(x, y, x + w, y + h))
img.save("_vivweb_render.png")
print("saved _vivweb_render.png", img.size)
root.destroy()
