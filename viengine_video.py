# -*- coding: utf-8 -*-
"""viengine_video — MJPEG-видеопоток «свой экран» для ViBrow.

Источник кадров: PIL.ImageGrab (свой экран). Кадр ужимается до
MAX_W x MAX_H, сжимается в JPEG и живёт в общем ScreenGrabber —
один поток захвата на процесс. Плеер ScreenStreamRender рисует
кадры на canvas (паттерн GIFRender) через canvas.after — только
главный поток Tk.

URL страницы: <img src="vibrow-screen:">  (перехват в viengine,
до сетевой загрузки). Также распознаются *.mjpg / *.mjpeg.

Лимиты (стабильность и бюджет памяти):
  * кадр не больше 640x480, JPEG quality=45, <= 300 КБ на кадр;
  * 8 кадров/с (125 мс) — CPU ограничен;
  * grab_fn подменяется в тестах — реальный экран не нужен;
  * плеер сам останавливается через active_gifs движка.
"""

import io
import threading
import time

MAX_W = 640
MAX_H = 480
FPS = 8
JPEG_QUALITY = 45
MAX_FRAME_BYTES = 300 * 1024
INTERVAL_MS = 1000 // FPS

SCREEN_SCHEME = "vibrow-screen:"
MJPEG_EXT = (".mjpg", ".mjpeg")

_shared = None          # общий grabber на процесс
_shared_users = 0       # счётчик активных плееров
_shared_lock = threading.Lock()


def is_screen_url(url):
    """True для vibrow-screen: и *.mjpg/*.mjpeg."""
    u = str(url or "").strip().lower()
    return u.startswith(SCREEN_SCHEME) or u.endswith(MJPEG_EXT)


def _default_grab():
    from PIL import ImageGrab
    return ImageGrab.grab()


class ScreenGrabber(object):
    """Поток захвата экрана: текущий кадр — JPEG bytes под локом."""

    def __init__(self, grab_fn=None, fps=FPS, size=(MAX_W, MAX_H),
                 quality=JPEG_QUALITY):
        self._grab = grab_fn or _default_grab
        self._interval = 1.0 / max(1, min(int(fps), 30))
        self._size = size
        self._quality = int(quality)
        self._lock = threading.Lock()
        self._jpeg = None
        self._frames = 0
        self._stop = threading.Event()
        self._thread = None

    @property
    def frames(self):
        """Сколько кадров снято (тесты и диагностика)."""
        with self._lock:
            return self._frames

    def current(self):
        """Последний JPEG-кадр или None (ещё не сняли)."""
        with self._lock:
            return self._jpeg

    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        thread, self._thread = self._thread, None
        if thread is None:
            return
        self._stop.set()
        thread.join(timeout=1.0)

    def _encode(self, image):
        """PIL-картинка -> JPEG bytes (уменьшить -> сжать -> лимит)."""
        rgb = image.convert("RGB")
        rgb.thumbnail(self._size)
        buf = io.BytesIO()
        rgb.save(buf, "JPEG", quality=self._quality)
        data = buf.getvalue()
        if len(data) > MAX_FRAME_BYTES:
            # кадр не влез — жмём сильнее один раз, иначе пропускаем
            buf = io.BytesIO()
            rgb.save(buf, "JPEG", quality=25)
            data = buf.getvalue()
            if len(data) > MAX_FRAME_BYTES:
                return None
        return data

    def _run(self):
        while not self._stop.is_set():
            started = time.time()
            try:
                frame = self._encode(self._grab())
            except Exception:  # noqa: BLE001 — нет дисплея/ошибка захвата
                frame = None
            if frame is not None:
                with self._lock:
                    self._jpeg = frame
                    self._frames += 1
            # пауза до FPS, с учётом времени захвата
            left = self._interval - (time.time() - started)
            if left > 0:
                self._stop.wait(left)


def acquire_grabber():
    """Общий grabber на процесс: первый — создаёт, остальные — делят."""
    global _shared, _shared_users
    with _shared_lock:
        if _shared is None:
            _shared = ScreenGrabber()
        _shared_users += 1
        _shared.start()
        return _shared


def release_grabber(grabber):
    """Последний плеер ушёл — остановить поток захвата."""
    global _shared, _shared_users
    with _shared_lock:
        _shared_users = max(0, _shared_users - 1)
        if _shared_users == 0 and _shared is not None:
            _shared.stop()
            _shared = None


class ScreenStreamRender(object):
    """Плеер MJPEG на канвасе: обновляет изображение каждые INTERVAL_MS.

    Интерфейс как у gif_render.GIFRender: start()/stop(); экземпляр
    кладётся движком в active_gifs и останавливается при перерисовке.
    """

    def __init__(self, canvas, x=0, y=0, grabber=None, interval_ms=INTERVAL_MS):
        self.canvas = canvas
        self.x = x
        self.y = y
        self.interval_ms = max(40, int(interval_ms))
        self._own = grabber is None
        self.grabber = grabber or acquire_grabber()
        self._running = False
        self._after_id = None
        self._photo = None     # сильная ссылка — иначе Tk соберёт
        self._item = None
        self._width = 0
        self._height = 0

    @property
    def size(self):
        """Фактический размер кадра (для раскладки страницы)."""
        return (self._width, self._height)

    def start(self):
        if self._running:
            return
        self._running = True
        self.grabber.start()
        self._tick()

    def stop(self):
        self._running = False
        if self._after_id is not None:
            try:
                self.canvas.after_cancel(self._after_id)
            except Exception:  # noqa: BLE001 — окно уже закрыто
                pass
            self._after_id = None
        if self._own:
            release_grabber(self.grabber)

    def _tick(self):
        if not self._running:
            return
        data = self.grabber.current()
        if data:
            self._show(data)
        self._after_id = self.canvas.after(self.interval_ms, self._tick)

    def _show(self, jpeg):
        """JPEG -> PhotoImage -> обновить элемент канваса."""
        try:
            from PIL import Image, ImageTk
        except ImportError:
            return
        try:
            img = Image.open(io.BytesIO(jpeg)).convert("RGB")
            photo = ImageTk.PhotoImage(img)
        except Exception:  # noqa: BLE001 — битый кадр пропускаем
            return
        self._photo = photo
        self._width, self._height = img.size
        try:
            if self._item is None:
                self._item = self.canvas.create_image(
                    self.x, self.y, anchor="nw", image=photo,
                    tags="screen-frame")
            else:
                self.canvas.itemconfig(self._item, image=photo)
        except Exception:  # noqa: BLE001 — канвас умер
            self._running = False
