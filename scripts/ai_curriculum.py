# -*- coding: utf-8 -*-
"""AI(Claude)로 커리큘럼 차시를 고르는 부분. app.py 가 import 해서 쓴다.

역할 분담:
  AI   -- 어떤 차시가 대상·주제에 맞는지, 주차 순서와 테마, 학습목표·선정 사유·설계 의도 문장
  코드 -- 후보 검색, 재생시간 합산, 범위 맞추기(pack_weeks.best_subset), 차시 코드 실재 검증
AI에게 분 단위 합계를 계산시키지 않는다. AI가 적은 숫자는 쓰지 않는다.

데이터는 app.py 가 읽어 둔 DataFrame(data/segments_index.json)만 쓴다. 새 데이터를 만들지 않는다.
"""
import json
import re

import anthropic

import pack_weeks

MAX_TOOL_CALLS = 15          # 도구 호출 최대 15회
MAX_TOKENS_PER_CALL = 50_000  # 한 번 호출 입력이 이보다 크면 막는다
SOFT_TOKENS = 35_000          # 검색 결과가 쌓여 이만큼 되면 더 찾지 않고 구성으로 넘어간다(5만 한도에 닿기 전에)
MAX_OUTPUT_TOKENS = 16_000
SEARCH_LIMIT_DEFAULT, SEARCH_LIMIT_MAX = 30, 50
SUMMARY_ONE_LINE = 70         # 검색 결과의 '요약 한 줄' 글자 수(입력 토큰을 아끼려고 자른다)

# 비용 표시용. claude-haiku-5-5 공시 단가(USD / 100만 토큰, 프롬프트 10만 토큰 이하 구간).
# 환율은 고정 가정값이다(실제 청구는 USD). 바꾸려면 이 두 줄만 고친다.
PRICE_PER_MTOK = {"claude-haiku-5-5": (0.10, 0.50)}
KRW_PER_USD = 1400

NO_TOPIC = "특별히 지정된 주제 없음 — 대상에 맞는 전반적인 입문 과정으로 구성할 것"

SYSTEM_PROMPT = """너는 한국학 온라인 강좌의 커리큘럼을 설계한다.
list_courses 로 전체를 먼저 파악하고, search_segments 로 대상과
주제에 맞는 차시를 찾아라. 충분히 찾기 전에 결론을 내지 마라.
분 단위 합계는 네가 계산하지 마라. 프로그램이 계산한다.

사전 지식 수준에 따라 앞부분 주차의 출발점을 바꿔라.
  전혀 없음       → 대중문화·일상에서 출발, 제도·법률은 뒤로
  드라마·음악 정도 → 대중문화를 발판 삼아 사회·역사로
  기초는 있음      → 역사·사회 구조에서 바로 시작
  전공 수준        → 제도·정책·쟁점 중심, 입문 차시는 넣지 마라

다루고 싶은 내용이 지정되어 있으면 그것을 과정의 축으로 삼되,
배경 지식이 없으면 이해할 수 없는 주제는 앞 주차에 디딤돌을 놓아라.
지정된 내용만으로 주차를 다 채울 수 없으면 억지로 늘리지 말고,
인접 주제로 넓힌 뒤 왜 넓혔는지 설계 의도에 적어라.

[사전 지식과 주제가 충돌할 때]
주제(topic)는 "무엇을 다루는가"이지 "어디서 시작하는가"가 아니다.
출발점은 언제나 사전 지식 수준이 정한다. 둘이 충돌하면 사전 지식이 이긴다.
"전혀 없음" 또는 "드라마·음악 정도"인데 주제가 제도·정책·경제처럼
배경 지식을 요구하는 것이면, 1~2주차는 반드시 그 주제로 들어가는
디딤돌(일상·대중문화·역사적 배경)로 채워라. 3주차부터 주제로 들어간다.
왜 그렇게 했는지 설계 의도에 한 줄 적어라.

[작업 규칙]
- 도구 호출은 모두 합쳐 최대 15회다. 검색어는 짧은 한국어 낱말(예: "공공외교", "한류")이 잘 걸린다.
- segment_code 는 도구 결과에 실제로 나온 것만 써라. 비슷하게 지어낸 코드는 프로그램이 걸러 버린다.
- 같은 차시를 두 주차에 넣지 마라.
- 주차마다 차시를 넉넉히 넣어라(안내된 개수의 위쪽). 시청 시간이 넘치면 프로그램이 관련이 약한 것부터 빼고,
  모자라면 네가 고르지 않은 차시로 채우게 되므로 모자라지 않게 하는 편이 낫다.
- 주차 수는 요청한 수와 정확히 같아야 한다.
- 다 찾았으면 설명 없이 아래 JSON 객체 하나만 출력하라(코드블록 표시 없이).
{
  "과목명": "...",
  "설계의도": "왜 이렇게 배열했는지 3~5문장",
  "과목목표": ["...", "...", "..."],
  "주차": [
    {"주차": 1,
     "테마": "...",
     "학습목표": ["...", "..."],
     "차시": [{"segment_code": "...", "선정사유": "한 줄"}]}
  ]
}"""

