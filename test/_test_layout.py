# -*- coding: utf-8 -*-
"""Тесты раскладки render_generic_page: нормальные координаты.

Раньше каждый текстовый элемент получал прямоугольник во всю ширину
канвы («стопка»), ширины кнопок/ссылок считались как len(text)*7,
текст обрезался на 80 символах без переноса. Проверяем:
1. полос во всю ширину под текстом нет;
2. длинный абзац переносится в несколько строк, h1 крупнее абзаца;
3. координаты кнопок валидны, не пересекаются, ширина по реальному замеру;
4. абзац не залезает на следующую кнопку;
5. inline_flow-меню раскладывается в одну строку;
6. _measure_text_width делает реальный замер, а не аппроксимацию.
"""
import tkinter as tk

from viengine import SimpleBrowser, SimpleHTMLParser

failed = []


def check(label, cond, detail=""):
    print(("OK   " if cond else "FAIL ") + label + ("" if cond else "  -> " + str(detail)))
    if not cond:
        failed.append(label)


root = tk.Tk()
root.geometry("820x640")
canvas = tk.Canvas(root, width=800, height=600, bg="white")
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

cw = canvas.winfo_width()
check("канвас получил реальную ширину", cw > 100, cw)

long_text = ("Слово набора для проверки переноса строки. " * 12).strip()

parser = SimpleHTMLParser()
parser.feed(
    "<html><body>"
    "<h1>Заголовок страницы</h1>"
    "<p>" + long_text + "</p>"
    '<button id="b1">Ок</button>'
    "<p>Абзац второй, короткий.</p>"
    '<button id="b2">Отмена</button>'
    "</body></html>"
)
b.render_generic_page(parser)

# --- 1. Полосы во всю ширину ---------------------------------------------
offenders = []
for item in canvas.find_all():
    if canvas.type(item) != "rectangle":
        continue
    x1, y1, x2, y2 = canvas.coords(item)
    if 17 <= x1 <= 19 and x2 >= cw - 19:
        offenders.append((x1, y1, x2, y2))
check("нет полос во всю ширину под текстом", not offenders, offenders)

# --- 2. Перенос и размер заголовка ---------------------------------------
para_item = None
h1_item = None
for item in canvas.find_all():
    if canvas.type(item) != "text":
        continue
    t = canvas.itemcget(item, "text")
    if t.startswith("Слово набора"):
        para_item = item
    elif t.startswith("Заголовок"):
        h1_item = item
check("длинный абзац найден на канвасе", para_item is not None)
if para_item:
    pb = canvas.bbox(para_item)
    check("абзац перенесён в несколько строк", pb and (pb[3] - pb[1]) > 40, pb)
if h1_item:
    hb = canvas.bbox(h1_item)
    check("h1 крупнее строки 11px", hb and (hb[3] - hb[1]) >= 24, hb)

# --- 3. Координаты кнопок -------------------------------------------------
check("две кнопки в links", len(b.links) == 2, len(b.links))
if len(b.links) == 2:
    l1, l2 = b.links
    check("кнопка 1: x2>x1 и y2>y1", l1["x2"] > l1["x1"] and l1["y2"] > l1["y1"], l1)
    check("кнопки не пересекаются по Y", l1["y2"] < l2["y1"], (l1["y2"], l2["y1"]))
    w1 = l1["x2"] - l1["x1"]
    check("ширина кнопки по реальному замеру", 100 <= w1 <= 240, w1)

# --- 4. Абзац не залезает на кнопку --------------------------------------
if para_item and b.links:
    pb = canvas.bbox(para_item)
    check("абзац не залезает на кнопку", pb[3] <= b.links[0]["y1"],
          (pb[3], b.links[0]["y1"]))

# --- 5. Горизонтальное меню (inline_flow) --------------------------------
parser2 = SimpleHTMLParser()
parser2.feed(
    '<html><body><a href="/1">Главная</a><a href="/2">Новости</a>'
    "<p>Под меню.</p></body></html>"
)
for el in parser2.elements:
    if el.get("tag") == "a":
        el["inline_flow"] = True
b.render_generic_page(parser2)
check("меню: две ссылки", len(b.links) == 2,
      [(l["text"], l["x1"], l["y1"]) for l in b.links])
