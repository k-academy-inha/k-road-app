# -*- coding: utf-8 -*-
"""K-ROAD 커리큘럼 생성기 (Streamlit).

AI(Claude)가 대상·주제에 맞는 차시를 찾아 고르고(scripts/ai_curriculum.py), 시간 계산과 코드 검증은 코드가 한다.
AI를 쓸 수 없으면(키 없음·잔액 없음·오류) 시간 기준 자동 배정으로 떨어진다.
- 데이터: data/segments_index.json (차시 2,460건의 목록·요약·키워드·재생시간) 하나만 읽는다
- 배정: scripts/pack_weeks.py 의 best_subset
- 문서: scripts/gen_syllabus_docx.py 의 한글 서식 헬퍼(set_korean_font/add_para/style_table)

화면은 1~4단계로 구성된다(대상 입력 -> 생성 중 -> 구성 확인 -> 내려받기).
비밀값(.streamlit/secrets.toml, git 제외): ANTHROPIC_API_KEY, ANTHROPIC_MODEL, APP_PASSWORD.

실행: streamlit run app.py
"""
import hmac
import html
import io
import json
import sys
import time
from datetime import date
from pathlib import Path

import anthropic
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent
LOGO = Path(__file__).parent / "assets" / "logo_web.png"   # 원본 logo.png(2266px)를 가로 800px로 줄인 사본. 없으면 조용히 건너뛴다

SYSTEM_NAME = "한국학 온라인 강좌 커리큘럼 자동 생성 시스템"          # 상단 띠에 쓰는 이름·브라우저 탭 이름(기관명은 로고 안에 있음)

st.set_page_config(
    page_title=SYSTEM_NAME,
    page_icon=str(LOGO) if LOGO.exists() else "📚",
    layout="wide",
)

sys.path.insert(0, str(ROOT / "scripts"))
import pack_weeks  # noqa: E402  (기존 배정 로직)
import ai_curriculum  # noqa: E402  (AI 차시 선정·검증)
from gen_syllabus_docx import add_para, set_korean_font, style_table  # noqa: E402

DATA = ROOT / "data" / "segments_index.json"
APP_NAME = f"인하대학교 국제관계연구소 K학술확산연구센터 {SYSTEM_NAME}"  # .docx 머리글용 전체 이름
# data/segments_index.json 의 필드 이름 -> 코드 안에서 쓰는 열 이름
DATA_COLS = {"segment_code": "segment_code", "연차": "year", "강좌코드": "course_code", "강좌명": "course_title_ko",
             "주차": "week", "주차명": "week_title_ko", "차시": "unit", "차시명": "segment_title_ko",
             "summary": "summary", "keywords": "keywords", "duration_sec": "duration_sec",
             "is_meta_or_intro": "is_meta_or_intro"}

# 1회 수업 시간(분) -> (영상 시청 하한, 상한) 기본값. 수업이 짧으면 자동으로 낮춘다.
CLASS_VIEW_DEFAULTS = {30: (14, 18), 45: (14, 27), 60: (28, 40), 90: (30, 50)}
PRIOR_OPTIONS = ["전혀 없음", "드라마·음악 정도", "기초는 있음", "전공 수준"]
PRESET_CHIPS = ["외교관·공무원", "해외 대학 학부생", "재외동포 청소년", "한국어 교원"]


# ---------------------------------------------------------------- 디자인 토큰
# 색은 이 목록만 쓴다(사양 2항). 다른 색을 추가하지 않는다.
NAVY = "#0E3A6C"
NAVY_HOVER = "#0A2D55"   # primary 버튼 hover 배경(정리_및_UI_보완_지시 2항에서 지정)
INK = "#15202E"
SUB = "#5C6878"
FAINT = "#68727E"        # 흰 바탕 4.89:1 (명암비 4.5 이상)
LINE = "#E1E5EA"
BG = "#F2F3F5"
WHITE = "#FFFFFF"
WARN_TEXT = "#B45309"
WARN_BG = "#FDF6EC"
WARN_BORDER = "#F0DFC4"
CALC_BG = "#F4F7FB"
CALC_BORDER = "#DCE6F1"
CALC_LABEL = "#4A6F9B"   # CALC_BG 위 4.84:1
# 입력란 테두리·placeholder·'앞으로 올 단계' 색은 사양에 두 번째로도 이 값 그대로
# 명시되어 있어(앞서 플래그했던 값과 동일하게 반복), 이번에는 대체하지 않고 그대로 쓴다.
INPUT_BORDER = "#DDE1E6"
PLACEHOLDER = "#6A7480"  # 흰 입력란 위 4.75:1
FUTURE_BG = "#DDE1E6"
FUTURE_TEXT = "#49535E"
REASON_TEXT = "#6B7684"   # 선정 사유 한 줄
AI_RUNS_PER_SESSION = 20  # 한 세션당 AI 생성 20회 제한(비용 보호)

STEP_LABELS = ["대상 입력", "구성 확인", "내려받기"]


