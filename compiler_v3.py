#!/usr/bin/env python3
"""
Phase 3 Compiler:
- Unicode delimiters ⟨ ⟩, ⟦ ⟧, ⦃ ⦄, ( ) and operators ≡ ≠ ≤ ≥ ∧ ∨ ¬ ≔
- Flat `let` inside ⦃ ... ⦄, `Unit` type, hex `0x..` and char `'a'` literals
- Labeled `call` arguments matching param names
- Effect system (`pure` vs `mem`)
- Bounds-checked `Bytes` + auto-growing `ByteVec` (`vec_new`, `vec_len`, `vec_get`, `vec_set`, `vec_push`)
- Top-level `⟨test :name ... :fn ... :args ⟦...⟧ :expect ...⟩` compiled as exported test runners
"""

import json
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


@dataclass
class Token:
    kind: str
    value: Any
    line: int
    col: int


class CompileError(Exception):
    def __init__(self, code: str, message: str, line: int, col: int,
                 expected: Optional[str] = None, actual: Optional[str] = None):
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
            if i + 2 >= n or src[i + 2] != "'":
                raise CompileError("E_SYNTAX", "Char literal must be 'x' (1 ASCII char)", line, start_col)
            c = src[i + 1]
            if ord(c) > 127:
                raise CompileError("E_SYNTAX", "Char literal must be ASCII", line, start_col)
            tokens.append(Token('INT', ord(c), line, start_col))
            i += 3
            col += 3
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
            elif word.startswith('0x') or word.startswith('0X'):
                try:
                    val = int(word, 16)
                except ValueError:
                    raise CompileError("E_SYNTAX", f"Invalid hex literal: {word}", line, start_col)
                if val > 0xFFFFFFFF:
                    raise CompileError("E_INT_OVERFLOW", f"Hex literal out of 32-bit range: {word}", line, start_col)
                if val >= 0x80000000:
                    val -= 0x100000000
                tokens.append(Token('INT', val, line, start_col))
            elif (word.isdigit()) or (word.startswith('-') and len(word) > 1 and word[1:].isdigit()):
                val = int(word)
                if val < -2147483648 or val > 2147483647:
                    raise CompileError("E_INT_OVERFLOW", f"i32 literal out of range: {word}", line, start_col)
                tokens.append(Token('INT', val, line, start_col))
            else:
                tokens.append(Token('IDENT', word, line, start_col))
    return tokens


@dataclass
class Form:
    kind: str  # 'ANGLE', 'BRACK', 'BRACE', 'PAREN'
    items: List[Any]
    line: int
    col: int


@dataclass
class Atom:
    kind: str  # 'LABEL', 'INT', 'BOOL', 'IDENT'
    value: Any
    line: int
    col: int


KIND_MAP = {
    'LANGLE': 'ANGLE',
    'LBRACK': 'BRACK',
    'LBRACE': 'BRACE',
    'LPAREN': 'PAREN',
}


def parse_forms(tokens: List[Token]) -> List[Any]:
    pos = 0

    def parse_one() -> Any:
        nonlocal pos
        if pos >= len(tokens):
            last = tokens[-1] if tokens else Token('EOF', '', 1, 1)
            raise CompileError("E_SYNTAX", "Unexpected end of input", last.line, last.col)
        tok = tokens[pos]
        if tok.kind in MATCHING:
            close_kind = MATCHING[tok.kind]
            pos += 1
            items = []
            while pos < len(tokens) and tokens[pos].kind != close_kind:
                items.append(parse_one())
            if pos >= len(tokens):
                raise CompileError("E_SYNTAX", f"Unclosed '{tok.value}'", tok.line, tok.col)
            pos += 1
            return Form(KIND_MAP[tok.kind], items, tok.line, tok.col)
        elif tok.kind in ('RANGLE', 'RBRACK', 'RBRACE', 'RPAREN'):
            raise CompileError("E_SYNTAX", f"Unexpected closing '{tok.value}'", tok.line, tok.col)
        else:
            pos += 1
            return Atom(tok.kind, tok.value, tok.line, tok.col)

    out = []
    while pos < len(tokens):
        out.append(parse_one())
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


