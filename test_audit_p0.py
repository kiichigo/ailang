#!/usr/bin/env python3
"""P0 Adversarial Audit Suite (Phase 43).

Reproduces every P0/P1 defect identified in external audit AND probes sibling
paths (similar allocators, control-flow branches, LSP commands, evaluation order,
and WASM validation). Each check passes ONLY when the language/tooling behaves
SAFELY (rejects unsafe code, preserves rollback, emits unique ast_path, emits
structured JSON errors, and generates valid WASM).

Run with:
    python3 test_audit_p0.py
Exit code is 0 if all checks pass, 1 if any safety/contract defect is active.
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import compiler_v17 as comp  # noqa: E402

LSP = os.path.join(HERE, 'ai_lsp.py')


def run_wasm_validate_and_exec(wasm_bytes, call_expr=None):
    with tempfile.NamedTemporaryFile(suffix='.wasm', delete=False) as tf:
        tf.write(wasm_bytes)
        wp = tf.name
    try:
        js = (
            "const fs=require('fs');"
            f"const b=fs.readFileSync({json.dumps(wp)});"
            "const valid=WebAssembly.validate(b);"
            "if(!valid){console.log(JSON.stringify({valid:false}));process.exit(0);}"
            "WebAssembly.instantiate(b).then(m=>{"
            + (f"const r={call_expr};console.log(JSON.stringify({{valid:true,result:r}}));"
               if call_expr else "console.log(JSON.stringify({valid:true}));")
            + "}).catch(e=>console.log(JSON.stringify({valid:true,inst_error:String(e)})));"
        )
        p = subprocess.run(['node', '-e', js], capture_output=True, text=True, timeout=5)
        if p.returncode != 0:
            return {'valid': False, 'node_err': p.stderr.strip()}
        return json.loads(p.stdout.strip())
    finally:
        if os.path.exists(wp):
            os.remove(wp)


def try_compile(src):
    try:
        wasm, tests = comp.check_and_compile(src, base_dir=HERE)
        return True, wasm, tests, None
    except comp.CompileError as e:
        return False, None, None, e.payload
    except Exception as e:
        return False, None, None, {'python_exception': repr(e)}


def run_lsp(*args, stdin_text=None, timeout=5):
    try:
        p = subprocess.run(
            [sys.executable, LSP, *args],
            input=stdin_text,
            text=True,
            capture_output=True,
            cwd=HERE,
            timeout=timeout,
        )
        raw = p.stdout.strip()
        try:
            data = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            data = None
        return p.returncode, data, raw, p.stderr.strip(), False
    except subprocess.TimeoutExpired:
        return -1, None, '', 'TIMEOUT', True


def main():
    results = []

    def record(group, name, safe, detail):
        results.append((group, name, safe, detail))
        tag = 'PASS' if safe else 'BUG '
        print(f"[{tag}] {group} :: {name} -- {detail}")

    # =========================================================================
    # 1. Arena Lifetime Safety (with_arena)
    # =========================================================================
    # 1a. Repro: escape via helper fn call returning heap ref stored in outer var
    src_arena_call = """
⟨struct :name Box :fields ⟦(v i32)⟧⟩
⟨fn :name make_box :params ⟦(x i32)⟧ :ret Box :effects alloc :body ⟨new :type Box :fields ⟦:v x⟧⟩⟩
⟨fn :name bad_arena :params ⟦⟧ :ret i32 :effects mem :body ⦃
  ⟨let :name b :type Box :val ⟨new :type Box :fields ⟦:v 1⟧⟩⟩
  ⟨with_arena :body ⦃
    ⟨≔ :var b :val ⟨call :fn make_box :args ⟦:x 42⟧⟩⟩
    0
  ⦄⟩
  ⟨let :name c :type Box :val ⟨new :type Box :fields ⟦:v 99⟧⟩⟩
  ⟨get :val b :field v⟩
