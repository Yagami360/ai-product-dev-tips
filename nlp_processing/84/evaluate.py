"""埋め込みによる Progressive disclosure、生成 LLM、GPT-6 Luna のスキル選択を日本語データで比較する。

--agent を付けると、TypeSafe のクックブックと同じく、Gemini のエージェントが読み込んだスキルで
GPT-6 Luna の提案なし・あり・正解を与えた場合を比べる。"""

import argparse
import json
import os
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from run import DATA_DIRS, decide, load_catalog, post_json, request_answers, select_skill, suggest

EMBED_MODEL = "gemini-embedding-2"
DEFAULT_LLM_MODEL = "gemini-3.5-flash"
LLM_MODEL = DEFAULT_LLM_MODEL  # --model で変更
TOP_K = 5
MAX_ENUM = 30
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models"
ROOT = Path(__file__).parent
RESULT_DIRS = {"easy": ROOT / "results", "hard": ROOT / "results" / "hard"}
# use_dataset() で設定する
CATALOG, CASES_PATH, RAW_PATH, AGENT_PATH, BASE_RAW_PATH, BASE_AGENT_PATH, ROSTER, TOOLS = {}, None, None, None, None, None, "", []


def tool(name, description, properties, required=()):
    return {
        "name": name,
        "description": description,
        "parameters": {"type": "object", "properties": properties, "required": list(required)},
    }


SKILL_VIEW = tool("skill_view", "スキルの手順書を読み込む。", {"name": {"type": "string", "description": "スキル名"}}, ["name"])
WEB_SEARCH = tool("web_search", "Web を検索する。", {"query": {"type": "string"}}, ["query"])
# hard では、クックブックの terminal・read_file に相当する、スキルを読まずに対応できるツールも渡す
HARD_TOOLS = [
    tool("search_help_center", "ヘルプセンターの記事を検索する。", {"query": {"type": "string"}}, ["query"]),
    tool("get_account_info", "問い合わせ者の契約・アカウント情報を取得する。", {}),
    tool("create_support_ticket", "担当者に引き継ぐサポートチケットを作成する。", {"summary": {"type": "string"}}, ["summary"]),
]


def build_roster(catalog):
    """クックブックの Hermes のロスターを、業務 SaaS のサポート向けに置き換えたもの。カテゴリがあれば階層化する。"""
    if any("category" in skill for skill in catalog.values()):
        groups = {}
        for skill_id, skill in catalog.items():
            groups.setdefault(skill["category"], []).append(f"  - {skill_id}: {skill['summary']}")
        index = "\n".join(f"{category}:\n" + "\n".join(lines) for category, lines in groups.items())
    else:
        index = "\n".join(f"{skill_id}: {skill['summary']}" for skill_id, skill in catalog.items())
    return (
        "あなたは業務 SaaS のサポートエージェント。\n"
        "以下のスキルのいずれかが依頼に関係しうる場合は、回答する前に必ず skill_view(name) で読み込み、"
        f"その手順に従う。\n<available_skills>\n{index}\n</available_skills>\n"
        "どのスキルもタスクに関係しない場合に限り、スキルを読み込まずに進める。"
    )


def use_dataset(dataset, model):
    """既定以外の Gemini モデルの結果は results/<モデル名>/ に保存する。埋め込みと GPT-6 Luna の結果は既定モデルの保存結果を使い回す。"""
    global CATALOG, CASES_PATH, RAW_PATH, AGENT_PATH, BASE_RAW_PATH, BASE_AGENT_PATH, ROSTER, TOOLS, LLM_MODEL
    LLM_MODEL = model
    CATALOG = load_catalog(dataset)
    CASES_PATH = DATA_DIRS[dataset] / "cases.jsonl"
    base = RESULT_DIRS[dataset]
    out = base if model == DEFAULT_LLM_MODEL else base / model
    BASE_RAW_PATH, BASE_AGENT_PATH = base / "raw.jsonl", base / "agent_{logic}.jsonl"
    RAW_PATH, AGENT_PATH = out / "raw.jsonl", out / "agent_{logic}.jsonl"
    ROSTER = build_roster(CATALOG)
    declarations = [SKILL_VIEW, WEB_SEARCH] + (HARD_TOOLS if dataset == "hard" else [])
    TOOLS = [{"functionDeclarations": declarations}]


def skill_text(skill_id):
    skill = CATALOG[skill_id]
    return f"{skill['summary']}。{skill['details']}"


