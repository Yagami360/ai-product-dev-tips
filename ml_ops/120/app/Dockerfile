FROM ghcr.io/astral-sh/uv:0.13.13 AS uv
FROM python:3.12-slim-bookworm

COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1 UV_NO_CACHE=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked
ENV PATH="/app/.venv/bin:${PATH}"

# モデルの重み（約 1GB）をイメージに焼き込み、サイズの大きいイメージにする
RUN python -c "from huggingface_hub import snapshot_download; \
snapshot_download('Qwen/Qwen2.5-0.5B-Instruct', local_dir='/models/qwen', allow_patterns=['*.json', '*.safetensors', '*.txt'])"

COPY server.py agent.py ./
# root 以外のユーザーで実行する
RUN useradd --uid 10001 --no-create-home app
USER 10001
ENV HF_HUB_OFFLINE=1
EXPOSE 8080
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8080"]