⦄⟩
"""
    ok, wasm, _, err = try_compile(src_arena_call)
    if not ok:
        record('arena', 'escape_via_fn_return', True, f"rejected statically: {err.get('error', {}).get('code')}")
    else:
        res = run_wasm_validate_and_exec(wasm, "m.instance.exports.bad_arena()")
        val = res.get('result')
        record('arena', 'escape_via_fn_return', val == 42, f"expected 42 (or static reject), got {res}")

    # 1b. Repro: outer ByteVec grown inside with_arena -> backing buffer freed & overwritten
    src_arena_vec = """
⟨fn :name bad_vec :params ⟦⟧ :ret i32 :effects mem :body ⦃
  ⟨let :name v :type ByteVec :val ⟨vec_new :cap 8⟩⟩
  ⟨with_arena :body ⦃
    ⟨let :name i :type i32 :val 0⟩
    ⟨while :cond ⟨< i 16⟩ :body ⦃
      ⟨vec_push :vec v :val 65⟩
      ⟨≔ :var i :val ⟨+ i 1⟩⟩
    ⦄⟩
    0
  ⦄⟩
  ⟨let :name trash :type Bytes :val ⟨bytes_new :len 32⟩⟩
  ⟨bytes_set :buf trash :idx 0 :val 90⟩
  ⟨vec_get :vec v :idx 0⟩
⦄⟩
"""
    ok, wasm, _, err = try_compile(src_arena_vec)
    if not ok:
        record('arena', 'outer_bytevec_grow_in_arena', True, f"rejected statically: {err.get('error', {}).get('code')}")
    else:
        res = run_wasm_validate_and_exec(wasm, "m.instance.exports.bad_vec()")
        val = res.get('result')
        record('arena', 'outer_bytevec_grow_in_arena', val == 65, f"expected 65 (or static reject), got {res}")

    # 1c. Sibling: outer List<i32> grown inside with_arena
    src_arena_list = """
⟨fn :name bad_list :params ⟦⟧ :ret i32 :effects mem :body ⦃
  ⟨let :name l :type List<i32> :val ⟨list_new :elem i32 :cap 8⟩⟩
  ⟨with_arena :body ⦃
    ⟨let :name i :type i32 :val 0⟩
    ⟨while :cond ⟨< i 16⟩ :body ⦃
      ⟨list_push :list l :val 77⟩
      ⟨≔ :var i :val ⟨+ i 1⟩⟩
    ⦄⟩
    0
  ⦄⟩
  ⟨let :name trash :type List<i32> :val ⟨list_new :elem i32 :cap 16⟩⟩
  ⟨list_set :list trash :idx 0 :val 123⟩
  ⟨list_get :list l :idx 0⟩
⦄⟩
"""
    ok, wasm, _, err = try_compile(src_arena_list)
    if not ok:
        record('arena', 'outer_list_grow_in_arena', True, f"rejected statically: {err.get('error', {}).get('code')}")
    else:
        res = run_wasm_validate_and_exec(wasm, "m.instance.exports.bad_list()")
        val = res.get('result')
        record('arena', 'outer_list_grow_in_arena', val == 77, f"expected 77 (or static reject), got {res}")

    # =========================================================================
    # 2. Allocation Size Integer Overflow
    # =========================================================================
    # 2a. Repro: list_new :cap 1073741824 (0x40000000 * 4 == 0 mod 2^32)
    src_list_ovf = """
⟨struct :name Box :fields ⟦(v i32)⟧⟩
⟨fn :name ovf :params ⟦⟧ :ret i32 :effects mem :body ⦃
  ⟨let :name l :type List<i32> :val ⟨list_new :elem i32 :cap 1073741824⟩⟩
  ⟨let :name b :type Box :val ⟨new :type Box :fields ⟦:v 42⟧⟩⟩
  ⟨list_push :list l :val 99⟩
  ⟨get :val b :field v⟩
⦄⟩
"""
    ok, wasm, _, err = try_compile(src_list_ovf)
    if not ok:
        record('alloc_ovf', 'list_new_cap_1073741824', True, f"rejected statically: {err.get('error', {}).get('code')}")
    else:
        res = run_wasm_validate_and_exec(wasm, "m.instance.exports.ovf()")
        safe = ('inst_error' in res) or (res.get('result') == 42)
        record('alloc_ovf', 'list_new_cap_1073741824', safe, f"expected trap/reject or 42, got {res}")

    # 2b. Sibling: bytes_new :len 0x7ffffffc (len + 4 overflows signed i32)
    src_bytes_ovf = """