def inject_css():
    """공통 CSS를 한 곳에 모아 앱 시작 시 한 번만 적용한다(사양 2항)."""
    st.markdown(f"""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Noto+Sans+KR:wght@400;500;700;900&display=swap');

    html, body, [class*="css"], .stApp, .stMarkdown, button, input, textarea, select {{
        font-family: 'Noto Sans KR', sans-serif !important;
    }}

    /* 기본 크롬(햄버거 메뉴·Made with Streamlit 푸터·상단 여백) 숨기기 */
    #MainMenu {{visibility: hidden; height: 0;}}
    footer {{visibility: hidden; height: 0;}}
    header[data-testid="stHeader"] {{visibility: hidden; height: 0;}}
    [data-testid="stToolbar"] {{visibility: hidden; height: 0;}}
    [data-testid="stDecoration"] {{display: none;}}
    [data-testid="stStatusWidget"] {{display: none;}}
    .block-container {{padding-top: 1rem; padding-bottom: 2rem; max-width: 900px;}}

    .stApp {{background-color: {BG};}}

    h1, h2, h3, h4 {{color: {INK}; word-break: keep-all;}}
    /* 전역 글자색은 body 에만 준다. 예전에는 body, p, span, div, label 전부에 INK 를 줘서
       Streamlit 부품 안쪽까지 덮어써, 버튼·주차 카드·선택 태그에서 어두운 바탕에 어두운 글자가
       되는 문제가 세 번 났다. 기본 글자색은 .streamlit/config.toml 의 textColor(=INK)가 맡는다. */
    body {{color: {INK};}}
    p, li {{font-size: 14px;}}
    /* 부품 안쪽은 부품의 색을 물려받게 한다 */
    [data-baseweb] * {{color: inherit !important;}}
    /* 연차·강좌 선택 태그: 네이비(primaryColor) 바탕이므로 흰 글자.
       Streamlit 1.68 의 multiselect 는 baseweb 이 아니라 react-aria 라서 두 선택자를 다 적는다. */
    [data-baseweb="tag"], [data-baseweb="tag"] *,
    [data-testid="stMultiSelectTagsContainer"] [role="group"] * {{color: {WHITE} !important;}}

    /* 버튼: 높이 56px, 반경 8px, 16px bold */
    .stButton > button, .stDownloadButton > button {{
        height: 56px;
        border-radius: 8px !important;
        font-size: 16px !important;
        font-weight: 700 !important;
        font-family: 'Noto Sans KR', sans-serif !important;
    }}
    /* 버튼 글자색: 위의 전역 규칙(p, span, div 의 color)이 버튼 라벨 <p> 까지 덮어써서
       hover 때 네이비 바탕에 네이비 글자가 되던 문제 -- 버튼 안쪽은 버튼 색을 그대로 물려받게 한다. */
    .stButton button *, .stDownloadButton button * {{
        color: inherit !important;
        font-size: inherit !important;   /* 전역 p {{font-size:14px}} 가 라벨을 덮어쓰지 않게 */
        font-weight: inherit !important;
    }}
    /* 상태별로 전부 고정(평상시·hover·active·focus·focus-visible). 선택자는 Streamlit 버전에 따라
       kind 속성 / data-testid 중 한쪽만 붙으므로 둘 다 적는다. */
    button[kind="primary"],
    button[data-testid="stBaseButton-primary"] {{
        background-color: {NAVY} !important;
        border: 1px solid {NAVY} !important;
        color: {WHITE} !important;
    }}
    button[kind="primary"]:hover, button[kind="primary"]:active,
    button[kind="primary"]:focus, button[kind="primary"]:focus-visible,
    button[data-testid="stBaseButton-primary"]:hover, button[data-testid="stBaseButton-primary"]:active,
    button[data-testid="stBaseButton-primary"]:focus, button[data-testid="stBaseButton-primary"]:focus-visible {{
        background-color: {NAVY_HOVER} !important;
        border: 1px solid {NAVY_HOVER} !important;
        color: {WHITE} !important;
    }}
    button[kind="secondary"],
    button[data-testid="stBaseButton-secondary"] {{
        background-color: {WHITE} !important;
        border: 1px solid {INPUT_BORDER} !important;
        color: {INK} !important;
    }}
    button[kind="secondary"]:hover, button[kind="secondary"]:active,
    button[kind="secondary"]:focus, button[kind="secondary"]:focus-visible,
    button[data-testid="stBaseButton-secondary"]:hover, button[data-testid="stBaseButton-secondary"]:active,
    button[data-testid="stBaseButton-secondary"]:focus, button[data-testid="stBaseButton-secondary"]:focus-visible {{
        background-color: {BG} !important;
        border: 1px solid {INPUT_BORDER} !important;
        color: {INK} !important;
    }}

    /* 입력란: 높이 48~52px, 테두리 1px, 반경 8px */
    .stTextInput > div > div, .stNumberInput > div > div, [data-baseweb="select"] > div {{
        min-height: 48px !important;
        border-radius: 8px !important;
        border: 1px solid {INPUT_BORDER} !important;
        background-color: {WHITE} !important;
    }}
    .stTextInput input, .stNumberInput input {{
        min-height: 48px !important;
        font-size: 14px !important;
    }}
    .stTextArea textarea {{
        border-radius: 8px !important;
        font-size: 14px !important;
        background-color: {WHITE} !important;
    }}
    .stTextArea [data-baseweb="textarea"] {{
        border: 1px solid {INPUT_BORDER} !important;
        border-radius: 8px !important;
        background-color: {WHITE} !important;
    }}
    input::placeholder, textarea::placeholder {{
        color: {PLACEHOLDER} !important;
        opacity: 1 !important;
    }}

    /* 본문 글자는 최소 13px, 보조글자는 이보다 연하게 쓰지 않는다 */
    [data-testid="stCaptionContainer"], .stCaption, small {{
        color: {SUB} !important;
        font-size: 13px !important;
        opacity: 1 !important;   /* Streamlit 이 캡션을 60% 로 흐리게 해서 명암비가 4.5 아래로 떨어졌다 */
    }}
    [data-testid="stCaptionContainer"] * {{color: inherit !important;}}
    </style>
    """, unsafe_allow_html=True)


@st.cache_data
def _logo_b64():
    """로고 파일이 없거나 읽을 수 없어도 None 을 돌려줄 뿐, 앱을 죽이지 않는다."""
    try:
        if not LOGO.exists():
            return None
        import base64
        return base64.b64encode(LOGO.read_bytes()).decode()
    except Exception:
        return None


def render_top_banner():
    """전 화면 공통 상단 띠. 흰 바탕 96px + 아래쪽 3px 네이비 선, [로고 50px | 구분선 | 시스템 이름].
    로고 파일이 없으면 구분선도 빼고 이름만 왼쪽에 둔다(앱은 죽지 않는다).
    HTML 은 한 줄 문자열로 만든다 -- 4칸 들여쓴 줄은 마크다운이 코드블록으로 오인한다."""
    b64 = _logo_b64()
    logo_html = ""
    if b64:
        # 로고만 K-ROAD 누리집 링크(새 탭). alt 가 화면낭독기 사용자에게는 링크 이름이 된다.
        logo_html = (f'<a href="https://k-road.kr/" target="_blank" rel="noopener noreferrer" '
                     f'style="display:block;flex-shrink:0;">'
                     f'<img src="data:image/png;base64,{b64}" '
                     f'alt="인하대학교 국제관계연구소 K학술확산연구센터 — K-ROAD 누리집으로" style="height:50px;"></a>'
                     f'<div style="width:1px;height:38px;background:{INPUT_BORDER};margin:0 22px;flex-shrink:0;"></div>')
    name_html = (f'<div style="font-size:21px;font-weight:700;color:{INK};letter-spacing:-0.5px;'
                 f'white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0;">{SYSTEM_NAME}</div>')
    st.markdown(
        f'<div class="kr-banner" style="background:{WHITE};height:96px;min-height:96px;display:flex;'
        f'align-items:center;padding:0 24px;margin:-1rem -1rem 1.25rem -1rem;'
        f'border-bottom:3px solid {NAVY};overflow:hidden;">{logo_html}{name_html}</div>',
        unsafe_allow_html=True)


def render_footer():
    """전 화면 공통 하단 저작권(사양 3항)."""
    st.markdown(f"""
    <div style="margin-top:40px;padding-top:16px;border-top:1px solid {LINE};
                font-size:12px;color:{SUB};line-height:1.6;">
      © 2026 인하대학교 국제관계연구소 K학술확산연구센터. All rights reserved.<br>
      본 서비스가 제공하는 강좌 자료의 저작권은 인하대학교 국제관계연구소에 있으며,
      무단 복제 · 배포를 금합니다.
    </div>
    """, unsafe_allow_html=True)


