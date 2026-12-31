# AI-Lang (Phase 43) Specification

A safe, zero-ambiguity programming language designed for AI generation, compiling directly to WebAssembly (`.wasm`).

## Lexical Rules & Delimiters
- `⟨ ... ⟩`: Top-level forms (`import`, `const`, `fn`, `struct`, `test`), expressions, operators, calls
- `⟦ ... ⟧`: Parameter lists, struct field lists, labeled call/new argument lists, `cond`/`match` case lists
- `⦃ ... ⦄`: Sequential blocks (last expression is the block's value; supports flat `let` statements)
- `( ... )`: Parameter/field pairs `(name type)` inside `⟦...⟧`, `(cond expr)` in `cond`, `(lit expr)` in `match`
- `:label`: Required named arguments (where listed in signatures below; binary/unary operators take positional operands)
- Comments: `;` to end of line
- Literals:
  - `i32`: decimal (`42`, `-1`, `1_000_000`), 32-bit hex (`0x00000000`–`0xffffffff`, `0x12_ab`), 32-bit binary (`0b0010_1010`, `0B1111_0000`); malformed digit separators (`1__0`, `10_`, `-1__0`, `0b_1`) fail with `E_SYNTAX`. Arithmetic (`+`, `-`, `*`) uses two's-complement 32-bit wraparound (matching WebAssembly `i32`).
  - `char` (`i32`): ASCII char (`'a'`, `'\n'`, `'\t'`, `'\r'`, `'\\'`, `'\''`, `'\"'`, `'\0'`)
  - `bool`: `true`, `false`
  - `Bytes`: single-line UTF-8 byte-string literal `b"..."` (use `\n` for newlines; supports UTF-8 chars like `b"⟨a⟩"`, `\xNN` hex escapes like `b"\x00asm\x01"`, and `\n`, `\t`, `\r`, `\\`, `\'`, `\"`, `\0`)
  - `Unit`: `unit`

## Types & Effects
- Base types: `i32`, `bool`, `Bytes`, `ByteVec`, `Unit`, `⊥` (bottom/diverging type for `return`, `break`, `continue`, and `loop` without `break`; unifies with any branch type `T` in `if`/`when`/`cond`/`match`). No implicit conversions between base types.
- User-defined `struct` types (allocated on linear memory, passed by reference)
- Generic dynamic array type: `List<T>` where `T` is any non-`Unit` type
- Effects (`pure ⊆ alloc ⊆ mem`):
  - `pure`: cannot allocate or mutate memory (`new`, `set`, `bytes_new`, `bytes_set`, `vec_new`, `vec_push`, `list_new`, `list_set`, `list_push`, `list_pop`, `list_clear`), and cannot call `alloc` or `mem` functions. Reading fields/elements IS allowed in `pure`.
  - `alloc`: can allocate fresh values (`new`, `bytes_new`, `vec_new`, `list_new`) and call `pure` or `alloc` functions, but cannot mutate existing memory (`set`, `bytes_set`, `vec_push`, `list_set`, `list_push`, `list_pop`, `list_clear`) or call `mem` functions.
  - `mem`: can allocate, mutate, and call `pure`, `alloc`, or `mem` functions (`pure ⊆ alloc ⊆ mem`).
- **Evaluation order**: arguments and subexpressions evaluate strictly left-to-right. **`∧` and `∨` are short-circuiting** (compiled to WASM `if (result i32)` blocks), so bounds-checked guards like `⟨∧ ⟨< i n⟩ ⟨≡ ⟨bytes_get :buf s :idx i⟩ 'a'⟩⟩` are safe.

## Linear Memory ABI (Host / JS Interop)
All pointers are 32-bit byte offsets into exported linear `memory` (little-endian):
- `Bytes` (`ptr`): `[i32 len at ptr+0][u8 data[len] at ptr+4]`
- `ByteVec` (`hdr`): `[i32 len at hdr+0][i32 cap at hdr+4][i32 data_ptr at hdr+8]` (`u8 data[len]` at `data_ptr`)
- `List<T>` (`hdr`): `[i32 len at hdr+0][i32 cap at hdr+4][i32 data_ptr at hdr+8]` (`i32` slots/refs at `data_ptr + idx*4`)
- `struct` (`ptr`): fields packed in declaration order as 4-byte `i32` slots (`ptr + field_idx*4`)
- Global `0` is the bump allocator heap pointer (internal). Linear memory starts at 4 pages (256 KB) and **automatically expands via `memory.grow`** whenever the bump allocator exceeds current memory (trapping only if the host refuses further growth); there is no GC, so use `with_arena` or scratch reuse to avoid unnecessary memory growth inside large loops. `bytes_new` and other allocators are compiler built-ins (not exported WASM functions); when calling exported functions from JS with `Bytes` arguments, write input structs near the end of linear memory (or grow memory) so they do not collide with the heap starting near offset `0`.

## Top-Level Forms, Modules & Standard Library
```text
⟨import :path b"std_bytes.ai"⟩
⟨const :name WASM_VAL_I32 :type i32 :val 0x7f⟩
⟨struct :name Token :fields ⟦(kind i32) (val i32)⟧⟩
⟨fn :name my_fn :params ⟦(a i32) (b bool)⟧ :ret i32 :effects pure :body ⦃ ... ⦄⟩
⟨test :name my_test :body ⦃ ... ⦄ :expect 42⟩
```
- `import`: resolves `:path` relative to the importing file; duplicate/diamond imports are deduplicated, cycles fail with `E_IMPORT_CYCLE`. Imported files contribute `const`, `struct`, and `fn` definitions only.
- `const`: named `i32` or `bool` constant usable in expressions AND as `match` case patterns.
- `fn`: top-level functions support recursion, mutual recursion, and forward references regardless of declaration order.
- `test`: `:expect` is checked via `≡` (scalar equality: `i32`/`char` or `bool`; to assert `Bytes` content, compare with `bytes_eq`/`bytes_eq_range` and use `:expect true`).

### Standard Library Signatures
`std_bytes.ai`:
- `is_ws`, `is_digit`, `is_lower`, `is_upper`, `is_alpha`, `is_alnum`, `is_ident_cont`: `⟦(ch i32)⟧ -> bool` (`pure`; `is_ws` matches `' '`, `'\t'`, `'\n'`, `'\r'`; `is_ident_cont` includes `'_'`)
- `skip_ws`: `⟦(src Bytes) (offset i32)⟧ -> i32` (`pure`)
- `bytes_eq`: `⟦(a Bytes) (b Bytes)⟧ -> bool` (`pure`)
- `bytes_starts_with`: `⟦(src Bytes) (offset i32) (prefix Bytes)⟧ -> bool` (`pure`)
- `skip_prefix`: `⟦(src Bytes) (offset i32) (prefix Bytes)⟧ -> i32` (`pure`; returns `offset + bytes_len(prefix)` on match, else `-1`)
- `skip_keyword`: `⟦(src Bytes) (offset i32) (kw Bytes)⟧ -> i32` (`pure`; matches `kw` only if followed by EOF or non-`is_alnum`, else `-1`)
- `skip_ident_keyword`: `⟦(src Bytes) (offset i32) (kw Bytes)⟧ -> i32` (`pure`; matches `kw` only if followed by EOF or non-`is_ident_cont`, else `-1`)
- `find_byte`: `⟦(src Bytes) (offset i32) (target i32)⟧ -> i32` (`pure`; returns index of first matching byte or `-1`)
- `bytes_slice_copy`: `⟦(src Bytes) (start i32) (end i32)⟧ -> Bytes` (`alloc`; allocates a copy of `[start, end)`, clamped to bounds; empty if `start >= end`)
- `bytes_eq_range`: `⟦(src Bytes) (start i32) (end i32) (target Bytes)⟧ -> bool` (`pure`; zero-alloc comparison of `src[start..end]` against `target`)
- `scan_ident_end`: `⟦(src Bytes) (offset i32)⟧ -> i32` (`pure`; scans `[A-Za-z_][A-Za-z0-9_]*` starting at `offset`, returning end index or `offset` if not an identifier start)
- `skip_ws_prefix`: `⟦(src Bytes) (offset i32) (prefix Bytes)⟧ -> i32` (`pure`; skips ASCII whitespace then matches `prefix`, returning index after `prefix` or `-1`)
- `skip_ws_and_comments`: `⟦(src Bytes) (offset i32)⟧ -> i32` (`pure`; skips ASCII whitespace and `;` line comments to end-of-line/EOF)
- `bytes_concat`: `⟦(a Bytes) (b Bytes)⟧ -> Bytes` (`alloc`; allocates and returns concatenation `a + b`)
- `bytes_cmp`: `⟦(a Bytes) (b Bytes)⟧ -> i32` (`pure`; unsigned lexicographical comparison returning `-1`, `0`, or `1`)
- `bytes_find_sub`: `⟦(src Bytes) (offset i32) (needle Bytes)⟧ -> i32` (`pure`; returns first index of `needle` at or after `offset`, or `-1`; empty needle returns clamped `offset` if `<= len(src)`)
- `bytes_trim`: `⟦(src Bytes)⟧ -> Bytes` (`alloc`; allocates a copy with leading and trailing ASCII whitespace removed)
- `find_byte_in_range`: `⟦(src Bytes) (start i32) (end i32) (target i32)⟧ -> i32` (`pure`; scans clamped `[start, end)` for `target`, returning index or `-1`)
- `trim_range_start`, `trim_range_end`: `⟦(src Bytes) (start i32) (end i32)⟧ -> i32` (`pure`; zero-alloc leading/trailing whitespace trim within clamped `[start, end)`)

`std_num.ai` (imports `std_bytes.ai`):
- `struct ParseRes`: `⟦(ok bool) (val i32) (next i32)⟧`
- `abs_i32`: `⟦(x i32)⟧ -> i32` (`pure`)
- `min_i32`, `max_i32`: `⟦(a i32) (b i32)⟧ -> i32` (`pure`)
- `clamp_i32`: `⟦(x i32) (lo i32) (hi i32)⟧ -> i32` (`pure`)
- `parse_u32_at`: `⟦(src Bytes) (offset i32)⟧ -> i32` (`pure`; returns `-1` on failure)
- `parse_u32_res`: `⟦(src Bytes) (offset i32)⟧ -> ParseRes` (`alloc`; returns `{ok, val, next}`; uses 32-bit two's-complement wraparound on overflow, no overflow rejection)
- `parse_i32_res`: `⟦(src Bytes) (offset i32)⟧ -> ParseRes` (`alloc`; supports optional leading `-`; uses 32-bit wraparound, so `-2147483648` yields `INT32_MIN`)
- `hex_val`: `⟦(ch i32)⟧ -> i32` (`pure`; returns `0..15` for ASCII hex digit or `-1`)
- `parse_int_res`: `⟦(src Bytes) (offset i32)⟧ -> ParseRes` (`alloc`; decimal/`0x`/`0b`, optional `-`, `_` separators; rejects malformed `1__0`, `10_`, `0x_1`)

`std_wasm.ai` (Stage 0 WASM binary emitter):
- Section/type constants: `WASM_VAL_I32` (`0x7f`), `WASM_TYPE_VOID` (`0x40`), `WASM_SEC_TYPE` (`1`), `WASM_SEC_FUNC` (`3`), `WASM_SEC_MEM` (`5`), `WASM_SEC_GLOBAL` (`6`), `WASM_SEC_EXPORT` (`7`), `WASM_SEC_CODE` (`10`), `WASM_SEC_DATA` (`11`), `WASM_EXPORT_FUNC` (`0x00`), `WASM_EXPORT_MEM` (`2`)
- Opcode constants: `WASM_OP_BLOCK` (`0x02`), `WASM_OP_LOOP` (`0x03`), `WASM_OP_IF` (`0x04`), `WASM_OP_ELSE` (`0x05`), `WASM_OP_END` (`0x0b`), `WASM_OP_BR` (`0x0c`), `WASM_OP_BR_IF` (`0x0d`), `WASM_OP_CALL` (`0x10`), `WASM_OP_DROP` (`0x1a`), `WASM_OP_LOCAL_GET` (`0x20`), `WASM_OP_LOCAL_SET` (`0x21`), `WASM_OP_LOCAL_TEE` (`0x22`), `WASM_OP_GLOBAL_GET` (`0x23`), `WASM_OP_GLOBAL_SET` (`0x24`), `WASM_OP_I32_CONST` (`0x41`), `WASM_OP_I32_EQZ` (`0x45`), `WASM_OP_I32_EQ` (`0x46`), `WASM_OP_I32_NE` (`0x47`), `WASM_OP_I32_LT_S` (`0x48`), `WASM_OP_I32_GT_S` (`0x4a`), `WASM_OP_I32_LE_S` (`0x4c`), `WASM_OP_I32_GE_S` (`0x4e`), `WASM_OP_I32_ADD` (`0x6a`), `WASM_OP_I32_SUB` (`0x6b`), `WASM_OP_I32_MUL` (`0x6c`), `WASM_OP_I32_DIV_S` (`0x6d`), `WASM_OP_RETURN` (`0x0f`), `WASM_OP_I32_REM_S` (`0x6f`), `WASM_OP_I32_AND` (`0x71`), `WASM_OP_I32_OR` (`0x72`), `WASM_OP_I32_SHL` (`0x74`), `WASM_OP_I32_SHR_S` (`0x75`), `WASM_OP_I32_SHR_U` (`0x76`), `WASM_OP_I32_LOAD` (`0x28`), `WASM_OP_I32_LOAD8_U` (`0x2d`), `WASM_OP_I32_STORE` (`0x36`), `WASM_OP_I32_STORE8` (`0x3a`)
- `vec_append_bytes`: `⟦(out ByteVec) (src Bytes)⟧ -> Unit` (`mem`)
- `vec_append_vec`: `⟦(out ByteVec) (src ByteVec)⟧ -> Unit` (`mem`)
- `vec_eq_bytes`: `⟦(v ByteVec) (expected Bytes)⟧ -> bool` (`pure`)
- `vec_starts_with`: `⟦(v ByteVec) (prefix Bytes)⟧ -> bool` (`pure`)
- `vec_starts_with_at`: `⟦(v ByteVec) (offset i32) (prefix Bytes)⟧ -> bool` (`pure`)
- `emit_uleb128`: `⟦(out ByteVec) (val i32)⟧ -> Unit` (`mem`)
- `emit_sleb128`: `⟦(out ByteVec) (val i32)⟧ -> Unit` (`mem`)
- `emit_wasm_header`: `⟦(out ByteVec)⟧ -> Unit` (`mem`)
- `emit_name`: `⟦(out ByteVec) (name Bytes)⟧ -> Unit` (`mem`)
- `emit_func_type`: `⟦(out ByteVec) (n_params i32) (n_res i32)⟧ -> Unit` (`mem`)
- `emit_export_func`: `⟦(out ByteVec) (name Bytes) (func_idx i32)⟧ -> Unit` (`mem`)
- `emit_func_body`: `⟦(out ByteVec) (body ByteVec)⟧ -> Unit` (`mem`; wraps `body` with byte length + `0` locals)
- `emit_section`: `⟦(out ByteVec) (sec_id i32) (payload ByteVec)⟧ -> Unit` (`mem`)
- `struct WasmFunc`: `⟦(name Bytes) (n_params i32) (n_i32_locals i32) (body ByteVec) (export bool)⟧`
- `emit_func_body_locals`: `⟦(out ByteVec) (n_i32_locals i32) (body ByteVec)⟧ -> Unit` (`mem`; wraps `body` with byte length, optional `i32` locals, and trailing `end`)
- `emit_single_func_wasm`: `⟦(out ByteVec) (name Bytes) (n_params i32) (n_i32_locals i32) (body ByteVec)⟧ -> Unit` (`mem`; emits full module header + Type/Func/Export/Code sections + trailing `end`)
- `emit_multi_func_wasm`: `⟦(out ByteVec) (funcs List<WasmFunc>)⟧ -> Unit` (`mem`; emits full multi-function WASM module with `export` flags; type index equals func index)

## Statements, Expressions & Control Flow
- Flat `let` inside `⦃ ... ⦄` (scoped to end of block, cannot be last item): `⟨let :name x :type i32 :val 10⟩`
- Scoped `let` expression: `⟨let :name x :type i32 :val 10 :in expr⟩`
- Reassignment (`Unit`): `⟨≔ :var x :val 20⟩`
- Conditional (both branches required, types unified with `⊥`): `⟨if :cond c :then t :else e⟩`
- One-armed conditional (`Unit`; `:then` may be `Unit` or `⊥`): `⟨when :cond c :then t⟩`
- Multi-way conditional (short-circuiting, types unified with `⊥`; branch bodies accept single expressions or `⦃...⦄` blocks, and statement-position `cond` uses `:else unit` with `Unit` branches): `⟨cond :cases ⟦(c1 e1) (c2 e2)⟧ :else default⟩`
- Literal/const pattern dispatch (`:val` evaluated once, `i32` or `bool`, types unified with `⊥`): `⟨match :val ch :cases ⟦('+' 1) (WASM_SEC_TYPE 2)⟧ :else 0⟩`
- Loops:
  - `⟨while :cond c :body ⦃ ... ⦄⟩` (`Unit`)
  - `⟨loop :body ⦃ ... ⦄⟩` (`⊥` if no `break`, `Unit` if `break` is reachable)
  - `⟨break⟩`, `⟨continue⟩` (`⊥`)
- Early return (`⊥`; can diverge directly from non-`Unit` function bodies): `⟨return :val expr⟩` or `⟨return⟩`
- Function call (labeled args; errors include `fn` and `expected_params`): `⟨call :fn my_fn :args ⟦:a 10 :b true⟧⟩`

## Operators (Positional) & Structs / Safe Memory (Labeled)
- **Positional operators (NO labels)**:
  - Binary/variadic: `⟨+ a b⟩`, `⟨- a b⟩`, `⟨* a b⟩`, `⟨/ a b⟩`, `⟨% a b⟩`, `⟨& a b⟩`, `⟨| a b⟩`, `⟨^ a b⟩`, `⟨<< a b⟩`, `⟨>>s a b⟩`, `⟨>>u a b⟩`, `⟨≡ a b⟩`, `⟨≠ a b⟩`, `⟨< a b⟩`, `⟨> a b⟩`, `⟨≤ a b⟩`, `⟨≥ a b⟩`, `⟨∧ a b ...⟩`, `⟨∨ a b ...⟩`
  - Unary: `⟨¬ a⟩`
- **Labeled operators**: `⟨in_range :val ch :lo '0' :hi '9'⟩`, `⟨mul_div :a a :b b :d d⟩` (`pure`; computes `(a * b) / d` using a signed `i64` widening intermediate and wraps back to `i32`, avoiding intermediate `i32` overflow; traps on `d ≡ 0` or `i64` overflow)
- **Scoped arena reset**: `⟨with_arena :body ⦃ ... ⦄⟩` (saves bump-allocator pointer before `:body` and restores it on normal exit; `:body` must return `i32`, `bool`, `Unit`, or `⊥` so no heap references can escape as dangling pointers. Early `return`, `break`, and `continue` automatically restore the outermost exited arena mark; returning a heap reference type (normally or via early `return`) OR storing an arena-allocated reference into an outer variable/container (`≔`, `set`, `list_set`, `list_push`) fails statically with `E_ARENA_ESCAPE`.)
- **Structs (labeled)**: `⟨new :type T :fields ⟦:f1 v1 :f2 v2⟧⟩`, `⟨get :val s :field f⟩`, `⟨set :val s :field f :to x⟩`
- **`Bytes` (labeled)**: `⟨bytes_new :len n⟩`, `⟨bytes_len :buf b⟩`, `⟨bytes_get :buf b :idx i⟩`, `⟨bytes_set :buf b :idx i :val byte⟩`, `⟨bytes_slice :buf b :start s :end e⟩`, `⟨bytes_cat :a a :b b⟩`
- **`ByteVec` (labeled)**: `⟨vec_new :cap n⟩`, `⟨vec_len :vec v⟩`, `⟨vec_get :vec v :idx i⟩`, `⟨vec_push :vec v :val byte⟩`, `⟨vec_to_bytes :vec v⟩` (`alloc`; returns a fresh immutable `Bytes` copy of `v`'s contents without mutating `v`)
- **`List<T>` (labeled)**: `⟨list_new :elem T :cap n⟩`, `⟨list_len :list l⟩`, `⟨list_get :list l :idx i⟩`, `⟨list_set :list l :idx i :val x⟩`, `⟨list_push :list l :val x⟩`, `⟨list_pop :list l⟩`, `⟨list_clear :list l⟩`

### Built-in Runtime Contracts (Verified Against Compiler)
| Form / Op | Signature | Effect | Init / Clamping / Bounds / Truncation |
|---|---|---|---|
| `⟨% a b⟩` | `(i32, i32) -> i32` | `pure` | Signed WASM `i32.rem_s`; traps on `b ≡ 0` |
| `⟨/ a b⟩` | `(i32, i32) -> i32` | `pure` | Signed WASM `i32.div_s`; traps on `b ≡ 0` or `INT32_MIN / -1` |
| `⟨¬ a⟩` | `(bool) -> bool` | `pure` | Logical `bool` NOT (not bitwise invert) |
| `⟨^ a b⟩` | `(i32, i32) -> i32` | `pure` | Bitwise `i32.xor` |
| `⟨bytes_new :len n⟩` | `(i32) -> Bytes` | `alloc` | NOT explicitly zeroed (reused `with_arena` space may hold prior bytes); traps if `n < 0` |
| `⟨bytes_len :buf b⟩` | `(Bytes) -> i32` | `pure` | Reads header length |
| `⟨bytes_get :buf b :idx i⟩` | `(Bytes, i32) -> i32` | `pure` | Unsigned `i32.ge_u` check vs `len` (traps OOB); returns `0..255` |
| `⟨bytes_set :buf b :idx i :val x⟩` | `(Bytes, i32, i32) -> Unit` | `mem` | Unsigned check vs `len` (traps OOB); `i32.store8` truncates `x` to `x & 0xFF` |
| `⟨bytes_slice :buf b :start s :end e⟩` | `(Bytes, i32, i32) -> Bytes` | `alloc` | Clamps `[s, e)` to `[0, len]`; returns fresh empty `Bytes` if `s ≥ e` |
| `⟨bytes_cat :a a :b b⟩` | `(Bytes, Bytes) -> Bytes` | `alloc` | Fresh immutable `Bytes` concatenation `a + b` |
| `⟨vec_new :cap n⟩` | `(i32) -> ByteVec` | `alloc` | `len = 0`; clamps `cap < 8` up to `8` |
| `⟨vec_len :vec v⟩` | `(ByteVec) -> i32` | `pure` | Reads header length |
| `⟨vec_get :vec v :idx i⟩` | `(ByteVec, i32) -> i32` | `pure` | Unsigned check vs `len` (traps OOB); returns `0..255` |
| `⟨vec_push :vec v :val x⟩` | `(ByteVec, i32) -> Unit` | `mem` | Auto-expands `cap` (2×); `i32.store8` truncates `x` to `x & 0xFF` |
| `⟨vec_to_bytes :vec v⟩` | `(ByteVec) -> Bytes` | `alloc` | Fresh immutable `Bytes` copy of `v[0..len)`; does not mutate `v` |
| `⟨list_new :elem T :cap n⟩` | `(type T, i32) -> List<T>` | `alloc` | `len = 0`; clamps `cap < 8` up to `8` |
| `⟨list_len :list l⟩` | `(List<T>) -> i32` | `pure` | Reads header length |
| `⟨list_get :list l :idx i⟩` | `(List<T>, i32) -> T` | `pure` | Unsigned check vs `len` (traps OOB) |
| `⟨list_set :list l :idx i :val x⟩` | `(List<T>, i32, T) -> Unit` | `mem` | Unsigned check vs `len` (traps OOB) |
| `⟨list_push :list l :val x⟩` | `(List<T>, T) -> Unit` | `mem` | Auto-expands `cap` (2×) |
| `⟨list_pop :list l⟩` | `(List<T>) -> T` | `mem` | Removes and returns last element; traps if `len ≡ 0` |
| `⟨list_clear :list l⟩` | `(List<T>) -> Unit` | `mem` | Sets `len = 0`; preserves `cap` and `data_ptr` |

## Tooling (`ailang/ai_lsp.py`)
- `python3 ailang/ai_lsp.py symbols <file.ai>` (resolves imported files with `"from"` tags; emits `elapsed_ms`)
- `python3 ailang/ai_lsp.py slice <file.ai> <symbol>` (resolves imported callees and structs with `"from"` tags; emits `elapsed_ms`)
- `python3 ailang/ai_lsp.py slice-many <file.ai> <sym1> [sym2 ...]` (fetches multiple symbol slices in a single CLI call; emits `slices` with `callee_signatures`/`struct_definitions`/`callers` (plus `constructed_by`/`typed_by` for `struct` targets) matching `slice`, plus `missing` and `elapsed_ms`)
- `python3 ailang/ai_lsp.py check <file.ai>` (syntax, import, type, and effect check without writing `.wasm` or running Node tests)
- `python3 ailang/ai_lsp.py upsert [--no-test] <file.ai> <symbol> <snippet.ai|-> <out.wasm>` (matches by `(kind, name)`; emits `compile_ms`/`test_ms`/`elapsed_ms`; for `import` forms, pass `:path` string e.g. `std_bytes.ai`)
- `python3 ailang/ai_lsp.py batch-upsert [--no-test] <file.ai> <manifest.json|-> <out.wasm>` (atomic multi-symbol transaction: JSON array of `{"symbol", "kind"?, "code"|"file"|"delete": true}`; parses base file once ($O(N)$), matches by `(kind, name)`, rejects ambiguous deletes with `E_AMBIGUOUS_SYMBOL`, reports `op_index` + `symbol` + `kind` (when known) on every per-op manifest/snippet/file error including `E_FILE_NOT_FOUND`, preserves structured `CompileError` payloads (`code`/`line`/`col`/`expected`/`actual`), and uniformly emits `committed`/`elapsed_ms`; `compile_ms`/`test_ms` included on compile/test)
- `python3 ailang/ai_lsp.py patch [--no-test] <file.ai> <ast_path> <snippet.ai|-> <out.wasm>` (pure-AST atomic branch replacement using `ast_path`: mutates the in-memory AST node directly, compiles from AST without text re-parsing, runs tests, rolls back on failure, writes canonical serialized `.ai` on commit, and emits `compile_ms`/`test_ms`/`elapsed_ms`)
- `python3 ailang/ai_lsp.py serialize <file.ai>` (emits canonical AST-serialized single-line-per-form `.ai` source with `elapsed_ms`)
- `python3 ailang/ai_lsp.py delete <file.ai> <symbol> <out.wasm>` (rejects ambiguous same-name symbols with `E_AMBIGUOUS_SYMBOL`; emits `compile_ms`/`test_ms`/`elapsed_ms`)
- `python3 ailang/ai_lsp.py test <file.ai> <out.wasm>` (recompiles `<file.ai>` into `<out.wasm>` and runs tests; exits `1` when any test fails; reports `actual`/`expected` and delimiter mismatch `expected`/`actual`/`open_line`/`open_col`; missing CLI args return JSON `E_BAD_ARGS` with exit `1`)

## Notes & Idioms (Phase 43)
- **Division trap semantics**: `⟨/ a b⟩` compiles directly to WASM `i32.div_s`, which **traps** on `b ≡ 0` and `INT32_MIN / -1` (`-2147483648 / -1`). Guard divisors explicitly when evaluating untrusted inputs or folding constants.
- **Recursive tree / graph idiom**: AI-Lang intentionally has no `null` pointer. Represent recursive structures (ASTs, trees, linked lists) as an arena `List<Node>` where child references are `i32` indices and `-1` denotes an absent child.
- **Early `⟨return :val ...⟩` inside `⟨test⟩`**: Test bodies and `:expect` expressions compile in their own scalar wrapper functions (`i32` or `bool`), so early `⟨return :val expr⟩` returns the test value directly without leaking internal compiler types or exiting the equality check early.
- **Initializing `Bytes` vs `:effects alloc`**: Writing into a buffer allocated with `bytes_new` via `bytes_set` requires `:effects mem` (since `bytes_set` mutates memory). To construct an immutable `Bytes` from dynamically built bytes inside an `:effects alloc` function, use `⟨vec_to_bytes :vec v⟩`.
- **AST-path diagnostics**: Semantic/type/effect errors inside functions and tests include `ast_path` (e.g., `fn[demo].:body.[0].let[x].+` or `test[my_t].:body.[0].when.[0].return`) alongside `line`/`col` so tools and AI agents can locate failing nodes without counting lines.