if len(b.links) == 2:
    a1, a2 = b.links
    check("меню: обе ссылки на одной строке", a1["y1"] == a2["y1"],
          (a1["y1"], a2["y1"]))
    check("меню: вторая правее первой без наложения", a2["x1"] >= a1["x2"],
          (a1["x2"], a2["x1"]))

# --- 6. Реальный замер ширины --------------------------------------------
# Аппроксимация len*size*0.62 для "WWWWW"/"iiiii" дала бы одинаковые 34.1.
w_wide = b._measure_text_width("WWWWW", ("Arial", 11))
w_narrow = b._measure_text_width("iiiii", ("Arial", 11))
check("замер реальный: широкие буквы шире", w_wide > 45, w_wide)
check("замер реальный: узкие буквы уже", w_narrow < 30, w_narrow)
check("замер различает ширины глифов", w_wide > w_narrow * 1.5,
      (w_wide, w_narrow))
check("пустая строка -> 0", b._measure_text_width("", ("Arial", 11)) == 0)

# --- 7. Реальная страница vivweb: столбцы и display:none ------------------
# Фикстура — сохранённый HTML https://vivweb.vercel.app/ (_vivweb.html):
# <body display:flex> (сайдбар + контент), модалка display:none,
# #user-info/#hidden-file-input/.loading-indicator — none, <title> скрыт.
import os

fixture = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_vivweb.html")
if os.path.exists(fixture):
    from viengine import parse_html

    with open(fixture, encoding="utf-8") as fh:
        viv_html = fh.read()

    p3 = SimpleHTMLParser()
    p3.feed(viv_html)
    p3.dom_document = parse_html(viv_html, "https://vivweb.vercel.app/")
    rendered = b._renderer_parser(p3)
    b.render_generic_page(rendered)

    texts = [(el.get("text") or "") + "|" + (el.get("placeholder") or "")
             for el in rendered.elements]
    banned = ["Вход / Регистрация", "Выйти", "Виви думает", "Виви - ИИ",
              "Имя пользователя"]
    leaked = [x for x in banned if any(x in t for t in texts)]
    check("display:none: модалка/Выйти/title скрыты", not leaked, leaked)

    # Столбцы: сайдбар (col=2) отделён от контента (col=3)
    cols = {el.get("col") for el in rendered.elements}
    check("страница расколота на 2 столбца", len(cols) == 2, cols)

    sidebar = [l for l in b.links]
    check("кнопки сайдбара без взаимных наложений", not any(
        not (a["x2"] <= c["x1"] or c["x2"] <= a["x1"]
             or a["y2"] <= c["y1"] or c["y2"] <= a["y1"])
        for i, a in enumerate(sidebar) for c in sidebar[i + 1:]))

    # «Новый чат» выше строк футера (раньше налагались из-за flow_y)
    nc = [l for l in b.links if "Новый чат" in (l["text"] or "")]
    footer = [l for l in b.links if (l.get("text") or "") in
              ("Тех. поддержка", "Экспорт чата", "Переименовать", "Очистить")]
    check("«Новый чат» найден", bool(nc))
    check("футер не пересекает «Новый чат»", nc and footer and all(
        nc[0]["y2"] <= f["y1"] or nc[0]["y1"] >= f["y2"] for f in footer))

    # Основной столбец (виджеты) правее сайдбара — без наложения
    sidebar_right = max(l["x2"] for l in b.links) if b.links else 0
    main_windows = []
    for item in canvas.find_all():
        if canvas.type(item) == "window":
            wx, wy = canvas.coords(item)
            if wx > sidebar_right - 40:   # правее сайдбара = основной блок
                main_windows.append((wx, wy))
    check("виджеты контента в правом столбце", bool(main_windows), main_windows)
    for wx, wy in main_windows:
        hit = any(wx < l["x2"] and l["x1"] < wx + 40
                  and not (wy + 40 <= l["y1"] or l["y2"] <= wy)
                  for l in b.links)
        check("контент не залезает на сайдбар (%s,%s)" % (wx, wy), not hit)
else:
    check("фикстура _vivweb.html существует", False, fixture)

