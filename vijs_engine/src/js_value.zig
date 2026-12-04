const std = @import("std");

/// JsValue — любое значение JavaScript, упакованное в 64 бита.
/// Это ядро движка. Никаких аллокаций, никаких указателей на тип.
/// Просто один u64, который можно копировать, сравнивать, передавать.
pub const JsValue = u64;

// ─────────────────────────────────────────────────────────────
// Константы для упаковки
// ─────────────────────────────────────────────────────────────

/// "Тихий" NaN (Quiet NaN) — базовая метка для всех нечисловых значений.
/// Экспонента = 0x7FF (все единицы), старший бит мантиссы = 1.
const QNAN: u64 = 0x7FF8_0000_0000_0000;

/// Сдвиг для тегов типов (биты 51-48)
const TAG_SHIFT: u6 = 48;

/// Маска для извлечения 48-битной полезной нагрузки (указателя)
const PAYLOAD_MASK: u64 = 0x0000_FFFF_FFFF_FFFF;

/// Маска для извлечения тега типа (биты 51-48)
const TAG_MASK: u64 = 0x000F_0000_0000_0000;

// ─────────────────────────────────────────────────────────────
// Теги типов
// ─────────────────────────────────────────────────────────────

const Tag = enum(u4) {
    number = 0,      // обычное число (не использует NaN-пространство)
    undefined = 1,   // JS undefined
    null = 2,        // JS null
    boolean_false = 3,
    boolean_true = 4,
    js_nan = 5,      // результат 0/0, NaN
    object = 6,      // указатель на объект (48 бит)
    string = 7,      // указатель на строку (48 бит)
    closure = 8,     // замыкание function — (code_ptr, env_ptr)
    // 9-15 зарезервированы для будущих типов:
    // symbol, array, date и т.д.
};

// ─────────────────────────────────────────────────────────────
// Предопределённые значения (константы времени компиляции)
// ─────────────────────────────────────────────────────────────

pub const UNDEFINED: JsValue = QNAN | (@as(u64, @intFromEnum(Tag.undefined)) << TAG_SHIFT);
pub const NULL: JsValue      = QNAN | (@as(u64, @intFromEnum(Tag.null)) << TAG_SHIFT);
pub const FALSE: JsValue     = QNAN | (@as(u64, @intFromEnum(Tag.boolean_false)) << TAG_SHIFT);
pub const TRUE: JsValue      = QNAN | (@as(u64, @intFromEnum(Tag.boolean_true)) << TAG_SHIFT);
pub const JS_NAN: JsValue    = QNAN | (@as(u64, @intFromEnum(Tag.js_nan)) << TAG_SHIFT);

// ─────────────────────────────────────────────────────────────
// Конструкторы (создание JsValue)
// ─────────────────────────────────────────────────────────────

/// Создать JsValue из числа f64.
/// Если число — NaN, возвращаем канонический JS_NAN.
pub fn fromNumber(n: f64) JsValue {
    // Если это NaN, используем нашу каноническую метку
    if (std.math.isNan(n)) {
        return JS_NAN;
    }
    // Иначе просто переинтерпретируем биты f64 как u64
    return @as(u64, @bitCast(n));
}

/// Создать JsValue из булева значения
pub fn fromBool(b: bool) JsValue {
    return if (b) TRUE else FALSE;
}

/// Создать JsValue из указателя на объект
pub fn fromObject(ptr: *anyopaque) JsValue {
    const addr: u64 = @intFromPtr(ptr);
    // Убеждаемся, что указатель помещается в 48 бит
    std.debug.assert(addr <= PAYLOAD_MASK);
    return QNAN | (@as(u64, @intFromEnum(Tag.object)) << TAG_SHIFT) | addr;
}

/// Создать JsValue из указателя на заголовок boxed-строки.
pub fn fromString(ptr: *anyopaque) JsValue {
    const addr: u64 = @intFromPtr(ptr);
    std.debug.assert(addr <= PAYLOAD_MASK);
    return QNAN | (@as(u64, @intFromEnum(Tag.string)) << TAG_SHIFT) | addr;
}

/// Создать JsValue из замыкания (function-объект VM)
pub fn fromClosure(ptr: *anyopaque) JsValue {
    const addr: u64 = @intFromPtr(ptr);
    std.debug.assert(addr <= PAYLOAD_MASK);
    return QNAN | (@as(u64, @intFromEnum(Tag.closure)) << TAG_SHIFT) | addr;
}