def embed(api_key, texts, task_type):
    data = post_json(
        f"{GEMINI_URL}/{EMBED_MODEL}:batchEmbedContents",
        {"x-goog-api-key": api_key},
        {
            "requests": [
                {
                    "model": f"models/{EMBED_MODEL}",
                    "content": {"parts": [{"text": text}]},
                    "taskType": task_type,
                }
                for text in texts
            ]
        },
    )
    vectors = []
    for item in data["embeddings"]:
        norm = sum(v * v for v in item["values"]) ** 0.5
        vectors.append([v / norm for v in item["values"]])
    return vectors


def thinking():
    # gemini-2.5-flash-lite は thinkingLevel を受け付けない（既定で思考なし）
    return {} if LLM_MODEL.startswith("gemini-2.5-flash-lite") else {"thinkingConfig": {"thinkingLevel": "low"}}


def llm_choose(api_key, message, candidates, advice=None):
    """候補の説明だけを見せ、読み込むガイドを 1 件選ばせる。該当なしは None。

    advice に GPT-6 Luna の提案（スキル名のリスト）を渡すと、クックブックと同じく提案を添えて最終判断は Gemini に任せる。"""
    # Gemini の構造化出力は enum の値が多すぎると HTTP 400 になるため、候補が多いときは文字列で受け取る
    skill_schema = {"type": "string"}
    if len(candidates) <= MAX_ENUM:
        skill_schema["enum"] = [*candidates, "none"]
    guides = "\n".join(f"- {skill_id}: {skill_text(skill_id)}" for skill_id in candidates)
    prompt = (
        "ユーザーの依頼に答えるために読み込むガイドを 1 つ選ぶ。"
        "どのガイドも主な依頼に役立たない場合や、依頼が具体的でない場合は none を選ぶ。\n\n"
        f"依頼: {message}\n\nガイド:\n{guides}"
    )
    if advice is not None:
        prompt += "\n\n" + suggestion_block(advice)
    data = post_json(
        f"{GEMINI_URL}/{LLM_MODEL}:generateContent",
        {"x-goog-api-key": api_key},
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0,
                **thinking(),
                "responseMimeType": "application/json",
                "responseJsonSchema": {
                    "type": "object",
                    "properties": {"skill": skill_schema},
                    "required": ["skill"],
                },
            },
        },
    )
    parts = data["candidates"][0]["content"]["parts"]
    skill = json.loads(next(p["text"] for p in parts if "text" in p and not p.get("thought")))["skill"]
    # 候補にない名前はそのまま返し、評価では不正解として数える
    return None if skill == "none" else skill


def suggestion_block(names):
    """クックブックと同じく、GPT-6 Luna の提案をシステムプロンプトの末尾に付ける。"""
    if names:
        body = (
            f"今回の依頼に関連するスキル: {', '.join(names)}。"
            "ユーザーが実際に求めている内容に合わない場合は無視する。"
        )
    else:
        body = "ロスター内に、この依頼に関連するスキルは見当たらない。"
    return f"<skill_relevance>{body}</skill_relevance>"


def agent_turn(api_key, message, names):
    """エージェントの最初の 1 応答で skill_view に渡したスキル名を返す。names が None なら提案なし。"""
    system = ROSTER if names is None else f"{ROSTER}\n{suggestion_block(names)}"
    data = post_json(
        f"{GEMINI_URL}/{LLM_MODEL}:generateContent",
        {"x-goog-api-key": api_key},
        {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": message}]}],
            "tools": TOOLS,
            "generationConfig": {"temperature": 0, **thinking()},
        },
    )
    parts = data["candidates"][0].get("content", {}).get("parts", [])
    return [
        part["functionCall"].get("args", {}).get("name")
        for part in parts
        if part.get("functionCall", {}).get("name") == "skill_view"
    ]


def load_suggestions(logic):
    """既定モデルのエージェント評価で保存した GPT-6 Luna の提案を、依頼文をキーに返す。"""
    path = Path(str(BASE_AGENT_PATH).format(logic=logic))
    if not path.exists():
        return {}
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return {row["message"]: (row["suggestion"], row["dec_ms"]) for row in rows}