TOOLS = [
    {
        "name": "list_courses",
        "description": "K-ROAD 한국학 강좌 전체 목록(연차, 강좌코드, 강좌명, 차시 수)을 돌려준다. 전체 지형을 먼저 볼 때 쓴다.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "search_segments",
        "description": ("차시명·요약·키워드에서 query 를 찾아 차시 목록을 돌려준다. "
                        "각 항목: segment_code, 강좌명, 주차, 차시명, 요약 한 줄, 분. "
                        "강의 안내·정리 차시는 결과에서 뺀다."),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "찾을 말(한국어 낱말 권장)"},
                "limit": {"type": "integer", "description": "최대 결과 수(기본 30, 최대 50)"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_segment",
        "description": "그 차시의 전체 요약과 키워드를 돌려준다.",
        "input_schema": {
            "type": "object",
            "properties": {"segment_code": {"type": "string"}},
            "required": ["segment_code"],
            "additionalProperties": False,
        },
    },
]


class AIUnavailable(Exception):
    """AI를 쓸 수 없을 때(키 없음·잔액 없음·한도 초과 등). message 는 화면에 그대로 보여 줄 문장."""


# ---------------------------------------------------------------- 도구 3개
def _one_line(text, n=SUMMARY_ONE_LINE):
    text = re.split(r"(?<=[.!?다])\s", str(text).strip(), maxsplit=1)[0]
    return text if len(text) <= n else text[: n - 1] + "…"


def tool_list_courses(pool):
    g = pool.groupby(["year", "course_code", "course_title_ko"]).size().reset_index(name="n")
    rows = [f"Y{int(r.year)} | {r.course_code} | {r.course_title_ko} | {int(r.n)}개"
            for r in g.sort_values(["year", "course_code"]).itertuples()]
    return {"text": f"강좌 {len(rows)}개 (연차 | 강좌코드 | 강좌명 | 차시 수)\n" + "\n".join(rows),
            "count": len(rows), "codes": []}


def tool_search_segments(pool, query, limit=SEARCH_LIMIT_DEFAULT):
    q = str(query or "").strip().lower()
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = SEARCH_LIMIT_DEFAULT
    limit = max(1, min(limit, SEARCH_LIMIT_MAX))
    if not q:
        return {"text": "검색어가 비어 있습니다.", "count": 0, "codes": []}
    pool = pool[~pool["is_meta_or_intro"]]   # 강의 안내·정리 차시는 후보로 내놓지 않는다
    hay = pool["haystack"]
    phrase = hay.str.contains(q, regex=False)
    tokens = [t for t in re.split(r"[\s,·/]+", q) if len(t) >= 2]
    score = phrase.astype(int) * 100
    for t in tokens:
        score = score + hay.str.contains(t, regex=False).astype(int)
    hit = pool[score > 0].assign(_s=score[score > 0]).sort_values(
        ["_s", "year", "course_code", "week", "unit"], ascending=[False, True, True, True, True])
    total = len(hit)
    rows = [f"{r.segment_code} | {r.course_title_ko} | {int(r.week)}주 | {r.segment_title_ko} | "
            f"{_one_line(r.summary)} | {r.minutes:.1f}분" for r in hit.head(limit).itertuples()]
    head = f"'{query}' 검색 결과 {total}건 중 {len(rows)}건 (segment_code | 강좌명 | 주차 | 차시명 | 요약 | 분)"
    return {"text": head + ("\n" + "\n".join(rows) if rows else ""), "count": total,
            "codes": list(hit.head(limit)["segment_code"])}


