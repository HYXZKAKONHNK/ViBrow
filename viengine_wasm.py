# -*- coding: utf-8 -*-
"""Базовый WebAssembly: парсер бинарного .wasm + интерпретатор ядра.

Подмножество MVP (решение user от 2026-12-15): целочисленные типы
i32/i64, структурированное управление (block/loop/if/br/br_table/return),
call, память (полные load/store, memory.size/grow), globals, активные
data-сегменты, экспорт функций/памяти/глобалов, start-секция.

Не поддерживается — отклоняется понятной ошибкой WasmError (вторая
волна): f32/f64, таблицы/call_indirect, импорты хоста, multi-value
blocktype, sign... нет, sign-extension (0xC0-0xC4) поддержаны.

Стабильность (решение: изолированный модуль, релиз не должно шатнуть):
  * лимит шагов на вызов — вечный цикл получает ловушку, а не зависание;
  * лимит страниц памяти (MAX_PAGES) — бюджет памяти приложения;
  * битый байт-код -> WasmError, никогда IndexError/struct.error;
  * модуль не трогает ничего в viengine: активируется только вызовом
    instantiate()/validate() со стороны JS-моста (Kilo, viengine_js.py).

Контракт для JS-моста:
    from viengine_wasm import WasmError, WasmTrap, instantiate, validate
    instance = instantiate(data)      # data: bytes | bytearray | список int
    instance.call("add", 2, 3)        # -> число (i32/i64 -> signed int)
    instance.exports["add"](2, 3)     # то же самое напрямую
    validate(data) -> bool            # никогда не бросает
"""
DEFAULT_MAX_STEPS = 5_000_000  # защита от вечного цикла на одном вызове
PAGE_SIZE = 65536              # страница памяти WASM
MAX_PAGES = 64                 # 4 MiB — потолок памяти одного модуля

_I32 = 0x7F
_I64 = 0x7E


class WasmError(Exception):
  """Ошибка парсинга/валидации/вызова модуля.

  Это не крах приложения: страница получает исключение, как в браузере
  (JS-мост Kilo превращает его в TypeError/RuntimeError).
  """


class WasmTrap(WasmError):
  """Ловушка исполнения: div/0, память за границей, unreachable,
  превышение лимита шагов, переполнение стека вызовов."""


class _Reader:
  """Байтовый читатель с проверкой границ: битый вход -> WasmError."""

  def __init__(self, data, pos=0, end=None):
    self.data = data
    self.pos = pos
    self.end = len(data) if end is None else end

  @property
  def remaining(self):
    return self.end - self.pos

  def eof(self):
    return self.pos >= self.end

  def byte(self):
    if self.pos >= self.end:
      raise WasmError("неожиданный конец модуля")
    value = self.data[self.pos]
    self.pos += 1
    return value

  def take(self, count):
    if count < 0 or self.pos + count > self.end:
      raise WasmError("неожиданный конец модуля")
    chunk = bytes(self.data[self.pos:self.pos + count])
    self.pos += count
    return chunk

  def uleb(self, limit=5):
    """Беззнаковый LEB128 (limit — максимум байт, 5 для u32)."""
    result = 0
    shift = 0
    for _ in range(limit):
      byte = self.byte()
      result |= (byte & 0x7F) << shift
      if not byte & 0x80:
        return result
      shift += 7
    raise WasmError("слишком длинный LEB128")

  def sleb(self, limit=5):
    """Знаковый LEB128 (5 для i32, 10 для i64)."""
    result = 0
    shift = 0
    byte = 0
    for _ in range(limit):
      byte = self.byte()
      result |= (byte & 0x7F) << shift
      shift += 7
      if not byte & 0x80:
        if byte & 0x40:
          result -= 1 << shift
        return result
    raise WasmError("слишком длинный LEB128")

  def name(self):
    size = self.uleb()
    if size > self.remaining:
      raise WasmError("имя длиннее остатка секции")
    raw = self.take(size)
    try:
      return raw.decode("utf-8")
    except UnicodeDecodeError:
      raise WasmError("имя не в UTF-8")

  def vec_header(self):
    """Длина вектора: каждый элемент минимум 1 байт -> ранний отсев."""
    count = self.uleb()
    if count > self.remaining:
      raise WasmError("вектор длиннее остатка секции")
    return count


def _to_bytes(source):
  """Принимаем bytes/bytearray/memoryview или список int (из JS)."""
  if isinstance(source, (bytes, bytearray, memoryview)):
    return bytes(source)
  if isinstance(source, (list, tuple)):
    try:
      return bytes(source)  # ValueError/OverflowError -> ниже в WasmError
    except (ValueError, TypeError, OverflowError):
      raise WasmError("данные модуля — не байты")
  raise WasmError("данные модуля — не байты")


# ---------------------------------------------------------------------------
# Разбор модуля: секции -> структуры
# ---------------------------------------------------------------------------

