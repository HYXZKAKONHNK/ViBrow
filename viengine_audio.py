# -*- coding: utf-8 -*-
"""viengine_audio — базовый WebAudio поверх vilang/audio.dll.

Нативный вывод PCM без задержек: аудиопоток живёт в C++ (waveOut),
Python только шлёт команды. API — упрощённый WebAudio:

    with AudioContext() as ctx:
        osc = ctx.createOscillator()      # sine|square|sawtooth|triangle
        g = ctx.createGain()
        g.gain.value = 0.5
        osc.connect(g)                    # или осциллятор -> destination
        osc.start()
        ...
        osc.stop()

Нет DLL (не собрали / другая платформа) или флаг VI_AUDIO_NULL=1 —
контекст работает в тихом режиме: время и голоса идут, звука нет,
никаких исключений. Стабильность важнее звука.

Контракт C-протокола (vilang/audio.cpp):
  va_init/shutdown, va_stream_start/stop, va_render,
  va_osc_start/freq, va_buf_play, va_voice_stop,
  va_gain_create/set/get, va_voice_gain, va_time, va_voices.
"""

import os
import math
import ctypes

ROOT = os.path.dirname(os.path.abspath(__file__))
DLL_PATH = os.path.join(ROOT, "vilang", "build", "audio.dll")

_MAX_GAIN = 16.0
_OSC_TYPES = {"sine": 0, "square": 1, "sawtooth": 2, "triangle": 3}

_lib = None
_lib_failed = False


def _load():
  """CDLL один раз; None — тихий режим (не бросает)."""
  global _lib, _lib_failed
  if _lib is not None or _lib_failed:
    return _lib
  if os.environ.get("VI_AUDIO_NULL") == "1" or not os.path.isfile(DLL_PATH):
    _lib_failed = True
    return None
  try:
    lib = ctypes.CDLL(DLL_PATH)
  except OSError:
    _lib_failed = True
    return None
  i = ctypes.c_int
  f = ctypes.c_float
  lib.va_init.argtypes = [i, i]
  lib.va_init.restype = i
  lib.va_shutdown.argtypes = []
  lib.va_shutdown.restype = None
  lib.va_stream_start.argtypes = []
  lib.va_stream_start.restype = i
  lib.va_stream_stop.argtypes = []
  lib.va_stream_stop.restype = None
  lib.va_render.argtypes = [i, ctypes.POINTER(ctypes.c_float)]
  lib.va_render.restype = i
  lib.va_osc_start.argtypes = [i, f]
  lib.va_osc_start.restype = i
  lib.va_osc_freq.argtypes = [i, f]
  lib.va_osc_freq.restype = i
  lib.va_buf_play.argtypes = [ctypes.POINTER(ctypes.c_float), i, i]
  lib.va_buf_play.restype = i
  lib.va_voice_stop.argtypes = [i]
  lib.va_voice_stop.restype = i
  lib.va_gain_create.argtypes = []
  lib.va_gain_create.restype = i
  lib.va_gain_set.argtypes = [i, f]
  lib.va_gain_set.restype = i
  lib.va_gain_get.argtypes = [i]
  lib.va_gain_get.restype = f
  lib.va_voice_gain.argtypes = [i, i]
  lib.va_voice_gain.restype = i
  lib.va_time.argtypes = []
  lib.va_time.restype = f
  lib.va_voices.argtypes = []
  lib.va_voices.restype = i
  _lib = lib
  return lib


def _clamp_gain(value):
  try:
    value = float(value)
  except (TypeError, ValueError):
    return 1.0
  if value != value or value < 0.0:   # NaN и минус -> 0 (в браузере 0)
    return 0.0
  return value if value <= _MAX_GAIN else _MAX_GAIN


def _clamp_freq(value, rate):
  try:
    value = float(value)
  except (TypeError, ValueError):
    return 440.0
  if value != value or value < 0.0:
    return 0.0
  return value if value <= rate else float(rate)


class _Param(object):
  """AudioParam: .value (только частота/гейн, базовый WebAudio)."""

  def __init__(self, value, on_change=None, rate=None):
    self._value = value
    self._on_change = on_change
    self._rate = rate

  @property
  def value(self):
    return self._value

  @value.setter
  def value(self, raw):
    if self._on_change is None:
      self._value = raw
      return
    if self._rate is not None:          # frequency
      self._value = _clamp_freq(raw, self._rate)
    else:                               # gain
      self._value = _clamp_gain(raw)
    self._on_change(self._value)