// ─────────────────────────────────────────────────────────────
// Проверки типа (очень быстрые — побитовые операции)
// ─────────────────────────────────────────────────────────────

/// Проверить, лежит ли значение в NaN-пространстве (не-chrome QNaN).
/// true — это tagged-значение; false — обычное f64 (число/inf).
fn isQNaN(v: JsValue) bool {
    // Экспонента = all ones и мантисса != 0 → NaN (тихий или сигнальный).
    const exponent = (v >> 52) & 0x7FF;
    if (exponent != 0x7FF) return false;
    const mantissa = v & 0x000F_FFFF_FFFF_FFFF;
    return mantissa != 0;
}

/// Получить тег типа из JsValue
pub fn getTag(v: JsValue) Tag {
    // Обычные числа и ±Infinity не лежат в NaN-пространстве
    if (!isQNaN(v)) return .number;
    // Поле тега (биты 51-48) пересекается с маркером QNAN (бит 51 = 1,
    // см. QNAN = 0x7FF8_...), поэтому в ХРАНИМОМ значении тег всегда
    // выглядит как (8 | tag): undefined=9, null=10, …, closure=8.
    // Раньше здесь читался «сырой» тег и всё, кроме числового 0,
    // проваливалось в else → .js_nan (объекты/строки/замыкания в VM
    // не опознавались). Декодируем обратно по карте 8|tag.
    const tag_bits: u4 = @truncate((v & TAG_MASK) >> TAG_SHIFT);
    // Тег 0 не может встретиться (это «сырой» машинный NaN без метки);
    // 8-15 — единственная область, куда попадают валидные 8|tag.
    return switch (tag_bits) {
        8 => .closure, // 8|8
        9 => .undefined, // 8|1
        10 => .null, // 8|2
        11 => .boolean_false, // 8|3
        12 => .boolean_true, // 8|4
        13 => .js_nan, // 8|5
        14 => .object, // 8|6
        15 => .string, // 8|7
        else => .js_nan, // мусорное поле тега — не паникуем
    };
}

/// Является ли значение числом?
pub fn isNumber(v: JsValue) bool {
    return getTag(v) == .number;
}

/// Является ли значение undefined?
pub fn isUndefined(v: JsValue) bool {
    return v == UNDEFINED;
}

/// Является ли значение null?
pub fn isNull(v: JsValue) bool {
    return v == NULL;
}

/// Является ли значение булевым?
pub fn isBool(v: JsValue) bool {
    return v == TRUE or v == FALSE;
}

/// Является ли значение объектом?
pub fn isObject(v: JsValue) bool {
    return getTag(v) == .object;
}

/// Является ли значение строкой?
pub fn isString(v: JsValue) bool {
    return getTag(v) == .string;
}

/// Является ли значение замыканием (вызываемой функцией)?
pub fn isClosure(v: JsValue) bool {
    return getTag(v) == .closure;
}

/// Получить указатель на замыкание
pub fn getClosurePtr(v: JsValue) *anyopaque {
    std.debug.assert(isClosure(v));
    const addr = v & PAYLOAD_MASK;
    // @truncate: на 32-bit целях usize короче u64; адрес указателя
    // в 32-bit системе занимает младшие 32 бита, старшие всегда 0.
    return @as(*anyopaque, @ptrFromInt(@as(usize, @truncate(addr))));
}

/// Является ли значение null или undefined? (для == в JS)
pub fn isNullOrUndefined(v: JsValue) bool {
    return v == NULL or v == UNDEFINED;
}

// ─────────────────────────────────────────────────────────────
// Извлечение значений (распаковка)
// ─────────────────────────────────────────────────────────────

/// Получить число f64 из JsValue.
/// Вызывать только если isNumber(v) == true.
pub fn getNumber(v: JsValue) f64 {
    std.debug.assert(isNumber(v));
    return @as(f64, @bitCast(v));
}

/// Получить булево значение
pub fn getBool(v: JsValue) bool {
    std.debug.assert(isBool(v));
    return v == TRUE;
}

/// Получить указатель на объект
pub fn getObjectPtr(v: JsValue) *anyopaque {
    std.debug.assert(isObject(v));
    const addr = v & PAYLOAD_MASK;
    return @as(*anyopaque, @ptrFromInt(@as(usize, @truncate(addr))));
}

