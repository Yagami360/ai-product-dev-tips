"""agent.py の unit test（モデルを読み込まずに、ツールとツール呼び出しの解析を確認する）"""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agent import calculate, get_current_time, parse_tool_calls, to_chat


def test_calculate():
    assert calculate.invoke({"expression": "123*45+6"}) == "5541"
    assert calculate.invoke({"expression": "2**10"}) == "1024"


def test_calculate_rejects_non_arithmetic():
    assert calculate.invoke({"expression": "__import__('os').system('id')"}).startswith("計算できません")
    assert calculate.invoke({"expression": "1/0"}).startswith("計算できません")


def test_get_current_time_is_utc_iso8601():
    assert get_current_time.invoke({}).endswith("+00:00")


def test_parse_tool_calls():
    text = '確認します。\n<tool_call>\n{"name": "calculate", "arguments": {"expression": "1+1"}}\n</tool_call>'
    content, calls = parse_tool_calls(text)
    assert content == "確認します。"
    assert [(c["name"], c["args"]) for c in calls] == [("calculate", {"expression": "1+1"})]


def test_parse_tool_calls_ignores_broken_json():
    content, calls = parse_tool_calls("<tool_call>{broken}</tool_call>答え")
    assert calls == []
    assert content == "答え"


def test_to_chat_converts_tool_round_trip():
    messages = [
        HumanMessage(content="1+1 は？"),
        AIMessage(
            content="",
            tool_calls=[{"name": "calculate", "args": {"expression": "1+1"}, "id": "c1"}],
        ),
        ToolMessage(content="2", tool_call_id="c1"),
        AIMessage(content="2 です"),
    ]
    chat = to_chat(messages)
    assert [m["role"] for m in chat] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
    ]
    assert chat[2]["tool_calls"][0]["function"] == {
        "name": "calculate",
        "arguments": {"expression": "1+1"},
    }
    assert "tool_calls" not in chat[4]