def render_stepper(step):
    """단계 표시(사양 3항). 내부 화면은 1~4(생성중 포함)지만 겉으로 보이는 표시는 3단계뿐이라,
    '생성 중'(2)은 '구성 확인'이 되어가는 중으로 보고 2번을 현재 단계로 보여준다."""
    disp = {1: 1, 2: 2, 3: 2, 4: 3}[step]
    cols = st.columns(len(STEP_LABELS))
    for i, (col, label) in enumerate(zip(cols, STEP_LABELS), start=1):
        if i < disp:
            circle_bg, circle_fg, text_fg, weight = SUB, WHITE, SUB, "400"
        elif i == disp:
            circle_bg, circle_fg, text_fg, weight = NAVY, WHITE, INK, "700"
        else:
            circle_bg, circle_fg, text_fg, weight = FUTURE_BG, FUTURE_TEXT, FUTURE_TEXT, "400"
        col.markdown(f"""
        <div style="display:flex;align-items:center;gap:8px;">
          <div style="width:28px;height:28px;min-width:28px;border-radius:50%;background:{circle_bg};
                      color:{circle_fg};display:flex;align-items:center;justify-content:center;
                      font-size:14px;font-weight:700;">{i}</div>
          <span style="font-size:14px;font-weight:{weight};color:{text_fg};">{label}</span>
        </div>
        """, unsafe_allow_html=True)
    st.markdown(f'<div style="border-bottom:1px solid {LINE};margin:14px 0 18px;"></div>',
                unsafe_allow_html=True)


def render_progress(steps):
    """2단계 '생성 중' 화면. steps 는 이미 실제 숫자까지 채워 넣은 문자열 목록이다.
    지금은 계산이 순식간에 끝나 한 번에 호출하지만, 나중에 AI가 검색·선별을 하게 되면
    단계가 끝날 때마다 이 함수를 다시 불러 줄을 하나씩 추가하면 된다."""
    with st.status("커리큘럼을 만들고 있습니다", expanded=True) as status:
        for s in steps:
            st.write(s)
            time.sleep(0.2)
        status.update(label="구성을 마쳤습니다", state="complete")


# ---------------------------------------------------------------- 데이터
@st.cache_data
def load_data():
    with open(DATA, encoding="utf-8") as f:
        df = pd.DataFrame(json.load(f))[list(DATA_COLS)].rename(columns=DATA_COLS)
    df["keywords"] = df["keywords"].apply(lambda k: k if isinstance(k, list) else [])
    df["summary"] = df["summary"].fillna("")
    df["is_meta_or_intro"] = df["is_meta_or_intro"].fillna(False).astype(bool)
    df["minutes"] = (df["duration_sec"] / 60).round(1)
    df["keywords_str"] = df["keywords"].apply(", ".join)
    df["haystack"] = (df["segment_title_ko"].fillna("") + " " + df["summary"] + " "
                      + df["keywords_str"]).str.lower()
    return df.set_index("segment_code", drop=False)


def search_terms(q):
    """쉼표로 구분된 검색어 목록(소문자). 쉼표가 없으면 입력 전체가 하나의 검색어."""
    return [t.strip().lower() for t in q.split(",") if t.strip()]


def display_table(sub):
    return pd.DataFrame({
        "segment_code": sub["segment_code"],
        "강좌명": sub["course_title_ko"],
        "주차": sub["week"],
        "차시명": sub["segment_title_ko"],
        "재생시간(분)": sub["minutes"],
        "요약": sub["summary"],
    }).reset_index(drop=True)


TABLE_COLS = {
    "segment_code": st.column_config.TextColumn("segment_code", width="small"),
    "강좌명": st.column_config.TextColumn("강좌명", width="small"),
    "주차": st.column_config.NumberColumn("주차", width="small"),
    "차시명": st.column_config.TextColumn("차시명", width="medium"),
    "재생시간(분)": st.column_config.NumberColumn("재생시간(분)", format="%.1f", width="small"),
    "요약": st.column_config.TextColumn("요약", width="large"),
}


# ---------------------------------------------------------------- 상태
def init_state():
    ss = st.session_state
    ss.setdefault("step", 1)
    ss.setdefault("audience", "")
    ss.setdefault("prior", PRIOR_OPTIONS[0])
    ss.setdefault("inputs", {})  # 생성 시점의 1단계 입력값(3·4단계와 .docx 가 읽는다)
    ss.setdefault("topic", "")   # 다루고 싶은 내용(선택). 비어 있으면 AI에 '주제 없음'으로 넘긴다
    ss.setdefault("n_weeks", 15)
    ss.setdefault("class_min", 90)
    lo, hi = CLASS_VIEW_DEFAULTS[90]
    ss.setdefault("view_min", lo)
    ss.setdefault("view_max", hi)
    ss.setdefault("years", [])
    ss.setdefault("courses", [])
    ss.setdefault("hide_meta", False)
    ss.setdefault("gen", None)
    ss.setdefault("ai_runs", 0)      # 이 세션에서 실제로 토큰을 쓴 AI 생성 횟수
    ss.setdefault("authed", False)   # APP_PASSWORD 통과 여부
    ss.setdefault("manual_ver", 0)
    if ss.step not in (1, 2, 3, 4):
        ss.step = 1


def _set_audience(label):
    """프리셋 칩 콜백. 콜백은 위젯을 만들기 전에 실행되므로 key="audience" 에 대입해도 된다
    (위젯 생성 뒤에 직접 대입하면 StreamlitWidgetAlreadyInstantiatedError)."""
    st.session_state.audience = label


def on_class_change():
    lo, hi = CLASS_VIEW_DEFAULTS[st.session_state.class_min]
    st.session_state.view_min = lo
    st.session_state.view_max = hi


# ---------------------------------------------------------------- 비밀값·비밀번호
def _secret(name):
    """secrets.toml 이 없거나 값이 비어 있으면 "" (로컬 개발)."""
    try:
        return str(st.secrets.get(name, "") or "").strip()
    except Exception:
        return ""


def password_gate():
    """APP_PASSWORD 가 설정돼 있으면 통과하기 전까지 입력 화면 자체를 그리지 않는다
    (그래서 AI 호출 코드에 닿을 수 없다). 값이 비어 있으면 묻지 않고 통과."""
    ss = st.session_state
    pw = _secret("APP_PASSWORD")
    if not pw or ss.authed:
        return True
    st.markdown("#### 비밀번호를 입력해 주세요")
    st.caption("허가된 사용자만 쓸 수 있습니다. 비밀번호는 관리자에게 문의해 주세요.")
    typed = st.text_input("비밀번호", type="password", key="pw_typed", label_visibility="collapsed")
    if st.button("들어가기", type="primary", width="stretch"):
        if hmac.compare_digest(typed.encode("utf-8"), pw.encode("utf-8")):
            ss.authed = True
            ss.pop("pw_typed", None)
            st.rerun()
        st.error("비밀번호가 맞지 않습니다. 다시 입력하거나 관리자에게 확인해 주세요.")
    return False


