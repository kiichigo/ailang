#!/usr/bin/env python3
"""
Phase 4 Compiler:
- Explicit signed/unsigned shifts: `>>u` (0x76), `>>s` (0x75), plus `%` (0x6f)
- `struct` record types with labeled `new`, `get`, `set` (zero uninitialized fields)
- Unicode delimiters ⟨ ⟩, ⟦ ⟧, ⦃ ⦄, ( ) and operators ≡ ≠ ≤ ≥ ∧ ∨ ¬ ≔
- Flat `let` inside ⦃ ... ⦄, `Unit` type, 32-bit hex `0x..` and ASCII char `'a'` literals
- Effect system (`pure ⊆ alloc ⊆ mem`)
- Bounds-checked `Bytes` + auto-growing `ByteVec`
- Top-level `⟨test :name ... :body ... :expect ...⟩`
"""

import json
import os
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple


DELIMS = {
    '⟨': 'LANGLE', '⟩': 'RANGLE',
    '⟦': 'LBRACK', '⟧': 'RBRACK',
    '⦃': 'LBRACE', '⦄': 'RBRACE',
    '(': 'LPAREN', ')': 'RPAREN',
}

MATCHING = {
    'LANGLE': 'RANGLE',
    'LBRACK': 'RBRACK',
    'LBRACE': 'RBRACE',
    'LPAREN': 'RPAREN',
}

KIND_MAP = {
    'LANGLE': 'ANGLE',
    'LBRACK': 'BRACK',
    'LBRACE': 'BRACE',
    'LPAREN': 'PAREN',
}


@dataclass
class Token:
    kind: str
    value: Any
    line: int
    col: int


class CompileError(Exception):
    def __init__(self, code: str, message: str, line: int, col: int,
                 expected: Optional[str] = None, actual: Optional[str] = None,
                 ast_path: Optional[str] = None):
        super().__init__(message)
        self.payload: Dict[str, Any] = {
            "ok": False,
            "error": {
                "code": code,
                "message": message,
                "line": line,
                "col": col,
            }
        }
        if expected is not None:
            self.payload["error"]["expected"] = expected
        if actual is not None:
            self.payload["error"]["actual"] = actual
        if ast_path is not None:
            self.payload["error"]["ast_path"] = ast_path


def tokenize(src: str) -> List[Token]:
    tokens: List[Token] = []
    i = 0
    line = 1
    col = 1
    n = len(src)

    while i < n:
        ch = src[i]
        if ch in (' ', '\t', '\r'):
            i += 1
            col += 1
        elif ch == '\n':
            i += 1
            line += 1
            col = 1
        elif ch == ';':
            while i < n and src[i] != '\n':
                i += 1
        elif ch in DELIMS:
            tokens.append(Token(DELIMS[ch], ch, line, col))
            i += 1
            col += 1
        elif ch == "'":
            start_col = col
            if i + 1 >= n:
                raise CompileError("E_SYNTAX", "Unclosed char literal", line, start_col)
            escapes = {'n': 10, 't': 9, 'r': 13, '\\': 92, "'": 39, '"': 34, '0': 0}
            if src[i + 1] == '\\':
                if i + 3 >= n or src[i + 3] != "'" or src[i + 2] not in escapes:
                    raise CompileError("E_SYNTAX", "Invalid escaped char literal", line, start_col)
                tokens.append(Token('INT', escapes[src[i + 2]], line, start_col))
                i += 4
                col += 4
            else:
                if i + 2 >= n or src[i + 2] != "'":
                    raise CompileError("E_SYNTAX", "Char literal must be 'x' (1 ASCII char)", line, start_col)
                c = src[i + 1]
                if ord(c) > 127:
                    raise CompileError("E_SYNTAX", "Char literal must be ASCII", line, start_col)
                tokens.append(Token('INT', ord(c), line, start_col))
                i += 3
                col += 3
        elif ch == 'b' and i + 1 < n and src[i + 1] == '"':
            start_col = col
            i += 2
            col += 2
            buf = bytearray()
            escapes = {'n': 10, 't': 9, 'r': 13, '\\': 92, "'": 39, '"': 34, '0': 0}
            while i < n and src[i] != '"':
                if src[i] == '\n':
                    raise CompileError("E_SYNTAX", "Newline in b\"...\" literal", line, start_col)
                if src[i] == '\\':
                    if i + 1 >= n:
                        raise CompileError("E_SYNTAX", "Invalid escape in b\"...\"", line, col)
                    if src[i + 1] == 'x':
                        if i + 3 >= n:
                            raise CompileError("E_SYNTAX", "Incomplete \\xNN escape in b\"...\"", line, col)
                        hx = src[i + 2:i + 4]
                        try:
                            buf.append(int(hx, 16))
                        except ValueError:
                            raise CompileError("E_SYNTAX", f"Invalid hex escape \\x{hx}", line, col)
                        i += 4
                        col += 4
                    elif src[i + 1] in escapes:
                        buf.append(escapes[src[i + 1]])
                        i += 2
                        col += 2
                    else:
                        raise CompileError("E_SYNTAX", "Invalid escape in b\"...\"", line, col)
                else:
                    buf.extend(src[i].encode('utf-8'))
                    i += 1
                    col += 1
            if i >= n:
                raise CompileError("E_SYNTAX", "Unclosed b\"...\" literal", line, start_col)
            i += 1
            col += 1
            tokens.append(Token('BYTES_LIT', bytes(buf), line, start_col))
        else:
            start_col = col
            start = i
            while i < n and src[i] not in (' ', '\t', '\r', '\n', ';') and src[i] not in DELIMS:
                i += 1
                col += 1
            word = src[start:i]
            if word.startswith(':'):
                tokens.append(Token('LABEL', word, line, start_col))
            elif word == 'true':
                tokens.append(Token('BOOL', True, line, start_col))
            elif word == 'false':
                tokens.append(Token('BOOL', False, line, start_col))
            elif word.startswith('0b') or word.startswith('0B'):
                raw = word[2:]
                if not raw or raw.startswith('_') or raw.endswith('_') or '__' in raw:
                    raise CompileError("E_SYNTAX", f"Invalid binary literal: {word}", line, start_col)
                clean = raw.replace('_', '')
                if not clean or any(c not in '01' for c in clean):
                    raise CompileError("E_SYNTAX", f"Invalid binary literal: {word}", line, start_col)
                val = int(clean, 2)
                if val > 0xFFFFFFFF:
                    raise CompileError("E_INT_OVERFLOW", f"Binary literal out of 32-bit range: {word}", line, start_col)
                if val >= 0x80000000:
                    val -= 0x100000000
                tokens.append(Token('INT', val, line, start_col))
            elif word.startswith('0x') or word.startswith('0X'):
                raw = word[2:]
                if not raw or raw.startswith('_') or raw.endswith('_') or '__' in raw:
                    raise CompileError("E_SYNTAX", f"Invalid hex literal: {word}", line, start_col)
                clean = raw.replace('_', '')
                try:
                    val = int(clean, 16)
                except ValueError:
                    raise CompileError("E_SYNTAX", f"Invalid hex literal: {word}", line, start_col)
                if val > 0xFFFFFFFF:
                    raise CompileError("E_INT_OVERFLOW", f"Hex literal out of 32-bit range: {word}", line, start_col)
                if val >= 0x80000000:
                    val -= 0x100000000
                tokens.append(Token('INT', val, line, start_col))
            elif (
                (word[0].isdigit() and all(c.isdigit() or c == '_' for c in word))
                or (word.startswith('-') and len(word) > 1 and word[1].isdigit() and all(c.isdigit() or c == '_' for c in word[1:]))
            ):
                num_part = word[1:] if word.startswith('-') else word
                if num_part.endswith('_') or '__' in num_part:
                    raise CompileError("E_SYNTAX", f"Invalid decimal literal: {word}", line, start_col)
                val = int(word.replace('_', ''))
                if val < -2147483648 or val > 2147483647:
                    raise CompileError("E_INT_OVERFLOW", f"i32 literal out of range: {word}", line, start_col)
                tokens.append(Token('INT', val, line, start_col))
            else:
                tokens.append(Token('IDENT', word, line, start_col))
    return tokens


@dataclass
class Form:
    kind: str
    items: List[Any]
    line: int
    col: int


@dataclass
class Atom:
    kind: str
    value: Any
    line: int
    col: int


CLOSE_CHAR = {
    'LANGLE': '⟩',
    'LBRACK': '⟧',
    'LBRACE': '⦄',
    'LPAREN': ')',
}


def parse_forms(tokens: List[Token]) -> List[Any]:
    pos = 0

    def parse_one(open_tok: Optional[Token] = None) -> Any:
        nonlocal pos
        if pos >= len(tokens):
            last = tokens[-1] if tokens else Token('EOF', '', 1, 1)
            if open_tok is not None:
                exp_ch = CLOSE_CHAR[open_tok.kind]
                err = CompileError(
                    "E_SYNTAX",
                    f"Unclosed '{open_tok.value}' at line {open_tok.line}, col {open_tok.col} (expected '{exp_ch}')",
                    open_tok.line, open_tok.col, expected=exp_ch
                )
                err.payload["error"]["open_line"] = open_tok.line
                err.payload["error"]["open_col"] = open_tok.col
                raise err
            raise CompileError("E_SYNTAX", "Unexpected end of input", last.line, last.col)
        tok = tokens[pos]
        if tok.kind in MATCHING:
            close_kind = MATCHING[tok.kind]
            pos += 1
            items = []
            while pos < len(tokens) and tokens[pos].kind != close_kind:
                items.append(parse_one(tok))
            if pos >= len(tokens):
                exp_ch = CLOSE_CHAR[tok.kind]
                err = CompileError(
                    "E_SYNTAX",
                    f"Unclosed '{tok.value}' at line {tok.line}, col {tok.col} (expected '{exp_ch}')",
                    tok.line, tok.col, expected=exp_ch
                )
                err.payload["error"]["open_line"] = tok.line
                err.payload["error"]["open_col"] = tok.col
                raise err
            pos += 1
            return Form(KIND_MAP[tok.kind], items, tok.line, tok.col)
        elif tok.kind in ('RANGLE', 'RBRACK', 'RBRACE', 'RPAREN'):
            if open_tok is not None:
                exp_ch = CLOSE_CHAR[open_tok.kind]
                err = CompileError(
                    "E_SYNTAX",
                    f"Expected '{exp_ch}' to close '{open_tok.value}' at line {open_tok.line}, col {open_tok.col}, got '{tok.value}'",
                    tok.line, tok.col, expected=exp_ch, actual=tok.value
                )
                err.payload["error"]["open_line"] = open_tok.line
                err.payload["error"]["open_col"] = open_tok.col
                raise err
            raise CompileError("E_SYNTAX", f"Unexpected closing '{tok.value}'", tok.line, tok.col, actual=tok.value)
        else:
            pos += 1
            return Atom(tok.kind, tok.value, tok.line, tok.col)

    out = []
    while pos < len(tokens):
        out.append(parse_one(None))
    return out


def extract_labeled_args(items: List[Any], line: int, col: int, required: List[str],
                         optional: Optional[List[str]] = None) -> Dict[str, Any]:
    if len(items) % 2 != 0:
        raise CompileError("E_SYNTAX", "Labeled arguments must be :key value pairs", line, col)
    res: Dict[str, Any] = {}
    for i in range(0, len(items), 2):
        k, v = items[i], items[i + 1]
        if not isinstance(k, Atom) or k.kind != 'LABEL':
            raise CompileError("E_SYNTAX", "Expected :label", k.line, k.col)
        if k.value in res:
            raise CompileError("E_DUP_LABEL", f"Duplicate label '{k.value}'", k.line, k.col)
        res[k.value] = v
    for req in required:
        if req not in res:
            raise CompileError("E_MISSING_LABEL", f"Missing required label '{req}'", line, col)
    allowed = set(required) | set(optional or [])
    extra = set(res.keys()) - allowed
    if extra:
        raise CompileError("E_UNKNOWN_LABEL", f"Unexpected label(s): {', '.join(sorted(extra))}", line, col)
    return res


BASE_TYPES = {'i32', 'bool', 'Bytes', 'ByteVec', 'Unit'}
VALID_EFFECTS = {'pure', 'alloc', 'mem'}
EFFECT_RANK = {'pure': 0, 'alloc': 1, 'mem': 2}