VALID_TYPES = {'i32', 'bool', 'Bytes', 'ByteVec', 'Unit'}
VALID_EFFECTS = {'pure', 'mem'}

BIN_OPS = {
    '+': (('i32', 'i32'), 'i32', 0x6a),
    '-': (('i32', 'i32'), 'i32', 0x6b),
    '*': (('i32', 'i32'), 'i32', 0x6c),
    '/': (('i32', 'i32'), 'i32', 0x6d),
    '&': (('i32', 'i32'), 'i32', 0x71),
    '|': (('i32', 'i32'), 'i32', 0x72),
    '<<': (('i32', 'i32'), 'i32', 0x74),
    '>>': (('i32', 'i32'), 'i32', 0x76),
    '≡': (('i32', 'i32'), 'bool', 0x46),
    '≠': (('i32', 'i32'), 'bool', 0x47),
    '<': (('i32', 'i32'), 'bool', 0x48),
    '>': (('i32', 'i32'), 'bool', 0x4a),
    '≤': (('i32', 'i32'), 'bool', 0x4c),
    '≥': (('i32', 'i32'), 'bool', 0x4e),
    '∧': (('bool', 'bool'), 'bool', 0x71),
    '∨': (('bool', 'bool'), 'bool', 0x72),
}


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


def check_and_compile(src: str) -> Tuple[bytes, List[str]]:
    tokens = tokenize(src)
    forms = parse_forms(tokens)

    funcs: Dict[str, FuncSig] = {}
    func_asts: List[Tuple[FuncSig, Any]] = []
    test_nodes: List[Tuple[str, Any, Any]] = []

    fn_idx = 0
    for node in forms:
        if not isinstance(node, Form) or node.kind != 'ANGLE' or not node.items:
            raise CompileError("E_SYNTAX", "Top-level must be ⟨fn ...⟩ or ⟨test ...⟩", node.line, node.col)
        head = node.items[0]
        if not isinstance(head, Atom) or head.kind != 'IDENT' or head.value not in ('fn', 'test'):
            raise CompileError("E_SYNTAX", "Top-level must start with 'fn' or 'test'", head.line, head.col)

        if head.value == 'fn':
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
                if not isinstance(pt, Atom) or pt.value not in VALID_TYPES or pt.value == 'Unit':
                    raise CompileError("E_UNKNOWN_TYPE", f"Invalid param type '{getattr(pt, 'value', pt)}'", pt.line, pt.col)
                if pn.value in seen:
                    raise CompileError("E_DUP_PARAM", f"Duplicate param '{pn.value}'", pn.line, pn.col)
                seen.add(pn.value)
                params.append((pn.value, pt.value))

            ret_node = args[':ret']
            if not isinstance(ret_node, Atom) or ret_node.value not in VALID_TYPES:
                raise CompileError("E_UNKNOWN_TYPE", f"Unknown return type '{getattr(ret_node, 'value', ret_node)}'", ret_node.line, ret_node.col)

            eff_node = args[':effects']
            if not isinstance(eff_node, Atom) or eff_node.value not in VALID_EFFECTS:
                raise CompileError("E_UNKNOWN_EFFECT", f"Effects must be 'pure' or 'mem'", eff_node.line, eff_node.col)

            sig = FuncSig(name_node.value, params, ret_node.value, eff_node.value, fn_idx, name_node.value)
            funcs[sig.name] = sig
            func_asts.append((sig, args[':body']))
            fn_idx += 1
        else:
            # ⟨test :name t1 :body ⦃ ... ⦄ :expect expr⟩
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':name', ':body', ':expect'])
            tname = args[':name']
            if not isinstance(tname, Atom) or tname.kind != 'IDENT':
                raise CompileError("E_SYNTAX", "Test :name must be identifier", tname.line, tname.col)
            test_nodes.append((tname.value, args[':body'], args[':expect']))

    # Turn tests into internal exported functions returning bool (1 if actual == expect, else 0)
    test_exports: List[str] = []
    for tname, tbody, texpect in test_nodes:
        export_fn = f"__test__{tname}"
        eq_expr = Form('ANGLE', [Atom('IDENT', '≡', tbody.line, tbody.col), tbody, texpect], tbody.line, tbody.col)
        sig = FuncSig(export_fn, [], 'bool', 'mem', fn_idx, export_fn)
        func_asts.append((sig, eq_expr))
        test_exports.append(tname)
        fn_idx += 1

    bodies = [compile_func(sig, body, funcs) for sig, body in func_asts]
    return build_wasm(func_asts, bodies), test_exports


