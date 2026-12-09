DRY_RUN ?= 0
GKE_FLAGS := $(if $(filter 1,$(DRY_RUN)),--dry-run)

.PHONY: help setup api-token deploy-local cleanup-local chat test test-api test-helm lint format format-check deploy-gke deploy-api measure cleanup-gke

help:  ## タスク一覧を表示
	@awk 'BEGIN { FS=":.*## " } /^[a-z0-9-]+:.*## / { printf "  %-14s %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

setup:  ## .env が無ければ .env.example から作成し、JWT_SECRET を生成
	@if [ ! -e .env ]; then (umask 077; set -C; sed "s/^JWT_SECRET=$$/JWT_SECRET=$$(openssl rand -hex 32)/" .env.example > .env); fi

api-token:  ## LLM 推論サーバー用の JWT を発行（.env の JWT_SECRET で署名、有効期限 1 時間）
	@set -a; . ./.env; set +a; uv run --project app --locked python tools/issue_token.py

deploy-local:  ## AI Agent の API をローカルで起動（docker compose、http://127.0.0.1:8080）
	docker compose up -d --build --wait

cleanup-local:  ## ローカルの API を停止
	docker compose down

chat:  ## AI Agent と会話する（例: make chat MESSAGE="123*45 は？" SESSION=demo URL=http://127.0.0.1:8080）
	@curl -sS -X POST "$${URL:-http://127.0.0.1:8080}/chat" -H "Authorization: Bearer $$($(MAKE) -s api-token)" \
		-H "Content-Type: application/json" \
		-d "$$(python3 -c 'import json,sys; print(json.dumps({"message": sys.argv[1], "session_id": sys.argv[2]}))' "$(MESSAGE)" "$${SESSION:-default}")"
	@echo

test: test-api test-helm  ## API と Helm チャートの unit test

test-api:  ## API の unit test（pytest。モデルはモックに差し替える）
	cd app && uv run --locked --extra dev pytest -q

test-helm:  ## Helm チャートの unit test（helm-unittest プラグイン）
	helm unittest helm/llm-server

lint:  ## flake8 / mypy で静的チェック（app/ と tools/issue_token.py）
	cd app && uv run --locked --extra dev flake8 . ../tools/issue_token.py
	cd app && uv run --locked --extra dev mypy . ../tools/issue_token.py

format:  ## black / isort で自動整形（app/ と tools/issue_token.py）
	cd app && uv run --locked --extra dev black --config pyproject.toml . ../tools/issue_token.py
	cd app && uv run --locked --extra dev isort --settings-path . . ../tools/issue_token.py

format-check:  ## 整形済みか確認（変更しない）
	cd app && uv run --locked --extra dev black --config pyproject.toml --check . ../tools/issue_token.py
	cd app && uv run --locked --extra dev isort --settings-path . --check-only . ../tools/issue_token.py

deploy-gke:  ## GKE Standard のクラスタを作成し Agent Substrate をデプロイ（.env が必要、DRY_RUN=1 でコマンド表示のみ）
	./tools/deploy_gke.sh $(GKE_FLAGS)

deploy-api:  ## LLM 推論サーバーを通常の Pod（Helm）と Agent Substrate の Actor としてデプロイ（DRY_RUN=1 でコマンド表示のみ）
	./tools/deploy_api.sh $(GKE_FLAGS)

measure:  ## 通常の Pod と Agent Substrate の Actor で、応答できるまでの時間を計測（deploy-api の後に実行）
	./tools/measure.sh

cleanup-gke:  ## deploy-gke で作成した GKE リソースを削除（DRY_RUN=1 でコマンド表示のみ、ALL=1 で共有リソースも削除）
	./tools/cleanup_gke.sh $(GKE_FLAGS) $(if $(filter 1,$(ALL)),--all)
