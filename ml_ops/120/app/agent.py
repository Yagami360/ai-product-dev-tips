"""ローカル LLM（Qwen2.5）とツールを使う簡単な AI Agent（LangGraph）

LangChain の ChatHuggingFace はローカルのパイプラインではツール呼び出しを解析しないため、
Qwen のチャットテンプレートにツール定義を渡し、出力の <tool_call>...</tool_call> を自前で解析する。
"""

import ast
import json
import operator
import re
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from typing import Any

import torch
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from transformers import AutoModelForCausalLM, AutoTokenizer

SYSTEM_PROMPT = "あなたは日本語で簡潔に答えるアシスタントです。計算や現在時刻が必要なときはツールを使ってください。"
MAX_NEW_TOKENS = 128  # CPU で推論するため短めにする

_OPS: dict[type, Callable[..., float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
}


def _eval(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.left), _eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    raise ValueError("四則演算とべき乗だけに対応しています")


@tool
def calculate(expression: str) -> str:
    """四則演算の式を計算する。例: 123*45+6"""
    try:
        return str(_eval(ast.parse(expression, mode="eval").body))
    except (SyntaxError, ValueError, ZeroDivisionError) as e:
        return f"計算できません: {e}"


@tool
def get_current_time() -> str:
    """現在の日時（UTC）を返す"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


TOOLS = [calculate, get_current_time]
TOOL_SCHEMAS = [convert_to_openai_tool(t) for t in TOOLS]
TOOL_CALL_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL)


def to_chat(messages: Sequence[BaseMessage]) -> list[dict[str, Any]]:
    """LangChain のメッセージを、Qwen のチャットテンプレートの形式に変換する"""
    chat: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for m in messages:
        if isinstance(m, HumanMessage):
            chat.append({"role": "user", "content": m.content})
        elif isinstance(m, AIMessage):
            calls = [
                {
                    "type": "function",
                    "function": {"name": c["name"], "arguments": c["args"]},
                }
                for c in m.tool_calls
            ]
            chat.append(
                {
                    "role": "assistant",
                    "content": m.content,
                    **({"tool_calls": calls} if calls else {}),
                }
            )
        elif isinstance(m, ToolMessage):
            chat.append({"role": "tool", "content": m.content})
    return chat


def parse_tool_calls(text: str) -> tuple[str, list[dict]]:
    """モデル出力から <tool_call> を取り出し、本文とツール呼び出しに分ける"""
    calls = []
    for raw in TOOL_CALL_RE.findall(text):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        calls.append(
            {
                "name": data.get("name", ""),
                "args": data.get("arguments", {}),
                "id": f"call_{uuid.uuid4().hex[:8]}",
            }
        )
    return TOOL_CALL_RE.sub("", text).strip(), calls


def build_agent(model_dir: str):
    """モデルを読み込み、LangGraph の Agent（会話履歴はスレッドごとにメモリに保持）を作る"""
    tokenizer = AutoTokenizer.from_pretrained(model_dir)
    model = AutoModelForCausalLM.from_pretrained(model_dir, dtype=torch.bfloat16).eval()

    def call_model(state: MessagesState) -> dict:
        prompt = tokenizer.apply_chat_template(
            to_chat(state["messages"]),
            tools=TOOL_SCHEMAS,  # type: ignore[arg-type]  # OpenAI 形式のツール定義（dict）を渡す
            add_generation_prompt=True,
            tokenize=False,
        )
        inputs = tokenizer(prompt, return_tensors="pt")
        with torch.no_grad():
            out = model.generate(**inputs, max_new_tokens=MAX_NEW_TOKENS, do_sample=False)
        text = tokenizer.decode(out[0, inputs["input_ids"].shape[1] :], skip_special_tokens=True)
        content, calls = parse_tool_calls(str(text))
        return {"messages": [AIMessage(content=content, tool_calls=calls)]}

    graph = StateGraph(MessagesState)
    graph.add_node("model", call_model)
    graph.add_node("tools", ToolNode(TOOLS))
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", tools_condition)
    graph.add_edge("tools", "model")
    return graph.compile(checkpointer=InMemorySaver())
