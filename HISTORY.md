# AI-Lang 開発履歴（HISTORY）

本リポジトリ（`ailang/`）には `.git` ディレクトリが存在しないため、これまでの設計・実装・検証の経緯と各バージョンのスナップショット情報を本ファイルにまとめています。各フェーズのコンパイラ（`compiler.py` 〜 `compiler_v16.py`）および `.ai` ファイルはすべてそのまま同梱されています。

## 設計原則

- 人間の可読性は重視せず、AI にとっての生成精度・トークン効率・曖昧さのない構文解析・原子的な検証（`ai_lsp.py`）を最優先とする
- 非英語・数学記号のキーワードや型（例: `⊥`, `∧`, `∨`, `⟨...⟩`, `⦃...⦄`）を積極的に許容する
- 重厚なツールチェーン（LLVM 等）を避け、薄い独自 IR から WebAssembly（`.wasm`）へ直接コンパイルする
- Stage 0 ブートストラップによるセルフホストを長期目標とする

## フェーズ別開発履歴（UTC タイムスタンプ基準）

### Phase 1〜4（2026-12-16）
- ファイル: `compiler.py`, `compiler_v2.py`, `compiler_v3.py`, `compiler_v4.py`, `bad.ai`, `sample.ai`, `task_uleb.ai`, `task_uleb_v2.ai`, `demo_v3.ai`, `demo_v4.ai`
- 初期言語仕様と WebAssembly コンパイラの基盤を構築

### Phase 5（2026-12-16）
- `compiler_v5.py` を作成し、`List<T>`（`list_new`, `list_len`, `list_get`, `list_set`, `list_push`）を実装
- `ai_lsp.py` を `compiler_v5.py` 対応に更新し、構造体参照収集時に `List<T>` をアンラップするように修正
- `SPEC.md` を Phase 5 に更新し、`lexer_v5.ai` を追加（1,383 B、2/2 合格）
- 独立サブエージェント検証: `exp_eval.ai`（4/4 upsert 成功、失敗 0、1,828 B）

### Phase 6〜7（2026-12-17）
- `compiler_v6.py`（`cond` 多岐分岐）と `cond_v6.ai` を作成
- `compiler_v7.py`（`break`, `continue`, `return`）と `ctrl_v7.ai`, `sexpr_lex_v7.ai` を作成

### Phase 8（2026-12-17〜2026-12-18）
- `compiler_v8.py` を作成し、`bytes_eq`（`pure` 安全）、`bytes_slice`（`mem`、境界チェック＋4バイトアライン）、`vec_to_bytes`（`mem`）、`vec_push_bytes`（`mem`）を追加
- `pure` 関数からの副作用呼び出しでの `E_EFFECT_VIOLATION` と、境界外 `bytes_slice` のトラップを検証
- `bytes_v8.ai`（3/3 合格、1,981 B）、`phase8_test.ai`、`sexpr_eval_v8.ai` を追加
- 回帰テスト: 既存 6 ファイル（13 テスト）合格
- 独立サブエージェント検証: `kw_lex_v8.ai`（6/6 upsert 成功、失敗 0、3,017 B、2/2 合格）

### Phase 9〜10（2026-12-18）
- `compiler_v9.py`: `import`、`std_bytes.ai`、`mod_demo_v9.ai`
- `compiler_v10.py`: `match`、`in_range`、可変長 `∧`/`∨`、`kv_parse_v10.ai`、`ai_lsp.py upsert -` / `delete` / `expected`+`actual`

### Phase 11（2026-12-18〜2026-12-19）
- `compiler_v10.py` に欠落していた `bytes_eq` / `bytes_slice` / `vec_to_bytes` / `vec_push_bytes` を再統合して `compiler_v11.py` を作成
- `rpn_eval_v11.ai` を追加
- 回帰テスト: 10 ファイル（23 テスト）合格
- 独立サブエージェント検証: `rpn_asm_v11.ai`（7/7 upsert 成功、失敗 0、4,208 B、2/2 合格）

### Phase 12（2026-12-19）
- `compiler_v12.py`: `list_pop`, `list_clear`, `ParseRes`, `parse_u32_res`, `upsert --no-test`
- `phase12_test.ai`, `rpn_eval_v12.ai` を追加

### Phase 13（2026-12-19〜2026-12-20）
- `compiler_v13.py`: `0b...`/`0B...` 2進リテラル、`_` 桁区切り（10進/16進/2進）、`return`/`break`/`continue` 向けのボトム型 `⊥`（`if`/`when`/`cond`/`match` での型単一化と、非 `Unit` 関数末尾の `unreachable` `0x00` 出力）
- `phase13_test.ai`（3/3 合格、1,812 B）、`ailang_lex.ai`、`ailang_check_v13.ai` を追加
- 回帰テスト: Phase 12 互換 15 ファイル＋`phase13_test.ai` 合格（新規回帰 0）
- 見つかった課題: `1__0` が `IDENT` としてトークン化される負例テストの穴を発見
- 独立サブエージェント検証: `uleb128_v13.ai`（初回成功、`0` 修正、`0` エラー、5/5 合格、3,058 B）

