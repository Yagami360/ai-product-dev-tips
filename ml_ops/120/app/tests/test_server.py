"""server.py の unit test（Agent はモックに差し替え、認証・認可とエンドポイントの挙動を確認する）"""

import os
import time
from types import SimpleNamespace

import jwt
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage

SECRET = "0123456789abcdef0123456789abcdef"
os.environ["JWT_SECRET"] = SECRET

import server  # noqa: E402


class FakeAgent:
    """LangGraph の Agent の代わり。スレッドごとに会話履歴を保持し、ツールを 1 回呼んだ体で応答する"""

    def __init__(self):
        self.threads = {}

    def get_state(self, config):
        return SimpleNamespace(values={"messages": list(self.threads.get(config["configurable"]["thread_id"], []))})

    def invoke(self, inputs, config):
        history = self.threads.setdefault(config["configurable"]["thread_id"], [])
        history += inputs["messages"]
        history += [
            AIMessage(
                content="",
                tool_calls=[{"name": "calculate", "args": {"expression": "1+1"}, "id": "c1"}],
            ),
            AIMessage(content="2 です"),
        ]
        return {"messages": list(history)}


def make_token(scope="chat", exp_delta=60, secret=SECRET, sub="tester"):
    claims = {"sub": sub, "scope": scope, "exp": int(time.time()) + exp_delta}
    return jwt.encode(claims, secret, algorithm="HS256")


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(server, "load_model", lambda: None)  # 実モデルは読み込まない
    server.state.update(agent=FakeAgent(), init_sec=1.0, sessions=set())
    with TestClient(server.app) as c:
        yield c


def test_health_does_not_require_auth(client):
    assert client.get("/health").status_code == 200


def test_readyz_returns_503_while_model_is_loading(client):
    server.state["agent"] = None
    assert client.get("/readyz").status_code == 503


def test_readyz_returns_200_after_model_is_loaded(client):
    assert client.get("/readyz").status_code == 200


def test_chat_without_token_is_401(client):
    assert client.post("/chat", json={"message": "hi"}).status_code == 401


def test_chat_with_wrong_signature_is_401(client):
    assert client.post("/chat", json={"message": "hi"}, headers=auth(make_token(secret="x" * 32))).status_code == 401


def test_chat_with_expired_token_is_401(client):
    assert client.post("/chat", json={"message": "hi"}, headers=auth(make_token(exp_delta=-10))).status_code == 401


def test_chat_without_scope_is_403(client):
    assert client.post("/chat", json={"message": "hi"}, headers=auth(make_token(scope="read"))).status_code == 403


def test_alg_none_token_is_rejected(client):
    token = jwt.encode(
        {"sub": "x", "scope": "chat", "exp": int(time.time()) + 60},
        None,
        algorithm="none",
    )
    assert client.post("/chat", json={"message": "hi"}, headers=auth(token)).status_code == 401


def test_chat_rejects_empty_message(client):
    assert client.post("/chat", json={"message": ""}, headers=auth(make_token())).status_code == 422


def test_chat_keeps_history_per_session(client):
    h = auth(make_token())
    r1 = client.post("/chat", json={"message": "1+1 は？", "session_id": "a"}, headers=h).json()
    r2 = client.post("/chat", json={"message": "もう一度", "session_id": "a"}, headers=h).json()
    r3 = client.post("/chat", json={"message": "別の会話", "session_id": "b"}, headers=h).json()
    assert r1["answer"] == "2 です"
    assert r1["tools"] == ["calculate"]
    assert r1["sub"] == "tester"
    assert [r1["turns"], r2["turns"], r3["turns"]] == [1, 2, 1]


def test_info_returns_sessions_and_turns(client):
    h = auth(make_token())
    client.post("/chat", json={"message": "hi", "session_id": "a"}, headers=h)
    body = client.get("/info", headers=h).json()
    assert body["init_sec"] == 1.0
    assert body["turns"] == {"a": 1}


def test_info_requires_token(client):
    assert client.get("/info").status_code == 401


def test_turns_count_only_user_messages():
    agent = FakeAgent()
    agent.invoke({"messages": [HumanMessage(content="hi")]}, {"configurable": {"thread_id": "t"}})
    assert server.count_turns(agent, "t") == 1
