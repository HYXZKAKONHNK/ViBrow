const std = @import("std");

pub const TokenType = enum {
    number,
    string,       // "текст" или 'текст' — литерал строки
    identifier,
    // ─── Ключевые слова ───
    kw_let,       // let
    kw_const,     // const
    kw_var,       // var
    kw_function,  // function
    kw_return,    // return
    kw_if,        // if
    kw_else,      // else
    kw_true,      // true
    kw_false,     // false
    kw_null,      // null
    kw_undefined, // undefined
    // ─── Операторы и пунктуация ───
    plus,
    minus,
    multiply,
    divide,
    modulo,     // % — остаток (bank scripts: хеши, чекауты)
    power,      // ** — возведение в степень
    assign,     // =  (присваивание; раньше был .equal)
    eq_eq,      // ==
    eq_eq_eq,   // ===
    neq,        // !=
    neq_neq,    // !==
    less,       // <
    less_eq,    // <=
    greater,    // >
    greater_eq, // >=
    and_and,    // &&
    or_or,      // ||
    bang,       // !
    left_paren,
    right_paren,
    left_brace,  // {
    right_brace, // }
    left_bracket, // [
    right_bracket, // ]
    dot,          // .
    comma,        // ,
    colon,        // :
    semicolon,
    eof,
};

pub const Token = struct {
    type: TokenType,
    value: []const u8,
    position: usize,
};

/// Ключевые слова: сопоставление текста токена с типом
fn keywordType(text: []const u8) ?TokenType {
    const map = std.StaticStringMap(TokenType).initComptime(.{
        .{ "let", .kw_let },
        .{ "const", .kw_const },
        .{ "var", .kw_var },
        .{ "function", .kw_function },
        .{ "return", .kw_return },
        .{ "if", .kw_if },
        .{ "else", .kw_else },
        .{ "true", .kw_true },
        .{ "false", .kw_false },
        .{ "null", .kw_null },
        .{ "undefined", .kw_undefined },
    });
    return map.get(text);
}

/// Экранирование внутри строк: \n \t \r \\ \' \" \0 \<иной> → сам символ
/// (Zig 0.17: ArrayList неуправляемый — аллокатор передаётся явно)
fn appendUnescaped(allocator: std.mem.Allocator, buf: *std.ArrayList(u8), src: []const u8) !void {
    var j: usize = 0;
    while (j < src.len) {
        if (src[j] == '\\' and j + 1 < src.len) {
            j += 1;
            const c: u8 = switch (src[j]) {
                'n' => '\n',
                't' => '\t',
                'r' => '\r',
                '0' => 0,
                else => src[j], // \\ \' \" и прочие — как есть
            };
            try buf.append(allocator, c);
        } else {
            try buf.append(allocator, src[j]);
        }
        j += 1;
    }
}