# ---------------------------------------------------------------- 생성 엔진
# 아래 auto_generate 는 AI를 쓸 수 없을 때의 시간 기준 배정(카탈로그 순서)이다.
# AI 생성은 scripts/ai_curriculum.py 의 generate() 가 하고, run_generation() 이 둘 중 하나를 고른다.
def _filter_pool(df, years, courses, hide_meta):
    pool = df
    if years:
        pool = pool[pool["year"].isin(years)]
    if courses:
        pool = pool[pool["course_code"].isin(courses)]
    if hide_meta:
        pool = pool[~pool["is_meta_or_intro"]]
    return pool.sort_values(["year", "course_code", "week", "unit"])


def _pack_window(df, w, window, min_minutes, max_minutes, must_include=()):
    res = {"week": w, "chosen": [], "dropped": [], "total_min": 0.0, "status": "empty",
           "why": "", "no_duration": [], "cut_count": 0, "window": list(window)}
    items = [(c, float(df.at[c, "minutes"])) for c in window]
    if items:
        try:
            sel, total, status, why, cut = pack_weeks.best_subset(
                items, min_minutes, max_minutes, must_include=set(must_include))
            res["chosen"] = [items[i][0] for i in sorted(sel)]
            res["dropped"] = [c for c, _ in items if c not in res["chosen"]]
            res.update(total_min=total, status=status, why=why, cut_count=cut)
        except ValueError as e:
            res.update(status="error", why=str(e), dropped=[c for c, _ in items])
    return res


def auto_generate(df, pool, n_weeks, min_minutes, max_minutes, years, courses, hide_meta):
    """후보를 (연차·강좌코드·주차·차시) 순으로 정렬해, 한 주차당 pack_weeks.MAX_CANDIDATES
    (12)개씩 순서대로 떼어 best_subset 으로 채운다. 이미 쓴 구간은 다시 쓰지 않는다."""
    codes_pool = pool["segment_code"].tolist()
    weeks_out = []
    cursor = 0
    for w in range(1, n_weeks + 1):
        window = codes_pool[cursor: cursor + pack_weeks.MAX_CANDIDATES]
        cursor += len(window)
        weeks_out.append(_pack_window(df, w, window, min_minutes, max_minutes))
    return {"weeks": weeks_out, "cursor": cursor, "pool_size": len(codes_pool),
            "n_weeks": n_weeks, "min_minutes": min_minutes, "max_minutes": max_minutes,
            "years": years, "courses": courses, "hide_meta": hide_meta}


def _keep_ai_fields(old, new, added_reason=""):
    """다시 짠 주차에도 AI가 쓴 테마·학습목표·선정 사유를 이어 붙인다."""
    new["theme"] = old.get("theme", "")
    new["objectives"] = old.get("objectives", [])
    reasons = dict(old.get("reasons", {}))
    for c in new["chosen"]:
        if c not in reasons and added_reason:
            reasons[c] = added_reason
    new["reasons"] = reasons
    new["notes"] = []
    return new


def repack_week(df, gen, w):
    """'이 주차 다시 짜기': 이미 맞은 차시는 그대로 두고, 빠졌던 자리만 아직 한 번도
    쓰지 않은 다음 후보로 채워 다시 계산한다.
    AI로 짠 구성이면 후보를 카탈로그 순서가 아니라 AI 검색 결과 중 이 주차 테마와 가까운 것에서 꺼낸다."""
    old = gen["weeks"][w - 1]
    n_need = max(len(old["dropped"]), 1)
    if gen.get("ai"):
        used = {c for r in gen["weeks"] for c in r["chosen"]}
        tried = set(gen.get("ai_tried", []))
        wtext = " ".join([old.get("theme", "")] + list(old.get("objectives", [])))
        cands = [c for c in gen.get("ai_pool", []) if c in df.index and c not in used and c not in tried]
        cands.sort(key=lambda c: -ai_curriculum.relevance(df, c, wtext))
        fresh = cands[: max(n_need, 3)]
        if not fresh:
            old["notes"] = ["다시 짤 후보가 더 없습니다. '직접 고르기'로 차시를 넣어 주세요."]
            return gen
        gen["ai_tried"] = list(tried | set(fresh))
        new_window = (old["chosen"] + fresh)[:pack_weeks.MAX_CANDIDATES]
        new = _pack_window(df, w, new_window, gen["min_minutes"], gen["max_minutes"])
        gen["weeks"][w - 1] = _keep_ai_fields(old, new, "(다시 짜기) AI 검색 결과 중 이 주차 테마와 가까운 차시")
        return gen
    pool = _filter_pool(df, gen["years"], gen["courses"], gen["hide_meta"])
    codes_pool = pool["segment_code"].tolist()
    fresh = codes_pool[gen["cursor"]: gen["cursor"] + n_need]
    gen["cursor"] += len(fresh)
    new_window = (old["chosen"] + fresh)[:pack_weeks.MAX_CANDIDATES]
    gen["weeks"][w - 1] = _pack_window(df, w, new_window, gen["min_minutes"], gen["max_minutes"])
    return gen


def manual_add_to_week(df, gen, w, codes):
    """'직접 고르기'에서 담은 차시를 그 주차에 반드시 포함시켜 다시 계산한다."""
    old = gen["weeks"][w - 1]
    new_window = list(dict.fromkeys(old["window"] + list(codes)))[:pack_weeks.MAX_CANDIDATES]
    new = _pack_window(df, w, new_window, gen["min_minutes"], gen["max_minutes"], must_include=codes)
    gen["weeks"][w - 1] = _keep_ai_fields(old, new, "(직접 추가)") if gen.get("ai") else new
    return gen


# ---------------------------------------------------------------- 생성(AI 우선, 안 되면 시간 기준)
def _ai_client():
    key, model = _secret("ANTHROPIC_API_KEY"), _secret("ANTHROPIC_MODEL")
    if not key or not model:
        return None, None, ("AI 설정(API 키·모델)이 비어 있어 AI 없이 시간 기준으로 짰습니다. "
                            "관리자에게 .streamlit/secrets.toml 설정을 요청해 주세요.")
    return anthropic.Anthropic(api_key=key), model, None