### Phase 14（2026-12-20〜2026-12-21）
- `compiler_v14.py`: `b"..."` 内の `\xNN` 16進バイトエスケープ、`⟨loop :body ⦃ ... ⦄⟩`（`break` なしなら `⊥`、ありなら `Unit`）、不正10進リテラル（`1__0`, `10_`, `-1__0`）の `E_SYNTAX` 拒否
- `phase14_test.ai`（3/3 合格、1,639 B）を追加
- 回帰テスト: 20 ファイル合格
- 独立サブエージェント検証: `wasm_header_v14.ai`（初回失敗、1 修正で `⟦` を `⟩` で閉じていた箇所を修正、5/5 合格、3,134 B）

### Phase 15〜16（2026-12-21）
- 別ブランチとして `compiler_v15.py` が作成され、`const`、UTF-8 `b"..."`、`\xNN`、`0b`（`_` 区切りなし）、Linear Memory ABI、`std_wasm.ai`、`parse_i32_res`、`wasm_min_v14.ai`、`rpn_to_wasm_v15.ai`、`expr_to_wasm_v16.ai`、`std_num.ai` を整備

### Phase 17（2026-12-21）
- `compiler_v15.py` をベースに `compiler_v16.py` を作成し、括弧不一致・未閉鎖に対する構造化診断（`expected`, `actual`, `open_line`, `open_col`）を追加
- `ai_lsp.py` を `compiler_v16.py` に切り替え、`.wasm` 生成・Node 実行なしで構文・import・型・エフェクト検査を行う `ai_lsp.py check <file.ai>` を追加
- `SPEC.md` を Phase 17 に更新
- 回帰テスト（`compiler_v16.py` 基準）: 20 ファイル合格、9 ファイル失敗（下記ブランチ分岐および旧構文のため）
- 独立サブエージェント検証: `const_fold_wasm_v17.ai`（初回失敗、2 修正: ラベル付き `∧` の `E_SYNTAX` および `emit_section` の `E_MISSING_LABEL`、4/4 合格、8,592 B）

## 独立サブエージェント検証結果一覧

| Phase | ファイル | 初回成功 | 修正回数 | テスト結果 | 生成 `.wasm` サイズ |
| --- | --- | --- | --- | --- | --- |
| Phase 5 | `exp_eval.ai` | 成功（4/4 upsert） | 0 | 合格 | 1,828 B（v5）/ 2,703 B（v16） |
| Phase 8 | `kw_lex_v8.ai` | 成功（6/6 upsert） | 0 | 2/2 合格 | 3,017 B（v8）/ 3,494 B（v11） |
| Phase 11 | `rpn_asm_v11.ai` | 成功（7/7 upsert） | 0 | 2/2 合格 | 4,208 B（v11） |
| Phase 13 | `uleb128_v13.ai` | 成功 | 0 | 5/5 合格 | 3,058 B |
| Phase 14 | `wasm_header_v14.ai` | 失敗 | 1 | 5/5 合格 | 3,134 B |
| Phase 17 | `const_fold_wasm_v17.ai` | 失敗 | 2 | 4/4 合格 | 8,592 B |

## 現在のブランチ分岐・未解決事項

現在の `ai_lsp.py` が参照する `compiler_v16.py` は `compiler_v15.py` 系をベースにしているため、以下の機能が未マージの状態です。

- `compiler_v8.py` / `compiler_v11.py` 由来: `bytes_eq`、`bytes_slice`、`vec_push_bytes`、`vec_to_bytes`
- `compiler_v13.py` / `compiler_v14.py` 由来: `_` 桁区切り、不正10進リテラル（`1__0` 等）拒否、ボトム型 `⊥`（`unify_types`）、`⟨loop :body ...⟩`（`loop_has_break`）

`compiler_v16.py` 下で失敗している 9 ファイルの内訳:
- 未マージ v8/v11 演算: `bytes_v8.ai`, `kw_lex_v8.ai`, `rpn_asm_v11.ai`
- 未マージ v13/v14 機能: `phase13_test.ai`, `uleb128_v13.ai`, `phase14_test.ai`, `wasm_header_v14.ai`
- 旧構文: `sample.ai`, `task_uleb.ai`

その他、次回以降の改善候補:
- `SPEC.md` の見出し `## Structs, Operators & Safe Memory (All Required Labels)` が演算子（`∧` など）にもラベル必須と誤解させる問題の修正
- `std_wasm.ai` への `vec_eq` 追加
- 薄い独自 IR / Stage 0 セルフホストへの着手

## おすすめの読み順

1. `SPEC.md` — 最新の言語仕様（Phase 17）
2. `HISTORY.md` — 本ドキュメント（経緯と検証結果）
3. `compiler_v16.py` — 現在 `ai_lsp.py` が使用しているコンパイラ
4. `ai_lsp.py` — AI 向け検証・upsert・check ツール
5. `std_wasm.ai` — WebAssembly 生成用標準ライブラリ
6. `const_fold_wasm_v17.ai` — 直近の独立サブエージェント成果物
