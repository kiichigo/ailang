#!/usr/bin/env python3
"""
Phase 42 ai_lsp.py Test Suite:
1. Unified _scan_balanced_span handles escaped chars, comments, Unicode delimiters, and EOF safely.
2. Struct reference classification (constructed_by vs typed_by) on both slice and slice-many with exact parity.
"""

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ai_lsp

LSP = [sys.executable, os.path.join(HERE, 'ai_lsp.py')]
results = []


def check(name: str, cond: bool, detail: str = ""):
    results.append((name, cond, detail))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not cond else ""))


# 1. _scan_balanced_span unit tests
s1 = "⟨fn :name f :body ⦃ '⟩' b\"⦄\" ; comment ⦄\n  1 ⦄⟩ trailing"
end1 = ai_lsp._scan_balanced_span(s1, 0)
check("scan_balanced_span:nested_escapes_and_comments", s1[:end1] == s1[:-9], f"got={s1[:end1]!r}")

s2 = "⟨const :name x :val '\\"
end2 = ai_lsp._scan_balanced_span(s2, 0)
check("scan_balanced_span:eof_safe_on_malformed_escape", end2 == len(s2), f"end={end2} len={len(s2)}")

# 2. Struct constructed_by vs typed_by on slice & slice-many (and exact parity)
with tempfile.TemporaryDirectory() as td:
    src_path = os.path.join(td, 's.ai')
    with open(src_path, 'w', encoding='utf-8') as f:
        f.write(
            "⟨struct :name Box :fields ⟦(v i32)⟧⟩\n"
            "⟨fn :name make_box :params ⟦(x i32)⟧ :ret Box :effects alloc :body ⦃ ⟨new :type Box :fields ⟦:v x⟧⟩ ⦄⟩\n"
            "⟨fn :name read_box :params ⟦(b Box)⟧ :ret i32 :effects pure :body ⦃ ⟨get :val b :field v⟩ ⦄⟩\n"
            "⟨test :name t_box :body ⦃ ⟨call :fn read_box :args ⟦:b ⟨call :fn make_box :args ⟦:x 7⟧⟩⟧⟩ ⦄ :expect 7⟩\n"
        )
    ps = subprocess.run(LSP + ['slice', src_path, 'Box'], capture_output=True, text=True)
    pm = subprocess.run(LSP + ['slice-many', src_path, 'Box'], capture_output=True, text=True)
    ds = json.loads(ps.stdout)
    dm = json.loads(pm.stdout)
    sm_box = dm['slices'][0] if dm.get('slices') else {}
    check(
        "struct_refs:slice_constructed_vs_typed",
        ps.returncode == 0 and ds.get('constructed_by') == ['make_box'] and ds.get('typed_by') == ['read_box'],
        f"ds={ds}"
    )
    check(
        "struct_refs:slice_many_parity",
        pm.returncode == 0 and sm_box.get('constructed_by') == ds.get('constructed_by') and sm_box.get('typed_by') == ds.get('typed_by'),
        f"sm_box={sm_box} ds={ds}"
    )

# 3. Real-world check on stage0_mini_v41.ai (only compile_subset constructs CompilerState!)
ps2 = subprocess.run(LSP + ['slice', os.path.join(HERE, 'stage0_mini_v41.ai'), 'CompilerState'], capture_output=True, text=True)
ds2 = json.loads(ps2.stdout)
check(
    "struct_refs:stage0_mini_v41_CompilerState",
    ps2.returncode == 0 and ds2.get('constructed_by') == ['compile_subset', 'compile_multi_subset'] and len(ds2.get('typed_by', [])) > 10,
    f"constructed_by={ds2.get('constructed_by')} typed_len={len(ds2.get('typed_by', []))}"
)

passed = sum(1 for _, ok, _ in results if ok)
failed = len(results) - passed
print(f"\nPhase 42 Span Unification & Struct Refs Suite: {passed}/{len(results)} passed ({failed} failed)")
sys.exit(0 if failed == 0 else 1)
