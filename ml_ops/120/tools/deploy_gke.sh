#!/usr/bin/env bash
# GKE Standard のクラスタと GCP リソースを作成し、Agent Substrate（gVisor）の制御プレーンをデプロイする
# 使い方: make setup で作成した .env を設定してから ./tools/deploy_gke.sh [--dry-run]
#   --dry-run: 実行するコマンドを表示するだけで、GCP やクラスタを変更しない
# 課金されるリソース（GKE クラスタ・GCS バケット・Artifact Registry など）を作成する。
# 使い終わったら ./tools/cleanup_gke.sh で削除すること。
set -euo pipefail

DRY_RUN=false
for arg in "$@"; do
  case "${arg}" in
    --dry-run) DRY_RUN=true ;;
    *) echo "unknown argument: ${arg}" >&2; exit 1 ;;
  esac
done

TIP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
WORK_DIR="${TIP_DIR}/tools/.work"
[ -f "${TIP_DIR}/.env" ] || { echo "${TIP_DIR}/.env がありません（make setup で作成して編集する）" >&2; exit 1; }
set -a; source "${TIP_DIR}/.env"; set +a
[ "${PROJECT_ID}" != your-gcp-project ] || { echo ".env の PROJECT_ID を設定してください" >&2; exit 1; }
case ",${ALLOWED_IP_RANGES}," in
  ,, | *,0.0.0.0/0,* | *,203.0.113.10/32,*) echo ".env の ALLOWED_IP_RANGES に接続元の IP アドレス範囲を設定してください（0.0.0.0/0 は不可）" >&2; exit 1 ;;
esac

run() {  # コマンドを表示し、dry-run でなければ実行する
  echo "+ $*"
  if [ "${DRY_RUN}" = false ]; then "$@"; fi
}

for cmd in gcloud kubectl go git; do
  command -v "${cmd}" >/dev/null || { echo "${cmd} が必要です" >&2; exit 1; }
done

echo "== 対象: project=${PROJECT_ID} cluster=${CLUSTER_NAME} (${CLUSTER_LOCATION}) dry-run=${DRY_RUN}"

# 1. Agent Substrate（ate-setup）と substrate-gke（setup-gcp）を取得する
run mkdir -p "${WORK_DIR}"
[ -d "${WORK_DIR}/substrate" ] || run git clone --depth 1 --branch "${SUBSTRATE_VERSION}" \
  https://github.com/agent-substrate/substrate.git "${WORK_DIR}/substrate"
[ -d "${WORK_DIR}/substrate-gke" ] || run git clone --depth 1 --branch "${SUBSTRATE_GKE_REF}" \
  https://github.com/ai-on-gke/substrate-gke.git "${WORK_DIR}/substrate-gke"

# 2. GCP リソースを作成する（API 有効化・ノード用 SA・GKE クラスタ・snapshot バケット・IAM・Artifact Registry）
PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
export PROJECT_NUMBER
# 新しいプロジェクトでは Service Usage API 自体が無効で、setup-gcp（Go のクライアント）が API を有効化できないため、gcloud で先に有効化する
run gcloud services enable serviceusage.googleapis.com cloudresourcemanager.googleapis.com --project "${PROJECT_ID}"
run go -C "${WORK_DIR}/substrate-gke/tools/setup-gcp" run . bootstrap --create-repository

# 2.5 Worker 用ノードを Spot VM にする（setup-gcp は Worker 用のプール substrate-node-pool をオンデマンドで作るため）
#     setup-gcp と同じノード設定（sysctl・ノード用 SA・スコープ・Shielded VM）で Spot のプールを作り、元のプールを削除する
NODE_SYSTEM_CONFIG="${WORK_DIR}/node-system-config.yaml"
run mkdir -p "${WORK_DIR}"
if [ "${DRY_RUN}" = false ]; then
  cat > "${NODE_SYSTEM_CONFIG}" <<'YAML'