class _Limits(object):
  def __init__(self, minimum, maximum):
    self.minimum = minimum
    self.maximum = maximum


class _Global(object):
  def __init__(self, valtype, mutable, value):
    self.valtype = valtype
    self.mutable = mutable
    self.value = value


class _Export(object):
  def __init__(self, kind, index):
    self.kind = kind   # 0 func, 1 table, 2 mem, 3 global
    self.index = index


class _Func(object):
  def __init__(self, type_index, code_index=-1):
    self.type_index = type_index
    self.params = []       # список valtype
    self.results = []      # список valtype (MVP: 0 или 1)
    self.local_types = []  # типы локальных (без параметров)
    self.code = None       # список инструкций (заполняется при декодере)
    self.ctrl = {}         # open_pc -> [else_pc, end_pc]
    self.name = ""         # из name-секции/экспорта — для ошибок


class _Module(object):
  def __init__(self):
    self.types = []          # список (params, results)
    self.func_type_index = []  # типы функций по индексу функции
    self.functions = []      # список _Func (код заполняется позже)
    self.memory = None       # _Limits | None
    self.globals = []        # список _Global (init-значения)
    self.exports = {}        # имя -> _Export
    self.start = None        # индекс функции
    self.data_segments = []  # (offset: int, bytes)


def _read_limits(reader):
  flags = reader.uleb()
  if flags & ~0x01:
    raise WasmError("неподдерживаемые флаги limits")
  minimum = reader.uleb()
  maximum = reader.uleb() if flags & 0x01 else None
  if maximum is not None and maximum < minimum:
    raise WasmError("limits: maximum < minimum")
  return _Limits(minimum, maximum)


def _read_valtype(reader):
  code = reader.byte()
  if code in (_I32, _I64):
    return code
  if code in (0x7D, 0x7C):
    raise WasmError("f32/f64 не поддерживаются (вторая волна)")
  raise WasmError("неизвестный тип значения 0x%02x" % code)


def _read_const_expr(reader, expect=None):
  """Константное выражение: только i32.const/i64.const (+ end)."""
  op = reader.byte()
  if op == 0x41:
    value = reader.sleb(5)
    valtype = _I32
  elif op == 0x42:
    value = reader.sleb(10)
    valtype = _I64
  else:
    raise WasmError("неподдерживаемое init-выражение 0x%02x" % op)
  if reader.byte() != 0x0B:
    raise WasmError("init-выражение без end")
  if expect is not None and valtype != expect:
    raise WasmError("тип init-выражения не совпал")
  return value


def _parse_module(reader):
  """Парсит структуру .wasm до code-секции (тела функций — декодером)."""
  if reader.take(4) != b"\x00asm":
    raise WasmError("нет магии \\0asm")
  if reader.take(4) != b"\x01\x00\x00\x00":
    raise WasmError("поддерживается только WASM версии 1")
  module = _Module()
  last_id = 0
  while not reader.eof():
    section_id = reader.byte()
    size = reader.uleb()
    if size > reader.remaining:
      raise WasmError("секция длиннее остатка модуля")
    body = _Reader(reader.data, reader.pos, reader.pos + size)
    reader.pos += size
    if section_id == 0:
      continue  # custom (name и пр.) — пропускаем целиком
    if section_id == 12:
      # DataCount по спецификации стоит перед code; у нас не используется
      continue
    if section_id <= last_id:
      raise WasmError("секции не по порядку")
    last_id = section_id
    _parse_section(section_id, body, module)
  return module


def _parse_section(section_id, reader, module):
  if section_id == 1:  # Type
    for _ in range(reader.vec_header()):
      if reader.byte() != 0x60:
        raise WasmError("не functype")
      params = [_read_valtype(reader) for _ in range(reader.vec_header())]
      results = [_read_valtype(reader) for _ in range(reader.vec_header())]
      if len(results) > 1:
        raise WasmError("multi-value результаты не поддерживаются")
      module.types.append((params, results))
  elif section_id == 2:  # Import
    count = reader.vec_header()
    if count:
      reader.name()
      reader.name()
      raise WasmError("импорты хоста не поддерживаются (вторая волна)")
  elif section_id == 3:  # Function
    for _ in range(reader.vec_header()):
      module.func_type_index.append(reader.uleb())
  elif section_id == 4:  # Table
    raise WasmError("таблицы не поддерживаются (вторая волна)")
  elif section_id == 5:  # Memory
    if reader.vec_header():
      module.memory = _read_limits(reader)
      if reader.remaining:
        raise WasmError("несколько памятей не поддерживаются")
  elif section_id == 6:  # Global
    for _ in range(reader.vec_header()):
      valtype = _read_valtype(reader)
      mutable = reader.byte()
      if mutable not in (0, 1):
        raise WasmError("битый mutable-флаг глобала")
      module.globals.append(
          _Global(valtype, mutable, _read_const_expr(reader, valtype)))
  elif section_id == 7:  # Export
    for _ in range(reader.vec_header()):
      name = reader.name()
      kind = reader.byte()
      index = reader.uleb()
      if kind > 3:
        raise WasmError("экспорт вида %d не поддерживается" % kind)
      if name in module.exports:
        raise WasmError("дублирующийся экспорт %r" % name)
      module.exports[name] = _Export(kind, index)
  elif section_id == 8:  # Start
    module.start = reader.uleb()
  elif section_id == 9:  # Element
    raise WasmError("таблицы/элементы не поддерживаются (вторая волна)")
  elif section_id == 10:  # Code
    _parse_code(reader, module)
  elif section_id == 11:  # Data
    _parse_data(reader, module)
  else:
    raise WasmError("неизвестная секция %d" % section_id)