⟨fn :name b_ovf :params ⟦⟧ :ret i32 :effects alloc :body ⦃
  ⟨let :name b :type Bytes :val ⟨bytes_new :len 2147483644⟩⟩
  ⟨bytes_len :buf b⟩
⦄⟩
"""
    ok, wasm, _, err = try_compile(src_bytes_ovf)
    if not ok:
        record('alloc_ovf', 'bytes_new_header_overflow', True, f"rejected statically: {err.get('error', {}).get('code')}")
    else:
        res = run_wasm_validate_and_exec(wasm, "m.instance.exports.b_ovf()")
        safe = 'inst_error' in res
        record('alloc_ovf', 'bytes_new_header_overflow', safe, f"expected trap/reject, got {res}")

    # 2c. Sibling: list_new :cap -100 (negative cap clamped or trapped?)
    src_list_neg = """
⟨fn :name l_neg :params ⟦⟧ :ret i32 :effects alloc :body ⦃
  ⟨let :name l :type List<i32> :val ⟨list_new :elem i32 :cap -100⟩⟩
  ⟨list_len :list l⟩
⦄⟩
"""
    ok, wasm, _, err = try_compile(src_list_neg)
    if ok:
        res = run_wasm_validate_and_exec(wasm, "m.instance.exports.l_neg()")
        record('alloc_ovf', 'list_new_negative_cap_documented', res.get('result') == 0, f"got {res} (note: clamped to 8 per SPEC)")

    # =========================================================================
    # 3. Byte-String Literal Immutability & pure Effect Soundness
    # =========================================================================
    # 3a. Repro: mutating b"A" affects unrelated :effects pure function
    src_lit_mut = """
⟨fn :name rd :params ⟦⟧ :ret i32 :effects pure :body ⟨bytes_get :buf b"A" :idx 0⟩⟩
⟨fn :name wr :params ⟦⟧ :ret Unit :effects mem :body ⟨bytes_set :buf b"A" :idx 0 :val 90⟩⟩
⟨fn :name run_it :params ⟦⟧ :ret i32 :effects mem :body ⦃
  ⟨call :fn wr :args ⟦⟧⟩
  ⟨call :fn rd :args ⟦⟧⟩
⦄⟩
"""
    ok, wasm, _, err = try_compile(src_lit_mut)
    if not ok:
        record('immut', 'bytes_set_on_literal', True, f"rejected statically: {err.get('error', {}).get('code')}")
    else:
        res = run_wasm_validate_and_exec(wasm, "m.instance.exports.run_it()")
        val = res.get('result')
        record('immut', 'bytes_set_on_literal', val == 65, f"expected 65 (or static reject), got {res}")

    # 3b. Sibling: pure function observes mutated external Bytes (read-only vs referentially pure)
    src_pure_obs = """
⟨fn :name peek :params ⟦(b Bytes)⟧ :ret i32 :effects pure :body ⟨bytes_get :buf b :idx 0⟩⟩
⟨fn :name test_obs :params ⟦⟧ :ret i32 :effects mem :body ⦃
  ⟨let :name b :type Bytes :val ⟨bytes_new :len 1⟩⟩
  ⟨bytes_set :buf b :idx 0 :val 10⟩
  ⟨let :name x1 :type i32 :val ⟨call :fn peek :args ⟦:b b⟧⟩⟩
  ⟨bytes_set :buf b :idx 0 :val 20⟩
  ⟨let :name x2 :type i32 :val ⟨call :fn peek :args ⟦:b b⟧⟩⟩
  ⟨- x2 x1⟩