def collect_agent(logic, workers):
    gemini_key = os.getenv("GEMINI_API_KEY")
    openai_key = os.getenv("OPENAI_API_KEY")
    if not gemini_key or not openai_key:
        raise SystemExit("GEMINI_API_KEY と OPENAI_API_KEY を設定してください")
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
    cases = [json.loads(line) for line in CASES_PATH.read_text(encoding="utf-8").splitlines()]

    def query(state, questions):
        return request_answers(base_url, openai_key, state, questions)

    saved = load_suggestions(logic)

    def run(case):
        if case["message"] in saved:
            result, dec_ms = saved[case["message"]]
        else:
            result, dec_ms = timed(suggest, logic, case["message"], CATALOG, query)
        names = [result["recommended"]] if result["recommended"] else []
        gold = [case["expected"]] if case["expected"] else []
        return {
            **case,
            "suggestion": result,
            "dec_ms": dec_ms,
            "loaded": {
                "baseline": agent_turn(gemini_key, case["message"], None),
                "decision": agent_turn(gemini_key, case["message"], names),
                "oracle": agent_turn(gemini_key, case["message"], gold),
            },
        }

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(run, cases))
    path = Path(str(AGENT_PATH).format(logic=logic))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    return rows


def report_agent(rows, logic):
    positives = [row for row in rows if row["expected"] is not None]
    negatives = [row for row in rows if row["expected"] is None]
    print(f"GPT-6 Luna の方式: {logic}、エージェント: {LLM_MODEL}、全 {len(rows)} 件\n")
    print(
        f"| 構成 | 間違ったスキルを読み込んだ割合（候補あり {len(positives)} 件） "
        f"| 不要なスキルを読み込んだ割合（候補なし {len(negatives)} 件） |"
    )
    print("| --- | ---: | ---: |")
    table = []
    for arm, name in (
        ("baseline", f"{LLM_MODEL} 単独"),
        ("decision", f"{LLM_MODEL} ＋ GPT-6 Luna の候補提案"),
        ("oracle", f"{LLM_MODEL} ＋ 正解を提示（上限）"),
    ):
        wrong = sum(row["loaded"][arm][:1] != [row["expected"]] for row in positives) / len(positives)
        needless = sum(bool(row["loaded"][arm]) for row in negatives) / len(negatives)
        table.append([name, wrong, needless])
    # 上限の「正解を提示」を除いて、列ごとの最良値と最良の構成に ★ を付ける
    compared = table[:-1]
    best = [min(row[i] for row in compared) for i in (1, 2)]
    winner = min(compared, key=lambda row: row[1] + row[2])
    for row in table:
        cells = [star(f"{v:.1%}", row in compared and v == b) for v, b in zip(row[1:], best)]
        print(f"| {star(row[0], row is winner)} | {' | '.join(cells)} |")
    print(f"\nGPT-6 Luna の提案にかかった時間 p50: {statistics.median(row['dec_ms'] for row in rows):,.0f} ms")


def timed(function, *args):
    start = time.perf_counter()
    result = function(*args)
    return result, (time.perf_counter() - start) * 1000


def run_case(case, gemini_key, skill_vectors, query):
    message = case["message"]
    query_vector, embed_ms = timed(embed, gemini_key, [message], "RETRIEVAL_QUERY")
    similarity = {
        skill_id: sum(a * b for a, b in zip(query_vector[0], vector))
        for skill_id, vector in skill_vectors.items()
    }
    top = sorted(similarity, key=similarity.get, reverse=True)[:TOP_K]

    def decision_model(catalog):
        call_ms = []

        def timed_query(state, questions):
            answers, ms = timed(query, state, questions)
            call_ms.append(ms)
            return answers

        result = select_skill(message, catalog, timed_query, 0, 0)
        return {"choice_only": result["choice_only"], "fit": result["fit"], "call_ms": call_ms}

    pd_llm, pd_llm_ms = timed(llm_choose, gemini_key, message, top)
    llm_all, llm_all_ms = timed(llm_choose, gemini_key, message, list(CATALOG))
    return {
        **case,
        "top": [[skill_id, round(similarity[skill_id], 4)] for skill_id in top],
        "pd_llm": pd_llm,
        "llm_all": llm_all,
        "dec_all": decision_model(CATALOG),
        "pd_dec": decision_model({skill_id: CATALOG[skill_id] for skill_id in top}),
        "ms": {"embed": embed_ms, "pd_llm": pd_llm_ms, "llm_all": llm_all_ms},
    }


def collect_llm_only(workers):
    """既定モデルの保存結果から、Gemini を使う方式だけをこのモデルで呼び直す。"""
    gemini_key = os.getenv("GEMINI_API_KEY")
    if not gemini_key:
        raise SystemExit("GEMINI_API_KEY を設定してください")
    if not BASE_RAW_PATH.exists():
        raise SystemExit(f"先に既定モデル（{DEFAULT_LLM_MODEL}）で make evaluate を実行してください")
    rows = [json.loads(line) for line in BASE_RAW_PATH.read_text(encoding="utf-8").splitlines()]

    def run(row):
        pd_llm, pd_llm_ms = timed(llm_choose, gemini_key, row["message"], [s for s, _ in row["top"]])
        llm_all, llm_all_ms = timed(llm_choose, gemini_key, row["message"], list(CATALOG))
        row = {k: v for k, v in row.items() if not k.startswith("llm_dec_")}
        return {**row, "pd_llm": pd_llm, "llm_all": llm_all, "ms": {**row["ms"], "pd_llm": pd_llm_ms, "llm_all": llm_all_ms}}

    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(run, rows))