class _Node(object):
  """Базовый узел: connect() -> цель, start/stop только у источников."""

  def __init__(self, ctx, voice=-1):
    self._ctx = ctx
    self._voice = voice
    self._target = None

  def connect(self, node):
    # базовый WebAudio: переподключение голоса к слоту гейна
    lib = _load()
    slot = getattr(node, "_gain_slot", -1)
    if lib is not None and self._voice >= 0 and slot >= 0:
      lib.va_voice_gain(self._voice, slot)
    self._target = node
    return node

  def disconnect(self):
    lib = _load()
    if lib is not None and self._voice >= 0:
      lib.va_voice_gain(self._voice, -1)
    self._target = None


class GainNode(_Node):
  def __init__(self, ctx):
    super(GainNode, self).__init__(ctx)
    lib = _load()
    self._gain_slot = (lib.va_gain_create() if lib is not None else -1)
    self.gain = _Param(1.0, on_change=self._apply)

  def _apply(self, value):
    lib = _load()
    if lib is not None and self._gain_slot >= 0:
      lib.va_gain_set(self._gain_slot, ctypes.c_float(value))


class OscillatorNode(_Node):
  def __init__(self, ctx):
    super(OscillatorNode, self).__init__(ctx)
    self._started = False
    rate = ctx.sampleRate
    self.frequency = _Param(440.0, on_change=self._apply_freq, rate=rate)

  @property
  def type(self):
    return self._type

  @type.setter
  def type(self, name):
    if name in _OSC_TYPES:
      self._type = name

  _type = "sine"

  def _apply_freq(self, value):
    lib = _load()
    if lib is not None and self._voice >= 0:
      lib.va_osc_freq(self._voice, ctypes.c_float(value))

  def start(self):
    if self._started:
      return
    lib = _load()
    if lib is None:
      self._started = True
      return
    voice = lib.va_osc_start(_OSC_TYPES[self._type],
                             ctypes.c_float(self.frequency.value))
    if voice < 0:
      return                      # нет слотов — тихо (лимит 64)
    self._voice = voice
    self._started = True
    if self._target is not None:
      self.connect(self._target)

  def stop(self):
    lib = _load()
    if lib is not None and self._voice >= 0:
      lib.va_voice_stop(self._voice)
    self._voice = -1
    self._started = False

class AudioBuffer(object):
  """Буфер сэмплов: float-массив, channels 1 или 2 (базовый WebAudio)."""

  def __init__(self, length, rate, channels):
    self.sampleRate = rate
    self.length = length
    self.numberOfChannels = channels
    self._data = (ctypes.c_float * (length * channels))()

  @property
  def duration(self):
    return self.length / float(self.sampleRate or 1)

  def get(self, i):
    """Сэмпл по индексу. Индексация из JS (pb._data[i]) не проходит —
    движок не умеет __setitem__ на Python-объектах, поэтому JS-код
    страницы идёт через эти методы (см. audio_demo.html, beep())."""
    try:
      idx = int(i)
    except (TypeError, ValueError):
      return 0.0
    if 0 <= idx < len(self._data):
      return float(self._data[idx])
    return 0.0

  def set(self, i, value):
    """Записать сэмпл (см. get). Тот же контракт для JS-страниц."""
    try:
      idx = int(i)
      val = float(value)
    except (TypeError, ValueError):
      return False
    if 0 <= idx < len(self._data):
      self._data[idx] = val
      return True
    return False

  def _fill(self, values):
    n = min(len(values), len(self._data))
    for i in range(n):
      self._data[i] = values[i]


class AudioBufferSourceNode(_Node):
  def __init__(self, ctx, buffer):
    super(AudioBufferSourceNode, self).__init__(ctx)
    self.buffer = buffer
    self._started = False

  def start(self, _when=0.0):
    if self._started or self.buffer is None:
      return
    lib = _load()
    if lib is None:
      self._started = True
      return
    buf = self.buffer
    voice = lib.va_buf_play(buf._data, buf.length, buf.numberOfChannels)
    if voice < 0:
      return
    self._voice = voice
    self._started = True
    if self._target is not None:
      self.connect(self._target)

  def stop(self):
    lib = _load()
    if lib is not None and self._voice >= 0:
      lib.va_voice_stop(self._voice)
    self._voice = -1
    self._started = False


