#!/usr/bin/env python3
"""
Phase 1 Bootstrap Compiler for a safe, AI-friendly language targeting WASM directly.
Features:
- Unambiguous S-expression syntax (zero operator precedence / dangling-else traps)
- Strict static types (i32, bool; no implicit casts)
- Mandatory initialization on `let`
- Total `if` expressions (both branches required, must match type)
- Machine-readable JSON diagnostics for AI self-correction
- Direct WASM binary emission (no LLVM / external dependencies)
"""

import json
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class Token:
    kind: str  # 'LPAREN', 'RPAREN', 'INT', 'BOOL', 'IDENT'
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
        elif ch == '(':
            tokens.append(Token('LPAREN', '(', line, col))
            i += 1
            col += 1
        elif ch == ')':
            tokens.append(Token('RPAREN', ')', line, col))
            i += 1
            col += 1
        else:
            start_col = col
            start = i
            while i < n and src[i] not in (' ', '\t', '\r', '\n', '(', ')', ';'):
                i += 1
                col += 1
            word = src[start:i]
            if word == 'true':
                tokens.append(Token('BOOL', True, line, start_col))
            elif word == 'false':
                tokens.append(Token('BOOL', False, line, start_col))
            elif word.lstrip('-').isdigit() and word != '-':
                val = int(word)
                if val < -2147483648 or val > 2147483647:
                    raise CompileError("E_INT_OVERFLOW", f"i32 literal out of range: {word}", line, start_col)
                tokens.append(Token('INT', val, line, start_col))
            else:
                tokens.append(Token('IDENT', word, line, start_col))
    return tokens


@dataclass
class SExpr:
    items: List[Any]
    line: int
    col: int


@dataclass
class Atom:
    kind: str
    value: Any
    line: int
    col: int


def parse_sexprs(tokens: List[Token]) -> List[Any]:
    pos = 0

    def parse_one() -> Any:
        nonlocal pos
        if pos >= len(tokens):
            last = tokens[-1] if tokens else Token('EOF', '', 1, 1)
            raise CompileError("E_SYNTAX", "Unexpected end of input", last.line, last.col)
        tok = tokens[pos]
        if tok.kind == 'LPAREN':
            pos += 1
            items = []
            while pos < len(tokens) and tokens[pos].kind != 'RPAREN':
                items.append(parse_one())
            if pos >= len(tokens):
                raise CompileError("E_SYNTAX", "Unclosed '('", tok.line, tok.col)
            pos += 1  # consume RPAREN
            return SExpr(items, tok.line, tok.col)
        elif tok.kind == 'RPAREN':
            raise CompileError("E_SYNTAX", "Unexpected ')'", tok.line, tok.col)
        else:
            pos += 1
            return Atom(tok.kind, tok.value, tok.line, tok.col)

    exprs = []
    while pos < len(tokens):
        exprs.append(parse_one())
    return exprs


# --- Type Checker & AST ---

VALID_TYPES = {'i32', 'bool'}
BIN_OPS = {
    '+': (('i32', 'i32'), 'i32', 0x6a),
    '-': (('i32', 'i32'), 'i32', 0x6b),
    '*': (('i32', 'i32'), 'i32', 0x6c),
    '/': (('i32', 'i32'), 'i32', 0x6d),
    '==': (('i32', 'i32'), 'bool', 0x46),
    '!=': (('i32', 'i32'), 'bool', 0x47),
    '<': (('i32', 'i32'), 'bool', 0x48),
    '>': (('i32', 'i32'), 'bool', 0x4a),
    '<=': (('i32', 'i32'), 'bool', 0x4c),
    '>=': (('i32', 'i32'), 'bool', 0x4e),
}


@dataclass
class FuncSig:
    name: str
    params: List[Tuple[str, str]]
    ret_type: str
    index: int