/// Получить указатель на строку
pub fn getStringPtr(v: JsValue) *anyopaque {
    std.debug.assert(isString(v));
    const addr = v & PAYLOAD_MASK;
    return @as(*anyopaque, @ptrFromInt(@as(usize, @truncate(addr))));
}

// ─────────────────────────────────────────────────────────────
// Доступ к упакованным строкам.
//   Boxed-строка: payload — указатель на заголовок { len, ptr }.
//   Inline-строка (≤5 байт): текст лежит прямо в мантиссе
//   NaN-boxed значения (биты 47..0 = [len:3][bytes…]), без heap;
//   побитовое сравнение таких строк корректно (=== за O(1)).
// ─────────────────────────────────────────────────────────────

pub const StrHeader = struct {
    len: usize,
    ptr: [*]const u8,
};

/// Собрать inline-строку (len ≤ 5) из текста. null — если не влезают.
/// ОТКЛЮЧЕНО (см. isInline): биты длины 47-45 пересекаются с битами
/// 48-битного указателя, поэтому такая строка неотличима от boxed.
pub fn inlineString(text: []const u8) ?JsValue {
    _ = text;
    return null;
}

fn isInline(v: JsValue) bool {
    // Все строки в VM — boxed (vm.intern → StrHeader): определение inline
    // по битам 47-45 ненадёжно (адреса ≥ 2^45 реальны на Linux/macOS),
    // поэтому всегда считаем строку boxed и идём в rawStrBytes.
    _ = v;
    return false;
}

pub fn strLen(v: JsValue) usize {
    if (isInline(v)) return @intCast((v >> 45) & 7);
    return rawStrBytes(v).len;
}

pub fn strBytes(v: JsValue) []const u8 {
    if (isInline(v)) {
        const n: usize = @intCast((v >> 45) & 7);
        const raw: [8]u8 = @bitCast(v & 0x00_1F_FF_FF_FF_FF);
        return raw[0..n];
    }
    return rawStrBytes(v);
}

fn rawStrBytes(v: JsValue) []const u8 {
    const addr = v & PAYLOAD_MASK;
    const h: *const StrHeader = @ptrCast(@alignCast(@as(*anyopaque, @ptrFromInt(@as(usize, @truncate(addr))))));
    return h.ptr[0..h.len];
}

// ─────────────────────────────────────────────────────────────
// Приведение типов (как в JavaScript)
// ─────────────────────────────────────────────────────────────

/// Преобразовать в булево (truthy/falsy как в JS)
pub fn toBoolean(v: JsValue) bool {
    switch (getTag(v)) {
        .undefined, .null, .boolean_false, .js_nan => return false,
        .boolean_true => return true,
        .number => {
            const n = getNumber(v);
            return n != 0 and !std.math.isNan(n);
        },
        // Пустая строка — falsy; непустые строки, объекты, функции — truthy
        .string => return strLen(v) != 0,
        .object, .closure => return true,
    }
}

/// Преобразовать в число (как в JS: Number(value))
pub fn toNumber(v: JsValue) f64 {
    switch (getTag(v)) {
        .number => return getNumber(v),
        .undefined, .js_nan => return std.math.nan(f64),
        .null, .boolean_false => return 0.0,
        .boolean_true => return 1.0,
        .string => {
            const t = std.mem.trim(u8, strBytes(v), " \t\r\n");
            if (t.len == 0) return 0.0;
            return std.fmt.parseFloat(f64, t) catch std.math.nan(f64);
        },
        .object, .closure => return std.math.nan(f64),
    }
}

// ─────────────────────────────────────────────────────────────
// Отладочный вывод
// ─────────────────────────────────────────────────────────────

pub fn dump(v: JsValue) void {
    switch (getTag(v)) {
        .number => {
            const n = getNumber(v);
            if (std.math.isInf(n)) {
                if (n > 0) std.debug.print("Infinity", .{})
                else std.debug.print("-Infinity", .{});
            } else {
                std.debug.print("{d}", .{n});
            }
        },
        .undefined => std.debug.print("undefined", .{}),
        .null => std.debug.print("null", .{}),
        .boolean_false => std.debug.print("false", .{}),
        .boolean_true => std.debug.print("true", .{}),
        .js_nan => std.debug.print("NaN", .{}),
        .object => std.debug.print("[object Object]@{x}", .{v & PAYLOAD_MASK}),
        .string => std.debug.print("\"{s}\"", .{strBytes(v)}),
        .closure => std.debug.print("[Function]", .{}),
    }
}

