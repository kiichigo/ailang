#!/usr/bin/env python3
"""
Phase 39 ai_lsp.py Hardening, Schema & Single-Pass Batch-Upsert Suite.
Verifies:
1. extract_top_level_spans decodes UTF-8 import paths cleanly.
2. Unrecognized top-level forms raise E_UNKNOWN_FORM instead of silently becoming 'test'.
3. Every error envelope from upsert and batch-upsert includes ok=False, committed=False, elapsed_ms (and op_index in batch-upsert).
4. slice-many returns multiple slices in one call and exits 1 with missing[] when any symbol is absent.
5. Single-pass batch-upsert handles 15+ ops on a large file (json_ext_v38.ai copy) with low non-compile overhead.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ai_lsp
import compiler_v17 as comp

LSP = [sys.executable, os.path.join(HERE, 'ai_lsp.py')]
results = []


def check(name: str, cond: bool, detail: str = ""):
    results.append((name, cond, detail))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not cond else ""))


# 1. UTF-8 import path decoding
spans = ai_lsp.extract_top_level_spans('⟨import :path b"日本語_lib.ai"⟩\n')
check("utf8_import_path", len(spans) == 1 and spans[0]["kind"] == "import" and spans[0]["name"] == "日本語_lib.ai", f"spans={spans}")

# 2. Unknown top-level form rejected with E_UNKNOWN_FORM
try:
    ai_lsp.extract_top_level_spans('⟨bogus :name x⟩\n')
    check("unknown_top_level_form", False, "expected E_UNKNOWN_FORM, got no error")
except comp.CompileError as e:
    code = e.payload.get("error", {}).get("code")
    check("unknown_top_level_form", code == "E_UNKNOWN_FORM", f"code={code} payload={e.payload}")

# 3. Uniform error envelopes on upsert & batch-upsert
with tempfile.TemporaryDirectory() as td:
    src_path = os.path.join(td, 't.ai')
    wasm_path = os.path.join(td, 't.wasm')
    with open(src_path, 'w', encoding='utf-8') as f:
        f.write("⟨fn :name a :params ⟦⟧ :ret i32 :effects pure :body ⦃ 1 ⦄⟩\n")

    # upsert snippet mismatch
    p = subprocess.run(LSP + ['upsert', src_path, 'wrong', '-', wasm_path],
                       input="⟨fn :name right :params ⟦⟧ :ret i32 :effects pure :body ⦃ 2 ⦄⟩",
                       capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("env:upsert_mismatch", p.returncode == 1 and d.get("ok") is False and d.get("committed") is False and "elapsed_ms" in d, f"d={d}")

    # upsert compile error in snippet
    p = subprocess.run(LSP + ['upsert', src_path, 'a', '-', wasm_path],
                       input="⟨bogus :name a⟩",
                       capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("env:upsert_unknown_form", p.returncode == 1 and d.get("ok") is False and d.get("committed") is False and "elapsed_ms" in d and d.get("error", {}).get("code") == "E_UNKNOWN_FORM", f"d={d}")

    # batch-upsert missing code/file/delete
    p = subprocess.run(LSP + ['batch-upsert', src_path, '-', wasm_path],
                       input=json.dumps([{"symbol": "a"}]),
                       capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("env:batch_missing_action", p.returncode == 1 and d.get("committed") is False and "elapsed_ms" in d and d.get("op_index") == 0, f"d={d}")

    # batch-upsert symbol mismatch
    p = subprocess.run(LSP + ['batch-upsert', src_path, '-', wasm_path],
                       input=json.dumps([{"symbol": "wrong", "code": "⟨fn :name right :params ⟦⟧ :ret i32 :effects pure :body ⦃ 2 ⦄⟩"}]),
                       capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("env:batch_symbol_mismatch", p.returncode == 1 and d.get("committed") is False and "elapsed_ms" in d and d.get("op_index") == 0, f"d={d}")

    # batch-upsert bad snippet
    p = subprocess.run(LSP + ['batch-upsert', src_path, '-', wasm_path],
                       input=json.dumps([{"symbol": "a", "code": "⟨bogus :name a⟩"}]),
                       capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("env:batch_bad_snippet", p.returncode == 1 and d.get("committed") is False and "elapsed_ms" in d and d.get("op_index") == 0, f"d={d}")

    # 4. slice-many contract (CLI bad args, ok, missing)
    p = subprocess.run(LSP + ['slice-many'], capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("slice_many:bad_args", p.returncode == 1 and d.get("error", {}).get("code") == "E_BAD_ARGS", f"d={d}")

    jcopy = os.path.join(td, 'j.ai')
    jwasm = os.path.join(td, 'j.wasm')
    shutil.copy2(os.path.join(HERE, 'json_ext_v38.ai'), jcopy)
    # copy imported stdlib next to jcopy so import resolution works
    for imp in ('std_bytes.ai', 'std_num.ai'):
        shutil.copy2(os.path.join(HERE, imp), os.path.join(td, imp))

    p = subprocess.run(LSP + ['slice-many', jcopy, 'json_tree_stats', 'json_dot_get_int'], capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("slice_many:ok", p.returncode == 0 and d.get("ok") is True and len(d.get("slices", [])) == 2 and d.get("missing") == [] and "elapsed_ms" in d, f"d={d}")

    p = subprocess.run(LSP + ['slice-many', jcopy, 'json_tree_stats', 'does_not_exist'], capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("slice_many:missing", p.returncode == 1 and d.get("ok") is False and d.get("missing") == ["does_not_exist"] and "elapsed_ms" in d, f"d={d}")

    # 5. Single-pass batch-upsert perf & correctness on large file (15 ops)
    ops = [
        {"symbol": f"p39_const_{i}", "kind": "const", "code": f"⟨const :name p39_const_{i} :type i32 :val {i}⟩"}
        for i in range(15)
    ]
    p = subprocess.run(LSP + ['batch-upsert', '--no-test', jcopy, '-', jwasm],
                       input=json.dumps(ops), capture_output=True, text=True)
    d = json.loads(p.stdout)
    overhead = d.get("elapsed_ms", 9999) - d.get("compile_ms", 0)
    check("batch_upsert_single_pass_perf", p.returncode == 0 and d.get("ok") is True and len(d.get("applied", [])) == 15 and overhead < 120.0,
          f"overhead_ms={overhead:.2f} d={d}")

passed = sum(1 for _, ok, _ in results if ok)
failed = len(results) - passed
print(f"\nPhase 39 Tooling & Schema Suite: {passed}/{len(results)} passed ({failed} failed)")
sys.exit(0 if failed == 0 else 1)