def check_and_compile_program(src: str) -> bytes:
    tokens = tokenize(src)
    top_exprs = parse_sexprs(tokens)

    funcs: Dict[str, FuncSig] = {}
    func_asts: List[Tuple[FuncSig, Any]] = []

    # Pass 1: collect function signatures
    for idx, node in enumerate(top_exprs):
        if not isinstance(node, SExpr) or not node.items:
            raise CompileError("E_SYNTAX", "Top-level form must be (fn ...)", node.line, node.col)
        head = node.items[0]
        if not isinstance(head, Atom) or head.kind != 'IDENT' or head.value != 'fn':
            raise CompileError("E_SYNTAX", "Only 'fn' is allowed at top level", head.line, head.col)
        if len(node.items) != 5:
            raise CompileError("E_SYNTAX", "(fn name ((param type)...) ret_type body) expected", node.line, node.col)
        name_node, params_node, ret_node, body_node = node.items[1], node.items[2], node.items[3], node.items[4]
        if not isinstance(name_node, Atom) or name_node.kind != 'IDENT':
            raise CompileError("E_SYNTAX", "Function name must be an identifier", name_node.line, name_node.col)
        if name_node.value in funcs:
            raise CompileError("E_DUP_FN", f"Duplicate function '{name_node.value}'", name_node.line, name_node.col)
        if not isinstance(params_node, SExpr):
            raise CompileError("E_SYNTAX", "Parameter list must be (...)", params_node.line, params_node.col)
        params: List[Tuple[str, str]] = []
        seen_params = set()
        for p in params_node.items:
            if not isinstance(p, SExpr) or len(p.items) != 2:
                raise CompileError("E_SYNTAX", "Parameter must be (name type)", p.line, p.col)
            pn, pt = p.items[0], p.items[1]
            if not isinstance(pn, Atom) or pn.kind != 'IDENT':
                raise CompileError("E_SYNTAX", "Parameter name must be identifier", pn.line, pn.col)
            if not isinstance(pt, Atom) or pt.value not in VALID_TYPES:
                raise CompileError("E_UNKNOWN_TYPE", f"Unknown type '{getattr(pt, 'value', pt)}'", pt.line, pt.col)
            if pn.value in seen_params:
                raise CompileError("E_DUP_PARAM", f"Duplicate parameter '{pn.value}'", pn.line, pn.col)
            seen_params.add(pn.value)
            params.append((pn.value, pt.value))
        if not isinstance(ret_node, Atom) or ret_node.value not in VALID_TYPES:
            raise CompileError("E_UNKNOWN_TYPE", f"Unknown return type '{getattr(ret_node, 'value', ret_node)}'", ret_node.line, ret_node.col)

        sig = FuncSig(name_node.value, params, ret_node.value, idx)
        funcs[sig.name] = sig
        func_asts.append((sig, body_node))

    # Pass 2: type-check and emit WASM bodies
    wasm_bodies: List[bytes] = []
    for sig, body in func_asts:
        wasm_bodies.append(compile_func(sig, body, funcs))

    return build_wasm_module(func_asts, wasm_bodies)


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


def wasm_valtype(t: str) -> int:
    # Both i32 and bool map to i32 (0x7f) in WASM
    return 0x7f