# --- 8. Санитайзер CSS: @import не съедает соседнее правило ---------------
from viengine_css import CSSEngine

css_probe = CSSEngine().sanitize_and_parse_css(
    "@import url('https://x.test/a.css?w=1;2;3');\n"
    "body { display: flex; gap: 1rem; }"
)
check("@import удалён, body-правило цело",
      "body" in css_probe and "display: flex" in css_probe, css_probe)

# --- 9. Градиент-лесенка и авто-контраст из CSS страницы ------------------
# Кнопка и поле ввода берут цвета из CSS самой страницы; тело —
# вертикальная лесенка ровно из 10 ступеней (border → background);
# текст, похожий на фон, перекрашивается в белый/тёмный.
from viengine import parse_html

grad_html = (
    "<html><head><style>"
    "button { background-color: #3b82f6; color: #3b82f6;"
    "         border: 2px solid #1d4ed8; border-radius: 8px; }"
    "input  { background-color: #ffffff; color: #f0f0f0;"
    "         border: 2px solid #666666; border-radius: 6px; }"
    "</style></head><body>"
    '<button id="save">Сохранить</button>'
    '<input id="name" type="text" value="Введите имя">'
    "</body></html>"
)
p4 = SimpleHTMLParser()
p4.feed(grad_html)
p4.dom_document = parse_html(grad_html, "https://grad.test/")
rendered4 = b._renderer_parser(p4)
b.render_generic_page(rendered4)


def ladder_fills(box):
    """Заливки прямоугольников, целиком лежащих в боксе (ступени лесенки)."""
    x1, y1, x2, y2 = box
    fills = set()
    for item in canvas.find_all():
        if canvas.type(item) != "rectangle":
            continue
        rx1, ry1, rx2, ry2 = canvas.coords(item)
        if rx1 >= x1 and ry1 >= y1 and rx2 <= x2 and ry2 <= y2:
            fill = canvas.itemcget(item, "fill")
            if fill:
                fills.add(fill)
    return fills


btn = next((l for l in b.links if (l.get("text") or "") == "Сохранить"), None)
check("кнопка с CSS найдена в links", btn is not None)
if btn:
    fills = ladder_fills((btn["x1"], btn["y1"], btn["x2"], btn["y2"]))
    check("кнопка: лесенка ровно 10 ступеней", len(fills) == 10,
          sorted(fills))
    check("кнопка: нижняя ступень = background из CSS",
          "#3b82f6" in fills, fills)
    check("кнопка: верхняя ступень = border из CSS",
          "#1d4ed8" in fills, fills)
    btn_texts = [i for i in canvas.find_all() if canvas.type(i) == "text"
                 and canvas.itemcget(i, "text") == "Сохранить"]
    check("кнопка: подпись найдена", bool(btn_texts))
    if btn_texts:
        tfill = canvas.itemcget(btn_texts[0], "fill")
        check("кнопка: текст авто-контрастен (белый на цветном)",
              tfill == "#ffffff", tfill)

# Поле ввода: рамка-лесенка на полотне + контраст внутри Entry
field_canvases = [w for w in b.page_widgets if isinstance(w, tk.Canvas)]
check("поле ввода: есть полотно с лесенкой", bool(field_canvases))
if field_canvases:
    fc = field_canvases[0]
    fc.update_idletasks()
    field_fills = {fc.itemcget(i, "fill") for i in fc.find_all()
                   if fc.type(i) == "rectangle" and fc.itemcget(i, "fill")}
    check("поле: лесенка ровно 10 ступеней", len(field_fills) == 10,
          sorted(field_fills))
    check("поле: нижняя ступень = background из CSS",
          "#ffffff" in field_fills, field_fills)
    check("поле: верхняя ступень = border из CSS",
          "#666666" in field_fills, field_fills)
    entries = [c for c in fc.winfo_children() if isinstance(c, tk.Entry)]
    check("поле: Entry найден", bool(entries))
    if entries:
        entry_fg = str(entries[0].cget("fg"))
        check("поле: текст авто-контрастен (тёмный на белом)",
              entry_fg in ("#111111", "#111"), entry_fg)

