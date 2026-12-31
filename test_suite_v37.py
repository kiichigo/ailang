#!/usr/bin/env python3
"""
Phase 37 Proactive Bug-Class Test Suite for AI-Lang.
Covers:
1. ai_lsp.py cross-command CLI contract matrix (missing args, exit codes, JSON shape, telemetry)
2. ai_lsp.py (kind, name) matching & ambiguity detection in batch-upsert / delete
3. ai_lsp.py rollback-on-failure guarantees (test failure leaves source untouched)
4. Negative compiler tests (E_ARENA_ESCAPE across ref types, effects, type errors)
5. Runtime trap contract tests via Node.js (OOB, negative len, empty pop, div/rem zero)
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
    status = "PASS" if cond else "FAIL"
    msg = f"[{status}] {name}"
    if detail and not cond:
        msg += f" -- {detail}"
    print(msg)


def run_lsp(*args, stdin_text=None):
    return subprocess.run(
        LSP + list(args),
        input=stdin_text,
        capture_output=True,
        text=True,
    )


def run_wasm_expect_trap(wasm_bytes: bytes, fn_name: str):
    with tempfile.NamedTemporaryFile(suffix='.wasm', delete=False) as tf:
        tf.write(wasm_bytes)
        wpath = tf.name
    try:
        js = """
