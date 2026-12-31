#!/usr/bin/env python3
"""
AI-Native Language Server (CLI/JSON interface) using compiler_v17.
Supports:
- `symbols <file.ai>` (fn, struct, test)
- `slice <file.ai> <symbol>` (returns source + callee signatures + referenced struct defs + callers)
- `upsert <file.ai> <symbol> <snippet.ai|-> <out.wasm>` (pass `-` to read snippet from stdin)
- `test <file.ai> <out.wasm>`
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Set

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compiler_v17 as comp


def _scan_balanced_span(src: str, start_off: int) -> int:
    """Scan balanced delimiter form starting at start_off; returns end offset (exclusive)."""
    n = len(src)
    depth = 0
    i = start_off
    while i < n:
        c = src[i]
        if c == "'":
            if i + 1 < n and src[i + 1] == '\\':
                i = min(n, i + 4) if (i + 3 < n and src[i + 3] == "'") else min(n, i + 2)
            elif i + 2 < n and src[i + 2] == "'":
                i += 3
            else:
                i += 1
                while i < n and src[i] != "'":
                    i += 1
                i = min(n, i + 1)
            continue
        elif c == 'b' and i + 1 < n and src[i + 1] == '"':
            i += 2
            while i < n and src[i] != '"':
                if src[i] == '\\':
                    i += 2
                else:
                    i += 1
            i = min(n, i + 1)
            continue
        elif c == ';':
            while i < n and src[i] != '\n':
                i += 1
            continue
        elif c in ('⟨', '⟦', '⦃', '('):
            depth += 1
        elif c in ('⟩', '⟧', '⦄', ')'):
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _collect_new_structs(node: Any, out: Set[str]):
    if isinstance(node, comp.Form):
        if node.kind == 'ANGLE' and node.items:
            head = node.items[0]
            if isinstance(head, comp.Atom) and head.kind == 'IDENT' and head.value == 'new':
                for i in range(1, len(node.items) - 1, 2):
                    k, v = node.items[i], node.items[i + 1]
                    if isinstance(k, comp.Atom) and k.value == ':type' and isinstance(v, comp.Atom):
                        out.add(unwrap_type_name(v.value))
        for item in node.items:
            _collect_new_structs(item, out)


def unwrap_type_name(ty: str) -> str:
    while ty.startswith('List<') and ty.endswith('>'):
        ty = ty[5:-1]
    return ty


def collect_refs(node: Any, calls_out: Set[str], structs_out: Set[str], known_structs: Set[str]):
    if isinstance(node, comp.Atom):
        if node.kind == 'IDENT':
            base = unwrap_type_name(node.value)
            if base in known_structs:
                structs_out.add(base)
        return
    if isinstance(node, comp.Form):
        if node.kind == 'ANGLE' and node.items:
            head = node.items[0]
            if isinstance(head, comp.Atom) and head.kind == 'IDENT' and head.value == 'call':
                for i in range(1, len(node.items) - 1, 2):
                    k, v = node.items[i], node.items[i + 1]
                    if isinstance(k, comp.Atom) and k.value == ':fn' and isinstance(v, comp.Atom):
                        calls_out.add(v.value)
        for it in node.items:
            collect_refs(it, calls_out, structs_out, known_structs)


def extract_top_level_spans(src: str) -> List[Dict[str, Any]]:
    tokens = comp.tokenize(src)
    forms = comp.parse_forms(tokens)

    # First collect all struct names
    known_structs: Set[str] = set()
    for form in forms:
        if isinstance(form, comp.Form) and form.items and form.items[0].value == 'struct':
            args = comp.extract_labeled_args(form.items[1:], form.line, form.col, [':name', ':fields'])
            known_structs.add(args[':name'].value)

    line_starts = [0]
    for idx, ch in enumerate(src):
        if ch == '\n':
            line_starts.append(idx + 1)

    def offset(line: int, col: int) -> int:
        return line_starts[line - 1] + (col - 1)

    res = []
    n = len(src)
    for form in forms:
        start_off = offset(form.line, form.col)
        end_off = _scan_balanced_span(src, start_off)
        head = form.items[0].value
        if head == 'fn':
            args = comp.extract_labeled_args(form.items[1:], form.line, form.col,
                                             [':name', ':params', ':ret', ':effects', ':body'])
            name = args[':name'].value
            params = [(p.items[0].value, p.items[1].value) for p in args[':params'].items]
            ret = args[':ret'].value
            eff = args[':effects'].value
            calls: Set[str] = set()
            structs_used: Set[str] = set()
            for _, pt in params:
                base_pt = unwrap_type_name(pt)
                if base_pt in known_structs:
                    structs_used.add(base_pt)
            base_ret = unwrap_type_name(ret)
            if base_ret in known_structs:
                structs_used.add(base_ret)
            collect_refs(args[':body'], calls, structs_used, known_structs)
            new_structs: Set[str] = set()
            _collect_new_structs(args[':body'], new_structs)
            res.append({
                "kind": "fn",
                "name": name,
                "params": params,
                "ret": ret,
                "effects": eff,
                "calls": sorted(calls),
                "structs": sorted(structs_used),
                "new_structs": sorted(new_structs),
                "start": start_off,
                "end": end_off,
                "text": src[start_off:end_off],
            })
        elif head == 'struct':
            args = comp.extract_labeled_args(form.items[1:], form.line, form.col, [':name', ':fields'])
            name = args[':name'].value
            fields = [(f.items[0].value, f.items[1].value) for f in args[':fields'].items]
            res.append({
                "kind": "struct",
                "name": name,
                "fields": fields,
                "calls": [],
                "structs": [],
                "start": start_off,
                "end": end_off,
                "text": src[start_off:end_off],
            })
        elif head == 'const':
            args = comp.extract_labeled_args(form.items[1:], form.line, form.col, [':name', ':type', ':val'])
            cval = args[':val'].value
            res.append({
                "kind": "const",
                "name": args[':name'].value,
                "type": args[':type'].value,
                "val": cval,
                "calls": [],
                "structs": [],
                "start": start_off,
                "end": end_off,
                "text": src[start_off:end_off],
            })
        elif head == 'import':
            args = comp.extract_labeled_args(form.items[1:], form.line, form.col, [':path'])
            path_str = args[':path'].value.decode('utf-8')
            res.append({
                "kind": "import",
                "name": path_str,
                "calls": [],
                "structs": [],
                "start": start_off,
                "end": end_off,
                "text": src[start_off:end_off],
            })
        elif head == 'test':
            args = comp.extract_labeled_args(form.items[1:], form.line, form.col, [':name', ':body', ':expect'])
            name = args[':name'].value
            calls = set()
            structs_used = set()
            collect_refs(args[':body'], calls, structs_used, known_structs)
            new_structs: Set[str] = set()
            _collect_new_structs(args[':body'], new_structs)
            res.append({
                "kind": "test",
                "name": name,
                "calls": sorted(calls),
                "structs": sorted(structs_used),
                "new_structs": sorted(new_structs),
                "start": start_off,
                "end": end_off,
                "text": src[start_off:end_off],
            })
        else:
            raise comp.CompileError(
                "E_UNKNOWN_FORM",
                f"Unknown top-level form '{head}' (expected import, const, struct, fn, or test)",
                form.line, form.col,
            )
    return res


DEFAULT_TEST_TIMEOUT_SEC = 10.0


def _fail_file_not_found(path: str, t0: float, committed: bool = None):
    payload: Dict[str, Any] = {
        "ok": False,
        "elapsed_ms": _ms(t0),
        "error": {"code": "E_FILE_NOT_FOUND", "message": f"File not found: {path}"},
    }
    if committed is not None:
        payload["committed"] = committed
    print(json.dumps(payload, ensure_ascii=False))
    sys.exit(1)


def _read_text_or_fail(path: str, t0: float, committed: bool = None) -> str:
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return f.read()
    except OSError:
        _fail_file_not_found(path, t0, committed=committed)


def _ensure_file_exists(path: str, t0: float):
    if not os.path.isfile(path):
        _fail_file_not_found(path, t0)


def run_wasm_tests(wasm_path: str, test_names: List[str], timeout: float = DEFAULT_TEST_TIMEOUT_SEC) -> Dict[str, Any]:
    js = """
