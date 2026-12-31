#!/usr/bin/env python3
"""
Phase 38 Store-Escape & Telemetry Contract Suite.
Verifies:
1. Static E_ARENA_ESCAPE rejection for all 4 outer-store escape channels (:=, set, list_set, list_push)
   including indirect local binding inside with_arena and nested with_arena depth.
2. Safe same-arena stores (inside the same with_arena) are still ALLOWED.
3. ai_lsp.py symbols, slice, and early batch-upsert error paths emit elapsed_ms.
"""

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import compiler_v17 as comp

LSP = [sys.executable, os.path.join(HERE, 'ai_lsp.py')]
results = []


def check(name: str, cond: bool, detail: str = ""):
    results.append((name, cond, detail))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not cond else ""))


# 1. Negative store-escape tests
neg_escapes = [
    ("escape_assign_outer_bytes",
     """⟨fn :name f :params ⟦⟧ :ret i32 :effects mem :body ⦃
          ⟨let :name outer :type Bytes :val ⟨bytes_new :len 1⟩⟩
          ⟨with_arena :body ⦃
            ⟨let :name tmp :type Bytes :val ⟨bytes_new :len 4⟩⟩
            ⟨≔ :var outer :val tmp⟩
            0
          ⦄⟩
        ⦄⟩"""),
    ("escape_struct_set_field",
     """⟨struct :name Box :fields ⟦(buf Bytes)⟧⟩
        ⟨fn :name f :params ⟦(b Box)⟧ :ret i32 :effects mem :body ⦃
          ⟨with_arena :body ⦃
            ⟨set :val b :field buf :to ⟨bytes_new :len 8⟩⟩
            0
          ⦄⟩
        ⦄⟩"""),
    ("escape_list_set_outer",
     """⟨fn :name f :params ⟦(xs List<Bytes>)⟧ :ret i32 :effects mem :body ⦃
          ⟨with_arena :body ⦃
            ⟨let :name tmp :type Bytes :val ⟨bytes_new :len 4⟩⟩
            ⟨list_set :list xs :idx 0 :val tmp⟩
            0
          ⦄⟩
        ⦄⟩"""),
    ("escape_list_push_outer",
     """⟨fn :name f :params ⟦(xs List<ByteVec>)⟧ :ret i32 :effects mem :body ⦃
          ⟨with_arena :body ⦃
            ⟨list_push :list xs :val ⟨vec_new :cap 4⟩⟩
            0
          ⦄⟩
        ⦄⟩"""),
    ("escape_nested_arena_to_outer_arena",
     """⟨struct :name Holder :fields ⟦(b Bytes)⟧⟩
        ⟨fn :name f :params ⟦⟧ :ret i32 :effects mem :body ⦃
          ⟨with_arena :body ⦃
            ⟨let :name h :type Holder :val ⟨new :type Holder :fields ⟦:b ⟨bytes_new :len 1⟩⟧⟩⟩
            ⟨with_arena :body ⦃
              ⟨let :name inner :type Bytes :val ⟨bytes_new :len 4⟩⟩
              ⟨set :val h :field b :to inner⟩
              0
            ⦄⟩
          ⦄⟩
        ⦄⟩"""),
    ("escape_vec_to_bytes_push",
     """⟨fn :name f :params ⟦(xs List<Bytes>)⟧ :ret i32 :effects mem :body ⦃
          ⟨with_arena :body ⦃
            ⟨let :name v :type ByteVec :val ⟨vec_new :cap 4⟩⟩
            ⟨list_push :list xs :val ⟨vec_to_bytes :vec v⟩⟩
            0
          ⦄⟩
        ⦄⟩"""),
]

for name, code in neg_escapes:
    try:
        comp.check_and_compile(code, base_dir=HERE)
        check(f"neg:{name}", False, "expected E_ARENA_ESCAPE, but compiled OK")
    except comp.CompileError as e:
        ac = e.payload.get('error', {}).get('code')
        check(f"neg:{name}", ac == 'E_ARENA_ESCAPE', f"expected=E_ARENA_ESCAPE actual={ac} payload={e.payload}")

# 2. Positive same-arena tests (must NOT trigger false positive)
pos_safe = [
    ("safe_same_arena_struct_and_list",
     """⟨struct :name Box :fields ⟦(buf Bytes)⟧⟩
        ⟨fn :name f :params ⟦⟧ :ret i32 :effects mem :body ⦃
          ⟨with_arena :body ⦃
            ⟨let :name xs :type List<Bytes> :val ⟨list_new :elem Bytes :cap 4⟩⟩
            ⟨let :name b :type Box :val ⟨new :type Box :fields ⟦:buf ⟨bytes_new :len 2⟩⟧⟩⟩
            ⟨let :name tmp :type Bytes :val ⟨bytes_new :len 4⟩⟩
            ⟨set :val b :field buf :to tmp⟩
            ⟨list_push :list xs :val tmp⟩
            ⟨bytes_len :buf ⟨get :val b :field buf⟩⟩
          ⦄⟩
        ⦄⟩"""),
    ("safe_scalar_store_to_outer",
     """⟨struct :name Counter :fields ⟦(n i32)⟧⟩
        ⟨fn :name f :params ⟦(c Counter)⟧ :ret i32 :effects mem :body ⦃
          ⟨with_arena :body ⦃
            ⟨let :name tmp :type Bytes :val ⟨bytes_new :len 4⟩⟩
            ⟨set :val c :field n :to ⟨bytes_len :buf tmp⟩⟩
            ⟨get :val c :field n⟩
          ⦄⟩
        ⦄⟩"""),
]
for name, code in pos_safe:
    try:
        comp.check_and_compile(code, base_dir=HERE)
        check(f"pos:{name}", True)
    except comp.CompileError as e:
        check(f"pos:{name}", False, f"unexpected error: {e.payload}")

# 3. Telemetry consistency across symbols, slice, and early batch-upsert errors
with tempfile.TemporaryDirectory() as td:
    src_path = os.path.join(td, 't.ai')
    wasm_path = os.path.join(td, 't.wasm')
    with open(src_path, 'w', encoding='utf-8') as f:
        f.write("⟨fn :name foo :params ⟦⟧ :ret i32 :effects pure :body ⦃ 1 ⦄⟩\n")

    p = subprocess.run(LSP + ['symbols', src_path], capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("telemetry:symbols", p.returncode == 0 and 'elapsed_ms' in d, f"d={d}")

    p = subprocess.run(LSP + ['slice', src_path, 'foo'], capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("telemetry:slice_ok", p.returncode == 0 and 'elapsed_ms' in d, f"d={d}")

    p = subprocess.run(LSP + ['slice', src_path, 'missing'], capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("telemetry:slice_not_found", p.returncode == 1 and 'elapsed_ms' in d, f"d={d}")

    p = subprocess.run(LSP + ['batch-upsert', src_path, '-', wasm_path], input='{not json', capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("telemetry:batch_bad_json", p.returncode == 1 and 'elapsed_ms' in d, f"d={d}")

    p = subprocess.run(LSP + ['batch-upsert', src_path, '-', wasm_path], input='[{}]', capture_output=True, text=True)
    d = json.loads(p.stdout)
    check("telemetry:batch_missing_symbol", p.returncode == 1 and 'elapsed_ms' in d, f"d={d}")

passed = sum(1 for _, ok, _ in results if ok)
failed = len(results) - passed
print(f"\nPhase 38 Store-Escape & Telemetry Suite: {passed}/{len(results)} passed ({failed} failed)")
sys.exit(0 if failed == 0 else 1)