BIN_OPS = {
    '+': (('i32', 'i32'), 'i32', 0x6a),
    '-': (('i32', 'i32'), 'i32', 0x6b),
    '*': (('i32', 'i32'), 'i32', 0x6c),
    '/': (('i32', 'i32'), 'i32', 0x6d),
    '%': (('i32', 'i32'), 'i32', 0x6f),
    '&': (('i32', 'i32'), 'i32', 0x71),
    '|': (('i32', 'i32'), 'i32', 0x72),
    '^': (('i32', 'i32'), 'i32', 0x73),
    '<<': (('i32', 'i32'), 'i32', 0x74),
    '>>s': (('i32', 'i32'), 'i32', 0x75),
    '>>u': (('i32', 'i32'), 'i32', 0x76),
    '>>': (('i32', 'i32'), 'i32', 0x76),  # keep backward compat alias
    '<': (('i32', 'i32'), 'bool', 0x48),
    '>': (('i32', 'i32'), 'bool', 0x4a),
    '≤': (('i32', 'i32'), 'bool', 0x4c),
    '≥': (('i32', 'i32'), 'bool', 0x4e),
    '∧': (('bool', 'bool'), 'bool', 0x71),
    '∨': (('bool', 'bool'), 'bool', 0x72),
}


@dataclass
class StructDef:
    name: str
    fields: List[Tuple[str, str]]  # (field_name, field_type)
    offsets: Dict[str, Tuple[int, str]]  # field_name -> (byte_offset, field_type)
    size: int


@dataclass
class FuncSig:
    name: str
    params: List[Tuple[str, str]]
    ret_type: str
    effects: str
    index: int
    export_name: Optional[str] = None


def encode_uleb128(val: int) -> bytes:
    out = bytearray()
    while True:
        byte = val & 0x7f
        val >>= 7
        if val == 0:
            out.append(byte)
            break
        out.append(byte | 0x80)
    return bytes(out)


def encode_sleb128(val: int) -> bytes:
    out = bytearray()
    more = True
    while more:
        byte = val & 0x7f
        val >>= 7
        if (val == 0 and (byte & 0x40) == 0) or (val == -1 and (byte & 0x40) != 0):
            more = False
        else:
            byte |= 0x80
        out.append(byte)
    return bytes(out)


def encode_str(s: str) -> bytes:
    b = s.encode('utf-8')
    return encode_uleb128(len(b)) + b


def is_valid_type(ty: str, base_and_structs: set, allow_unit: bool = False) -> bool:
    if ty == 'Unit':
        return allow_unit
    if ty in base_and_structs:
        return True
    if ty.startswith('List<') and ty.endswith('>'):
        return is_valid_type(ty[5:-1], base_and_structs, allow_unit=False)
    return False


def expand_imports(src: str, base_dir: str, seen: set, stack: set, is_root: bool) -> List[Any]:
    tokens = tokenize(src)
    forms = parse_forms(tokens)
    out: List[Any] = []
    for node in forms:
        if isinstance(node, Form) and node.kind == 'ANGLE' and node.items:
            head = node.items[0]
            if isinstance(head, Atom) and head.kind == 'IDENT' and head.value == 'import':
                args = extract_labeled_args(node.items[1:], node.line, node.col, [':path'])
                pnode = args[':path']
                if not isinstance(pnode, Atom) or pnode.kind != 'BYTES_LIT':
                    raise CompileError("E_SYNTAX", "import :path must be a byte-string literal b\"...\"", pnode.line, pnode.col)
                rel = pnode.value.decode('ascii')
                full = os.path.realpath(os.path.join(base_dir, rel))
                if full in stack:
                    raise CompileError("E_IMPORT_CYCLE", f"Circular import detected: '{rel}'", node.line, node.col)
                if not os.path.isfile(full):
                    raise CompileError("E_IMPORT_NOT_FOUND", f"Imported file not found: '{rel}'", node.line, node.col)
                if full in seen:
                    continue
                seen.add(full)
                stack.add(full)
                with open(full, 'r', encoding='utf-8') as f:
                    imp_src = f.read()
                out.extend(expand_imports(imp_src, os.path.dirname(full), seen, stack, is_root=False))
                stack.remove(full)
                continue
            if not is_root and isinstance(head, Atom) and head.kind == 'IDENT' and head.value == 'test':
                continue
        out.append(node)
    return out


FORM_DELIMS = {
    'ANGLE': ('⟨', '⟩'),
    'BRACK': ('⟦', '⟧'),
    'BRACE': ('⦃', '⦄'),
    'PAREN': ('(', ')'),
}


def _escape_bytes_lit(data: bytes) -> str:
    out = ['b"']
    for b in data:
        if b == ord('\\'):
            out.append('\\\\')
        elif b == ord('"'):
            out.append('\\"')
        elif b == ord('\n'):
            out.append('\\n')
        elif b == ord('\r'):
            out.append('\\r')
        elif b == ord('\t'):
            out.append('\\t')
        elif b == 0:
            out.append('\\0')
        elif 32 <= b < 127:
            out.append(chr(b))
        else:
            out.append(f'\\x{b:02x}')
    out.append('"')
    return ''.join(out)


def serialize_ast(node: Any) -> str:
    if isinstance(node, Atom):
        if node.kind == 'INT':
            return str(node.value)
        if node.kind == 'BOOL':
            return 'true' if node.value else 'false'
        if node.kind == 'BYTES_LIT':
            return _escape_bytes_lit(node.value)
        return str(node.value)
    if isinstance(node, Form):
        op_c, cl_c = FORM_DELIMS[node.kind]
        return op_c + ' '.join(serialize_ast(it) for it in node.items) + cl_c
    raise TypeError(f"Unsupported AST node: {type(node)}")


def serialize_forms(forms: List[Any]) -> str:
    return '\n'.join(serialize_ast(f) for f in forms) + ('\n' if forms else '')


def expand_imports_from_forms(forms: List[Any], base_dir: str, seen_files: set, loading_stack: set, is_root: bool = False) -> List[Any]:
    out: List[Any] = []
    for node in forms:
        if isinstance(node, Form) and node.kind == 'ANGLE' and node.items:
            head = node.items[0]
            if isinstance(head, Atom) and head.kind == 'IDENT' and head.value == 'import':
                args = extract_labeled_args(node.items[1:], node.line, node.col, [':path'])
                path_node = args[':path']
                if not isinstance(path_node, Atom) or path_node.kind != 'BYTES_LIT':
                    raise CompileError("E_SYNTAX", "import :path must be b\"...\"", path_node.line, path_node.col)
                rel = path_node.value.decode('utf-8')
                full = os.path.realpath(os.path.join(base_dir, rel))
                if full in loading_stack:
                    raise CompileError("E_IMPORT_CYCLE", f"Cyclic import detected: '{rel}'", node.line, node.col)
                if full in seen_files:
                    continue
                if not os.path.exists(full):
                    raise CompileError("E_IMPORT_NOT_FOUND", f"Import file not found: '{rel}'", path_node.line, path_node.col)
                seen_files.add(full)
                loading_stack.add(full)
                with open(full, 'r', encoding='utf-8') as f:
                    imp_src = f.read()
                imp_forms = expand_imports(imp_src, os.path.dirname(full), seen_files, loading_stack, is_root=False)
                loading_stack.remove(full)
                out.extend(imp_forms)
                continue
            if not is_root and isinstance(head, Atom) and head.kind == 'IDENT' and head.value == 'test':
                continue
        out.append(node)
    return out


def check_and_compile(src: str, base_dir: str = '.') -> Tuple[bytes, List[str]]:
    forms = expand_imports(src, os.path.realpath(base_dir), set(), set(), is_root=True)
    return check_and_compile_forms(forms)


def check_and_compile_root_forms(root_forms: List[Any], base_dir: str = '.') -> Tuple[bytes, List[str]]:
    forms = expand_imports_from_forms(root_forms, os.path.realpath(base_dir), set(), set(), is_root=True)
    return check_and_compile_forms(forms)