def _parse_code(reader, module):
  count = reader.vec_header()
  if count != len(module.func_type_index):
    raise WasmError("code и function секции разной длины")
  module.functions = []
  for type_index in module.func_type_index:
    if type_index >= len(module.types):
      raise WasmError("нет типа функции #%d" % type_index)
    module.functions.append(_Func(type_index))
  for func in module.functions:
    body_size = reader.uleb()
    if body_size > reader.remaining:
      raise WasmError("тело функции длиннее остатка")
    body = _Reader(reader.data, reader.pos, reader.pos + body_size)
    reader.pos += body_size
    func.params, func.results = module.types[func.type_index]
    for _ in range(body.vec_header()):
      repeats = body.uleb()
      valtype = _read_valtype(body)
      func.local_types.extend([valtype] * repeats)
    _decode_body(body, func)


def _parse_data(reader, module):
  for _ in range(reader.vec_header()):
    flags = reader.uleb()
    if flags != 0:
      raise WasmError("поддерживаются только активные data-сегменты (флаг 0)")
    offset = _read_const_expr(reader, _I32)
    size = reader.uleb()
    if size > reader.remaining:
      raise WasmError("data-сегмент длиннее остатка")
    module.data_segments.append((offset & 0xFFFFFFFF, reader.take(size)))


# ---------------------------------------------------------------------------
# Декодер тел функций: байты -> плоский список инструкций + карта переходов
# ---------------------------------------------------------------------------

def _read_blocktype(reader):
  """blocktype: пусто / один результат; float и multi-value -> ошибка."""
  value = reader.sleb(10)
  if value == -64:         # 0x40: sleb со знаковым битом -> -64, не +64
    return None
  if value == -1:          # 0x7F i32
    return _I32
  if value == -2:          # 0x7E i64
    return _I64
  if value in (-3, -4):    # 0x7D f32 / 0x7C f64
    raise WasmError("f32/f64 не поддерживаются (вторая волна)")
  raise WasmError("multi-value blocktype не поддерживаются")