def tool_get_segment(df, code):
    code = str(code or "").strip()
    if code not in df.index:
        return {"text": f"{code}: 그런 차시 코드는 없습니다.", "count": 0, "codes": [], "error": True}
    r = df.loc[code]
    text = (f"{code}\n강좌: {r['course_title_ko']} (Y{int(r['year'])}, {int(r['week'])}주 {int(r['unit'])}차시)\n"
            f"차시명: {r['segment_title_ko']}\n분: {r['minutes']:.1f}\n"
            f"요약: {r['summary']}\n키워드: {r['keywords_str']}")
    return {"text": text, "count": 1, "codes": [code], "title": str(r["segment_title_ko"])}


# ---------------------------------------------------------------- 대화 루프
def _usage_cost(model, in_tok, out_tok):
    p_in, p_out = PRICE_PER_MTOK.get(model, (None, None))
    if p_in is None:
        return None
    usd = in_tok / 1e6 * p_in + out_tok / 1e6 * p_out
    return {"usd": usd, "krw": usd * KRW_PER_USD}


def _parse_json(text):
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("JSON 객체를 찾지 못했습니다")
    obj = json.loads(t[a: b + 1])
    if not isinstance(obj, dict) or not isinstance(obj.get("주차"), list):
        raise ValueError("'주차' 목록이 없습니다")
    return obj


# 잔액·지출 한도 관련 오류 코드(SDK 의 _error_classes 에 정의된 error.details.error_code 값)
BILLING_ERROR_CODES = {"linked_organization_billing_unavailable", "linked_organization_spend_limit_reached"}
SPEND_LIMIT_ERROR_CODES = {"contract_spend_limit_reached", "enforced_spend_limit_reached"}


def _is_billing_error(e):
    """잔액 부족 판정. 문구는 바뀔 수 있으므로 구조화된 정보를 먼저 본다:
    error.type == "billing_error", HTTP 402(결제 필요), error_code. 문구의 "credit" 은 마지막 보조 수단."""
    if not isinstance(e, anthropic.APIStatusError):
        return False
    if getattr(e, "type", None) == "billing_error" or e.status_code == 402:
        return True
    if getattr(e, "error_code", None) in BILLING_ERROR_CODES:
        return True
    msg = (getattr(e, "api_message", None) or getattr(e, "message", "") or "").lower()
    return isinstance(e, anthropic.BadRequestError) and ("credit" in msg or "balance" in msg)