⦄⟩
"""
    ok, wasm, _, err = try_compile(src_pure_obs)
    if ok:
        res = run_wasm_validate_and_exec(wasm, "m.instance.exports.test_obs()")
        # By design SPEC allows reading mutable memory in :effects pure, so flag clearly as design probe
        record('purity_probe', 'pure_reads_mutable_memory', res.get('result') == 0, f"delta={res.get('result')} (non-zero => pure is read-only, not referentially transparent)")

    # =========================================================================
    # 4. ai_lsp.py Transaction Rollback Atomicity (all 4 mutating commands)
    # =========================================================================
    with tempfile.TemporaryDirectory() as td:
        for cmd_name in ('upsert', 'batch-upsert', 'patch', 'delete'):
            ai_p = os.path.join(td, f'{cmd_name}.ai')
            wp = os.path.join(td, f'{cmd_name}.wasm')
            with open(ai_p, 'w', encoding='utf-8') as f:
                f.write(
                    '⟨fn :name target :params ⟦⟧ :ret i32 :effects pure :body 1⟩\n'
                    '⟨test :name t_target :body ⟨call :fn target :args ⟦⟧⟩ :expect 1⟩\n'
                )
            rc, d, _, _, _ = run_lsp('test', ai_p, wp)
            orig_wasm = open(wp, 'rb').read() if os.path.exists(wp) else b''
            if cmd_name == 'upsert':
                rc, d, _, _, _ = run_lsp('upsert', ai_p, 'target', '-', wp,
                    stdin_text='⟨fn :name target :params ⟦⟧ :ret i32 :effects pure :body 2⟩')
            elif cmd_name == 'batch-upsert':
                rc, d, _, _, _ = run_lsp('batch-upsert', ai_p, '-', wp,
                    stdin_text=json.dumps([{"symbol": "target", "kind": "fn", "code": "⟨fn :name target :params ⟦⟧ :ret i32 :effects pure :body 2⟩"}]))
            elif cmd_name == 'patch':
                rc, d, _, _, _ = run_lsp('patch', ai_p, 'fn[target].:body', '-', wp,
                    stdin_text='2')
            elif cmd_name == 'delete':
                rc, d, _, _, _ = run_lsp('delete', ai_p, 'target', wp)
            after_wasm = open(wp, 'rb').read() if os.path.exists(wp) else b''
            wasm_unchanged = (orig_wasm == after_wasm)
            committed = d.get('committed') if isinstance(d, dict) else None
            record('tx_rollback', f'{cmd_name}_preserves_wasm_on_fail',
                   rc == 1 and committed is False and wasm_unchanged,
                   f"committed={committed}, wasm_unchanged={wasm_unchanged}, orig={len(orig_wasm)}B, after={len(after_wasm)}B")

    # =========================================================================
    # 5. WASM Validity Enforcement (export collisions)
    # =========================================================================
    for label, src in [
        ('export_collision_memory', '⟨fn :name memory :params ⟦⟧ :ret i32 :effects pure :body 1⟩'),
        ('duplicate_test_names', '⟨test :name dup :body 1 :expect 1⟩\n⟨test :name dup :body 2 :expect 2⟩'),
        ('fn_and_test_same_name', '⟨fn :name same :params ⟦⟧ :ret i32 :effects pure :body 1⟩\n⟨test :name same :body 1 :expect 1⟩'),
        ('duplicate_fn_names', '⟨fn :name dupf :params ⟦⟧ :ret i32 :effects pure :body 1⟩\n⟨fn :name dupf :params ⟦⟧ :ret i32 :effects pure :body 2⟩'),
    ]:
        ok, wasm, _, err = try_compile(src)
        if not ok:
            record('wasm_valid', label, True, f"rejected statically: {err.get('error', {}).get('code')}")
        else:
            res = run_wasm_validate_and_exec(wasm)
            record('wasm_valid', label, bool(res.get('valid')), f"compiled {len(wasm)}B, validate={res}")

    # =========================================================================
    # 6. AST Path Uniqueness
    # =========================================================================
    _, _, _, err_then = try_compile('⟨fn :name f :params ⟦⟧ :ret i32 :effects pure :body ⟨if :cond true :then ⟨+ true 1⟩ :else 0⟩⟩')
    _, _, _, err_else = try_compile('⟨fn :name f :params ⟦⟧ :ret i32 :effects pure :body ⟨if :cond true :then 0 :else ⟨+ true 1⟩⟩⟩')
    p_then = (err_then or {}).get('error', {}).get('ast_path')
    p_else = (err_else or {}).get('error', {}).get('ast_path')
    record('ast_path', 'if_then_vs_else_unique', bool(p_then and p_else and p_then != p_else),
           f"then={p_then!r}, else={p_else!r}")

    _, _, _, err_c1 = try_compile('⟨fn :name f :params ⟦⟧ :ret i32 :effects pure :body ⟨cond :cases ⟦(true ⟨+ true 1⟩) (false 0)⟧ :else 0⟩⟩')
    _, _, _, err_c2 = try_compile('⟨fn :name f :params ⟦⟧ :ret i32 :effects pure :body ⟨cond :cases ⟦(true 0) (false ⟨+ true 1⟩)⟧ :else 0⟩⟩')
    pc1 = (err_c1 or {}).get('error', {}).get('ast_path')
    pc2 = (err_c2 or {}).get('error', {}).get('ast_path')
    record('ast_path', 'cond_case0_vs_case1_unique', bool(pc1 and pc2 and pc1 != pc2),
           f"case0={pc1!r}, case1={pc2!r}")

    # =========================================================================
    # 7. Argument Evaluation Order (SPEC: strictly left-to-right)
    # =========================================================================
    src_eval_order = """
