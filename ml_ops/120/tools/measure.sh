#!/usr/bin/env bash
# 通常の Pod（runc）と Agent Substrate の Actor（gVisor）で、LLM 推論サーバーが応答できるまでの時間を計測する
# 前提: make deploy-gke・make deploy-api を実行済み
# 使い方: make measure（./tools/measure.sh [繰り返し回数]）
set -euo pipefail

N=${1:-3}
TIP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
[ -f "${TIP_DIR}/.env" ] || { echo "${TIP_DIR}/.env がありません（make setup で作成して編集する）" >&2; exit 1; }
set -a; source "${TIP_DIR}/.env"; set +a

K=(kubectl --context "${KUBECTL_CONTEXT}")
ATE=(kubectl ate --context "${KUBECTL_CONTEXT}")
NS=llm-baseline
ATESPACE=ate-demo-llm
ACTOR=llm-measure
PORT=18000
TOKEN="$(uv run --project "${TIP_DIR}/app" --locked python "${TIP_DIR}/tools/issue_token.py" --sub measure --expires-in 3600)"

now_ms() { date +%s%3N; }
sec() { awk -v ms="$1" 'BEGIN { printf "%.2f", ms / 1000 }'; }
# 再開時間は軽い GET /info で測る（AI Agent の応答は CPU で十数秒かかり、再開時間が埋もれるため）
info() { curl -sf -H "Authorization: Bearer ${TOKEN}" "http://127.0.0.1:${PORT}/info"; }
chat() {
  curl -sf -X POST -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" \
    -d "{\"message\": \"$1\", \"session_id\": \"measure\"}" "http://127.0.0.1:${PORT}/chat"
}
field() { python3 -c "import json,sys; print(json.load(sys.stdin)$1)"; }

echo "## 通常の Pod（runc）: replicas 0 → 1 から Ready まで"
echo
echo "| 回 | 0→Ready (s) | アプリの初期化 (s) |"
echo "| --- | --- | --- |"
for i in $(seq 1 "${N}"); do
  "${K[@]}" -n "${NS}" scale deployment/llm-server --replicas=0 >/dev/null
  "${K[@]}" -n "${NS}" wait --for=delete pod -l app=llm-server --timeout=300s >/dev/null 2>&1 || true
  start=$(now_ms)
  "${K[@]}" -n "${NS}" scale deployment/llm-server --replicas=1 >/dev/null
  "${K[@]}" -n "${NS}" rollout status deployment/llm-server --timeout=900s >/dev/null
  elapsed=$(( $(now_ms) - start ))
  init=$("${K[@]}" -n "${NS}" logs deployment/llm-server | sed -n 's/model loaded in \(.*\)s/\1/p' | tail -1)
  echo "| ${i} | $(sec "${elapsed}") | ${init} |"
done
pull=$("${K[@]}" -n "${NS}" get events --field-selector reason=Pulled -o jsonpath='{range .items[*]}{.message}{"\n"}{end}' \
  | sed -n 's/.* in \([0-9.]*m*s\) .*/\1/p' | head -1)
echo
echo "イメージの pull（キャッシュが無い初回のみ）: ${pull:-（イベントが残っていない）}"

echo
echo "## Agent Substrate の Actor: リクエストを送ってから応答が返るまで（再開を含む）"
echo
"${ATE[@]}" delete actor "${ACTOR}" -a "${ATESPACE}" >/dev/null 2>&1 || true
"${ATE[@]}" create actor "${ACTOR}" -a "${ATESPACE}" --template llm >/dev/null
"${ATE[@]}" proxy actor "${ACTOR}" "${PORT}:8080" -a "${ATESPACE}" >/dev/null 2>&1 &
proxy_pid=$!
trap 'kill "${proxy_pid}" 2>/dev/null || true' EXIT
until nc -z 127.0.0.1 "${PORT}" 2>/dev/null; do sleep 0.2; done

echo "| 回 | 再開元 | リクエスト→応答 (s) | suspend (s) | 会話のターン数 | init_sec |"
echo "| --- | --- | --- | --- | --- | --- |"
start=$(now_ms); res=$(info); elapsed=$(( $(now_ms) - start ))
echo "| 0 | Golden Snapshot | $(sec "${elapsed}") | - | $(field "['turns'].get('measure', 0)" <<<"${res}") | $(field "['init_sec']" <<<"${res}") |"

# AI Agent と 1 回会話して、メモリ上に会話履歴を作る（suspend / resume をまたいで残るか確認する）
answer=$(chat "123*45+6 を計算して")
echo
echo "AI Agent の応答: $(field "['answer']" <<<"${answer}")（ツール: $(field "['tools']" <<<"${answer}")、$(field "['latency_ms']" <<<"${answer}") ms）"
echo
echo "| 回 | 再開元 | リクエスト→応答 (s) | suspend (s) | 会話のターン数 | init_sec |"
echo "| --- | --- | --- | --- | --- | --- |"
for i in $(seq 1 "${N}"); do
  s0=$(now_ms); "${ATE[@]}" suspend actor "${ACTOR}" -a "${ATESPACE}" >/dev/null; s1=$(now_ms)
  start=$(now_ms); res=$(info); elapsed=$(( $(now_ms) - start ))
  echo "| ${i} | Actor の snapshot | $(sec "${elapsed}") | $(sec $(( s1 - s0 ))) | $(field "['turns'].get('measure', 0)" <<<"${res}") | $(field "['init_sec']" <<<"${res}") |"
done

echo
echo "## 参考: 起動済みの Actor へのリクエスト（再開なし）"
start=$(now_ms); info >/dev/null; elapsed=$(( $(now_ms) - start ))
echo "リクエスト→応答: $(sec "${elapsed}") s"

"${ATE[@]}" delete actor "${ACTOR}" -a "${ATESPACE}" >/dev/null 2>&1 || true
