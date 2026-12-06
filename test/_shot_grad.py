# -*- coding: utf-8 -*-
"""Скриншот страницы с CSS-градиентом: кнопка, поле ввода, тёмный текст."""
import sys, time
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import tkinter as tk
from PIL import ImageGrab

from viengine import SimpleBrowser, SimpleHTMLParser, parse_html

grad_html = """<html><head><style>
body { background-color: #0f172a; color: #e2e8f0; font-family: Arial; }
h2 { color: #e2e8f0; }
button { background-color: #3b82f6; color: #3b82f6;
         border: 2px solid #1d4ed8; border-radius: 8px; }
button.alt { background-color: #f59e0b; color: #f59e0b;
             border: 2px solid #b45309; border-radius: 8px; }
input { background-color: #ffffff; color: #f0f0f0;
        border: 2px solid #666666; border-radius: 6px; }
</style></head><body>
<h2>Градиент-лесенка из CSS</h2>
<button>Синяя кнопка</button>
<button class="alt">Янтарная кнопка</button>
<input type="text" value="Введите имя">
<p>Абзац на тёмной странице: раньше был бы чёрным, теперь белый.</p>
</body></html>"""

root = tk.Tk()
root.geometry("760x420+40+40")
canvas = tk.Canvas(root, width=740, height=400, bg="white")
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
parser.feed(grad_html)
parser.dom_document = parse_html(grad_html, "https://grad.test/")
b.render_generic_page(b._renderer_parser(parser))
root.update()
time.sleep(0.3)
root.update()

x, y = root.winfo_rootx(), root.winfo_rooty()
w, h = root.winfo_width(), root.winfo_height()
img = ImageGrab.grab(bbox=(x, y, x + w, y + h))
img.save("_grad_render.png")
print("saved _grad_render.png", img.size)
root.destroy()
