# OpenAI の Jev（GPT-6 Luna）を使用し、AI Agent のスキル選択の精度や処理時間を向上させる

[Jev の Tip](../79/) と同じスキル選択を、OpenAI の **Decisions API** と判断モデル **GPT-6 Luna** で行う。業務 SaaS のサポートを想定したガイドを候補にし、該当ガイドがあるときだけエージェントに提案する。評価データは Jev の Tip と同じ 2 種類（30 スキル・150 件、100 スキル・200 件）。判断には `OPENAI_API_KEY`、評価の埋め込みモデルと Gemini には `GEMINI_API_KEY` を使う。API の呼び出し方は [OpenAI Decisions API の Tip](../81/) を参照。

## 📑 目次

- [アーキテクチャ](#-アーキテクチャ)
- [適用範囲](#-適用範囲)
- [使用方法](#-使用方法)
    - [サンプルを実行する](#サンプルを実行する)
    - [スキル選択を実装する](#スキル選択を実装する)
    - [日本語データで評価する](#日本語データで評価する)
- [実行結果](#-実行結果)
    - [API コストの比較](#api-コストの比較)
- [開発者向け情報](#-開発者向け情報)
- [参考サイト](#-参考サイト)

## 🏗️ アーキテクチャ

```mermaid
flowchart TD
    U["ユーザーの依頼"] --> P["利用可能なスキルをアプリで絞る<br/>（任意で埋め込みの上位 k 件に絞る）"]
    P --> C["Choice で候補を順位付け"]
    C --> N["上位候補の適合性を Noul で確認"]
    N --> A{"しきい値を満たすか"}
    A -->|満たす| S["ガイドを 1 件提案"]
    A -->|候補なし・不確か・エラー| F["提案を見送るか現行の選択処理へ"]
    S --> L["LLM が回答を生成"]
    F --> L
```

## 🧭 適用範囲

| 判断点 | 判断結果の使い方 |
| --- | --- |
| スキル選択、問い合わせ振り分け | 上位候補の提案。該当なしや曖昧な依頼では見送り |
| RAG の関連性 | 検索で取得した候補の選別。最終回答に必要な根拠を保持できるか確認 |
| 入出力ガード | レビュー対象の一次選別。`allow` や `block` はアプリのルールと承認経路で決定 |
| ツール実行や外部送信 | 権限確認と承認はアプリが担当。モデルは候補やレビュー理由の信号を提供 |
| 回答の生成 | LLM が担当。判断モデルはスキルの適合性や根拠の有無など個別の質問を担当 |

## 🚀 使用方法

### サンプルを実行する

1. GNU Make、uv、Python 3.11 以降を用意する。リポジトリのルートで次を実行する。

    ```bash
    cd nlp_processing/84
    make setup
    make install
    ```

1. `.env` の `OPENAI_API_KEY` に OpenAI API キーを設定する。`make evaluate` では、埋め込みモデルと Gemini 用に `GEMINI_API_KEY` も設定する。`DECISION_MIN_FIT` は提案に必要な適合確率、`DECISION_MIN_GAP` は上位 2 件の差。既定値はそれぞれ `0.70` と `0.15`。Gemini API キーは [Google AI Studio](https://aistudio.google.com/app/apikey) で発行できる。

1. 1 件の依頼を 30 件のガイドから判定する。

    ```bash
    make run
    make run MESSAGE='レポート作成画面が開かない'
    ```

    `choice_only` は順位付けだけの候補、`recommended` は再判定後の提案、`fit` は上位候補ごとの適合確率。見送り時は `recommended` が `null`。通信や応答形式の異常時はエラー終了するので、呼び出し元でフォールバックを実装できる。

    選択ロジックは `LOGIC`（`run.py` では `--logic`）で切り替える。既定の `two_stage` は下記の 2 段方式、`cookbook` は [TypeSafe のクックブック](https://docs.typesafe.ai/cookbooks/skill_suggestion) の方式。`cookbook` の出力の `action` と `named` は、スキルが要る依頼かの判定値。

    ```bash
    make run LOGIC=cookbook MESSAGE='明日の東京の天気は？'
    ```

1. 日本語の問い合わせ 150 件で、埋め込みモデル・生成 LLM・GPT-6 Luna の 8 方式を比較する。GPT-6 Luna の提案を Gemini に添えて最終判断を任せる、クックブックと同じ構成も含む。

    ```bash
    make evaluate
    make evaluate ARGS=--refresh
    ```

    API の応答は `results/raw.jsonl` に保存し、2 回目以降は保存結果から集計する。`ARGS=--refresh` を付けると全方式の API を呼び直す。

    評価データは `DATASET` で切り替える。既定の `easy` は 30 スキル・150 件（難易度低）、`hard` は 100 スキル・200 件（クックブック相当の難易度高）。`make run` と `make evaluate-agent` でも同じく指定できる。

    ```bash
    make evaluate DATASET=hard
    ```

1. クックブックと同じく、Gemini のエージェントが実際に読み込んだスキルで、GPT-6 Luna の提案なし・あり・正解を提示した場合を比べる。GPT-6 Luna の方式は `LOGIC` で選ぶ。

    ```bash
    make evaluate-agent LOGIC=cookbook
    make evaluate-agent LOGIC=two_stage
    ```

    Gemini のモデルは `MODEL` で切り替える（既定は `gemini-3.5-flash`）。既定以外のモデルでは、埋め込みと GPT-6 Luna の結果は既定モデルの保存結果を使い回し、Gemini を使う部分だけを呼び直す。結果は `results/<モデル名>/`（`DATASET=hard` は `results/hard/<モデル名>/`）に保存する。`make evaluate` でも同じく指定できる。

    ```bash
    make evaluate-agent DATASET=hard MODEL=gemini-2.5-flash LOGIC=cookbook
    ```

    結果は `results/agent_cookbook.jsonl` と `results/agent_two_stage.jsonl`（`DATASET=hard` は `results/hard/` 配下）に保存する。呼び直す場合は `ARGS=--refresh` を付ける。

### スキル選択を実装する

1. アプリでこのユーザーが参照できるスキルを取り出す。ID、短い説明、使う条件を用意する。例では [`data/skills.json`](data/skills.json) に、`invoice_breakdown`（請求書の内訳）、`screen_error`（画面の不具合）、`usage_report`（利用状況レポート）など 30 件を定義している。候補が 0 件なら提案を見送り、1 件なら順位付けを省いて適合性確認に進む。候補上限を超えるカタログは、埋め込み検索やカテゴリで先に絞る。
1. 依頼文と候補を `choice` に渡す。`criteria` は固定 ID と説明のマップにする。`answers.<質問ID>.probabilities` から上位 3 件までを抽出する。たとえば「先月の請求書の内訳を確認したい」は、ID が `invoice_breakdown` のガイドを期待する。
1. 別のリクエストで上位候補を確認する。候補の詳しい説明と依頼文を `input`（JSON 文字列）に含め、候補ごとに「このガイドの使用条件を満たし、依頼への回答に役立つか」を `predicate` で問う。合格した候補のうち確率が最大の 1 件を提案する。上位 2 件が拮抗する場合や、合格候補がない場合は見送る。第 1 段の `choice` は候補内の順位に使い、第 2 段で該当なしを扱う。
1. クックブックの方式（`LOGIC=cookbook`）では、第 1 段で全候補の `choice` と同時に、スキルが要る依頼かを `predicate` で問う。問うのは「利用者のアカウントやデータへの操作か」「手順書を参照する依頼か」「一般知識の文章で足りるか（反転）」の 3 問の平均 `action` と、特定の機能や書類の名指し `named`。`action` が 0.30 未満かつ `named` が 0.50 未満なら見送る。第 2 段では上位 3 件を `choice` と候補ごとの `predicate` で再判定し、`predicate` の最大値が 0.30 以上なら `choice` が選んだ候補を提案する。
1. 提案した ID が利用可能なカタログに属するかを検証する。HTTP エラー、タイムアウト、応答形式の不一致は「該当なし」と区別して記録し、現行の選択処理に戻す。操作の権限と承認はアプリ側で検証する。

| 依頼の例 | 正解ラベルの例 | 確認したい分岐 |
| --- | --- | --- |
| 先月の請求書の内訳を確認したい | `invoice_breakdown` | 近い候補を提示できる |
| レポート作成画面が開かない | `screen_error` | 単語の一致と依頼の目的を区別できる |
| こんにちは。今日は何曜日？ | 該当なし | `choice` の先頭候補をそのまま採用しない |
| 請求の話もあります。何を相談するかまだ決めていません | 該当なし | 曖昧な入力を自動採用から外せる |

### 日本語データで評価する

1. 対象スキルごとに短文、表記揺れ、似た候補との境界例を含める。該当なしや要確認も正解として付ける。元の依頼とその言い換えが別セットにまたがらないよう、依頼単位でしきい値調整用と最終評価用に分ける。
1. 現行の選択処理、GPT-6 Luna の `choice` のみ、`choice` と `predicate` の 2 段方式を同じ依頼・カタログで比べる。埋め込み検索で候補を絞る Progressive disclosure を前段に使うなら、正解候補が上位 k 件に残る割合も測る。後段では前段で落とした候補を拾えない。
1. 調整セットで第 2 段の `predicate` の下限と上位 2 件の差の下限を動かし、提案率と誤提案率のバランスを見る。最終評価ではしきい値を固定する。同じ内容の言い換えや候補順の変更でも判断が安定するか確認する。
1. 最終セットで下表の指標を出す。既存の選択処理を置き換える構成と、既存の処理に判断を追加する構成では、エージェント全体の呼び出し回数が異なる。提案の選択精度に加え、最終回答のタスク成功率と費用を比較する。

| 指標 | 算出方法 |
| --- | --- |
| 提案率 | 提案した件数 ÷ 全件数 |
| 誤提案率 | 提案のうち正解以外を選んだ件数 ÷ 提案件数 |
| 不要提案率 | 該当なしの依頼で提案した件数 ÷ 該当なし件数 |
| 選択再現率 | 正解スキルを提案した件数 ÷ 正解スキルがある件数 |
| フォールバック率 | 現行処理に回した件数 ÷ 全件数。通信エラーは別途集計する |
| レイテンシ・費用 | 選択と回答生成それぞれの p50／p95 と、1,000 件あたりの費用。フォールバックも含める |

確率をしきい値に使う場合は、たとえば `predicate` が 0.8〜0.9 の依頼について、人が実際に「適合」と判定した割合と件数を確認する。モデル ID、質問文、カタログ版、候補数、しきい値を固定して記録する。しきい値やモデル更新の比較を行うときは、それぞれ同じ評価入力で計測する。

## 📊 実行結果

<!-- TODO: OPENAI_API_KEY を設定して実 API で計測し、GPT-6 Luna の Tip と同じ表を載せる -->

実 API は `OPENAI_API_KEY` が未設定のため、まだ計測していない。模擬応答で、Jev 形式の質問（`noul`・`choice`）が Decisions API の配列形式（`predicate`・`choice`）に変換され、`two_stage` と `cookbook` の両方式で提案まで進むことを確認した。

計測では、[Gemini Decision 1 の Tip](../83/) と同じく、埋め込み・Gemini の応答とエージェント単独・正解提示の読み込みは [Jev の Tip](../79/) の保存結果を流用し、判断モデルに依存する部分だけを呼び直す予定。

### API コストの比較

<!-- TODO: 実 API の usage からトークン数を測り、Gemini Decision 1 の Tip と同じ費用表を載せる -->

GPT-6 Luna の単価は、2026-12-10 時点の OpenAI の公式料金ページで、100 万トークンあたり入力 0.10 USD（キャッシュ済み入力 0.01 USD）。Decisions API では出力トークンは課金されない。入力の単価は Gemini Decision 1 と同じで、TypeSafe Jev 1.14（0.042 USD）の約 2.4 倍。無料枠の記載はない。トークン数は実 API で未計測のため、1,000 件あたりの費用はまだ出していない。

## 🛠️ 開発者向け情報

- [`run.py`](run.py) が実行エントリーポイント。`make run` の出力は JSON。`request_answers` が、質問 ID をキーにした `noul`・`choice` の辞書を、Decisions API の配列形式（`predicate` と `choices`）に変換して送り、`name` で回答を元の形に戻す。`refusal` の回答はエラーにする。依頼文と候補の説明は JSON 文字列にして `input` に渡す。<!-- TODO: 要確認（choice の probabilities のキーが choices の value であること、質問名に使える文字） -->
- [`Makefile`](Makefile) で `make setup`、`make install`、`make run` を管理する。`make setup` は既存の `.env` を保持する。
- [`evaluate.py`](evaluate.py) が 8 方式の比較と、`--agent` 指定時のエージェントの読み込みの比較。`make evaluate` は評価用データの集計を Markdown の表で出力し、API の応答を [`results/raw.jsonl`](results/raw.jsonl)（`DATASET=hard` は [`results/hard/raw.jsonl`](results/hard/raw.jsonl)）に保存する。「Gemini（全件）＋ GPT-6 Luna の候補提案」の提案は、エージェント評価の保存結果（`results/agent_{logic}.jsonl`）があれば使い回す。
- [`data/skills.json`](data/skills.json) がガイド 30 件、[`data/cases.jsonl`](data/cases.jsonl) が問い合わせ 150 件（`split` が `dev` はしきい値調整用、`test` は評価用）。難易度高は [`data/hard/skills.json`](data/hard/skills.json)（100 件、`category` 付き）と [`data/hard/cases.jsonl`](data/hard/cases.jsonl)（200 件）。
- [`pyproject.toml`](pyproject.toml) と [`uv.lock`](uv.lock) で Python 環境を管理する。設定項目は [`.env.example`](.env.example) を参照。

## 🔗 参考サイト

- [OpenAI の Decisions API ガイド](https://developers.openai.com/api/docs/guides/decisions)
- [GPT-6 Luna のモデル仕様](https://developers.openai.com/api/docs/models/gpt-6-luna)
- [OpenAI API の料金](https://developers.openai.com/api/docs/pricing)
- [TypeSafe AI の Skill suggestion クックブック](https://docs.typesafe.ai/cookbooks/skill_suggestion)
- [Gemini API の Embeddings](https://aistudio.google.com/docs/embeddings)
- [Gemini API の構造化出力](https://aistudio.google.com/docs/structured-output)
