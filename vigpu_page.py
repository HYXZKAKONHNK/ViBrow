# -*- coding: utf-8 -*-
"""ViGPU-рендер страницы ViBrow: примитивы канвы -> .vi -> OpenGL ES 3.1.

Модуль закрывает три задачи для viengine.py:

1. автодетект OpenGL ES 3.1 при запуске (probe_backend): есть — рендерим
   ViGPU, нет — остаёмся на Tkinter;
2. запись примитивов tk.Canvas (RecordingCanvas + SceneRecorder): обычный
   рендер в Tk продолжает работать, а каждый create_* попадает в сцену;
3. показ сцены в настоящем окне OpenGL ES 3.1 (EGL/ANGLE): scene_to_vi
   генерирует .vi-программу, show_async запускает vilang-vm.exe в фоне.

Текст в сцене — обычные строки UTF-8 (кириллица доходит до атласа глифов
в vilang/gpu.cpp). Десктопный OpenGL не используется; без ES 3.1
probe_backend возвращает "tk", и viengine оставляет Tkinter.

Запускается из viengine.py; напрямую: python vi_gpu_bridge.py <файл .vi>.
"""
import atexit
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time

from vi_gpu_bridge import VM, compile_vi

# Hex-цвета, которые parseColor() в vilang/gpu.cpp понимает без вопросов.
_HEX6 = re.compile(r"^#[0-9a-fA-F]{6}$")
_HEX3 = re.compile(r"^#[0-9a-fA-F]{3}$")
_HEX8 = re.compile(r"^#[0-9a-fA-F]{8}$")

# Именованные цвета из parseColor() (vilang/gpu.cpp).
_GPU_NAMED = frozenset({
    "black", "white", "red", "green", "blue", "yellow", "cyan", "magenta",
    "orange", "purple", "pink", "gray", "grey", "transparent",
})

# Мини-программа для автодетекта: только проверяет бэкенд и выходит
# (VI_GPU_PROBE_ONLY=1 не открывает окно).
PROBE_SOURCE = (
    "load library gpu\n"
    'window("probe", 8, 8)\n'
    'coordinates("pixels")\n'
    'background("#000000")\n'
    "show()\n"
)

# Сколько максимум вертикальных полос на один полигон (лесенка-фон):
# чем больше — тем плавнее диагональ, тем дольше компиляция .vi.
_MAX_POLYGON_STRIPS = 96

_probe_cache = {}
_probe_lock = threading.Lock()
_state_lock = threading.Lock()
_state = {"gen": 0, "proc": None, "backend": None, "error": None,
          "place": None, "hwnd": None}

# События из окна рисования (клики мышью): ("click", x, y) в координатах
# сцены. viengine забирает их через drain_events() в своём опросе Tk —
# так не нужно лезть в Tk из фонового потока чтения протокола.
_events = queue.Queue()


def drain_events():
    """Забирает накопившиеся события окна рисования: [("click", x, y), ...]."""
    out = []
    while True:
        try:
            out.append(_events.get_nowait())
        except queue.Empty:
            return out


def _temp_path(name):
    """Файл во временном каталоге ViBrow (создаёт каталог при необходимости)."""
    directory = os.path.join(tempfile.gettempdir(), "vibrow")
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError:
        directory = tempfile.gettempdir()
    return os.path.join(directory, name)


# ---------------------------------------------------------------------------
# 1. Автодетект OpenGL ES 3.1
# ---------------------------------------------------------------------------

def probe_backend(force_tk=None):
    """Бэкенд для рендера: "es31" при настоящем OpenGL ES 3.1, иначе "tk".

    Запускает vilang-vm.exe в режиме пробы (VI_GPU_PROBE_ONLY=1, без окна)
    и читает строку BACKEND из протокола. Результат кэшируется на процесс;
    force_tk=None берёт значение окружения VI_GPU_FORCE_TK (для тестов).
    """
    if force_tk is None:
        force_tk = bool(os.environ.get("VI_GPU_FORCE_TK"))
    key = bool(force_tk)
    with _probe_lock:
        cached = _probe_cache.get(key)
        if cached is not None:
            return cached
        backend = _run_probe(force_tk=key)
        _probe_cache[key] = backend
        return backend