def collect(workers):
    gemini_key = os.getenv("GEMINI_API_KEY")
    openai_key = os.getenv("OPENAI_API_KEY")
    if not gemini_key or not openai_key:
        raise SystemExit("GEMINI_API_KEY と OPENAI_API_KEY を設定してください")
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
    cases = [json.loads(line) for line in CASES_PATH.read_text(encoding="utf-8").splitlines()]
    skill_ids = list(CATALOG)
    skill_vectors = dict(
        zip(skill_ids, embed(gemini_key, [skill_text(s) for s in skill_ids], "RETRIEVAL_DOCUMENT"))
    )

    def query(state, questions):
        return request_answers(base_url, openai_key, state, questions)

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(lambda case: run_case(case, gemini_key, skill_vectors, query), cases))
    RAW_PATH.parent.mkdir(parents=True, exist_ok=True)
    RAW_PATH.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )
    return rows


ADVICE_LOGICS = ("two_stage", "cookbook")


def fill_advice(rows, workers):
    """Gemini（全件）に GPT-6 Luna の提案を添えた結果を rows に足す。提案はエージェント評価の保存結果があれば使い回す。"""
    missing = [(row, logic) for row in rows for logic in ADVICE_LOGICS if f"llm_dec_{logic}" not in row]
    if not missing:
        return False
    gemini_key = os.getenv("GEMINI_API_KEY")
    openai_key = os.getenv("OPENAI_API_KEY")
    if not gemini_key or not openai_key:
        raise SystemExit("GEMINI_API_KEY と OPENAI_API_KEY を設定してください")
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
    saved = {(logic, message): v for logic in ADVICE_LOGICS for message, v in load_suggestions(logic).items()}

    def query(state, questions):
        return request_answers(base_url, openai_key, state, questions)

    def run(item):
        row, logic = item
        if (logic, row["message"]) in saved:
            result, dec_ms = saved[logic, row["message"]]
        else:
            result, dec_ms = timed(suggest, logic, row["message"], CATALOG, query)
        advice = [result["recommended"]] if result["recommended"] else []
        choice, llm_ms = timed(llm_choose, gemini_key, row["message"], list(CATALOG), advice)
        return row, logic, {"choice": choice, "advice": advice, "dec_ms": dec_ms, "llm_ms": llm_ms}

    with ThreadPoolExecutor(workers) as pool:
        for row, logic, result in pool.map(run, missing):
            row[f"llm_dec_{logic}"] = result
    return True


GRID_SIMILARITY = [round(0.30 + 0.01 * i, 2) for i in range(61)]
GRID_DECISION = [
    (round(0.30 + 0.05 * i, 2), round(0.05 * j, 2)) for i in range(13) for j in range(7)
]
METHODS = (
    # (表示名, 予測関数, しきい値の候補, 1 件あたりの遅延)
    (
        "埋め込みのみ",
        lambda row, th: row["top"][0][0] if row["top"][0][1] >= th else None,
        GRID_SIMILARITY,
        lambda row: row["ms"]["embed"],
    ),
    (
        "埋め込み → Gemini（Progressive disclosure）",
        lambda row, _: row["pd_llm"],
        [None],
        lambda row: row["ms"]["embed"] + row["ms"]["pd_llm"],
    ),
    (
        "Gemini（全件）",
        lambda row, _: row["llm_all"],
        [None],
        lambda row: row["ms"]["llm_all"],
    ),
    *(
        (
            f"Gemini（全件）＋ GPT-6 Luna の候補提案（{logic}）",
            lambda row, _, key=f"llm_dec_{logic}": row[key]["choice"],
            [None],
            lambda row, key=f"llm_dec_{logic}": row[key]["dec_ms"] + row[key]["llm_ms"],
        )
        for logic in ADVICE_LOGICS
    ),
    (
        "GPT-6 Luna の Choice のみ",
        lambda row, _: row["dec_all"]["choice_only"],
        [None],
        lambda row: row["dec_all"]["call_ms"][0],
    ),
    (
        "GPT-6 Luna の 2 段方式",
        lambda row, th: decide(row["dec_all"]["fit"], *th),
        GRID_DECISION,
        lambda row: sum(row["dec_all"]["call_ms"]),
    ),
    (
        "埋め込み → GPT-6 Luna（Progressive disclosure）",
        lambda row, th: decide(row["pd_dec"]["fit"], *th),
        GRID_DECISION,
        lambda row: row["ms"]["embed"] + sum(row["pd_dec"]["call_ms"]),
    ),
)


