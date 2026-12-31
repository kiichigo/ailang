#!/usr/bin/env python3
"""
Phase 41 Test Suite: bytes_slice & bytes_cat built-ins (:effects alloc),
std_bytes.ai effect downgrade verification, effect rejections, and arena store-escape checks.
"""

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import compiler_v17 as comp

results = []


def check(name: str, cond: bool, detail: str = ""):
    results.append((name, cond, detail))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not cond else ""))


# 1. Runtime & alloc-effect tests via Node.js
src_ok = """
⟨import :path b"std_bytes.ai"⟩

⟨fn :name test_slice_and_cat_alloc :params ⟦⟧ :ret bool :effects alloc :body ⦃
  ⟨let :name s1 :type Bytes :val ⟨bytes_slice :buf b"abcdef" :start 1 :end 4⟩⟩
  ⟨let :name s2 :type Bytes :val ⟨bytes_slice :buf b"abcdef" :start -10 :end 2⟩⟩
  ⟨let :name s3 :type Bytes :val ⟨bytes_slice :buf b"abcdef" :start 4 :end 99⟩⟩
  ⟨let :name s4 :type Bytes :val ⟨bytes_slice :buf b"abcdef" :start 5 :end 2⟩⟩
  ⟨let :name s5 :type Bytes :val ⟨bytes_slice :buf b"abcdef" :start 99 :end 120⟩⟩
  ⟨let :name c1 :type Bytes :val ⟨bytes_cat :a b"ai-" :b b"lang"⟩⟩
  ⟨let :name c2 :type Bytes :val ⟨bytes_cat :a b"" :b b"ok"⟩⟩
  ⟨let :name c3 :type Bytes :val ⟨bytes_cat :a b"ok" :b b""⟩⟩
  ⟨let :name c4 :type Bytes :val ⟨bytes_cat :a b"" :b b""⟩⟩
  ⟨let :name std1 :type Bytes :val ⟨call :fn bytes_slice_copy :args ⟦:src b"hello" :start 1 :end 4⟧⟩⟩
  ⟨let :name std2 :type Bytes :val ⟨call :fn bytes_concat :args ⟦:a b"foo" :b b"bar"⟧⟩⟩
  ⟨let :name std3 :type Bytes :val ⟨call :fn bytes_trim :args ⟦:src b"  hi \\t"⟧⟩⟩
  ⟨∧
    ⟨call :fn bytes_eq :args ⟦:a s1 :b b"bcd"⟧⟩
    ⟨call :fn bytes_eq :args ⟦:a s2 :b b"ab"⟧⟩
    ⟨call :fn bytes_eq :args ⟦:a s3 :b b"ef"⟧⟩
    ⟨≡ ⟨bytes_len :buf s4⟩ 0⟩
    ⟨≡ ⟨bytes_len :buf s5⟩ 0⟩
    ⟨call :fn bytes_eq :args ⟦:a c1 :b b"ai-lang"⟧⟩
    ⟨call :fn bytes_eq :args ⟦:a c2 :b b"ok"⟧⟩
    ⟨call :fn bytes_eq :args ⟦:a c3 :b b"ok"⟧⟩
    ⟨≡ ⟨bytes_len :buf c4⟩ 0⟩
    ⟨call :fn bytes_eq :args ⟦:a std1 :b b"ell"⟧⟩
    ⟨call :fn bytes_eq :args ⟦:a std2 :b b"foobar"⟧⟩
    ⟨call :fn bytes_eq :args ⟦:a std3 :b b"hi"⟧⟩
  ⟩
⦄⟩

⟨test :name p41_alloc_slice_cat :body ⦃ ⟨call :fn test_slice_and_cat_alloc :args ⟦⟧⟩ ⦄ :expect true⟩
"""
wasm, test_names = comp.check_and_compile(src_ok, base_dir=HERE)
with tempfile.NamedTemporaryFile(suffix='.wasm', delete=False) as tf:
    tf.write(wasm)
    wpath = tf.name
try:
    js = "const fs=require('fs');WebAssembly.instantiate(fs.readFileSync(process.argv[1])).then(({instance})=>{console.log(instance.exports.__test__p41_alloc_slice_cat());});"
    p = subprocess.run(['node', '-e', js, wpath], capture_output=True, text=True)
    check("runtime:alloc_slice_cat_and_stdlib", p.returncode == 0 and p.stdout.strip() == '1', f"rc={p.returncode} out={p.stdout!r} err={p.stderr!r}")
finally:
    os.unlink(wpath)

# 2. Negative effect checks (pure cannot call bytes_slice or bytes_cat)
for name, code in [
    ("pure_rejects_bytes_slice", "⟨fn :name f :params ⟦(b Bytes)⟧ :ret Bytes :effects pure :body ⦃ ⟨bytes_slice :buf b :start 0 :end 1⟩ ⦄⟩"),
    ("pure_rejects_bytes_cat", "⟨fn :name f :params ⟦(a Bytes) (b Bytes)⟧ :ret Bytes :effects pure :body ⦃ ⟨bytes_cat :a a :b b⟩ ⦄⟩"),
]:
    try:
        comp.check_and_compile(code, base_dir=HERE)
        check(f"neg:{name}", False, "expected E_EFFECT_VIOLATION")
    except comp.CompileError as e:
        ac = e.payload.get('error', {}).get('code')
        check(f"neg:{name}", ac == 'E_EFFECT_VIOLATION', f"actual={ac}")

# 3. Negative arena store-escape checks for bytes_slice and bytes_cat
for name, code in [
    ("escape_bytes_slice_push", "⟨fn :name f :params ⟦(xs List<Bytes>) (b Bytes)⟧ :ret i32 :effects mem :body ⦃ ⟨with_arena :body ⦃ ⟨list_push :list xs :val ⟨bytes_slice :buf b :start 0 :end 1⟩⟩ 0 ⦄⟩ ⦄⟩"),
    ("escape_bytes_cat_push", "⟨fn :name f :params ⟦(xs List<Bytes>) (a Bytes) (b Bytes)⟧ :ret i32 :effects mem :body ⦃ ⟨with_arena :body ⦃ ⟨list_push :list xs :val ⟨bytes_cat :a a :b b⟩⟩ 0 ⦄⟩ ⦄⟩"),
]:
    try:
        comp.check_and_compile(code, base_dir=HERE)
        check(f"neg:{name}", False, "expected E_ARENA_ESCAPE")
    except comp.CompileError as e:
        ac = e.payload.get('error', {}).get('code')
        check(f"neg:{name}", ac == 'E_ARENA_ESCAPE', f"actual={ac}")

passed = sum(1 for _, ok, _ in results if ok)
failed = len(results) - passed
print(f"\nPhase 41 Bytes Built-ins & Alloc-Effect Suite: {passed}/{len(results)} passed ({failed} failed)")
sys.exit(0 if failed == 0 else 1)