def run_generation(df, inputs):
    """AI로 짜 보고, 못 쓰면 지금의 시간 기준 자동 배정으로 떨어진다. 앱은 죽지 않는다."""
    ss = st.session_state
    pool = _filter_pool(df, inputs["years"], inputs["courses"], inputs["hide_meta"])
    gen, reason = None, None
    if ss.ai_runs >= AI_RUNS_PER_SESSION:
        reason = (f"이 세션의 AI 생성 한도({AI_RUNS_PER_SESSION}회)를 모두 써서 AI 없이 시간 기준으로 짰습니다. "
                  "구성은 '직접 고르기'로 고칠 수 있습니다.")
    else:
        client, model, reason = _ai_client()
        if client is not None:
            meter = {}   # 실제로 응답을 받은 AI 호출 수가 남는다(실패해도)
            with st.status("커리큘럼을 만들고 있습니다", expanded=True) as status:
                try:
                    gen = ai_curriculum.generate(client, model, df, pool, inputs, on_step=st.write, meter=meter)
                    status.update(label="구성을 마쳤습니다", state="complete")
                except ai_curriculum.AIUnavailable as e:
                    reason = str(e)
                except Exception as e:  # 어떤 오류든 앱을 죽이지 않고 시간 기준 배정으로
                    reason = (f"AI 처리 중 예기치 못한 오류({type(e).__name__})가 나서 AI 없이 시간 기준으로 "
                              "짰습니다. '전체 다시 짜기'로 다시 시도할 수 있습니다.")
                if gen is None:
                    st.write(reason)
                    status.update(label="AI 없이 짭니다", state="error")
            # 세션 20회 제한은 실제로 토큰을 쓴 경우만 센다(JSON 재시도 끝에 실패해도 1회).
            # 인증 실패·잔액 부족·5만 토큰 차단처럼 응답 전에 막힌 경우는 세지 않는다.
            if meter.get("calls", 0) > 0:
                ss.ai_runs += 1
    if gen is None:
        gen = auto_generate(df, pool, inputs["n_weeks"], inputs["view_min"], inputs["view_max"],
                            inputs["years"], inputs["courses"], inputs["hide_meta"])
        n_chosen = sum(len(w["chosen"]) for w in gen["weeks"])
        render_progress([
            f"전체 강좌 목록 확인 — {df['course_code'].nunique()}개 강좌",
            f"조건에 맞는 차시 추리기 — {len(pool)}건",
            f"주차별 구성 짜기 — {inputs['n_weeks']}주",
            f"시청 시간 맞추기 — {inputs['view_min']:g}~{inputs['view_max']:g}분 범위",
            f"차시 코드 검증 — {n_chosen}개 확인",
        ])
        gen["fallback_reason"] = reason
    return gen


# ---------------------------------------------------------------- 산출물(.docx)
def build_docx(df, gen, settings):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc = Document()
    add_para(doc, APP_NAME, 10, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=10)
    add_para(doc, "K-ROAD 커리큘럼(안)", 18, True, WD_ALIGN_PARAGRAPH.CENTER, 4)
    add_para(doc, f"대상: {settings['audience']}", 12, True, WD_ALIGN_PARAGRAPH.CENTER, 4)
    add_para(doc, f"작성일 {date.today().isoformat()}", 10, align=WD_ALIGN_PARAGRAPH.CENTER, space_after=12)
    add_para(doc, (f"{settings['n_weeks']}주 과정 · 1회 수업 {settings['class_min']}분 · "
                   f"영상 시청 {settings['view_min']:g}~{settings['view_max']:g}분"), 11)

    ai = gen.get("ai")
    if ai:
        if ai.get("과목명"):
            add_para(doc, f"과목명: {ai['과목명']}", 12, True, space_after=4)
        if ai.get("설계의도"):
            add_para(doc, "설계 의도", 11, True, space_after=2)
            add_para(doc, ai["설계의도"], 10, space_after=6)
        if ai.get("과목목표"):
            add_para(doc, "과목목표", 11, True, space_after=2)
            for i, g in enumerate(ai["과목목표"], 1):
                add_para(doc, f"{i}. {g}", 10, space_after=2)
        add_para(doc, "차시 선정은 AI가, 시청 시간 합계와 차시 코드 검증은 프로그램이 했습니다.", 9, space_after=10)

    status_label = {"ok": "목표 달성", "no_fit": "목표 범위 밖", "error": "오류", "empty": "차시 없음"}
    for r in gen["weeks"]:
        theme = f" {r['theme']}" if r.get("theme") else ""
        add_para(doc, f"제{r['week']}주{theme} — {r['total_min']:.1f}분 ({status_label[r['status']]})",
                  13, True, space_after=4)
        for o in r.get("objectives", []):
            add_para(doc, f"학습목표: {o}", 10, space_after=2)
        codes = r["chosen"]
        reasons = r.get("reasons", {})
        if not codes:
            add_para(doc, "배정된 차시 없음" + (f" — {r['why']}" if r.get("why") else ""), 10)
        else:
            heads = ["강좌명", "차시명", "분", "코드"] + (["선정 사유"] if reasons else [])
            t = doc.add_table(rows=1, cols=len(heads))
            t.style = "Table Grid"
            for cell, h in zip(t.rows[0].cells, heads):
                cell.text = h
            for c in codes:
                row = df.loc[c]
                vals = [row["course_title_ko"], row["segment_title_ko"], f"{row['minutes']:.1f}", c]
                if reasons:
                    vals.append(reasons.get(c, ""))
                cells = t.add_row().cells
                for cell, v in zip(cells, vals):
                    cell.text = str(v)
            style_table(t)
            for cell in t.rows[0].cells:
                for p in cell.paragraphs:
                    for run in p.runs:
                        set_korean_font(run, 10, True)
        if r.get("why"):
            add_para(doc, f"참고: {r['why']}", 9)
        doc.add_paragraph()

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- 주차 카드(3단계)
def render_week_card(res, df, min_minutes, max_minutes, on_repack):
    w = res["week"]
    codes = res["chosen"]
    total = res["total_min"]

    if res.get("theme"):              # AI가 정한 주차 테마
        theme = html.escape(res["theme"])
    elif codes:
        titles = df.loc[codes, "course_title_ko"]
        theme = titles.value_counts().idxmax()
        if titles.nunique() > 1:
            theme += " 외"
    else:
        theme = "—"

    # AI 학습목표 자리: AI가 쓴 학습목표 한 줄(첫 번째). AI 없이 짠 구성이면 비워 둔다.
    objective_html = "<!-- AI 학습목표 자리 -->"
    if res.get("objectives"):
        objective_html = (f'<div style="font-size:13px;color:{SUB};margin:2px 0 6px;">'
                          f'학습목표 · {html.escape(res["objectives"][0])}</div>')
    reasons = res.get("reasons", {})

    # 주의: st.markdown(unsafe_allow_html=True) 에 넘길 문자열은 줄마다 들여쓰기가 들어간
    # 여러 줄 문자열로 만들면 안 된다 -- 4칸 이상 들여써진 줄은 마크다운이 코드블록으로
    # 오인해 HTML이 그대로 텍스트로 보이는 버그가 생긴다(실제로 겪은 문제). 그래서 한
    # 행을 통째로 한 줄짜리 문자열로 만든다.
    def _row_html(c):
        reason = reasons.get(c, "")
        reason_html = (f'<div style="font-size:13px;color:{REASON_TEXT};white-space:normal;margin-top:2px;">'
                       f'{html.escape(reason)}</div>') if reason else ""
        return (f'<div style="display:flex;justify-content:space-between;align-items:baseline;'
                f'padding:6px 0;border-bottom:1px solid {LINE};">'
                f'<div style="min-width:0;padding-right:12px;">'
                f'<div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">'
                f'<span style="font-size:12px;color:{FAINT};">{df.at[c, "course_title_ko"]}</span>'
                f'<span style="color:{FAINT};"> / </span>'
                f'<span style="font-size:14px;color:{INK};">{df.at[c, "segment_title_ko"]}</span>'
                f'</div>{reason_html}'
                f'</div>'
                f'<div style="font-size:13px;color:{INK};white-space:nowrap;">{df.at[c, "minutes"]:.1f}분</div>'
                f'</div>')

    rows_html = "".join(_row_html(c) for c in codes) or (
        f'<div style="font-size:13px;color:{SUB};padding:6px 0;">배정된 차시가 없습니다</div>')

    warn_html = ""
    if res["status"] == "error":
        warn_html = (f'<div style="margin-top:10px;background:{WARN_BG};border:1px solid {WARN_BORDER};'
                     f'border-radius:8px;padding:8px 12px;color:{WARN_TEXT};font-size:13px;">'
                     f'{w}주차 구성에 실패했습니다. 강좌 필터를 넓히거나 주차 수를 줄여 주세요.</div>')
    elif res["status"] == "empty":
        why = html.escape(res.get("why") or "")
        warn_html = (f'<div style="margin-top:10px;background:{WARN_BG};border:1px solid {WARN_BORDER};'
                     f'border-radius:8px;padding:8px 12px;color:{WARN_TEXT};font-size:13px;">'
                     f'{w}주차를 채우지 못했습니다. {why} '
                     f'\'직접 고르기\'로 차시를 넣거나 강좌 필터를 넓히거나 주차 수를 줄여 주세요.</div>')
    elif res["status"] == "no_fit":
        if total < min_minutes:
            msg = f"{min_minutes:g}분에 조금 못 미칩니다({total:.1f}분). 차시를 하나 더하거나 그대로 두어도 됩니다."
        else:
            msg = f"{max_minutes:g}분을 조금 넘습니다({total:.1f}분). 차시를 하나 빼거나 그대로 두어도 됩니다."
        warn_html = (f'<div style="margin-top:10px;background:{WARN_BG};border:1px solid {WARN_BORDER};'
                     f'border-radius:8px;padding:8px 12px;color:{WARN_TEXT};font-size:13px;">{msg}</div>')

    # 프로그램이 검증·시간 맞추기에서 한 일(가짜 코드 제외, 보충, 덜어냄)은 숨기지 않고 작게 적는다
    notes_html = "".join(f'<div style="font-size:12px;color:{SUB};margin-top:6px;">{html.escape(n)}</div>'
                         for n in res.get("notes", []))
    card_html = (
        f'<div style="display:flex;border:1px solid {LINE};border-radius:8px;background:{WHITE};'
        f'margin-bottom:10px;overflow:hidden;">'
        f'<div style="width:76px;min-width:76px;background:{NAVY};color:{WHITE};display:flex;'
        f'flex-direction:column;align-items:center;justify-content:center;">'
        f'<div style="font-size:24px;font-weight:700;color:{WHITE};">{w}</div>'
        f'<div style="font-size:13px;color:{WHITE};">주차</div>'
        f'</div>'
        f'<div style="flex:1;padding:14px 18px;min-width:0;">'
        f'<div style="display:flex;justify-content:space-between;align-items:baseline;gap:12px;">'
        f'<div style="font-size:18px;font-weight:700;color:{INK};">{theme}</div>'
        f'<div style="font-size:16px;font-weight:700;color:{NAVY};white-space:nowrap;">{total:.1f}분</div>'
        f'</div>'
        f'{objective_html}{rows_html}{warn_html}{notes_html}'
        f'</div>'
        f'</div>'
    )
    st.markdown(card_html, unsafe_allow_html=True)

    bcol, _ = st.columns([1, 3])   # 16px 굵은 라벨 "이 주차 다시 짜기"가 잘리지 않는 폭
    with bcol:
        if st.button("이 주차 다시 짜기", key=f"repack_{w}"):
            on_repack(w)
            st.rerun()