linuxConfig:
  sysctl:
    net.ipv4.neigh.default.gc_thresh1: "4096"
    net.ipv4.neigh.default.gc_thresh2: "16384"
    net.ipv4.neigh.default.gc_thresh3: "32768"
    fs.inotify.max_user_instances: "65536"
    fs.inotify.max_user_watches: "1048576"
YAML
fi
if ! gcloud container node-pools describe "${NODE_POOL_NAME}" --cluster "${CLUSTER_NAME}" --location "${CLUSTER_LOCATION}" \
    --project "${PROJECT_ID}" --format='value(name)' >/dev/null 2>&1; then
  run gcloud container node-pools create "${NODE_POOL_NAME}" --cluster "${CLUSTER_NAME}" --location "${CLUSTER_LOCATION}" \
    --project "${PROJECT_ID}" --machine-type "${NODE_MACHINE_TYPE}" --num-nodes 2 --spot \
    --service-account "${NODE_GSA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com" --scopes cloud-platform \
    --shielded-secure-boot --shielded-integrity-monitoring --system-config-from-file "${NODE_SYSTEM_CONFIG}"
fi
if [ "${DRY_RUN}" = true ] || gcloud container node-pools describe substrate-node-pool --cluster "${CLUSTER_NAME}" \
    --location "${CLUSTER_LOCATION}" --project "${PROJECT_ID}" --format='value(name)' >/dev/null 2>&1; then
  run gcloud container node-pools delete substrate-node-pool --cluster "${CLUSTER_NAME}" --location "${CLUSTER_LOCATION}" \
    --project "${PROJECT_ID}" --quiet
fi

# 3. クラスタに目印のラベルを付ける
run gcloud container clusters update "${CLUSTER_NAME}" --location "${CLUSTER_LOCATION}" --project "${PROJECT_ID}" \
  --update-labels "${OWNER_LABEL_KEY}=${OWNER_LABEL_VALUE}"

# 4. クラスタレベルの IP アドレス制限: コントロールプレーンへの接続を ALLOWED_IP_RANGES の IP エンドポイントに限定する
#    （setup-gcp が作る DNS エンドポイントは IP で制限できないため無効にする。kubectl ate proxy もこの経路を通る）
run gcloud container clusters update "${CLUSTER_NAME}" --location "${CLUSTER_LOCATION}" --project "${PROJECT_ID}" \
  --enable-ip-access --enable-master-authorized-networks --master-authorized-networks "${ALLOWED_IP_RANGES}"
run gcloud container clusters update "${CLUSTER_NAME}" --location "${CLUSTER_LOCATION}" --project "${PROJECT_ID}" \
  --no-enable-dns-access
run gcloud container clusters get-credentials "${CLUSTER_NAME}" --location "${CLUSTER_LOCATION}" --project "${PROJECT_ID}"

# PostgreSQL 用ディスクの StorageClass（.env の ATE_API_POSTGRES_STORAGE_CLASS）を作成する
run kubectl --context "${KUBECTL_CONTEXT}" apply -f "${TIP_DIR}/k8s/substrate/storageclass-hyperdisk.yaml"

# 5. Agent Substrate の制御プレーンをデプロイする（公開済みイメージ・gVisor のみ）
#    kubectl ate proxy は atenet-client の SPIFFE ID で router に接続するため、許可リストに入れる
run go -C "${WORK_DIR}/substrate" run ./cmd/ate-setup deploy ate-system \
  --context "${KUBECTL_CONTEXT}" \
  --image-repo "${ATE_IMAGE_REPO}" --image-tag "${ATE_IMAGE_TAG}" \
  --sandbox-classes=gvisor \
  --credential-provider='{"name":"k8s.io"}' \
  --ingress-allowed-spiffe-ids=spiffe://cluster.local/ns/ate-system/sa/atenet-client
run go -C "${WORK_DIR}/substrate" install ./cmd/kubectl-ate

echo "== 完了。続けて make deploy-api で LLM 推論サーバーをデプロイする"
