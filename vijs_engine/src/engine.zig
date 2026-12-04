const std = @import("std");
const lexer = @import("lexer.zig");
const parser = @import("parser.zig");
const compiler = @import("compiler.zig");
const vm = @import("vm.zig");
const js = @import("js_value.zig");

const MAX_MEMORY_PER_TAB = 20 * 1024 * 1024;

// ─────────────────────────────────────────────────────────────
// Кэш результатов. Храним ТОЛЬКО скалярные данные — никаких
// указателей в heap VM, потому что VM умирает до возврата из
// executeInternal. Тем самым кэш безопасен для чтения везде.
//
// Zig 0.17: кэш — хеш-мапа, а не список. Раньше cacheGet линейно
// сканировал до 2048 записей с memcmp на каждой — это была узкое
// место горячего пути (каждый vijs_*-вызов ходил в кэш дважды).
// Теперь lookup за O(1).
// ─────────────────────────────────────────────────────────────

const CachedResult = struct {
    as_number: f64,
    is_number: bool,
    tag: u8,
};

fn failResult() CachedResult {
    return .{
        .as_number = std.math.nan(f64),
        .is_number = false,
        .tag = @intFromEnum(js.getTag(js.JS_NAN)),
    };
}

var result_cache: ?std.StringHashMap(CachedResult) = null;
const MAX_CACHE_ENTRIES = 2048;

fn cacheGet(key: []const u8) ?CachedResult {
    const cache = result_cache orelse return null;
    return cache.get(key);
}

fn cachePut(key: []const u8, value: CachedResult) void {
    const alloc = std.heap.page_allocator;
    if (result_cache == null) {
        result_cache = std.StringHashMap(CachedResult).init(alloc);
    }
    const cache = &result_cache.?;
    if (cache.count() >= MAX_CACHE_ENTRIES) return;
    // Дупим ключ: входной срез живёт только на время вызова.
    const duped = alloc.dupe(u8, key) catch return;
    const gop = cache.getOrPut(duped) catch {
        alloc.free(duped);
        return;
    };
    if (gop.found_existing) {
        alloc.free(duped); // ключ уже есть — оставляем старый, обновляем значение
    }
    gop.value_ptr.* = value;
}

// ─────────────────────────────────────────────────────────────
// Полный pipeline: lexer → parser → compiler → VM.
// Арена поверх GPA: все промежуточные AST/байткоды/строки
// освобождаются одним deinit, а GPA ограничивает суммарную память.
// ─────────────────────────────────────────────────────────────

fn executeInternal(js_code: []const u8) CachedResult {
    if (cacheGet(js_code)) |hit| return hit;

    // Zig 0.17: GeneralPurposeAllocator → DebugAllocator. Лимит памяти
    // на вкладку — runtime-поле requested_memory_limit (при
    // enable_memory_limit в конфиге).
    var gpa: std.heap.DebugAllocator(.{ .enable_memory_limit = true }) = .init;
    defer _ = gpa.deinit();
    gpa.requested_memory_limit = MAX_MEMORY_PER_TAB;

    var arena = std.heap.ArenaAllocator.init(gpa.allocator());
    defer arena.deinit();
    const allocator = arena.allocator();

    const fail = failResult();

    const tokens = lexer.tokenize(allocator, js_code) catch {
        cachePut(js_code, fail);
        return fail;
    };

    const ast = parser.parseProgram(allocator, tokens) catch {
        cachePut(js_code, fail);
        return fail;
    };

    const image = compiler.compileProgram(allocator, ast) catch {
        cachePut(js_code, fail);
        return fail;
    };

    var machine = vm.VM.init(allocator, &image) catch {
        cachePut(js_code, fail);
        return fail;
    };
    defer machine.deinit();

    const value = machine.runMain() catch {
        cachePut(js_code, fail);
        return fail;
    };

    // Распаковываем JsValue В СКАЛЯРЫ до того, как arena.deinit()
    // освободит heap VM. Так кэш и возврат безопасны.
    const out: CachedResult = .{
        .as_number = js.toNumber(value),
        .is_number = js.isNumber(value),
        .tag = @intFromEnum(js.getTag(value)),
    };
    cachePut(js_code, out);
    return out;
}

// ─────────────────────────────────────────────────────────────
// C-API для ctypes (Python)
// (Zig 0.17: callconv(.C) удалён — у export-функций C-конвенция
//  и так по умолчанию)
// ─────────────────────────────────────────────────────────────

export fn vijs_execute(js_code_ptr: [*:0]const u8) f64 {
    return executeInternal(std.mem.span(js_code_ptr)).as_number;
}

export fn vijs_is_number(js_code_ptr: [*:0]const u8) bool {
    return executeInternal(std.mem.span(js_code_ptr)).is_number;
}

export fn vijs_get_type(js_code_ptr: [*:0]const u8) u8 {
    return executeInternal(std.mem.span(js_code_ptr)).tag;
}