const fs = require('fs');
const [wpath, fn] = process.argv.slice(1);
WebAssembly.instantiate(fs.readFileSync(wpath)).then(({instance}) => {
  try {
    const v = instance.exports[fn]();
    console.log(JSON.stringify({trapped: false, value: v}));
  } catch (e) {
    console.log(JSON.stringify({trapped: true, message: e.message}));
  }
});
"""
        proc = subprocess.run(['node', '-e', js, wpath, fn_name], capture_output=True, text=True)
        if proc.returncode != 0:
            return False, f"node error: {proc.stderr}"
        data = json.loads(proc.stdout.strip())
        return data.get('trapped', False), json.dumps(data)
    finally:
        os.unlink(wpath)


# 1. Cross-command CLI contract matrix: missing args must exit 1 with JSON E_BAD_ARGS
for subcmd in ['symbols', 'slice', 'check', 'serialize', 'test', 'upsert', 'batch-upsert', 'patch', 'delete', 'nonexistent']:
    p = run_lsp(subcmd)
    try:
        data = json.loads(p.stdout.strip())
        ok = (p.returncode == 1 and data.get('ok') is False and data.get('error', {}).get('code') == 'E_BAD_ARGS')
        check(f"cli_bad_args:{subcmd}", ok, f"rc={p.returncode} out={p.stdout!r}")
    except Exception as e:
        check(f"cli_bad_args:{subcmd}", False, f"non-json rc={p.returncode} out={p.stdout!r} err={p.stderr!r} ({e})")

# 2. ai_lsp.py test failure exit code & rollback contracts
with tempfile.TemporaryDirectory() as td:
    src_path = os.path.join(td, 't.ai')
    wasm_path = os.path.join(td, 't.wasm')
    orig_src = (
        "⟨fn :name add1 :params ⟦(x i32)⟧ :ret i32 :effects pure :body ⦃ ⟨+ x 1⟩ ⦄⟩\n\n"
        "⟨test :name t1 :body ⦃ ⟨call :fn add1 :args ⟦:x 41⟧⟩ ⦄ :expect 42⟩\n"
    )
    with open(src_path, 'w', encoding='utf-8') as f:
        f.write(orig_src)

    # Passing test -> rc=0, telemetry present
    p = run_lsp('test', src_path, wasm_path)
    d = json.loads(p.stdout)
    check("lsp_test_pass_contract",
          p.returncode == 0 and d.get('ok') is True and all(k in d for k in ('compile_ms', 'test_ms', 'elapsed_ms')),
          f"rc={p.returncode} d={d}")

    # Failing test -> rc=1, ok=False, actual/expected present
    fail_src = orig_src.replace(':expect 42', ':expect 99')
    fail_path = os.path.join(td, 'fail.ai')
    with open(fail_path, 'w', encoding='utf-8') as f:
        f.write(fail_src)
    p = run_lsp('test', fail_path, wasm_path)
    d = json.loads(p.stdout)
    tr = d.get('tests', {}).get('results', [{}])[0]
    check("lsp_test_fail_exit1",
          p.returncode == 1 and d.get('ok') is False and tr.get('actual') == 42 and tr.get('expected') == 99,
          f"rc={p.returncode} d={d}")

    # upsert failing test -> rc=1, committed=False, source unchanged, telemetry present
    bad_snip = "⟨fn :name add1 :params ⟦(x i32)⟧ :ret i32 :effects pure :body ⦃ ⟨+ x 2⟩ ⦄⟩"
    p = run_lsp('upsert', src_path, 'add1', '-', wasm_path, stdin_text=bad_snip)
    d = json.loads(p.stdout)
    after = open(src_path, 'r', encoding='utf-8').read()
    check("lsp_upsert_rollback_and_telemetry",
          p.returncode == 1 and d.get('committed') is False and after == orig_src and all(k in d for k in ('compile_ms', 'test_ms', 'elapsed_ms')),
          f"rc={p.returncode} d={d}")

    # upsert passing -> rc=0, telemetry present
    ok_snip = "⟨fn :name add1 :params ⟦(x i32)⟧ :ret i32 :effects pure :body ⦃ ⟨+ x 1⟩ ⦄⟩"
    p = run_lsp('upsert', src_path, 'add1', '-', wasm_path, stdin_text=ok_snip)
    d = json.loads(p.stdout)
    check("lsp_upsert_pass_telemetry",
          p.returncode == 0 and d.get('ok') is True and all(k in d for k in ('compile_ms', 'test_ms', 'elapsed_ms')),
          f"rc={p.returncode} d={d}")

    # batch-upsert (kind, name) collision safety: const 'dup' and test 'dup' coexist
    manifest = json.dumps([
        {"symbol": "dup", "kind": "const", "code": "⟨const :name dup :type i32 :val 7⟩"},
        {"symbol": "dup", "kind": "test", "code": "⟨test :name dup :body ⦃ dup ⦄ :expect 7⟩"},
    ])
    p = run_lsp('batch-upsert', src_path, '-', wasm_path, stdin_text=manifest)
    d = json.loads(p.stdout)
    check("lsp_batch_upsert_kind_name_coexist",
          p.returncode == 0 and d.get('ok') is True and all(k in d for k in ('compile_ms', 'test_ms', 'elapsed_ms')),
          f"rc={p.returncode} d={d}")

    # Updating only test 'dup' must NOT overwrite const 'dup'
    manifest2 = json.dumps([
        {"symbol": "dup", "kind": "test", "code": "⟨test :name dup :body ⦃ ⟨+ dup 1⟩ ⦄ :expect 8⟩"},
    ])
    p = run_lsp('batch-upsert', src_path, '-', wasm_path, stdin_text=manifest2)
    d = json.loads(p.stdout)
    check("lsp_batch_upsert_kind_targeted_update",
          p.returncode == 0 and d.get('ok') is True and d['applied'][0]['kind'] == 'test' and d['applied'][0]['action'] == 'updated',
          f"rc={p.returncode} d={d}")

    # delete ambiguous symbol 'dup' without kind -> E_AMBIGUOUS_SYMBOL
    p = run_lsp('delete', src_path, 'dup', wasm_path)
    d = json.loads(p.stdout)
    check("lsp_delete_ambiguous_rejected",
          p.returncode == 1 and d.get('error', {}).get('code') == 'E_AMBIGUOUS_SYMBOL',
          f"rc={p.returncode} d={d}")

    # batch-upsert delete ambiguous symbol 'dup' without kind -> E_AMBIGUOUS_SYMBOL
    p = run_lsp('batch-upsert', src_path, '-', wasm_path, stdin_text=json.dumps([{"symbol": "dup", "delete": True}]))
    d = json.loads(p.stdout)
    check("lsp_batch_delete_ambiguous_rejected",
          p.returncode == 1 and d.get('error', {}).get('code') == 'E_AMBIGUOUS_SYMBOL',
          f"rc={p.returncode} d={d}")

    # batch-upsert delete with explicit kind succeeds
    p = run_lsp('batch-upsert', src_path, '-', wasm_path, stdin_text=json.dumps([
        {"symbol": "dup", "kind": "test", "delete": True},
        {"symbol": "dup", "kind": "const", "delete": True},
    ]))
    d = json.loads(p.stdout)
    check("lsp_batch_delete_with_kind_ok", p.returncode == 0 and d.get('ok') is True, f"rc={p.returncode} d={d}")

# 3. Negative compiler tests
neg_cases = [
    ("arena_escape_return_bytes",
     "⟨fn :name f :params ⟦⟧ :ret Bytes :effects alloc :body ⦃ ⟨with_arena :body ⦃ ⟨return :val ⟨bytes_new :len 4⟩⟩ ⦄⟩ ⟨bytes_new :len 1⟩ ⦄⟩",
     "E_ARENA_ESCAPE"),
    ("arena_escape_return_vec",
     "⟨fn :name f :params ⟦⟧ :ret ByteVec :effects alloc :body ⦃ ⟨with_arena :body ⦃ ⟨return :val ⟨vec_new :cap 4⟩⟩ ⦄⟩ ⟨vec_new :cap 4⟩ ⦄⟩",
     "E_ARENA_ESCAPE"),
    ("arena_escape_return_list",
     "⟨fn :name f :params ⟦⟧ :ret List<i32> :effects alloc :body ⦃ ⟨with_arena :body ⦃ ⟨return :val ⟨list_new :elem i32 :cap 4⟩⟩ ⦄⟩ ⟨list_new :elem i32 :cap 4⟩ ⦄⟩",
     "E_ARENA_ESCAPE"),
    ("arena_escape_return_struct",
     "⟨struct :name S :fields ⟦(x i32)⟧⟩ ⟨fn :name f :params ⟦⟧ :ret S :effects alloc :body ⦃ ⟨with_arena :body ⦃ ⟨return :val ⟨new :type S :fields ⟦:x 1⟧⟩⟩ ⦄⟩ ⟨new :type S :fields ⟦:x 0⟧⟩ ⦄⟩",
     "E_ARENA_ESCAPE"),
    ("arena_body_returns_ref",
     "⟨fn :name f :params ⟦⟧ :ret Bytes :effects alloc :body ⦃ ⟨with_arena :body ⦃ ⟨bytes_new :len 4⟩ ⦄⟩ ⦄⟩",
     "E_ARENA_ESCAPE"),
    ("effect_pure_calls_alloc",
     "⟨fn :name f :params ⟦⟧ :ret Bytes :effects pure :body ⦃ ⟨bytes_new :len 4⟩ ⦄⟩",
     "E_EFFECT_VIOLATION"),
    ("effect_alloc_calls_mem",
     "⟨fn :name f :params ⟦(b Bytes)⟧ :ret Unit :effects alloc :body ⦃ ⟨bytes_set :buf b :idx 0 :val 1⟩ ⦄⟩",
     "E_EFFECT_VIOLATION"),
    ("not_rejects_i32",
     "⟨fn :name f :params ⟦(x i32)⟧ :ret bool :effects pure :body ⦃ ⟨¬ x⟩ ⦄⟩",
     "E_TYPE_MISMATCH"),
]
for name, code, expected_code in neg_cases:
    try:
        comp.check_and_compile(code, base_dir=HERE)
        check(f"neg:{name}", False, f"expected {expected_code}, but compiled OK")
    except comp.CompileError as e:
        actual_code = e.payload.get('error', {}).get('code')
        check(f"neg:{name}", actual_code == expected_code, f"expected={expected_code} actual={actual_code} payload={e.payload}")

# 4. Runtime trap contract tests (Node.js)
trap_src = """
⟨fn :name trap_bytes_neg :params ⟦⟧ :ret i32 :effects alloc :body ⦃ ⟨bytes_len :buf ⟨bytes_new :len -1⟩⟩ ⦄⟩
⟨fn :name trap_bytes_get_neg :params ⟦⟧ :ret i32 :effects alloc :body ⦃ ⟨bytes_get :buf ⟨bytes_new :len 4⟩ :idx -1⟩ ⦄⟩
⟨fn :name trap_bytes_get_oob :params ⟦⟧ :ret i32 :effects alloc :body ⦃ ⟨bytes_get :buf ⟨bytes_new :len 4⟩ :idx 4⟩ ⦄⟩
⟨fn :name trap_bytes_set_oob :params ⟦⟧ :ret i32 :effects mem :body ⦃ ⟨bytes_set :buf ⟨bytes_new :len 4⟩ :idx 4 :val 1⟩ 0 ⦄⟩
⟨fn :name trap_vec_get_oob :params ⟦⟧ :ret i32 :effects alloc :body ⦃ ⟨vec_get :vec ⟨vec_new :cap 4⟩ :idx 0⟩ ⦄⟩
⟨fn :name trap_list_get_oob :params ⟦⟧ :ret i32 :effects alloc :body ⦃ ⟨list_get :list ⟨list_new :elem i32 :cap 4⟩ :idx 0⟩ ⦄⟩
⟨fn :name trap_list_set_oob :params ⟦⟧ :ret i32 :effects mem :body ⦃ ⟨list_set :list ⟨list_new :elem i32 :cap 4⟩ :idx 0 :val 1⟩ 0 ⦄⟩
⟨fn :name trap_list_pop_empty :params ⟦⟧ :ret i32 :effects mem :body ⦃ ⟨list_pop :list ⟨list_new :elem i32 :cap 4⟩⟩ ⦄⟩
⟨fn :name trap_div_zero :params ⟦⟧ :ret i32 :effects pure :body ⦃ ⟨/ 10 0⟩ ⦄⟩
⟨fn :name trap_rem_zero :params ⟦⟧ :ret i32 :effects pure :body ⦃ ⟨% 10 0⟩ ⦄⟩
"""
trap_wasm, _ = comp.check_and_compile(trap_src, base_dir=HERE)
for fn in [
    'trap_bytes_neg', 'trap_bytes_get_neg', 'trap_bytes_get_oob', 'trap_bytes_set_oob',
    'trap_vec_get_oob', 'trap_list_get_oob', 'trap_list_set_oob', 'trap_list_pop_empty',
    'trap_div_zero', 'trap_rem_zero',
]:
    trapped, detail = run_wasm_expect_trap(trap_wasm, fn)
    check(f"trap:{fn}", trapped, detail)

# Summary
passed = sum(1 for _, ok, _ in results if ok)
failed = len(results) - passed
print(f"\nPhase 37 Contract Suite: {passed}/{len(results)} passed ({failed} failed)")
sys.exit(0 if failed == 0 else 1)