def check_and_compile_forms(forms: List[Any]) -> Tuple[bytes, List[str]]:

    structs: Dict[str, StructDef] = {}
    # Pass 1a: collect struct names first (allows self/mutual references if needed)
    for node in forms:
        if isinstance(node, Form) and node.kind == 'ANGLE' and node.items:
            head = node.items[0]
            if isinstance(head, Atom) and head.kind == 'IDENT' and head.value == 'struct':
                args = extract_labeled_args(node.items[1:], node.line, node.col, [':name', ':fields'])
                sname = args[':name']
                if not isinstance(sname, Atom) or sname.kind != 'IDENT':
                    raise CompileError("E_SYNTAX", "Struct :name must be identifier", sname.line, sname.col)
                if sname.value in BASE_TYPES or sname.value in structs:
                    raise CompileError("E_DUP_TYPE", f"Duplicate or reserved type '{sname.value}'", sname.line, sname.col)
                structs[sname.value] = StructDef(sname.value, [], {}, 0)

    valid_types = BASE_TYPES | set(structs.keys())

    # Pass 1b: populate struct fields
    for node in forms:
        if isinstance(node, Form) and node.kind == 'ANGLE' and node.items:
            head = node.items[0]
            if isinstance(head, Atom) and head.kind == 'IDENT' and head.value == 'struct':
                args = extract_labeled_args(node.items[1:], node.line, node.col, [':name', ':fields'])
                sname = args[':name'].value
                fform = args[':fields']
                if not isinstance(fform, Form) or fform.kind != 'BRACK':
                    raise CompileError("E_SYNTAX", ":fields must be ⟦...⟧", fform.line, fform.col)
                fields: List[Tuple[str, str]] = []
                offsets: Dict[str, Tuple[int, str]] = {}
                for i, fitem in enumerate(fform.items):
                    if not isinstance(fitem, Form) or fitem.kind != 'PAREN' or len(fitem.items) != 2:
                        raise CompileError("E_SYNTAX", "Field must be (name type)", fitem.line, fitem.col)
                    fn, ft = fitem.items[0], fitem.items[1]
                    if not isinstance(fn, Atom) or fn.kind != 'IDENT':
                        raise CompileError("E_SYNTAX", "Field name must be identifier", fn.line, fn.col)
                    if not isinstance(ft, Atom) or not is_valid_type(ft.value, valid_types, allow_unit=False):
                        raise CompileError("E_UNKNOWN_TYPE", f"Invalid field type '{getattr(ft, 'value', ft)}'", ft.line, ft.col)
                    if fn.value in offsets:
                        raise CompileError("E_DUP_FIELD", f"Duplicate field '{fn.value}'", fn.line, fn.col)
                    fields.append((fn.value, ft.value))
                    offsets[fn.value] = (i * 4, ft.value)
                structs[sname] = StructDef(sname, fields, offsets, len(fields) * 4)

    consts: Dict[str, Tuple[str, Any]] = {}
    funcs: Dict[str, FuncSig] = {}
    func_asts: List[Tuple[FuncSig, Any]] = []
    test_nodes: List[Tuple[str, Any, Any]] = []
    fn_idx = 0

    for node in forms:
        if not isinstance(node, Form) or node.kind != 'ANGLE' or not node.items:
            raise CompileError("E_SYNTAX", "Top-level must be ⟨fn ...⟩, ⟨struct ...⟩, or ⟨test ...⟩", node.line, node.col)
        head = node.items[0]
        if not isinstance(head, Atom) or head.kind != 'IDENT' or head.value not in ('fn', 'struct', 'test', 'const'):
            raise CompileError("E_SYNTAX", "Top-level must start with 'import', 'const', 'fn', 'struct', or 'test'", head.line, head.col)

        if head.value == 'struct':
            continue
        elif head.value == 'const':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':name', ':type', ':val'])
            cname, ctype, cval = args[':name'], args[':type'], args[':val']
            if not isinstance(cname, Atom) or cname.kind != 'IDENT':
                raise CompileError("E_SYNTAX", "Const :name must be identifier", cname.line, cname.col)
            if cname.value in consts:
                raise CompileError("E_DUP_CONST", f"Duplicate const '{cname.value}'", cname.line, cname.col)
            if not isinstance(ctype, Atom) or ctype.value not in ('i32', 'bool'):
                raise CompileError("E_TYPE_MISMATCH", "Const :type must be i32 or bool", ctype.line, ctype.col)
            if ctype.value == 'i32':
                if not isinstance(cval, Atom) or cval.kind != 'INT':
                    raise CompileError("E_TYPE_MISMATCH", "i32 const :val must be integer literal", cval.line, cval.col, expected='i32', actual=getattr(cval, 'kind', 'FORM'))
                consts[cname.value] = ('i32', cval.value)
            else:
                if not isinstance(cval, Atom) or cval.kind != 'BOOL':
                    raise CompileError("E_TYPE_MISMATCH", "bool const :val must be bool literal", cval.line, cval.col, expected='bool', actual=getattr(cval, 'kind', 'FORM'))
                consts[cname.value] = ('bool', cval.value)
        elif head.value == 'fn':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':name', ':params', ':ret', ':effects', ':body'])
            name_node = args[':name']
            if not isinstance(name_node, Atom) or name_node.kind != 'IDENT':
                raise CompileError("E_SYNTAX", "Function name must be identifier", name_node.line, name_node.col)
            if name_node.value in funcs:
                raise CompileError("E_DUP_FN", f"Duplicate function '{name_node.value}'", name_node.line, name_node.col)

            params_form = args[':params']
            if not isinstance(params_form, Form) or params_form.kind != 'BRACK':
                raise CompileError("E_SYNTAX", ":params must be ⟦...⟧", params_form.line, params_form.col)
            params: List[Tuple[str, str]] = []
            seen = set()
            for p in params_form.items:
                if not isinstance(p, Form) or p.kind != 'PAREN' or len(p.items) != 2:
                    raise CompileError("E_SYNTAX", "Param must be (name type)", p.line, p.col)
                pn, pt = p.items[0], p.items[1]
                if not isinstance(pn, Atom) or pn.kind != 'IDENT':
                    raise CompileError("E_SYNTAX", "Param name must be identifier", pn.line, pn.col)
                if not isinstance(pt, Atom) or not is_valid_type(pt.value, valid_types, allow_unit=False):
                    raise CompileError("E_UNKNOWN_TYPE", f"Invalid param type '{getattr(pt, 'value', pt)}'", pt.line, pt.col)
                if pn.value in seen:
                    raise CompileError("E_DUP_PARAM", f"Duplicate param '{pn.value}'", pn.line, pn.col)
                seen.add(pn.value)
                params.append((pn.value, pt.value))

            ret_node = args[':ret']
            if not isinstance(ret_node, Atom) or not is_valid_type(ret_node.value, valid_types, allow_unit=True):
                raise CompileError("E_UNKNOWN_TYPE", f"Unknown return type '{getattr(ret_node, 'value', ret_node)}'", ret_node.line, ret_node.col)

            eff_node = args[':effects']
            if not isinstance(eff_node, Atom) or eff_node.value not in VALID_EFFECTS:
                raise CompileError("E_UNKNOWN_EFFECT", f"Effects must be 'pure', 'alloc', or 'mem'", eff_node.line, eff_node.col)

            sig = FuncSig(name_node.value, params, ret_node.value, eff_node.value, fn_idx, name_node.value)
            funcs[sig.name] = sig
            func_asts.append((sig, args[':body']))
            fn_idx += 1
        else:
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':name', ':body', ':expect'])
            tname = args[':name']
            if not isinstance(tname, Atom) or tname.kind != 'IDENT':
                raise CompileError("E_SYNTAX", "Test :name must be identifier", tname.line, tname.col)
            test_nodes.append((tname.value, args[':body'], args[':expect']))

    test_exports: List[str] = []
    test_wrapper_specs = []
    for tname, tbody, texpect in test_nodes:
        val_fn = f"__test_val__{tname}"
        val_sig = FuncSig(val_fn, [], '__scalar__', 'mem', fn_idx, val_fn)
        func_asts.append((val_sig, tbody))
        fn_idx += 1
        exp_fn = f"__test_exp__{tname}"
        exp_sig = FuncSig(exp_fn, [], '__scalar__', 'mem', fn_idx, exp_fn)
        func_asts.append((exp_sig, texpect))
        fn_idx += 1
        export_fn = f"__test__{tname}"
        test_sig = FuncSig(export_fn, [], 'bool', 'mem', fn_idx, export_fn)
        func_asts.append((test_sig, None))
        fn_idx += 1
        test_wrapper_specs.append((tname, tbody, texpect, val_sig, exp_sig, test_sig))
        test_exports.append(tname)

    static_data = bytearray()
    static_base = 1024
    static_cache: Dict[bytes, int] = {}

    def intern_bytes(b: bytes) -> int:
        if b in static_cache:
            return static_cache[b]
        ptr = static_base + len(static_data)
        static_data.extend(len(b).to_bytes(4, 'little'))
        static_data.extend(b)
        while len(static_data) % 4 != 0:
            static_data.append(0)
        static_cache[b] = ptr
        return ptr

    bodies = []
    wrapper_by_idx = {tsig.index: (tname, tb, te, vsig, esig) for tname, tb, te, vsig, esig, tsig in test_wrapper_specs}
    for sig, body in func_asts:
        if body is None and sig.index in wrapper_by_idx:
            tname, tb, te, vsig, esig = wrapper_by_idx[sig.index]
            if vsig.ret_type != esig.ret_type:
                raise CompileError("E_TYPE_MISMATCH", f"Test '{tname}' body vs :expect type mismatch", tb.line, tb.col, expected=esig.ret_type, actual=vsig.ret_type)
            code = b'\x10' + encode_uleb128(vsig.index) + b'\x10' + encode_uleb128(esig.index) + b'\x46'
            body_bytes = encode_uleb128(0) + code + b'\x0b'
            bodies.append(encode_uleb128(len(body_bytes)) + body_bytes)
        else:
            bodies.append(compile_func(sig, body, funcs, structs, valid_types, intern_bytes, consts))
    heap_start = static_base + len(static_data)
    return build_wasm(func_asts, bodies, bytes(static_data), static_base, heap_start), test_exports


