# -*- coding: utf-8 -*-
"""ViBrow Assist — режим ИИ: кнопка «Режим ИИ» и страница чата.

Кнопка рисуется движком поверх страниц поисковика visearch (worker
отдаёт plain text, исходника нет — править его негде), чат открывается
отдельной страницей в стиле Google AI Mode и ходит за ответом на API
бэкенда:

    POST https://lana-hylozoic-malena.ngrok-free.dev/chat
    {"user_prompt": "...", "chat_history": [{"role", "content"}]}
    <-- {"response": "...", "source": "..."}

Всё рисуется через browser.canvas (обычная Tk-канва или RecordingCanvas
ViGPU), поэтому одинаково работает в обоих режимах рендера: живой Entry
создаётся в Tk, а его rect попадает в form_fields — окно GL отдаёт клик
по полю через _hit_form_field/_focus_field, как у обычных полей страниц.
"""
import textwrap
from urllib.parse import urlsplit

import tkinter as tk

# Хост нашего поисковика: кнопка показывается только на его страницах.
ASSIST_HOST = "visearch.pfeh-qqq.workers.dev"
# API бэкенда user (публичный https — SSRF-guard пропускает без allow_local).
ASSIST_API_URL = "https://lana-hylozoic-malena.ngrok-free.dev/chat"
# Внутренняя схема кликов страницы чата: vibrow-assist:open/send/back.
ASSIST_SCHEME = "vibrow-assist:"
# Таймаут POST /chat: генерация на CPU ~7 с, запас на очередь/ Colab.
ASSIST_TIMEOUT = 120.0
# Плейсхолдер поля ввода: не должен улетать в API как «вопрос».
INPUT_PLACEHOLDER = "Спросите ViBrow Assist..."

_FONT = ("Arial", 11)
_FONT_BOLD = ("Arial", 11, "bold")
_TITLE_FONT = ("Arial", 16, "bold")
_LINE_H = 16          # высота строки текста сообщения
_MSG_GAP = 12         # зазор между сообщениями
_PAD = 20             # поля страницы


def host_of(url):
  """Хост URL в нижнем регистре (без порта) или ''."""
  try:
    parts = urlsplit(str(url or "").strip())
    return (parts.hostname or "").lower()
  except (ValueError, TypeError):
    return ""


def is_assist_host(url):
  """Страница нашего поисковика? На ней рисуется кнопка «Режим ИИ»."""
  return host_of(url) == ASSIST_HOST


def is_assist_href(href):
  """Клик по внутренней схеме режима ИИ (vibrow-assist:...)?"""
  return str(href or "").lower().startswith(ASSIST_SCHEME)


def build_payload(user_prompt, history):
  """Тело POST /chat: текущий вопрос + предыдущая история диалога.

  В chat_history уходят только role user/assistant с непустым текстом —
  служебные записи (ошибки) к API не попадают.
  """
  chat = []
  for message in history or []:
    if not isinstance(message, dict):
      continue
    role = str(message.get("role") or "").strip().lower()
    content = str(message.get("content") or "")
    if role in ("user", "assistant") and content:
      chat.append({"role": role, "content": content})
  return {"user_prompt": str(user_prompt or ""), "chat_history": chat}


def parse_reply(data):
  """Ответ сервера -> текст. Пустой/чужой формат -> понятная ошибка."""
  if isinstance(data, dict):
    text = data.get("response")
    if text is None:
      text = data.get("answer")
    if text is None:
      text = data.get("reply")
    text = str(text or "").strip()
    if text:
      return text
  elif isinstance(data, str) and data.strip():
    return data.strip()
  raise ValueError("Сервер ИИ вернул ответ без текста")


def send_chat(session_factory, user_prompt, history, timeout=ASSIST_TIMEOUT):
  """Один POST /chat. session_factory — фабрика guarded-сессии.

  Вызывается из фонового потока, поэтому сессия создаётся здесь свежая:
  requests.Session не потокобезопасен, а главный тем временем может
  грузить страницу.
  """
  session = session_factory()
  response = session.post(
      ASSIST_API_URL,
      json=build_payload(user_prompt, history),
      timeout=timeout,
  )
  response.raise_for_status()
  return parse_reply(response.json())


def current_url(browser):
  """Адрес из строки браузера; недоступен (тесты-заглушки) -> ''."""
  try:
    return str(browser.url_entry.get() or "")
  except Exception:
    return ""


def maybe_draw_toggle(browser):
  """Кнопка «Режим ИИ» сверху страницы поисковика. Иначе — ничего."""
  if not is_assist_host(current_url(browser)):
    return 0
  return draw_toggle_button(browser)