class AudioContext(object):
  """Один аудио-контекст на окно. close() обязателен (или with)."""

  def __init__(self, sample_rate=44100, buffer_frames=512):
    self.sampleRate = int(sample_rate)
    self.bufferFrames = int(buffer_frames)
    self._lib = _load()
    self._started = False
    self._closed = False
    self.destination = _Node(self)
    if self._lib is not None:
      if self._lib.va_init(self.sampleRate, self.bufferFrames) != 0:
        self._lib = None         # неподдерживаемые параметры -> тихий режим

  @property
  def state(self):
    if self._closed:
      return "closed"
    if self._lib is None:
      return "suspended"
    return "running" if self._started else "suspended"

  @property
  def currentTime(self):
    if self._lib is None:
      return 0.0
    return float(self._lib.va_time())

  def resume(self):
    return self._start()

  def suspend(self):
    return self.stop()

  def _start(self):
    if self._closed or self._lib is None or self._started:
      return self.state
    if self._lib.va_stream_start() == 0:
      self._started = True
    return self.state

  def stop(self):
    if self._lib is not None and self._started:
      self._lib.va_stream_stop()
      self._started = False
    return self.state

  def close(self):
    if self._closed:
      return
    self.stop()
    if self._lib is not None:
      self._lib.va_shutdown()
    self._closed = True

  def __enter__(self):
    self._start()
    return self

  def __exit__(self, *exc):
    self.close()
    return False

  # --- узлы ---
  def createOscillator(self):
    return OscillatorNode(self)

  def createGain(self):
    return GainNode(self)

  def createBuffer(self, channels, length, rate):
    if channels not in (1, 2):
      raise ValueError("каналы только 1 или 2")
    if length <= 0:
      raise ValueError("длина буфера должна быть > 0")
    return AudioBuffer(length, int(rate) or self.sampleRate, channels)

  def createBufferSource(self, buffer=None):
    return AudioBufferSourceNode(self, buffer)


def create_context(**kwargs):
  """Фабрика для движка: вернуть AudioContext или None (нет библиотеки)."""
  if _load() is None and os.environ.get("VI_AUDIO_REQUIRED") == "1":
    return None
  return AudioContext(**kwargs)


# ---------------------------------------------------------------------------
# UI-звуки движка: общий контекст + короткие блипы (буферы с затуханием)
# ---------------------------------------------------------------------------

_ctx = None
_bips = {}          # name -> AudioBuffer (кэш, генерируется один раз)
_BIP_FRAMES = None  # частота блипа считается от частоты контекста

_UI_ENABLED = None  # кэш флага VI_AUDIO_UI (None — не читали)


def ui_enabled():
  """Звуки интерфейса включены? VI_AUDIO_UI=1, по умолчанию выключены."""
  global _UI_ENABLED
  if _UI_ENABLED is None:
    _UI_ENABLED = os.environ.get("VI_AUDIO_UI") == "1"
  return _UI_ENABLED


def get_context():
  """Общий ленивый AudioContext движка (один на процесс). None — тихий."""
  global _ctx
  if _ctx is None or _ctx.state == "closed":
    _ctx = AudioContext()
  return _ctx


def _make_bip(ctx, freq, seconds, decay):
  """Блип: синус с экспоненциальным затуханием, кэшируется по имени."""
  rate = ctx.sampleRate
  length = max(1, int(rate * seconds))
  buf = ctx.createBuffer(1, length, rate)
  for i in range(length):
    t = i / float(rate)
    amp = math.exp(-decay * t)
    buf._data[i] = 0.4 * amp * math.sin(2.0 * math.pi * freq * t)
  return buf


_BIPS = (
    # (имя, частота, длительность, скорость затухания)
    ("click", 880.0, 0.05, 40.0),
    ("error", 220.0, 0.16, 18.0),
    ("notify", 1320.0, 0.09, 28.0),
)


def ui_sound(name):
  """Проиграть короткий блип. Никогда не бросает исключений.

  Тихий режим (нет DLL / флаги) — просто выйти. Буфер доигрывается
  сам (C++ удаляет голос в конце) — таймеры в Python не нужны.
  """
  try:
    if not ui_enabled():
      return False
    ctx = get_context()
    if ctx is None or ctx._lib is None:
      return False
    if ctx.state == "suspended":
      ctx.resume()
    buf = _bips.get(name)
    if buf is None:
      spec = None
      for item in _BIPS:
        if item[0] == name:
          spec = item
          break
      if spec is None:
        return False
      buf = _make_bip(ctx, spec[1], spec[2], spec[3])
      _bips[name] = buf
    src = ctx.createBufferSource(buf)
    src.start()
    return True
  except Exception:  # noqa: BLE001 — звук не должен ломать взаимодействие
    return False


def shutdown():
  """Остановить поток и закрыть общий контекст (выход приложения)."""
  global _ctx, _bips, _UI_ENABLED
  try:
    if _ctx is not None:
      _ctx.close()
  except Exception:  # noqa: BLE001
    pass
  _ctx = None
  _bips = {}
  _UI_ENABLED = None