# ---------------------------------------------------------------- 계산 결과 상자(1단계)
def render_calc_box(df, n_weeks, class_min, view_min, view_max):
    avg = float(df["minutes"].mean())  # 실측 평균(고정값 아님)
    total_class_h = n_weeks * class_min / 60
    total_view_lo, total_view_hi = n_weeks * view_min / 60, n_weeks * view_max / 60
    need_lo, need_hi = (n_weeks * view_min) / avg, (n_weeks * view_max) / avg
    per_week_lo, per_week_hi = view_min / avg, view_max / avg

    def _tile(label, value):
        return (f'<div><span style="font-size:12px;color:{CALC_LABEL};">{label}</span><br>'
                f'<span style="font-size:18px;font-weight:700;color:{INK};">{value}</span></div>')

    st.markdown(f"""
    <div style="background:{CALC_BG};border:1px solid {CALC_BORDER};border-radius:8px;
                padding:14px 18px;margin:10px 0 18px;">
      <div style="display:flex;flex-wrap:wrap;gap:24px;">
        {_tile("전체 수업", f"{total_class_h:.1f}시간")}
        {_tile("전체 영상 시청", f"{total_view_lo:.1f}–{total_view_hi:.1f}시간")}
        {_tile("필요한 차시", f"약 {need_lo:.0f}–{need_hi:.0f}개")}
        {_tile("주차당", f"약 {per_week_lo:.1f}–{per_week_hi:.1f}개")}
      </div>
    </div>
    """, unsafe_allow_html=True)


