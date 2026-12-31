#!/usr/bin/env python3
"""
Phase 40 ai_lsp.py Parity, CompileError Preservation & Usage Completeness Suite.
"""

import json
import os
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


# 1. CLI usage lists all supported subcommands
p = subprocess.run(LSP + ['__unknown__'], capture_output=True, text=True)
d = json.loads(p.stdout)
msg = d.get('error', {}).get('message', '')
expected_cmds = ['symbols', 'slice', 'slice-many', 'check', 'upsert', 'batch-upsert', 'patch', 'serialize', 'delete', 'test']
missing_cmds = [c for c in expected_cmds if c not in msg]
check("usage_completeness", p.returncode == 1 and not missing_cmds, f"missing={missing_cmds} msg={msg}")

# 2. slice vs slice-many schema parity (including callers)
with tempfile.TemporaryDirectory() as td:
    src_path = os.path.join(td, 't.ai')
    wasm_path = os.path.join(td, 't.wasm')
    with open(src_path, 'w', encoding='utf-8') as f:
        f.write(
            "⟨struct :name Pair :fields ⟦(a i32) (b i32)⟧⟩\n"
            "⟨fn :name mk :params ⟦(x i32)⟧ :ret Pair :effects alloc :body ⦃ ⟨new :type Pair :fields ⟦:a x :b 1⟧⟩ ⦄⟩\n"
            "⟨fn :name use_mk :params ⟦(x i32)⟧ :ret i32 :effects alloc :body ⦃ ⟨get :val ⟨call :fn mk :args ⟦:x x⟧⟩ :field a⟩ ⦄⟩\n"
            "⟨test :name t1 :body ⦃ ⟨call :fn use_mk :args ⟦:x 42⟧⟩ ⦄ :expect 42⟩\n"
        )

    ps = subprocess.run(LSP + ['slice', src_path, 'mk'], capture_output=True, text=True)
    pm = subprocess.run(LSP + ['slice-many', src_path, 'mk', 'Pair'], capture_output=True, text=True)
    ds = json.loads(ps.stdout)
    dm = json.loads(pm.stdout)
    s_mk = dm['slices'][0] if dm.get('slices') else {}
    parity_keys = ('target', 'kind', 'source', 'callee_signatures', 'struct_definitions', 'callers')
    check(
        "slice_many_parity_with_slice",
        ps.returncode == 0 and pm.returncode == 0 and all(s_mk.get(k) == ds.get(k) for k in parity_keys) and 'use_mk' in s_mk.get('callers', []),
        f"ds={ds} s_mk={s_mk}"
    )

    # 3. CompileError preservation in upsert, batch-upsert, and patch
    bad_form = "⟨bogus :name mk⟩"
    p_up = subprocess.run(LSP + ['upsert', src_path, 'mk', '-', wasm_path], input=bad_form, capture_output=True, text=True)
    d_up = json.loads(p_up.stdout)
    check(
        "preserve_compile_error:upsert",
        p_up.returncode == 1 and d_up.get('error', {}).get('code') == 'E_UNKNOWN_FORM' and 'line' in d_up.get('error', {}) and d_up.get('committed') is False and 'elapsed_ms' in d_up,
        f"d={d_up}"
    )

    p_bu = subprocess.run(LSP + ['batch-upsert', src_path, '-', wasm_path],
                          input=json.dumps([{"symbol": "mk", "code": bad_form}]),
                          capture_output=True, text=True)
    d_bu = json.loads(p_bu.stdout)
    check(
        "preserve_compile_error:batch_upsert",
        p_bu.returncode == 1 and d_bu.get('error', {}).get('code') == 'E_UNKNOWN_FORM' and 'line' in d_bu.get('error', {}) and d_bu.get('op_index') == 0 and d_bu.get('committed') is False and 'elapsed_ms' in d_bu,
        f"d={d_bu}"
    )

    bad_delim = "⟨+ 1 2⦄"
    p_pa = subprocess.run(LSP + ['patch', src_path, 'test[t1].:expect', '-', wasm_path], input=bad_delim, capture_output=True, text=True)
    d_pa = json.loads(p_pa.stdout)
    check(
        "preserve_compile_error:patch",
        p_pa.returncode == 1 and d_pa.get('error', {}).get('code') == 'E_SYNTAX' and 'open_line' in d_pa.get('error', {}) and d_pa.get('committed') is False and 'elapsed_ms' in d_pa,
        f"d={d_pa}"
    )

# 4. Safe char literal skip on malformed trailing escape
try:
    ai_lsp.extract_top_level_spans("⟨const :name c :type i32 :val '\\")
    check("safe_char_literal_eof", False, "expected CompileError")
except comp.CompileError:
    check("safe_char_literal_eof", True)

passed = sum(1 for _, ok, _ in results if ok)
failed = len(results) - passed
print(f"\nPhase 40 Parity & CompileError Suite: {passed}/{len(results)} passed ({failed} failed)")
sys.exit(0 if failed == 0 else 1)
