"""ローカル LLM とツールを使う AI Agent の FastAPI サーバー（起動時間の計測用）

- GET  /health : プロセスが生きていれば 200 を返す（liveness）
- GET  /readyz : モデルの読み込みが終わると 200、それまでは 503 を返す（readiness / Agent Substrate の wakeupProbe）
- POST /chat   : AI Agent と会話する。会話履歴は session_id ごとにメモリに保持する（JWT 必須）
- GET  /info   : 起動からの初期化時間と、メモリ上のセッション数・ターン数を返す（JWT 必須。再開時間の計測用）

認証: Authorization: Bearer <JWT>。環境変数 JWT_SECRET で HS256 の署名と有効期限（exp）を検証する
認可: JWT の scope クレームに "chat" を含む場合だけ /chat と /info を許可する。/health と /readyz は probe 用に認証なし
"""

import os
import threading
import time
from contextlib import asynccontextmanager
from typing import Any

T0 = time.time()
import jwt  # noqa: E402
from fastapi import Depends, FastAPI, HTTPException  # noqa: E402
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer  # noqa: E402
from langchain_core.messages import HumanMessage  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from agent import build_agent  # noqa: E402

MODEL_DIR = os.environ.get("MODEL_DIR", "/models/qwen")
JWT_SECRET = os.environ.get("JWT_SECRET", "")
if len(JWT_SECRET) < 32:  # 設定漏れのまま公開しないよう、弱い鍵では起動しない
    raise RuntimeError("環境変数 JWT_SECRET に 32 文字以上の鍵を設定してください")

state: dict[str, Any] = {"agent": None, "init_sec": None, "sessions": set()}
lock = threading.Lock()  # CPU で推論するため、Agent の実行は 1 つずつ行う


def load_model():
    agent = build_agent(MODEL_DIR)
    state.update(agent=agent, init_sec=time.time() - T0)
    print(f"model loaded in {state['init_sec']:.1f}s", flush=True)


@asynccontextmanager
async def lifespan(_app):
    # 読み込み中も /health に応答できるよう、モデルはバックグラウンドで読み込む
    threading.Thread(target=load_model, daemon=True).start()
    yield


app = FastAPI(lifespan=lifespan)
bearer = HTTPBearer(auto_error=False)


def require_scope(scope: str):
    def verify(
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    ) -> dict:
        unauthorized = HTTPException(
            status_code=401,
            detail="invalid or missing token",
            headers={"WWW-Authenticate": "Bearer"},
        )
        if credentials is None:
            raise unauthorized
        try:
            claims = jwt.decode(
                credentials.credentials,
                JWT_SECRET,
                algorithms=["HS256"],
                options={"require": ["exp", "sub"]},
            )
        except jwt.PyJWTError:
            raise unauthorized
        if scope not in claims.get("scope", "").split():
            raise HTTPException(status_code=403, detail=f"scope '{scope}' is required")
        return claims

    return verify


def require_ready():
    if state["agent"] is None:
        raise HTTPException(status_code=503, detail="model is loading")
    return state["agent"]


def count_turns(agent, session_id: str) -> int:
    messages = agent.get_state({"configurable": {"thread_id": session_id}}).values.get("messages", [])
    return sum(isinstance(m, HumanMessage) for m in messages)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str = Field(default="default", min_length=1, max_length=64)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    require_ready()
    return {"status": "ready"}


@app.post("/chat")
def chat(req: ChatRequest, claims: dict = Depends(require_scope("chat"))):
    agent = require_ready()
    config = {"configurable": {"thread_id": req.session_id}}
    t = time.time()
    with lock:
        before = len(agent.get_state(config).values.get("messages", []))
        result = agent.invoke({"messages": [HumanMessage(content=req.message)]}, config)
        state["sessions"].add(req.session_id)
    new_messages = result["messages"][before:]
    return {
        "sub": claims["sub"],
        "session_id": req.session_id,
        "answer": new_messages[-1].content,
        "tools": [c["name"] for m in new_messages for c in getattr(m, "tool_calls", [])],
        "turns": count_turns(agent, req.session_id),  # suspend / resume をまたいで会話履歴が続くか確認する
        "init_sec": round(state["init_sec"], 2),
        "latency_ms": round((time.time() - t) * 1000, 1),
    }


@app.get("/info")
def info(claims: dict = Depends(require_scope("chat"))):
    agent = require_ready()
    return {
        "sub": claims["sub"],
        "init_sec": round(state["init_sec"], 2),
        "sessions": len(state["sessions"]),
        "turns": {s: count_turns(agent, s) for s in sorted(state["sessions"])},
    }