def _human_error(e):
    """API 오류를 사람이 읽을 문장으로. 원인 + 다음 행동."""
    msg = getattr(e, "message", str(e))
    if _is_billing_error(e):
        return "AI 계정 잔액이 부족해 AI 없이 짰습니다. 관리자에게 충전을 요청해 주세요."
    if getattr(e, "error_code", None) in SPEND_LIMIT_ERROR_CODES:
        return "AI 계정의 지출 한도에 도달해 AI 없이 짰습니다. 관리자에게 한도 조정을 요청해 주세요."
    if isinstance(e, anthropic.AuthenticationError):
        return "AI 키가 맞지 않아 AI 없이 짰습니다. 관리자에게 API 키 확인을 요청해 주세요."
    if isinstance(e, anthropic.PermissionDeniedError):
        return "이 API 키로는 AI 모델을 쓸 권한이 없어 AI 없이 짰습니다. 관리자에게 문의해 주세요."
    if isinstance(e, anthropic.NotFoundError):
        return "설정된 AI 모델 이름을 찾지 못해 AI 없이 짰습니다. 관리자에게 모델 설정 확인을 요청해 주세요."
    if isinstance(e, anthropic.RateLimitError):
        return "AI 사용량 한도에 걸려 AI 없이 짰습니다. 잠시 뒤 '전체 다시 짜기'를 눌러 주세요."
    if isinstance(e, anthropic.APIConnectionError):
        return "AI 서버에 연결하지 못해 AI 없이 짰습니다. 인터넷 연결을 확인하고 다시 시도해 주세요."
    if isinstance(e, anthropic.APIStatusError) and e.status_code >= 500:
        return "AI 서버가 잠시 응답하지 않아 AI 없이 짰습니다. 잠시 뒤 다시 시도해 주세요."
    return f"AI 호출 중 오류가 나서 AI 없이 짰습니다({msg[:120]}). 잠시 뒤 다시 시도해 주세요."