# ---------------------------------------------------------------- 1단계: 대상 입력
def render_step1(df):
    ss = st.session_state

    st.markdown("#### 누구에게 가르치나요?")
    st.caption("소속과 학년까지 대상을 자세히 적을수록 구성이 정확해집니다.")
    st.text_input("대상", key="audience", label_visibility="collapsed",
                  placeholder="예) ○○대학교 ○○학과 ○학년 · ○○부 신임 직원 · ○○한글학교 중등부")
    chip_cols = st.columns(4)
    for col, label in zip(chip_cols, PRESET_CHIPS):
        col.button(label, key=f"chip_{label}", on_click=_set_audience, args=(label,), width="stretch")

    st.markdown("#### 한국에 대해 어느 정도 알고 있나요?")
    st.caption("앞부분 주차를 어디서 시작할지가 여기서 갈립니다.")
    prior_cols = st.columns(4)
    for col, label in zip(prior_cols, PRIOR_OPTIONS):
        kind = "primary" if ss.prior == label else "secondary"
        if col.button(label, key=f"prior_{label}", type=kind, width="stretch"):
            ss.prior = label
            st.rerun()

    st.markdown("#### 어떤 내용을 다루고 싶나요?")
    st.caption("비워 두면 대상에 맞춰 전반적인 입문 과정으로 짭니다.")
    # 선택 입력이다 -- 비어 있어도 '커리큘럼 만들기'는 막지 않는다.
    # 비어 있으면 AI에 "특별히 지정된 주제 없음 — 대상에 맞는 전반적인 입문 과정으로 구성할 것"으로 넘긴다.
    st.text_area("어떤 내용을 다루고 싶나요?", key="topic", height=84, label_visibility="collapsed",
                 placeholder="예) 남북관계와 한반도 정세 중심 · 한국의 대중문화와 사회 변화 · 압축성장과 산업정책")

    c1, c2 = st.columns(2)
    with c1:
        st.number_input("몇 주 과정인가요", min_value=1, max_value=30, step=1, key="n_weeks")
    with c2:
        st.selectbox("1회 수업은 몇 분인가요", [30, 45, 60, 90], key="class_min", on_change=on_class_change)

    avg = df["minutes"].mean()
    st.markdown("**그중 영상 시청은 몇 분인가요**")
    st.caption(f"나머지 시간은 토론과 활동에 씁니다. 차시 하나가 약 {avg:.0f}분이라 범위로 받습니다.")
    v1, v2 = st.columns(2)
    with v1:
        st.number_input("부터(분)", min_value=1, max_value=600, step=1, key="view_min")
    with v2:
        st.number_input("까지(분)", min_value=1, max_value=600, step=1, key="view_max")

    render_calc_box(df, int(ss.n_weeks), int(ss.class_min), int(ss.view_min), int(ss.view_max))

    with st.expander("세부 설정"):
        years = st.multiselect("연차", [1, 2, 3, 4, 5], format_func=lambda y: f"Y{y}", key="years")
        course_opts = (df[df["year"].isin(years)] if years else df)[["course_code", "course_title_ko"]] \
            .drop_duplicates().sort_values("course_code")
        course_label = dict(zip(course_opts["course_code"],
                                course_opts["course_code"] + " " + course_opts["course_title_ko"]))
        st.multiselect("강좌", list(course_label), format_func=course_label.get, key="courses")
        st.checkbox("안내 차시 제외", key="hide_meta")

    audience_ok = bool(ss.audience.strip())
    if st.button("커리큘럼 만들기", type="primary", disabled=not audience_ok, width="stretch"):
        _generate_and_advance(df)


STEP1_KEYS = ("audience", "prior", "topic", "n_weeks", "class_min",
              "view_min", "view_max", "years", "courses", "hide_meta")


def _back_to_step1():
    """'조건 바꾸기' 콜백. 생성 시점에 저장한 ss.inputs 에서 1단계 값을 되돌려 놓는다.
    콜백은 위젯 생성 전에 실행되므로 위젯 key 에 대입해도 된다. ss.inputs 가 비어 있으면(생성 전) 되돌리지 않는다."""
    ss = st.session_state
    saved = ss.get("inputs") or {}
    for k in STEP1_KEYS:
        if k not in saved:
            continue
        v = saved[k]
        if k in ("view_min", "view_max") and float(v).is_integer():
            v = int(v)   # 입력란이 정수(step=1)라서 float 를 넣으면 숫자 형식이 섞였다는 오류가 난다
        ss[k] = list(v) if isinstance(v, list) else v
    ss.step = 1


def _generate_and_advance(df):
    ss = st.session_state
    # 1단계 입력은 3·4단계에서 그려지지 않아 Streamlit 이 값을 버린다. 나중에 필요한 값은 반드시 ss.inputs 에 함께 저장할 것.
    # 1단계 입력란 값(audience·class_min 등)은 위젯 키라서, 그 위젯을 그리지 않는 3·4단계에서는
    # Streamlit 이 지워 버린다(대상이 .docx 에 빈칸으로 나오던 원인). 생성 시점의 값을 따로 남긴다.
    ss.inputs = {"audience": ss.audience.strip(), "prior": ss.prior, "topic": ss.topic.strip(),
                 "n_weeks": int(ss.n_weeks), "class_min": int(ss.class_min),
                 "view_min": float(ss.view_min), "view_max": float(ss.view_max),
                 "years": list(ss.years), "courses": list(ss.courses), "hide_meta": bool(ss.hide_meta)}
    ss.step = 2
    ss.gen = run_generation(df, ss.inputs)
    ss.step = 3
    st.rerun()


# ---------------------------------------------------------------- 3단계: 구성 확인
def _render_manual_picker(df, n_weeks):
    ss = st.session_state
    q = st.text_input("차시 찾기", key="manual_q", placeholder="예: 한류, 독도, 민주화")
    sub = df
    terms = search_terms(q)
    if terms:
        hit = pd.Series(False, index=sub.index)
        for t in terms:
            hit |= sub["haystack"].str.contains(t, regex=False)
        sub = sub[hit]
    st.caption(f"검색 결과 {len(sub)}건 중 최대 200건을 보여줍니다.")
    table = display_table(sub.head(200))
    table.insert(0, "담을 주차", 0)
    table.insert(0, "선택", False)
    ed_key = "manual_ed_" + str(abs(hash((tuple(table["segment_code"]), ss.manual_ver))))
    edited = st.data_editor(
        table, key=ed_key, hide_index=True, width="stretch", height=300,
        disabled=list(display_table(sub.head(0)).columns),
        column_config={**TABLE_COLS,
                       "선택": st.column_config.CheckboxColumn("선택", width="small"),
                       "담을 주차": st.column_config.NumberColumn(
                           "담을 주차", min_value=0, max_value=int(n_weeks), step=1, width="small")},
    )
    picked = edited[edited["선택"].fillna(False).astype(bool) & (edited["담을 주차"].fillna(0).astype(int) >= 1)]
    if st.button(f"선택한 {len(picked)}개 담기", disabled=picked.empty):
        by_week = {}
        for _, row in picked.iterrows():
            by_week.setdefault(int(row["담을 주차"]), []).append(row["segment_code"])
        for w, codes in by_week.items():
            ss.gen = manual_add_to_week(df, ss.gen, w, codes)
        ss.manual_ver += 1
        st.rerun()


