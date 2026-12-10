# TypeSafe AI の Jev を使用し、AI Agent のスキル選択の精度や処理時間を向上させる

スキル選択を、回答生成とは独立した判断として取り出す。例題では業務 SaaS のサポートを想定した 30 件のガイド（請求書の内訳、二段階認証、Slack 連携など）を候補にし、該当ガイドがあるときだけエージェントに提案する。ここでは実装する判断フローと、日本語の問い合わせで埋め込みモデルによる Progressive disclosure や生成 LLM と比べる手順を扱う。評価データは、30 スキル・150 件の難易度低と、TypeSafe のクックブック相当に難しくした 100 スキル・200 件の難易度高の 2 種類。API の呼び出し方は [Jev API の Tip](../77/)、ローカル実行は [saihai の Tip](../78/) を参照。

## 📑 目次

- [アーキテクチャ](#-アーキテクチャ)
- [適用範囲](#-適用範囲)
- [使用方法](#-使用方法)
    - [サンプルを実行する](#サンプルを実行する)
    - [スキル選択を実装する](#スキル選択を実装する)
    - [日本語データで評価する](#日本語データで評価する)
- [実行結果](#-実行結果)
    - [方式比較（難易度：低）](#方式比較難易度低)
    - [方式比較（難易度：高）](#方式比較難易度高)
    - [エージェントのスキル読み込みでの比較](#エージェントのスキル読み込みでの比較)
        - [難易度：低](#難易度低)
        - [難易度：高](#難易度高)
    - [API コストの比較](#api-コストの比較)
    - [公表結果](#公表結果)
        - [スキル選択](#スキル選択)
        - [エージェントの進行・完了判定](#エージェントの進行完了判定)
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
    cd nlp_processing/79
    make setup
    make install
    ```

1. `.env` の `TYPESAFE_API_KEY` に TypeSafe API キーを設定する。`JEV_MIN_FIT` は提案に必要な適合確率、`JEV_MIN_GAP` は上位 2 件の差。既定値はそれぞれ `0.70` と `0.15`。`make evaluate` で API を呼び直す場合は、埋め込みモデルと Gemini 用に `GEMINI_API_KEY` も設定する。キーは [Google AI Studio](https://aistudio.google.com/app/apikey) で発行できる。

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

1. 日本語の問い合わせ 150 件で、埋め込みモデル・生成 LLM・Jev の 8 方式を比較する。Jev の提案を Gemini に添えて最終判断を任せる、クックブックと同じ構成も含む。

    ```bash
    make evaluate
    make evaluate ARGS=--refresh
    ```

    既定では保存済みの API 応答（[`results/raw.jsonl`](results/raw.jsonl)）から集計するため、API キーなしで結果を再現できる。`ARGS=--refresh` を付けると全方式の API を呼び直す。所要時間は 4 並列で約 3 分。

    評価データは `DATASET` で切り替える。既定の `easy` は 30 スキル・150 件（難易度低）、`hard` は 100 スキル・200 件（クックブック相当の難易度高）。`make run` と `make evaluate-agent` でも同じく指定できる。

    ```bash
    make evaluate DATASET=hard
    ```

1. クックブックと同じく、Gemini のエージェントが実際に読み込んだスキルで、Jev の提案なし・あり・正解を提示した場合を比べる。Jev の方式は `LOGIC` で選ぶ。

    ```bash
    make evaluate-agent LOGIC=cookbook
    make evaluate-agent LOGIC=two_stage
    ```

    Gemini のモデルは `MODEL` で切り替える（既定は `gemini-3.5-flash`）。既定以外のモデルでは、埋め込みと Jev の結果は既定モデルの保存結果を使い回し、Gemini を使う部分だけを呼び直す。結果は `results/<モデル名>/`（`DATASET=hard` は `results/hard/<モデル名>/`）に保存する。`make evaluate` でも同じく指定できる。

    ```bash
    make evaluate-agent DATASET=hard MODEL=gemini-2.5-flash LOGIC=cookbook
    ```

    保存済みの結果は [`results/agent_cookbook.jsonl`](results/agent_cookbook.jsonl) と [`results/agent_two_stage.jsonl`](results/agent_two_stage.jsonl)（`DATASET=hard` は [`results/hard/`](results/hard/) 配下）。呼び直す場合は `ARGS=--refresh` を付ける。

### スキル選択を実装する

1. アプリでこのユーザーが参照できるスキルを取り出す。ID、短い説明、使う条件を用意する。例では [`data/skills.json`](data/skills.json) に、`invoice_breakdown`（請求書の内訳）、`screen_error`（画面の不具合）、`usage_report`（利用状況レポート）など 30 件を定義している。候補が 0 件なら提案を見送り、1 件なら順位付けを省いて適合性確認に進む。候補上限を超えるカタログは、埋め込み検索やカテゴリで先に絞る。
1. 依頼文と候補を `choice` に渡す。`criteria` は固定 ID と説明のマップにする。`answers.<質問ID>.probabilities` から上位 3 件までを抽出する。たとえば「先月の請求書の内訳を確認したい」は、ID が `invoice_breakdown` のガイドを期待する。
1. 別のリクエストで上位候補を確認する。候補の詳しい説明と依頼文を `state` に含め、候補ごとに「このガイドの使用条件を満たし、依頼への回答に役立つか」を `noul` で問う。合格した候補のうち `noul` が最大の 1 件を提案する。上位 2 件が拮抗する場合や、合格候補がない場合は見送る。第 1 段の `choice` は候補内の順位に使い、第 2 段で該当なしを扱う。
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
1. 現行の選択処理、Jev の `choice` のみ、`choice` と `noul` の 2 段方式を同じ依頼・カタログで比べる。埋め込み検索で候補を絞る Progressive disclosure を前段に使うなら、正解候補が上位 k 件に残る割合も測る。後段では前段で落とした候補を拾えない。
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

### 方式比較（難易度：低）

[`data/cases.jsonl`](data/cases.jsonl) の架空の問い合わせ 150 件（ガイドごとに 4 件の計 120 件と、該当なし 30 件）で 8 方式を比較した。似たガイド同士の境界例（「データの書き出しを押すと画面が真っ白になる」は `data_export` ではなく `screen_error`）や、機能要望・雑談などの該当なしを含む。半数の 75 件でしきい値を決め、残り 75 件で評価した（2026-12-09 実測、`gemini-2.5-flash` の行は 2026-12-10 実測）。

| 方式 | 構成 |
| --- | --- |
| 埋め込みのみ | `gemini-embedding-2` で依頼とガイド説明の類似度を求め、最上位が類似度しきい値以上なら提案 |
| 埋め込み → Gemini（Progressive disclosure） | 埋め込みの上位 5 件のガイド説明だけを `gemini-3.5-flash` に見せ、1 件または `none` を構造化出力で選ばせる |
| Gemini（全件） | 30 件すべてのガイド説明を `gemini-3.5-flash` に見せて選ばせる |
| Gemini（全件）＋ Jev の候補提案 | クックブックと同じく、Jev の提案（`LOGIC=two_stage` または `cookbook`）を `<skill_relevance>` でプロンプトに添え、最終判断は `gemini-3.5-flash` が行う。提案はエージェント評価と同じもの |
| Jev の Choice のみ | 30 件を `choice` に渡し、先頭候補をそのまま採用 |
| Jev の 2 段方式 | 30 件の `choice` 上位 3 件を `noul` で再判定し、しきい値で提案または見送り |
| 埋め込み → Jev（Progressive disclosure） | 埋め込みの上位 5 件だけを Jev の 2 段方式に渡す |

| 方式 | Gemini のモデル | しきい値 | 正解率 | 選択再現率 | 誤提案率 | 不要提案率 | 遅延 p50 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 埋め込みのみ | — | 類似度 0.63 | 90.7% | 90.0% | 3.6% | 6.7% | 142 ms |
| 埋め込み → Gemini（Progressive disclosure） | `gemini-3.5-flash` | — | 98.7% ★ | 98.3% | 1.7% | 0.0% ★ | 746 ms |
| 埋め込み → Gemini（Progressive disclosure） | `gemini-2.5-flash` | — | 97.3% | 98.3% | 3.3% | 6.7% | 667 ms |
| Gemini（全件） | `gemini-3.5-flash` | — | 98.7% ★ | 98.3% | 1.7% | 0.0% ★ | 587 ms |
| Gemini（全件） | `gemini-2.5-flash` | — | 97.3% | 98.3% | 3.3% | 6.7% | 511 ms |
| Gemini（全件）＋ Jev の候補提案（two_stage） | `gemini-3.5-flash` | — | 98.7% ★ | 98.3% | 1.7% | 0.0% ★ | 1,002 ms |
| Gemini（全件）＋ Jev の候補提案（two_stage） | `gemini-2.5-flash` | — | 98.7% ★ | 98.3% | 1.7% | 0.0% ★ | 697 ms |
| Gemini（全件）＋ Jev の候補提案（cookbook） | `gemini-3.5-flash` | — | 98.7% ★ | 98.3% | 1.7% | 0.0% ★ | 1,010 ms |
| Gemini（全件）＋ Jev の候補提案（cookbook） | `gemini-2.5-flash` | — | 98.7% ★ | 100.0% ★ | 1.6% | 6.7% | 715 ms |
| Jev の Choice のみ | — | — | 78.7% | 98.3% | 21.3% | 100.0% | 105 ms ★ |
| Jev の 2 段方式 ★ | — | fit 0.30 / gap 0.25 | 98.7% ★ | 98.3% | 0.0% ★ | 0.0% ★ | 207 ms |
| 埋め込み → Jev（Progressive disclosure） | — | fit 0.30 / gap 0.20 | 97.3% | 96.7% | 0.0% ★ | 0.0% ★ | 354 ms |

★ は列ごとの最良値と、正解率が最も高く同率なら遅延が短い方式。正解率は「該当なし」を正しく見送った件数も含む。遅延は 4 並列で計測した 1 件あたりの中央値で、Progressive disclosure は埋め込みの呼び出しを含む。費用は計測していない。

- 生成 LLM と Jev の 2 段方式の正解率は同じ 98.7%（75 件中 74 件）。誤ったのはどれも「解約後にデータは何日間保管されますか」（正解ラベルは `data_deletion`）で、`cancellation` の説明にも「解約後のデータの扱い」が含まれるため、ラベル自体が曖昧なケース。この件数では精度の優劣は判断できない。
- Gemini は `gemini-3.5-flash` と `gemini-2.5-flash` の 2 パターンで測った。Gemini のモデル ID は API 側で自動的に振り替えられており、`gemini-3.5-flash` は `gemini-3.6-flash`、`gemini-2.5-flash` は `gemini-3.5-flash-lite` が処理した（2026-12-10 に応答の `modelVersion` で確認。`gemini-2.5-flash` の振り替えは 2026-12-01 から）。`gemini-2.5-flash-lite` は振り替えなし。表のモデル名は API に指定した ID で示す。
- クックブックと同じく Jev の提案を Gemini（全件）に添えると、`gemini-3.5-flash` では結果が 1 件も変わらなかった。`gemini-2.5-flash` では正解率が 97.3% から 98.7% に上がり、該当なしで提案した 2 件を Jev の提案（`two_stage`）が取りやめさせた。遅延は Jev の呼び出しの分だけ増えた。
- 違いが大きいのは遅延で、Jev の 2 段方式は Gemini（全件）の約 3 分の 1 だった。Jev は誤ったガイドを 1 件も提案せず、迷う依頼は見送った。
- 埋め込みのみでは、正解ガイドがある依頼の 10% を見送り、該当なしの 6.7% で関係のないガイドを提案した。類似度しきい値だけでは「話題が近い」と「依頼に答えられる」を区別しにくい。
- Jev の `choice` のみは必ずどれかの候補を返すため、該当なしの依頼をすべて取りこぼした。該当なしは第 2 段の `noul` で扱う。
- 30 件程度のカタログでは、埋め込みで上位 5 件に絞っても正解ガイドが 100% 残った。一方で精度は改善せず、埋め込みの呼び出しの分だけ遅延が増えた。Progressive disclosure の利点（プロンプト長と候補上限の回避）は、カタログが大きい場合に効く。
- Jev の既定しきい値（`JEV_MIN_FIT=0.70`、`JEV_MIN_GAP=0.15`）では、2 段方式は正解率 92.0%、誤提案率 0.0% だった。誤提案を避けて見送りが増えるので、調整用データでしきい値を決める。

### 方式比較（難易度：高）

クックブックで単独の誤りが多かった要因に合わせて、[`data/hard/`](data/hard/) に難しいデータを用意した。難易度低の 30 スキルはそのまま含めている。

| 項目 | 難易度：低 | 難易度：高 |
| --- | --- | --- |
| スキル数 | 30 件 | 100 件。15 カテゴリに分けて一覧を階層化し、`usage_based_billing` と `invoice_breakdown`、`teams_integration` と `slack_integration` など紛らわしいスキルを含める |
| 依頼 | 150 件（正解あり 120 件・該当なし 30 件） | 200 件（正解あり 120 件・該当なし 80 件） |
| 依頼の書き方 | スキルの概要に近い言い回し | スキル名の語を避けた遠回しな言い方（「新しいスマホに変えたら、ログイン時の6桁の数字が出なくなった」など） |
| 該当なし | 雑談や機能要望など明らかに無関係なもの | 雑談 30 件に加え、スキルの話題に近い一般的な技術質問 25 件（「SAML と OAuth の違いを一般論として教えて」など）と、一覧にない具体的な作業 25 件（「Chatwork に更新を通知したい」など） |
| エージェントのツール | `skill_view`、`web_search` | 左記に加え、スキルを読まずに対応できる `search_help_center`、`get_account_info`、`create_support_ticket` |

半数の 100 件でしきい値を決め、残り 100 件で評価した（2026-12-09 実測、`gemini-2.5-flash` の行は 2026-12-10 実測）。Gemini（全件）では候補が 100 件になり、構造化出力の enum に収まらないため、スキル名を文字列で受け取る。

| 方式 | Gemini のモデル | しきい値 | 正解率 | 選択再現率 | 誤提案率 | 不要提案率 | 遅延 p50 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 埋め込みのみ | — | 類似度 0.69 | 88.0% | 88.3% | 14.5% | 12.5% | 125 ms |
| 埋め込み → Gemini（Progressive disclosure） | `gemini-3.5-flash` | — | 89.0% | 98.3% | 15.7% | 25.0% | 883 ms |
| 埋め込み → Gemini（Progressive disclosure） | `gemini-2.5-flash` | — | 81.0% | 95.0% | 25.0% | 40.0% | 626 ms |
| Gemini（全件） ★ | `gemini-3.5-flash` | — | 98.0% ★ | 100.0% ★ | 3.2% ★ | 5.0% ★ | 1,209 ms |
| Gemini（全件） | `gemini-2.5-flash` | — | 87.0% | 100.0% ★ | 17.8% | 32.5% | 535 ms |
| Gemini（全件）＋ Jev の候補提案（two_stage） | `gemini-3.5-flash` | — | 95.0% | 100.0% ★ | 7.7% | 12.5% | 1,231 ms |
| Gemini（全件）＋ Jev の候補提案（two_stage） | `gemini-2.5-flash` | — | 91.0% | 100.0% ★ | 13.0% | 22.5% | 712 ms |
| Gemini（全件）＋ Jev の候補提案（cookbook） | `gemini-3.5-flash` | — | 95.0% | 96.7% | 7.9% | 7.5% | 1,299 ms |
| Gemini（全件）＋ Jev の候補提案（cookbook） | `gemini-2.5-flash` | — | 89.0% | 95.0% | 16.2% | 20.0% | 715 ms |
| Jev の Choice のみ | — | — | 59.0% | 98.3% | 41.0% | 100.0% | 112 ms ★ |
| Jev の 2 段方式 | — | fit 0.50 / gap 0.10 | 85.0% | 96.7% | 19.4% | 32.5% | 218 ms |
| 埋め込み → Jev（Progressive disclosure） | — | fit 0.55 / gap 0.00 | 86.0% | 96.7% | 18.3% | 30.0% | 345 ms |

- 難易度高では、100 件すべての説明を見せた Gemini が最良（正解率 98.0%）だった。誤りは「API のレート制限は一般的に何のためにあるの？」など一般的な技術質問 2 件だけ。
- Gemini のモデルで、Jev の提案の効果は逆になった。`gemini-2.5-flash` では提案で正解率が上がり（87.0% → `two_stage` 91.0%、`cookbook` 89.0%）、`gemini-3.5-flash` では下がった（98.0% → 95.0%）。Gemini 単独が誤るほど、提案が直せる余地が大きい。
- `gemini-2.5-flash` 単独の誤りは、多くが一般的な技術質問へのスキル提案だった（不要提案率 32.5%）。`two_stage` の提案では改善 5 件・悪化 1 件で、「REST API と GraphQL の違い」で `api_reference`、「ブラウザのキャッシュとは何ですか」で `browser_support` を選んでいたのを、Jev が「関連スキルなし」と伝えて取りやめさせた。`cookbook` の提案では改善 6 件・悪化 4 件で、悪化は似たスキルの取り違え（`license_add` ではなく `user_invite` など）だった。
- `gemini-3.5-flash` では、Jev の提案を Gemini（全件）に添えると正解率は 98.0% から 95.0% に下がった。Gemini 単独で正しかった判断を、提案が上書きした。
  - `two_stage` の提案: 変化は悪化 3 件・改善 0 件。該当なしの「消費税の軽減税率とは何ですか」で `tax_rate_question`、「Chatwork に更新を通知したい」で `webhook_setup`、「名刺をスキャンして顧客を登録したい」で `customer_record` を提案し、Gemini が従った。
  - `cookbook` の提案: 変化は悪化 4 件・改善 1 件。似たスキルの取り違え（「経理チームには請求画面だけ触れるようにしたい」で `role_permission` ではなく `custom_role`、「スプレッドシートの名簿をまとめて登録したい」で `data_import` ではなく `bulk_user_import`）と、一覧にない作業への提案（「Zoom の録画を自動で取り込みたい」で `zapier_integration` など）に従った。改善は「ISMS と SOC 2 の違いを教えて」で、Jev が「関連スキルなし」と伝え、Gemini 単独の `security_document` を取りやめた。
  - 悪化した依頼の一部（`webhook_setup`、`customer_record`、`bulk_user_import`）は、提案されたスキルでも対応できなくはなく、ラベルの境界にある。
  - クックブックで提案が効いたのは、単独の Claude Haiku 4.5 が 15.7% 誤る条件だった。今回の Gemini（全件）は単独で 3.2% しか誤らず、提案が直せる余地より、正しい判断を上書きする害の方が大きかった。
- Jev の 2 段方式は 85.0% に下がった。誤りの多くは該当なしの依頼で、不要提案率は 32.5%。「消費税の軽減税率とは何ですか」で `tax_rate_question`、「会議室を予約したい」で `calendar_integration` など、話題の近いスキルを提案した。第 2 段の `noul` は「依頼に役立つか」を問うため、話題が近いと値が高くなる。
- 調整用データで決めたしきい値より、既定値（`JEV_MIN_FIT=0.70`、`JEV_MIN_GAP=0.15`）の方が評価用データで良かった（正解率 89.0%、不要提案率 15.0%）。100 件の調整データでは、しきい値が調整用データに過適合しうる。
- 埋め込みで上位 5 件に絞る Progressive disclosure は、100 スキルでも正解ガイドが 100% 残った。一方で Gemini に見せる候補を 5 件に絞ると、不要提案率が 5.0% から 25.0% に上がった。近い候補だけが並ぶと「該当なし」を選びにくくなる。
- 遅延は Jev の 2 段方式が 218 ms、Gemini（全件）が 1,209 ms で、Jev は約 5 分の 1 だった。

### エージェントのスキル読み込みでの比較

[TypeSafe のクックブック](https://docs.typesafe.ai/cookbooks/skill_suggestion) と同じ手順で評価した。エージェント（Claude Haiku 4.5 の代わりに `gemini-3.5-flash`、`gemini-2.5-flash`、`gemini-2.5-flash-lite`）のシステムプロンプトにスキル名と概要の一覧を置き、`skill_view(name)` と `web_search` をツールとして渡す。最初の 1 応答で `skill_view` に渡したスキル名を記録する。Jev の候補提案ありでは、提案結果を `<skill_relevance>` タグでシステムプロンプトの末尾に付ける。提案なしの場合も「関連するスキルは見当たらない」と伝える。

- 間違ったスキルを読み込んだ割合: 正解ガイドがある依頼のうち、最初に読み込んだスキルが正解でない件数（読み込まなかった場合も含む）。
- 不要なスキルを読み込んだ割合: 該当なしの依頼のうち、1 件でもスキルを読み込んだ件数。

★ は「正解を提示」を除いた列ごとの最良値と、2 つの割合の合計が最小の構成。エージェントのモデルごと（難易度高は実行ごと）に付ける。

#### 難易度：低

30 スキル・150 件の結果は次の通り（`gemini-3.5-flash` は 2026-12-09、`gemini-2.5-flash` は 2026-12-10 実測）。

| Jev の方式 | 構成 | 間違ったスキルを読み込んだ割合（候補あり 120 件） | 不要なスキルを読み込んだ割合（候補なし 30 件） |
| --- | --- | ---: | ---: |
| — | `gemini-3.5-flash` 単独 | 1.7% | 6.7% ★ |
| `cookbook` | `gemini-3.5-flash` ＋ Jev の候補提案 ★ | 0.0% ★ | 6.7% ★ |
| `two_stage` | `gemini-3.5-flash` ＋ Jev の候補提案 ★ | 0.0% ★ | 6.7% ★ |
| — | `gemini-3.5-flash` ＋ 正解を提示（上限） | 0.0% | 0.0%〜3.3% |
| — | `gemini-2.5-flash` 単独 | 2.5% | 0.0% ★ |
| `cookbook` | `gemini-2.5-flash` ＋ Jev の候補提案 | 0.0% ★ | 6.7% |
| `two_stage` | `gemini-2.5-flash` ＋ Jev の候補提案 ★ | 0.0% ★ | 0.0% ★ |
| — | `gemini-2.5-flash` ＋ 正解を提示（上限） | 0.0% | 0.0% |

`gemini-3.5-flash` 単独の行は 2 回の実行で同じ値だった（`gemini-2.5-flash` も同じ）。上限の行は実行ごとに 1 件差があったため範囲で示す。Jev の提案にかかった時間の中央値は、どちらの方式も約 210 ms。

- Jev の提案で直ったのは、エージェント単独では先頭に誤ったスキルを読み込んだ 2 件。「スマホを機種変更したら認証コードが受け取れなくなった」で `login_trouble` を `mfa_setup` より先に読み込んだ例や、「解約したら登録したデータはどうなりますか」で `data_deletion` を先に読み込んだ例がある。
- 不要な読み込みは減らなかった。「社内の会議室を予約したい」で `calendar_integration` を読み込むなど、Jev が「関連するスキルなし」と伝えてもエージェントが読み込んだ。
- Jev の提案単体の正解は、`cookbook` が 150 件中 147 件、`two_stage`（既定しきい値）が 141 件。`two_stage` は見送りが多いが、見送ってもエージェントは自分で正しいスキルを読み込んだため、読み込みの結果には影響しなかった。
- `gemini-2.5-flash` でも、Jev の提案で誤読み込みは 2.5%（3 件）→ 0.0% になった。`cookbook` の提案では、不要な読み込みが 0 件 → 2 件に増えた。
- クックブック（Claude Haiku 4.5、194 スキル）では誤読み込みが 15.7% → 7.9% に半減した。難易度低ではエージェント単独の誤りが 120 件中 2 件と少なく、改善の余地が小さかった。そこで次の難易度高のデータで同じ比較を行った。

#### 難易度：高

100 スキル・200 件（[方式比較（難易度：高）](#方式比較難易度高) と同じデータ）の結果は次の通り（`gemini-3.5-flash` は 2026-12-09、ほかは 2026-12-10 実測）。エージェントにはヘルプセンター検索などの競合ツールも渡している。同じ設定でもエージェント単独の結果が実行ごとに揺れたため、`LOGIC` ごとの実行を分けて示す。★ は実行ごとに付けている。

| 実行 | 構成 | 間違ったスキルを読み込んだ割合（候補あり 120 件） | 不要なスキルを読み込んだ割合（候補なし 80 件） |
| --- | --- | ---: | ---: |
| `LOGIC=cookbook` | `gemini-3.5-flash` 単独 ★ | 2.5% ★ | 25.0% ★ |
| `LOGIC=cookbook` | `gemini-3.5-flash` ＋ Jev の候補提案 | 3.3% | 27.5% |
| `LOGIC=cookbook` | `gemini-3.5-flash` ＋ 正解を提示（上限） | 0.0% | 13.8% |
| `LOGIC=two_stage` | `gemini-3.5-flash` 単独 | 4.2% | 28.7% |
| `LOGIC=two_stage` | `gemini-3.5-flash` ＋ Jev の候補提案 ★ | 1.7% ★ | 18.8% ★ |
| `LOGIC=two_stage` | `gemini-3.5-flash` ＋ 正解を提示（上限） | 0.8% | 16.2% |
| `LOGIC=cookbook` | `gemini-2.5-flash` 単独 | 3.3% ★ | 43.8% |
| `LOGIC=cookbook` | `gemini-2.5-flash` ＋ Jev の候補提案 ★ | 4.2% | 31.2% ★ |
| `LOGIC=cookbook` | `gemini-2.5-flash` ＋ 正解を提示（上限） | 0.0% | 16.2% |
| `LOGIC=two_stage` | `gemini-2.5-flash` 単独 | 0.8% ★ | 43.8% |
| `LOGIC=two_stage` | `gemini-2.5-flash` ＋ Jev の候補提案 ★ | 2.5% | 18.8% ★ |
| `LOGIC=two_stage` | `gemini-2.5-flash` ＋ 正解を提示（上限） | 0.0% | 12.5% |
| `LOGIC=cookbook` | `gemini-2.5-flash-lite` 単独 | 56.7% | 2.5% ★ |
| `LOGIC=cookbook` | `gemini-2.5-flash-lite` ＋ Jev の候補提案 ★ | 24.2% ★ | 6.2% |
| `LOGIC=cookbook` | `gemini-2.5-flash-lite` ＋ 正解を提示（上限） | 21.7% | 5.0% |
| `LOGIC=two_stage` | `gemini-2.5-flash-lite` 単独 | 56.7% | 2.5% ★ |
| `LOGIC=two_stage` | `gemini-2.5-flash-lite` ＋ Jev の候補提案 ★ | 26.7% ★ | 8.8% |
| `LOGIC=two_stage` | `gemini-2.5-flash-lite` ＋ 正解を提示（上限） | 21.7% | 5.0% |

- 難易度を上げると、`gemini-3.5-flash` 単独の不要な読み込みは 6.7% から 25.0〜28.7% に増え、クックブックの 14.0% を上回った。「KPI と KGI の違いは？」で `kpi_goal`、「暗号化とハッシュ化の違いは？」で `data_encryption` を読み込むなど、一般知識で答えられる質問でも関連スキルを読み込んだ。誤読み込みは 2.5〜4.2% で、クックブックの 15.7% より低いままだった。
- `two_stage` の提案では、不要な読み込みが 28.7% → 18.8%、誤読み込みが 4.2% → 1.7% に減った。「BI ツールとは何ですか」「MDM とは何の略ですか」などで Jev が「関連するスキルなし」と伝え、エージェントの読み込みを抑えた。
- `cookbook` の提案では、どちらの割合もわずかに悪化した。スキルが要る依頼かの判定を、一覧にない具体的な作業の多くが通過し、近いスキルを提案した（「Zoom の録画を自動で取り込みたい」で `zapier_integration`、「会議室を予約したい」で `calendar_integration` など）。エージェントはその提案に従って読み込んだ。似たスキルの取り違え（「派遣社員の方に今日からアクセスしてもらいたい」で `user_invite` ではなく `guest_access`）が、単独では正しかった読み込みを上書きした例もある。判定の質問は Hermes 向けの原文を業務 SaaS 向けに書き換えたもので、対象業務に合わせた調整が要る。
- エージェントを `gemini-2.5-flash-lite` にすると、クックブックと同じく Jev の提案で誤読み込みが大きく減った（56.7% → `cookbook` 24.2%、`two_stage` 26.7%）。正解を提示した上限 21.7% に近い。単独での誤りは、スキルを読み込まずに回答した 44 件と、別のスキルを読み込んだ 24 件。提案があると、正しいスキルを読み込むようになった。一方で不要な読み込みは 2.5% → 6.2〜8.8% にやや増えた。
- `gemini-2.5-flash` 単独は、正解のスキルはほぼ読み込めたが、一般的な技術質問でも関連スキルを読み込んだ（不要な読み込み 43.8%。「SAML と OAuth の違いを一般論として教えて」で `sso_setup` など）。Jev の提案で 18.8%（`two_stage`）、31.2%（`cookbook`）に減った。誤読み込みは 1 件ずつ増えた。
- クックブックのように Jev の提案が効くかは、エージェント単独の誤り方で決まる。単独で誤りが多いモデル（`gemini-2.5-flash-lite` の誤読み込み、`gemini-2.5-flash` の不要な読み込み）では大きく改善し、単独でほぼ誤らない `gemini-3.5-flash` では改善の余地がなかった。
- エージェント単独の値は、同じ設定でも実行ごとに誤読み込みで 2 件、不要な読み込みで 3 件の差があった。1〜3 件の差は揺れの範囲内として扱い、比較は同じ実行の中で行う。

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
| 埋め込み → Gemini（Progressive disclosure） | `gemini-3.5-flash`（`gemini-3.6-flash`） | 241 / 11 | 237 / 12 | 0.224 USD | 0.226 USD |
| 埋め込み → Gemini（Progressive disclosure） | `gemini-2.5-flash`（`gemini-3.5-flash-lite`） | 241 / 20 | 237 / 14 | 0.124 USD | 0.109 USD |
| Gemini（全件） | `gemini-3.5-flash`（`gemini-3.6-flash`） | 1,109 / 12 | 3,415 / 91 | 0.877 USD | 2.902 USD |
| Gemini（全件） | `gemini-2.5-flash`（`gemini-3.5-flash-lite`） | 1,109 / 12 | 3,415 / 41 | 0.363 USD | 1.127 USD |
| Gemini（全件）＋ Jev の候補提案（two_stage） | `gemini-3.5-flash`（`gemini-3.6-flash`） | 1,144 / 13 | 3,451 / 76 | 0.975 USD | 3.006 USD |
| Gemini（全件）＋ Jev の候補提案（two_stage） | `gemini-2.5-flash`（`gemini-3.5-flash-lite`） | 1,144 / 13 | 3,451 / 13 | 0.444 USD | 1.201 USD |
| Gemini（全件）＋ Jev の候補提案（cookbook） | `gemini-3.5-flash`（`gemini-3.6-flash`） | 1,144 / 13 | 3,451 / 76 | 0.992 USD | 3.022 USD |
| Gemini（全件）＋ Jev の候補提案（cookbook） | `gemini-2.5-flash`（`gemini-3.5-flash-lite`） | 1,144 / 13 | 3,451 / 13 | 0.460 USD | 1.217 USD |
| Jev の 2 段方式 | — | 1,636 | 3,172 | 0.069 USD | 0.133 USD |
| 埋め込み → Jev（Progressive disclosure） | — | 1,040 | 1,050 | 0.046 USD | 0.047 USD |
| Jev の `cookbook` 方式（提案のみ） | — | 2,018 | 3,548 | 0.085 USD | 0.149 USD |

- Jev の 2 段方式は、難易度高で 1,000 件あたり 0.133 USD。Gemini（全件）の約 22 分の 1（`gemini-3.6-flash`、2.902 USD）、約 8 分の 1（`gemini-3.5-flash-lite`、1.127 USD）だった。候補が多いほど Gemini はプロンプトが長くなり、費用の差が広がる。
- クックブックと同じく Jev の提案を Gemini（全件）に添えると、難易度高では費用が 4〜8% 増える（0.07〜0.12 USD 増）。
- 最も安いのは埋め込みのみ（0.003 USD）だが、正解率は 88.0% にとどまる。埋め込みで 5 件に絞ってから Jev に渡す Progressive disclosure は 0.047 USD で、正解率は 86.0%。
- Jev は Gemini Decision 1 より同じ内容でトークン数が約 2 倍に数えられるが、単価が約 4 割のため、2 段方式の費用は約 2 割安い（難易度高で 0.133 USD と 0.171 USD。[Gemini Decision 1 の Tip](../83/) を参照）。

### 公表結果

以下は Jev と従来方式を比較した公表結果。

#### スキル選択

TypeSafe は Hermes の 194 スキルと 452 件の依頼で比較した。Jev を加えた構成では、上位 3 候補の再判定結果を同じ Claude Haiku 4.5 に提示している。以下は [TypeSafe のクックブック](https://docs.typesafe.ai/cookbooks/skill_suggestion) の公表値。

| スキル選択の構成 | 間違ったスキルを読み込んだ割合（候補あり 280 件） | 不要なスキルを読み込んだ割合（候補なし 172 件） |
| --- | ---: | ---: |
| Claude Haiku 4.5 単独 | 15.7% | 14.0% |
| Claude Haiku 4.5 ＋ Jev 1.14 の候補提案 | 7.9% | 5.2% |

#### エージェントの進行・完了判定

Terminal-Bench 2.1 では、Claude Sonnet 5.5 を使うエージェントを固定し、制御方式を変えて 21 タスクで比較した（各方式 63 試行）。以下は [研究論文の表 1](https://arxiv.org/html/2610.24649v1#S4) の公表値。

| 追加の制御方式 | タスク成功率 | 1 試行あたり平均費用 | 1 試行あたり平均実行時間 |
| --- | ---: | ---: | ---: |
| 追加制御なし | 73.0% | 0.177 USD | 9.4 分 |
| 決定論ルール | 73.0% | 0.191 USD | 9.5 分 |
| 小型 LLM（Claude Haiku 5.5） | 76.2% | 0.213 USD | 10.9 分 |
| Jev 1.13 | 73.0% | 0.206 USD | 10.1 分 |

研究のタスク単位の費用比（表 2 の幾何平均）では、Jev は追加制御なしに対して 1.19 倍、小型 LLM に対して 0.81 倍だった。成功率の差は検出されなかった。スキル選択と進行・完了判定では目的も指標も異なるため、日本語の対象業務では[使用方法](#-使用方法)の手順で評価する。

## 🛠️ 開発者向け情報

- [`run.py`](run.py) が実行エントリーポイント。`make run` の出力は JSON。
- [`Makefile`](Makefile) で `make setup`、`make install`、`make run` を管理する。`make setup` は既存の `.env` を保持する。
- [`evaluate.py`](evaluate.py) が 8 方式の比較と、`--agent` 指定時のエージェントの読み込みの比較。`make evaluate` は評価用データの集計を Markdown の表で出力し、API の応答を [`results/raw.jsonl`](results/raw.jsonl)（`DATASET=hard` は [`results/hard/raw.jsonl`](results/hard/raw.jsonl)）に保存する。「Gemini（全件）＋ Jev の候補提案」の Jev の提案は、エージェント評価の保存結果（`results/agent_{logic}.jsonl`）があれば使い回す。
- [`data/skills.json`](data/skills.json) がガイド 30 件、[`data/cases.jsonl`](data/cases.jsonl) が問い合わせ 150 件（`split` が `dev` はしきい値調整用、`test` は評価用）。難易度高は [`data/hard/skills.json`](data/hard/skills.json)（100 件、`category` 付き）と [`data/hard/cases.jsonl`](data/hard/cases.jsonl)（200 件）。
- [`pyproject.toml`](pyproject.toml) と [`uv.lock`](uv.lock) で Python 環境を管理する。設定項目は [`.env.example`](.env.example) を参照。

## 🔗 参考サイト

- [TypeSafe AI の Skill suggestion クックブック](https://docs.typesafe.ai/cookbooks/skill_suggestion)
- [TypeSafe AI の Companion Noul パターン](https://docs.typesafe.ai/patterns/companion-noul)
- [TypeSafe AI の Confidence 解説](https://docs.typesafe.ai/confidence)
- [Gemini API の Embeddings](https://aistudio.google.com/docs/embeddings)
- [Gemini API の構造化出力](https://aistudio.google.com/docs/structured-output)
- [Anthropic の Agent Skills（Progressive disclosure）](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview)
- [Good Judgment, Bad Advice: Decision-Model Controllers Raise Agent Cost Without Improving Success](https://arxiv.org/abs/2610.24649)
- [Gemini API の料金](https://aistudio.google.com/docs/pricing)
- [TypeSafe AI のモデルと料金](https://docs.typesafe.ai/models)