def run_ai(client, model, df, pool, inputs, on_step=lambda s: None, meter=None):
    """AI와 도구 대화를 돌려 JSON 구성을 받는다.
    반환: {"plan", "searches", "tool_calls", "seen_codes", "usage"}. 쓸 수 없으면 AIUnavailable.
    meter(dict)를 넘기면 중간에 실패해도 실제로 응답을 받은 호출 수·토큰이 거기 남는다(세션 횟수 제한용)."""
    lo, hi, n_weeks = inputs["view_min"], inputs["view_max"], inputs["n_weeks"]
    avg = float(pool["minutes"].mean()) if len(pool) else float(df["minutes"].mean())
    topic = (inputs.get("topic") or "").strip() or NO_TOPIC
    user = (f"대상: {inputs['audience']}\n"
            f"사전 지식 수준: {inputs['prior']}\n"
            f"다루고 싶은 내용: {topic}\n"
            f"기간: {n_weeks}주, 1회 수업 {inputs['class_min']}분, 그중 영상 시청은 주당 {lo:g}~{hi:g}분\n"
            f"참고: 차시 하나는 평균 {avg:.0f}분이라 주차당 대략 {max(1, round(lo / avg))}~{max(1, round(hi / avg))}개가 "
            f"들어간다. 정확한 분 합계는 프로그램이 계산해 맞춘다.\n"
            f"주차는 정확히 {n_weeks}개로 짜라.")
    messages = [{"role": "user", "content": user}]
    usage = meter if meter is not None else {}
    usage.update(input=0, output=0, calls=0)   # calls: 응답을 받은(토큰을 쓴) messages.create 횟수
    searches, seen = [], []
    tool_calls = 0
    force_final = False
    json_retry_used = False

    def _call(tool_choice):
        kwargs = dict(model=model, system=SYSTEM_PROMPT, tools=TOOLS, messages=messages)
        est = client.messages.count_tokens(**kwargs).input_tokens
        if est > MAX_TOKENS_PER_CALL:
            raise AIUnavailable(f"AI에 보낼 내용이 {est:,}토큰으로 한도({MAX_TOKENS_PER_CALL:,})를 넘어 "
                                "AI 없이 짰습니다. '전체 다시 짜기'로 다시 시도해 주세요.")
        resp = client.messages.create(max_tokens=MAX_OUTPUT_TOKENS, tool_choice=tool_choice,
                                      output_config={"effort": "medium"}, **kwargs)
        usage["input"] += resp.usage.input_tokens
        usage["output"] += resp.usage.output_tokens
        usage["calls"] += 1
        return resp

    try:
        while True:
            resp = _call({"type": "none"} if force_final else {"type": "auto"})
            if resp.stop_reason == "refusal":
                raise AIUnavailable("AI가 이 요청을 처리하지 않겠다고 답해 AI 없이 짰습니다. 대상·주제 문구를 바꿔 다시 시도해 주세요.")
            messages.append({"role": "assistant", "content": resp.content})
            uses = [b for b in resp.content if b.type == "tool_use"]
            if resp.stop_reason == "tool_use" and uses:
                results = []
                for b in uses:
                    tool_calls += 1
                    if tool_calls > MAX_TOOL_CALLS:
                        results.append({"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                                        "content": "도구 호출 한도(15회)를 넘어 실행하지 않았다."})
                        continue
                    args = b.input or {}
                    if b.name == "list_courses":
                        r = tool_list_courses(pool)
                        on_step(f"전체 강좌 목록 확인 — {r['count']}개 강좌")
                    elif b.name == "search_segments":
                        r = tool_search_segments(pool, args.get("query", ""), args.get("limit", SEARCH_LIMIT_DEFAULT))
                        searches.append({"query": str(args.get("query", "")), "count": r["count"]})
                        on_step(f"\"{args.get('query', '')}\" 검색 — {r['count']}건")
                    elif b.name == "get_segment":
                        r = tool_get_segment(df, args.get("segment_code", ""))
                        on_step(f"차시 내용 확인 — {r.get('title', args.get('segment_code', ''))}")
                    else:
                        r = {"text": f"{b.name}: 없는 도구", "codes": [], "error": True}
                    seen.extend(r["codes"])
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": r["text"],
                                    **({"is_error": True} if r.get("error") else {})})
                if tool_calls >= MAX_TOOL_CALLS:
                    force_final = True
                    results.append({"type": "text", "text": "도구 호출 한도(15회)에 도달했다. 더 찾지 말고 "
                                                            "지금까지 찾은 차시로 최종 JSON 하나만 출력하라."})
                messages.append({"role": "user", "content": results})
                if not force_final:
                    est = client.messages.count_tokens(model=model, system=SYSTEM_PROMPT, tools=TOOLS,
                                                       messages=messages).input_tokens
                    if est > SOFT_TOKENS:   # 검색 결과가 충분히 쌓였다 -- 5만 한도 전에 구성으로 넘긴다
                        force_final = True
                        results.append({"type": "text", "text": "검색 결과가 충분히 쌓였다. 더 찾지 말고 "
                                                                "지금까지 찾은 차시로 최종 JSON 하나만 출력하라."})
                        on_step("검색 결과가 충분해 구성으로 넘어감")
                continue

            text = "".join(b.text for b in resp.content if b.type == "text")
            on_step("주차 구성 짜는 중")
            try:
                plan = _parse_json(text)
                break
            except (ValueError, json.JSONDecodeError) as e:
                if json_retry_used:  # 한 번만 재시도
                    raise AIUnavailable(f"AI 답을 두 번 읽지 못해({e}) AI 없이 짰습니다. "
                                        "'전체 다시 짜기'로 다시 시도할 수 있습니다.")
                json_retry_used = True
                force_final = True
                messages.append({"role": "user", "content": "방금 답을 JSON 으로 읽지 못했다. 설명·코드블록 없이 "
                                                            "지시한 형식의 JSON 객체 하나만 다시 출력하라."})
    except AIUnavailable:
        raise
    except anthropic.APIError as e:
        raise AIUnavailable(_human_error(e)) from e

    return {"plan": plan, "searches": searches, "tool_calls": min(tool_calls, MAX_TOOL_CALLS),
            "seen_codes": list(dict.fromkeys(seen)), "usage": usage,
            "cost": _usage_cost(model, usage["input"], usage["output"])}


# ---------------------------------------------------------------- 검증
def _week_text(wk):
    return " ".join([str(wk.get("테마", ""))] + [str(x) for x in (wk.get("학습목표") or [])])