def _decode_body(reader, func):
  """Тело функции -> [(opcode, ...immediates)], карта func.ctrl.

  func.ctrl[index_открытия] = [index_else или None, index_end]:
  бранчи ищут парный end заранее, на лету ничего не вычисляется —
  битый модуль получает WasmError при декодировании, а не при исполнении.
  """
  instrs = []
  open_stack = []          # (index инструкции block/loop/if, opcode)
  func.ctrl = {}
  func.else_end = {}       # index else -> index его end (для if/else)
  while True:
    index = len(instrs)
    op = reader.byte()
    if op in (0x02, 0x03, 0x04):  # block / loop / if
      blocktype = _read_blocktype(reader)
      func.ctrl[index] = [None, None]
      open_stack.append((index, op))
      instrs.append((op, blocktype))
    elif op == 0x05:              # else
      if not open_stack or open_stack[-1][1] != 0x04:
        raise WasmError("else вне if")
      open_index = open_stack[-1][0]
      if func.ctrl[open_index][0] is not None:
        raise WasmError("два else в одном if")
      func.ctrl[open_index][0] = index
      instrs.append((op,))
    elif op == 0x0B:              # end
      instrs.append((op,))
      if open_stack:
        open_index, _open_op = open_stack.pop()
        end_index = index
        func.ctrl[open_index][1] = end_index
        else_index = func.ctrl[open_index][0]
        if else_index is not None:
          func.else_end[else_index] = end_index
      else:
        if not reader.eof():
          raise WasmError("мусор после end функции")
        break
    elif op in (0x00, 0x01, 0x0F, 0x1A, 0x1B):
      # unreachable, nop, return, drop, select
      instrs.append((op,))
    elif op in (0x0C, 0x0D):      # br / br_if
      instrs.append((op, reader.uleb()))
    elif op == 0x0E:              # br_table
      labels = [reader.uleb() for _ in range(reader.vec_header())]
      instrs.append((op, labels, reader.uleb()))
    elif op == 0x10:              # call
      instrs.append((op, reader.uleb()))
    elif op == 0x11:
      raise WasmError("call_indirect/таблицы не поддерживаются (вторая волна)")
    elif 0x20 <= op <= 0x24:      # local.get/set/tee, global.get/set
      instrs.append((op, reader.uleb()))
    elif 0x28 <= op <= 0x3E:      # load/store всех ширин + memarg
      if op in (0x2A, 0x2B, 0x38, 0x39):
        # 0x2A/0x2B — f32/f64.load, 0x38/0x39 — f32/f64.store
        raise WasmError("f32/f64 не поддерживаются (вторая волна)")
      reader.uleb()               # align — у нас байтовая память, не важен
      instrs.append((op, reader.uleb()))
    elif op in (0x3F, 0x40):      # memory.size / memory.grow
      if reader.uleb() != 0:
        raise WasmError("несколько памятей не поддерживаются")
      instrs.append((op,))
    elif op == 0x41:              # i32.const
      instrs.append((op, reader.sleb(5)))
    elif op == 0x42:              # i64.const
      instrs.append((op, reader.sleb(10)))
    elif op in (0x43, 0x44):
      raise WasmError("f32/f64 не поддерживаются (вторая волна)")
    elif 0x45 <= op <= 0x8A:
      if 0x5B <= op <= 0x66:
        # 0x5B-0x66 — сравнения f32/f64 (таблица спецификации), не целые
        raise WasmError("f32/f64 не поддерживаются (вторая волна)")
      instrs.append((op,))
    elif op in (0xA7, 0xAC, 0xAD):
      # i32.wrap_i64, i64.extend_i32_s/u — целочисленные, поддержаны
      instrs.append((op,))
    elif 0xC0 <= op <= 0xC4:      # sign-extension: i32.extend8_s и т.п.
      instrs.append((op,))
    elif 0x8B <= op <= 0xBF:      # всякая float-арифметика/конверсии
      raise WasmError("f32/f64 не поддерживаются (вторая волна)")
    elif op in (0xD0, 0xD1, 0xD2):
      raise WasmError("reference types не поддерживаются")
    elif op in (0xFD, 0xFE):
      raise WasmError("SIMD/threads не поддерживаются")
    else:
      raise WasmError("неизвестный опкод 0x%02x" % op)
  func.code = instrs


# ---------------------------------------------------------------------------
# Интерпретатор: исполнение декодированных инструкций
# ---------------------------------------------------------------------------

MAX_CALL_DEPTH = 2048   # потолок стека вызовов -> ловушка, не зависание
MAX_STACK_SIZE = 16384  # потолок стека значений/блоков одного вызова

_M32 = 0xFFFFFFFF
_M64 = 0xFFFFFFFFFFFFFFFF

# load: op -> (байты, знаковый) — таблица по спецификации
_LOAD = {
  0x28: (4, True), 0x29: (8, True),
  0x2C: (1, True), 0x2D: (1, False), 0x2E: (2, True), 0x2F: (2, False),
  0x30: (1, True), 0x31: (1, False), 0x32: (2, True), 0x33: (2, False),
  0x34: (4, True), 0x35: (4, False),
}
# store: op -> байты
_STORE = {0x36: 4, 0x37: 8, 0x3A: 1, 0x3B: 2, 0x3C: 1, 0x3D: 2, 0x3E: 4}


def _i32(value):
  """Нормализация к знаковому 32-бит — инвариант стека."""
  value &= _M32
  return value - 0x100000000 if value >= 0x80000000 else value


def _i64(value):
  value &= _M64
  return value - 0x10000000000000000 if value >= 0x8000000000000000 else value


def _div_s(a, b, bits):
  """Деление с усечением к нулю (Python // — вниз, нам не подходит)."""
  if b == 0:
    raise WasmTrap("деление на ноль")
  if a == -(1 << (bits - 1)) and b == -1:
    raise WasmTrap("переполнение при делении")
  quot = abs(a) // abs(b)
  return -quot if (a < 0) != (b < 0) else quot


def _rem_s(a, b, bits):
  if b == 0:
    raise WasmTrap("деление на ноль")
  if a == -(1 << (bits - 1)) and b == -1:
    return 0
  rem = abs(a) % abs(b)
  return -rem if a < 0 else rem


def _rot(value, count, bits, left):
  mask = (1 << bits) - 1
  value &= mask
  if count == 0:
    return value
  if left:
    return ((value << count) | (value >> (bits - count))) & mask
  return ((value >> count) | (value << (bits - count))) & mask


class _MemoryExport(object):
  """Экспорт памяти: буфер живой, растёт вместе с memory.grow."""

  def __init__(self, instance):
    self._inst = instance

  @property
  def buffer(self):
    return self._inst.memory

  @property
  def size(self):
    return len(self._inst.memory) // PAGE_SIZE

  def grow(self, delta):
    return self._inst._grow(delta)