def compile_func(sig: FuncSig, body: Any, funcs: Dict[str, FuncSig]) -> bytes:
    env: Dict[str, Tuple[int, str]] = {}
    for idx, (pname, ptype) in enumerate(sig.params):
        env[pname] = (idx, ptype)
    extra_locals: List[str] = []

    def alloc_local(ty: str) -> int:
        idx = len(sig.params) + len(extra_locals)
        extra_locals.append(ty)
        return idx

    def require_mem(node: Any, op_name: str):
        if sig.effects != 'mem':
            raise CompileError("E_EFFECT_VIOLATION",
                               f"'{op_name}' requires :effects mem, but '{sig.name}' is declared pure",
                               node.line, node.col, expected='mem', actual=sig.effects)

    def emit(node: Any, cur_env: Dict[str, Tuple[int, str]]) -> Tuple[str, bytes]:
        if isinstance(node, Atom):
            if node.kind == 'INT':
                return 'i32', b'\x41' + encode_sleb128(node.value)
            if node.kind == 'BOOL':
                return 'bool', b'\x41' + encode_sleb128(1 if node.value else 0)
            if node.kind == 'IDENT':
                if node.value == 'unit':
                    return 'Unit', b''
                if node.value not in cur_env:
                    raise CompileError("E_UNDEFINED_VAR", f"Undefined variable '{node.value}'", node.line, node.col)
                idx, ty = cur_env[node.value]
                return ty, b'\x20' + encode_uleb128(idx)
            raise CompileError("E_SYNTAX", "Unexpected label or atom", node.line, node.col)

        if isinstance(node, Form) and node.kind == 'BRACE':
            if not node.items:
                return 'Unit', b''
            block_env = dict(cur_env)
            code = bytearray()
            last_ty = 'Unit'
            for i, stmt in enumerate(node.items):
                is_last = (i == len(node.items) - 1)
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
                        if not isinstance(vt, Atom) or vt.value not in VALID_TYPES or vt.value == 'Unit':
                            raise CompileError("E_UNKNOWN_TYPE", f"Invalid type '{getattr(vt, 'value', vt)}'", vt.line, vt.col)
                        it, ic = emit(args[':val'], block_env)
                        if it != vt.value:
                            raise CompileError("E_TYPE_MISMATCH", f"Initializer for '{vn.value}'", args[':val'].line, args[':val'].col, expected=vt.value, actual=it)
                        idx = alloc_local(vt.value)
                        block_env[vn.value] = (idx, vt.value)
                        code.extend(ic)
                        code.append(0x21)
                        code.extend(encode_uleb128(idx))
                        continue

                st, sc = emit(stmt, block_env)
                code.extend(sc)
                if not is_last and st != 'Unit':
                    code.append(0x1a)
                last_ty = st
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
            if not isinstance(vt, Atom) or vt.value not in VALID_TYPES or vt.value == 'Unit':
                raise CompileError("E_UNKNOWN_TYPE", f"Invalid type '{getattr(vt, 'value', vt)}'", vt.line, vt.col)
            it, ic = emit(args[':val'], cur_env)
            if it != vt.value:
                raise CompileError("E_TYPE_MISMATCH", f"Initializer for '{vn.value}'", args[':val'].line, args[':val'].col, expected=vt.value, actual=it)
            idx = alloc_local(vt.value)
            new_env = dict(cur_env)
            new_env[vn.value] = (idx, vt.value)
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
            return 'Unit', vc + b'\x21' + encode_uleb128(idx)

        if op == 'if':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':cond', ':then', ':else'])
            ct, cc = emit(args[':cond'], cur_env)
            if ct != 'bool':
                raise CompileError("E_TYPE_MISMATCH", ":cond must be bool", args[':cond'].line, args[':cond'].col, expected='bool', actual=ct)
            tt, tc = emit(args[':then'], cur_env)
            et, ec = emit(args[':else'], cur_env)
            if tt != et:
                raise CompileError("E_TYPE_MISMATCH", ":then and :else must match", args[':else'].line, args[':else'].col, expected=tt, actual=et)
            block_ty = b'\x40' if tt == 'Unit' else b'\x7f'
            return tt, cc + b'\x04' + block_ty + tc + b'\x05' + ec + b'\x0b'

        if op == 'while':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':cond', ':body'])
            ct, cc = emit(args[':cond'], cur_env)
            if ct != 'bool':
                raise CompileError("E_TYPE_MISMATCH", ":cond must be bool", args[':cond'].line, args[':cond'].col, expected='bool', actual=ct)
            bt, bc = emit(args[':body'], cur_env)
            drop_b = b'' if bt == 'Unit' else b'\x1a'
            loop_code = (
                b'\x02\x40\x03\x40'
                + cc + b'\x45\x0d\x01'
                + bc + drop_b + b'\x0c\x00\x0b\x0b'
            )
            return 'Unit', loop_code

        # --- Fixed Bytes ---
        if op == 'bytes_new':
            require_mem(node, 'bytes_new')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':len'])
            lt, lc = emit(args[':len'], cur_env)
            if lt != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":len must be i32", args[':len'].line, args[':len'].col, expected='i32', actual=lt)
            len_tmp = alloc_local('i32')
            ptr_tmp = alloc_local('i32')
            code = (
                lc + b'\x22' + encode_uleb128(len_tmp) +
                b'\x41\x00\x48\x04\x40\x00\x0b' +
                b'\x23\x00\x22' + encode_uleb128(ptr_tmp) +
                b'\x20' + encode_uleb128(len_tmp) + b'\x36\x02\x00' +
                b'\x20' + encode_uleb128(ptr_tmp) + b'\x41\x04\x6a' +
                b'\x20' + encode_uleb128(len_tmp) + b'\x6a\x24\x00' +
                b'\x20' + encode_uleb128(ptr_tmp)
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

        # --- Auto-growing ByteVec (header: [len:i32, cap:i32, data_ptr:i32]) ---
        if op == 'vec_new':
            require_mem(node, 'vec_new')
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':cap'])
            ct, cc = emit(args[':cap'], cur_env)
            if ct != 'i32':
                raise CompileError("E_TYPE_MISMATCH", ":cap must be i32", args[':cap'].line, args[':cap'].col, expected='i32', actual=ct)
            cap_tmp, hdr_tmp, data_tmp = alloc_local('i32'), alloc_local('i32'), alloc_local('i32')
            code = (
                cc + b'\x21' + encode_uleb128(cap_tmp) +
                # if cap < 8 -> cap = 8
                b'\x20' + encode_uleb128(cap_tmp) + b'\x41\x08\x48\x04\x40\x41\x08\x21' + encode_uleb128(cap_tmp) + b'\x0b' +
                # alloc 12-byte header
                b'\x23\x00\x22' + encode_uleb128(hdr_tmp) +
                b'\x41\x0c\x6a\x22' + encode_uleb128(data_tmp) +  # data_tmp = hdr + 12
                b'\x20' + encode_uleb128(cap_tmp) + b'\x6a\x24\x00' +  # heap_ptr = data + cap
                # hdr[0] = 0 (len)
                b'\x20' + encode_uleb128(hdr_tmp) + b'\x41\x00\x36\x02\x00' +
                # hdr[4] = cap
                b'\x20' + encode_uleb128(hdr_tmp) + b'\x20' + encode_uleb128(cap_tmp) + b'\x36\x02\x04' +
                # hdr[8] = data_tmp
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
                b'\x20' + encode_uleb128(v_tmp) + b'\x28\x02\x08' +  # data_ptr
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
                # if len == cap -> grow!
                b'\x46\x04\x40' +
                    b'\x20' + encode_uleb128(cap_tmp) + b'\x41\x02\x6c\x21' + encode_uleb128(new_cap) +  # new_cap = cap * 2
                    b'\x23\x00\x22' + encode_uleb128(new_data) +  # new_data = heap_ptr
                    b'\x20' + encode_uleb128(new_cap) + b'\x6a\x24\x00' +  # heap_ptr += new_cap
                    # memory.copy(dst=new_data, src=hdr[8], size=len)
                    b'\x20' + encode_uleb128(new_data) +
                    b'\x20' + encode_uleb128(v_tmp) + b'\x28\x02\x08' +
                    b'\x20' + encode_uleb128(len_tmp) +
                    b'\xfc\x0a\x00\x00' +
                    # hdr[4] = new_cap; hdr[8] = new_data
                    b'\x20' + encode_uleb128(v_tmp) + b'\x20' + encode_uleb128(new_cap) + b'\x36\x02\x04' +
                    b'\x20' + encode_uleb128(v_tmp) + b'\x20' + encode_uleb128(new_data) + b'\x36\x02\x08' +
                b'\x0b' +
                # store byte at data_ptr + len
                b'\x20' + encode_uleb128(v_tmp) + b'\x28\x02\x08' +
                b'\x20' + encode_uleb128(len_tmp) + b'\x6a' +
                b'\x20' + encode_uleb128(x_tmp) + b'\x3a\x00\x00' +
                # hdr[0] = len + 1
                b'\x20' + encode_uleb128(v_tmp) + b'\x20' + encode_uleb128(len_tmp) + b'\x41\x01\x6a\x36\x02\x00'
            )
            return 'Unit', code

        if op == 'call':
            args = extract_labeled_args(node.items[1:], node.line, node.col, [':fn', ':args'])
            fn_node, args_form = args[':fn'], args[':args']
            if not isinstance(fn_node, Atom) or fn_node.kind != 'IDENT' or fn_node.value not in funcs:
                raise CompileError("E_UNDEFINED_FN", f"Unknown function '{getattr(fn_node, 'value', fn_node)}'", fn_node.line, fn_node.col)
            callee = funcs[fn_node.value]
            if callee.effects == 'mem' and sig.effects == 'pure':
                raise CompileError("E_EFFECT_VIOLATION",
                                   f"Pure function '{sig.name}' cannot call mem function '{callee.name}'",
                                   node.line, node.col, expected='pure', actual='mem')
            if not isinstance(args_form, Form) or args_form.kind != 'BRACK':
                raise CompileError("E_SYNTAX", ":args must be ⟦...⟧", args_form.line, args_form.col)
            req_labels = [f":{pname}" for pname, _ in callee.params]
            labeled_vals = extract_labeled_args(args_form.items, args_form.line, args_form.col, req_labels)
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
    if actual_ret != sig.ret_type:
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


def build_wasm(func_asts: List[Tuple[FuncSig, Any]], bodies: List[bytes]) -> bytes:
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

    mem_p = bytes([0x01, 0x00, 0x04])  # 4 pages (256KB)
    global_p = bytes([0x01, 0x7f, 0x01, 0x41]) + encode_sleb128(1024) + bytes([0x0b])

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
    )


if __name__ == '__main__':
    if len(sys.argv) < 3:
        print("Usage: compiler_v3.py <input.ai> <output.wasm>", file=sys.stderr)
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
