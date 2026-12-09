#!/usr/bin/env bash
# deploy_gke.sh で作成した GKE クラスタと GCP リソースを削除する
# 使い方: make setup で作成した .env を設定してから ./tools/cleanup_gke.sh [--dry-run] [--all]
#   --dry-run: 実行するコマンドを表示するだけで、何も削除しない
#   --all:     クラスタ単位のリソースに加え、プロジェクト共有のリソース
#              （.env の NODE_GSA_NAME / SNAPSHOT_TRANSFER_GSA_NAME の SA・ダッシュボード・ARTIFACT_REGISTRY_REPOSITORY）も削除する。
#              同じプロジェクトで他に Agent Substrate のクラスタを使っていないときだけ指定すること
#              teardown.sh の --all は使わない。--all はデフォルトの Compute Engine SA からプロジェクト全体の
#              roles/storage.objectViewer・roles/artifactregistry.reader を外す手順（--revoke-gke-node-permissions）を含み、
#              同じプロジェクトの他のワークロードに影響しうるため、今回作成したリソースを消す手順だけを指定する
# 安全のため、deploy_gke.sh が付けたラベル（created-by=agent-substrate-tips）が無いクラスタは削除しない。
# API の無効化は行わない。
set -euo pipefail

DRY_RUN=false
SCOPE=(--cluster-scoped)
for arg in "$@"; do
  case "${arg}" in
    --dry-run) DRY_RUN=true ;;
    --all)
      # setup の逆順。依存の都合で、クラスタを消してからノード用 SA と Artifact Registry を消す
      SCOPE=(--delete-dashboards --delete-iam-policy-bindings --delete-transfer-service-account --revoke-atelet-permissions
        --delete-snapshot-bucket --delete-gvisor-node-pool --delete-cluster --delete-node-service-account --delete-repository) ;;
    *) echo "unknown argument: ${arg}" >&2; exit 1 ;;
  esac
done

TIP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
WORK_DIR="${TIP_DIR}/tools/.work"
[ -f "${TIP_DIR}/.env" ] || { echo "${TIP_DIR}/.env がありません（make setup で作成して編集する）" >&2; exit 1; }
set -a; source "${TIP_DIR}/.env"; set +a
[ "${PROJECT_ID}" != your-gcp-project ] || { echo ".env の PROJECT_ID を設定してください" >&2; exit 1; }

run() {
  echo "+ $*"
  if [ "${DRY_RUN}" = false ]; then "$@"; fi
}

echo "== 対象: project=${PROJECT_ID} cluster=${CLUSTER_NAME} (${CLUSTER_LOCATION}) scope=${SCOPE[*]} dry-run=${DRY_RUN}"

# 1. 削除対象のクラスタが deploy_gke.sh で作ったものか、ラベルで確認する
label="$(gcloud container clusters describe "${CLUSTER_NAME}" --location "${CLUSTER_LOCATION}" --project "${PROJECT_ID}" \
  --format="value(resourceLabels.${OWNER_LABEL_KEY})" 2>/dev/null || true)"
if [ -z "${label}" ] && ! gcloud container clusters describe "${CLUSTER_NAME}" --location "${CLUSTER_LOCATION}" \
    --project "${PROJECT_ID}" --format='value(name)' >/dev/null 2>&1; then
  echo "クラスタ ${CLUSTER_NAME} は存在しません（バケット・SA などの残りだけを削除します）"
elif [ "${label}" != "${OWNER_LABEL_VALUE}" ]; then
  echo "クラスタ ${CLUSTER_NAME} に ${OWNER_LABEL_KEY}=${OWNER_LABEL_VALUE} のラベルが無いため、削除を中止します" >&2
  exit 1
fi

# 2. PostgreSQL などの永続ディスク（PVC から動的に作成）は、クラスタを削除しても残るため、先に PVC ごと削除する
if [ -n "${label}" ]; then
  run gcloud container clusters get-credentials "${CLUSTER_NAME}" --location "${CLUSTER_LOCATION}" --project "${PROJECT_ID}"
  run kubectl --context "${KUBECTL_CONTEXT}" delete pvc --all --all-namespaces --wait --timeout=300s
fi

# 3. substrate-gke の teardown.sh でクラスタ・バケット・IAM バインディングなどを削除する
[ -d "${WORK_DIR}/substrate-gke" ] || run git clone --depth 1 --branch "${SUBSTRATE_GKE_REF}" \
  https://github.com/ai-on-gke/substrate-gke.git "${WORK_DIR}/substrate-gke"
PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
export PROJECT_NUMBER
export NO_DEV_ENV=1  # teardown.sh に .ate-dev-env.sh を読ませない
run "${WORK_DIR}/substrate-gke/tools/setup-gcp/teardown.sh" "${SCOPE[@]}"

# 4. kubeconfig から削除したクラスタのエントリを消す
run kubectl config delete-context "${KUBECTL_CONTEXT}" || true
run kubectl config delete-cluster "${KUBECTL_CONTEXT}" || true
