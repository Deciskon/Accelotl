"""Tokenizer/parser of the .acc language with source positions.

A statement is one logical line: `command arg arg key=value ...`. A trailing `\\`
continues it on the next line, `#` starts a comment (outside double quotes).
Values may contain parentheses with spaces inside (`rotation=Y(-42.3), Z(1)` is
fine as `rotation=Y(-42.3),Z(1)`); values with spaces elsewhere are double-quoted.

Every argument records its absolute character span in the source, so edits from
the GUI can replace exactly one value and keep comments and formatting intact.
"""
import re
from dataclasses import dataclass, field

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*$")


@dataclass
class Diagnostic:
    severity: str          # "error" | "warning" | "info"
    line: int              # 1-based
    col: int               # 1-based
    message: str
    end_col: int = 0

    def as_dict(self):
        return {"severity": self.severity, "line": self.line, "col": self.col,
                "end_col": self.end_col or self.col + 1, "message": self.message}


@dataclass
class Arg:
    key: str | None        # None: positional
    value: str             # unquoted text
    start: int             # token span (absolute offsets)
    end: int
    vstart: int            # value span, including quotes
    vend: int
    line: int
    col: int


@dataclass
class Statement:
    command: str
    start: int             # offset of the command word
    end: int               # offset after the last token
    line: int              # line of the command word (1-based)
    end_line: int          # last physical line of the statement
    line_end: int          # offset of the end of the last physical line (before its newline)
    args: list = field(default_factory=list)

    @property
    def positional(self):
        return [a for a in self.args if a.key is None]

    def get(self, key):
        found = None
        for a in self.args:
            if a.key == key:
                found = a      # the last occurrence wins
        return found

    def value(self, key, default=None):
        a = self.get(key)
        return a.value if a else default


def _line_starts(text):
    starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            starts.append(i + 1)
    return starts


def _strip_comment(line):
    """Index where the code part of a physical line ends (a '#' outside quotes)."""
    q = False
    for i, ch in enumerate(line):
        if ch == '"':
            q = not q
        elif ch == "#" and not q:
            return i
    return len(line)


def parse(text):
    """-> (statements, diagnostics)"""
    stmts, diags = [], []
    starts = _line_starts(text)
    tokens = []           # tokens of the current logical line: (text, start, end, lineno, col)
    first_line = None

    def finish(last_lineno):
        nonlocal tokens, first_line
        if tokens:
            stmts.append(_make_statement(tokens, last_lineno, starts, text, diags))
        tokens, first_line = [], None

    for lineno, s in enumerate(starts, 1):
        e = starts[lineno] - 1 if lineno < len(starts) else len(text)
        raw = text[s:e].rstrip("\r")
        code = raw[:_strip_comment(raw)].rstrip()
        cont = code.endswith("\\")
        if cont:
            code = code[:-1]
        # tokenize the code part of this physical line
        i, n = 0, len(code)
        while i < n:
            if code[i] in " \t":
                i += 1
                continue
            j, depth, q = i, 0, False
            while j < n:
                ch = code[j]
                if ch == '"':
                    q = not q
                elif not q and ch in "([":
                    depth += 1
                elif not q and ch in ")]":
                    depth -= 1
                elif not q and depth <= 0 and ch in " \t":
                    break
                j += 1
            if q:
                diags.append(Diagnostic("error", lineno, i + 1, "unterminated double quote", j + 1))
            tokens.append((code[i:j], s + i, s + j, lineno, i + 1))
            if first_line is None:
                first_line = lineno
            i = j
        if not cont:
            finish(lineno)
    finish(len(starts))
    return stmts, diags


def _make_statement(tokens, last_lineno, starts, text, diags):
    word, ws, we, wl, wc = tokens[0]
    if not _IDENT.match(word):
        diags.append(Diagnostic("error", wl, wc, f"'{word}' is not a command name", wc + len(word)))
    end_line = tokens[-1][3]
    nxt = starts[end_line] if end_line < len(starts) else len(text) + 1
    line_end = nxt - 1 if end_line < len(starts) else len(text)
    st = Statement(command=word, start=ws, end=tokens[-1][2], line=wl, end_line=end_line, line_end=line_end)
    for tok, ts, te, tl, tc in tokens[1:]:
        k = _top_equals(tok)
        if k > 0 and _IDENT.match(tok[:k]):
            key, vs = tok[:k], ts + k + 1
            val = tok[k + 1:]
        else:
            key, vs, val = None, ts, tok
        if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
            val = val[1:-1]
        st.args.append(Arg(key, val, ts, te, vs, te, tl, tc))
    return st


def _top_equals(tok):
    depth, q = 0, False
    for i, ch in enumerate(tok):
        if ch == '"':
            q = not q
        elif not q and ch in "([":
            depth += 1
        elif not q and ch in ")]":
            depth -= 1
        elif not q and depth == 0 and ch == "=":
            return i
    return -1


def quote(value):
    """Text for a value as it must be written in a .acc file."""
    value = str(value)
    if value == "" or any(c in value for c in ' \t#"') and not (value.startswith("(") and value.endswith(")")):
        return '"' + value.replace('"', "'") + '"'
    return value


def offset_to_linecol(text, offset):
    line = text.count("\n", 0, offset) + 1
    col = offset - (text.rfind("\n", 0, offset) + 1) + 1
    return line, col