def draw_toggle_button(browser):
  """Кнопка «Режим ИИ» в правом верхнем углу + ссылка vibrow-assist:open."""
  canvas = browser.canvas
  try:
    width = int(canvas.winfo_width() or 800)
  except (tk.TclError, TypeError, ValueError):
    width = 800
  width = max(width, 320)

  label = "Режим ИИ"
  try:
    text_w = int(browser._measure_text_width(label, _FONT_BOLD))
  except Exception:
    text_w = len(label) * 8
  button_w = text_w + 34
  button_h = 30
  x2 = width - _PAD
  x1 = x2 - button_w
  y1 = 14
  y2 = y1 + button_h

  # Градиент-лесенка из 10 ступеней, как у всех акцентных кнопок.
  steps = browser._gradient_steps("#2d5be3", "#4f83ff", 10)
  browser._draw_rounded_button(
      x1, y1, x2, y2,
      bg_color="#2d5be3", text_color="#ffffff", border_color="#2448b8",
      radius=button_h // 2, text=label, font=_FONT_BOLD, bg_steps=steps,
  )
  # Ссылка первой в списке: кнопка нарисована поверх страницы, её клик
  # должен выигрывать у любых совпавших ссылок под ней.
  browser.links.insert(0, _link(x1, y1, x2, y2, label, ASSIST_SCHEME + "open"))
  return 1


def _link(x1, y1, x2, y2, text, href):
  """Запись ссылки в том же формате, что раскладка render_generic_page."""
  return {
      "x1": x1, "y1": y1, "x2": x2, "y2": y2,
      "text": text,
      "col": None,
      "href": href,
      "action_url": href,
      "method": "get",
      "tag": "a",
      "element_id": "",
      "form_id": None,
      "submit": False,
      "name": "",
      "value": "",
  }


# --------------------------------------------------------------------------
# Страница чата (стиль Google AI Mode): шапка с градиент-лесенкой,
# история сообщений карточками, поле ввода + кнопка «Отправить».
# --------------------------------------------------------------------------

def _draw_header(browser, width):
  """Шапка «ViBrow Assist» + кнопка «К поиску». Возвращает y контента."""
  canvas = browser.canvas
  header_h = 56
  # Вертикальная градиент-лесенка из 10 ступеней (как у фона страниц).
  steps = browser._gradient_steps("#1a3fd6", "#5b8cff", 10)
  band = header_h / float(len(steps))
  for index, color in enumerate(steps):
    canvas.create_rectangle(
        0, index * band, width, (index + 1) * band,
        fill=color, outline="")
  canvas.create_text(
      _PAD, header_h / 2.0, text="ViBrow Assist", anchor="w",
      fill="#ffffff", font=_TITLE_FONT)

  # «К поиску» — назад на страницу поисковика (vibrow-assist:back).
  label = "К поиску"
  try:
    text_w = int(browser._measure_text_width(label, _FONT_BOLD))
  except Exception:
    text_w = len(label) * 8
  button_w = text_w + 30
  x2 = width - _PAD
  x1 = x2 - button_w
  browser._draw_rounded_button(
      x1, 13, x2, 43,
      bg_color="#ffffff", text_color="#1a3fd6", border_color="#c9d6ff",
      radius=15, text=label, font=_FONT_BOLD,
  )
  browser.links.insert(0, _link(x1, 13, x2, 43, label, ASSIST_SCHEME + "back"))
  return header_h + _MSG_GAP


def _wrap_lines(browser, text, max_width):
  """Перенос текста под ширину карточки; сверхдлинные слова рвём."""
  text = str(text or "")
  if not text:
    return [""]
  lines = []
  for paragraph in text.splitlines() or [""]:
    words = []
    for word in paragraph.split():
      while len(word) > 60:  # URL/слово без пробелов не должно лезть вбок
        words.append(word[:60])
        word = word[60:]
      words.append(word)
    lines.extend(
        browser._wrap_text_to_width(" ".join(words), _FONT, max_width))
  return lines or [""]


def _message_style(role):
  """(фон, граница, текст) по роли сообщения."""
  if role == "user":
    return "#d3e3fd", "#a8c7fa", "#0b2f7a"
  if role == "error":
    return "#fdecea", "#f2b8b5", "#a50e0e"
  return "#ffffff", "#e3e8ee", "#1f1f1f"