pub fn tokenize(allocator: std.mem.Allocator, source: []const u8) ![]Token {
    var tokens: std.ArrayList(Token) = .empty;
    var str_buf: std.ArrayList(u8) = .empty; // временный буфер для строк
    var i: usize = 0;

    while (i < source.len) {
        // Пропускаем пробелы
        if (std.ascii.isWhitespace(source[i])) {
            i += 1;
            continue;
        }

        const start = i;
        const ch = source[i];

        switch (ch) {
            '0'...'9' => {
                // Читаем число
                while (i < source.len and (std.ascii.isDigit(source[i]) or source[i] == '.')) {
                    i += 1;
                }
                // Экспонента: e/E, необязательный знак, цифры (1e3, 1.5e-7).
                // Без цифр после 'e' не поглощаем — '1else' остаётся
                // числом 1 + идентификатором 'else'.
                if (i < source.len and (source[i] == 'e' or source[i] == 'E')) {
                    var j = i + 1;
                    if (j < source.len and (source[j] == '+' or source[j] == '-')) j += 1;
                    if (j < source.len and std.ascii.isDigit(source[j])) {
                        while (j < source.len and std.ascii.isDigit(source[j])) j += 1;
                        i = j;
                    }
                }
                try tokens.append(allocator, .{
                    .type = .number,
                    .value = source[start..i],
                    .position = start,
                });
            },
            'a'...'z', 'A'...'Z', '_', '$' => {
                // Идентификатор или ключевое слово
                while (i < source.len and (std.ascii.isAlphanumeric(source[i]) or source[i] == '_' or source[i] == '$')) {
                    i += 1;
                }
                const text = source[start..i];
                const kw = keywordType(text);
                try tokens.append(allocator, .{
                    .type = kw orelse TokenType.identifier,
                    .value = text,
                    .position = start,
                });
            },
            '"', '\'' => {
                // Строковый литерал: "..." или '...', с поддержкой экранирования
                const quote = ch;
                i += 1;
                str_buf.clearRetainingCapacity();
                while (true) {
                    if (i >= source.len) return error.LexerError; // незакрытая строка
                    if (source[i] == quote) break;
                    if (source[i] == '\\' and i + 1 < source.len) {
                        try appendUnescaped(allocator, &str_buf, source[i .. i + 2]);
                        i += 2;
                        continue;
                    }
                    if (source[i] == '\n') return error.LexerError; // многострочные без переноса
                    try str_buf.append(allocator, source[i]);
                    i += 1;
                }
                i += 1; // закрывающая кавычка
                const duped = try str_buf.toOwnedSlice(allocator);
                try tokens.append(allocator, .{
                    .type = .string,
                    .value = duped, // декодированное содержимое (без кавычек)
                    .position = start,
                });
            },
            '+' => {
                try tokens.append(allocator, .{ .type = .plus, .value = "+", .position = i });
                i += 1;
            },
            '-' => {
                try tokens.append(allocator, .{ .type = .minus, .value = "-", .position = i });
                i += 1;
            },
            '*' => {
                // '**' — возведение в степень (правоассоциативное)
                if (i + 1 < source.len and source[i + 1] == '*') {
                    try tokens.append(allocator, .{ .type = .power, .value = "**", .position = i });
                    i += 2;
                    continue;
                }
                try tokens.append(allocator, .{ .type = .multiply, .value = "*", .position = i });
                i += 1;
            },
            '/' => {
                // Пропускаем комментарии: // до конца строки и /* ... */
                if (i + 1 < source.len and source[i + 1] == '/') {
                    while (i < source.len and source[i] != '\n') i += 1;
                    continue;
                }
                if (i + 1 < source.len and source[i + 1] == '*') {
                    i += 2;
                    while (i + 1 < source.len and !(source[i] == '*' and source[i + 1] == '/')) i += 1;
                    if (i + 1 >= source.len) return error.LexerError;
                    i += 2;
                    continue;
                }
                try tokens.append(allocator, .{ .type = .divide, .value = "/", .position = i });
                i += 1;
            },
            '%' => {
                try tokens.append(allocator, .{ .type = .modulo, .value = "%", .position = i });
                i += 1;
            },
            '(' => {
                try tokens.append(allocator, .{ .type = .left_paren, .value = "(", .position = i });
                i += 1;
            },
            ')' => {
                try tokens.append(allocator, .{ .type = .right_paren, .value = ")", .position = i });
                i += 1;
            },
            '{' => {
                try tokens.append(allocator, .{ .type = .left_brace, .value = "{", .position = i });
                i += 1;
            },
            '}' => {
                try tokens.append(allocator, .{ .type = .right_brace, .value = "}", .position = i });
                i += 1;
            },
            '[' => {
                try tokens.append(allocator, .{ .type = .left_bracket, .value = "[", .position = i });
                i += 1;
            },
            ']' => {
                try tokens.append(allocator, .{ .type = .right_bracket, .value = "]", .position = i });
                i += 1;
            },
            '.' => {
                try tokens.append(allocator, .{ .type = .dot, .value = ".", .position = i });
                i += 1;
            },
            ',' => {
                try tokens.append(allocator, .{ .type = .comma, .value = ",", .position = i });
                i += 1;
            },
            ':' => {
                try tokens.append(allocator, .{ .type = .colon, .value = ":", .position = i });
                i += 1;
            },
            ';' => {
                try tokens.append(allocator, .{ .type = .semicolon, .value = ";", .position = i });
                i += 1;
            },
            '=' => {
                // === , == , =
                if (i + 2 < source.len and source[i + 1] == '=' and source[i + 2] == '=') {
                    try tokens.append(allocator, .{ .type = .eq_eq_eq, .value = "===", .position = i });
                    i += 3;
                } else if (i + 1 < source.len and source[i + 1] == '=') {
                    try tokens.append(allocator, .{ .type = .eq_eq, .value = "==", .position = i });
                    i += 2;
                } else {
                    try tokens.append(allocator, .{ .type = .assign, .value = "=", .position = i });
                    i += 1;
                }
            },
            '!' => {
                // !== , != , !
                if (i + 2 < source.len and source[i + 1] == '=' and source[i + 2] == '=') {
                    try tokens.append(allocator, .{ .type = .neq_neq, .value = "!==", .position = i });
                    i += 3;
                } else if (i + 1 < source.len and source[i + 1] == '=') {
                    try tokens.append(allocator, .{ .type = .neq, .value = "!=", .position = i });
                    i += 2;
                } else {
                    try tokens.append(allocator, .{ .type = .bang, .value = "!", .position = i });
                    i += 1;
                }
            },
            '<' => {
                if (i + 1 < source.len and source[i + 1] == '=') {
                    try tokens.append(allocator, .{ .type = .less_eq, .value = "<=", .position = i });
                    i += 2;
                } else {
                    try tokens.append(allocator, .{ .type = .less, .value = "<", .position = i });
                    i += 1;
                }
            },
            '>' => {
                if (i + 1 < source.len and source[i + 1] == '=') {
                    try tokens.append(allocator, .{ .type = .greater_eq, .value = ">=", .position = i });
                    i += 2;
                } else {
                    try tokens.append(allocator, .{ .type = .greater, .value = ">", .position = i });
                    i += 1;
                }
            },
            '&' => {
                if (i + 1 < source.len and source[i + 1] == '&') {
                    try tokens.append(allocator, .{ .type = .and_and, .value = "&&", .position = i });
                    i += 2;
                } else return error.LexerError;
            },
            '|' => {
                if (i + 1 < source.len and source[i + 1] == '|') {
                    try tokens.append(allocator, .{ .type = .or_or, .value = "||", .position = i });
                    i += 2;
                } else return error.LexerError;
            },
            else => {
                return error.LexerError;
            },
        }
    }

    try tokens.append(allocator, .{ .type = .eof, .value = "", .position = i });
    return tokens.toOwnedSlice(allocator);
}