# Хелперы: форма лесенки и правило контраста
ladder = b._gradient_steps("#3b82f6", "#1d4ed8")
check("_gradient_steps: 10 ступеней", len(ladder) == 10, ladder)
check("_gradient_steps: первый шаг = border, последний = background",
      ladder[0] == "#1d4ed8" and ladder[-1] == "#3b82f6", ladder)
check("_ensure_contrast: чёрный на белом не трогаем",
      b._ensure_contrast("#000000", "#ffffff") == "#000000")
check("_ensure_contrast: белый на чёрном не трогаем",
      b._ensure_contrast("#ffffff", "#000000") == "#ffffff")
check("_ensure_contrast: похожий на тёмный → белый",
      b._ensure_contrast("#444444", "#333333") == "#ffffff")
check("_ensure_contrast: похожий на светлый → тёмный",
      b._ensure_contrast("#dddddd", "#eeeeee") == "#111111")

# --- 10. Фон страницы: linear-gradient → диагональная лесенка ---------------
# body с linear-gradient(...) раньше обрезался до "linear-gradient(135deg,"
# и уходил в белый fallback. Теперь: detect_background_gradient даёт все
# цвета стопов, рендер красит фон диагональной лесенкой ровно из 10 ступеней
# (первая = первый цвет CSS, последняя = последний).
from viengine import parse_html as _parse_html

grad_page = (
    "<html><head><style>"
    "body { background: linear-gradient(135deg, #1a1a2e, #16213e, #0f3460);"
    "       color: #e0e0e0; }"
    "</style></head><body><p>Привет</p></body></html>"
)
from viengine_css import CSSEngine as _CSSEngine
_eng = _CSSEngine()
_css = "body { background: linear-gradient(135deg, #1a1a2e, #16213e, #0f3460); }"
check("gradient: все 3 цвета стопов извлечены",
      _eng.extract_gradient_colors(
          "linear-gradient(135deg, #1a1a2e, #16213e, #0f3460)")
      == ["#1a1a2e", "#16213e", "#0f3460"])
check("gradient: детектор фона нашёл градиент",
      _eng.detect_background_gradient(_css) == ["#1a1a2e", "#16213e", "#0f3460"])
check("gradient: без градиента — пусто",
      _eng.detect_background_gradient("body { background: #fff; }") == [])
check("gradient: плоский фон — первый цвет, не белый",
      _eng.detect_background_from_css(_css, default_bg="white") == "#1a1a2e")
check("gradient: rgb() стопы не ломаются",
      _eng.extract_gradient_colors("linear-gradient(90deg, rgba(0,0,0,.5) 0%, #fff 100%)")
      == ["#000000", "#ffffff"])

p6 = SimpleHTMLParser()
p6.feed(grad_page)
p6.dom_document = _parse_html(grad_page, "https://grad.test/")
rendered6 = b._renderer_parser(p6)
b.render_generic_page(rendered6)

ladder_polys = [canvas.itemcget(i, "fill") for i in canvas.find_all()
                if canvas.type(i) == "polygon" and canvas.itemcget(i, "fill")]
check("gradient-фон: лесенка ровно 10 ступеней", len(ladder_polys) == 10,
      ladder_polys)
if ladder_polys:
    check("gradient-фон: первая ступень = первый цвет CSS",
          ladder_polys[0] == "#1a1a2e", ladder_polys[0])
    check("gradient-фон: последняя ступень = последний цвет CSS",
          ladder_polys[-1] == "#0f3460", ladder_polys[-1])
check("gradient-фон: без плоской белой заливки поверх",
      not any(canvas.type(i) == "rectangle"
              and canvas.itemcget(i, "fill") in ("#ffffff", "white")
              and canvas.coords(i)[2] - canvas.coords(i)[0] > 500
              for i in canvas.find_all()))
multi = b._multi_gradient_steps(["#1a1a2e", "#16213e", "#0f3460"], 10)
check("_multi_gradient_steps: 10 ступеней от первого до последнего цвета",
      len(multi) == 10 and multi[0] == "#1a1a2e" and multi[-1] == "#0f3460",
      multi)

root.destroy()

print()
if failed:
    print("FAILED:", len(failed), failed)
    raise SystemExit(1)
print("RESULT: ALL OK")