def compile_func(sig: FuncSig, body: Any, funcs: Dict[str, FuncSig],
                 structs: Dict[str, StructDef], valid_types: set, intern_bytes, consts: Dict[str, Tuple[str, Any]] = None) -> bytes:
    if consts is None:
        consts = {}
    env: Dict[str, Tuple[int, str]] = {}
    for idx, (pname, ptype) in enumerate(sig.params):
        env[pname] = (idx, ptype)
    extra_locals: List[str] = []
    inferred_scalar_ret: List[Optional[str]] = [None]
    if sig.name.startswith('__test_val__'):
        _root_path = f"test[{sig.name[len('__test_val__'):]}].:body"
    elif sig.name.startswith('__test_exp__'):
        _root_path = f"test[{sig.name[len('__test_exp__'):]}].:expect"
    else:
        _root_path = f"fn[{sig.name}].:body"
    path_stack: List[str] = [_root_path]

    def alloc_local(ty: str) -> int:
        idx = len(sig.params) + len(extra_locals)
        extra_locals.append(ty)
        return idx

    def require_effect(node: Any, op_name: str, needed: str):
        if EFFECT_RANK[sig.effects] < EFFECT_RANK[needed]:
            raise CompileError("E_EFFECT_VIOLATION",
                               f"'{op_name}' requires :effects {needed} (or higher), but '{sig.name}' is declared {sig.effects}",
                               node.line, node.col, expected=needed, actual=sig.effects)

    def require_alloc(node: Any, op_name: str):
        require_effect(node, op_name, 'alloc')

    def require_mem(node: Any, op_name: str):
        require_effect(node, op_name, 'mem')

    block_depth = 0
    loop_stack: List[int] = []  # stores depth of the enclosing while/loop's inner `loop`
    loop_has_break: List[bool] = []  # tracks whether current loop executes a break
    arena_stack: List[Tuple[int, int]] = []  # (mark_local_idx, len(loop_stack) on entry)
    var_arena_depth: Dict[int, int] = {}  # local_idx -> arena depth where value may reside

    def is_heap_ref_type(ty: str) -> bool:
        return ty not in ('i32', 'bool', 'Unit', '⊥')

    def expr_arena_depth(n: Any, cur_e: Dict[str, Tuple[int, str]]) -> int:
        if isinstance(n, Atom):
            if n.kind == 'IDENT' and n.value in cur_e:
                return var_arena_depth.get(cur_e[n.value][0], 0)
            return 0
        if isinstance(n, Form):
            if n.kind == 'BRACE' and n.items:
                return expr_arena_depth(n.items[-1], cur_e)
            if n.kind == 'ANGLE' and n.items and isinstance(n.items[0], Atom):
                h = n.items[0].value
                if h in ('new', 'bytes_new', 'bytes_slice', 'bytes_cat', 'vec_new', 'vec_to_bytes', 'list_new'):
                    return len(arena_stack)
                if h == 'let':
                    a = {}
                    it_l = n.items[1:]
                    for ii in range(0, len(it_l) - 1, 2):
                        if isinstance(it_l[ii], Atom):
                            a[it_l[ii].value] = it_l[ii + 1]
                    if ':in' in a:
                        return expr_arena_depth(a[':in'], cur_e)
                    return 0
                if h == 'if':
                    a = {}
                    it_l = n.items[1:]
                    for ii in range(0, len(it_l) - 1, 2):
                        if isinstance(it_l[ii], Atom):
                            a[it_l[ii].value] = it_l[ii + 1]
                    return max(expr_arena_depth(a.get(':then'), cur_e), expr_arena_depth(a.get(':else'), cur_e))
                if h in ('cond', 'match'):
                    mx = 0
                    it_l = n.items[1:]
                    for ii in range(0, len(it_l) - 1, 2):
                        if isinstance(it_l[ii], Atom) and it_l[ii].value == ':cases' and isinstance(it_l[ii + 1], Form):
                            for cpair in it_l[ii + 1].items:
                                if isinstance(cpair, Form) and len(cpair.items) == 2:
                                    mx = max(mx, expr_arena_depth(cpair.items[1], cur_e))
                        elif isinstance(it_l[ii], Atom) and it_l[ii].value == ':else':
                            mx = max(mx, expr_arena_depth(it_l[ii + 1], cur_e))
                    return mx
        return 0

    def check_store_escape(target_node: Any, val_node: Any, val_ty: str, cur_e: Dict[str, Tuple[int, str]], err_node: Any, ctx: str):
        if not arena_stack or not is_heap_ref_type(val_ty):
            return
        vd = expr_arena_depth(val_node, cur_e)
        td = expr_arena_depth(target_node, cur_e)
        if vd > td:
            raise CompileError(
                "E_ARENA_ESCAPE",
                f"Cannot store arena-allocated '{val_ty}' (depth {vd}) into outer {ctx} (depth {td}) (prevents dangling pointers)",
                err_node.line, err_node.col,
                expected=f"arena_depth<={td}", actual=f"arena_depth={vd}"
            )

    def unify_types(t1: str, t2: str) -> Optional[str]:
        if t1 == '⊥':
            return t2
        if t2 == '⊥':
            return t1
        if t1 == t2:
            return t1
        return None

    def emit_ensure_heap() -> bytes:
        end_l = alloc_local('i32')
        cur_l = alloc_local('i32')
        return (
            b'\x23\x00\x21' + encode_uleb128(end_l) +
            b'\x3f\x00\x41\x10\x74\x21' + encode_uleb128(cur_l) +
            b'\x20' + encode_uleb128(end_l) + b'\x20' + encode_uleb128(cur_l) + b'\x4b' +
            b'\x04\x40' +
            b'\x20' + encode_uleb128(end_l) + b'\x20' + encode_uleb128(cur_l) + b'\x6b' +
            b'\x41\xff\xff\x03\x6a' +
            b'\x41\x10\x76' +
            b'\x40\x00' +
            b'\x41\x7f\x46\x04\x40\x00\x0b' +
            b'\x0b'
        )

    def emit(node: Any, cur_env: Dict[str, Tuple[int, str]]) -> Tuple[str, bytes]:
        try:
            if (isinstance(node, Form) and node.kind == 'ANGLE' and node.items
                    and isinstance(node.items[0], Atom) and node.items[0].kind == 'IDENT'):
                op_name = node.items[0].value
                seg = op_name
                if op_name == 'call':
                    for j in range(1, len(node.items) - 1):
                        if (isinstance(node.items[j], Atom) and node.items[j].kind == 'KEYWORD'
                                and node.items[j].value == ':fn'
                                and isinstance(node.items[j + 1], Atom)
                                and node.items[j + 1].kind == 'IDENT'):
                            seg = f"call[{node.items[j + 1].value}]"
                            break
                path_stack.append(seg)
                try:
                    return _emit_inner(node, cur_env)
                except CompileError as _ce:
                    if 'ast_path' not in _ce.payload.get('error', {}):
                        _ce.payload['error']['ast_path'] = '.'.join(path_stack)
                    raise
                finally:
                    path_stack.pop()
            return _emit_inner(node, cur_env)
        except CompileError as _ce:
            if 'ast_path' not in _ce.payload.get('error', {}):
                _ce.payload['error']['ast_path'] = '.'.join(path_stack)
            raise

    def _emit_inner(node: Any, cur_env: Dict[str, Tuple[int, str]]) -> Tuple[str, bytes]:
        nonlocal block_depth
        if isinstance(node, Atom):
            if node.kind == 'INT':
                return 'i32', b'\x41' + encode_sleb128(node.value)
            if node.kind == 'BOOL':
                return 'bool', b'\x41' + encode_sleb128(1 if node.value else 0)
            if node.kind == 'BYTES_LIT':
                ptr = intern_bytes(node.value)
                return 'Bytes', b'\x41' + encode_sleb128(ptr)
            if node.kind == 'IDENT':
                if node.value == 'unit':
                    return 'Unit', b''
                if node.value in cur_env:
                    idx, ty = cur_env[node.value]
                    return ty, b'\x20' + encode_uleb128(idx)
                if node.value in consts:
                    cty, cval = consts[node.value]
                    if cty == 'i32':
                        return 'i32', b'\x41' + encode_sleb128(cval)
                    return 'bool', b'\x41' + encode_sleb128(1 if cval else 0)
                raise CompileError("E_UNDEFINED_VAR", f"Undefined variable '{node.value}'", node.line, node.col)
            raise CompileError("E_SYNTAX", "Unexpected label or atom", node.line, node.col)

        if isinstance(node, Form) and node.kind == 'BRACE':
            if not node.items:
                return 'Unit', b''
            block_env = dict(cur_env)
            code = bytearray()
            last_ty = 'Unit'
            for i, stmt in enumerate(node.items):
                is_last = (i == len(node.items) - 1)
                path_stack.append(f"[{i}]")
                try:
                    if (isinstance(stmt, Form) and stmt.kind == 'ANGLE' and stmt.items
                            and isinstance(stmt.items[0], Atom) and stmt.items[0].kind == 'IDENT'
                            and stmt.items[0].value == 'let'):
                        args = extract_labeled_args(stmt.items[1:], stmt.line, stmt.col,
                                                    [':name', ':type', ':val'], optional=[':in'])
                        if ':in' not in args:
                            if is_last:
                                raise CompileError("E_SYNTAX", "Flat 'let' without ':in' cannot be the last item in ⦃...⦄", stmt.line, stmt.col)
                            vn, vt = args[':name'], args[':type']
                            if not isinstance(vn, Atom) or vn.kind != 'IDENT':
                                raise CompileError("E_SYNTAX", ":name must be identifier", vn.line, vn.col)
                            path_stack.append(f"let[{vn.value}]")
                            try:
                                if not isinstance(vt, Atom) or not is_valid_type(vt.value, valid_types, allow_unit=False):
                                    raise CompileError("E_UNKNOWN_TYPE", f"Invalid type '{getattr(vt, 'value', vt)}'", vt.line, vt.col)
                                it, ic = emit(args[':val'], block_env)
                                if it != vt.value:
                                    raise CompileError("E_TYPE_MISMATCH", f"Initializer for '{vn.value}'", args[':val'].line, args[':val'].col, expected=vt.value, actual=it)
                            finally:
                                path_stack.pop()
                            idx = alloc_local(vt.value)
                            block_env[vn.value] = (idx, vt.value)
                            var_arena_depth[idx] = expr_arena_depth(args[':val'], block_env) if is_heap_ref_type(vt.value) else 0
                            code.extend(ic)
                            code.append(0x21)
                            code.extend(encode_uleb128(idx))
                            continue

                    st, sc = emit(stmt, block_env)
                    code.extend(sc)
                    if not is_last and st not in ('Unit', '⊥'):
                        code.append(0x1a)
                    last_ty = st
                finally:
                    path_stack.pop()
            return last_ty, bytes(code)

        if not isinstance(node, Form) or node.kind != 'ANGLE' or not node.items:
            raise CompileError("E_SYNTAX", "Expected ⟨...⟩ or ⦃...⦄", node.line, node.col)

        head = node.items[0]
        if not isinstance(head, Atom) or head.kind != 'IDENT':
            raise CompileError("E_SYNTAX", "Operator must be identifier", head.line, head.col)
        op = head.value

        if op == '¬':
            if len(node.items) != 2:
                raise CompileError("E_ARITY", "¬ expects 1 argument", node.line, node.col)
            t, c = emit(node.items[1], cur_env)
            if t != 'bool':
                raise CompileError("E_TYPE_MISMATCH", "¬ expects bool", node.items[1].line, node.items[1].col, expected='bool', actual=t)
            return 'bool', c + b'\x45'

        if op in ('∧', '∨'):
            if len(node.items) < 3:
                raise CompileError("E_ARITY", f"'{op}' expects at least 2 arguments", node.line, node.col)
            operands = []
            base_depth = block_depth
            for idx_op, arg_node in enumerate(node.items[1:]):
                block_depth = base_depth + idx_op
                at, ac = emit(arg_node, cur_env)
                if at != 'bool':
                    block_depth = base_depth
                    raise CompileError("E_TYPE_MISMATCH", f"Operand {idx_op + 1} of '{op}' must be bool", arg_node.line, arg_node.col, expected='bool', actual=at)
                operands.append(ac)
            block_depth = base_depth
            out = operands[-1]
            for ac in reversed(operands[:-1]):
                if op == '∧':
                    out = ac + b'\x04\x7f' + out + b'\x05\x41\x00\x0b'
                else:
                    out = ac + b'\x04\x7f\x41\x01\x05' + out + b'\x0b'
            return 'bool', out

        if op == 'mul_div':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':a', ':b', ':d'])
            at, ac = emit(args[':a'], cur_env)
            bt, bc = emit(args[':b'], cur_env)
            dt, dc = emit(args[':d'], cur_env)
            if at != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":a of 'mul_div' must be i32", args[':a'].line, args[':a'].col, expected='i32', actual=at)
            if bt != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":b of 'mul_div' must be i32", args[':b'].line, args[':b'].col, expected='i32', actual=bt)
            if dt != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":d of 'mul_div' must be i32", args[':d'].line, args[':d'].col, expected='i32', actual=dt)
            # i64 widening intermediate: i32.wrap_i64((i64.extend_i32_s(a) * i64.extend_i32_s(b)) / i64.extend_i32_s(d))
            return 'i32', ac + b'\xac' + bc + b'\xac\x7e' + dc + b'\xac\x7f\xa7'

        if op == 'with_arena':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':body'])
            mark_tmp = alloc_local('i32')
            arena_stack.append((mark_tmp, len(loop_stack)))
            try:
                bt, bc = emit(args[':body'], cur_env)
            finally:
                arena_stack.pop()
            if bt not in ('i32', 'bool', 'Unit', '⊥'):
                raise CompileError(
                    "E_ARENA_ESCAPE",
                    f"'with_arena' body cannot return heap reference type '{bt}' (prevents dangling pointers)",
                    args[':body'].line, args[':body'].col,
                    expected='i32|bool|Unit', actual=bt
                )
            save = b'\x23\x00\x21' + encode_uleb128(mark_tmp)
            restore = b'\x20' + encode_uleb128(mark_tmp) + b'\x24\x00'
            if bt in ('i32', 'bool'):
                res_tmp = alloc_local('i32')
                return bt, save + bc + b'\x21' + encode_uleb128(res_tmp) + restore + b'\x20' + encode_uleb128(res_tmp)
            if bt == 'Unit':
                return 'Unit', save + bc + restore
            return '⊥', save + bc

        if op == 'in_range':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':val', ':lo', ':hi'])
            vt, vc = emit(args[':val'], cur_env)
            if vt != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":val of 'in_range' must be i32", args[':val'].line, args[':val'].col, expected='i32', actual=vt)
            lt, lc = emit(args[':lo'], cur_env)
            if lt != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":lo of 'in_range' must be i32", args[':lo'].line, args[':lo'].col, expected='i32', actual=lt)
            ht, hc = emit(args[':hi'], cur_env)
            if ht != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":hi of 'in_range' must be i32", args[':hi'].line, args[':hi'].col, expected='i32', actual=ht)
            tmp_v = alloc_local('i32')
            tmp_lo = alloc_local('i32')
            # Evaluate left-to-right: val, lo, hi; check (lo <= val) && (val <= hi)
            tmp_hi = alloc_local('i32')
            # Evaluate left-to-right: val, lo, hi; return (lo <= val) & (val <= hi)
            code = (
                vc + b'\x21' + encode_uleb128(tmp_v)
                + lc + b'\x21' + encode_uleb128(tmp_lo)
                + hc + b'\x21' + encode_uleb128(tmp_hi)
                + b'\x20' + encode_uleb128(tmp_lo) + b'\x20' + encode_uleb128(tmp_v) + b'\x4c'
                + b'\x20' + encode_uleb128(tmp_v) + b'\x20' + encode_uleb128(tmp_hi) + b'\x4c'
                + b'\x71'  # i32.and (both are pure boolean comparisons 0/1)
            )
            return 'bool', code

        if op in ('≡', '≠'):
            if len(node.items) != 3:
                raise CompileError("E_ARITY", f"'{op}' expects 2 arguments", node.line, node.col)
            lt, lc = emit(node.items[1], cur_env)
            rt, rc = emit(node.items[2], cur_env)
            if lt not in ('i32', 'bool'):
                raise CompileError("E_TYPE_MISMATCH", f"Left operand of '{op}' must be i32 or bool", node.items[1].line, node.items[1].col, expected='i32|bool', actual=lt)
            if lt != rt:
                raise CompileError("E_TYPE_MISMATCH", f"Right operand of '{op}' must match left", node.items[2].line, node.items[2].col, expected=lt, actual=rt)
            opcode = 0x46 if op == '≡' else 0x47
            return 'bool', lc + rc + bytes([opcode])

        if op in BIN_OPS:
            if len(node.items) != 3:
                raise CompileError("E_ARITY", f"'{op}' expects 2 arguments", node.line, node.col)
            (el, er), ret_ty, opcode = BIN_OPS[op]
            lt, lc = emit(node.items[1], cur_env)
            rt, rc = emit(node.items[2], cur_env)
            if lt != el:
                raise CompileError("E_TYPE_MISMATCH", f"Left operand of '{op}'", node.items[1].line, node.items[1].col, expected=el, actual=lt)
            if rt != er:
                raise CompileError("E_TYPE_MISMATCH", f"Right operand of '{op}'", node.items[2].line, node.items[2].col, expected=er, actual=rt)
            return ret_ty, lc + rc + bytes([opcode])

        if op == 'let':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':name', ':type', ':val', ':in'])
            vn, vt = args[':name'], args[':type']
            if not isinstance(vn, Atom) or vn.kind != 'IDENT':
                raise CompileError("E_SYNTAX", ":name must be identifier", vn.line, vn.col)
            if not isinstance(vt, Atom) or not is_valid_type(vt.value, valid_types, allow_unit=False):
                raise CompileError("E_UNKNOWN_TYPE", f"Invalid type '{getattr(vt, 'value', vt)}'", vt.line, vt.col)
            it, ic = emit(args[':val'], cur_env)
            if it != vt.value:
                raise CompileError("E_TYPE_MISMATCH", f"Initializer for '{vn.value}'", args[':val'].line, args[':val'].col, expected=vt.value, actual=it)
            idx = alloc_local(vt.value)
            new_env = dict(cur_env)
            new_env[vn.value] = (idx, vt.value)
            var_arena_depth[idx] = expr_arena_depth(args[':val'], cur_env) if is_heap_ref_type(vt.value) else 0
            bt, bc = emit(args[':in'], new_env)
            return bt, ic + b'\x21' + encode_uleb128(idx) + bc

        if op == '≔':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':var', ':val'])
            vn = args[':var']
            if not isinstance(vn, Atom) or vn.kind != 'IDENT' or vn.value not in cur_env:
                raise CompileError("E_UNDEFINED_VAR", f"Undefined variable '{getattr(vn, 'value', vn)}'", vn.line, vn.col)
            idx, vty = cur_env[vn.value]
            vt, vc = emit(args[':val'], cur_env)
            if vt != vty:
                raise CompileError("E_TYPE_MISMATCH", f"Assignment to '{vn.value}'", args[':val'].line, args[':val'].col, expected=vty, actual=vt)
            check_store_escape(vn, args[':val'], vt, cur_env, args[':val'], f"variable '{vn.value}'")
            return 'Unit', vc + b'\x21' + encode_uleb128(idx)

        if op == 'when':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':cond', ':then'])
            ct, cc = emit(args[':cond'], cur_env)
            if ct != 'bool':
                raise CompileError("E_TYPE_MISMATCH", ":cond must be bool", args[':cond'].line, args[':cond'].col, expected='bool', actual=ct)
            block_depth += 1
            tt, tc = emit(args[':then'], cur_env)
            block_depth -= 1
            if tt not in ('Unit', '⊥'):
                raise CompileError("E_TYPE_MISMATCH", ":then of 'when' must return Unit or ⊥", args[':then'].line, args[':then'].col, expected='Unit', actual=tt)
            return 'Unit', cc + b'\x04\x40' + tc + b'\x0b'

        if op == 'if':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':cond', ':then', ':else'])
            ct, cc = emit(args[':cond'], cur_env)
            if ct != 'bool':
                raise CompileError("E_TYPE_MISMATCH", ":cond must be bool", args[':cond'].line, args[':cond'].col, expected='bool', actual=ct)
            block_depth += 1
            tt, tc = emit(args[':then'], cur_env)
            et, ec = emit(args[':else'], cur_env)
            block_depth -= 1
            res_ty = unify_types(tt, et)
            if res_ty is None:
                raise CompileError("E_TYPE_MISMATCH", ":then and :else must match", args[':else'].line, args[':else'].col, expected=tt, actual=et)
            block_ty = b'\x40' if res_ty in ('Unit', '⊥') else b'\x7f'
            return res_ty, cc + b'\x04' + block_ty + tc + b'\x05' + ec + b'\x0b'

        if op == 'cond':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':cases', ':else'])
            cform = args[':cases']
            if not isinstance(cform, Form) or cform.kind != 'BRACK':
                raise CompileError("E_SYNTAX", ":cases must be ⟦...⟧", cform.line, cform.col)
            if not cform.items:
                raise CompileError("E_SYNTAX", ":cases must not be empty", cform.line, cform.col)
            case_pairs = []
            expected_ty = None
            base_depth = block_depth
            for k, item in enumerate(cform.items):
                if not isinstance(item, Form) or item.kind != 'PAREN' or len(item.items) != 2:
                    raise CompileError("E_SYNTAX", "Each case in :cases must be (cond expr)", item.line, item.col)
                block_depth = base_depth + k
                ct, cc = emit(item.items[0], cur_env)
                if ct != 'bool':
                    raise CompileError("E_TYPE_MISMATCH", "cond case condition must be bool", item.items[0].line, item.items[0].col, expected='bool', actual=ct)
                block_depth = base_depth + k + 1
                bt, bc = emit(item.items[1], cur_env)
                if expected_ty is None:
                    expected_ty = bt
                else:
                    unified = unify_types(expected_ty, bt)
                    if unified is None:
                        raise CompileError("E_TYPE_MISMATCH", "All cond branches must have the same type", item.items[1].line, item.items[1].col, expected=expected_ty, actual=bt)
                    expected_ty = unified
                case_pairs.append((cc, bc))
            block_depth = base_depth + len(cform.items)
            et, ec = emit(args[':else'], cur_env)
            block_depth = base_depth
            res_ty = unify_types(expected_ty, et)
            if res_ty is None:
                raise CompileError("E_TYPE_MISMATCH", ":else must match cond branch type", args[':else'].line, args[':else'].col, expected=expected_ty, actual=et)
            block_ty = b'\x40' if res_ty in ('Unit', '⊥') else b'\x7f'
            out = ec
            for cc, bc in reversed(case_pairs):
                out = cc + b'\x04' + block_ty + bc + b'\x05' + out + b'\x0b'
            return res_ty, out

        if op == 'match':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':val', ':cases', ':else'])
            vt, vc = emit(args[':val'], cur_env)
            if vt not in ('i32', 'bool'):
                raise CompileError("E_TYPE_MISMATCH", ":val of 'match' must be i32 or bool", args[':val'].line, args[':val'].col, expected='i32|bool', actual=vt)
            cform = args[':cases']
            if not isinstance(cform, Form) or cform.kind != 'BRACK':
                raise CompileError("E_SYNTAX", ":cases must be ⟦...⟧", cform.line, cform.col)
            if not cform.items:
                raise CompileError("E_SYNTAX", ":cases must not be empty", cform.line, cform.col)
            tmp_val = alloc_local(vt)
            case_pairs = []
            expected_ty = None
            base_depth = block_depth
            for k, item in enumerate(cform.items):
                if not isinstance(item, Form) or item.kind != 'PAREN' or len(item.items) != 2:
                    raise CompileError("E_SYNTAX", "Each case in match :cases must be (lit expr)", item.line, item.col)
                pat = item.items[0]
                if isinstance(pat, Atom) and pat.kind == 'IDENT' and pat.value in consts:
                    cty, cval = consts[pat.value]
                    if cty != vt:
                        raise CompileError("E_TYPE_MISMATCH", f"match const '{pat.value}' type mismatch", pat.line, pat.col, expected=vt, actual=cty)
                    pat_code = b'\x41' + encode_sleb128(cval if vt == 'i32' else (1 if cval else 0))
                elif vt == 'i32':
                    if not isinstance(pat, Atom) or pat.kind != 'INT':
                        raise CompileError("E_TYPE_MISMATCH", "match pattern must be i32 literal or const", pat.line, pat.col, expected='i32', actual=getattr(pat, 'kind', 'FORM'))
                    pat_code = b'\x41' + encode_sleb128(pat.value)
                else:
                    if not isinstance(pat, Atom) or pat.kind != 'BOOL':
                        raise CompileError("E_TYPE_MISMATCH", "match pattern must be bool literal or const", pat.line, pat.col, expected='bool', actual=getattr(pat, 'kind', 'FORM'))
                    pat_code = b'\x41' + encode_sleb128(1 if pat.value else 0)
                cc = b'\x20' + encode_uleb128(tmp_val) + pat_code + b'\x46'
                block_depth = base_depth + k + 1
                bt, bc = emit(item.items[1], cur_env)
                if expected_ty is None:
                    expected_ty = bt
                else:
                    unified = unify_types(expected_ty, bt)
                    if unified is None:
                        block_depth = base_depth
                        raise CompileError("E_TYPE_MISMATCH", "All match branches must have the same type", item.items[1].line, item.items[1].col, expected=expected_ty, actual=bt)
                    expected_ty = unified
                case_pairs.append((cc, bc))
            block_depth = base_depth + len(cform.items)
            et, ec = emit(args[':else'], cur_env)
            block_depth = base_depth
            res_ty = unify_types(expected_ty, et)
            if res_ty is None:
                raise CompileError("E_TYPE_MISMATCH", ":else must match match branch type", args[':else'].line, args[':else'].col, expected=expected_ty, actual=et)
            block_ty = b'\x40' if res_ty in ('Unit', '⊥') else b'\x7f'
            out = ec
            for cc, bc in reversed(case_pairs):
                out = cc + b'\x04' + block_ty + bc + b'\x05' + out + b'\x0b'
            return res_ty, vc + b'\x21' + encode_uleb128(tmp_val) + out

        if op == 'while':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':cond', ':body'])
            block_depth += 2  # outer block + inner loop
            loop_stack.append(block_depth)
            loop_has_break.append(False)
            ct, cc = emit(args[':cond'], cur_env)
            if ct != 'bool':
                raise CompileError("E_TYPE_MISMATCH", ":cond must be bool", args[':cond'].line, args[':cond'].col, expected='bool', actual=ct)
            bt, bc = emit(args[':body'], cur_env)
            loop_stack.pop()
            loop_has_break.pop()
            block_depth -= 2
            drop_b = b'' if bt in ('Unit', '⊥') else b'\x1a'
            loop_code = (
                b'\x02\x40\x03\x40'
                + cc + b'\x45\x0d\x01'
                + bc + drop_b + b'\x0c\x00\x0b\x0b'
            )
            return 'Unit', loop_code

        if op == 'loop':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':body'])
            block_depth += 2  # outer block + inner loop
            loop_stack.append(block_depth)
            loop_has_break.append(False)
            bt, bc = emit(args[':body'], cur_env)
            loop_stack.pop()
            has_brk = loop_has_break.pop()
            block_depth -= 2
            drop_b = b'' if bt in ('Unit', '⊥') else b'\x1a'
            loop_code = (
                b'\x02\x40\x03\x40'
                + bc + drop_b + b'\x0c\x00\x0b\x0b'
            )
            return ('Unit' if has_brk else '⊥'), loop_code

        if op == 'break':
            if len(node.items) != 1:
                raise CompileError("E_ARITY", "'break' takes no arguments", node.line, node.col)
            if not loop_stack:
                raise CompileError("E_CONTROL_FLOW", "'break' used outside of 'while'/'loop'", node.line, node.col)
            loop_has_break[-1] = True
            rel_depth = (block_depth - loop_stack[-1]) + 1
            restore_prefix = b''
            target_ld = len(loop_stack)
            for amark, entry_ld in arena_stack:
                if entry_ld >= target_ld:
                    restore_prefix = b'\x20' + encode_uleb128(amark) + b'\x24\x00'
                    break
            return '⊥', restore_prefix + b'\x0c' + encode_uleb128(rel_depth)

        if op == 'continue':
            if len(node.items) != 1:
                raise CompileError("E_ARITY", "'continue' takes no arguments", node.line, node.col)
            if not loop_stack:
                raise CompileError("E_CONTROL_FLOW", "'continue' used outside of 'while'/'loop'", node.line, node.col)
            rel_depth = block_depth - loop_stack[-1]
            restore_prefix = b''
            target_ld = len(loop_stack)
            for amark, entry_ld in arena_stack:
                if entry_ld >= target_ld:
                    restore_prefix = b'\x20' + encode_uleb128(amark) + b'\x24\x00'
                    break
            return '⊥', restore_prefix + b'\x0c' + encode_uleb128(rel_depth)

        if op == 'return':
            if sig.ret_type == 'Unit':
                restore_prefix = (b'\x20' + encode_uleb128(arena_stack[0][0]) + b'\x24\x00') if arena_stack else b''
                if len(node.items) == 1:
                    return '⊥', restore_prefix + b'\x0f'
                args = extract_labeled_args(node.items[1:], node.line, node.col, [':val'])
                vt, vc = emit(args[':val'], cur_env)
                if vt != 'Unit':
                    raise CompileError("E_TYPE_MISMATCH", f"return in Unit function '{sig.name}'", args[':val'].line, args[':val'].col, expected='Unit', actual=vt)
                return '⊥', vc + restore_prefix + b'\x0f'
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':val'])
            vt, vc = emit(args[':val'], cur_env)
            if sig.ret_type == '__scalar__':
                if vt not in ('i32', 'bool'):
                    raise CompileError("E_TYPE_MISMATCH", f"return value in test '{sig.name}' must be i32 or bool", args[':val'].line, args[':val'].col, expected='i32|bool', actual=vt)
                if inferred_scalar_ret[0] is None:
                    inferred_scalar_ret[0] = vt
                elif vt != inferred_scalar_ret[0]:
                    raise CompileError("E_TYPE_MISMATCH", f"return value type mismatch in '{sig.name}'", args[':val'].line, args[':val'].col, expected=inferred_scalar_ret[0], actual=vt)
            elif vt != sig.ret_type:
                raise CompileError("E_TYPE_MISMATCH", f"return value type mismatch in '{sig.name}'", args[':val'].line, args[':val'].col, expected=sig.ret_type, actual=vt)
            if arena_stack:
                if vt not in ('i32', 'bool', 'Unit', '⊥'):
                    raise CompileError(
                        "E_ARENA_ESCAPE",
                        f"Cannot early-return heap reference type '{vt}' from inside 'with_arena' (prevents dangling pointers)",
                        args[':val'].line, args[':val'].col,
                        expected='i32|bool|Unit', actual=vt
                    )
                res_tmp = alloc_local('i32')
                restore_code = b'\x20' + encode_uleb128(arena_stack[0][0]) + b'\x24\x00'
                return '⊥', vc + b'\x21' + encode_uleb128(res_tmp) + restore_code + b'\x20' + encode_uleb128(res_tmp) + b'\x0f'
            return '⊥', vc + b'\x0f'

        # --- Structs: new / get / set ---
        if op == 'new':
            require_alloc(node, 'new')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':type', ':fields'])
            tnode, fform = args[':type'], args[':fields']
            if not isinstance(tnode, Atom) or tnode.value not in structs:
                raise CompileError("E_UNKNOWN_TYPE", f"Unknown struct '{getattr(tnode, 'value', tnode)}'", tnode.line, tnode.col)
            sdef = structs[tnode.value]
            if not isinstance(fform, Form) or fform.kind != 'BRACK':
                raise CompileError("E_SYNTAX", ":fields must be ⟦...⟧", fform.line, fform.col)
            req = [f":{fn}" for fn, _ in sdef.fields]
            fvals = extract_labeled_args(fform.items, fform.line, fform.col, req)
            ptr_tmp = alloc_local('i32')
            code = bytearray()
            # ptr = heap_ptr; heap_ptr += size
            code.extend(b'\x23\x00\x22' + encode_uleb128(ptr_tmp))
            code.extend(b'\x41' + encode_sleb128(sdef.size) + b'\x6a\x24\x00')
            code.extend(emit_ensure_heap())
            for fname, ftype in sdef.fields:
                off, _ = sdef.offsets[fname]
                vt, vc = emit(fvals[f":{fname}"], cur_env)
                if vt != ftype:
                    raise CompileError("E_TYPE_MISMATCH", f"Field '{fname}' of '{sdef.name}'",
                                       fvals[f":{fname}"].line, fvals[f":{fname}"].col, expected=ftype, actual=vt)
                code.extend(b'\x20' + encode_uleb128(ptr_tmp))
                code.extend(vc)
                code.extend(b'\x36\x02' + encode_uleb128(off))
            code.extend(b'\x20' + encode_uleb128(ptr_tmp))
            return sdef.name, bytes(code)

        if op == 'get':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':val', ':field'])
            vt, vc = emit(args[':val'], cur_env)
            if vt not in structs:
                raise CompileError("E_TYPE_MISMATCH", ":val must be a struct", args[':val'].line, args[':val'].col, expected='struct', actual=vt)
            sdef = structs[vt]
            fn = args[':field']
            if not isinstance(fn, Atom) or fn.kind != 'IDENT' or fn.value not in sdef.offsets:
                raise CompileError("E_UNKNOWN_FIELD", f"Struct '{vt}' has no field '{getattr(fn, 'value', fn)}'", fn.line, fn.col)
            off, ftype = sdef.offsets[fn.value]
            return ftype, vc + b'\x28\x02' + encode_uleb128(off)

        if op == 'set':
            require_mem(node, 'set')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':val', ':field', ':to'])
            vt, vc = emit(args[':val'], cur_env)
            if vt not in structs:
                raise CompileError("E_TYPE_MISMATCH", ":val must be a struct", args[':val'].line, args[':val'].col, expected='struct', actual=vt)
            sdef = structs[vt]
            fn = args[':field']
            if not isinstance(fn, Atom) or fn.kind != 'IDENT' or fn.value not in sdef.offsets:
                raise CompileError("E_UNKNOWN_FIELD", f"Struct '{vt}' has no field '{getattr(fn, 'value', fn)}'", fn.line, fn.col)
            off, ftype = sdef.offsets[fn.value]
            tt, tc = emit(args[':to'], cur_env)
            if tt != ftype:
                raise CompileError("E_TYPE_MISMATCH", f"Field '{fn.value}' of '{vt}'", args[':to'].line, args[':to'].col, expected=ftype, actual=tt)
            check_store_escape(args[':val'], args[':to'], tt, cur_env, args[':to'], f"field '{vt}.{fn.value}'")
            return 'Unit', vc + tc + b'\x36\x02' + encode_uleb128(off)

        # --- Fixed Bytes ---
        if op == 'bytes_new':
            require_alloc(node, 'bytes_new')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':len'])
            lt, lc = emit(args[':len'], cur_env)
            if lt != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":len must be i32", args[':len'].line, args[':len'].col, expected='i32', actual=lt)
            len_tmp, ptr_tmp = alloc_local('i32'), alloc_local('i32')
            code = (
                lc + b'\x22' + encode_uleb128(len_tmp) +
                b'\x41\x00\x48\x04\x40\x00\x0b' +
                b'\x23\x00\x22' + encode_uleb128(ptr_tmp) +
                b'\x41\x04\x6a' +
                b'\x20' + encode_uleb128(len_tmp) + b'\x6a\x24\x00' + emit_ensure_heap() +
                b'\x20' + encode_uleb128(ptr_tmp) + b'\x20' + encode_uleb128(len_tmp) + b'\x36\x02\x00' +
                b'\x20' + encode_uleb128(ptr_tmp)
            )
            return 'Bytes', code

        if op == 'bytes_slice':
            require_alloc(node, 'bytes_slice')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':buf', ':start', ':end'])
            bt, bc = emit(args[':buf'], cur_env)
            st, sc = emit(args[':start'], cur_env)
            et, ec = emit(args[':end'], cur_env)
            if bt != 'Bytes':
                raise CompileError("E_TYPE_MISMATCH", ":buf must be Bytes", args[':buf'].line, args[':buf'].col, expected='Bytes', actual=bt)
            if st != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":start must be i32", args[':start'].line, args[':start'].col, expected='i32', actual=st)
            if et != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":end must be i32", args[':end'].line, args[':end'].col, expected='i32', actual=et)
            b_tmp, s_tmp, e_tmp, blen_tmp, out_len, dst_tmp, i_tmp = (alloc_local('i32') for _ in range(7))
            code = (
                bc + b'\x22' + encode_uleb128(b_tmp) +
                b'\x28\x02\x00\x21' + encode_uleb128(blen_tmp) +
                sc + b'\x21' + encode_uleb128(s_tmp) +
                ec + b'\x21' + encode_uleb128(e_tmp) +
                # clamp s to [0, blen]
                b'\x20' + encode_uleb128(s_tmp) + b'\x41\x00\x48\x04\x40\x41\x00\x21' + encode_uleb128(s_tmp) + b'\x0b' +
                b'\x20' + encode_uleb128(s_tmp) + b'\x20' + encode_uleb128(blen_tmp) + b'\x4a\x04\x40\x20' + encode_uleb128(blen_tmp) + b'\x21' + encode_uleb128(s_tmp) + b'\x0b' +
                # clamp e to [0, blen]
                b'\x20' + encode_uleb128(e_tmp) + b'\x41\x00\x48\x04\x40\x41\x00\x21' + encode_uleb128(e_tmp) + b'\x0b' +
                b'\x20' + encode_uleb128(e_tmp) + b'\x20' + encode_uleb128(blen_tmp) + b'\x4a\x04\x40\x20' + encode_uleb128(blen_tmp) + b'\x21' + encode_uleb128(e_tmp) + b'\x0b' +
                # out_len = (e > s) ? (e - s) : 0
                b'\x20' + encode_uleb128(e_tmp) + b'\x20' + encode_uleb128(s_tmp) + b'\x4a\x04\x7f' +
                b'\x20' + encode_uleb128(e_tmp) + b'\x20' + encode_uleb128(s_tmp) + b'\x6b' +
                b'\x05\x41\x00\x0b\x21' + encode_uleb128(out_len) +
                # allocate dst_tmp with 4 + out_len bytes
                b'\x23\x00\x22' + encode_uleb128(dst_tmp) +
                b'\x41\x04\x6a' + b'\x20' + encode_uleb128(out_len) + b'\x6a\x24\x00' + emit_ensure_heap() +
                b'\x20' + encode_uleb128(dst_tmp) + b'\x20' + encode_uleb128(out_len) + b'\x36\x02\x00' +
                # copy loop
                b'\x41\x00\x21' + encode_uleb128(i_tmp) +
                b'\x02\x40\x03\x40' +
                b'\x20' + encode_uleb128(i_tmp) + b'\x20' + encode_uleb128(out_len) + b'\x4e\x0d\x01' +
                b'\x20' + encode_uleb128(dst_tmp) + b'\x20' + encode_uleb128(i_tmp) + b'\x6a' +
                b'\x20' + encode_uleb128(b_tmp) + b'\x20' + encode_uleb128(s_tmp) + b'\x20' + encode_uleb128(i_tmp) + b'\x6a\x6a\x2d\x00\x04' +
                b'\x3a\x00\x04' +
                b'\x20' + encode_uleb128(i_tmp) + b'\x41\x01\x6a\x21' + encode_uleb128(i_tmp) +
                b'\x0c\x00\x0b\x0b' +
                b'\x20' + encode_uleb128(dst_tmp)
            )
            return 'Bytes', code

        if op == 'bytes_cat':
            require_alloc(node, 'bytes_cat')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':a', ':b'])
            at, ac = emit(args[':a'], cur_env)
            bt, bc = emit(args[':b'], cur_env)
            if at != 'Bytes':
                raise CompileError("E_TYPE_MISMATCH", ":a must be Bytes", args[':a'].line, args[':a'].col, expected='Bytes', actual=at)
            if bt != 'Bytes':
                raise CompileError("E_TYPE_MISMATCH", ":b must be Bytes", args[':b'].line, args[':b'].col, expected='Bytes', actual=bt)
            a_tmp, b_tmp, la_tmp, lb_tmp, tot_tmp, dst_tmp, i_tmp = (alloc_local('i32') for _ in range(7))
            code = (
                ac + b'\x22' + encode_uleb128(a_tmp) +
                b'\x28\x02\x00\x21' + encode_uleb128(la_tmp) +
                bc + b'\x22' + encode_uleb128(b_tmp) +
                b'\x28\x02\x00\x21' + encode_uleb128(lb_tmp) +
                b'\x20' + encode_uleb128(la_tmp) + b'\x20' + encode_uleb128(lb_tmp) + b'\x6a\x21' + encode_uleb128(tot_tmp) +
                b'\x23\x00\x22' + encode_uleb128(dst_tmp) +
                b'\x41\x04\x6a' + b'\x20' + encode_uleb128(tot_tmp) + b'\x6a\x24\x00' + emit_ensure_heap() +
                b'\x20' + encode_uleb128(dst_tmp) + b'\x20' + encode_uleb128(tot_tmp) + b'\x36\x02\x00' +
                # copy a
                b'\x41\x00\x21' + encode_uleb128(i_tmp) +
                b'\x02\x40\x03\x40' +
                b'\x20' + encode_uleb128(i_tmp) + b'\x20' + encode_uleb128(la_tmp) + b'\x4e\x0d\x01' +
                b'\x20' + encode_uleb128(dst_tmp) + b'\x20' + encode_uleb128(i_tmp) + b'\x6a' +
                b'\x20' + encode_uleb128(a_tmp) + b'\x20' + encode_uleb128(i_tmp) + b'\x6a\x2d\x00\x04' +
                b'\x3a\x00\x04' +
                b'\x20' + encode_uleb128(i_tmp) + b'\x41\x01\x6a\x21' + encode_uleb128(i_tmp) +
                b'\x0c\x00\x0b\x0b' +
                # copy b
                b'\x41\x00\x21' + encode_uleb128(i_tmp) +
                b'\x02\x40\x03\x40' +
                b'\x20' + encode_uleb128(i_tmp) + b'\x20' + encode_uleb128(lb_tmp) + b'\x4e\x0d\x01' +
                b'\x20' + encode_uleb128(dst_tmp) + b'\x20' + encode_uleb128(la_tmp) + b'\x20' + encode_uleb128(i_tmp) + b'\x6a\x6a' +
                b'\x20' + encode_uleb128(b_tmp) + b'\x20' + encode_uleb128(i_tmp) + b'\x6a\x2d\x00\x04' +
                b'\x3a\x00\x04' +
                b'\x20' + encode_uleb128(i_tmp) + b'\x41\x01\x6a\x21' + encode_uleb128(i_tmp) +
                b'\x0c\x00\x0b\x0b' +
                b'\x20' + encode_uleb128(dst_tmp)
            )
            return 'Bytes', code

        if op == 'bytes_len':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':buf'])
            bt, bc = emit(args[':buf'], cur_env)
            if bt != 'Bytes':
                raise CompileError("E_TYPE_MISMATCH", ":buf must be Bytes", args[':buf'].line, args[':buf'].col, expected='Bytes', actual=bt)
            return 'i32', bc + b'\x28\x02\x00'

        if op == 'bytes_get':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':buf', ':idx'])
            bt, bc = emit(args[':buf'], cur_env)
            it, ic = emit(args[':idx'], cur_env)
            if bt != 'Bytes':
                raise CompileError("E_TYPE_MISMATCH", ":buf must be Bytes", args[':buf'].line, args[':buf'].col, expected='Bytes', actual=bt)
            if it != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":idx must be i32", args[':idx'].line, args[':idx'].col, expected='i32', actual=it)
            b_tmp, i_tmp = alloc_local('i32'), alloc_local('i32')
            code = (
                bc + b'\x21' + encode_uleb128(b_tmp) +
                ic + b'\x21' + encode_uleb128(i_tmp) +
                b'\x20' + encode_uleb128(i_tmp) + b'\x20' + encode_uleb128(b_tmp) + b'\x28\x02\x00\x4f\x04\x40\x00\x0b' +
                b'\x20' + encode_uleb128(b_tmp) + b'\x20' + encode_uleb128(i_tmp) + b'\x6a\x2d\x00\x04'
            )
            return 'i32', code

        if op == 'bytes_set':
            require_mem(node, 'bytes_set')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':buf', ':idx', ':val'])
            bt, bc = emit(args[':buf'], cur_env)
            it, ic = emit(args[':idx'], cur_env)
            vt, vc = emit(args[':val'], cur_env)
            if bt != 'Bytes':
                raise CompileError("E_TYPE_MISMATCH", ":buf must be Bytes", args[':buf'].line, args[':buf'].col, expected='Bytes', actual=bt)
            if it != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":idx must be i32", args[':idx'].line, args[':idx'].col, expected='i32', actual=it)
            if vt != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":val must be i32", args[':val'].line, args[':val'].col, expected='i32', actual=vt)
            b_tmp, i_tmp, v_tmp = alloc_local('i32'), alloc_local('i32'), alloc_local('i32')
            code = (
                bc + b'\x21' + encode_uleb128(b_tmp) +
                ic + b'\x21' + encode_uleb128(i_tmp) +
                vc + b'\x21' + encode_uleb128(v_tmp) +
                b'\x20' + encode_uleb128(i_tmp) + b'\x20' + encode_uleb128(b_tmp) + b'\x28\x02\x00\x4f\x04\x40\x00\x0b' +
                b'\x20' + encode_uleb128(b_tmp) + b'\x20' + encode_uleb128(i_tmp) + b'\x6a' +
                b'\x20' + encode_uleb128(v_tmp) + b'\x3a\x00\x04'
            )
            return 'Unit', code

        # --- Auto-growing ByteVec ---
        if op == 'vec_new':
            require_alloc(node, 'vec_new')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':cap'])
            ct, cc = emit(args[':cap'], cur_env)
            if ct != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":cap must be i32", args[':cap'].line, args[':cap'].col, expected='i32', actual=ct)
            cap_tmp, hdr_tmp, data_tmp = alloc_local('i32'), alloc_local('i32'), alloc_local('i32')
            code = (
                cc + b'\x21' + encode_uleb128(cap_tmp) +
                b'\x20' + encode_uleb128(cap_tmp) + b'\x41\x08\x48\x04\x40\x41\x08\x21' + encode_uleb128(cap_tmp) + b'\x0b' +
                b'\x23\x00\x22' + encode_uleb128(hdr_tmp) +
                b'\x41\x0c\x6a\x22' + encode_uleb128(data_tmp) +
                b'\x20' + encode_uleb128(cap_tmp) + b'\x6a\x24\x00' + emit_ensure_heap() +
                b'\x20' + encode_uleb128(hdr_tmp) + b'\x41\x00\x36\x02\x00' +
                b'\x20' + encode_uleb128(hdr_tmp) + b'\x20' + encode_uleb128(cap_tmp) + b'\x36\x02\x04' +
                b'\x20' + encode_uleb128(hdr_tmp) + b'\x20' + encode_uleb128(data_tmp) + b'\x36\x02\x08' +
                b'\x20' + encode_uleb128(hdr_tmp)
            )
            return 'ByteVec', code

        if op == 'vec_len':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':vec'])
            vt, vc = emit(args[':vec'], cur_env)
            if vt != 'ByteVec':
                raise CompileError("E_TYPE_MISMATCH", ":vec must be ByteVec", args[':vec'].line, args[':vec'].col, expected='ByteVec', actual=vt)
            return 'i32', vc + b'\x28\x02\x00'

        if op == 'vec_get':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':vec', ':idx'])
            vt, vc = emit(args[':vec'], cur_env)
            it, ic = emit(args[':idx'], cur_env)
            if vt != 'ByteVec':
                raise CompileError("E_TYPE_MISMATCH", ":vec must be ByteVec", args[':vec'].line, args[':vec'].col, expected='ByteVec', actual=vt)
            if it != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":idx must be i32", args[':idx'].line, args[':idx'].col, expected='i32', actual=it)
            v_tmp, i_tmp = alloc_local('i32'), alloc_local('i32')
            code = (
                vc + b'\x21' + encode_uleb128(v_tmp) +
                ic + b'\x21' + encode_uleb128(i_tmp) +
                b'\x20' + encode_uleb128(i_tmp) + b'\x20' + encode_uleb128(v_tmp) + b'\x28\x02\x00\x4f\x04\x40\x00\x0b' +
                b'\x20' + encode_uleb128(v_tmp) + b'\x28\x02\x08' +
                b'\x20' + encode_uleb128(i_tmp) + b'\x6a\x2d\x00\x00'
            )
            return 'i32', code

        if op == 'vec_push':
            require_mem(node, 'vec_push')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':vec', ':val'])
            vt, vc = emit(args[':vec'], cur_env)
            xt, xc = emit(args[':val'], cur_env)
            if vt != 'ByteVec':
                raise CompileError("E_TYPE_MISMATCH", ":vec must be ByteVec", args[':vec'].line, args[':vec'].col, expected='ByteVec', actual=vt)
            if xt != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":val must be i32", args[':val'].line, args[':val'].col, expected='i32', actual=xt)
            v_tmp, x_tmp = alloc_local('i32'), alloc_local('i32')
            len_tmp, cap_tmp, new_cap, new_data = alloc_local('i32'), alloc_local('i32'), alloc_local('i32'), alloc_local('i32')
            code = (
                vc + b'\x21' + encode_uleb128(v_tmp) +
                xc + b'\x21' + encode_uleb128(x_tmp) +
                b'\x20' + encode_uleb128(v_tmp) + b'\x28\x02\x00\x22' + encode_uleb128(len_tmp) +
                b'\x20' + encode_uleb128(v_tmp) + b'\x28\x02\x04\x22' + encode_uleb128(cap_tmp) +
                b'\x46\x04\x40' +
                    b'\x20' + encode_uleb128(cap_tmp) + b'\x41\x02\x6c\x21' + encode_uleb128(new_cap) +
                    b'\x23\x00\x22' + encode_uleb128(new_data) +
                    b'\x20' + encode_uleb128(new_cap) + b'\x6a\x24\x00' + emit_ensure_heap() +
                    b'\x20' + encode_uleb128(new_data) +
                    b'\x20' + encode_uleb128(v_tmp) + b'\x28\x02\x08' +
                    b'\x20' + encode_uleb128(len_tmp) +
                    b'\xfc\x0a\x00\x00' +
                    b'\x20' + encode_uleb128(v_tmp) + b'\x20' + encode_uleb128(new_cap) + b'\x36\x02\x04' +
                    b'\x20' + encode_uleb128(v_tmp) + b'\x20' + encode_uleb128(new_data) + b'\x36\x02\x08' +
                b'\x0b' +
                b'\x20' + encode_uleb128(v_tmp) + b'\x28\x02\x08' +
                b'\x20' + encode_uleb128(len_tmp) + b'\x6a' +
                b'\x20' + encode_uleb128(x_tmp) + b'\x3a\x00\x00' +
                b'\x20' + encode_uleb128(v_tmp) + b'\x20' + encode_uleb128(len_tmp) + b'\x41\x01\x6a\x36\x02\x00'
            )
            return 'Unit', code

        if op == 'vec_to_bytes':
            require_alloc(node, 'vec_to_bytes')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':vec'])
            vt, vc = emit(args[':vec'], cur_env)
            if vt != 'ByteVec':
                raise CompileError("E_TYPE_MISMATCH", ":vec must be ByteVec", args[':vec'].line, args[':vec'].col, expected='ByteVec', actual=vt)
            v_tmp, len_tmp, src_tmp, dst_tmp, i_tmp = (alloc_local('i32') for _ in range(5))
            code = (
                vc + b'\x22' + encode_uleb128(v_tmp) +
                b'\x28\x02\x00\x21' + encode_uleb128(len_tmp) +            # len_tmp = v.len
                b'\x20' + encode_uleb128(v_tmp) + b'\x28\x02\x08\x21' + encode_uleb128(src_tmp) +  # src_tmp = v.data_ptr
                b'\x23\x00\x22' + encode_uleb128(dst_tmp) +                # dst_tmp = heap
                b'\x41\x04\x6a' +                                          # dst_tmp + 4
                b'\x20' + encode_uleb128(len_tmp) + b'\x6a\x24\x00' + emit_ensure_heap() +  # heap = dst_tmp + 4 + len_tmp
                b'\x20' + encode_uleb128(dst_tmp) + b'\x20' + encode_uleb128(len_tmp) + b'\x36\x02\x00' +  # Bytes.len = len_tmp
                b'\x41\x00\x21' + encode_uleb128(i_tmp) +                  # i = 0
                b'\x02\x40\x03\x40' +                                     # block; loop
                b'\x20' + encode_uleb128(i_tmp) + b'\x20' + encode_uleb128(len_tmp) + b'\x4e\x0d\x01' +  # if i >= len: break
                b'\x20' + encode_uleb128(dst_tmp) + b'\x20' + encode_uleb128(i_tmp) + b'\x6a' +            # dst + i
                b'\x20' + encode_uleb128(src_tmp) + b'\x20' + encode_uleb128(i_tmp) + b'\x6a\x2d\x00\x00' + # src[i]
                b'\x3a\x00\x04' +                                          # store8 offset=4
                b'\x20' + encode_uleb128(i_tmp) + b'\x41\x01\x6a\x21' + encode_uleb128(i_tmp) +          # i += 1
                b'\x0c\x00\x0b\x0b' +                                     # br 0; end loop; end block
                b'\x20' + encode_uleb128(dst_tmp)
            )
            return 'Bytes', code

        # --- Generic auto-growing List<T> ---
        if op == 'list_new':
            require_alloc(node, 'list_new')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':elem', ':cap'])
            en = args[':elem']
            if not isinstance(en, Atom) or not is_valid_type(en.value, valid_types, allow_unit=False):
                raise CompileError("E_UNKNOWN_TYPE", f"Invalid :elem type '{getattr(en, 'value', en)}'", en.line, en.col)
            ct, cc = emit(args[':cap'], cur_env)
            if ct != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":cap must be i32", args[':cap'].line, args[':cap'].col, expected='i32', actual=ct)
            cap_tmp, hdr_tmp, data_tmp = alloc_local('i32'), alloc_local('i32'), alloc_local('i32')
            code = (
                cc + b'\x21' + encode_uleb128(cap_tmp) +
                b'\x20' + encode_uleb128(cap_tmp) + b'\x41\x08\x48\x04\x40\x41\x08\x21' + encode_uleb128(cap_tmp) + b'\x0b' +
                b'\x23\x00\x22' + encode_uleb128(hdr_tmp) +
                b'\x41\x0c\x6a\x22' + encode_uleb128(data_tmp) +
                b'\x20' + encode_uleb128(cap_tmp) + b'\x41\x02\x74\x6a\x24\x00' + emit_ensure_heap() +
                b'\x20' + encode_uleb128(hdr_tmp) + b'\x41\x00\x36\x02\x00' +
                b'\x20' + encode_uleb128(hdr_tmp) + b'\x20' + encode_uleb128(cap_tmp) + b'\x36\x02\x04' +
                b'\x20' + encode_uleb128(hdr_tmp) + b'\x20' + encode_uleb128(data_tmp) + b'\x36\x02\x08' +
                b'\x20' + encode_uleb128(hdr_tmp)
            )
            return f'List<{en.value}>', code

        if op == 'list_clear':
            require_mem(node, 'list_clear')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':list'])
            lt, lc = emit(args[':list'], cur_env)
            if not (lt.startswith('List<') and lt.endswith('>')):
                raise CompileError("E_TYPE_MISMATCH", ":list must be List<T>", args[':list'].line, args[':list'].col, expected='List<T>', actual=lt)
            return 'Unit', lc + b'\x41\x00\x36\x02\x00'

        if op == 'list_pop':
            require_mem(node, 'list_pop')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':list'])
            lt, lc = emit(args[':list'], cur_env)
            if not (lt.startswith('List<') and lt.endswith('>')):
                raise CompileError("E_TYPE_MISMATCH", ":list must be List<T>", args[':list'].line, args[':list'].col, expected='List<T>', actual=lt)
            elem_ty = lt[5:-1]
            l_tmp = alloc_local('i32')
            len_tmp = alloc_local('i32')
            code = (
                lc + b'\x21' + encode_uleb128(l_tmp) +
                # len_tmp = [l_tmp + 0]; if len_tmp == 0 -> trap
                b'\x20' + encode_uleb128(l_tmp) + b'\x28\x02\x00\x22' + encode_uleb128(len_tmp) +
                b'\x45\x04\x40\x00\x0b' +
                # len_tmp = len_tmp - 1; [l_tmp + 0] = len_tmp
                b'\x20' + encode_uleb128(len_tmp) + b'\x41\x01\x6b\x21' + encode_uleb128(len_tmp) +
                b'\x20' + encode_uleb128(l_tmp) + b'\x20' + encode_uleb128(len_tmp) + b'\x36\x02\x00' +
                # return [data_ptr + len_tmp * 4]
                b'\x20' + encode_uleb128(l_tmp) + b'\x28\x02\x08' +
                b'\x20' + encode_uleb128(len_tmp) + b'\x41\x02\x74\x6a\x28\x02\x00'
            )
            return elem_ty, code

        if op == 'list_len':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':list'])
            lt, lc = emit(args[':list'], cur_env)
            if not (lt.startswith('List<') and lt.endswith('>')):
                raise CompileError("E_TYPE_MISMATCH", ":list must be List<T>", args[':list'].line, args[':list'].col, expected='List<T>', actual=lt)
            return 'i32', lc + b'\x28\x02\x00'

        if op == 'list_get':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':list', ':idx'])
            lt, lc = emit(args[':list'], cur_env)
            it, ic = emit(args[':idx'], cur_env)
            if not (lt.startswith('List<') and lt.endswith('>')):
                raise CompileError("E_TYPE_MISMATCH", ":list must be List<T>", args[':list'].line, args[':list'].col, expected='List<T>', actual=lt)
            if it != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":idx must be i32", args[':idx'].line, args[':idx'].col, expected='i32', actual=it)
            elem_ty = lt[5:-1]
            l_tmp, i_tmp = alloc_local('i32'), alloc_local('i32')
            code = (
                lc + b'\x21' + encode_uleb128(l_tmp) +
                ic + b'\x21' + encode_uleb128(i_tmp) +
                b'\x20' + encode_uleb128(i_tmp) + b'\x20' + encode_uleb128(l_tmp) + b'\x28\x02\x00\x4f\x04\x40\x00\x0b' +
                b'\x20' + encode_uleb128(l_tmp) + b'\x28\x02\x08' +
                b'\x20' + encode_uleb128(i_tmp) + b'\x41\x02\x74\x6a\x28\x02\x00'
            )
            return elem_ty, code

        if op == 'list_set':
            require_mem(node, 'list_set')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':list', ':idx', ':val'])
            lt, lc = emit(args[':list'], cur_env)
            it, ic = emit(args[':idx'], cur_env)
            vt, vc = emit(args[':val'], cur_env)
            if not (lt.startswith('List<') and lt.endswith('>')):
                raise CompileError("E_TYPE_MISMATCH", ":list must be List<T>", args[':list'].line, args[':list'].col, expected='List<T>', actual=lt)
            if it != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":idx must be i32", args[':idx'].line, args[':idx'].col, expected='i32', actual=it)
            elem_ty = lt[5:-1]
            if vt != elem_ty:
                raise CompileError("E_TYPE_MISMATCH", f":val must be {elem_ty}", args[':val'].line, args[':val'].col, expected=elem_ty, actual=vt)
            check_store_escape(args[':list'], args[':val'], vt, cur_env, args[':val'], f"{lt}")
            l_tmp, i_tmp, v_tmp = alloc_local('i32'), alloc_local('i32'), alloc_local('i32')
            code = (
                lc + b'\x21' + encode_uleb128(l_tmp) +
                ic + b'\x21' + encode_uleb128(i_tmp) +
                vc + b'\x21' + encode_uleb128(v_tmp) +
                b'\x20' + encode_uleb128(i_tmp) + b'\x20' + encode_uleb128(l_tmp) + b'\x28\x02\x00\x4f\x04\x40\x00\x0b' +
                b'\x20' + encode_uleb128(l_tmp) + b'\x28\x02\x08' +
                b'\x20' + encode_uleb128(i_tmp) + b'\x41\x02\x74\x6a' +
                b'\x20' + encode_uleb128(v_tmp) + b'\x36\x02\x00'
            )
            return 'Unit', code

        if op == 'list_push':
            require_mem(node, 'list_push')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':list', ':val'])
            lt, lc = emit(args[':list'], cur_env)
            xt, xc = emit(args[':val'], cur_env)
            if not (lt.startswith('List<') and lt.endswith('>')):
                raise CompileError("E_TYPE_MISMATCH", ":list must be List<T>", args[':list'].line, args[':list'].col, expected='List<T>', actual=lt)
            elem_ty = lt[5:-1]
            if xt != elem_ty:
                raise CompileError("E_TYPE_MISMATCH", f":val must be {elem_ty}", args[':val'].line, args[':val'].col, expected=elem_ty, actual=xt)
            check_store_escape(args[':list'], args[':val'], xt, cur_env, args[':val'], f"{lt}")
            l_tmp, x_tmp = alloc_local('i32'), alloc_local('i32')
            len_tmp, cap_tmp, new_cap, new_data = alloc_local('i32'), alloc_local('i32'), alloc_local('i32'), alloc_local('i32')
            code = (
                lc + b'\x21' + encode_uleb128(l_tmp) +
                xc + b'\x21' + encode_uleb128(x_tmp) +
                b'\x20' + encode_uleb128(l_tmp) + b'\x28\x02\x00\x22' + encode_uleb128(len_tmp) +
                b'\x20' + encode_uleb128(l_tmp) + b'\x28\x02\x04\x22' + encode_uleb128(cap_tmp) +
                b'\x46\x04\x40' +
                    b'\x20' + encode_uleb128(cap_tmp) + b'\x41\x02\x6c\x21' + encode_uleb128(new_cap) +
                    b'\x23\x00\x22' + encode_uleb128(new_data) +
                    b'\x20' + encode_uleb128(new_cap) + b'\x41\x02\x74\x6a\x24\x00' + emit_ensure_heap() +
                    b'\x20' + encode_uleb128(new_data) +
                    b'\x20' + encode_uleb128(l_tmp) + b'\x28\x02\x08' +
                    b'\x20' + encode_uleb128(len_tmp) + b'\x41\x02\x74' +
                    b'\xfc\x0a\x00\x00' +
                    b'\x20' + encode_uleb128(l_tmp) + b'\x20' + encode_uleb128(new_cap) + b'\x36\x02\x04' +
                    b'\x20' + encode_uleb128(l_tmp) + b'\x20' + encode_uleb128(new_data) + b'\x36\x02\x08' +
                b'\x0b' +
                b'\x20' + encode_uleb128(l_tmp) + b'\x28\x02\x08' +
                b'\x20' + encode_uleb128(len_tmp) + b'\x41\x02\x74\x6a' +
                b'\x20' + encode_uleb128(x_tmp) + b'\x36\x02\x00' +
                b'\x20' + encode_uleb128(l_tmp) + b'\x20' + encode_uleb128(len_tmp) + b'\x41\x01\x6a\x36\x02\x00'
            )
            return 'Unit', code

        if op == 'call':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':fn', ':args'])
            fn_node, args_form = args[':fn'], args[':args']
            if not isinstance(fn_node, Atom) or fn_node.kind != 'IDENT' or fn_node.value not in funcs:
                raise CompileError("E_UNDEFINED_FN", f"Unknown function '{getattr(fn_node, 'value', fn_node)}'", fn_node.line, fn_node.col)
            callee = funcs[fn_node.value]
            if EFFECT_RANK[callee.effects] > EFFECT_RANK[sig.effects]:
                raise CompileError("E_EFFECT_VIOLATION",
                                   f"Function '{sig.name}' (:effects {sig.effects}) cannot call '{callee.name}' (:effects {callee.effects})",
                                   node.line, node.col, expected=sig.effects, actual=callee.effects)
            if not isinstance(args_form, Form) or args_form.kind != 'BRACK':
                raise CompileError("E_SYNTAX", ":args must be ⟦...⟧", args_form.line, args_form.col)
            req_labels = [f":{pname}" for pname, _ in callee.params]
            try:
                labeled_vals = extract_labeled_args(args_form.items, args_form.line, args_form.col, req_labels)
            except CompileError as e:
                e.payload["error"]["fn"] = callee.name
                e.payload["error"]["expected_params"] = [[p, t] for p, t in callee.params]
                raise
            code = bytearray()
            for pname, ptype in callee.params:
                arg_node = labeled_vals[f":{pname}"]
                at, ac = emit(arg_node, cur_env)
                if at != ptype:
                    raise CompileError("E_TYPE_MISMATCH", f"Arg '{pname}' of '{callee.name}'", arg_node.line, arg_node.col, expected=ptype, actual=at)
                code.extend(ac)
            code.append(0x10)
            code.extend(encode_uleb128(callee.index))
            return callee.ret_type, bytes(code)

        raise CompileError("E_UNDEFINED_OP", f"Unknown operator '{op}'", head.line, head.col)

    actual_ret, code = emit(body, env)
    if sig.ret_type == '__scalar__':
        if actual_ret == '⊥':
            if inferred_scalar_ret[0] is None:
                raise CompileError("E_TYPE_MISMATCH", f"Test '{sig.name}' does not return a value", body.line, body.col, expected='i32|bool', actual='⊥')
            sig.ret_type = inferred_scalar_ret[0]
            code = code + b'\x00'
        elif actual_ret not in ('i32', 'bool'):
            raise CompileError("E_TYPE_MISMATCH", f"Test '{sig.name}' must return i32 or bool", body.line, body.col, expected='i32|bool', actual=actual_ret)
        elif inferred_scalar_ret[0] is not None and actual_ret != inferred_scalar_ret[0]:
            raise CompileError("E_TYPE_MISMATCH", f"Body of '{sig.name}'", body.line, body.col, expected=inferred_scalar_ret[0], actual=actual_ret)
        else:
            sig.ret_type = actual_ret
    elif actual_ret == '⊥':
        if sig.ret_type != 'Unit':
            code = code + b'\x00'  # unreachable satisfies WASM stack check for diverging body
    elif actual_ret != sig.ret_type:
        raise CompileError("E_TYPE_MISMATCH", f"Body of '{sig.name}'", body.line, body.col, expected=sig.ret_type, actual=actual_ret)

    locals_hdr = bytearray()
    if extra_locals:
        locals_hdr.extend(encode_uleb128(1))
        locals_hdr.extend(encode_uleb128(len(extra_locals)))
        locals_hdr.append(0x7f)
    else:
        locals_hdr.extend(encode_uleb128(0))

    body_bytes = bytes(locals_hdr) + code + b'\x0b'
    return encode_uleb128(len(body_bytes)) + body_bytes