const fs = require('fs');
const wasmPath = process.argv[1];
const tests = JSON.parse(process.argv[2]);
const bytes = fs.readFileSync(wasmPath);
if (!WebAssembly.validate(bytes)) {
  console.log(JSON.stringify({all_passed: false, error_code: 'E_INVALID_WASM', error: 'WebAssembly.validate failed', results: []}));
  process.exit(0);
}
if (tests.length === 0) {
  console.log(JSON.stringify({all_passed: true, validated: true, results: []}));
  process.exit(0);
}
WebAssembly.instantiate(bytes).then(({instance}) => {
  const results = [];
  let allPassed = true;
  for (const t of tests) {
    try {
      const ok = instance.exports['__test__' + t]() === 1;
      if (ok) {
        results.push({name: t, passed: true});
      } else {
        let detail = {name: t, passed: false};
        if (instance.exports['__test_val__' + t] && instance.exports['__test_exp__' + t]) {
          detail.actual = instance.exports['__test_val__' + t]();
          detail.expected = instance.exports['__test_exp__' + t]();
        }
        results.push(detail);
        allPassed = false;
      }
    } catch (e) {
      results.push({name: t, passed: false, trap: e.message});
      allPassed = false;
    }
  }
  console.log(JSON.stringify({all_passed: allPassed, validated: true, results}));
}).catch(e => {
  console.log(JSON.stringify({all_passed: false, error_code: 'E_INVALID_WASM', error: e.message, results: []}));
});
"""
    try:
        proc = subprocess.run(
            ['node', '-e', js, wasm_path, json.dumps(test_names)],
            capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return {
            "all_passed": False,
            "error_code": "E_TEST_TIMEOUT",
            "error": f"Test execution timed out after {timeout}s",
            "results": [],
        }
    if proc.returncode != 0:
        return {"all_passed": False, "error": proc.stderr.strip(), "results": []}
    return json.loads(proc.stdout.strip())


def _test_and_commit_wasm(wasm: bytes, test_names: List[str], wasm_out: str, run_tests: bool = True):
    """Validate and optionally test WASM in a temp file before atomically replacing wasm_out."""
    out_abs = os.path.abspath(wasm_out)
    out_dir = os.path.dirname(out_abs) or '.'
    os.makedirs(out_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.ailang_tmp_', suffix='.wasm', dir=out_dir)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(wasm)
        if run_tests:
            test_res = run_wasm_tests(tmp_path, test_names)
        else:
            test_res = run_wasm_tests(tmp_path, [])
            if test_res.get("all_passed", False):
                test_res["skipped"] = True
        if test_res.get("all_passed", False):
            os.replace(tmp_path, out_abs)
            tmp_path = None
        return test_res
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def collect_spans_with_imports(path: str, seen: set = None, is_root: bool = True, label: str = None):
    if seen is None:
        seen = set()
    real = os.path.realpath(path)
    if real in seen or not os.path.isfile(real):
        return []
    seen.add(real)
    with open(real, 'r', encoding='utf-8') as f:
        src = f.read()
    cur_dir = os.path.dirname(real)
    items = extract_top_level_spans(src)
    out = []
    for it in items:
        if it["kind"] == "import":
            if is_root:
                out.append(it)
            imp_path = os.path.join(cur_dir, it["name"])
            out.extend(collect_spans_with_imports(imp_path, seen, is_root=False, label=it["name"]))
            continue
        if not is_root and it["kind"] == "test":
            continue
        entry = dict(it)
        if not is_root and label:
            entry["from"] = label
        out.append(entry)
    return out


def cmd_symbols(path: str):
    t0 = time.perf_counter()
    _ensure_file_exists(path, t0)
    items = collect_spans_with_imports(path)
    summary = [
        {k: v for k, v in it.items() if k not in ('start', 'end', 'text')}
        for it in items
    ]
    print(json.dumps({"ok": True, "symbols": summary, "elapsed_ms": _ms(t0)}, ensure_ascii=False, indent=2))


def cmd_slice(path: str, sym_name: str):
    t0 = time.perf_counter()
    _ensure_file_exists(path, t0)
    items = collect_spans_with_imports(path)
    fns_by_name = {it["name"]: it for it in items if it["kind"] == "fn"}
    structs_by_name = {it["name"]: it for it in items if it["kind"] == "struct"}
    consts_by_name = {it["name"]: it for it in items if it["kind"] == "const"}
    tests_by_name = {it["name"]: it for it in items if it["kind"] == "test"}

    target = fns_by_name.get(sym_name) or structs_by_name.get(sym_name) or consts_by_name.get(sym_name) or tests_by_name.get(sym_name)
    if not target:
        print(json.dumps({"ok": False, "elapsed_ms": _ms(t0), "error": f"Symbol '{sym_name}' not found"}))
        sys.exit(1)

    callee_sigs = [
        {**{"name": fns_by_name[c]["name"], "params": fns_by_name[c]["params"],
            "ret": fns_by_name[c]["ret"], "effects": fns_by_name[c]["effects"]},
         **({"from": fns_by_name[c]["from"]} if "from" in fns_by_name[c] else {})}
        for c in target.get("calls", []) if c in fns_by_name
    ]
    import re as _re
    ref_structs = set(target.get("structs", []))
    for tok in _re.findall(r'[A-Za-z_][A-Za-z0-9_]*', target.get("text", "")):
        if tok in structs_by_name:
            ref_structs.add(tok)
    struct_defs = [
        {**{"name": structs_by_name[s]["name"], "fields": structs_by_name[s]["fields"]},
         **({"from": structs_by_name[s]["from"]} if "from" in structs_by_name[s] else {})}
        for s in sorted(ref_structs) if s in structs_by_name
    ]
    callers = [it["name"] for it in items if sym_name in it.get("calls", []) or sym_name in it.get("structs", [])]
    payload = {
        "ok": True,
        "target": target["name"],
        "kind": target["kind"],
        "source": target["text"],
        "callee_signatures": callee_sigs,
        "struct_definitions": struct_defs,
        "callers": callers,
        "elapsed_ms": _ms(t0),
    }
    if target["kind"] == "struct":
        constructed_by = [it["name"] for it in items if sym_name in it.get("new_structs", [])]
        payload["constructed_by"] = constructed_by
        payload["typed_by"] = [c for c in callers if c not in constructed_by]
    print(json.dumps(payload, ensure_ascii=False, indent=2))




def cmd_slice_many(path: str, sym_names: List[str]):
    t0 = time.perf_counter()
    _ensure_file_exists(path, t0)
    items = collect_spans_with_imports(path)
    fns_by_name = {it["name"]: it for it in items if it["kind"] == "fn"}
    structs_by_name = {it["name"]: it for it in items if it["kind"] == "struct"}
    consts_by_name = {it["name"]: it for it in items if it["kind"] == "const"}
    tests_by_name = {it["name"]: it for it in items if it["kind"] == "test"}
    import re as _re
    slices = []
    missing = []
    for sym_name in sym_names:
        target = fns_by_name.get(sym_name) or structs_by_name.get(sym_name) or consts_by_name.get(sym_name) or tests_by_name.get(sym_name)
        if not target:
            missing.append(sym_name)
            continue
        callee_sigs = [
            {**{"name": fns_by_name[c]["name"], "params": fns_by_name[c]["params"],
                "ret": fns_by_name[c]["ret"], "effects": fns_by_name[c]["effects"]},
             **({"from": fns_by_name[c]["from"]} if "from" in fns_by_name[c] else {})}
            for c in target.get("calls", []) if c in fns_by_name
        ]
        ref_structs = set(target.get("structs", []))
        for tok in _re.findall(r'[A-Za-z_][A-Za-z0-9_]*', target.get("text", "")):
            if tok in structs_by_name:
                ref_structs.add(tok)
        struct_defs = [
            {**{"name": structs_by_name[s]["name"], "fields": structs_by_name[s]["fields"]},
             **({"from": structs_by_name[s]["from"]} if "from" in structs_by_name[s] else {})}
            for s in sorted(ref_structs) if s in structs_by_name
        ]
        callers = [it["name"] for it in items if sym_name in it.get("calls", []) or sym_name in it.get("structs", [])]
        entry = {
            "target": target["name"],
            "kind": target["kind"],
            "source": target["text"],
            "callee_signatures": callee_sigs,
            "struct_definitions": struct_defs,
            "callers": callers,
        }
        if target["kind"] == "struct":
            constructed_by = [it["name"] for it in items if sym_name in it.get("new_structs", [])]
            entry["constructed_by"] = constructed_by
            entry["typed_by"] = [c for c in callers if c not in constructed_by]
        slices.append(entry)
    ok = len(missing) == 0
    print(json.dumps({"ok": ok, "slices": slices, "missing": missing, "elapsed_ms": _ms(t0)}, ensure_ascii=False, indent=2))
    if not ok:
        sys.exit(1)


def cmd_upsert(path: str, sym_name: str, snippet_path: str, wasm_out: str, run_tests: bool = True):
    t0 = time.perf_counter()
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8') as f:
            src = f.read()
    else:
        src = ""
    if snippet_path == '-':
        snippet = sys.stdin.read().strip()
    else:
        snippet = _read_text_or_fail(snippet_path, t0, committed=False).strip()

    try:
        snip_items = extract_top_level_spans(snippet)
        if len(snip_items) != 1 or snip_items[0]["name"] != sym_name:
            print(json.dumps({
                "ok": False,
                "committed": False,
                "symbol": sym_name,
                "elapsed_ms": _ms(t0),
                "error": {"code": "E_SNIPPET_MISMATCH",
                          "message": f"Snippet must define exactly one symbol named '{sym_name}'"}
            }, ensure_ascii=False))
            sys.exit(1)
    except comp.CompileError as e:
        e.payload["committed"] = False
        e.payload["symbol"] = sym_name
        e.payload["elapsed_ms"] = _ms(t0)
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)

    snip_kind = snip_items[0]["kind"]
    try:
        items = extract_top_level_spans(src)
    except comp.CompileError as e:
        e.payload["committed"] = False
        e.payload["symbol"] = sym_name
        e.payload["kind"] = snip_kind
        e.payload["elapsed_ms"] = _ms(t0)
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)
    by_key = {(it["kind"], it["name"]): it for it in items}
    if (snip_kind, sym_name) in by_key:
        it = by_key[(snip_kind, sym_name)]
        new_src = src[:it["start"]] + snippet + src[it["end"]:]
        action = "replaced"
    else:
        new_src = (src.rstrip() + "\n\n" + snippet + "\n") if src.strip() else (snippet + "\n")
        action = "inserted"

    try:
        t_c = time.perf_counter()
        wasm, test_names = comp.check_and_compile(new_src, base_dir=os.path.dirname(os.path.abspath(path)))
        compile_ms = _ms(t_c)
    except comp.CompileError as e:
        e.payload["committed"] = False
        e.payload["elapsed_ms"] = _ms(t0)
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)

    t_t = time.perf_counter()
    test_res = _test_and_commit_wasm(wasm, test_names, wasm_out, run_tests=run_tests)
    test_ms = _ms(t_t)
    if not test_res.get("all_passed", False):
        err_code = test_res.get("error_code", "E_TEST_FAILED")
        err_msg = test_res.get("error", "One or more tests failed")
        print(json.dumps({
            "ok": False,
            "committed": False,
            "compile_ms": compile_ms,
            "test_ms": test_ms,
            "elapsed_ms": _ms(t0),
            "error": {"code": err_code, "message": err_msg},
            "tests": test_res
        }, ensure_ascii=False))
        sys.exit(1)

    with open(path, 'w', encoding='utf-8') as f:
        f.write(new_src)

    print(json.dumps({
        "ok": True,
        "action": action,
        "symbol": sym_name,
        "kind": snip_kind,
        "committed": True,
        "wasm_bytes": len(wasm),
        "compile_ms": compile_ms,
        "test_ms": test_ms,
        "elapsed_ms": _ms(t0),
        "tests": test_res,
    }, ensure_ascii=False))


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000.0, 2)


def cmd_check(path: str):
    t0 = time.perf_counter()
    src = _read_text_or_fail(path, t0)
    try:
        wasm, test_names = comp.check_and_compile(src, base_dir=os.path.dirname(os.path.abspath(path)))
    except comp.CompileError as e:
        e.payload["elapsed_ms"] = _ms(t0)
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)
    fd, tmp_path = tempfile.mkstemp(prefix='.ailang_chk_', suffix='.wasm')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(wasm)
        val_res = run_wasm_tests(tmp_path, [])
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
    if not val_res.get("all_passed", False):
        print(json.dumps({"ok": False, "elapsed_ms": _ms(t0), "error": {"code": val_res.get("error_code", "E_INVALID_WASM"), "message": val_res.get("error", "WASM validation failed")}}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps({"ok": True, "wasm_bytes": len(wasm), "validated": True, "test_count": len(test_names), "tests": test_names, "elapsed_ms": _ms(t0)}, ensure_ascii=False))


def cmd_test(path: str, wasm_out: str):
    t0 = time.perf_counter()
    src = _read_text_or_fail(path, t0)
    try:
        t_c = time.perf_counter()
        wasm, test_names = comp.check_and_compile(src, base_dir=os.path.dirname(os.path.abspath(path)))
        compile_ms = _ms(t_c)
    except comp.CompileError as e:
        e.payload["elapsed_ms"] = _ms(t0)
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)
    t_t = time.perf_counter()
    test_res = _test_and_commit_wasm(wasm, test_names, wasm_out, run_tests=True)
    test_ms = _ms(t_t)
    all_ok = test_res.get("all_passed", False)
    payload: Dict[str, Any] = {"ok": all_ok, "wasm_bytes": len(wasm), "compile_ms": compile_ms, "test_ms": test_ms, "elapsed_ms": _ms(t0), "tests": test_res}
    if not all_ok:
        payload["error"] = {"code": test_res.get("error_code", "E_TEST_FAILED"), "message": test_res.get("error", "One or more tests failed")}
    print(json.dumps(payload, ensure_ascii=False))
    if not all_ok:
        sys.exit(1)


def cmd_delete(path: str, sym_name: str, wasm_out: str, sym_kind: str = None):
    t0 = time.perf_counter()
    src = _read_text_or_fail(path, t0, committed=False)
    items = extract_top_level_spans(src)
    matches = [it for it in items if it["name"] == sym_name and (sym_kind is None or it["kind"] == sym_kind)]
    if not matches:
        payload = {"ok": False, "committed": False, "symbol": sym_name, "elapsed_ms": _ms(t0), "error": {"code": "E_NOT_FOUND", "message": f"Symbol '{sym_name}' not found"}}
        if sym_kind is not None:
            payload["kind"] = sym_kind
        print(json.dumps(payload, ensure_ascii=False))
        sys.exit(1)
    if len(matches) > 1 and sym_kind is None:
        print(json.dumps({"ok": False, "committed": False, "symbol": sym_name, "elapsed_ms": _ms(t0), "error": {"code": "E_AMBIGUOUS_SYMBOL", "message": f"Multiple symbols named '{sym_name}': {[m['kind'] for m in matches]}; specify kind"}}, ensure_ascii=False))
        sys.exit(1)
    it = matches[0]
    new_src = (src[:it["start"]].rstrip() + "\n\n" + src[it["end"]:].lstrip()).strip() + "\n"
    try:
        t_c = time.perf_counter()
        wasm, test_names = comp.check_and_compile(new_src, base_dir=os.path.dirname(os.path.abspath(path)))
        compile_ms = _ms(t_c)
    except comp.CompileError as e:
        e.payload["committed"] = False
        e.payload["elapsed_ms"] = _ms(t0)
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)
    t_t = time.perf_counter()
    test_res = _test_and_commit_wasm(wasm, test_names, wasm_out, run_tests=True)
    test_ms = _ms(t_t)
    if not test_res.get("all_passed", False):
        print(json.dumps({"ok": False, "committed": False, "compile_ms": compile_ms, "test_ms": test_ms, "elapsed_ms": _ms(t0), "error": {"code": test_res.get("error_code", "E_TEST_FAILED"), "message": test_res.get("error", "One or more tests failed")}, "tests": test_res}, ensure_ascii=False))
        sys.exit(1)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(new_src)
    print(json.dumps({"ok": True, "action": "deleted", "symbol": sym_name, "kind": it["kind"], "committed": True, "wasm_bytes": len(wasm), "compile_ms": compile_ms, "test_ms": test_ms, "elapsed_ms": _ms(t0), "tests": test_res}, ensure_ascii=False))


def cmd_batch_upsert(path: str, manifest_path: str, wasm_out: str, run_tests: bool = True):
    """Atomically apply multiple symbol upserts/deletes from a JSON manifest.
    Manifest format: [{"symbol": "name", "kind": "fn"|"struct"|"const"|"test"|"import" (optional), "code": "..."} | {"symbol": "name", "file": "..."} | {"symbol": "name", "delete": true}, ...]
    """
    t0 = time.perf_counter()
    raw = sys.stdin.read() if manifest_path == '-' else open(manifest_path, 'r', encoding='utf-8').read()
    try:
        ops = json.loads(raw)
        if not isinstance(ops, list) or not ops:
            raise ValueError("Manifest must be a non-empty JSON list")
    except Exception as e:
        print(json.dumps({"ok": False, "committed": False, "elapsed_ms": _ms(t0), "error": {"code": "E_BAD_MANIFEST", "message": str(e)}}, ensure_ascii=False))
        sys.exit(1)

    orig_src = _read_text_or_fail(path, t0, committed=False)

    # Parse base file ONCE (O(N) total instead of O(N^2) re-parsing per manifest op)
    try:
        items = extract_top_level_spans(orig_src)
    except comp.CompileError as e:
        e.payload["committed"] = False
        e.payload["elapsed_ms"] = _ms(t0)
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)

    # Track ordered top-level form records and index by (kind, name) and name
    form_list: List[Dict[str, Any]] = [
        {"kind": it["kind"], "name": it["name"], "text": it["text"], "deleted": False}
        for it in items
    ]
    by_key: Dict[tuple, int] = {(r["kind"], r["name"]): i for i, r in enumerate(form_list)}

    def _batch_op_err(idx: int, code: str, message: str, symbol: str = None, kind: str = None):
        payload: Dict[str, Any] = {
            "ok": False,
            "committed": False,
            "op_index": idx,
            "elapsed_ms": _ms(t0),
            "error": {"code": code, "message": message},
        }
        if symbol is not None:
            payload["symbol"] = symbol
        if kind is not None:
            payload["kind"] = kind
        print(json.dumps(payload, ensure_ascii=False))
        sys.exit(1)

    applied = []
    for idx, op in enumerate(ops):
        if not isinstance(op, dict) or "symbol" not in op:
            _batch_op_err(idx, "E_BAD_MANIFEST", f"Entry {idx} missing 'symbol'", kind=op.get("kind") if isinstance(op, dict) else None)
        sym_name = op["symbol"]
        op_kind = op.get("kind")
        if op.get("delete"):
            match_idxs = [
                i for i, r in enumerate(form_list)
                if not r["deleted"] and r["name"] == sym_name and (op_kind is None or r["kind"] == op_kind)
            ]
            if not match_idxs:
                _batch_op_err(idx, "E_NOT_FOUND", f"Symbol '{sym_name}' not found", symbol=sym_name, kind=op_kind)
            if len(match_idxs) > 1 and op_kind is None:
                kinds = [form_list[i]["kind"] for i in match_idxs]
                _batch_op_err(idx, "E_AMBIGUOUS_SYMBOL", f"Multiple symbols named '{sym_name}': {kinds}; specify 'kind'", symbol=sym_name)
            rec = form_list[match_idxs[0]]
            rec["deleted"] = True
            by_key.pop((rec["kind"], rec["name"]), None)
            applied.append({"symbol": sym_name, "kind": rec["kind"], "action": "deleted"})
            continue

        if "code" in op:
            snippet = op["code"].strip()
        elif "file" in op:
            try:
                with open(op["file"], 'r', encoding='utf-8') as sf:
                    snippet = sf.read().strip()
            except OSError as e:
                _batch_op_err(idx, "E_FILE_NOT_FOUND", f"Failed to read snippet file '{op['file']}': {e}", symbol=sym_name, kind=op_kind)
        else:
            _batch_op_err(idx, "E_BAD_MANIFEST", f"Entry {idx} ('{sym_name}') must provide 'code', 'file', or 'delete': true", symbol=sym_name, kind=op_kind)

        try:
            snip_items = extract_top_level_spans(snippet)
            if len(snip_items) != 1:
                raise ValueError(f"Snippet for '{sym_name}' must contain exactly 1 top-level form, found {len(snip_items)}")
            if snip_items[0]["name"] != sym_name:
                _batch_op_err(idx, "E_SYMBOL_MISMATCH", f"Manifest symbol '{sym_name}' does not match snippet name '{snip_items[0]['name']}'", symbol=sym_name, kind=snip_items[0]["kind"])
        except comp.CompileError as e:
            e.payload["committed"] = False
            e.payload["op_index"] = idx
            e.payload["symbol"] = sym_name
            if op_kind is not None:
                e.payload["kind"] = op_kind
            e.payload["elapsed_ms"] = _ms(t0)
            print(json.dumps(e.payload, ensure_ascii=False))
            sys.exit(1)
        except Exception as e:
            _batch_op_err(idx, "E_BAD_SNIPPET", str(e), symbol=sym_name, kind=op_kind)

        snip_kind = snip_items[0]["kind"]
        if op_kind is not None and op_kind != snip_kind:
            _batch_op_err(idx, "E_KIND_MISMATCH", f"Manifest kind '{op_kind}' does not match snippet kind '{snip_kind}'", symbol=sym_name, kind=op_kind)
        key = (snip_kind, sym_name)
        if key in by_key:
            form_list[by_key[key]]["text"] = snippet
            applied.append({"symbol": sym_name, "kind": snip_kind, "action": "updated"})
        else:
            by_key[key] = len(form_list)
            form_list.append({"kind": snip_kind, "name": sym_name, "text": snippet, "deleted": False})
            applied.append({"symbol": sym_name, "kind": snip_kind, "action": "inserted"})

    new_src = "\n\n".join(r["text"] for r in form_list if not r["deleted"]) + "\n"

    try:
        t_c = time.perf_counter()
        wasm, test_names = comp.check_and_compile(new_src, base_dir=os.path.dirname(os.path.abspath(path)))
        compile_ms = _ms(t_c)
    except comp.CompileError as e:
        e.payload["committed"] = False
        e.payload["elapsed_ms"] = _ms(t0)
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)

    t_t = time.perf_counter()
    test_res = _test_and_commit_wasm(wasm, test_names, wasm_out, run_tests=run_tests)
    test_ms = _ms(t_t)
    if not test_res.get("all_passed", False):
        print(json.dumps({"ok": False, "committed": False, "compile_ms": compile_ms, "test_ms": test_ms, "elapsed_ms": _ms(t0), "error": {"code": test_res.get("error_code", "E_TEST_FAILED"), "message": test_res.get("error", "One or more tests failed")}, "tests": test_res}, ensure_ascii=False))
        sys.exit(1)

    with open(path, 'w', encoding='utf-8') as f:
        f.write(new_src)

    print(json.dumps({"ok": True, "committed": True, "applied": applied, "wasm_bytes": len(wasm), "compile_ms": compile_ms, "test_ms": test_ms, "elapsed_ms": _ms(t0), "tests": test_res}, ensure_ascii=False))



def _make_line_starts(src: str) -> List[int]:
    starts = [0]
    for idx, ch in enumerate(src):
        if ch == '\n':
            starts.append(idx + 1)
    return starts


def _node_span(src: str, line_starts: List[int], node: Any):
    start_off = line_starts[node.line - 1] + (node.col - 1)
    n = len(src)
    if isinstance(node, comp.Form):
        return start_off, _scan_balanced_span(src, start_off)
    # Atom span
    i = start_off
    if i < n and src[i] == 'b' and i + 1 < n and src[i + 1] == '"':
        i += 2
        while i < n and src[i] != '"':
            i += 2 if src[i] == '\\' else 1
        return start_off, i + 1
    if i < n and src[i] == "'":
        if i + 1 < n and src[i + 1] == '\\':
            return start_off, min(n, i + 4)
        if i + 2 < n and src[i + 2] == "'":
            return start_off, min(n, i + 3)
    while i < n and src[i] not in (' ', '\t', '\n', '\r', ';', '⟨', '⟩', '⟦', '⟧', '⦃', '⦄', '(', ')'):
        i += 1
    return start_off, i


def _parse_ast_path(ast_path: str) -> List[str]:
    return [seg for seg in ast_path.strip().split('.') if seg]


def _get_labeled_child(form: comp.Form, label: str):
    items = form.items[1:]
    for i in range(0, len(items) - 1, 2):
        k, v = items[i], items[i + 1]
        if isinstance(k, comp.Atom) and k.value == label:
            return v
    return None


def _resolve_ast_slot(forms: List[Any], ast_path: str):
    """Resolve ast_path to (parent_list, index, target_node) for pure AST replacement."""
    segs = _parse_ast_path(ast_path)
    if not segs:
        raise ValueError("Empty ast_path")
    root = segs[0]
    if root.startswith('fn[') and root.endswith(']'):
        kind, name = 'fn', root[3:-1]
    elif root.startswith('test[') and root.endswith(']'):
        kind, name = 'test', root[5:-1]
    else:
        raise ValueError(f"Root segment must be fn[name] or test[name], got '{root}'")

    parent_list = forms
    parent_idx = -1
    cur = None
    for idx_f, f in enumerate(forms):
        if isinstance(f, comp.Form) and f.kind == 'ANGLE' and f.items and isinstance(f.items[0], comp.Atom) and f.items[0].value == kind:
            nm = _get_labeled_child(f, ':name')
            if isinstance(nm, comp.Atom) and nm.value == name:
                parent_idx = idx_f
                cur = f
                break
    if cur is None:
        raise KeyError(f"Symbol '{kind}[{name}]' not found")

    for seg in segs[1:]:
        if seg.startswith(':') and isinstance(cur, comp.Form) and cur.kind == 'ANGLE':
            found_i = None
            for i in range(1, len(cur.items) - 1, 2):
                k = cur.items[i]
                if isinstance(k, comp.Atom) and k.value == seg:
                    found_i = i + 1
                    break
            if found_i is None:
                raise KeyError(f"Label '{seg}' not found on '{cur.items[0].value}'")
            parent_list = cur.items
            parent_idx = found_i
            cur = cur.items[found_i]
        elif seg.startswith('[') and seg.endswith(']'):
            idx = int(seg[1:-1])
            if not isinstance(cur, comp.Form):
                raise KeyError(f"Index '{seg}' cannot be applied to atom")
            if idx < 0 or idx >= len(cur.items):
                raise KeyError(f"Index '{seg}' out of range (len={len(cur.items)})")
            parent_list = cur.items
            parent_idx = idx
            cur = cur.items[idx]
        elif seg.startswith('let[') and seg.endswith(']'):
            lname = seg[4:-1]
            if not isinstance(cur, comp.Form):
                raise KeyError(f"Segment '{seg}' requires a form")
            if cur.kind == 'ANGLE' and cur.items and isinstance(cur.items[0], comp.Atom) and cur.items[0].value == 'let':
                nm = _get_labeled_child(cur, ':name')
                if isinstance(nm, comp.Atom) and nm.value == lname:
                    continue
            found_i = None
            for i, it in enumerate(cur.items):
                if isinstance(it, comp.Form) and it.kind == 'ANGLE' and it.items and isinstance(it.items[0], comp.Atom) and it.items[0].value == 'let':
                    nm = _get_labeled_child(it, ':name')
                    if isinstance(nm, comp.Atom) and nm.value == lname:
                        found_i = i
                        break
            if found_i is None:
                raise KeyError(f"let[{lname}] not found")
            parent_list = cur.items
            parent_idx = found_i
            cur = cur.items[found_i]
        else:
            if isinstance(cur, comp.Form) and cur.kind == 'ANGLE' and cur.items and isinstance(cur.items[0], comp.Atom):
                if cur.items[0].value == seg:
                    continue
                if cur.items[0].value == 'let':
                    for i in range(1, len(cur.items) - 1, 2):
                        k, v = cur.items[i], cur.items[i + 1]
                        if isinstance(k, comp.Atom) and k.value == ':val':
                            if isinstance(v, comp.Form) and v.kind == 'ANGLE' and v.items and isinstance(v.items[0], comp.Atom) and v.items[0].value == seg:
                                parent_list = cur.items
                                parent_idx = i + 1
                                cur = v
                                break
                    else:
                        raise KeyError(f"Segment '{seg}' does not match current node")
                    continue
            raise KeyError(f"Segment '{seg}' does not match current node")
    return parent_list, parent_idx, cur


def cmd_serialize(path: str):
    t0 = time.perf_counter()
    src = _read_text_or_fail(path, t0)
    try:
        forms = comp.parse_forms(comp.tokenize(src))
        out = comp.serialize_forms(forms)
    except comp.CompileError as e:
        e.payload["elapsed_ms"] = _ms(t0)
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps({"ok": True, "source": out, "elapsed_ms": _ms(t0)}, ensure_ascii=False))


def cmd_patch(path: str, ast_path: str, snippet_path: str, wasm_out: str, run_tests: bool = True):
    t0 = time.perf_counter()
    src = _read_text_or_fail(path, t0, committed=False)
    if snippet_path == '-':
        snippet = sys.stdin.read().strip()
    else:
        snippet = _read_text_or_fail(snippet_path, t0, committed=False).strip()

    try:
        snip_forms = comp.parse_forms(comp.tokenize(snippet))
        if len(snip_forms) != 1:
            raise ValueError(f"Snippet must contain exactly 1 expression/form, found {len(snip_forms)}")
        snip_node = snip_forms[0]
    except comp.CompileError as e:
        e.payload["committed"] = False
        e.payload["elapsed_ms"] = _ms(t0)
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)
    except Exception as e:
        print(json.dumps({"ok": False, "committed": False, "elapsed_ms": _ms(t0), "error": {"code": "E_BAD_SNIPPET", "message": str(e)}}, ensure_ascii=False))
        sys.exit(1)

    try:
        forms = comp.parse_forms(comp.tokenize(src))
        parent_list, parent_idx, target = _resolve_ast_slot(forms, ast_path)
    except Exception as e:
        print(json.dumps({"ok": False, "committed": False, "elapsed_ms": _ms(t0), "error": {"code": "E_BAD_AST_PATH", "ast_path": ast_path, "message": str(e)}}, ensure_ascii=False))
        sys.exit(1)

    old_ser = comp.serialize_ast(target)
    new_ser = comp.serialize_ast(snip_node)
    # Pure AST mutation in memory (no text slicing/re-parsing)
    parent_list[parent_idx] = snip_node

    try:
        t_c = time.perf_counter()
        wasm, test_names = comp.check_and_compile_root_forms(forms, base_dir=os.path.dirname(os.path.abspath(path)))
        compile_ms = _ms(t_c)
    except comp.CompileError as e:
        e.payload["committed"] = False
        e.payload["elapsed_ms"] = _ms(t0)
        print(json.dumps(e.payload, ensure_ascii=False))
        sys.exit(1)

    t_t = time.perf_counter()
    test_res = _test_and_commit_wasm(wasm, test_names, wasm_out, run_tests=run_tests)
    test_ms = _ms(t_t)
    if not test_res.get("all_passed", False):
        print(json.dumps({"ok": False, "committed": False, "compile_ms": compile_ms, "test_ms": test_ms, "elapsed_ms": _ms(t0), "error": {"code": test_res.get("error_code", "E_TEST_FAILED"), "message": test_res.get("error", "One or more tests failed")}, "tests": test_res}, ensure_ascii=False))
        sys.exit(1)

    # Canonical serialization from the mutated AST
    with open(path, 'w', encoding='utf-8') as f:
        f.write(comp.serialize_forms(forms))

    print(json.dumps({
        "ok": True,
        "committed": True,
        "mode": "pure_ast",
        "ast_path": ast_path,
        "replaced": old_ser,
        "with": new_ser,
        "wasm_bytes": len(wasm),
        "compile_ms": compile_ms,
        "test_ms": test_ms,
        "elapsed_ms": _ms(t0),
        "tests": test_res,
    }, ensure_ascii=False))

def _require_args(args: List[str], count: int, usage: str):
    if len(args) < count:
        print(json.dumps({"ok": False, "error": {"code": "E_BAD_ARGS", "message": f"Usage: ai_lsp.py {usage}"}}, ensure_ascii=False))
        sys.exit(1)


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else ''
    if cmd == 'symbols':
        _require_args(sys.argv[2:], 1, 'symbols <file.ai>')
        cmd_symbols(sys.argv[2])
    elif cmd == 'slice':
        _require_args(sys.argv[2:], 2, 'slice <file.ai> <symbol>')
        cmd_slice(sys.argv[2], sys.argv[3])
    elif cmd == 'slice-many':
        _require_args(sys.argv[2:], 2, 'slice-many <file.ai> <sym1> [sym2 ...]')
        cmd_slice_many(sys.argv[2], sys.argv[3:])
    elif cmd == 'upsert':
        args = [a for a in sys.argv[2:] if a != '--no-test']
        do_test = '--no-test' not in sys.argv[2:]
        _require_args(args, 4, 'upsert [--no-test] <file.ai> <symbol> <snippet.ai|-> <out.wasm>')
        cmd_upsert(args[0], args[1], args[2], args[3], run_tests=do_test)
    elif cmd == 'batch-upsert':
        args = [a for a in sys.argv[2:] if a != '--no-test']
        do_test = '--no-test' not in sys.argv[2:]
        _require_args(args, 3, 'batch-upsert [--no-test] <file.ai> <manifest.json|-> <out.wasm>')
        cmd_batch_upsert(args[0], args[1], args[2], run_tests=do_test)
    elif cmd == 'patch':
        args = [a for a in sys.argv[2:] if a != '--no-test']
        do_test = '--no-test' not in sys.argv[2:]
        _require_args(args, 4, 'patch [--no-test] <file.ai> <ast_path> <snippet.ai|-> <out.wasm>')
        cmd_patch(args[0], args[1], args[2], args[3], run_tests=do_test)
    elif cmd == 'delete':
        _require_args(sys.argv[2:], 3, 'delete <file.ai> <symbol> <out.wasm>')
        cmd_delete(sys.argv[2], sys.argv[3], sys.argv[4])
    elif cmd == 'check':
        _require_args(sys.argv[2:], 1, 'check <file.ai>')
        cmd_check(sys.argv[2])
    elif cmd == 'serialize':
        _require_args(sys.argv[2:], 1, 'serialize <file.ai>')
        cmd_serialize(sys.argv[2])
    elif cmd == 'test':
        _require_args(sys.argv[2:], 2, 'test <file.ai> <out.wasm>')
        cmd_test(sys.argv[2], sys.argv[3])
    else:
        print(json.dumps({"ok": False, "error": {"code": "E_BAD_ARGS", "message": "Usage: ai_lsp.py [symbols|slice|slice-many|check|upsert [--no-test]|batch-upsert [--no-test]|patch [--no-test]|serialize|delete|test] ..."}}, ensure_ascii=False))
        sys.exit(1)