def render_step3(df):
    ss = st.session_state
    gen = ss.gen
    weeks = gen["weeks"]
    total_min = sum(w["total_min"] for w in weeks)
    courses_used = {c for w in weeks for c in w["chosen"]}
    n_courses = df.loc[list(courses_used), "course_code"].nunique() if courses_used else 0

    def _tile(label, value):
        return (f'<div><span style="font-size:12px;color:{SUB};">{label}</span><br>'
                f'<span style="font-size:15px;font-weight:700;color:{INK};">{value}</span></div>')

    ai = gen.get("ai")
    if gen.get("fallback_reason"):
        st.markdown(f'<div style="background:{WARN_BG};border:1px solid {WARN_BORDER};border-radius:8px;'
                    f'padding:10px 14px;color:{WARN_TEXT};font-size:13px;margin-bottom:12px;">'
                    f'{html.escape(gen["fallback_reason"])}</div>', unsafe_allow_html=True)
    if ai:
        # 설계 의도 블록: 흰 카드, 왼쪽 4px 네이비 세로선
        goals = "".join(f'<li style="font-size:14px;color:{INK};margin:2px 0;">{html.escape(g)}</li>'
                        for g in ai.get("과목목표", []))
        st.markdown(
            f'<div style="background:{WHITE};border:1px solid {LINE};border-left:4px solid {NAVY};'
            f'border-radius:8px;padding:16px 20px;margin-bottom:10px;">'
            f'<div style="font-size:18px;font-weight:700;color:{INK};margin-bottom:6px;">'
            f'{html.escape(ai.get("과목명") or "설계 의도")}</div>'
            f'<div style="font-size:12px;color:{SUB};margin-bottom:2px;">설계 의도</div>'
            f'<div style="font-size:14px;color:{INK};line-height:1.65;">{html.escape(ai.get("설계의도", ""))}</div>'
            f'<div style="font-size:12px;color:{SUB};margin:10px 0 2px;">과목목표</div>'
            f'<ol style="margin:0;padding-left:20px;">{goals}</ol></div>', unsafe_allow_html=True)
        # 검증 결과 띠(한 줄, 흰 카드)
        v = ai["verify"]
        parts = [f"검증 완료 · 차시 코드 {v['checked']}건 모두 대조"]
        if v["fake"]:
            parts.append(f"실제로 없는 코드 {len(v['fake'])}건 제외")
        if v["out_of_filter"]:
            parts.append(f"세부 설정 밖 {len(v['out_of_filter'])}건 제외")
        parts.append(f"중복 {len(v['dup'])}건 제외")
        parts.append("시청 시간은 프로그램이 다시 계산")
        if v["empty"]:
            parts.append(f"빈 주차 {', '.join(map(str, v['empty']))}주차")
        st.markdown(f'<div style="background:{WHITE};border:1px solid {LINE};border-radius:8px;padding:10px 16px;'
                    f'font-size:13px;color:{INK};margin-bottom:14px;white-space:nowrap;overflow:hidden;'
                    f'text-overflow:ellipsis;">{" · ".join(parts)}</div>', unsafe_allow_html=True)

    topic = ss.inputs.get("topic")
    st.markdown(f"""
    <div style="display:flex;flex-wrap:wrap;gap:28px;padding:4px 0 18px;">
      {_tile("대상", html.escape(ss.inputs.get("audience") or "—"))}
      {_tile("다루는 내용", html.escape(topic)) if topic else ""}
      {_tile("기간", f"{gen['n_weeks']}주")}
      {_tile("총 시청", f"{total_min:.0f}분")}
      {_tile("사용 강좌", f"{n_courses}개")}
    </div>
    """, unsafe_allow_html=True)

    def _on_repack(w):
        ss.gen = repack_week(df, ss.gen, w)

    for r in weeks:
        render_week_card(r, df, gen["min_minutes"], gen["max_minutes"], _on_repack)

    with st.expander("직접 고르기", expanded=False):
        _render_manual_picker(df, gen["n_weeks"])

    if ai:
        u, cost = ai["usage"], ai.get("cost")
        won = f" · 약 {cost['krw']:,.0f}원" if cost else ""
        st.markdown(f'<div style="font-size:12px;color:{SUB};margin:4px 0 12px;text-align:right;">'
                    f'검색 {len(ai["searches"])}회 · 입력 {u["input"]:,}토큰 · 출력 {u["output"]:,}토큰{won}'
                    f'</div>', unsafe_allow_html=True)

    c1, c2, c3 = st.columns(3)
    with c1:
        if st.button("이 구성으로 확정", type="primary", width="stretch"):
            ss.step = 4
            st.rerun()
    with c2:
        if st.button("전체 다시 짜기", width="stretch"):
            ss.gen = run_generation(df, ss.inputs)
            st.rerun()
    with c3:
        st.button("조건 바꾸기", width="stretch", on_click=_back_to_step1)


# ---------------------------------------------------------------- 4단계: 내려받기
def render_step4(df):
    ss = st.session_state
    gen = ss.gen
    weeks = gen["weeks"]
    n_segments = sum(len(w["chosen"]) for w in weeks)
    total_min = sum(w["total_min"] for w in weeks)
    courses_used = {c for w in weeks for c in w["chosen"]}
    n_courses = df.loc[list(courses_used), "course_code"].nunique() if courses_used else 0

    cols = st.columns(4)
    for col, (label, val) in zip(cols, [
        ("주차", f"{gen['n_weeks']}"), ("차시", f"{n_segments}"),
        ("총 시청 분", f"{total_min:.0f}"), ("사용 강좌", f"{n_courses}")]):
        with col:
            st.markdown(f"""
            <div style="text-align:center;padding:18px 0;border:1px solid {LINE};
                        border-radius:8px;background:{WHITE};">
              <div style="font-size:30px;font-weight:700;color:{NAVY};">{val}</div>
              <div style="font-size:13px;color:{SUB};margin-top:4px;">{label}</div>
            </div>""", unsafe_allow_html=True)

    st.write("")
    settings = {"audience": ss.inputs.get("audience", ""), "n_weeks": gen["n_weeks"],
                "class_min": ss.inputs.get("class_min", ""),
                "view_min": gen["min_minutes"], "view_max": gen["max_minutes"]}
    st.download_button(
        "강의계획서 내려받기 (.docx)",
        data=build_docx(df, gen, settings),
        file_name=f"K-ROAD_curriculum_{date.today().isoformat()}.docx",
        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        type="primary", width="stretch",
    )
    if st.button("처음부터 다시", width="stretch"):
        for k in list(ss.keys()):
            if k not in ("ai_runs", "authed"):   # 생성 횟수 제한·비밀번호 통과는 세션 동안 유지
                del ss[k]
        st.rerun()


# ---------------------------------------------------------------- UI
def main():
    inject_css()
    init_state()
    render_top_banner()
    if not password_gate():   # 통과 전에는 입력 UI·AI 호출 코드에 닿지 않는다
        render_footer()
        return
    render_stepper(st.session_state.step)

    df = load_data()
    ss = st.session_state
    if ss.step == 3 and ss.gen is not None:
        render_step3(df)
    elif ss.step == 4 and ss.gen is not None:
        render_step4(df)
    else:
        render_step1(df)

    render_footer()


main()
