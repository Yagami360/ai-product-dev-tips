# 【Agent Substrate】Agent Substrate + gVisor で AI Agent の pod の cold start からの起動時間を高速化する

[Agent Substrate](https://github.com/agent-substrate/substrate) は、信頼できないコードを実行する AI Agent を、Kubernetes 上で隔離したまま大量に動かすための実行基盤（OSS、Apache-2.0）である。各 Agent は必ず [gVisor](https://gvisor.dev/)（または microVM）のサンドボックスで動き、アイドル中はメモリとファイルシステムごと snapshot に退避され、リクエストが来ると起動済みの Worker に復元される。Pod を毎回ゼロから起動する（cold start）代わりに初期化済みの状態から再開するため、サイズの大きいイメージでも起動時間を短縮できる。

この Tip では、ローカル LLM（Qwen2.5-0.5B-Instruct）とツールを使う AI Agent の API（イメージ約 2.35GB）を GKE 上で、通常の Pod と Agent Substrate の Actor の 2 通りで動かし、応答できるまでの時間を比較する。

## 📑 目次

- [アーキテクチャ](#️-アーキテクチャ)
- [通常の Pod との違い](#-通常の-pod-との違い)
- [使用方法](#-使用方法)
- [実行結果](#-実行結果)
- [開発者向け情報](#️-開発者向け情報)
- [注意点・課題](#️-注意点課題)
- [参考サイト](#-参考サイト)

## 🏗️ アーキテクチャ

```mermaid
flowchart LR
    C["クライアント<br/>（JWT 付きのリクエスト）"] --> R["atenet-router"]
    R -->|"退避中なら resume を依頼"| API["ate-api-server<br/>（PostgreSQL に状態を保存）"]
    API --> AL["atelet（ノードごと）"]
    S[("GCS<br/>Golden / Actor の snapshot")] <--> AL
    AL -->|"restore"| W["起動済みの Worker Pod<br/>gVisor（runsc）"]
    R -->|"転送"| W
    W --> A(("Actor<br/>AI Agent の API"))
    A -.->|"アイドル時に suspend"| S
    C -.->|"比較用"| P["通常の Pod（runc）<br/>Helm でデプロイ"]
```

[gVisor](https://gvisor.dev/) は、アプリのシステムコールをユーザー空間のカーネル（Sentry）で受け止めるサンドボックスで、ホストカーネルへの攻撃面を減らす。Sentry がメモリとプロセスを自前で管理しているため、サンドボックス全体を checkpoint して別のマシンで restore できる。

Agent Substrate はこの checkpoint / restore を使い、状態を持つ Agent のインスタンス（**Actor**）と、事前に起動しておく Pod（**Worker**）を分けて管理する。ActorTemplate を作成すると、アプリの初期化が終わった時点の状態が **Golden Snapshot** として保存され、新しい Actor はそこから始まる。Actor の起動・再開では Pod を作らないため、Kubernetes のスケジューリング・イメージの取得・アプリの初期化を省ける。

| コンポーネント | 役割 |
| --- | --- |
| `atenet-router` / `atenet-egress` | 受信と送信の入口。受信は認証済みの呼び出し元だけ、送信は許可した宛先だけ通し、認証情報はサンドボックスの外で注入する |
| `ate-api-server` | Actor・ActorTemplate の API。Actor を Worker に割り当て、suspend / resume を指示する |
| `atelet` | 各ノードで snapshot の取得・保存とノード内のキャッシュを行い、Worker に restore を指示する |
| `WorkerPool`（CRD） | 起動済みの Worker Pod の群れ。Worker 1 つの CPU・メモリと台数を決める |

## 🧩 通常の Pod との違い

| 項目 | 通常の Pod（runc） | gVisor の Pod（RuntimeClass・GKE Sandbox） | Agent Substrate の Actor |
| --- | --- | --- | --- |
| 起動のたびに行うこと | スケジューリング → イメージ取得 → アプリの初期化 | 左と同じ（初期化は gVisor のオーバーヘッドで遅くなる） | 起動済みの Worker に snapshot を restore |
| メモリ上の状態 | 再起動で消える | 再起動で消える | suspend / resume をまたいで保持 |
| 隔離 | ホストのカーネルを共有 | gVisor | gVisor か microVM（必須） |
| アイドル時の資源 | 確保したまま（0 にすると次は cold start） | 同左 | Worker を解放し、snapshot だけ残る |
| GKE での対応 | Standard / Autopilot | Standard / Autopilot | Standard のみ（1.37 以上） |

Autopilot で使える Agent 向けのサンドボックスには、Kubernetes SIG の [Agent Sandbox](https://github.com/kubernetes-sigs/agent-sandbox)（事前起動した Sandbox を割り当てる。Pod と 1 対 1 のため密度は上がらない）がある。

## 🚀 使用方法

> [!WARNING]
> 課金されるリソース（GKE Standard クラスタ・GCS バケット・Artifact Registry など）を作成する。費用の目安は、テスト 1 回（2〜3 時間）で約 1〜1.5 USD（Worker 用ノードは Spot VM）。終わったら必ず `make cleanup-gke` で削除する。

1. gcloud（`gke-gcloud-auth-plugin` を含む）・Go 1.27.3 以上・git・kubectl・Helm・Docker・uv・GNU Make を用意し、gcloud にログインする

    ```sh
    gcloud auth login
    gcloud auth application-default login
    ```

1. `.env` を作成する

    ```sh
    cd ml_ops/120
    make setup
    ```

    `JWT_SECRET` は自動で生成される。`.env` は git 管理しない。

1. `.env` の `PROJECT_ID` と `ALLOWED_IP_RANGES` を書き換える

    ```sh
    # 自分のグローバル IP アドレスを確認する
    curl -s https://api.ipify.org
    ```

    ```sh
    PROJECT_ID=my-gcp-project
    ALLOWED_IP_RANGES=203.0.113.10/32
    ```

    その他の設定項目は [`.env.example`](.env.example) を参照。

1. 実行されるコマンドを確認する（何も変更しない）

    ```sh
    make deploy-gke DRY_RUN=1
    make deploy-api DRY_RUN=1
    ```

1. GKE Standard のクラスタを作成し、Agent Substrate をデプロイする

    ```sh
    make deploy-gke
    ```

    内部では、Google が公開している次の公式ツールを順に実行する。

    | ツール | 提供元 | 役割 |
    | --- | --- | --- |
    | [`setup-gcp bootstrap`](https://github.com/ai-on-gke/substrate-gke/tree/main/tools/setup-gcp) | [ai-on-gke/substrate-gke](https://github.com/ai-on-gke/substrate-gke) | GCP リソース（API の有効化・GKE クラスタ・GCS バケット・SA・IAM・Artifact Registry・ダッシュボード）を作成する |
    | [`ate-setup deploy ate-system`](https://github.com/agent-substrate/substrate/tree/main/cmd/ate-setup) | [agent-substrate/substrate](https://github.com/agent-substrate/substrate) | クラスタに Agent Substrate の制御プレーン（CRD・API サーバー・router など）をデプロイする |

    > [!NOTE]
    > 作成するリソースは Terraform では管理しない。GCP 側は `setup-gcp`、クラスタ内は `ate-setup` が作成するため、Terraform で書き直すと公式ツールと二重管理になり、Agent Substrate のバージョンが上がるたびに追従が必要になるため。削除も公式の `teardown.sh`（`make cleanup-gke`）で行う。本番や長期運用に移す場合は、GCP 側（クラスタ・バケット・SA・IAM・Artifact Registry）を Terraform で管理し、クラスタ内は `ate-setup` / Helm のままにする構成を検討する。

1. AI Agent の API を、通常の Pod と Agent Substrate の Actor の 2 通りでデプロイする

    ```sh
    make deploy-api
    ```

1. Actor を作成し、別のターミナルでプロキシを起動する

    ```sh
    source .env
    kubectl ate --context "${KUBECTL_CONTEXT}" create actor llm-1 -a ate-demo-llm --template llm
    kubectl ate --context "${KUBECTL_CONTEXT}" proxy actor llm-1 8000:8080 -a ate-demo-llm
    ```

1. AI Agent と会話する

    ```sh
    make chat URL=http://127.0.0.1:8000 MESSAGE="123*45+6 を計算して" SESSION=demo
    ```

    ```json
    {"sub":"local-user","session_id":"demo","answer":"計算結果は5541です。","tools":["calculate"],"turns":1,"init_sec":8.01,"latency_ms":28039.2}
    ```

    応答例（ローカルの Docker で CPU 2 コアに制限して実行したときの値）。`calculate` ツールを呼んで計算し、`turns` は同じ `session_id` で会話するたびに増える。

1. 通常の Pod と Agent Substrate の Actor で、応答できるまでの時間を計測する

    ```sh
    make measure
    ```

    通常の Pod は replicas を 0 → 1 にしてから Ready になるまで、Actor は suspend した状態でリクエストを送ってから応答が返るまでの時間を計測する。会話のターン数と `init_sec` が suspend をまたいで変わらなければ、アプリの初期化をやり直さずに、会話履歴ごと再開できている。

1. 後片付けをする

    ```sh
    make cleanup-gke DRY_RUN=1  # 削除されるものを確認
    make cleanup-gke            # クラスタ・バケット・永続ディスクなどを削除
    make cleanup-gke ALL=1      # プロジェクト共有の SA・ダッシュボード・Artifact Registry も削除
    ```

    内部では、substrate-gke の公式ツール [`teardown.sh`](https://github.com/ai-on-gke/substrate-gke/blob/main/tools/setup-gcp/teardown.sh) で削除する。`ALL=1` は、同じプロジェクトで他に Agent Substrate のクラスタを使っていないときだけ指定する。`ALL=1` でも、作成したリソース以外（デフォルトの Compute Engine SA の権限や API の有効化）は変更しない。作成されるリソースは[作成されるリソース](#作成されるリソース)を参照。

## 📊 実行結果

GKE Standard 1.37.3（`asia-northeast1-b`、Worker 用ノードは `c3-standard-4` の Spot VM × 2）、Agent Substrate v1.0.1（sandbox class は `gvisor`）で計測した。クライアントは米国リージョンの GCE VM から `kubectl ate proxy` で接続した。

> [!NOTE]
> 計測時の API は、AI Agent 化する前の版（メモリ上のカウンタを増やし、1 トークンだけ推論する）である。イメージ（約 2.35GB）、モデルの読み込み、snapshot からの再開の仕組みは同じ。

| 起動方法 | 応答できるまで（接続経路のオーバーヘッドを除く） | 内訳 |
| --- | --- | --- |
| 通常の Pod（イメージ未取得） | 約 26 秒 | イメージの pull 20.0 秒 + コンテナ起動 + アプリの初期化 4.3 秒 |
| 通常の Pod（イメージ取得済み） | 約 6 秒（6.06〜6.07 秒） | コンテナ起動 + アプリの初期化 4.2〜4.3 秒 |
| Actor（Golden Snapshot から初回） | 約 2 秒 | snapshot の取得と restore |
| Actor（Actor の snapshot から再開） | **約 0.2 秒** | ノードに残った snapshot から restore |

Actor の計測値（`make measure` と `kubectl ate` の操作時間）は次のとおり。

| 回 | 再開元 | プロキシ経由のリクエスト→応答 | `kubectl ate resume` | `kubectl ate suspend` | メモリ上のカウンタ | `init_sec` |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | Golden Snapshot | 4.99 s | 4.57 s | - | 1 | 8.92 |
| 1 | Actor の snapshot | 2.03 s | 2.75 s | 2.81 s | 2 | 8.92 |
| 2 | Actor の snapshot | 2.04 s | 2.71 s | 2.77 s | 3 | 8.92 |
| 3 | Actor の snapshot | 2.06 s | 2.90 s | 2.78 s | 4 | 8.92 |
| 参考 | 再開なし（起動済み） | 1.80 s | - | - | - | - |

接続経路のオーバーヘッドは、起動済みの Actor へのリクエストで 1.80 秒、`kubectl ate get` で 2.55 秒だった。再開そのものの時間は、この差（2.03 − 1.80 秒、2.71〜2.90 − 2.55 秒）から約 0.15〜0.35 秒と見積もった。

- **Actor の再開は約 0.2 秒**で、通常の Pod（イメージ取得済みで約 6 秒）より約 30 倍速く、公称値（500ms 未満）の範囲に収まった。
- **アプリの初期化をやり直していない。** メモリ上のカウンタが suspend をまたいで 1 → 4 と増え続け、`init_sec` は Golden Snapshot を作ったときの 8.92 秒のまま変わらない。
- **イメージのサイズは再開時間にほぼ効かない。** イメージの取得とアプリの初期化は、ActorTemplate の作成時（Golden Snapshot の作成。今回は約 50 秒）に 1 回だけ行われる。
- **Golden Snapshot からの初回の再開は約 2 秒**と遅い。ノードに snapshot のコピーが無く、GCS から取得するためと考えられる（推測）。
- gVisor 上ではアプリの初期化（8.92 秒）が runc（約 4.3 秒）の約 2 倍かかったが、Agent Substrate ではこの初期化を snapshot で省ける。

## 🛠️ 開発者向け情報

### 📁 ディレクトリ構成

```text
ml_ops/120/
├── .env.example            # 設定の雛形（make setup で .env にコピー）
├── Makefile
├── docker-compose.yml      # API をローカルで起動（開発時の動作確認用）
├── app/                    # AI Agent の API（FastAPI + LangGraph）
│   ├── Dockerfile          # uv + PyTorch（CPU）+ Transformers + Qwen2.5-0.5B（約 2.35GB）
│   ├── pyproject.toml      # 依存宣言（uv）と lint / format / test の設定
│   ├── uv.lock
│   ├── server.py           # /health・/readyz・/chat・/info（JWT で認証）
│   ├── agent.py            # LangGraph の AI Agent（ツール: 計算・現在時刻）
│   └── tests/              # API と Agent の unit test
├── helm/llm-server/        # 比較用の通常の Pod（Deployment・Secret・NetworkPolicy）と unit test
├── k8s/substrate/
│   ├── storageclass-hyperdisk.yaml  # PostgreSQL 用ディスクの StorageClass
│   ├── workerpool.yaml     # Agent Substrate の WorkerPool
│   └── llm-template.yaml   # Agent Substrate の ActorTemplate
└── tools/
    ├── deploy_gke.sh       # GKE クラスタ・GCP リソース・Agent Substrate を作成
    ├── deploy_api.sh       # AI Agent の API を通常の Pod と Actor としてデプロイ
    ├── measure.sh          # 起動時間の計測
    ├── cleanup_gke.sh      # deploy_gke.sh で作成したリソースを削除
    └── issue_token.py      # JWT の発行
```

### 🔑 コードの主なポイント

- [`app/agent.py`](app/agent.py) は、LangGraph のグラフ（モデル → ツール → モデル）で AI Agent を作る。LangChain の `ChatHuggingFace` はローカルのパイプラインでツール呼び出しを解析しないため、Qwen のチャットテンプレートにツール定義を渡し、出力の `<tool_call>` を自前で解析する。会話履歴は `session_id` ごとにメモリ（`InMemorySaver`）に保持する。
- [`app/server.py`](app/server.py) は、モデルをバックグラウンドで読み込む。読み込み中も `/health` は 200 を返し、`/readyz` は読み込みが終わるまで 503 を返す。Agent Substrate はこの `/readyz` が 200 になった時点を Golden Snapshot にする。再開時間の計測には、AI Agent の応答（CPU で十数秒）を待たない軽い `/info` を使う。
- ActorTemplate のイメージは digest（`@sha256:...`）で指定する必要がある（イメージが変わると snapshot が無効になるため）。[`tools/deploy_api.sh`](tools/deploy_api.sh) が push したイメージの digest を取得して埋め込む。
- Worker 用ノードは Spot VM にし、システム用ノードプールは作らない（`SEPARATE_SYSTEM_NODES=false`）。setup-gcp は Worker 用ノードをオンデマンドで作るため、[`tools/deploy_gke.sh`](tools/deploy_gke.sh) が同じ設定の Spot のノードプールを作って差し替える。
- [`tools/cleanup_gke.sh`](tools/cleanup_gke.sh) は、`deploy_gke.sh` が付けたラベル（`created-by=agent-substrate-tips`）が無いクラスタを削除しない。クラスタを消しても残る永続ディスクは、先に PVC ごと削除する。

### 🔐 セキュリティ対策

| レベル | 対策 |
| --- | --- |
| クラスタ | GKE のコントロールプレーンへの接続を、`.env` の `ALLOWED_IP_RANGES` からに限定する（承認済みネットワーク） |
| k8s | 比較用の Pod への受信を、`ALLOWED_IP_RANGES` から port 8080 に限定する（NetworkPolicy）。Pod は非 root・全 capability 削除・特権昇格禁止・`RuntimeDefault` の seccomp・ServiceAccount トークンの非マウントで動かす |
| API | JWT（HS256）で認証し、`scope` に `chat` を含むトークンだけを許可する。署名鍵は `.env` で管理し、git に含めない |
| Agent Substrate | Actor は gVisor の中で動く。受信は router 経由のみ、送信は既定で拒否され、Actor 同士や制御プレーンへの直接通信はできない |

### 🧰 利用可能コマンド（`make <target>`）

| コマンド | 用途 |
| --- | --- |
| `make help` | タスク一覧を表示 |
| `make setup` | `.env` が無ければ `.env.example` から作成し、`JWT_SECRET` を生成 |
| `make api-token` | AI Agent の API 用の JWT を発行 |
| `make chat` | AI Agent と会話（`MESSAGE`・`SESSION`・`URL` を指定） |
| `make deploy-local` / `make cleanup-local` | API をローカルで起動 / 停止（docker compose） |
| `make test` | API と Helm チャートの unit test（`test-api` / `test-helm`） |
| `make lint` | flake8 / mypy で静的チェック |
| `make format` / `make format-check` | black / isort で整形 / 整形済みか確認 |
| `make deploy-gke` | GKE Standard のクラスタを作成し Agent Substrate をデプロイ（`DRY_RUN=1` で表示のみ） |
| `make deploy-api` | AI Agent の API を通常の Pod と Actor としてデプロイ（`DRY_RUN=1` で表示のみ） |
| `make measure` | 通常の Pod と Agent Substrate の Actor で、応答できるまでの時間を計測 |
| `make cleanup-gke` | `deploy-gke` で作成したリソースを削除（`DRY_RUN=1` で表示のみ、`ALL=1` で共有リソースも削除） |

### 作成されるリソース

名前は `.env` の既定値の場合。

| コマンド | 種類 | リソース名 | 範囲 | 削除 |
| --- | --- | --- | --- | --- |
| `deploy-gke` | API の有効化 | `serviceusage`・`artifactregistry`・`cloudresourcemanager`・`container`・`iam`・`iamcredentials`・`networkconnectivity`・`serviceusage`・`storage`・`logging`・`monitoring`・`cloudtrace`・`telemetry`（`*.googleapis.com`） | プロジェクト | 無効化しない |
| `deploy-gke` | Artifact Registry | `rd-thema-ate-images`（`asia-northeast1`） | プロジェクト共有 | `cleanup-gke ALL=1` |
| `deploy-gke` | サービスアカウント | `rd-thema-ate-gke-node@<PROJECT_ID>.iam.gserviceaccount.com` | プロジェクト共有 | `cleanup-gke ALL=1` |
| `deploy-gke` | サービスアカウント | `rd-thema-ate-snapshot-transfer@<PROJECT_ID>.iam.gserviceaccount.com` | プロジェクト共有 | `cleanup-gke ALL=1` |
| `deploy-gke` | IAM（プロジェクト） | `rd-thema-ate-gke-node` に `roles/container.defaultNodeServiceAccount` | プロジェクト共有 | `cleanup-gke ALL=1` |
| `deploy-gke` | IAM（Artifact Registry） | `rd-thema-ate-images` に `roles/artifactregistry.reader`（`rd-thema-ate-gke-node`・`ate-system/atelet`） | プロジェクト共有 | `cleanup-gke ALL=1` |
| `deploy-gke` | IAM（SA） | `rd-thema-ate-snapshot-transfer` に `roles/iam.serviceAccountTokenCreator`（`ate-system/ate-api-server`） | プロジェクト共有 | `cleanup-gke ALL=1` |
| `deploy-gke` | Cloud Monitoring のダッシュボード | `Substrate gRPC Server — latency / QPS / errors` | プロジェクト共有 | `cleanup-gke ALL=1` |
| `deploy-gke` | Cloud Monitoring のダッシュボード | `Substrate Routing & E2E Latency` | プロジェクト共有 | `cleanup-gke ALL=1` |
| `deploy-gke` | Cloud Monitoring のダッシュボード | `Substrate Snapshot Size & QPS` | プロジェクト共有 | `cleanup-gke ALL=1` |
| `deploy-gke` | GKE Standard クラスタ | `rd-thema-substrate`（`asia-northeast1-b`・1.37・Rapid、ラベル `created-by=agent-substrate-tips`、承認済みネットワーク `ALLOWED_IP_RANGES`） | クラスタ | `cleanup-gke` |
| `deploy-gke` | ノードプール | `rd-thema-spot-worker-pool`（`c3-standard-4` の Spot VM × 2。Agent Substrate の制御プレーンも同居） | クラスタ | `cleanup-gke` |
| `deploy-gke` | GCS バケット | `rd-thema-substrate-snapshots`（snapshot） | クラスタ | `cleanup-gke` |
| `deploy-gke` | GCS バケット | `rd-thema-substrate-snapshots-assets`（microVM 用のアセット） | クラスタ | `cleanup-gke` |
| `deploy-gke` | IAM（バケット） | snapshot バケットに `roles/storage.objectAdmin`・`roles/storage.bucketViewer`（`rd-thema-ate-snapshot-transfer`・`ate-system/ate-api-server`）、アセットバケットに `roles/storage.objectViewer`（`ate-system/atelet`） | クラスタ | `cleanup-gke` |
| `deploy-gke` | k8s namespace | `ate-system`（Agent Substrate の制御プレーン）・`podcertificate-controller-system` | クラスタ | `cleanup-gke`（クラスタごと） |
| `deploy-gke` | CRD | `workerpools.ate.dev`・`sandboxconfigs.ate.dev`・`csidriverconfigs.ate.dev` | クラスタ | `cleanup-gke`（クラスタごと） |
| `deploy-gke` | StorageClass | `hyperdisk-balanced`（[`k8s/substrate/storageclass-hyperdisk.yaml`](k8s/substrate/storageclass-hyperdisk.yaml)） | クラスタ | `cleanup-gke`（クラスタごと） |
| `deploy-gke` | 永続ディスク | Agent Substrate 同梱の PostgreSQL 用（Hyperdisk Balanced 500Gi、namespace `ate-system`） | クラスタ | `cleanup-gke`（クラスタごと） |
| `deploy-api` | コンテナイメージ | `asia-northeast1-docker.pkg.dev/<PROJECT_ID>/rd-thema-ate-images/llm-server:v1` | プロジェクト共有 | `cleanup-gke ALL=1` |
| `deploy-api` | Helm リリース | `llm-server`（namespace `llm-baseline`） | クラスタ | `cleanup-gke`（クラスタごと） |
| `deploy-api` | Deployment | `llm-server`（namespace `llm-baseline`） | クラスタ | `cleanup-gke`（クラスタごと） |
| `deploy-api` | Secret | `llm-server-jwt`（namespace `llm-baseline`） | クラスタ | `cleanup-gke`（クラスタごと） |
| `deploy-api` | NetworkPolicy | `llm-server-allow-ip`（namespace `llm-baseline`） | クラスタ | `cleanup-gke`（クラスタごと） |
| `deploy-api` | k8s namespace | `ate-demo-llm` | クラスタ | `cleanup-gke`（クラスタごと） |
| `deploy-api` | WorkerPool | `llm`（namespace `ate-demo-llm`、Worker Pod × 2、各 CPU 2・メモリ 3Gi） | クラスタ | `cleanup-gke`（クラスタごと） |
| `deploy-api` | atespace | `ate-demo-llm` | クラスタ | `cleanup-gke`（クラスタごと） |
| `deploy-api` | ActorTemplate | `llm`（atespace `ate-demo-llm`） | クラスタ | `cleanup-gke`（クラスタごと） |
| `deploy-api` | snapshot | `llm` の Golden Snapshot（`gs://rd-thema-substrate-snapshots/atespaces/ate-demo-llm/...`） | クラスタ | `cleanup-gke`（バケットごと） |
| 手順 | Actor | `llm-1`（atespace `ate-demo-llm`）と、その snapshot | クラスタ | `cleanup-gke`（クラスタごと） |
| 両方 | ローカル | `tools/.work/substrate`・`tools/.work/substrate-gke` | 手元 | 手動で削除 |
| 両方 | ローカル | kubeconfig のコンテキスト `gke_<PROJECT_ID>_asia-northeast1-b_rd-thema-substrate` | 手元 | `cleanup-gke` |
| 両方 | ローカル | `$(go env GOPATH)/bin/kubectl-ate` | 手元 | 手動で削除 |

「プロジェクト共有」のリソースは、同じプロジェクトの Agent Substrate のクラスタすべてで共有するため、`cleanup-gke` の既定では削除しない。名前は `.env`（`CLUSTER_NAME`・`NODE_POOL_NAME`・`BUCKET_NAME`・`NODE_GSA_NAME`・`SNAPSHOT_TRANSFER_GSA_NAME`・`ARTIFACT_REGISTRY_REPOSITORY`）で変えられる。ダッシュボードの名前は substrate-gke の既定のまま（変更不可）。

## ⚠️ 注意点・課題

- **ノードのカーネル**: Agent Substrate は overlayfs の `lowerdir+` を使うため、ノードに Linux 6.7 以上（6.6.23 以上でも可）が必要。Linux 6.1 の環境では Actor の起動時に `while creating overlay superblock: invalid argument` で失敗した。
- **GKE は Standard のみ**: Autopilot と 1.37 未満のクラスタは非対応。E2 など CPU が混在するマシンシリーズや Arm も使えない。公式の手順があるのは kind と GKE で、EKS・AKS・オンプレの実績は確認できなかった。
- **新しいプロジェクトのクォータ**: 同梱の PostgreSQL のディスクは 500Gi 固定で、既定の SSD（`standard-rwo`）ではリージョンの SSD クォータ（500GB）を超える。標準ディスク（pd-standard）は C3 のノードに接続できないため、Hyperdisk Balanced にした（`.env` の `ATE_API_POSTGRES_STORAGE_CLASS`）。
- **接続は維持されない**: suspend すると、DB のセッションや MCP サーバーへの接続は切れる。Agent 側に再接続の処理が必要。
- **snapshot に機密が含まれる**: snapshot にはメモリ上のデータがそのまま入る。ActorTemplate の `env` は Secret を参照できないため、`JWT_SECRET` も ActorTemplate と snapshot に含まれる。保存先バケットのアクセス制御と保持期間を設計する。
- **GPU は Actor に渡せない**: GPU を使う推論サーバーは Actor の外に置く。
- **Spot VM**: Worker 用ノードは途中で停止されることがある。計測中に停止された場合は計測をやり直す。
- **計測の範囲**: Actor 1 つ・3 回の計測で、密度（1 ノードに載る Actor の数）、大量の同時再開、別のノードへの移動を伴う再開は計測していない。
- **AI Agent の性能**: 0.5B のローカルモデルのため、CPU（2 コア）で 1 回の応答に 12〜47 秒かかり、会話の質も高くない。外部の LLM API を使う場合は、Agent Substrate の egress で宛先の許可と認証情報の注入を設定する。

## 🔗 参考サイト

- [agent-substrate/substrate](https://github.com/agent-substrate/substrate)
- [Agent Substrate / Architecture](https://github.com/agent-substrate/substrate/blob/main/docs/concepts/architecture.md)
- [Agent Substrate / Security](https://github.com/agent-substrate/substrate/blob/main/docs/security/security.md)
- [Agent Substrate / kubectl-ate](https://github.com/agent-substrate/substrate/blob/main/docs/reference/kubectl-ate.md)
- [GKE / About Agent Substrate](https://docs.cloud.google.com/kubernetes-engine/ai-ml/about-agent-substrate)
- [GKE / Install Agent Substrate](https://docs.cloud.google.com/kubernetes-engine/ai-ml/install-overview-substrate)
- [ai-on-gke/substrate-gke](https://github.com/ai-on-gke/substrate-gke)
- [Google Open Source Blog / Sandboxing untrusted AI agents at scale](https://opensource.googleblog.com/2026/11/sandboxing-untrusted-ai-agents-at-scale.html)
- [gVisor / Architecture Guide](https://gvisor.dev/docs/architecture_guide/)
- [gVisor / Checkpoint/Restore](https://gvisor.dev/docs/user_guide/checkpoint_restore/)
- [kubernetes-sigs/agent-sandbox](https://github.com/kubernetes-sigs/agent-sandbox)
- [LangGraph](https://docs.langchain.com/oss/python/langgraph/overview)
- [Qwen2.5-0.5B-Instruct](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct)
