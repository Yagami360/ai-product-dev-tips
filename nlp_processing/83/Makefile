export DECISION_MESSAGE := $(value MESSAGE)
unexport MESSAGE
export SKILL_LOGIC := $(value LOGIC)
unexport LOGIC
export SKILL_DATASET := $(value DATASET)
unexport DATASET
export GEMINI_MODEL := $(value MODEL)
unexport MODEL

.PHONY: help setup install run evaluate evaluate-agent

help:  ## タスク一覧を表示
	@awk 'BEGIN { FS=":.*## " } /^[a-z0-9-]+:.*## / { printf "  %-12s %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

setup:  ## .env が無ければ .env.example から作成
	@if [ ! -e .env ]; then (umask 077; set -C; cat .env.example > .env); fi

install:  ## uv で Python 環境を同期
	uv sync --locked

run:  ## 問い合わせを判定して JSON を表示（入力は MESSAGE で変更）
	@uv run --locked $(if $(wildcard .env),--env-file .env) python run.py

evaluate:  ## 日本語 150 件で埋め込みの Progressive disclosure・Gemini・Gemini Decision 1 を比較（API を呼び直すには ARGS=--refresh）
	@uv run --locked $(if $(wildcard .env),--env-file .env) python evaluate.py $(ARGS)

evaluate-agent:  ## Gemini のエージェントが読み込んだスキルで Gemini Decision 1 の提案なし・ありを比較（方式は LOGIC、呼び直しは ARGS=--refresh）
	@uv run --locked $(if $(wildcard .env),--env-file .env) python evaluate.py --agent $(ARGS)
