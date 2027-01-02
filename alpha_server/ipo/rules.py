"""공모주 청약 판정 — 규칙 기반. 머신러닝을 쓰지 않는다(1년에 50~60건뿐이라 배울 표본이 없다).

판정은 셋 중 하나이고 항상 이유가 붙는다:
  청약      — 확인한 기준을 모두 통과
  건너뛰기  — 기준 하나라도 미달(알려진 정보만으로 충분하다)
  보류      — 미달은 없지만 아직 공시되지 않은 값이 있다. 추측해서 채우지 않는다.

기준값은 ~/AlphaModels/ipo/rules.json 에서 바꾼다(store.load_rules). 아래 숫자는 출발점이지 검증된
최적값이 아니다 — '기록'에 쌓이는 내 실제 손익을 보고 고친다.
"""
from __future__ import annotations

from typing import Optional

SUBSCRIBE = "청약"
SKIP = "건너뛰기"
HOLD = "보류"
NO_VERDICT = "판정 없음"

DEFAULT_RULES = {
    # 기관 수요예측 경쟁률(○:1)이 이보다 낮으면 건너뛴다
    "min_inst_competition": 500,
    # 상장일에 바로 팔 수 있는 주식 비율(%)이 이보다 높으면 건너뛴다
    "max_float_pct": 40,
    # 공모가가 희망 밴드 상단보다 낮게 정해지면(수요 부진 신호) 건너뛴다
    "skip_below_band_top": True,
    # 기관 의무보유 확약 비율(%) 하한. 0 이면 참고로만 보여준다
    "min_lockup_pct": 0,
    # 스팩(기업인수목적회사)도 판정 대상에 넣을지
    "include_spac": False,
}

_NUMERIC = ("min_inst_competition", "max_float_pct", "min_lockup_pct")
_BOOLEAN = ("skip_below_band_top", "include_spac")


def normalize(raw: Optional[dict]) -> dict:
    """설정 파일 값 중 쓸 수 있는 것만 기본값 위에 덮는다. 잘못된 값은 기본값으로 둔다."""
    rules = dict(DEFAULT_RULES)
    if not isinstance(raw, dict):
        return rules
    for key in _NUMERIC:
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            rules[key] = value
    for key in _BOOLEAN:
        if isinstance(raw.get(key), bool):
            rules[key] = raw[key]
    return rules


def _ratio(value: float) -> str:
    return f"{value:,.0f}:1"


def judge(ipo: dict, rules: Optional[dict] = None) -> dict:
    """ipo: price, band_high, inst_competition, float_pct, lockup_pct, is_spac, withdrawn.

    반환: {"verdict": 청약|건너뛰기|보류, "reasons": [...]}
    """
    cfg = normalize(rules)
    if ipo.get("withdrawn"):
        return {"verdict": SKIP, "reasons": ["공모 철회"]}
    if ipo.get("is_spac") and not cfg["include_spac"]:
        return {"verdict": SKIP, "reasons": ["스팩(기업인수목적회사)은 판정 대상에서 제외 — 설정 include_spac"]}

    failed: list[str] = []
    unknown: list[str] = []
    passed: list[str] = []

    price, band_high = ipo.get("price"), ipo.get("band_high")
    if price is None:
        unknown.append("공모가 확정 전 (수요예측 결과 미공시)")
    elif band_high and cfg["skip_below_band_top"]:
        if price < band_high:
            failed.append(f"공모가 {price:,.0f}원이 희망 밴드 상단 {band_high:,.0f}원보다 낮음")
        else:
            passed.append(f"공모가 {price:,.0f}원 — 희망 밴드 상단 이상")

    competition = ipo.get("inst_competition")
    floor = cfg["min_inst_competition"]
    if competition is None:
        unknown.append("기관 경쟁률 미공시")
    elif competition < floor:
        failed.append(f"기관 경쟁률 {_ratio(competition)} — 기준 {_ratio(floor)} 미달")
    else:
        passed.append(f"기관 경쟁률 {_ratio(competition)} (기준 {_ratio(floor)} 이상)")

    float_pct = ipo.get("float_pct")
    ceiling = cfg["max_float_pct"]
    if float_pct is None:
        unknown.append("상장일 유통가능 비율을 신고서에서 찾지 못함")
    elif float_pct > ceiling:
        failed.append(f"상장일 유통가능 {float_pct:.1f}% — 기준 {ceiling:g}% 초과")
    else:
        passed.append(f"상장일 유통가능 {float_pct:.1f}% (기준 {ceiling:g}% 이하)")

    lockup_floor = cfg["min_lockup_pct"]
    if lockup_floor > 0:
        lockup = ipo.get("lockup_pct")
        if lockup is None:
            unknown.append("의무보유 확약 비율 미공시")
        elif lockup < lockup_floor:
            failed.append(f"의무보유 확약 {lockup:.1f}% — 기준 {lockup_floor:g}% 미달")
        else:
            passed.append(f"의무보유 확약 {lockup:.1f}% (기준 {lockup_floor:g}% 이상)")

    if failed:
        return {"verdict": SKIP, "reasons": failed}
    if unknown:
        return {"verdict": HOLD, "reasons": unknown}
    return {"verdict": SUBSCRIBE, "reasons": passed}