def compile_func(sig: FuncSig, body: Any, funcs: Dict[str, FuncSig]) -> bytes:
    locals_map: Dict[str, Tuple[int, str]] = {}
    for idx, (pname, ptype) in enumerate(sig.params):
        locals_map[pname] = (idx, ptype)
    extra_locals: List[str] = []

    def alloc_local(name: str, ty: str) -> int:
        idx = len(sig.params) + len(extra_locals)
        extra_locals.append(ty)
        locals_map[name] = (idx, ty)
        return idx

    def emit_expr(node: Any, env: Dict[str, Tuple[int, str]]) -> Tuple[str, bytes]:
        if isinstance(node, Atom):
            if node.kind == 'INT':
                return 'i32', b'\x41' + encode_sleb128(node.value)
            if node.kind == 'BOOL':
                return 'bool', b'\x41' + encode_sleb128(1 if node.value else 0)
            if node.kind == 'IDENT':
                if node.value not in env:
                    raise CompileError("E_UNDEFINED_VAR", f"Undefined variable '{node.value}'", node.line, node.col)
                idx, ty = env[node.value]
                return ty, b'\x20' + encode_uleb128(idx)
            raise CompileError("E_SYNTAX", "Invalid atom", node.line, node.col)

        if not isinstance(node, SExpr) or not node.items:
            raise CompileError("E_SYNTAX", "Empty expression '()' is not allowed", node.line, node.col)

        head = node.items[0]
        if not isinstance(head, Atom) or head.kind != 'IDENT':
            raise CompileError("E_SYNTAX", "Operator must be an identifier", head.line, head.col)
        op = head.value

        if op in BIN_OPS:
            if len(node.items) != 3:
                raise CompileError("E_ARITY", f"Operator '{op}' expects 2 arguments", node.line, node.col)
            (exp_l, exp_r), ret_ty, opcode = BIN_OPS[op]
            lt, lcode = emit_expr(node.items[1], env)
            rt, rcode = emit_expr(node.items[2], env)
            if lt != exp_l:
                raise CompileError("E_TYPE_MISMATCH", f"Left operand of '{op}' has wrong type",
                                   node.items[1].line, node.items[1].col, expected=exp_l, actual=lt)
            if rt != exp_r:
                raise CompileError("E_TYPE_MISMATCH", f"Right operand of '{op}' has wrong type",
                                   node.items[2].line, node.items[2].col, expected=exp_r, actual=rt)
            return ret_ty, lcode + rcode + bytes([opcode])

        if op == 'if':
            if len(node.items) != 4:
                raise CompileError("E_SYNTAX", "(if cond then else) requires both branches", node.line, node.col)
            ct, ccode = emit_expr(node.items[1], env)
            if ct != 'bool':
                raise CompileError("E_TYPE_MISMATCH", "Condition of 'if' must be bool",
                                   node.items[1].line, node.items[1].col, expected='bool', actual=ct)
            tt, tcode = emit_expr(node.items[2], env)
            et, ecode = emit_expr(node.items[3], env)
            if tt != et:
                raise CompileError("E_TYPE_MISMATCH", "'if' branches must return the same type",
                                   node.items[3].line, node.items[3].col, expected=tt, actual=et)
            return tt, ccode + b'\x04' + bytes([wasm_valtype(tt)]) + tcode + b'\x05' + ecode + b'\x0b'

        if op == 'let':
            # (let name type init_expr body_expr)
            if len(node.items) != 5:
                raise CompileError("E_SYNTAX", "(let name type init body) expected", node.line, node.col)
            vname, vtype, init_node, rest_node = node.items[1], node.items[2], node.items[3], node.items[4]
            if not isinstance(vname, Atom) or vname.kind != 'IDENT':
                raise CompileError("E_SYNTAX", "Variable name must be identifier", vname.line, vname.col)
            if not isinstance(vtype, Atom) or vtype.value not in VALID_TYPES:
                raise CompileError("E_UNKNOWN_TYPE", f"Unknown type '{getattr(vtype, 'value', vtype)}'", vtype.line, vtype.col)
            it, icode = emit_expr(init_node, env)
            if it != vtype.value:
                raise CompileError("E_TYPE_MISMATCH", f"Initializer for '{vname.value}' has wrong type",
                                   init_node.line, init_node.col, expected=vtype.value, actual=it)
            idx = alloc_local(vname.value, vtype.value)
            new_env = dict(env)
            new_env[vname.value] = (idx, vtype.value)
            bt, bcode = emit_expr(rest_node, new_env)
            return bt, icode + b'\x21' + encode_uleb128(idx) + bcode

        if op in funcs:
            callee = funcs[op]
            args = node.items[1:]
            if len(args) != len(callee.params):
                raise CompileError("E_ARITY", f"Function '{op}' expects {len(callee.params)} args, got {len(args)}",
                                   node.line, node.col)
            code = bytearray()
            for arg_node, (pname, ptype) in zip(args, callee.params):
                at, acode = emit_expr(arg_node, env)
                if at != ptype:
                    raise CompileError("E_TYPE_MISMATCH", f"Argument '{pname}' of '{op}' has wrong type",
                                       arg_node.line, arg_node.col, expected=ptype, actual=at)
                code.extend(acode)
            code.append(0x10)  # call
            code.extend(encode_uleb128(callee.index))
            return callee.ret_type, bytes(code)

        raise CompileError("E_UNDEFINED_FN", f"Unknown operator or function '{op}'", head.line, head.col)

    actual_ret, code = emit_expr(body, locals_map)
    if actual_ret != sig.ret_type:
        raise CompileError("E_TYPE_MISMATCH", f"Function '{sig.name}' body type mismatch",
                           body.line, body.col, expected=sig.ret_type, actual=actual_ret)

    # Encode locals: group consecutive or emit simple count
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


def build_wasm_module(func_asts: List[Tuple[FuncSig, Any]], wasm_bodies: List[bytes]) -> bytes:
    # Type section (1)
    type_payload = bytearray(encode_uleb128(len(func_asts)))
    for sig, _ in func_asts:
        type_payload.append(0x60)
        type_payload.extend(encode_uleb128(len(sig.params)))
        for _, pt in sig.params:
            type_payload.append(wasm_valtype(pt))
        type_payload.extend(encode_uleb128(1))
        type_payload.append(wasm_valtype(sig.ret_type))

    # Function section (3)
    func_payload = bytearray(encode_uleb128(len(func_asts)))
    for i in range(len(func_asts)):
        func_payload.extend(encode_uleb128(i))

    # Export section (7) - export all top-level functions
    export_payload = bytearray(encode_uleb128(len(func_asts)))
    for sig, _ in func_asts:
        export_payload.extend(encode_str(sig.name))
        export_payload.append(0x00)  # func
        export_payload.extend(encode_uleb128(sig.index))

    # Code section (10)
    code_payload = bytearray(encode_uleb128(len(wasm_bodies)))
    for b in wasm_bodies:
        code_payload.extend(b)

    return (
        b'\x00asm\x01\x00\x00\x00'
        + make_section(1, bytes(type_payload))
        + make_section(3, bytes(func_payload))
        + make_section(7, bytes(export_payload))
        + make_section(10, bytes(code_payload))
    )


if __name__ == '__main__':
    if len(sys.argv) < 3:
        print("Usage: compiler.py <input.ai> <output.wasm>", file=sys.stderr)
        sys.exit(1)
    with open(sys.argv[1], 'r', encoding='utf-8') as f:
        source = f.read()
    try:
        wasm = check_and_compile_program(source)
        with open(sys.argv[2], 'wb') as f:
            f.write(wasm)
        print(json.dumps({"ok": True, "bytes": len(wasm)}))
    except CompileError as e:
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)