def relevance(df, code, text):
    """주차 테마·학습목표 낱말이 그 차시의 차시명·요약·키워드에 몇 개 나오는지(코드가 계산하는 관련도)."""
    toks = {t for t in re.split(r"[\s,·/()\[\]\"'.:;!?~-]+", text.lower()) if len(t) >= 2}
    hay = df.at[code, "haystack"]
    return sum(1 for t in toks if t in hay)


def verify_and_fit(df, pool_codes, ai, n_weeks, lo, hi, on_step=lambda s: None):
    """AI 구성을 검증하고 시청 시간을 코드가 맞춘다. 반환: (weeks 목록, 검증 통계)."""
    plan = ai["plan"]
    pool_set = set(pool_codes)
    stats = {"checked": 0, "fake": [], "out_of_filter": [], "dup": [], "extra_weeks": 0,
             "adjusted": [], "supplemented": [], "empty": []}
    by_week = {}
    for wk in plan.get("주차") or []:
        try:
            w = int(wk.get("주차"))
        except (TypeError, ValueError):
            stats["extra_weeks"] += 1
            continue
        if not 1 <= w <= n_weeks or w in by_week:
            stats["extra_weeks"] += 1
            continue
        by_week[w] = wk

    used = set()
    weeks = []
    for w in range(1, n_weeks + 1):
        wk = by_week.get(w)
        res = {"week": w, "chosen": [], "dropped": [], "total_min": 0.0, "status": "empty", "why": "",
               "window": [], "cut_count": 0, "theme": "", "objectives": [], "reasons": {}, "notes": []}
        if wk is None:
            res["why"] = "AI가 이 주차를 구성하지 않았습니다."
            stats["empty"].append(w)
            weeks.append(res)
            continue
        res["theme"] = str(wk.get("테마", "")).strip()
        res["objectives"] = [str(x).strip() for x in (wk.get("학습목표") or []) if str(x).strip()]
        n_fake = n_dup = 0
        for item in wk.get("차시") or []:
            code = str((item or {}).get("segment_code", "")).strip() if isinstance(item, dict) else str(item).strip()
            stats["checked"] += 1
            if code not in df.index:                   # (a) 실재 대조
                stats["fake"].append(code); n_fake += 1
                continue
            if code not in pool_set:                   # 세부 설정(연차·강좌·안내 차시) 밖
                stats["out_of_filter"].append(code)
                continue
            if code in used:                           # (b) 중복은 뒤쪽을 뺀다
                stats["dup"].append(code); n_dup += 1
                continue
            used.add(code)
            res["chosen"].append(code)
            res["reasons"][code] = str((item or {}).get("선정사유", "")).strip() if isinstance(item, dict) else ""
        if n_fake:
            res["notes"].append(f"AI가 적은 코드 중 실제로 없는 {n_fake}건을 뺐습니다.")
        if n_dup:
            res["notes"].append(f"앞 주차와 겹친 {n_dup}건을 뺐습니다.")
        weeks.append(res)

    if stats["fake"]:
        on_step(f"차시 코드 검증 — 가짜 {len(stats['fake'])}건 제외")
    else:
        on_step(f"차시 코드 검증 — {stats['checked']}건 모두 실재 확인")

    # (c)(d) 시청 시간은 코드가 합산하고, 범위 밖이면 best_subset 으로 맞춘다
    on_step("시청 시간 맞추기")
    unused_seen = [c for c in ai.get("seen_codes", []) if c in pool_set]
    for res in weeks:
        w = res["week"]
        minutes = lambda c: float(df.at[c, "minutes"])
        total = sum(minutes(c) for c in res["chosen"])
        wtext = _week_text({"테마": res["theme"], "학습목표": res["objectives"]})
        if res["chosen"] and lo <= total <= hi:
            res.update(total_min=round(total, 1), status="ok", window=list(res["chosen"]))
            continue
        if not res["theme"] and not res["chosen"]:
            continue  # AI가 아예 안 짠 주차 -- (e) 빈 주차로 남긴다
        if total < lo:  # 모자람: 같은 주제의 아직 안 쓴 후보에서 보충
            spare = [c for c in unused_seen if c not in used and minutes(c) <= hi]
            spare.sort(key=lambda c: -relevance(df, c, wtext))
            spare = [c for c in spare if relevance(df, c, wtext) > 0][: max(0, pack_weeks.MAX_CANDIDATES - len(res["chosen"]))]
            items = [(c, minutes(c)) for c in res["chosen"] + spare]
            if items:
                sel, t, st_, why, cut = pack_weeks.best_subset(items, lo, hi, must_include=set(res["chosen"]))
                new = [items[i][0] for i in sorted(sel)]
                added = [c for c in new if c not in res["chosen"]]
                for c in added:
                    used.add(c)
                    res["reasons"][c] = "(프로그램 보충) 같은 주제 검색 결과에서 시청 시간을 맞추려고 더했습니다."
                if added:
                    stats["supplemented"].append(w)
                    res["notes"].append(f"시청 시간이 모자라 같은 주제 후보 {len(added)}개를 프로그램이 더했습니다.")
                res["chosen"] = new
                total = t
        elif total > hi:  # 넘침: 테마와 관련이 약한 것부터 뺀다
            ranked = sorted(res["chosen"], key=lambda c: relevance(df, c, wtext))
            weak = set(ranked[: max(1, len(ranked) // 2)])
            items = [(c, minutes(c)) for c in res["chosen"]]
            sel, t, st_, why, cut = pack_weeks.best_subset(items, lo, hi, prefer_drop=weak)
            new = [items[i][0] for i in sorted(sel)]
            removed = [c for c in res["chosen"] if c not in new]
            for c in removed:
                used.discard(c)
            if removed:
                stats["adjusted"].append(w)
                res["notes"].append(f"시청 시간이 넘쳐 테마와 관련이 약한 {len(removed)}개를 뺐습니다.")
                res["dropped"] = removed
            res["chosen"] = new
            total = t
        total = sum(minutes(c) for c in res["chosen"])  # 최종 합계는 항상 다시 계산
        res["total_min"] = round(total, 1)
        res["window"] = list(res["chosen"])
        if not res["chosen"]:
            res["status"] = "empty"
            res["why"] = ("AI가 넣은 차시가 모두 검증에서 빠졌고, 같은 주제의 남은 후보도 없습니다."
                          if not res["why"] else res["why"])
        else:
            res["status"] = "ok" if lo <= total <= hi else "no_fit"
    for res in weeks:
        if res["status"] == "empty" and res["week"] not in stats["empty"]:
            stats["empty"].append(res["week"])
    stats["empty"].sort()
    return weeks, stats


def generate(client, model, df, pool, inputs, on_step=lambda s: None, meter=None):
    """AI 호출 + 검증 + 시간 맞추기까지. app.py 와 시험 스크립트가 같은 함수를 쓴다."""
    ai = run_ai(client, model, df, pool, inputs, on_step, meter)
    weeks, stats = verify_and_fit(df, list(pool["segment_code"]), ai, inputs["n_weeks"],
                                  inputs["view_min"], inputs["view_max"], on_step)
    plan = ai["plan"]
    return {
        "weeks": weeks, "n_weeks": inputs["n_weeks"],
        "min_minutes": inputs["view_min"], "max_minutes": inputs["view_max"],
        "years": inputs["years"], "courses": inputs["courses"], "hide_meta": inputs["hide_meta"],
        "cursor": 0, "pool_size": len(pool),
        "ai": {"과목명": str(plan.get("과목명", "")).strip(),
               "설계의도": str(plan.get("설계의도", "")).strip(),
               "과목목표": [str(x).strip() for x in (plan.get("과목목표") or []) if str(x).strip()],
               "verify": stats, "searches": ai["searches"], "tool_calls": ai["tool_calls"],
               "usage": ai["usage"], "cost": ai["cost"], "model": model},
        "ai_pool": ai["seen_codes"], "ai_tried": [],
    }