def _draw_history(browser, width, history, pending):
  """Карточки сообщений. Возвращает y после последней."""
  canvas = browser.canvas
  y = _PAD + 20
  messages = list(history or [])
  if not messages and not pending:
    # Приветствие, как в Google AI Mode до первого вопроса.
    browser._draw_block(
        _PAD, y, width - _PAD, y + 76,
        bg_color="#ffffff", border_color="#e3e8ee", radius=12)
    canvas.create_text(
        _PAD + 16, y + 24, text="Чем могу помочь?", anchor="w",
        fill="#1f1f1f", font=("Arial", 13, "bold"))
    canvas.create_text(
        _PAD + 16, y + 50,
        text="Спросите что угодно — ответит ViBrow Assist.",
        anchor="w", fill="#5f6368", font=_FONT)
    return y + 76 + _MSG_GAP

  if pending:
    messages = messages + [{"role": "pending", "content": "Думаю над ответом"}]

  for message in messages:
    if not isinstance(message, dict):
      continue
    role = str(message.get("role") or "assistant")
    fill, border, text_color = _message_style(role)
    is_user = role == "user"
    max_text_w = int((width - 2 * _PAD) * (0.72 if is_user else 1.0)) - 24
    lines = _wrap_lines(browser, message.get("content"), max(max_text_w, 40))
    longest = max(
        (int(browser._measure_text_width(line, _FONT)) for line in lines),
        default=0,
    )
    block_w = min(longest + 24, width - 2 * _PAD)
    block_h = len(lines) * _LINE_H + 20
    if is_user:
      x2 = width - _PAD
      x1 = max(_PAD, x2 - block_w)
    else:
      x1 = _PAD
      x2 = x1 + block_w
    browser._draw_block(
        x1, y, x2, y + block_h,
        bg_color=fill, border_color=border, radius=12)
    text_x = x1 + 12
    for index, line in enumerate(lines):
      canvas.create_text(
          text_x, y + 10 + index * _LINE_H, text=line, anchor="nw",
          fill=text_color, font=_FONT)
    y += block_h + _MSG_GAP
  return y


def _draw_input(browser, width, y):
  """Поле ввода (живой Entry + rect для GL) и кнопка «Отправить»."""
  canvas = browser.canvas
  placeholder = INPUT_PLACEHOLDER
  field_h = 36
  x1 = _PAD
  x2 = width - 140
  y1 = y + 4
  y2 = y1 + field_h

  # Рамка+плейсхолдер в сцену (окно GL не умеет create_window, поэтому
  # без них поля вовсе не существовало бы в OpenGL-режиме).
  browser._draw_block(
      x1, y1, x2, y2, bg_color="#ffffff", border_color="#c9d1db", radius=10)
  canvas.create_text(
      x1 + 12, (y1 + y2) / 2.0, text=placeholder, anchor="w",
      fill="#9aa0a6", font=_FONT)

  entry = tk.Entry(
      canvas, font=_FONT, relief=tk.FLAT, borderwidth=0,
      bg="#ffffff", fg="#1f1f1f", insertbackground="#1f1f1f",
  )
  browser._set_placeholder(entry, placeholder)
  canvas.create_window(
      x1 + 2, y1 + 2, anchor="nw",
      width=max((x2 - x1) - 4, 40), height=max(field_h - 4, 20),
      window=entry,
  )
  browser.page_widgets.append(entry)
  entry.bind("<Return>", lambda event: browser._assist_send())
  # rect — для клика из окна OpenGL (_hit_form_field -> _focus_field).
  browser.form_fields.append({
      "widget": entry,
      "form_id": None,
      "name": "assist",
      "input_type": "text",
      "placeholder": placeholder,
      "multiline": False,
      "rect": (x1, y1, x2, y2),
      "initial_value": placeholder,
  })
  browser.assist_entry = entry

  # Кнопка «Отправить» с градиент-лесенкой из 10 ступеней.
  bx1 = width - 130
  bx2 = width - _PAD
  steps = browser._gradient_steps("#2d5be3", "#4f83ff", 10)
  browser._draw_rounded_button(
      bx1, y1, bx2, y2,
      bg_color="#2d5be3", text_color="#ffffff", border_color="#2448b8",
      radius=10, text="Отправить", font=_FONT_BOLD, bg_steps=steps,
  )
  browser.links.append(_link(bx1, y1, bx2, y2, "Отправить",
                             ASSIST_SCHEME + "send"))
  return y2 + 40


def render_page(browser, history, pending=False):
  """Страница чата ViBrow Assist: шапка, история, поле ввода."""
  canvas = browser.canvas
  canvas.delete("all")
  browser._clear_page_widgets()
  browser.links = []
  browser.image_refs = []
  browser.form_fields = []
  browser.page_forms = {}
  browser.page_document = None
  browser.page_external_style_text = ""
  browser.page_menu_container_ids = set()
  browser.assist_entry = None

  bg = "#f5f7fa"
  try:
    browser.root.configure(bg=bg)
    canvas.config(bg=bg)
  except (tk.TclError, AttributeError):
    pass

  try:
    width = int(canvas.winfo_width() or 800)
  except (tk.TclError, TypeError, ValueError):
    width = 800
  width = max(width, 320)

  y = _draw_header(browser, width)
  y = _draw_history(browser, width, history, pending)
  y = _draw_input(browser, width, y)

  canvas.bind("<Button-1>", browser.on_canvas_click)
  canvas.configure(scrollregion=(0, 0, width, y))
  browser._sync_gpu_render()