⟨struct :name Ctr :fields ⟦(n i32)⟧⟩
⟨fn :name bump :params ⟦(c Ctr) (d i32)⟧ :ret i32 :effects mem :body ⦃
  ⟨let :name v :type i32 :val ⟨+ ⟨* ⟨get :val c :field n⟩ 10⟩ d⟩⟩
  ⟨set :val c :field n :to v⟩
  v
⦄⟩
⟨fn :name pair_sub :params ⟦(a i32) (b i32)⟧ :ret i32 :effects pure :body ⟨- a b⟩⟩
⟨fn :name check_order :params ⟦⟧ :ret i32 :effects mem :body ⦃
  ⟨let :name c :type Ctr :val ⟨new :type Ctr :fields ⟦:n 0⟧⟩⟩
  ⟨call :fn pair_sub :args ⟦:b ⟨call :fn bump :args ⟦:c c :d 2⟧⟩ :a ⟨call :fn bump :args ⟦:c c :d 1⟧⟩⟧⟩
⦄⟩
"""
    ok, wasm, _, err = try_compile(src_eval_order)
    if ok:
        # Source order (left-to-right): :b runs first (n=2), :a runs second (n=21), returns a - b = 21 - 2 = 19
        # Decl order (:a then :b): :a runs first (n=1), :b runs second (n=12), returns a - b = 1 - 12 = -11
        res = run_wasm_validate_and_exec(wasm, "m.instance.exports.check_order()")
        record('eval_order', 'labeled_call_source_left_to_right', res.get('result') == 19,
               f"expected 19 (source L->R), got {res.get('result')} (-11 means declaration order)")

    # =========================================================================
    # 8. ai_lsp.py Missing File Structured Error Sweep
    # =========================================================================
    with tempfile.TemporaryDirectory() as td:
        missing = os.path.join(td, 'does_not_exist.ai')
        wp = os.path.join(td, 'out.wasm')
        for cmd_name, args in [
            ('symbols', ['symbols', missing]),
            ('slice', ['slice', missing, 'foo']),
            ('slice-many', ['slice-many', missing, 'foo']),
            ('check', ['check', missing]),
            ('test', ['test', missing, wp]),
            ('delete', ['delete', missing, 'foo', wp]),
            ('serialize', ['serialize', missing]),
            ('patch', ['patch', '--no-test', missing, 'fn[foo].:body', '-', wp]),
            ('batch-upsert', ['batch-upsert', '--no-test', missing, '-', wp]),
        ]:
            stdin_t = json.dumps([{"symbol": "a", "kind": "fn", "code": "⟨fn :name a :params ⟦⟧ :ret i32 :effects pure :body 1⟩"}]) if cmd_name == 'batch-upsert' else ('1' if cmd_name == 'patch' else None)
            rc, d, raw, err, timed_out = run_lsp(*args, stdin_text=stdin_t)
            is_struct_json = isinstance(d, dict) and d.get('ok') is False and isinstance(d.get('error'), dict)
            has_tb = 'Traceback' in err
            record('lsp_missing_file', cmd_name, is_struct_json and not has_tb,
                   f"rc={rc}, json_ok={is_struct_json}, traceback={has_tb}, code={d.get('error',{}).get('code') if is_struct_json else None}")

    # =========================================================================
    # 9. Test Execution Timeout Probe (infinite loop)
    # =========================================================================
    with tempfile.TemporaryDirectory() as td:
        inf_ai = os.path.join(td, 'inf.ai')
        inf_w = os.path.join(td, 'inf.wasm')
        with open(inf_ai, 'w', encoding='utf-8') as f:
            f.write('⟨test :name inf :body ⦃ ⟨loop :body ⦃ ⟨continue⟩ ⦄⟩ 0 ⦄ :expect 0⟩\n')
        rc, d, _, err, timed_out = run_lsp('test', inf_ai, inf_w, timeout=2)
        record('lsp_timeout', 'infinite_loop_test_terminates', not timed_out,
               f"timed_out={timed_out}, rc={rc}, code={d.get('error',{}).get('code') if isinstance(d, dict) else err}")

    # =========================================================================
    # 10. Content-Addressed WASM Cache Metadata Probe (.wasm.meta)
    # =========================================================================
    with tempfile.TemporaryDirectory() as td:
        dep_ai = os.path.join(td, 'dep.ai')
        main_ai = os.path.join(td, 'main.ai')
        out_w = os.path.join(td, 'out.wasm')
        meta_p = out_w + '.meta'
        with open(dep_ai, 'w', encoding='utf-8') as f:
            f.write('⟨const :name K :type i32 :val 1⟩\n')
        with open(main_ai, 'w', encoding='utf-8') as f:
            f.write(
                '⟨import :path b"dep.ai"⟩\n'
                '⟨fn :name val :params ⟦⟧ :ret i32 :effects pure :body K⟩\n'
                '⟨test :name t :body ⟨≥ ⟨call :fn val :args ⟦⟧⟩ 1⟩ :expect true⟩\n'
            )
        rc, d, _, _, _ = run_lsp('test', main_ai, out_w)
        meta1 = None
        if os.path.exists(meta_p):
            try:
                meta1 = json.loads(open(meta_p, 'r', encoding='utf-8').read())
            except Exception:
                meta1 = None
        has_keys = isinstance(meta1, dict) and all(k in meta1 for k in ('sources', 'compiler', 'options', 'hash'))
        record('wasm_cache', 'meta_records_sources_compiler_options', has_keys,
               f"meta_exists={os.path.exists(meta_p)}, keys={sorted(meta1.keys()) if isinstance(meta1, dict) else None}")

        # Mutate imported dep.ai ONLY (main.ai byte-identical) and verify cache hash changes
        with open(dep_ai, 'w', encoding='utf-8') as f:
            f.write('⟨const :name K :type i32 :val 2⟩\n')
        h1 = meta1.get('hash') if isinstance(meta1, dict) else None
        run_lsp('test', main_ai, out_w)
        meta2 = None
        if os.path.exists(meta_p):
            try:
                meta2 = json.loads(open(meta_p, 'r', encoding='utf-8').read())
            except Exception:
                meta2 = None
        h2 = meta2.get('hash') if isinstance(meta2, dict) else None
        record('wasm_cache', 'meta_hash_changes_on_import_change', bool(h1 and h2 and h1 != h2),
               f"h1={h1}, h2={h2}")

        # Check compiler file / option sensitivity key presence
        has_comp_hash = isinstance(meta2, dict) and bool(meta2.get('compiler')) and ('options' in meta2)
        record('wasm_cache', 'meta_tracks_compiler_and_options', has_comp_hash,
               f"compiler={meta2.get('compiler') if isinstance(meta2, dict) else None}, has_options={'options' in meta2 if isinstance(meta2, dict) else False}")

    # Summary
    n_pass = sum(1 for _, _, ok, _ in results if ok)
    n_bug = len(results) - n_pass
    print(f"\nAudit P0 Summary: {n_pass}/{len(results)} safe, {n_bug} active bug(s)/gap(s)")
    sys.exit(0 if n_bug == 0 else 1)


if __name__ == '__main__':
    main()
