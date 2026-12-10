"""OpenAI の Decisions API（GPT-6 Luna）でエージェントが参照するスキルを 1 件まで提案する。"""

import argparse
import json
import os
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MODEL = "gpt-6-luna"
SAMPLE_MESSAGE = "先月の請求書の内訳を確認したい"
# easy: 30 スキル・150 件（難易度低）、hard: 100 スキル・200 件（クックブック相当の難易度）
DATA_DIRS = {"easy": Path(__file__).parent / "data", "hard": Path(__file__).parent / "data" / "hard"}


def load_catalog(dataset):
    return json.loads((DATA_DIRS[dataset] / "skills.json").read_text(encoding="utf-8"))


def threshold(value):
    number = float(value)
    if not 0 <= number <= 1:
        raise argparse.ArgumentTypeError("しきい値は 0 以上 1 以下にしてください")
    return number


def post_json(url, headers, body, retries=3):
    """JSON を POST する。HTTP 429・5xx・接続エラー・タイムアウトは待ってから再試行する。"""
    request = Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
    )
    for attempt in range(retries + 1):
        try:
            with urlopen(request, timeout=60) as response:
                return json.load(response)
        except HTTPError as error:
            if attempt == retries or (error.code != 429 and error.code < 500):
                raise
        except (URLError, TimeoutError):
            if attempt == retries:
                raise
        time.sleep(2**attempt)


def request_answers(base_url, api_key, state, questions):
    """OpenAI Decisions API。質問 ID をキーにした noul・choice の辞書を、API の配列形式に変換して送り、回答も同じ形に戻す。"""
    items = []
    for name, question in questions.items():
        if question["type"] == "noul":
            items.append({"type": "predicate", "name": name, "instructions": question["instructions"]})
        else:
            items.append({
                "type": "choice",
                "name": name,
                "instructions": question["instructions"],
                "choices": [{"value": value, "description": text} for value, text in question["criteria"].items()],
            })
    data = post_json(
        f"{base_url.rstrip('/')}/decisions",
        {"Authorization": f"Bearer {api_key}"},
        {"model": MODEL, "input": json.dumps(state, ensure_ascii=False), "questions": items},
    )
    answers = {}
    for answer in data["answers"]:
        if answer["type"] == "refusal":
            raise ValueError(f"{answer['name']} の判定が拒否されました")
        if answer["type"] == "predicate":
            answers[answer["name"]] = {"noul": answer["probability"]}
        else:
            answers[answer["name"]] = {"choice": answer["choice"], "probabilities": answer["probabilities"]}
    return answers