/// Один FFI-вызов вместо пары vijs_is_number + vijs_execute:
/// пишет число в out_number и возвращает тег типа (0 = число,
/// иначе — см. js_value.Tag). Для Python-моста это вдвое меньше
/// переходов через ctypes на каждый промах кэша.
export fn vijs_execute_ex(js_code_ptr: [*:0]const u8, out_number: *f64) u8 {
    const r = executeInternal(std.mem.span(js_code_ptr));
    out_number.* = r.as_number;
    return r.tag;
}

// ─────────────────────────────────────────────────────────────
// Self-tests (zig run src/engine.zig)
// ─────────────────────────────────────────────────────────────

pub fn main() !void {
    std.debug.print("╔═══════════════════════════════════════╗\n", .{});
    std.debug.print("║  ViBrow JS Engine — NaN Boxing Test   ║\n", .{});
    std.debug.print("╚═══════════════════════════════════════╝\n\n", .{});

    const cases = [_]struct {
        code: [:0]const u8,
        expected: f64,
    }{
        .{ .code = "5 + 3", .expected = 8.0 },
        .{ .code = "10 * 2 - 5", .expected = 15.0 },
        .{ .code = "(3 + 7) * 2", .expected = 20.0 },
        .{ .code = "100 / 5 + 10", .expected = 30.0 },
        .{ .code = "2 + 3 * 4", .expected = 14.0 },
        .{ .code = "(2 + 3) * 4", .expected = 20.0 },
        .{ .code = "-5 + 3", .expected = -2.0 },
        .{ .code = "7 % 3", .expected = 1.0 },
        .{ .code = "2 ** 10", .expected = 1024.0 },
        .{ .code = "2 ** 3 ** 2", .expected = 512.0 },
        .{ .code = "1e3 + 1", .expected = 1001.0 },
        .{ .code = "1.5e-3 * 2", .expected = 0.003 },
        .{ .code = "2e2", .expected = 200.0 },
        .{ .code = "1e3 + 1e3", .expected = 2000.0 },
        .{ .code = "// comment\n6 * 7", .expected = 42.0 },
        .{ .code = "/* block */ 1 + 1", .expected = 2.0 },
    };

    var passed: usize = 0;
    for (cases) |tc| {
        const got = vijs_execute(tc.code.ptr);
        const ok = got == tc.expected;
        if (ok) passed += 1;
        const mark: []const u8 = if (ok) "✓" else "✗";
        std.debug.print("{s} {s} = {d}", .{ mark, tc.code, got });
        if (!ok) std.debug.print(" (ожидалось {d})", .{tc.expected});
        std.debug.print("\n", .{});
    }

    std.debug.print("\n=== Результаты: {}/{} тестов прошло ===\n", .{ passed, cases.len });

    std.debug.print("\n=== Тест типов ===\n", .{});
    std.debug.print("5 + 3 — это число? {s}\n", .{
        if (vijs_is_number("5 + 3")) "да" else "нет",
    });
    std.debug.print("Тип результата (0=число): {}\n", .{vijs_get_type("5 + 3")});

    // Новый экспорт: тег + число за один FFI-вызов
    var ex_out: f64 = 0;
    const ex_tag = vijs_execute_ex("6 * 7", &ex_out);
    std.debug.print("vijs_execute_ex: tag={} (0=число), value={d} — {s}\n", .{
        ex_tag,
        ex_out,
        if (ex_tag == 0 and ex_out == 42.0) "✓" else "✗",
    });

    // Объекты, строки и функции: после починки декодирования тега
    // (getTag: поле тега пересекалось с маркером QNAN) эти пути VM ожили.
    std.debug.print("\n=== Объекты / строки / функции ===\n", .{});
    const more_cases = [_]struct {
        code: [:0]const u8,
        expected: f64,
    }{
        .{ .code = "var o = {a: 5, b: 2}; o.a * o.b", .expected = 10.0 },
        .{ .code = "var o = {}; o.x = 7; o.x + 1", .expected = 8.0 },
        .{ .code = "function f(a) { return a * 3; } f(4)", .expected = 12.0 },
        .{ .code = "\"abc\".length + 1", .expected = 4.0 },
        .{ .code = "var s = \"hello\"; s.length * 2", .expected = 10.0 },
        .{ .code = "var counter = {n: 0}; counter.n = counter.n + 5; counter.n", .expected = 5.0 },
    };
    var more_passed: usize = 0;
    for (more_cases) |tc| {
        const got = vijs_execute(tc.code.ptr);
        const ok = got == tc.expected;
        if (ok) more_passed += 1;
        const mark: []const u8 = if (ok) "✓" else "✗";
        std.debug.print("{s} {s} = {d}", .{ mark, tc.code, got });
        if (!ok) std.debug.print(" (ожидалось {d})", .{tc.expected});
        std.debug.print("\n", .{});
    }
    std.debug.print("=== Результаты: {}/{} ===\n", .{ more_passed, more_cases.len });
}