class _GlobalExport(object):
  """Экспорт глобала: .value читает/пишет (запись — только mutable)."""

  def __init__(self, instance, index):
    self._inst = instance
    self._index = index

  @property
  def value(self):
    return self._inst._globals[self._index]

  @value.setter
  def value(self, raw):
    info = self._inst.module.globals[self._index]
    if not info.mutable:
      raise WasmError("глобал #%d только для чтения" % self._index)
    self._inst._globals[self._index] = (
        _i32(raw) if info.valtype == _I32 else _i64(raw))


class Instance(object):
  """Исполняемый экземпляр модуля: память, глобалы, экспорт-функции."""

  def __init__(self, module, max_steps=DEFAULT_MAX_STEPS):
    self.module = module
    self.max_steps = max_steps
    self.has_memory = module.memory is not None
    pages = module.memory.minimum if self.has_memory else 0
    if pages > MAX_PAGES:
      raise WasmError("память модуля %d страниц > лимита %d"
                      % (pages, MAX_PAGES))
    self.memory = bytearray(pages * PAGE_SIZE)
    self._globals = []
    for info in module.globals:
      value = _i32(info.value) if info.valtype == _I32 else _i64(info.value)
      self._globals.append(value)
    for offset, blob in module.data_segments:
      end = offset + len(blob)
      if end > len(self.memory):
        raise WasmError("data-сегмент [%d:%d] вне памяти" % (offset, end))
      self.memory[offset:end] = blob
    self.exports = {}
    for name, exp in module.exports.items():
      if exp.kind == 0:
        if exp.index >= len(module.functions):
          raise WasmError("экспорт %r: нет функции #%d" % (name, exp.index))
        self.exports[name] = self._bind(module.functions[exp.index])
      elif exp.kind == 2:
        self.exports[name] = _MemoryExport(self)
      elif exp.kind == 3:
        if exp.index >= len(self._globals):
          raise WasmError("экспорт %r: нет глобала #%d" % (name, exp.index))
        self.exports[name] = _GlobalExport(self, exp.index)
      else:
        raise WasmError("экспорт таблицы %r не поддерживается" % name)
    if module.start is not None:
      if module.start >= len(module.functions):
        raise WasmError("start-функции #%d нет" % module.start)
      self._run(module.functions[module.start], [])

  def _grow(self, delta):
    """memory.grow: старое число страниц или -1 (лимит страниц/модуля)."""
    if not self.has_memory:
      raise WasmError("память не объявлена")
    delta = delta & _M32
    old = len(self.memory) // PAGE_SIZE
    limit = MAX_PAGES
    if self.module.memory.maximum is not None:
      limit = min(limit, self.module.memory.maximum)
    if old + delta > limit:
      return -1
    self.memory.extend(b"\x00" * (delta * PAGE_SIZE))
    return old

  def _bind(self, func):
    def invoke(*args):
      return self._run(func, args)
    return invoke

  def call(self, name, *args):
    """Вызов экспорта по имени — контракт для JS-моста."""
    invoke = self.exports.get(name)
    if not callable(invoke):
      raise WasmError("нет экспорта-функции %r" % name)
    return invoke(*args)

  def _run(self, func, args):
    """Один полный вызов: главный цикл по кадрам, без рекурсии Python."""
    if len(args) != len(func.params):
      raise WasmError("функция ждёт %d аргументов, получено %d"
                      % (len(func.params), len(args)))
    values = []      # стек значений (общий для всех кадров)
    controls = []    # стек блоков: [kind, base, arity, start, end, else]
    frames = []      # стек кадров: [func, pc, locals, base, ctrl_base]
    module = self.module
    max_steps = self.max_steps
    steps = 0
    frame = None

    def push_func(callee, call_args):
      if len(frames) >= MAX_CALL_DEPTH:
        raise WasmTrap("переполнение стека вызовов (глубина %d)"
                       % MAX_CALL_DEPTH)
      locals_ = list(call_args) + [0] * len(callee.local_types)
      base = len(values)
      # kind=3 — метка функции; end = последняя инструкция (её финальный end)
      controls.append([3, base, len(callee.results), 0,
                       len(callee.code) - 1, None])
      frames.append([callee, 0, locals_, base, len(controls) - 1])

    def branch(depth):
      """br: True — возврат из функции (кадр выброшен)."""
      idx = len(controls) - 1 - depth
      if idx < 0 or idx < frame[4]:
        raise WasmError("br глубже вложенности блоков")
      ctrl = controls[idx]
      # у loop метка без результатов (MVP), у block/if/function — с результатом
      label_arity = 0 if ctrl[0] == 1 else ctrl[2]
      saved = None
      if label_arity:
        if not values:
          raise WasmError("br без значения результата")
        saved = values.pop()
      del controls[idx + 1:]
      del values[ctrl[1]:]
      if saved is not None:
        values.append(saved)
      if ctrl[0] == 1:            # loop — прыжок на начало тела
        frame[1] = ctrl[3] + 1
        return False
      del controls[idx:]
      if ctrl[0] == 3:            # метка функции — возврат
        frames.pop()
        return True
      frame[1] = ctrl[4] + 1      # block/if — на инструкцию после end
      return False

    def pop_value():
      if not values:
        raise WasmError("пустой стек значений")
      return values.pop()

    def pop_pair():
      if len(values) < 2:
        raise WasmError("пустой стек значений")
      b = values.pop()
      a = values.pop()
      return a, b

    push_func(func, args)

    while frames:
      frame = frames[-1]
      current = frame[0]
      code = current.code
      pc = frame[1]
      if pc < 0 or pc >= len(code):
        raise WasmError("вышли за конец тела функции")
      instr = code[pc]
      op = instr[0]
      steps += 1
      if steps > max_steps:
        raise WasmTrap("превышен лимит шагов (%d)" % max_steps)
      if len(values) > MAX_STACK_SIZE:
        raise WasmTrap("переполнение стека значений")
      if len(controls) > MAX_STACK_SIZE:
        raise WasmTrap("переполнение стека блоков")
      frame[1] = pc + 1          # по умолчанию — следующая инструкция

      if op == 0x00:             # unreachable
        raise WasmTrap("unreachable")
      elif op == 0x01:           # nop
        pass
      elif op == 0x02:           # block
        controls.append([0, len(values), 1 if instr[1] else 0,
                         pc, current.ctrl[pc][1], None])
      elif op == 0x03:           # loop
        controls.append([1, len(values), 1 if instr[1] else 0,
                         pc, current.ctrl[pc][1], None])
      elif op == 0x04:           # if
        cond = pop_value()
        else_pc = current.ctrl[pc][0]
        end_pc = current.ctrl[pc][1]
        controls.append([2, len(values), 1 if instr[1] else 0,
                         pc, end_pc, else_pc])
        if cond == 0:
          if else_pc is None:
            controls.pop()
            if instr[1]:
              raise WasmError("if с результатом требует else")
            frame[1] = end_pc + 1
          else:
            frame[1] = else_pc + 1
      elif op == 0x05:           # else — then дошёл до конца -> к end
        if not controls:
          raise WasmError("else без if")
        frame[1] = controls[-1][4]
      elif op == 0x0B:           # end
        if not controls:
          raise WasmError("end без блока")
        ctrl = controls.pop()
        base, arity = ctrl[1], ctrl[2]
        if len(values) < base + arity:
          raise WasmError("нет результата блока")
        if arity:
          saved = values[base]
          del values[base:]
          values.append(saved)
        else:
          del values[base:]
        if ctrl[0] == 3:         # финальный end тела — возврат
          frames.pop()
          continue
      elif op == 0x0C:           # br
        if branch(instr[1]):
          continue
      elif op == 0x0D:           # br_if
        if pop_value() and branch(instr[1]):
          continue
      elif op == 0x0E:           # br_table
        index = pop_value()
        labels, default = instr[1], instr[2]
        target = labels[index] if 0 <= index < len(labels) else default
        if branch(target):
          continue
      elif op == 0x0F:           # return
        base = frame[3]
        arity = len(current.results)
        if len(values) < base + arity:
          raise WasmError("нет значения возврата")
        if arity:
          saved = values[base]
          del values[base:]
          values.append(saved)
        else:
          del values[base:]
        del controls[frame[4]:]
        frames.pop()
        continue
      elif op == 0x10:           # call
        index = instr[1]
        if index >= len(module.functions):
          raise WasmError("нет функции #%d" % index)
        callee = module.functions[index]
        count = len(callee.params)
        if len(values) - frame[3] < count:
          raise WasmError("не хватает аргументов вызова")
        if count:
          call_args = values[len(values) - count:]
          del values[len(values) - count:]
        else:
          call_args = []
        push_func(callee, call_args)
      elif op == 0x1A:           # drop
        if len(values) <= frame[3]:
          raise WasmError("drop пустого стека")
        values.pop()
      elif op == 0x1B:           # select
        if len(values) - frame[3] < 3:
          raise WasmError("select: не хватает значений")
        c = values.pop()
        b = values.pop()
        a = values.pop()
        values.append(a if c != 0 else b)
      elif 0x20 <= op <= 0x24:   # local/global: get/set/tee
        index = instr[1]
        if op != 0x23 and op != 0x24 and index >= len(frame[2]):
          raise WasmError("нет локальной #%d" % index)
        if op == 0x20:
          values.append(frame[2][index])
        elif op == 0x21:
          frame[2][index] = pop_value()
        elif op == 0x22:
          if not values:
            raise WasmError("пустой стек значений")
          frame[2][index] = values[-1]
        elif op == 0x23:         # global.get
          if index >= len(self._globals):
            raise WasmError("нет глобала #%d" % index)
          values.append(self._globals[index])
        else:                    # global.set
          if index >= len(self._globals):
            raise WasmError("нет глобала #%d" % index)
          if not module.globals[index].mutable:
            raise WasmError("глобал #%d только для чтения" % index)
          info = module.globals[index]
          raw = pop_value()
          self._globals[index] = (
              _i32(raw) if info.valtype == _I32 else _i64(raw))

      elif 0x28 <= op <= 0x40:   # память: load/store/size/grow
        if op in (0x3F, 0x40):   # memory.size / memory.grow (без memarg)
          if op == 0x3F:
            if not self.has_memory:
              raise WasmError("память не объявлена")
            values.append(len(self.memory) // PAGE_SIZE)
          else:
            values.append(self._grow(pop_value()))
        else:
          offset = instr[1]
          if op in _STORE:
            n = _STORE[op]
            if not values:
              raise WasmError("нет адреса для store")
            address = values.pop() & _M32
            raw = pop_value() & ((1 << (n * 8)) - 1)
            ea = address + offset
            if ea + n > len(self.memory):
              raise WasmTrap("запись памяти за границей (адрес %d)" % ea)
            self.memory[ea:ea + n] = raw.to_bytes(n, "little")
          else:
            spec = _LOAD.get(op)
            if spec is None:
              # float load сюда попадает только если декодер пропустил
              raise WasmError("неподдерживаемая инструкция 0x%02x" % op)
            n, signed = spec
            if not values:
              raise WasmError("нет адреса для load")
            address = values.pop() & _M32
            ea = address + offset
            if ea + n > len(self.memory):
              raise WasmTrap("чтение памяти за границей (адрес %d)" % ea)
            values.append(int.from_bytes(
                self.memory[ea:ea + n], "little", signed=signed))
      elif op == 0x41:           # i32.const
        values.append(_i32(instr[1]))
      elif op == 0x42:           # i64.const
        values.append(_i64(instr[1]))
      elif op == 0x45:           # i32.eqz
        values.append(1 if pop_value() == 0 else 0)
      elif 0x46 <= op <= 0x4F:   # i32: eq/ne/lt/gt/le/ge (s и u)
        a, b = pop_pair()
        if op == 0x46:
          flag = a == b
        elif op == 0x47:
          flag = a != b
        elif op == 0x48:
          flag = a < b
        elif op == 0x49:
          flag = (a & _M32) < (b & _M32)
        elif op == 0x4A:
          flag = a > b
        elif op == 0x4B:
          flag = (a & _M32) > (b & _M32)
        elif op == 0x4C:
          flag = a <= b
        elif op == 0x4D:
          flag = (a & _M32) <= (b & _M32)
        elif op == 0x4E:
          flag = a >= b
        else:
          flag = (a & _M32) >= (b & _M32)
        values.append(1 if flag else 0)
      elif op == 0x50:           # i64.eqz
        values.append(1 if pop_value() == 0 else 0)
      elif 0x51 <= op <= 0x5A:   # i64: eq/ne/lt/gt/le/ge (s и u)
        a, b = pop_pair()
        if op == 0x51:
          flag = a == b
        elif op == 0x52:
          flag = a != b
        elif op == 0x53:
          flag = a < b
        elif op == 0x54:
          flag = (a & _M64) < (b & _M64)
        elif op == 0x55:
          flag = a > b
        elif op == 0x56:
          flag = (a & _M64) > (b & _M64)
        elif op == 0x57:
          flag = a <= b
        elif op == 0x58:
          flag = (a & _M64) <= (b & _M64)
        elif op == 0x59:
          flag = a >= b
        else:
          flag = (a & _M64) >= (b & _M64)
        values.append(1 if flag else 0)

      elif 0x67 <= op <= 0x78:   # i32: clz..rotr
        if op == 0x67:           # clz
          v = pop_value() & _M32
          values.append(32 - v.bit_length() if v else 32)
        elif op == 0x68:         # ctz
          v = pop_value() & _M32
          values.append((v & -v).bit_length() - 1 if v else 32)
        elif op == 0x69:         # popcnt
          values.append(bin(pop_value() & _M32).count("1"))
        elif op in (0x6A, 0x6B, 0x6C):
          a, b = pop_pair()
          if op == 0x6A:
            values.append(_i32(a + b))
          elif op == 0x6B:
            values.append(_i32(a - b))
          else:
            values.append(_i32(a * b))
        elif op in (0x6D, 0x6E, 0x6F, 0x70):
          a, b = pop_pair()
          if op == 0x6D:
            values.append(_div_s(a, b, 32))
          elif op == 0x6E:
            divisor = b & _M32
            if divisor == 0:
              raise WasmTrap("деление на ноль")
            values.append(_i32((a & _M32) // divisor))
          elif op == 0x6F:
            values.append(_rem_s(a, b, 32))
          else:
            divisor = b & _M32
            if divisor == 0:
              raise WasmTrap("деление на ноль")
            values.append(_i32((a & _M32) % divisor))
        elif op in (0x71, 0x72, 0x73):
          a, b = pop_pair()
          if op == 0x71:
            values.append(_i32(a & b))
          elif op == 0x72:
            values.append(_i32(a | b))
          else:
            values.append(_i32(a ^ b))
        else:                    # 0x74..0x78 shl/shr_s/shr_u/rotl/rotr
          a, b = pop_pair()
          count = b & 31
          if op == 0x74:
            values.append(_i32(a << count))
          elif op == 0x75:
            values.append(_i32(a >> count))
          elif op == 0x76:
            values.append(_i32((a & _M32) >> count))
          elif op == 0x77:
            values.append(_i32(_rot(a, count, 32, True)))
          else:
            values.append(_i32(_rot(a, count, 32, False)))
      elif 0x79 <= op <= 0x8A:   # i64: clz..rotr
        if op == 0x79:           # clz
          v = pop_value() & _M64
          values.append(64 - v.bit_length() if v else 64)
        elif op == 0x7A:         # ctz
          v = pop_value() & _M64
          values.append((v & -v).bit_length() - 1 if v else 64)
        elif op == 0x7B:         # popcnt
          values.append(bin(pop_value() & _M64).count("1"))
        elif op in (0x7C, 0x7D, 0x7E):
          a, b = pop_pair()
          if op == 0x7C:
            values.append(_i64(a + b))
          elif op == 0x7D:
            values.append(_i64(a - b))
          else:
            values.append(_i64(a * b))
        elif op in (0x7F, 0x80, 0x81, 0x82):
          a, b = pop_pair()
          if op == 0x7F:
            values.append(_div_s(a, b, 64))
          elif op == 0x80:
            divisor = b & _M64
            if divisor == 0:
              raise WasmTrap("деление на ноль")
            values.append(_i64((a & _M64) // divisor))
          elif op == 0x81:
            values.append(_rem_s(a, b, 64))
          else:
            divisor = b & _M64
            if divisor == 0:
              raise WasmTrap("деление на ноль")
            values.append(_i64((a & _M64) % divisor))
        elif op in (0x83, 0x84, 0x85):
          a, b = pop_pair()
          if op == 0x83:
            values.append(_i64(a & b))
          elif op == 0x84:
            values.append(_i64(a | b))
          else:
            values.append(_i64(a ^ b))
        else:                    # 0x86..0x8A shl/shr_s/shr_u/rotl/rotr
          a, b = pop_pair()
          count = b & 63
          if op == 0x86:
            values.append(_i64(a << count))
          elif op == 0x87:
            values.append(_i64(a >> count))
          elif op == 0x88:
            values.append(_i64((a & _M64) >> count))
          elif op == 0x89:
            values.append(_i64(_rot(a, count, 64, True)))
          else:
            values.append(_i64(_rot(a, count, 64, False)))
      elif op == 0xA7:           # i32.wrap_i64
        values.append(_i32(pop_value()))
      elif op in (0xAC, 0xAD):   # i64.extend_i32_s / _u
        v = pop_value()
        values.append(_i64(v if op == 0xAC else (v & _M32)))
      elif 0xC0 <= op <= 0xC4:   # sign-extension: extend8/16/32_s
        v = pop_value()
        if op in (0xC0, 0xC2):   # extend8_s
          v &= 0xFF
          values.append(v - 0x100 if v >= 0x80 else v)
        elif op in (0xC1, 0xC3): # extend16_s
          v &= 0xFFFF
          values.append(v - 0x10000 if v >= 0x8000 else v)
        else:                    # 0xC4 i64.extend32_s
          v &= _M32
          values.append(v - 0x100000000 if v >= 0x80000000 else v)
      else:
        # сюда попадают float-опкоды, если декодер их пропустил
        raise WasmError("неподдерживаемая инструкция 0x%02x" % op)

    # верхнеуровневый вызов завершён
    if func.results:
      if not values:
        raise WasmError("нет результата функции")
      return values.pop()
    return None


def instantiate(source, max_steps=DEFAULT_MAX_STEPS):
  """Разобрать .wasm и создать экземпляр (запускает start-секцию).

  source: bytes | bytearray | memoryview | список int.
  Ошибки парсинга/валидации -> WasmError, ловушки исполнения -> WasmTrap
  (подкласс WasmError).
  """
  data = _to_bytes(source)
  module = _parse_module(_Reader(data))
  return Instance(module, max_steps)


def validate(source):
  """True, если модуль разбирается целиком. Никогда не бросает исключений."""
  try:
    data = _to_bytes(source)
    _parse_module(_Reader(data))
    return True
  except WasmError:
    return False
  except Exception:
    # контракт для JS-моста: validate() обязан вернуть bool в любом случае
    return False