def probability(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        raise ValueError("確率が範囲外です")
    return value


def select_skill(message, catalog, query, min_fit, min_gap):
    if not catalog:
        return {"choice_only": None, "recommended": None, "fit": {}}

    candidates = list(catalog)
    first_choice = candidates[0]
    if len(candidates) > 1:
        ranking = query(
            {"message": message},
            {
                "rank": {
                    "type": "choice",
                    "instructions": "message の依頼に最も関連するガイドを選ぶ。",
                    "criteria": {skill_id: skill["summary"] for skill_id, skill in catalog.items()},
                }
            },
        )["rank"]
        first_choice = ranking["choice"]
        if first_choice not in catalog:
            raise ValueError("候補にないスキルです")
        probabilities = {
            skill_id: probability(ranking["probabilities"][skill_id]) for skill_id in candidates
        }
        candidates.sort(
            key=lambda skill_id: (probabilities[skill_id], skill_id == first_choice), reverse=True
        )
    shortlist = candidates[:3]

    answers = query(
        {"message": message, "guides": {skill_id: catalog[skill_id]["details"] for skill_id in shortlist}},
        {
            skill_id: {
                "type": "noul",
                "instructions": (
                    f"message に具体的な依頼があり、guides 内の {skill_id} が"
                    "その主な依頼に答えるために役立つか。"
                ),
            }
            for skill_id in shortlist
        },
    )
    fit = {skill_id: probability(answers[skill_id]["noul"]) for skill_id in shortlist}
    return {"choice_only": first_choice, "recommended": decide(fit, min_fit, min_gap), "fit": fit}


# TypeSafe のクックブック（Skill suggestion）のしきい値
SHORTLIST = 3
ACTION_THRESHOLD = 0.30
NAMED_THRESHOLD = 0.50
FITS_THRESHOLD = 0.30
GATES = {
    "acts_on_user_system": "利用者のアカウント、データ、設定に対する操作や確認を求めているか。",
    "would_follow_documented_procedure": "サポート担当者が手順書や社内資料を参照して対応する依頼か。",
    "prose_suffices": "一般的な知識の文章だけで、依頼に完全に答えられるか。",
}


def suggest_cookbook(message, catalog, query):
    """クックブックの方式。スキルが要る依頼かを判定し、上位 3 件を再判定して 1 件まで提案する。"""
    state = {"request": message, "recent_context": ""}
    wide = query(
        state,
        {
            "which": {
                "type": "choice",
                "instructions": "利用者の最新の依頼に対応するために読み込むべきスキルがあれば、どれか。",
                "criteria": {skill_id: skill["summary"] for skill_id, skill in catalog.items()},
            },
            **{f"gate__{key}": {"type": "noul", "instructions": text} for key, text in GATES.items()},
            "named": {
                "type": "noul",
                "instructions": "特定の機能、設定、書類、手続きを名指しして求めているか。",
            },
        },
    )
    gates = [probability(wide[f"gate__{key}"]["noul"]) for key in GATES]
    gates[-1] = 1 - gates[-1]  # prose_suffices は反転する
    action = sum(gates) / len(gates)
    named = probability(wide["named"]["noul"])
    result = {"recommended": None, "action": round(action, 4), "named": named, "fit": {}}
    if action < ACTION_THRESHOLD and named < NAMED_THRESHOLD:
        return result

    ranking = wide["which"]["probabilities"]
    shortlist = sorted(catalog, key=lambda skill_id: probability(ranking[skill_id]), reverse=True)[:SHORTLIST]
    narrow = query(
        state,
        {
            "which": {
                "type": "choice",
                "instructions": "これらのスキルのうち、利用者の最新の依頼に対して読み込むべきものはちょうど 1 つある。",
                "criteria": {
                    skill_id: f"{catalog[skill_id]['summary']} — {catalog[skill_id]['details']}"
                    for skill_id in shortlist
                },
            },
            **{
                f"fits__{skill_id}": {
                    "type": "noul",
                    "instructions": (
                        f"スキル {skill_id}（{catalog[skill_id]['details']}）は、"
                        "依頼で求められている具体的な作業に対応できるか。"
                    ),
                }
                for skill_id in shortlist
            },
        },
    )
    result["fit"] = {skill_id: probability(narrow[f"fits__{skill_id}"]["noul"]) for skill_id in shortlist}
    winner = narrow["which"]["choice"]
    if winner not in shortlist:
        raise ValueError("候補にないスキルです")
    # クックブックと同じく、しきい値は選ばれた候補ではなく fits の最大値で判定する
    if max(result["fit"].values()) >= FITS_THRESHOLD:
        result["recommended"] = winner
    return result


def suggest(logic, message, catalog, query, min_fit=0.70, min_gap=0.15):
    """--logic で選んだ方式で提案する。"""
    if logic == "cookbook":
        return suggest_cookbook(message, catalog, query)
    return select_skill(message, catalog, query, min_fit, min_gap)


def decide(fit, min_fit, min_gap):
    """適合確率が下限以上で、2 位との差も十分な候補だけを提案する。"""
    if not fit:
        return None
    ranked = sorted(fit, key=fit.__getitem__, reverse=True)
    best = ranked[0]
    has_margin = len(ranked) == 1 or fit[best] - fit[ranked[1]] >= min_gap
    return best if fit[best] >= min_fit and has_margin else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--message", default=os.getenv("DECISION_MESSAGE") or SAMPLE_MESSAGE)
    parser.add_argument(
        "--logic",
        choices=("two_stage", "cookbook"),
        default=os.getenv("SKILL_LOGIC") or "two_stage",
        help="two_stage: Choice ＋ Noul の 2 段方式、cookbook: TypeSafe のクックブック方式",
    )
    parser.add_argument(
        "--dataset",
        choices=tuple(DATA_DIRS),
        default=os.getenv("SKILL_DATASET") or "easy",
        help="easy: 30 スキル、hard: 100 スキル",
    )
    parser.add_argument("--min-fit", type=threshold, default=os.getenv("DECISION_MIN_FIT", "0.70"))
    parser.add_argument("--min-gap", type=threshold, default=os.getenv("DECISION_MIN_GAP", "0.15"))
    args = parser.parse_args()

    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        parser.error("OPENAI_API_KEY を設定してください")
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")

    def query(state, questions):
        return request_answers(base_url, api_key, state, questions)

    try:
        catalog = load_catalog(args.dataset)
        result = suggest(args.logic, args.message, catalog, query, args.min_fit, args.min_gap)
    except HTTPError as error:
        raise SystemExit(f"OpenAI Decisions API: HTTP {error.code}") from None
    except (URLError, TimeoutError):
        raise SystemExit("OpenAI Decisions API に接続できないか、応答がタイムアウトしました") from None
    except (ValueError, TypeError, KeyError):
        raise SystemExit("OpenAI Decisions API の応答形式を確認してください") from None

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
