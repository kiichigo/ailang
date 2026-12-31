#!/usr/bin/env python3
"""Phase 43 contract/negative tests for standardized ai_lsp.py error payloads."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
LSP = os.path.join(HERE, 'ai_lsp.py')


def run_lsp(*args, stdin_text=None):
    p = subprocess.run(
        [sys.executable, LSP, *args],
        input=stdin_text,
        text=True,
        capture_output=True,
        cwd=HERE,
    )
    data = json.loads(p.stdout.strip()) if p.stdout.strip() else {}
    return p.returncode, data, p.stderr


def main():
    passed = 0
    failed = 0

    def check(name, cond, detail=''):
        nonlocal passed, failed
        if cond:
            print(f"PASS: {name}")
            passed += 1
        else:
            print(f"FAIL: {name} -- {detail}")
            failed += 1

    with tempfile.TemporaryDirectory() as td:
        base_ai = os.path.join(td, 'base.ai')
        out_wasm = os.path.join(td, 'out.wasm')
        with open(base_ai, 'w', encoding='utf-8') as f:
            f.write(
                '⟨const :name DUP :type i32 :val 7⟩\n'
                '⟨fn :name DUP :params ⟦⟧ :ret i32 :effects pure :body ⦃ 7 ⦄⟩\n'
                '⟨fn :name ok_fn :params ⟦⟧ :ret i32 :effects pure :body ⦃ 42 ⦄⟩\n'
                '⟨test :name t_ok :body ⦃ ⟨call :fn ok_fn :args ⟦⟧⟩ ⦄ :expect 42⟩\n'
            )

        # 1. batch-upsert: delete E_NOT_FOUND includes op_index, symbol, kind
        rc, d, _ = run_lsp(
            'batch-upsert', '--no-test', base_ai, '-', out_wasm,
            stdin_text=json.dumps([{"symbol": "ghost", "kind": "fn", "delete": True}]),
        )
        check(
            'batch_delete_not_found_fields',
            rc == 1 and d.get('ok') is False and d.get('committed') is False
            and d.get('op_index') == 0 and d.get('symbol') == 'ghost' and d.get('kind') == 'fn'
            and d.get('error', {}).get('code') == 'E_NOT_FOUND' and 'elapsed_ms' in d,
            f"rc={rc} d={d}",
        )

        # 2. batch-upsert: delete E_AMBIGUOUS_SYMBOL includes op_index, symbol
        rc, d, _ = run_lsp(
            'batch-upsert', '--no-test', base_ai, '-', out_wasm,
            stdin_text=json.dumps([{"symbol": "DUP", "delete": True}]),
        )
        check(
            'batch_delete_ambiguous_fields',
            rc == 1 and d.get('committed') is False
            and d.get('op_index') == 0 and d.get('symbol') == 'DUP'
            and d.get('error', {}).get('code') == 'E_AMBIGUOUS_SYMBOL',
            f"rc={rc} d={d}",
        )

        # 3. batch-upsert: missing code/file/delete includes op_index, symbol, kind
        rc, d, _ = run_lsp(
            'batch-upsert', '--no-test', base_ai, '-', out_wasm,
            stdin_text=json.dumps([{"symbol": "ok_fn", "kind": "fn"}]),
        )
        check(
            'batch_missing_action_fields',
            rc == 1 and d.get('committed') is False
            and d.get('op_index') == 0 and d.get('symbol') == 'ok_fn' and d.get('kind') == 'fn'
            and d.get('error', {}).get('code') == 'E_BAD_MANIFEST',
            f"rc={rc} d={d}",
        )

        # 4. batch-upsert: missing snippet file returns structured E_FILE_NOT_FOUND (no traceback)
        rc, d, err = run_lsp(
            'batch-upsert', '--no-test', base_ai, '-', out_wasm,
            stdin_text=json.dumps([{"symbol": "ok_fn", "kind": "fn", "file": os.path.join(td, "nope.ai")}]),
        )
        check(
            'batch_missing_file_structured',
            rc == 1 and not err and d.get('committed') is False
            and d.get('op_index') == 0 and d.get('symbol') == 'ok_fn' and d.get('kind') == 'fn'
            and d.get('error', {}).get('code') == 'E_FILE_NOT_FOUND',
            f"rc={rc} d={d} err={err}",
        )

        # 5. batch-upsert: snippet CompileError includes op_index, symbol, kind
        rc, d, _ = run_lsp(
            'batch-upsert', '--no-test', base_ai, '-', out_wasm,
            stdin_text=json.dumps([
                {"symbol": "ok_fn", "kind": "fn", "code": "⟨fn :name ok_fn :params ⟦⟧ :ret i32 :effects pure :body ⦃ 1 ⦄⟩"},
                {"symbol": "bad_fn", "kind": "fn", "code": "⟨fn :name bad_fn :params ⟦⟧ :ret i32 :effects pure :body ⦃ 1 ⦄⟧".replace('⟧', '⟩', 1)},
            ]),
        )
        check(
            'batch_snippet_compile_error_fields',
            rc == 1 and d.get('committed') is False
            and d.get('op_index') == 1 and d.get('symbol') == 'bad_fn' and d.get('kind') == 'fn'
            and d.get('error', {}).get('code') == 'E_SYNTAX',
            f"rc={rc} d={d}",
        )

        # 6. batch-upsert: E_SYMBOL_MISMATCH & E_KIND_MISMATCH include op_index, symbol, kind
        rc, d, _ = run_lsp(
            'batch-upsert', '--no-test', base_ai, '-', out_wasm,
            stdin_text=json.dumps([{"symbol": "expected_name", "kind": "fn", "code": "⟨fn :name other_name :params ⟦⟧ :ret i32 :effects pure :body ⦃ 1 ⦄⟩"}]),
        )
        check(
            'batch_symbol_mismatch_fields',
            rc == 1 and d.get('op_index') == 0 and d.get('symbol') == 'expected_name' and d.get('kind') == 'fn'
            and d.get('error', {}).get('code') == 'E_SYMBOL_MISMATCH',
            f"rc={rc} d={d}",
        )
        rc, d, _ = run_lsp(
            'batch-upsert', '--no-test', base_ai, '-', out_wasm,
            stdin_text=json.dumps([{"symbol": "ok_fn", "kind": "const", "code": "⟨fn :name ok_fn :params ⟦⟧ :ret i32 :effects pure :body ⦃ 1 ⦄⟩"}]),
        )
        check(
            'batch_kind_mismatch_fields',
            rc == 1 and d.get('op_index') == 0 and d.get('symbol') == 'ok_fn' and d.get('kind') == 'const'
            and d.get('error', {}).get('code') == 'E_KIND_MISMATCH',
            f"rc={rc} d={d}",
        )

        # 7. upsert: E_SNIPPET_MISMATCH includes symbol; broken base file emits structured CompileError
        rc, d, _ = run_lsp(
            'upsert', '--no-test', base_ai, 'want_sym', '-', out_wasm,
            stdin_text="⟨fn :name other_sym :params ⟦⟧ :ret i32 :effects pure :body ⦃ 1 ⦄⟩",
        )
        check(
            'upsert_mismatch_symbol',
            rc == 1 and d.get('symbol') == 'want_sym' and d.get('error', {}).get('code') == 'E_SNIPPET_MISMATCH',
            f"rc={rc} d={d}",
        )
        broken_ai = os.path.join(td, 'broken.ai')
        with open(broken_ai, 'w', encoding='utf-8') as f:
            f.write("⟨fn :name oops :params ⟦⟧\n")
        rc, d, err = run_lsp(
            'upsert', '--no-test', broken_ai, 'new_fn', '-', out_wasm,
            stdin_text="⟨fn :name new_fn :params ⟦⟧ :ret i32 :effects pure :body ⦃ 1 ⦄⟩",
        )
        check(
            'upsert_broken_base_structured',
            rc == 1 and not err and d.get('committed') is False and d.get('symbol') == 'new_fn' and d.get('kind') == 'fn'
            and d.get('error', {}).get('code') == 'E_SYNTAX',
            f"rc={rc} d={d} err={err}",
        )

        # 8. delete: E_NOT_FOUND & E_AMBIGUOUS_SYMBOL include symbol
        rc, d, _ = run_lsp('delete', base_ai, 'missing_sym', out_wasm)
        check(
            'delete_not_found_symbol',
            rc == 1 and d.get('symbol') == 'missing_sym' and d.get('error', {}).get('code') == 'E_NOT_FOUND',
            f"rc={rc} d={d}",
        )
        rc, d, _ = run_lsp('delete', base_ai, 'DUP', out_wasm)
        check(
            'delete_ambiguous_symbol',
            rc == 1 and d.get('symbol') == 'DUP' and d.get('error', {}).get('code') == 'E_AMBIGUOUS_SYMBOL',
            f"rc={rc} d={d}",
        )

    print(f"\nPhase 43 suite: {passed}/{passed + failed} passed")
    sys.exit(0 if failed == 0 else 1)


if __name__ == '__main__':
    main()