def default_backend():
    """Автодетект при запуске: "vigpu" при ES 3.1, иначе "tkinter"."""
    try:
        backend = probe_backend()
    except Exception:
        backend = "tk"
    return "vigpu" if backend == "es31" else "tkinter"


def _run_probe(force_tk=False):
    try:
        source = _temp_path("probe_%d.vi" % os.getpid())
        with open(source, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(PROBE_SOURCE)
        bytecode = compile_vi(source)
        env = os.environ.copy()
        env["VI_GPU_BRIDGE"] = "1"
        env["VI_GPU_PROBE_ONLY"] = "1"
        if force_tk:
            env["VI_GPU_FORCE_TK"] = "1"
        else:
            env.pop("VI_GPU_FORCE_TK", None)
        proc = subprocess.run(
            [VM, bytecode], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, timeout=30, cwd=os.path.dirname(source))
        output = proc.stdout.decode("utf-8", "replace")
        for line in output.splitlines():
            if line.startswith("BACKEND "):
                parts = line.split()
                return "es31" if len(parts) > 1 and parts[1] == "es31" else "tk"
    except Exception:
        return "tk"
    return "tk"


# ---------------------------------------------------------------------------
# 2. Запись примитивов tk.Canvas
# ---------------------------------------------------------------------------

class SceneRecorder:
    """Записывает вызовы tk.Canvas как команды сцены ViGPU.

    Один create_* на канве = одна команда (rect/polygon/line/oval/text);
    залитый прямоугольник с обводкой добавляет контур-подложку под заливкой.
    Порядок списка команд = порядок отрисовки; reorder() повторяет
    tk.tag_raise, чтобы текст оставался поверх своего бокса.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        """Новая страница: на канве вызван delete("all")."""
        self.commands = []
        self.background = "#ffffff"
        self._by_id = {}

    # -- служебное ------------------------------------------------------
    def _add(self, command, item_id=None):
        self.commands.append(command)
        if item_id is not None:
            self._by_id[item_id] = command
        return command

    def set_background(self, color):
        if color:
            self.background = str(color)

    def reorder(self, item_id, above_id=None):
        """tk.tag_raise(a[, b]): a сразу над b (без b — в самый верх)."""
        command = self._by_id.get(item_id)
        if command is None or command not in self.commands:
            return
        self.commands.remove(command)
        if above_id is None:
            self.commands.append(command)
            return
        above = self._by_id.get(above_id)
        index = self.commands.index(above) if above in self.commands else -1
        self.commands.insert(index + 1, command)

    # -- координаты из (args, kwargs) вызова канвы -----------------------
    @staticmethod
    def _coords(args, kwargs, names):
        values = []
        for index, name in enumerate(names):
            if index < len(args):
                values.append(float(args[index]))
            else:
                values.append(float(kwargs.get(name, 0)))
        return values

    @staticmethod
    def _number(value, default):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    # -- команды --------------------------------------------------------
    def rectangle(self, args, kwargs, item_id=None):
        x1, y1, x2, y2 = self._coords(args, kwargs, ("x1", "y1", "x2", "y2"))
        fill = str(kwargs.get("fill") or "")
        outline = str(kwargs["outline"]) if "outline" in kwargs else "black"
        width = self._number(kwargs.get("width"), 1)
        if fill and outline and width > 0:
            # Обводка Tk рисуется посередине края: расширяем контур на
            # half, затем кладём заливку поверх — остаётся рамка width.
            half = width / 2.0
            self._add({"kind": "rect",
                       "coords": (x1 - half, y1 - half, x2 + half, y2 + half),
                       "color": outline})
            return self._add(
                {"kind": "rect", "coords": (x1, y1, x2, y2), "color": fill},
                item_id)
        if fill:
            return self._add(
                {"kind": "rect", "coords": (x1, y1, x2, y2), "color": fill},
                item_id)
        if outline and width > 0:
            # Заливки нет — рисуем контур четырьмя линиями.
            weight = max(int(round(width)), 1)
            for segment in ((x1, y1, x2, y1), (x2, y1, x2, y2),
                            (x2, y2, x1, y2), (x1, y2, x1, y1)):
                self._add({"kind": "line", "coords": segment,
                           "color": outline, "width": weight})
        return None

    def polygon(self, args, kwargs, item_id=None):
        if not args:
            return None
        flat = args[0]
        try:
            # Обе формы tk.Canvas: плоский список x1,y1,... и пары точек.
            if len(flat) >= 3 and isinstance(flat[0], (tuple, list)):
                points = [(float(point[0]), float(point[1]))
                          for point in flat]
            else:
                points = [(float(flat[i]), float(flat[i + 1]))
                          for i in range(0, len(flat) - 1, 2)]
        except (TypeError, ValueError, IndexError):
            return None
        fill = str(kwargs.get("fill") or "")
        if len(points) < 3 or not fill:
            return None
        return self._add(
            {"kind": "polygon", "points": points, "color": fill}, item_id)

    def line(self, args, kwargs, item_id=None):
        x1, y1, x2, y2 = self._coords(args, kwargs, ("x1", "y1", "x2", "y2"))
        fill = str(kwargs["fill"]) if "fill" in kwargs else "black"
        width = self._number(kwargs.get("width"), 1)
        if not fill or width <= 0:
            return None
        return self._add({"kind": "line", "coords": (x1, y1, x2, y2),
                          "color": fill, "width": width}, item_id)

    def oval(self, args, kwargs, item_id=None):
        fill = str(kwargs.get("fill") or "")
        if not fill:
            # Обводка без заливки: у gpu нет кольца — пропускаем.
            return None
        x1, y1, x2, y2 = self._coords(args, kwargs, ("x1", "y1", "x2", "y2"))
        return self._add(
            {"kind": "oval", "coords": (x1, y1, x2, y2), "color": fill},
            item_id)

    def text(self, args, kwargs, item_id=None):
        x, y = self._coords(args, kwargs, ("x", "y"))
        content = str(kwargs.get("text") or "")
        if not content:
            return None
        fill = str(kwargs["fill"]) if "fill" in kwargs else "black"
        return self._add({"kind": "text", "xy": (x, y), "text": content,
                          "color": fill, "font": kwargs.get("font") or (),
                          "anchor": str(kwargs.get("anchor") or "nw")},
                         item_id)

    def arc(self, args, kwargs, item_id=None):
        """pieslice с заливкой (угол скругления кнопки) -> прямоугольник.

        Дуга-обводка (style="arc", без fill) не рисуется: у gpu нет
        контурных дуг. Заливка габарита даёт квадратный угол — лучше дыры.
        """
        fill = str(kwargs.get("fill") or "")
        style = str(kwargs.get("style") or "pieslice")
        if not fill or style != "pieslice":
            return None
        x1, y1, x2, y2 = self._coords(args, kwargs, ("x1", "y1", "x2", "y2"))
        return self._add(
            {"kind": "rect", "coords": (x1, y1, x2, y2), "color": fill},
            item_id)

    def image(self, args, kwargs, item_id=None):
        """create_image(x, y, image=PhotoImage) -> команда image(...) сцены.

        PhotoImage должен нести атрибут _vi_path — путь к PNG, сохранённому
        при загрузке (viengine._load_image). Без пути команда не пишется:
        Tk рисует как обычно, а в сцену попадает только то, что VM сможет
        отрисовать (например, кадры GIF идут мимо).
        """
        x, y = self._coords(args, kwargs, ("x", "y"))
        photo = kwargs.get("image")
        if photo is None and len(args) > 2:
            photo = args[2]
        path = str(getattr(photo, "_vi_path", "") or "")
        if not path:
            return None
        try:
            width = float(photo.width())
            height = float(photo.height())
        except (AttributeError, TypeError, ValueError):
            return None
        if width <= 0 or height <= 0:
            return None
        return self._add({"kind": "image", "xy": (x, y),
                          "size": (width, height), "path": path},
                         item_id)


class RecordingCanvas:
    """Прокси tk.Canvas: рисует в Tk как обычно и пишет примитивы в сцену.

    Вызовы create_* идут в реальную канву (id возвращается тот же), затем
    команда попадает в SceneRecorder. Остальные методы (bind, yview, bbox,
    winfo_*, create_window, after, ...) уходят в канву напрямую и в сцену
    не пишутся. create_image пишется, только если у PhotoImage есть
    _vi_path (см. SceneRecorder.image).
    """

    def __init__(self, canvas, recorder):
        self._canvas = canvas
        self._recorder = recorder

    def _record(self, method, args, kwargs, item):
        try:
            getattr(self._recorder, method)(args, kwargs, item)
        except Exception:
            pass  # запись не должна ломать обычный рендер

    def create_rectangle(self, *args, **kwargs):
        item = self._canvas.create_rectangle(*args, **kwargs)
        self._record("rectangle", args, kwargs, item)
        return item

    def create_polygon(self, *args, **kwargs):
        item = self._canvas.create_polygon(*args, **kwargs)
        self._record("polygon", args, kwargs, item)
        return item

    def create_line(self, *args, **kwargs):
        item = self._canvas.create_line(*args, **kwargs)
        self._record("line", args, kwargs, item)
        return item

    def create_oval(self, *args, **kwargs):
        item = self._canvas.create_oval(*args, **kwargs)
        self._record("oval", args, kwargs, item)
        return item

    def create_text(self, *args, **kwargs):
        item = self._canvas.create_text(*args, **kwargs)
        self._record("text", args, kwargs, item)
        return item

    def create_arc(self, *args, **kwargs):
        item = self._canvas.create_arc(*args, **kwargs)
        self._record("arc", args, kwargs, item)
        return item

    def create_image(self, *args, **kwargs):
        item = self._canvas.create_image(*args, **kwargs)
        self._record("image", args, kwargs, item)
        return item

    def delete(self, *args):
        if "all" in args:
            self._recorder.reset()
        return self._canvas.delete(*args)

    def config(self, *args, **kwargs):
        self._note_background(kwargs)
        return self._canvas.config(*args, **kwargs)

    def configure(self, *args, **kwargs):
        self._note_background(kwargs)
        return self._canvas.configure(*args, **kwargs)

    def _note_background(self, kwargs):
        color = kwargs.get("bg")
        if color:
            self._recorder.set_background(color)

    def tag_raise(self, *args):
        result = self._canvas.tag_raise(*args)
        try:
            self._recorder.reorder(*args)
        except Exception:
            pass
        return result

    def __getattr__(self, name):
        canvas = self.__dict__.get("_canvas")
        if canvas is None:
            raise AttributeError(name)
        return getattr(canvas, name)


# ---------------------------------------------------------------------------
# 3. Сцена -> .vi-программа
# ---------------------------------------------------------------------------

def _num(value):
    """Число для .vi: без scientific notation и хвостовых нулей."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "0"
    if number != number or number in (float("inf"), float("-inf")):
        return "0"
    text = "%.2f" % number
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _vi_string(value):
    """Строка .vi: кавычки/бэслэши экранируются, переводы строк — \\n.

    Компилятор (decodeString в vilang/compiller.cpp) понимает \\n \\r \\t
    и \\<символ>; переводы строк внутри литерала запрещены, поэтому
    заменяем их на экранированные.
    """
    text = str(value if value is not None else "")
    out = []
    for char in text:
        if char == "\\":
            out.append("\\\\")
        elif char == '"':
            out.append('\\"')
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        elif ord(char) < 32:
            out.append(" ")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def _color(value, color_fn=None):
    """Цвет, который поймёт parseColor(): #rrggbb либо имя из gpu.cpp.

    color_fn (viengine._gpu_color_hex) превращает имена Tk в hex через
    базу цветов Tk; без него неизвестное имя гасится в чёрный.
    """
    text = str(value if value is not None else "").strip()
    if color_fn:
        try:
            text = str(color_fn(text) or "").strip()
        except Exception:
            pass
    if _HEX6.match(text):
        return text.lower()
    if _HEX3.match(text):
        return "#" + "".join(char * 2 for char in text[1:]).lower()
    if _HEX8.match(text):
        return text[:7].lower()
    if text.lower() in _GPU_NAMED:
        return text.lower()
    return "#000000"


def _polygon_rects(points, max_strips=_MAX_POLYGON_STRIPS):
    """Заливка полигона вертикальными полосами-прямоугольниками.

    Для каждой полосы [xa, xb] берём точный диапазон Y по пересечению
    граничных рёбер с полосой (крайние точки любых границ попадают в
    набор) — получается «лесенка» вместо диагональной заливки.
    """
    if len(points) < 3:
        return []
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    x_min, x_max = min(xs), max(xs)
    y_min, y_max = min(ys), max(ys)
    if x_max - x_min < 1 or y_max - y_min < 1:
        return []
    step = max((x_max - x_min) / float(max_strips), 1.0)
    rects = []
    edge_count = len(points)
    x = x_min
    while x < x_max - 1e-6:
        xa = x
        xb = min(x + step, x_max)
        low = high = None
        for index in range(edge_count):
            px, py = points[index]
            qx, qy = points[(index + 1) % edge_count]
            if qx == px:
                if xa <= px <= xb:
                    samples = (py, qy)
                else:
                    continue
            else:
                first = (xa - px) / (qx - px)
                second = (xb - px) / (qx - px)
                lo = max(0.0, min(first, second))
                hi = min(1.0, max(first, second))
                if hi < lo:
                    continue
                samples = (py + (qy - py) * lo, py + (qy - py) * hi)
            for value in samples:
                low = value if low is None else min(low, value)
                high = value if high is None else max(high, value)
        if low is not None and high - low >= 0.5:
            rects.append((xa, low, xb - xa, high - low))
        x = xb
    return rects


def _text_lines(command, measure, color_fn):
    """Команда text(...) с учётом якоря Tk (nw/n/center/... -> левый верх)."""
    text = command.get("text") or ""
    font = command.get("font") or ()
    try:
        size = int(font[1]) if len(font) > 1 else 11
    except (TypeError, ValueError, IndexError):
        size = 11
    size = max(1, min(size, 256))
    x, y = command.get("xy", (0, 0))
    anchor = str(command.get("anchor") or "nw")
    width = 0.0
    if measure is not None:
        try:
            width = float(measure(text, font))
        except Exception:
            width = 0.0
    if width <= 0:
        width = len(text) * size * 0.62
    height = size * 1.3
    dx = dy = 0.0
    if anchor in ("n", "center", "s"):
        dx = -width / 2.0
    elif anchor in ("ne", "e", "se"):
        dx = -width
    if anchor in ("w", "center", "e"):
        dy = -height / 2.0
    elif anchor in ("sw", "s", "se"):
        dy = -height
    return ["text(%s, %s, %s, %s, %d)" % (
        _vi_string(text), _num(x + dx), _num(y + dy),
        _vi_string(_color(command.get("color"), color_fn)), size)]


def _command_lines(command, measure, color_fn):
    """Одна команда сцены -> один-несколько вызовов функций gpu."""
    kind = command.get("kind")
    color = _color(command.get("color"), color_fn)
    if kind == "rect":
        x1, y1, x2, y2 = command["coords"]
        width, height = x2 - x1, y2 - y1
        if width <= 0 or height <= 0:
            return []
        return ["rect(%s, %s, %s, %s, %s)" % (
            _num(x1), _num(y1), _num(width), _num(height),
            _vi_string(color))]
    if kind == "line":
        x1, y1, x2, y2 = command["coords"]
        weight = max(1, min(int(round(command.get("width", 1) or 1)), 256))
        return ["line(%s, %s, %s, %s, %s, %d)" % (
            _num(x1), _num(y1), _num(x2), _num(y2),
            _vi_string(color), weight)]
    if kind == "oval":
        x1, y1, x2, y2 = command["coords"]
        center_x, center_y = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        radius_x, radius_y = abs(x2 - x1) / 2.0, abs(y2 - y1) / 2.0
        if radius_x <= 0 or radius_y <= 0:
            return []
        if abs(radius_x - radius_y) <= 1:
            return ["circle(%s, %s, %s, %s)" % (
                _num(center_x), _num(center_y),
                _num(min(radius_x, radius_y)), _vi_string(color))]
        return ["ellipse(%s, %s, %s, %s, %s)" % (
            _num(center_x), _num(center_y),
            _num(radius_x), _num(radius_y), _vi_string(color))]
    if kind == "polygon":
        return ["rect(%s, %s, %s, %s, %s)" % (
            _num(x), _num(y), _num(width), _num(height),
            _vi_string(color))
            for x, y, width, height in _polygon_rects(
                command.get("points") or [])]
    if kind == "text":
        return _text_lines(command, measure, color_fn)
    if kind == "image":
        x, y = command.get("xy", (0, 0))
        width, height = command.get("size", (0, 0))
        path = str(command.get("path") or "")
        if not path or width <= 0 or height <= 0:
            return []
        return ["image(%s, %s, %s, %s, %s)" % (
            _num(x), _num(y), _num(width), _num(height), _vi_string(path))]
    return []


def scene_to_vi(commands, background="#ffffff", width=800, height=600,
                title="ViBrow", measure=None, color_fn=None):
    """Собирает .vi-программу: сцена страницы через библиотеку gpu.

    commands — список SceneRecorder.commands; measure(text, font) —
    замер ширины текста (для якорей), color_fn — цвет в #rrggbb.
    """
    lines = [
        "# Страница ViBrow, собранная vigpu_page.py (OpenGL ES 3.1).",
        "load library gpu",
        "window(%s, %d, %d)" % (
            _vi_string(title), max(int(width or 800), 1),
            max(int(height or 600), 1)),
        'coordinates("pixels")',
        "background(%s)" % _vi_string(_color(background, color_fn)),
    ]
    for command in commands:
        try:
            lines.extend(_command_lines(command, measure, color_fn))
        except Exception:
            continue  # кривая команда не должна ломать всю сцену
    lines.append("show()")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 4. Показ сцены: vilang-vm.exe в фоне, окно OpenGL ES 3.1
# ---------------------------------------------------------------------------

def _terminate(proc):
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
    except Exception:
        pass


def stop():
    """Закрывает окно ViGPU и отменяет ещё не запущенные сцены."""
    with _state_lock:
        _state["gen"] += 1
        proc = _state["proc"]
        _state["proc"] = None
        _state["place"] = None
        _state["hwnd"] = None
    drain_events()
    _terminate(proc)


def is_running():
    """True, если окно ViGPU сейчас открыто (процесс VM жив)."""
    with _state_lock:
        proc = _state["proc"]
    return proc is not None and proc.poll() is None


def last_error():
    """Последняя ошибка показа сцены (или None)."""
    with _state_lock:
        return _state["error"]


def last_backend():
    """Бэкенд последней завершённой сцены: "es31" | "tk" | None."""
    with _state_lock:
        return _state["backend"]


# ---------------------------------------------------------------------------
# 3b. Позиционирование: окно рисования садится под панелью оболочки
# ---------------------------------------------------------------------------

# Верхний левый угол области контента оболочки (экранная система координат).
# Без него окно ViGPU создаётся с CW_USEDEFAULT и Windows кладёт его
# поверх панели вкладок/поиска — адресная строка оказывается под окном
# рисования. С anchor окно встаёт ровно на место канвы: хром остаётся
# сверху видимым, страница занимает содержимое канвы.
_anchor_lock = threading.Lock()
_anchor = {"x": None, "y": None}


def set_anchor(x, y):
    """Задаёт, где должна начинаться клиентская область окна ViGPU.

    x, y — экранные координаты (winfo_rootx/winfo_rooty канвы).
    None — позицию не менять (прямые запуски .vi, тесты).
    """
    with _anchor_lock:
        _anchor["x"] = None if x is None else int(x)
        _anchor["y"] = None if y is None else int(y)


def _get_anchor():
    with _anchor_lock:
        return _anchor["x"], _anchor["y"]


def _find_window(pid, timeout):
    """HWND видимого окна ViGPU, принадлежащего процессу pid (или None)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    enum_proc = ctypes.WINFUNCTYPE(
        ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = []

        def _collect(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            cls = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, cls, 64)
            if cls.value != "ViLangOpenGLESWindow":
                return True
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == pid:
                found.append(hwnd)
            return True

        user32.EnumWindows(enum_proc(_collect), 0)
        if found:
            return found[0]
        time.sleep(0.1)
    return None


def _place_window(hwnd, x, y):
    """Ставит верхнюю границу окна в (x, y); размер не меняет.

    На верхнюю границу, а не на клиентскую область: у окна есть заголовок,
    и если увести его выше — заголовок ляжет на адресную строку. Верх окна
    ровно на верхней границе канвы = панель поиска остаётся свободной.
    Заодно запоминает, где начинается клиентская область (нулевая точка
    сцены) — по ней клик из окна переводится в координаты канвы.
    """
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.SetWindowPos(hwnd, 0, int(x), int(y), 0, 0,
                            0x0001 | 0x0002)  # SWP_NOSIZE | SWP_NOZORDER
        point = wintypes.POINT(0, 0)
        if user32.ClientToScreen(hwnd, ctypes.byref(point)):
            with _state_lock:
                _state["place"] = (point.x, point.y)
                _state["hwnd"] = int(hwnd)
    except (AttributeError, OSError, ValueError, TypeError):
        pass  # не Windows или окно уже закрыли — позиция не критична


def canvas_point(scene_x, scene_y):
    """Координаты сцены -> координаты канвы оболочки (или None).

    Окно рисования сдвинуто так, что его клиентская область (точка 0,0
    сцены) стоит в _state["place"], а канва начинается в anchor. Разница
    плюс координаты сцены = координаты в системе канвы.
    """
    with _state_lock:
        place = _state["place"]
    if place is None:
        return None
    with _anchor_lock:
        ax, ay = _anchor["x"], _anchor["y"]
    if ax is None or ay is None:
        return None
    return (place[0] - ax + float(scene_x), place[1] - ay + float(scene_y))


def focus_window(hwnd):
    """Переводит активное окно (фокус ввода) на указанный HWND. True — ок.

    Окно рисования получило настоящий клик, поэтому у оболочки нет прав
    просто так стать активной (правило foreground-lock Windows): клавиатура
    ушла бы в OpenGL и ввод в поле не дошёл бы. Подцепляемся к текущему
    активному окну (AttachThreadInput) и ставим своё, затем отцепляемся.
    """
    if not hwnd or sys.platform != "win32":
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        target = user32.GetAncestor(int(hwnd), 2)  # GA_ROOT: до окна с заголовком
        if not target:
            return False
        foreground = user32.GetForegroundWindow()
        if foreground == target:
            return True
        fg_thread = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
        our_thread = kernel32.GetCurrentThreadId()
        attached = False
        if fg_thread and fg_thread != our_thread:
            attached = bool(user32.AttachThreadInput(our_thread, fg_thread, True))
        try:
            user32.SetForegroundWindow(target)
            # SetForegroundWindow даёт клавиатуру (активное окно), но не
            # всегда поднимает окно в Z-порядке — а оболочка должна быть
            # ВИДНА поверх окна рисования, иначе пользователь печатает
            # вслепую. BringWindowToTop закрывает и то, и другое.
            user32.BringWindowToTop(target)
            return user32.GetForegroundWindow() == target
        finally:
            if attached:
                user32.AttachThreadInput(our_thread, fg_thread, False)
    except (AttributeError, OSError, ValueError, TypeError):
        return False


def raise_window():
    """Поднимает окно рисования наверх.

    Нужно после загрузки страницы (окно новое) и когда пользователь
    закончил ввод в поле: клавиатура при этом остаётся у Tk, а страница
    снова видна в окне OpenGL.

    SWP_NOACTIVATE здесь не использовать: с ним SetWindowPos окно НЕ
    поднимает в Z-порядке (проверено на живых окнах — индекс не менялся),
    и страница оставалась скрытой под оболочкой.
    """
    with _state_lock:
        hwnd = _state["hwnd"]
    if not hwnd or sys.platform != "win32":
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        if not user32.IsWindow(hwnd):
            return
        user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0,
                            0x0001 | 0x0002)  # SWP_NOSIZE | SWP_NOMOVE
    except (AttributeError, OSError, ValueError, TypeError):
        pass


def _place_when_ready(pid, gen, timeout=15.0):
    """Ждёт появления окна рисования и уводит его под панель оболочки."""
    hwnd = _find_window(pid, timeout)
    if hwnd is None:
        return
    with _state_lock:
        if gen != _state["gen"]:
            return  # сцену уже заменили — это окно уже не наше
    x, y = _get_anchor()
    if x is None or y is None:
        return
    _place_window(hwnd, x, y)
    raise_window()  # новая страница снова должна быть поверх канвы Tk


def show_async(scene):
    """Показывает .vi-сцену в окне OpenGL ES 3.1 в фоновом потоке.

    Предыдущее окно закрывается; scene — текст .vi-программы
    (см. scene_to_vi). Не блокирует Tk mainloop.
    """
    with _state_lock:
        _state["gen"] += 1
        gen = _state["gen"]
        old = _state["proc"]
        _state["proc"] = None
        _state["backend"] = None
        _state["error"] = None
        _state["place"] = None  # место старого окна больше не действует
        _state["hwnd"] = None
    drain_events()  # клики по старой странице новой не достанутся
    _terminate(old)
    thread = threading.Thread(target=_run_scene, args=(scene, gen),
                              name="vigpu-scene", daemon=True)
    thread.start()
    return gen


def _write_scene(scene, gen):
    path = _temp_path("page_%d_%d.vi" % (os.getpid(), gen))
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(scene)
    return path


def _run_scene(scene, gen):
    proc = None
    source = None
    try:
        source = _write_scene(scene, gen)
        bytecode = compile_vi(source)
        with _state_lock:
            if gen != _state["gen"]:
                return  # сцену уже отменили, пока компилировали
        env = os.environ.copy()
        env["VI_GPU_BRIDGE"] = "1"
        env.pop("VI_GPU_PROBE_ONLY", None)
        proc = subprocess.Popen(
            [VM, bytecode], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=env, text=True, encoding="utf-8", errors="replace",
            bufsize=1, cwd=os.path.dirname(source) or ".")
        stale = False
        with _state_lock:
            if gen == _state["gen"]:
                _state["proc"] = proc
            else:
                stale = True
        if stale:
            _terminate(proc)
            return
        # Окно рисования создаётся VM на show(); ждём его и садим под
        # панель вкладок/поиска, чтобы не перекрывать адресную строку.
        threading.Thread(target=_place_when_ready,
                         args=(proc.pid, gen), daemon=True,
                         name="vigpu-place").start()
        # Читаем протокол до конца (иначе VM упрётся в переполненный
        # pipe); нас интересует строка BACKEND.
        backend = None
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            if line.startswith("BACKEND "):
                parts = line.split()
                if len(parts) > 1:
                    backend = parts[1]
            elif line.startswith("MOUSE "):
                # Клик в окне рисования: координаты сцены -> в очередь
                # событий, их заберёт viengine в опросе Tk.
                parts = line.split()
                if len(parts) == 3:
                    try:
                        _events.put(
                            ("click", float(parts[1]), float(parts[2])))
                    except ValueError:
                        pass
        proc.stdout.close()
        proc.wait()
        with _state_lock:
            if gen == _state["gen"]:
                _state["proc"] = None
                _state["backend"] = backend
                if proc.returncode not in (0, None):
                    _state["error"] = "vilang-vm: код выхода %s" % (
                        proc.returncode,)
    except Exception as exc:
        with _state_lock:
            if gen == _state["gen"]:
                _state["error"] = str(exc)
        _terminate(proc)
    finally:
        if source:
            for leftover in (source, os.path.splitext(source)[0] + ".vbc"):
                try:
                    os.remove(leftover)
                except OSError:
                    pass


# При выходе Python закрываем окно ViGPU, если оно осталось.
atexit.register(stop)
