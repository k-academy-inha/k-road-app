# -*- coding: utf-8 -*-
"""후보 차시 목록에서 시청 시간이 [min_minutes, max_minutes] 구간에 맞는 부분집합을 고른다.

탐색: 후보가 적어(주당 보통 4~12개) 2^N 전수조사로 모든 부분집합을 찾는다.
  1) 후보가 MAX_CANDIDATES(12)개를 넘으면 앞에서부터 12개만 남긴다.
  2) must_include 가 전부 포함된 조합만 후보로 남긴다.
  3) 그중 min_minutes~max_minutes 안에 드는 조합을 우선한다.
  4) 같은 등급 안에서는 prefer_drop 포함 개수가 적은 쪽 -> 구간 중앙값과 가까운 쪽 ->
     차시 수가 많은 쪽 순으로 고른다.
  범위를 만족하는 조합이 없으면 그 이유와 함께 가장 가까운 조합을 돌려준다.

목표 구간은 전역 변수가 아니라 함수 인자로 받는다(여러 세션이 동시에 다른 목표로 부르는 웹 앱이라서).
재생시간은 data/segments_index.json 의 duration_sec 에서 읽는다(load_durations).
"""
import itertools
import json
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data" / "segments_index.json"
MAX_CANDIDATES = 12  # 이보다 많으면 앞에서부터 이 개수만 남기고 자른다(2^12 전수조사까지만 허용)


def load_durations(codes):
    """segment_code -> 재생시간(분). 없는 코드는 None."""
    with open(DATA, encoding="utf-8") as f:
        sec = {r["segment_code"]: r["duration_sec"] for r in json.load(f)}
    return {c: (round(sec[c] / 60, 2) if sec.get(c) is not None else None) for c in codes}


def best_subset(items, min_minutes, max_minutes, must_include=(), prefer_drop=()):
    """items: [(segment_code, duration_min), ...] 순서 유지.
    후보가 MAX_CANDIDATES(12)개를 넘으면 앞에서부터 12개만 남기고 나머지는 자른다.
    반환: (선택된 인덱스 집합, 합계, 상태 'ok'|'no_fit', 메모, 잘라낸 후보 수)"""
    cut = 0
    if len(items) > MAX_CANDIDATES:
        cut = len(items) - MAX_CANDIDATES
        items = items[:MAX_CANDIDATES]

    n = len(items)
    codes = [c for c, _ in items]
    durs = [d for _, d in items]
    mid = (min_minutes + max_minutes) / 2.0
    must_idx = {i for i, c in enumerate(codes) if c in must_include}
    prefer_drop_idx = {i for i, c in enumerate(codes) if c in prefer_drop} - must_idx

    missing_must = set(must_include) - set(codes)
    if missing_must:
        raise ValueError(f"must_include에 candidates에 없는 세그먼트가 있습니다: {sorted(missing_must)}")

    best = None       # min~max 범위 안, must_include 만족
    best_any = None   # must_include만 만족(범위는 무시), 중앙값에 가장 가까운 조합
    for r in range(n, -1, -1):
        for combo in itertools.combinations(range(n), r):
            cset = set(combo)
            if not must_idx <= cset:
                continue  # must_include 중 하나라도 빠지면 아예 후보에서 제외
            total = sum(durs[i] for i in combo)
            dist = abs(total - mid)
            n_prefer_kept = len(prefer_drop_idx & cset)
            key = (n_prefer_kept, dist, -len(combo))
            if best_any is None or key < best_any[0]:
                best_any = (key, combo, total)
            if min_minutes <= total <= max_minutes:
                if best is None or key < best[0]:
                    best = (key, combo, total)
    if best is not None:
        _, combo, total = best
        return set(combo), round(total, 1), "ok", "", cut

    _, combo, total = best_any
    if must_idx:
        kept_must = ", ".join(codes[i] for i in sorted(must_idx))
        if total < min_minutes:
            why = f"필수 세그먼트({kept_must}) 포함 시 최소 {total:.1f}분으로 {min_minutes:.0f}분 미달 -- 목표보다 내용 우선"
        else:
            why = f"필수 세그먼트({kept_must}) 포함 시 {total:.1f}분으로 {max_minutes:.0f}분 초과 -- 목표보다 내용 우선"
    elif total < min_minutes:
        why = f"전체를 다 합쳐도 {total:.1f}분으로 {min_minutes:.0f}분 미달(후보 자체가 부족)"
    else:
        why = f"가장 적게 골라도(1개) {total:.1f}분으로 {max_minutes:.0f}분 초과(개별 유닛이 너무 김)"
    return set(combo), round(total, 1), "no_fit", why, cut
