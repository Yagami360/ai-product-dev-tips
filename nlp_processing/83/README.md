# Google の Jev（Gemini Decision 1）を使用し、AI Agent のスキル選択の精度や処理時間を向上させる

[Jev の Tip](../79/) と同じスキル選択を、Google の判断専用モデル **Gemini Decision 1**（Gemini Decisions API）で行う。業務 SaaS のサポートを想定したガイドを候補にし、該当ガイドがあるときだけエージェントに提案する。評価データは 30 スキル・150 件の難易度低と、TypeSafe のクックブック相当に難しくした 100 スキル・200 件の難易度高の 2 種類で、Jev の Tip と同じもの。判断モデル・埋め込みモデル・Gemini のすべてを `GEMINI_API_KEY` 1 つで呼び出せる。API の呼び出し方は [Gemini Decisions API の Tip](../80/) を参照。

## 📑 目次

- [アーキテクチャ](#-アーキテクチャ)
- [適用範囲](#-適用範囲)
- [使用方法](#-使用方法)
    - [サンプルを実行する](#サンプルを実行する)
    - [スキル選択を実装する](#スキル選択を実装する)
    - [日本語データで評価する](#日本語データで評価する)
- [実行結果](#-実行結果)
    - [Jev との比較](#jev-との比較)
    - [方式比較（難易度：低）](#方式比較難易度低)
    - [方式比較（難易度：高）](#方式比較難易度高)
    - [エージェントのスキル読み込みでの比較](#エージェントのスキル読み込みでの比較)
        - [難易度：低](#難易度低)
        - [難易度：高](#難易度高)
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
    cd nlp_processing/83
    make setup
    make install
    ```

1. `.env` の `GEMINI_API_KEY` に Gemini API キーを設定する。`DECISION_MIN_FIT` は提案に必要な適合確率、`DECISION_MIN_GAP` は上位 2 件の差。既定値はそれぞれ `0.70` と `0.15`。キーは [Google AI Studio](https://aistudio.google.com/app/apikey) で発行できる。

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

1. 日本語の問い合わせ 150 件で、埋め込みモデル・生成 LLM・Gemini Decision 1 の 8 方式を比較する。Gemini Decision 1 の提案を Gemini に添えて最終判断を任せる、クックブックと同じ構成も含む。

    ```bash
    make evaluate
    make evaluate ARGS=--refresh
    ```

    既定では保存済みの API 応答（[`results/raw.jsonl`](results/raw.jsonl)）から集計するため、API キーなしで結果を再現できる。`ARGS=--refresh` を付けると全方式の API を呼び直す。所要時間は 4 並列で約 3 分。

    評価データは `DATASET` で切り替える。既定の `easy` は 30 スキル・150 件（難易度低）、`hard` は 100 スキル・200 件（クックブック相当の難易度高）。`make run` と `make evaluate-agent` でも同じく指定できる。

    ```bash
    make evaluate DATASET=hard
    ```

1. クックブックと同じく、Gemini のエージェントが実際に読み込んだスキルで、Gemini Decision 1 の提案なし・あり・正解を提示した場合を比べる。Gemini Decision 1 の方式は `LOGIC` で選ぶ。

    ```bash
    make evaluate-agent LOGIC=cookbook
    make evaluate-agent LOGIC=two_stage
    ```

    Gemini のモデルは `MODEL` で切り替える（既定は `gemini-3.5-flash`）。既定以外のモデルでは、埋め込みと Gemini Decision 1 の結果は既定モデルの保存結果を使い回し、Gemini を使う部分だけを呼び直す。結果は `results/<モデル名>/`（`DATASET=hard` は `results/hard/<モデル名>/`）に保存する。`make evaluate` でも同じく指定できる。

    ```bash
    make evaluate-agent DATASET=hard MODEL=gemini-2.5-flash LOGIC=cookbook
    ```

    保存済みの結果は [`results/agent_cookbook.jsonl`](results/agent_cookbook.jsonl) と [`results/agent_two_stage.jsonl`](results/agent_two_stage.jsonl)（`DATASET=hard` は [`results/hard/`](results/hard/) 配下）。呼び直す場合は `ARGS=--refresh` を付ける。

### スキル選択を実装する

1. アプリでこのユーザーが参照できるスキルを取り出す。ID、短い説明、使う条件を用意する。例では [`data/skills.json`](data/skills.json) に、`invoice_breakdown`（請求書の内訳）、`screen_error`（画面の不具合）、`usage_report`（利用状況レポート）など 30 件を定義している。候補が 0 件なら提案を見送り、1 件なら順位付けを省いて適合性確認に進む。候補上限を超えるカタログは、埋め込み検索やカテゴリで先に絞る。
1. 依頼文と候補を `choice` に渡す。`criteria` は固定 ID と説明のマップにする。`answers.<質問ID>.probabilities` から上位 3 件までを抽出する。たとえば「先月の請求書の内訳を確認したい」は、ID が `invoice_breakdown` のガイドを期待する。
1. 別のリクエストで上位候補を確認する。候補の詳しい説明と依頼文を `input`（JSON 文字列）に含め、候補ごとに「このガイドの使用条件を満たし、依頼への回答に役立つか」を `noul` で問う。合格した候補のうち `noul` が最大の 1 件を提案する。上位 2 件が拮抗する場合や、合格候補がない場合は見送る。第 1 段の `choice` は候補内の順位に使い、第 2 段で該当なしを扱う。
1. クックブックの方式（`LOGIC=cookbook`）では、第 1 段で全候補の `choice` と同時に、スキルが要る依頼かを `noul` で問う。問うのは「利用者のアカウントやデータへの操作か」「手順書を参照する依頼か」「一般知識の文章で足りるか（反転）」の 3 問の平均 `action` と、特定の機能や書類の名指し `named`。`action` が 0.30 未満かつ `named` が 0.50 未満なら見送る。第 2 段では上位 3 件を `choice` と候補ごとの `noul` で再判定し、`noul` の最大値が 0.30 以上なら `choice` が選んだ候補を提案する。
1. 提案した ID が利用可能なカタログに属するかを検証する。HTTP エラー、タイムアウト、応答形式の不一致は「該当なし」と区別して記録し、現行の選択処理に戻す。操作の権限と承認はアプリ側で検証する。

| 依頼の例 | 正解ラベルの例 | 確認したい分岐 |
| --- | --- | --- |
| 先月の請求書の内訳を確認したい | `invoice_breakdown` | 近い候補を提示できる |
| レポート作成画面が開かない | `screen_error` | 単語の一致と依頼の目的を区別できる |
| こんにちは。今日は何曜日？ | 該当なし | `choice` の先頭候補をそのまま採用しない |
| 請求の話もあります。何を相談するかまだ決めていません | 該当なし | 曖昧な入力を自動採用から外せる |

### 日本語データで評価する

1. 対象スキルごとに短文、表記揺れ、似た候補との境界例を含める。該当なしや要確認も正解として付ける。元の依頼とその言い換えが別セットにまたがらないよう、依頼単位でしきい値調整用と最終評価用に分ける。
1. 現行の選択処理、Gemini Decision 1 の `choice` のみ、`choice` と `noul` の 2 段方式を同じ依頼・カタログで比べる。埋め込み検索で候補を絞る Progressive disclosure を前段に使うなら、正解候補が上位 k 件に残る割合も測る。後段では前段で落とした候補を拾えない。
1. 調整セットで第 2 段の `noul` の下限と上位 2 件の差の下限を動かし、提案率と誤提案率のバランスを見る。最終評価ではしきい値を固定する。同じ内容の言い換えや候補順の変更でも判断が安定するか確認する。
1. 最終セットで下表の指標を出す。既存の選択処理を置き換える構成と、既存の処理に判断を追加する構成では、エージェント全体の呼び出し回数が異なる。提案の選択精度に加え、最終回答のタスク成功率と費用を比較する。

| 指標 | 算出方法 |
| --- | --- |
| 提案率 | 提案した件数 ÷ 全件数 |
| 誤提案率 | 提案のうち正解以外を選んだ件数 ÷ 提案件数 |
| 不要提案率 | 該当なしの依頼で提案した件数 ÷ 該当なし件数 |
| 選択再現率 | 正解スキルを提案した件数 ÷ 正解スキルがある件数 |
| フォールバック率 | 現行処理に回した件数 ÷ 全件数。通信エラーは別途集計する |
| レイテンシ・費用 | 選択と回答生成それぞれの p50／p95 と、1,000 件あたりの費用。フォールバックも含める |

確率をしきい値に使う場合は、たとえば `noul` が 0.8〜0.9 の依頼について、人が実際に「適合」と判定した割合と件数を確認する。モデル ID、質問文、カタログ版、候補数、しきい値を固定して記録する。しきい値やモデル更新の比較を行うときは、それぞれ同じ評価入力で計測する。

## 📊 実行結果

評価データ・評価方法・エージェントの設定は [Jev の Tip](../79/) と同じ。判断モデルだけを Gemini Decision 1 に置き換えた。比較を揃えるため、埋め込み・Gemini（Progressive disclosure と全件）の応答と、エージェント単独・正解提示の読み込みは Jev の Tip の保存結果を流用し、判断モデルに依存する部分だけを呼び直した（2026-12-10 実測）。Gemini のモデル ID は API 側で自動的に振り替えられており、`gemini-3.5-flash` は `gemini-3.6-flash`、`gemini-2.5-flash` は `gemini-3.5-flash-lite` が処理した（2026-12-10 に応答の `modelVersion` で確認。`gemini-2.5-flash` の振り替えは 2026-12-01 から）。`gemini-2.5-flash-lite` は振り替えなし。表のモデル名は API に指定した ID で示す。`ARGS=--refresh` を付けると、すべての API を呼び直す。

### Jev との比較

難易度高（100 スキル・200 件）での主な結果を、[Jev の Tip](../79/) の値と並べる。★ は行ごとの良い方。

| 指標 | TypeSafe Jev 1.14 | Gemini Decision 1 |
| --- | ---: | ---: |
| 2 段方式の正解率（評価用 100 件） | 85.0% | 95.0% ★ |
| 2 段方式の不要提案率（評価用の該当なし 40 件） | 32.5% | 12.5% ★ |
| `cookbook` の提案単体（正解あり 120 件の一致／該当なし 80 件で提案） | 115 件／18 件 | 117 件／12 件 ★ |
| `two_stage`（既定しきい値）の提案単体（同上） | 108 件／8 件 | 116 件／5 件 ★ |
| `gemini-2.5-flash-lite` の誤読み込み（単独 56.7% → 提案あり、`cookbook`） | 24.2% | 23.3% ★ |
| `gemini-2.5-flash-lite` の誤読み込み（単独 56.7% → 提案あり、`two_stage`） | 26.7% | 22.5% ★ |
| `gemini-2.5-flash` の不要な読み込み（単独 43.8% → 提案あり、`cookbook`） | 31.2% | 22.5% ★ |
| `gemini-2.5-flash` の不要な読み込み（単独 43.8% → 提案あり、`two_stage`） | 18.8% | 18.8% |
| 2 段方式の遅延 p50（4 並列） | 218 ms ★ | 329 ms |
| 料金（入力 100 万トークンあたり、出力は無料） | 0.042 USD ★ | 0.10 USD（Google AI Studio の無料枠あり） |

- Gemini Decision 1 は、Jev が苦手だった「話題が近い一般的な質問」や「一覧にない作業」を見送れることが多かった。たとえば「暗号化とハッシュ化の違いは？」では、`cookbook` の判定値 `action` が 0.04 になり提案を見送った。
- 正解スキルの選択でも Jev を上回り、エージェントへの提案として使った場合も同等以上だった。
- 遅延は Jev の約 1.5 倍、入力トークン単価は約 2.4 倍。料金はそれぞれの公式発表・比較資料の記載値で、今回の費用は計測していない。

### 方式比較（難易度：低）

[`data/cases.jsonl`](data/cases.jsonl) の架空の問い合わせ 150 件（ガイドごとに 4 件の計 120 件と、該当なし 30 件）で 8 方式を比較した。半数の 75 件でしきい値を決め、残り 75 件で評価した。

| 方式 | 構成 |
| --- | --- |
| 埋め込みのみ | `gemini-embedding-2` で依頼とガイド説明の類似度を求め、最上位が類似度しきい値以上なら提案 |
| 埋め込み → Gemini（Progressive disclosure） | 埋め込みの上位 5 件のガイド説明だけを Gemini に見せ、1 件または `none` を構造化出力で選ばせる |
| Gemini（全件） | 30 件すべてのガイド説明を Gemini に見せて選ばせる |
| Gemini（全件）＋ Gemini Decision 1 の候補提案 | [TypeSafe のクックブック](https://docs.typesafe.ai/cookbooks/skill_suggestion) と同じく、Gemini Decision 1 の提案（`LOGIC=two_stage` または `cookbook`）を `<skill_relevance>` でプロンプトに添え、最終判断は Gemini が行う |
| Gemini Decision 1 の Choice のみ | 30 件を `choice` に渡し、先頭候補をそのまま採用 |
| Gemini Decision 1 の 2 段方式 | 30 件の `choice` 上位 3 件を `noul` で再判定し、しきい値で提案または見送り |
| 埋め込み → Gemini Decision 1（Progressive disclosure） | 埋め込みの上位 5 件だけを Gemini Decision 1 の 2 段方式に渡す |

| 方式 | Gemini のモデル | しきい値 | 正解率 | 選択再現率 | 誤提案率 | 不要提案率 | 遅延 p50 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 埋め込みのみ | — | 類似度 0.63 | 90.7% | 90.0% | 3.6% | 6.7% | 142 ms ★ |
| 埋め込み → Gemini（Progressive disclosure） | `gemini-3.5-flash` | — | 98.7% | 98.3% | 1.7% | 0.0% ★ | 746 ms |
| 埋め込み → Gemini（Progressive disclosure） | `gemini-2.5-flash` | — | 97.3% | 98.3% | 3.3% | 6.7% | 667 ms |
| Gemini（全件） | `gemini-3.5-flash` | — | 98.7% | 98.3% | 1.7% | 0.0% ★ | 587 ms |
| Gemini（全件） | `gemini-2.5-flash` | — | 97.3% | 98.3% | 3.3% | 6.7% | 511 ms |
| Gemini（全件）＋ Gemini Decision 1 の候補提案（two_stage） | `gemini-3.5-flash` | — | 97.3% | 96.7% | 1.7% | 0.0% ★ | 1,039 ms |
| Gemini（全件）＋ Gemini Decision 1 の候補提案（two_stage） | `gemini-2.5-flash` | — | 98.7% | 98.3% | 1.7% | 0.0% ★ | 878 ms |
| Gemini（全件）＋ Gemini Decision 1 の候補提案（cookbook） | `gemini-3.5-flash` | — | 98.7% | 98.3% | 1.7% | 0.0% ★ | 998 ms |
| Gemini（全件）＋ Gemini Decision 1 の候補提案（cookbook） | `gemini-2.5-flash` | — | 98.7% | 98.3% | 1.7% | 0.0% ★ | 852 ms |
| Gemini Decision 1 の Choice のみ | — | — | 80.0% | 100.0% ★ | 20.0% | 100.0% | 178 ms |
| Gemini Decision 1 の 2 段方式 ★ | — | fit 0.40 / gap 0.00 | 100.0% ★ | 100.0% ★ | 0.0% ★ | 0.0% ★ | 369 ms |
| 埋め込み → Gemini Decision 1（Progressive disclosure） | — | fit 0.30 / gap 0.25 | 97.3% | 96.7% | 0.0% ★ | 0.0% ★ | 485 ms |

★ は列ごとの最良値と、正解率が最も高く同率なら遅延が短い方式。正解率は「該当なし」を正しく見送った件数も含む。遅延は 4 並列で計測した 1 件あたりの中央値で、Progressive disclosure は埋め込みの呼び出しを含む。

- Gemini Decision 1 の 2 段方式は 75 件すべて正解だった。Jev の 2 段方式と Gemini が誤った「解約後にデータは何日間保管されますか」（正解ラベルは `data_deletion`、`cancellation` と境界にある）も正しく選んだ。
- Gemini（全件）に Gemini Decision 1 の提案を添えると、`gemini-2.5-flash` では正解率が 97.3% から 98.7% に上がった。`gemini-3.5-flash` では `two_stage` の提案で 1 件下がり、`cookbook` の提案では変わらなかった。
- 遅延は Gemini Decision 1 の 2 段方式が 369 ms で、Gemini（全件）より短く、Jev の 2 段方式（207 ms）より長い。

### 方式比較（難易度：高）

[`data/hard/`](data/hard/) の 100 スキル・200 件で比較した。スキルを 15 カテゴリに階層化し、紛らわしいスキル、スキル名の語を避けた遠回しな依頼、話題が近い一般的な質問や一覧にない作業を含む。データの詳細は [Jev の Tip](../79/) を参照。半数の 100 件でしきい値を決め、残り 100 件で評価した。

| 方式 | Gemini のモデル | しきい値 | 正解率 | 選択再現率 | 誤提案率 | 不要提案率 | 遅延 p50 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 埋め込みのみ | — | 類似度 0.69 | 88.0% | 88.3% | 14.5% | 12.5% | 125 ms ★ |
| 埋め込み → Gemini（Progressive disclosure） | `gemini-3.5-flash` | — | 89.0% | 98.3% | 15.7% | 25.0% | 883 ms |
| 埋め込み → Gemini（Progressive disclosure） | `gemini-2.5-flash` | — | 81.0% | 95.0% | 25.0% | 40.0% | 626 ms |
| Gemini（全件） ★ | `gemini-3.5-flash` | — | 98.0% ★ | 100.0% ★ | 3.2% ★ | 5.0% ★ | 1,209 ms |
| Gemini（全件） | `gemini-2.5-flash` | — | 87.0% | 100.0% ★ | 17.8% | 32.5% | 535 ms |
| Gemini（全件）＋ Gemini Decision 1 の候補提案（two_stage） | `gemini-3.5-flash` | — | 97.0% | 100.0% ★ | 4.8% | 7.5% | 1,315 ms |
| Gemini（全件）＋ Gemini Decision 1 の候補提案（two_stage） | `gemini-2.5-flash` | — | 93.0% | 98.3% | 9.2% | 15.0% | 900 ms |
| Gemini（全件）＋ Gemini Decision 1 の候補提案（cookbook） | `gemini-3.5-flash` | — | 97.0% | 98.3% | 4.8% | 5.0% ★ | 1,280 ms |
| Gemini（全件）＋ Gemini Decision 1 の候補提案（cookbook） | `gemini-2.5-flash` | — | 91.0% | 96.7% | 12.1% | 17.5% | 888 ms |
| Gemini Decision 1 の Choice のみ | — | — | 60.0% | 100.0% ★ | 40.0% | 100.0% | 164 ms |
| Gemini Decision 1 の 2 段方式 | — | fit 0.70 / gap 0.00 | 95.0% | 100.0% ★ | 7.7% | 12.5% | 329 ms |
| 埋め込み → Gemini Decision 1（Progressive disclosure） | — | fit 0.70 / gap 0.00 | 95.0% | 98.3% | 6.3% | 10.0% | 459 ms |

- Gemini Decision 1 の 2 段方式の正解率は 95.0% で、Jev の 2 段方式（85.0%）を大きく上回った。誤り 5 件はすべて該当なしの依頼への提案で、不要提案率は 12.5%（Jev は 32.5%）。
- 最良は Gemini（全件、`gemini-3.5-flash`）の 98.0% のまま。Gemini Decision 1 の 2 段方式は 3 ポイント低いが、遅延は約 4 分の 1。
- Gemini（全件）に Gemini Decision 1 の提案を添えると、`gemini-2.5-flash` では 87.0% から `two_stage` 93.0%、`cookbook` 91.0% に上がった（Jev の提案では 91.0%、89.0%）。`gemini-3.5-flash` では 98.0% から 97.0% に 1 件下がった（Jev の提案では 95.0%）。
- しきい値は調整用データで fit 0.70 / gap 0.00 に決まった。

### エージェントのスキル読み込みでの比較

[TypeSafe のクックブック](https://docs.typesafe.ai/cookbooks/skill_suggestion) と同じ手順で、Gemini のエージェントが最初の 1 応答で `skill_view` に渡したスキル名を記録した。提案ありでは、Gemini Decision 1 の提案結果を `<skill_relevance>` タグでシステムプロンプトの末尾に付ける。

- 間違ったスキルを読み込んだ割合: 正解ガイドがある依頼のうち、最初に読み込んだスキルが正解でない件数（読み込まなかった場合も含む）。
- 不要なスキルを読み込んだ割合: 該当なしの依頼のうち、1 件でもスキルを読み込んだ件数。

★ は「正解を提示」を除いた列ごとの最良値と、2 つの割合の合計が最小の構成。実行ごとに付ける。単独と正解提示の行は Jev の Tip と同じ読み込み結果。

#### 難易度：低

| 実行 | 構成 | 間違ったスキルを読み込んだ割合（候補あり 120 件） | 不要なスキルを読み込んだ割合（候補なし 30 件） |
| --- | --- | ---: | ---: |
| `LOGIC=cookbook` | `gemini-3.5-flash` 単独 ★ | 1.7% | 6.7% ★ |
| `LOGIC=cookbook` | `gemini-3.5-flash` ＋ Gemini Decision 1 の候補提案 | 0.8% ★ | 16.7% |
| `LOGIC=cookbook` | `gemini-3.5-flash` ＋ 正解を提示（上限） | 0.0% | 3.3% |
| `LOGIC=two_stage` | `gemini-3.5-flash` 単独 | 1.7% | 6.7% |
| `LOGIC=two_stage` | `gemini-3.5-flash` ＋ Gemini Decision 1 の候補提案 ★ | 0.0% ★ | 3.3% ★ |
| `LOGIC=two_stage` | `gemini-3.5-flash` ＋ 正解を提示（上限） | 0.0% | 0.0% |
| `LOGIC=cookbook` | `gemini-2.5-flash` 単独 ★ | 2.5% | 0.0% ★ |
| `LOGIC=cookbook` | `gemini-2.5-flash` ＋ Gemini Decision 1 の候補提案 | 0.8% ★ | 10.0% |
| `LOGIC=cookbook` | `gemini-2.5-flash` ＋ 正解を提示（上限） | 0.0% | 0.0% |
| `LOGIC=two_stage` | `gemini-2.5-flash` 単独 | 2.5% | 0.0% ★ |
| `LOGIC=two_stage` | `gemini-2.5-flash` ＋ Gemini Decision 1 の候補提案 ★ | 0.8% ★ | 0.0% ★ |
| `LOGIC=two_stage` | `gemini-2.5-flash` ＋ 正解を提示（上限） | 0.0% | 0.0% |

- `two_stage` の提案は、どちらのモデルでも誤読み込みを減らし、不要な読み込みも増やさなかった。
- `cookbook` の提案は誤読み込みを減らしたが、該当なしの依頼で提案した 5 件のうち、エージェントが従った分だけ不要な読み込みが増えた。
- Gemini Decision 1 の提案にかかった時間の中央値は、`cookbook` が約 335 ms、`two_stage` が約 370 ms。

#### 難易度：高

| 実行 | 構成 | 間違ったスキルを読み込んだ割合（候補あり 120 件） | 不要なスキルを読み込んだ割合（候補なし 80 件） |
| --- | --- | ---: | ---: |
| `LOGIC=cookbook` | `gemini-3.5-flash` 単独 ★ | 2.5% | 25.0% ★ |
| `LOGIC=cookbook` | `gemini-3.5-flash` ＋ Gemini Decision 1 の候補提案 | 1.7% ★ | 26.2% |
| `LOGIC=cookbook` | `gemini-3.5-flash` ＋ 正解を提示（上限） | 0.0% | 13.8% |
| `LOGIC=two_stage` | `gemini-3.5-flash` 単独 | 4.2% | 28.7% |
| `LOGIC=two_stage` | `gemini-3.5-flash` ＋ Gemini Decision 1 の候補提案 ★ | 1.7% ★ | 13.8% ★ |
| `LOGIC=two_stage` | `gemini-3.5-flash` ＋ 正解を提示（上限） | 0.8% | 16.2% |
| `LOGIC=cookbook` | `gemini-2.5-flash` 単独 | 3.3% | 43.8% |
| `LOGIC=cookbook` | `gemini-2.5-flash` ＋ Gemini Decision 1 の候補提案 ★ | 0.8% ★ | 22.5% ★ |
| `LOGIC=cookbook` | `gemini-2.5-flash` ＋ 正解を提示（上限） | 0.0% | 16.2% |
| `LOGIC=two_stage` | `gemini-2.5-flash` 単独 | 0.8% ★ | 43.8% |
| `LOGIC=two_stage` | `gemini-2.5-flash` ＋ Gemini Decision 1 の候補提案 ★ | 0.8% ★ | 18.8% ★ |
| `LOGIC=two_stage` | `gemini-2.5-flash` ＋ 正解を提示（上限） | 0.0% | 12.5% |
| `LOGIC=cookbook` | `gemini-2.5-flash-lite` 単独 | 56.7% | 2.5% ★ |
| `LOGIC=cookbook` | `gemini-2.5-flash-lite` ＋ Gemini Decision 1 の候補提案 ★ | 23.3% ★ | 6.2% |
| `LOGIC=cookbook` | `gemini-2.5-flash-lite` ＋ 正解を提示（上限） | 21.7% | 5.0% |
| `LOGIC=two_stage` | `gemini-2.5-flash-lite` 単独 | 56.7% | 2.5% ★ |
| `LOGIC=two_stage` | `gemini-2.5-flash-lite` ＋ Gemini Decision 1 の候補提案 ★ | 22.5% ★ | 6.2% |
| `LOGIC=two_stage` | `gemini-2.5-flash-lite` ＋ 正解を提示（上限） | 21.7% | 5.0% |

- `gemini-2.5-flash-lite` では、クックブック（Claude Haiku 4.5 で 15.7% → 7.9%）と同じく、提案で誤読み込みが半分以下になった（56.7% → 22.5〜23.3%）。正解を提示した上限 21.7% にほぼ届いた。
- `gemini-2.5-flash` では、一般的な質問での不要な読み込みが 43.8% から 18.8〜22.5% に減り、誤読み込みも増えなかった。Jev の提案では `cookbook` で 31.2% までしか減らず、誤読み込みが 1 件増えていた。
- `gemini-3.5-flash` では、`two_stage` の提案で不要な読み込みが 28.7% → 13.8% に減った。単独でほぼ誤らないモデルでも、該当なしの判定を補える。
- エージェント単独の値は、同じ設定でも実行ごとに 1〜3 件の差がある。比較は同じ実行の中で行う。

### API コストの比較

単価は 2026-12-10 時点の公式料金ページの Standard 料金（100 万トークンあたり）。

| モデル | 入力 | 出力 |
| --- | ---: | ---: |
| `gemini-embedding-2` | 0.20 USD | — |
| `gemini-3.6-flash`（`gemini-3.5-flash` の振り替え先） | 0.75 USD | 3.75 USD（思考トークンを含む） |
| `gemini-3.5-flash-lite`（`gemini-2.5-flash` の振り替え先） | 0.30 USD | 2.50 USD（思考トークンを含む） |
| TypeSafe Jev 1.14（`jev-1.14.0`） | 0.042 USD | 無料 |
| Gemini Decision 1（`gemini-decision-1`） | 0.10 USD | 出力トークンなし |

`gemini-3.6-flash` の単価は 2026-12-31 までの値で、2027-01-01 から入力 1.50 USD・出力 7.50 USD になる。Gemini の各モデルと Gemini Decision 1 には Google AI Studio の無料枠がある。

評価用データの先頭 20 件で実際に API を呼び、応答の使用量（Gemini は `usageMetadata`、Jev と Gemini Decision 1 は `usage`）からトークン数の平均を求めた。トークン数は「入力 / 出力（思考を含む）」で、判断モデルは入力のみ。1,000 件あたり費用は、平均トークン数 × 単価で計算した。スキル説明の埋め込み（初回のみ）と、エージェント本体の LLM 呼び出しは含めない。★ は列ごとの最小。

| 方式 | Gemini のモデル（実際の処理モデル） | トークン数（難易度低） | トークン数（難易度高） | 1,000 件あたり費用（難易度低） | 1,000 件あたり費用（難易度高） |
| --- | --- | ---: | ---: | ---: | ---: |
| 埋め込みのみ | — | 11 | 16 | 0.002 USD ★ | 0.003 USD ★ |
| 埋め込み → Gemini（Progressive disclosure） | `gemini-3.5-flash`（`gemini-3.6-flash`） | 241 / 10 | 237 / 11 | 0.220 USD | 0.222 USD |
| 埋め込み → Gemini（Progressive disclosure） | `gemini-2.5-flash`（`gemini-3.5-flash-lite`） | 241 / 15 | 237 / 14 | 0.112 USD | 0.109 USD |
| Gemini（全件） | `gemini-3.5-flash`（`gemini-3.6-flash`） | 1,109 / 20 | 3,415 / 87 | 0.907 USD | 2.888 USD |
| Gemini（全件） | `gemini-2.5-flash`（`gemini-3.5-flash-lite`） | 1,109 / 13 | 3,415 / 37 | 0.365 USD | 1.117 USD |
| Gemini（全件）＋ Gemini Decision 1 の候補提案（two_stage） | `gemini-3.5-flash`（`gemini-3.6-flash`） | 1,144 / 14 | 3,450 / 68 | 0.994 USD | 3.013 USD |
| Gemini（全件）＋ Gemini Decision 1 の候補提案（two_stage） | `gemini-2.5-flash`（`gemini-3.5-flash-lite`） | 1,144 / 12 | 3,450 / 13 | 0.457 USD | 1.238 USD |
| Gemini（全件）＋ Gemini Decision 1 の候補提案（cookbook） | `gemini-3.5-flash`（`gemini-3.6-flash`） | 1,144 / 14 | 3,450 / 68 | 1.030 USD | 3.046 USD |
| Gemini（全件）＋ Gemini Decision 1 の候補提案（cookbook） | `gemini-2.5-flash`（`gemini-3.5-flash-lite`） | 1,144 / 12 | 3,450 / 13 | 0.493 USD | 1.271 USD |
| Gemini Decision 1 の 2 段方式 | — | 837 | 1,705 | 0.084 USD | 0.171 USD |
| 埋め込み → Gemini Decision 1（Progressive disclosure） | — | 507 | 512 | 0.053 USD | 0.054 USD |
| Gemini Decision 1 の `cookbook` 方式（提案のみ） | — | 1,195 | 2,034 | 0.119 USD | 0.203 USD |

- Gemini Decision 1 の 2 段方式は、難易度高で 1,000 件あたり 0.171 USD。Gemini（全件）の約 17 分の 1（`gemini-3.6-flash`、2.888 USD）、約 7 分の 1（`gemini-3.5-flash-lite`、1.117 USD）だった。候補が多いほど Gemini はプロンプトが長くなり、費用の差が広がる。
- クックブックと同じく Gemini Decision 1 の提案を Gemini（全件）に添えると、難易度高では費用が 4〜14% 増える（0.12〜0.16 USD 増）。
- [Jev の Tip](../79/) の 2 段方式（0.133 USD）より約 3 割高い。Gemini Decision 1 は同じ内容でトークン数が Jev の約半分だが、単価が約 2.4 倍のため。正解率は Gemini Decision 1 が 10 ポイント高い（95.0% と 85.0%）。
- 埋め込みで 5 件に絞ってから Gemini Decision 1 に渡す Progressive disclosure は 0.054 USD で、正解率は 2 段方式と同じ 95.0%。精度と費用の釣り合いが最も良い。

## 🛠️ 開発者向け情報

- [`run.py`](run.py) が実行エントリーポイント。`make run` の出力は JSON。Gemini Decisions API の `input` は文字列で渡すため、依頼文と候補の説明は JSON 文字列にしている。質問 ID は `[A-Za-z0-9_-]` の 1〜64 文字に制限されるため、クックブックの `gate::…` と `fits::…` は `gate__…` と `fits__…` にした。
- [`Makefile`](Makefile) で `make setup`、`make install`、`make run` を管理する。`make setup` は既存の `.env` を保持する。
- [`evaluate.py`](evaluate.py) が 8 方式の比較と、`--agent` 指定時のエージェントの読み込みの比較。`make evaluate` は評価用データの集計を Markdown の表で出力し、API の応答を [`results/raw.jsonl`](results/raw.jsonl)（`DATASET=hard` は [`results/hard/raw.jsonl`](results/hard/raw.jsonl)）に保存する。「Gemini（全件）＋ Gemini Decision 1 の候補提案」の提案は、エージェント評価の保存結果（`results/agent_{logic}.jsonl`）があれば使い回す。
- [`data/skills.json`](data/skills.json) がガイド 30 件、[`data/cases.jsonl`](data/cases.jsonl) が問い合わせ 150 件（`split` が `dev` はしきい値調整用、`test` は評価用）。難易度高は [`data/hard/skills.json`](data/hard/skills.json)（100 件、`category` 付き）と [`data/hard/cases.jsonl`](data/hard/cases.jsonl)（200 件）。
- [`pyproject.toml`](pyproject.toml) と [`uv.lock`](uv.lock) で Python 環境を管理する。設定項目は [`.env.example`](.env.example) を参照。

## 🔗 参考サイト

- [Gemini Decisions API のドキュメント](https://aistudio.google.com/docs/decisions-api)
- [Gemini Decisions API の公式発表](https://blog.google/innovation-and-ai/technology/developers-tools/gemini-decisions-api/)
- [Google Codelabs の Jev と Gemini Decisions の比較](https://codelabs.developers.google.com/codelabs/discriminative-models)
- [TypeSafe AI の Skill suggestion クックブック](https://docs.typesafe.ai/cookbooks/skill_suggestion)
- [Gemini API の Embeddings](https://aistudio.google.com/docs/embeddings)
- [Gemini API の構造化出力](https://aistudio.google.com/docs/structured-output)
- [Anthropic の Agent Skills（Progressive disclosure）](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview)
- [Gemini API の料金](https://aistudio.google.com/docs/pricing)
- [TypeSafe AI のモデルと料金](https://docs.typesafe.ai/models)