def make_section(sec_id: int, payload: bytes) -> bytes:
    return bytes([sec_id]) + encode_uleb128(len(payload)) + payload


def build_wasm(func_asts: List[Tuple[FuncSig, Any]], bodies: List[bytes],
               static_data: bytes = b'', static_base: int = 1024, heap_start: int = 1024) -> bytes:
    type_p = bytearray(encode_uleb128(len(func_asts)))
    for sig, _ in func_asts:
        type_p.append(0x60)
        type_p.extend(encode_uleb128(len(sig.params)))
        type_p.extend([0x7f] * len(sig.params))
        if sig.ret_type == 'Unit':
            type_p.extend(encode_uleb128(0))
        else:
            type_p.extend(encode_uleb128(1))
            type_p.append(0x7f)

    func_p = bytearray(encode_uleb128(len(func_asts)))
    for i in range(len(func_asts)):
        func_p.extend(encode_uleb128(i))

    mem_p = bytes([0x01, 0x00, 0x04])
    global_p = bytes([0x01, 0x7f, 0x01, 0x41]) + encode_sleb128(heap_start) + bytes([0x0b])

    export_p = bytearray(encode_uleb128(len(func_asts) + 1))
    export_p.extend(encode_str("memory"))
    export_p.extend(bytes([0x02, 0x00]))
    for sig, _ in func_asts:
        export_p.extend(encode_str(sig.export_name or sig.name))
        export_p.append(0x00)
        export_p.extend(encode_uleb128(sig.index))

    code_p = bytearray(encode_uleb128(len(bodies)))
    for b in bodies:
        code_p.extend(b)

    return (
        b'\x00asm\x01\x00\x00\x00'
        + make_section(1, bytes(type_p))
        + make_section(3, bytes(func_p))
        + make_section(5, mem_p)
        + make_section(6, global_p)
        + make_section(7, bytes(export_p))
        + make_section(10, bytes(code_p))
        + (make_section(11, encode_uleb128(1) + bytes([0x00, 0x41]) + encode_sleb128(static_base) + bytes([0x0b]) + encode_uleb128(len(static_data)) + static_data) if static_data else b'')
    )


if __name__ == '__main__':
    if len(sys.argv) < 3:
        print("Usage: compiler_v4.py <input.ai> <output.wasm>", file=sys.stderr)
        sys.exit(1)
    with open(sys.argv[1], 'r', encoding='utf-8') as f:
        source = f.read()
    try:
        wasm, tests = check_and_compile(source)
        with open(sys.argv[2], 'wb') as f:
            f.write(wasm)
        print(json.dumps({"ok": True, "bytes": len(wasm), "tests": tests}))
    except CompileError as e:
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)
