# -*- coding: utf-8 -*-
"""ViLang -> GPU мост.

Компилирует .vi в байткод (vilang-compiler.exe), запускает vilang-vm.exe
и рисует сцену:

* если есть настоящий OpenGL ES 3.1 (EGL/ANGLE, libEGL.dll + libGLESv2.dll) —
  окно рисует сам VM (шейдеры, VAO/VBO, текст через атлас глифов);
* иначе команды рисования из stdout-протокола VM рисуются в Tkinter.

Десктопный OpenGL не используется. Переменные окружения VM:
  VI_GPU_BRIDGE=1   — командный режим (ставится автоматически);
  VI_GPU_FORCE_TK=1 — не пробовать EGL/ANGLE (для тестов).

Протокол VM описан в заголовке vilang/gpu.cpp.

Запуск:  python vi_gpu_bridge.py vilang/renderer.vi [--no-window]
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
VILANG_DIR = os.path.join(ROOT, "vilang")
COMPILER = os.path.join(VILANG_DIR, "build", "vilang-compiler.exe")
VM = os.path.join(VILANG_DIR, "build", "vilang-vm.exe")

# Имя команды -> количество фиксированных полей перед свободным текстом.
# None — команда без аргументов; 0 — весь остаток строки является текстом.
_COMMANDS = {
    "BACKEND": 1,
    "WINDOW": 2,
    "COORDS": 1,
    "BACKGROUND": 1,
    "RECT": 4,
    "ROUNDED": 5,
    "CIRCLE": 3,
    "ELLIPSE": 4,
    "LINE": 5,
    "TEXT": 4,
    "BUTTON": 6,
    "IMAGE": 4,
    "INPUT": 0,
    "CLICKED": 0,
    "SHOW": None,
}


def _unescape(text):
    """Обратная операция к escapeText() в vilang/gpu.cpp."""
    out = []
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            i += 1
            escaped = text[i]
            out.append({"n": "\n", "r": "\r", "t": "\t"}.get(escaped, escaped))
        else:
            out.append(c)
        i += 1
    return "".join(out)


def _parse_line(line):
    """Разбирает строку протокола -> (имя, аргументы) или None."""
    if not line:
        return None
    for name, fixed in _COMMANDS.items():
        if line == name:
            return (name, []) if fixed is None else None
        prefix = name + " "
        if not line.startswith(prefix):
            continue
        rest = line[len(prefix):]
        if fixed is None:
            return None
        if fixed == 0:
            return (name, [rest])
        parts = rest.split(None, fixed)
        if len(parts) < fixed:
            return None
        return (name, parts)
    return None


class BridgeResult(object):
    """Итог запуска VM: бэкенд, команды рисования, ответы ввода."""

    def __init__(self):
        self.backend = None        # "es31" | "tk"
        self.commands = []         # [(имя, аргументы), ...]
        self.inputs = []           # [(подсказка, ответ), ...]
        self.stdout = []           # непротокольные строки (print и т.п.)
        self.exit_code = None
        self.stderr = ""

    @property
    def ok(self):
        return self.exit_code == 0


def compile_vi(source, output=None):
    """Компилирует .vi -> .vbc, возвращает путь к байткоду."""
    if not os.path.isfile(COMPILER):
        raise FileNotFoundError("vilang-compiler.exe не найден: " + COMPILER)
    source = os.path.abspath(source)
    if output is None:
        output = os.path.splitext(source)[0] + ".vbc"
    proc = subprocess.run(
        [COMPILER, source, "-o", output],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(
            "Компиляция ViLang не удалась:\n" + (proc.stderr or proc.stdout))
    return output


def _default_input(prompt, show_window):
    if show_window:
        import tkinter as tk
        from tkinter import simpledialog
        root = tk.Tk()
        root.withdraw()
        try:
            answer = simpledialog.askstring("ViLang input", prompt)
            return "" if answer is None else answer
        finally:
            root.destroy()
    sys.stdout.write(prompt + " ")
    sys.stdout.flush()
    return sys.stdin.readline().rstrip("\n")


def run(source, show_window=True, input_fn=None, timeout=None,
        tk_close_after_ms=None):
    """Компилирует и запускает .vi; при show_window рисует фолбэк в Tkinter."""
    bytecode = compile_vi(source)
    env = os.environ.copy()
    env["VI_GPU_BRIDGE"] = "1"
    proc = subprocess.Popen(
        [VM, bytecode],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, env=env,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        cwd=os.path.dirname(os.path.abspath(source)) or ROOT)
    result = BridgeResult()
    try:
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            parsed = _parse_line(line)
            if parsed is None:
                if line:
                    result.stdout.append(line)
                continue
            name, args = parsed
            if name == "BACKEND":
                result.backend = args[0]
                continue
            if name == "INPUT":
                prompt = _unescape(args[0]) if args else ""
                if input_fn is not None:
                    answer = input_fn(prompt)
                else:
                    answer = _default_input(prompt, show_window)
                answer = "" if answer is None else str(answer)
                result.inputs.append((prompt, answer))
                proc.stdin.write(answer + "\n")
                proc.stdin.flush()
                continue
            result.commands.append((name, args))
        try:
            proc.stdin.close()
        except OSError:
            pass
    finally:
        proc.wait(timeout=timeout)
    result.exit_code = proc.returncode
    result.stderr = proc.stderr.read() or ""
    if show_window and result.backend == "tk":
        render_tk(result.commands, close_after_ms=tk_close_after_ms)
    return result


# ---------------------------------------------------------------------------
# Tkinter-фолбэк (когда настоящего OpenGL ES 3.1 нет).
# ---------------------------------------------------------------------------

def _rounded(canvas, x, y, width, height, radius, color, tags=()):
    radius = min(radius, width / 2.0, height / 2.0)
    if radius <= 0:
        canvas.create_rectangle(x, y, x + width, y + height,
                                fill=color, outline="", tags=tags)
        return
    canvas.create_rectangle(x + radius, y, x + width - radius, y + height,
                            fill=color, outline="", tags=tags)
    canvas.create_rectangle(x, y + radius, x + width, y + height - radius,
                            fill=color, outline="", tags=tags)
    for cx, cy in ((x, y), (x + width - 2 * radius, y),
                   (x, y + height - 2 * radius),
                   (x + width - 2 * radius, y + height - 2 * radius)):
        canvas.create_oval(cx, cy, cx + 2 * radius, cy + 2 * radius,
                           fill=color, outline="", tags=tags)


def render_tk(commands, close_after_ms=None):
    """Рисует команды протокола в Tkinter-окне (фолбэк без ES 3.1).

    close_after_ms — через сколько мс закрыть окно (для тестов).
    """
    import tkinter as tk

    width, height, title = 800, 600, "ViLang"
    background = "#1f2129"
    for name, args in commands:
        if name == "WINDOW":
            width = int(float(args[0]))
            height = int(float(args[1]))
            title = _unescape(args[2])
        elif name == "BACKGROUND":
            background = _unescape(args[0])

    root = tk.Tk()
    root.title(title)
    canvas = tk.Canvas(root, width=width, height=height, bg=background,
                       highlightthickness=0)
    canvas.pack()

    button_index = 0
    image_refs = []  # PhotoImage живут до конца показа окна (иначе GC)
    for name, args in commands:
        if name == "RECT":
            x, y, w, h = (float(v) for v in args[:4])
            canvas.create_rectangle(x, y, x + w, y + h,
                                    fill=_unescape(args[4]), outline="")
        elif name == "ROUNDED":
            x, y, w, h, r = (float(v) for v in args[:5])
            _rounded(canvas, x, y, w, h, r, _unescape(args[5]))
        elif name == "CIRCLE":
            cx, cy, r = (float(v) for v in args[:3])
            canvas.create_oval(cx - r, cy - r, cx + r, cy + r,
                               fill=_unescape(args[3]), outline="")
        elif name == "ELLIPSE":
            cx, cy, rx, ry = (float(v) for v in args[:4])
            canvas.create_oval(cx - rx, cy - ry, cx + rx, cy + ry,
                               fill=_unescape(args[4]), outline="")
        elif name == "LINE":
            x1, y1, x2, y2, line_width = (float(v) for v in args[:5])
            canvas.create_line(x1, y1, x2, y2, fill=_unescape(args[5]),
                               width=max(1, int(round(line_width))))
        elif name == "TEXT":
            x, y, size = (float(v) for v in args[:3])
            canvas.create_text(x, y, text=_unescape(args[4]), anchor="nw",
                               fill=_unescape(args[3]),
                               font=("Segoe UI", int(size)))
        elif name == "BUTTON":
            x, y, w, h, r = (float(v) for v in args[:5])
            color = _unescape(args[5])
            label = _unescape(args[6])
            tag = "button%d" % button_index
            button_index += 1
            _rounded(canvas, x, y, w, h, r, color, tags=(tag,))
            canvas.create_text(x + w / 2.0, y + h / 2.0, text=label,
                               fill="#ffffff", font=("Segoe UI", 14),
                               tags=(tag,))
            canvas.tag_bind(
                tag, "<Button-1>",
                lambda event, text=label:
                    print("Button clicked: " + text, flush=True))
        elif name == "IMAGE":
            x, y, w, h = (float(v) for v in args[:4])
            path = _unescape(args[4]) if len(args) > 4 else ""
            try:
                from PIL import Image as _PilImage
                from PIL import ImageTk as _PilImageTk
                photo = _PilImageTk.PhotoImage(_PilImage.open(path))
                # Держим ссылку, иначе Tk соберёт мусор и картинка исчезнет.
                image_refs.append(photo)
                canvas.create_image(x, y, anchor="nw", image=photo)
            except Exception:
                # Картинка не открылась — рамка-заглушка, как в Tk-рендере.
                canvas.create_rectangle(x, y, x + w, y + h,
                                        outline="#c0c6cc")
    if close_after_ms is not None:
        root.after(int(close_after_ms), root.destroy)
    root.mainloop()


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(
        description="Мост ViLang: компиляция .vi и рендер (ES 3.1 или Tkinter)")
    parser.add_argument("source", help="путь к файлу .vi")
    parser.add_argument("--no-window", action="store_true",
                        help="не открывать окно, только собрать команды")
    args = parser.parse_args(argv)
    result = run(args.source, show_window=not args.no_window)
    print("backend: %s" % result.backend)
    print("commands: %d" % len(result.commands))
    if result.stderr:
        sys.stderr.write(result.stderr)
    return 0 if result.ok else (result.exit_code or 1)


if __name__ == "__main__":
    sys.exit(main())
