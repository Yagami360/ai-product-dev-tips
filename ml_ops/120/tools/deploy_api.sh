#!/usr/bin/env bash
# deploy_gke.sh で用意した GKE クラスタに、LLM 推論サーバーを 2 通りでデプロイする
# - 比較用の通常の Pod（runc）: Helm チャート helm/llm-server（namespace: llm-baseline）
# - Agent Substrate の Actor（gVisor）: WorkerPool と ActorTemplate（atespace: ate-demo-llm）
# 使い方: make setup で作成した .env を設定してから ./tools/deploy_api.sh [--dry-run]
#   --dry-run: 実行するコマンドを表示するだけで、何も変更しない
set -euo pipefail

DRY_RUN=false
for arg in "$@"; do
  case "${arg}" in
    --dry-run) DRY_RUN=true ;;
    *) echo "unknown argument: ${arg}" >&2; exit 1 ;;
  esac
done

TIP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
[ -f "${TIP_DIR}/.env" ] || { echo "${TIP_DIR}/.env がありません（make setup で作成して編集する）" >&2; exit 1; }
set -a; source "${TIP_DIR}/.env"; set +a
[ "${PROJECT_ID}" != your-gcp-project ] || { echo ".env の PROJECT_ID を設定してください" >&2; exit 1; }
[ "${#JWT_SECRET}" -ge 32 ] || { echo ".env の JWT_SECRET を 32 文字以上にしてください（make setup で生成）" >&2; exit 1; }

run() {  # コマンドを表示し（JWT の署名鍵は伏せる）、dry-run でなければ実行する
  local cmd="$*"
  echo "+ ${cmd//${JWT_SECRET}/***}"
  if [ "${DRY_RUN}" = false ]; then "$@"; fi
}

if [ "${DRY_RUN}" = false ]; then
  for cmd in gcloud kubectl kubectl-ate docker envsubst helm; do
    command -v "${cmd}" >/dev/null || { echo "${cmd} が必要です（kubectl-ate は deploy_gke.sh が \$(go env GOPATH)/bin にインストールする）" >&2; exit 1; }
  done
fi

echo "== 対象: context=${KUBECTL_CONTEXT} image=${IMAGE} dry-run=${DRY_RUN}"

# 1. LLM 推論サーバーのイメージをビルドして Artifact Registry に push する
run gcloud auth configure-docker "${GCE_REGION}-docker.pkg.dev" --quiet
run docker build -t "${IMAGE}" "${TIP_DIR}/app"
run docker push "${IMAGE}"

# 2. 比較用の通常の Pod（runc）を Helm でデプロイする
run helm upgrade --install llm-server "${TIP_DIR}/helm/llm-server" --kube-context "${KUBECTL_CONTEXT}" \
  --namespace llm-baseline --create-namespace --wait --timeout 15m \
  --set image.repository="${IMAGE%:*}" --set image.tag="${IMAGE##*:}" \
  --set jwtSecret="${JWT_SECRET}" --set "allowedIpRanges={${ALLOWED_IP_RANGES}}"

# 3. Agent Substrate の WorkerPool と ActorTemplate を作成する（ActorTemplate の作成時に Golden Snapshot が作られる）
# WorkerPool の CRD は deploy_gke.sh の ate-setup deploy ate-system がインストールする。使える状態になるまで待つ
run kubectl --context "${KUBECTL_CONTEXT}" wait --for=condition=Established crd/workerpools.ate.dev crd/sandboxconfigs.ate.dev --timeout=120s
run kubectl --context "${KUBECTL_CONTEXT}" apply -f "${TIP_DIR}/k8s/substrate/workerpool.yaml"
run kubectl --context "${KUBECTL_CONTEXT}" -n ate-demo-llm rollout status deployment --timeout=600s
# 再実行できるよう、atespace と ActorTemplate は無ければ作る
if [ "${DRY_RUN}" = true ] || ! kubectl ate --context "${KUBECTL_CONTEXT}" get atespace ate-demo-llm >/dev/null 2>&1; then
  run kubectl ate --context "${KUBECTL_CONTEXT}" create atespace ate-demo-llm
fi
# ActorTemplate のイメージは digest で固定する必要がある（イメージが変わると snapshot が無効になるため）
echo "+ envsubst < k8s/substrate/llm-template.yaml（IMAGE を digest 付き・JWT_SECRET を置換） | kubectl ate --context ${KUBECTL_CONTEXT} create actor-template -f -"
if [ "${DRY_RUN}" = false ] && kubectl ate --context "${KUBECTL_CONTEXT}" get actor-template llm -a ate-demo-llm >/dev/null 2>&1; then
  echo "  ActorTemplate llm は作成済み（作り直す場合は kubectl ate delete actor-template llm -a ate-demo-llm）"
elif [ "${DRY_RUN}" = false ]; then
  digest="$(gcloud artifacts docker images describe "${IMAGE}" --project "${PROJECT_ID}" --format='value(image_summary.digest)')"
  IMAGE="${IMAGE%:*}@${digest}"
  echo "  image: ${IMAGE}"
  # shellcheck disable=SC2016  # envsubst に置換対象の変数名を渡す
  envsubst '${IMAGE} ${JWT_SECRET}' < "${TIP_DIR}/k8s/substrate/llm-template.yaml" \
    | kubectl ate --context "${KUBECTL_CONTEXT}" create actor-template -f -
fi

echo "== 完了。Actor の作成と呼び出し:"
echo "kubectl ate --context ${KUBECTL_CONTEXT} create actor llm-1 -a ate-demo-llm --template llm"
echo "kubectl ate --context ${KUBECTL_CONTEXT} proxy actor llm-1 8000:8080 -a ate-demo-llm"
echo "curl -X POST -H \"Authorization: Bearer \$(make -s api-token)\" http://localhost:8000/"