def star(text, is_best):
    return f"{text} ★" if is_best else text


def metrics(rows, predict, th):
    predictions = [(row["expected"], predict(row, th)) for row in rows]
    positives = [(e, p) for e, p in predictions if e is not None]
    negatives = [p for e, p in predictions if e is None]
    proposed = [(e, p) for e, p in predictions if p is not None]
    return {
        "accuracy": sum(e == p for e, p in predictions) / len(predictions),
        "recall": sum(e == p for e, p in positives) / len(positives),
        "wrong": sum(e != p for e, p in proposed) / len(proposed) if proposed else 0.0,
        "unneeded": sum(p is not None for p in negatives) / len(negatives),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="保存済みの結果を使わず API を呼び直す")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--agent", action="store_true", help="エージェントの読み込みで比べる")
    parser.add_argument(
        "--logic",
        choices=("two_stage", "cookbook"),
        default=os.getenv("SKILL_LOGIC") or "two_stage",
        help="--agent で使う GPT-6 Luna の方式",
    )
    parser.add_argument(
        "--dataset",
        choices=tuple(DATA_DIRS),
        default=os.getenv("SKILL_DATASET") or "easy",
        help="easy: 30 スキル・150 件、hard: 100 スキル・200 件（クックブック相当の難易度）",
    )
    parser.add_argument(
        "--model",
        default=os.getenv("GEMINI_MODEL") or DEFAULT_LLM_MODEL,
        help="Gemini を使う方式とエージェントのモデル",
    )
    args = parser.parse_args()
    use_dataset(args.dataset, args.model)

    if args.agent:
        path = Path(str(AGENT_PATH).format(logic=args.logic))
        if path.exists() and not args.refresh:
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        else:
            rows = collect_agent(args.logic, args.workers)
        report_agent(rows, args.logic)
        return

    if RAW_PATH.exists() and not args.refresh:
        rows = [json.loads(line) for line in RAW_PATH.read_text(encoding="utf-8").splitlines()]
    else:
        rows = collect(args.workers) if LLM_MODEL == DEFAULT_LLM_MODEL else collect_llm_only(args.workers)
    if fill_advice(rows, args.workers):
        RAW_PATH.parent.mkdir(parents=True, exist_ok=True)
        RAW_PATH.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    dev = [row for row in rows if row["split"] == "dev"]
    test = [row for row in rows if row["split"] == "test"]

    print(f"評価用 {len(test)} 件（しきい値は調整用 {len(dev)} 件で決定）\n")
    print("| 方式 | しきい値 | 正解率 | 選択再現率 | 誤提案率 | 不要提案率 | 遅延 p50 |")
    print("| --- | --- | ---: | ---: | ---: | ---: | ---: |")
    table = []
    for name, predict, grid, latency in METHODS:
        th = max(grid, key=lambda value: metrics(dev, predict, value)["accuracy"])
        m = metrics(test, predict, th)
        label = "—" if th is None else (f"類似度 {th:.2f}" if isinstance(th, float) else f"fit {th[0]:.2f} / gap {th[1]:.2f}")
        p50 = statistics.median(latency(row) for row in test)
        table.append({"name": name, "label": label, **m, "p50": p50})
    # 列ごとの最良値と、正解率が最も高く同率なら遅延が短い方式に ★ を付ける
    best = {key: max(r[key] for r in table) for key in ("accuracy", "recall")}
    best |= {key: min(r[key] for r in table) for key in ("wrong", "unneeded", "p50")}
    winner = max(table, key=lambda r: (r["accuracy"], -r["p50"]))
    for r in table:
        cells = [star(f"{r[key]:.1%}", r[key] == best[key]) for key in ("accuracy", "recall", "wrong", "unneeded")]
        cells.append(star(f"{r['p50']:,.0f} ms", r["p50"] == best["p50"]))
        print(f"| {star(r['name'], r is winner)} | {r['label']} | {' | '.join(cells)} |")
    positives = [row for row in test if row["expected"] is not None]
    hit = sum(row["expected"] in [s for s, _ in row["top"]] for row in positives)
    print(f"\n埋め込み上位 {TOP_K} 件に正解スキルが残った割合: {hit / len(positives):.1%}")


if __name__ == "__main__":
    main()
