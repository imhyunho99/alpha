"""증권신고서 본문에서 공모주 판정에 쓰는 값을 뽑는다. 네트워크 없음 — 순수 함수.

OpenDART 가 구조화해 주는 것은 청약일·납입일·모집가액·인수인뿐이다. 기관 경쟁률, 의무보유 확약,
상장일 유통가능 비율, 희망 공모가 밴드, 최소 청약 단위는 신고서 본문 표에만 있다.
못 찾은 값은 None 으로 둔다. 추측해서 채우지 않는다 — 판정 쪽에서 '보류'가 된다.

실측(2026-12 신고서 7건): [발행조건확정] 정정신고서는 '정정 전/후' 대비표 뒤에 본문이 다시 나온다.
같은 값이 여러 번 나오면 마지막 것이 정정 후 값이다.
"""
from __future__ import annotations

import html
import re
from collections import Counter
from datetime import date
from typing import Optional

_TABLE = re.compile(r"<table\b.*?</table>", re.S | re.I)
_ROW = re.compile(r"<tr\b.*?</tr>", re.S | re.I)
# 뷰어 HTML 은 td/th, OpenDART 원문(XML)은 TD/TH/TE/TU 를 쓴다
_CELL = re.compile(r"<t[dheu]\b[^>]*>(.*?)</t[dheu]>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
_DATE = re.compile(r"(20\d{2})\s*[년.\-/]\s*(\d{1,2})\s*[월.\-/]\s*(\d{1,2})")
_NUM = re.compile(r"^-?[\d,]+(?:\.\d+)?$")


def _clean(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG.sub("", fragment))).strip()


def tables(markup: str) -> list[list[list[str]]]:
    """문서의 모든 표 → 행 → 칸 글자."""
    out = []
    for table in _TABLE.findall(markup):
        rows = [[_clean(c) for c in _CELL.findall(tr)] for tr in _ROW.findall(table)]
        rows = [r for r in rows if r]
        if rows:
            out.append(rows)
    return out


def plain_text(markup: str) -> str:
    return _clean(re.sub(r"<(script|style)\b.*?</\1>", " ", markup, flags=re.S | re.I))


def to_number(cell: str) -> Optional[float]:
    """'1,484,868,900' · '879.92' · '31.73%' · '11,500원 주1)' → 숫자. 숫자로 시작하지 않으면 None."""
    m = re.match(r"\s*(-?[\d,]+(?:\.\d+)?)", cell or "")
    if not m or not re.search(r"\d", m.group(1)):
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def parse_dates(text: str) -> list[date]:
    """'2026년 12월 14일 ~ 2026년 12월 15일' → [12/14, 12/15]. 날짜가 아닌 조합은 버린다."""
    found = []
    for y, m, d in _DATE.findall(text or ""):
        try:
            found.append(date(int(y), int(m), int(d)))
        except ValueError:
            continue
    return found


_PERIOD_END = re.compile(r"~\s*(?:(20\d{2})\s*[년.\-/]\s*)?(\d{1,2})\s*[월.\-/]\s*(\d{1,2})")


def parse_period(text: str) -> tuple[Optional[date], Optional[date]]:
    """청약기일 → (시작, 끝). 끝 날짜에 연도가 없는 표기('2026.12.11(금)~12.14(월)')도 읽는다."""
    text = text or ""
    first = _DATE.search(text)
    if not first:
        return None, None
    try:
        start = date(int(first.group(1)), int(first.group(2)), int(first.group(3)))
    except ValueError:
        return None, None
    end = start
    tail = _PERIOD_END.search(text, first.end())
    if tail:
        try:
            end = date(int(tail.group(1) or start.year), int(tail.group(2)), int(tail.group(3)))
            if end < start and not tail.group(1):      # 12.30 ~ 1.2 처럼 해를 넘긴다
                end = end.replace(year=start.year + 1)
        except ValueError:
            end = start
    return start, max(start, end)


def _key(cell: str) -> str:
    return re.sub(r"\s+", "", cell)


def _competition(tbls) -> Optional[float]:
    """수요예측 참여 내역 표의 '경쟁률' 행 마지막 숫자 = 전체 기관 경쟁률."""
    value = None
    for rows in tbls:
        for row in rows:
            if not _key(row[0]).startswith("경쟁률"):   # '경쟁률(주2)' 처럼 주석이 붙기도 한다
                continue
            nums = [to_number(c) for c in row[1:]]
            nums = [n for n in nums if n is not None]
            if nums and nums[-1] > 0:
                value = nums[-1]
    return value


def _lockup_pct(tbls) -> Optional[float]:
    """의무보유 확약기간별 참여내역: (합계 수량 − 미확약 수량) / 합계 수량.

    증권사마다 표를 국내/외국으로 쪼갠다. 합계 수량이 가장 큰 표가 전체 합계다.
    """
    best: Optional[tuple[float, float]] = None   # (합계 수량, 미확약 수량)
    for rows in tbls:
        none_row = next((r for r in rows if _key(r[0]) == "미확약"), None)
        total_row = next((r for r in rows if _key(r[0]) in ("합계", "총계")), None)
        if none_row is None or total_row is None or len(none_row) != len(total_row):
            continue
        tail = [(i, to_number(total_row[i])) for i in range(max(1, len(total_row) - 3), len(total_row))]
        tail = [(i, n) for i, n in tail if n is not None]
        if not tail:
            continue
        col, total = max(tail, key=lambda pair: pair[1])   # 건수·수량·가격 중 수량이 가장 크다
        unlocked = to_number(none_row[col]) or 0.0
        if total <= 0 or unlocked > total:
            continue
        if best is None or total >= best[0]:
            best = (total, unlocked)
    if best is None:
        return None
    return round((best[0] - best[1]) / best[0] * 100, 2)


_FLOAT_TEXT = re.compile(r"([\d.]+)\s*%\s*에\s*해당하는[^.%]{0,40}?상장\s*직후\s*유통\s*가능")


# "상장일 유통가능 물량은 4,218,360주(상장일 기준 35.01%)" 꼴
_FLOAT_TEXT2 = re.compile(r"상장\s*(?:일|직후)\s*유통\s*가능\s*(?:물량|주식수?)[은는이]?\s*[\d,]+\s*주\s*\([^)%]{0,20}?([\d.]+)\s*%")


def _float_pct(tbls, text: str) -> Optional[float]:
    """상장일에 바로 팔 수 있는 주식 비율(%)."""
    value = None
    for rows in tbls:
        for row in rows:
            if not re.match(r"상장(일|직후)유통가능", _key(row[0])):
                continue
            # 비율 칸에 % 기호가 없는 신고서도 있다. 주식 수는 100 을 넘으니 100 이하 숫자가 비율이다.
            pcts = [to_number(c) for c in row[1:]]
            pcts = [p for p in pcts if p is not None and 0 < p <= 100]
            if pcts:
                value = pcts[-1]
    if value is None:
        hits = _FLOAT_TEXT.findall(text) or _FLOAT_TEXT2.findall(text)
        if hits:
            try:
                value = float(hits[-1])
            except ValueError:
                value = None
    return value


_BAND = re.compile(r"희망\s*가액[^0-9]{0,30}?([\d,]{4,})\s*원\s*~\s*([\d,]{4,})\s*원")
_BAND2 = re.compile(r"희망\s*공모\s*가액[^0-9]{0,30}?([\d,]{4,})\s*원\s*~\s*([\d,]{4,})\s*원")
_CONFIRMED = re.compile(r"확정\s*공모\s*가액(?:인|을|은)?\s*([\d,]{4,})\s*원")


def _most_common(pairs):
    return Counter(pairs).most_common(1)[0][0] if pairs else None


def _band(text: str) -> tuple[Optional[int], Optional[int]]:
    pairs = [(int(a.replace(",", "")), int(b.replace(",", "")))
             for a, b in _BAND.findall(text) + _BAND2.findall(text)]
    pairs = [(a, b) for a, b in pairs if 0 < a <= b]
    best = _most_common(pairs)
    return best if best else (None, None)


def _confirmed_price(text: str) -> Optional[int]:
    """'확정공모가액을 11,500원으로 결정'. 마지막에 나온 값(정정 후)을 쓴다."""
    hits = [int(v.replace(",", "")) for v in _CONFIRMED.findall(text)]
    hits = [v for v in hits if v > 0]
    return hits[-1] if hits else None


_UNIT = re.compile(r"^(\d[\d,]*)\s*주\s*이상")
_UNIT_STEP = re.compile(r"^\d[\d,]*\s*주$")


def _min_units(tbls) -> Optional[int]:
    """일반청약자 청약단위 표([20주 이상 ~ 100주 이하 | 10주])의 가장 작은 '○주 이상' = 최소 청약 수량."""
    found = []
    for rows in tbls:
        for row in rows:
            m = _UNIT.match(row[0])
            if m and len(row) >= 2 and _UNIT_STEP.match(row[-1]):
                found.append(int(m.group(1).replace(",", "")))
    return min(found) if found else None


def _deposit_rate(tbls) -> Optional[float]:
    """일반청약자 청약증거금률(%). 보통 50."""
    value = None
    for rows in tbls:
        header = [_key(c) for c in rows[0]]
        if "청약증거금률" in header or "청약증거금율" in header:
            col = header.index("청약증거금률") if "청약증거금률" in header else header.index("청약증거금율")
            for row in rows[1:]:
                if len(row) == len(header) and "%" in row[col]:
                    rate = to_number(row[col])
                    if rate and 0 < rate <= 100:
                        value = rate
        for i, row in enumerate(rows):
            if _key(row[0]).startswith("청약증거금") and i + 1 < len(rows):
                nxt = rows[i + 1]
                if _key(nxt[0]) == "일반청약자" and "%" in nxt[-1]:
                    rate = to_number(nxt[-1])
                    if rate and 0 < rate <= 100:
                        value = rate
    return value


def _schedule(tbls) -> tuple[Optional[date], Optional[date], Optional[date]]:
    """표지의 [청약기일 | 납입기일 | …] 표. (청약 시작, 청약 끝, 납입일)"""
    result = (None, None, None)
    for rows in tbls:
        header = [_key(c) for c in rows[0]]
        if "청약기일" in header and "납입기일" in header and len(rows) > 1 and len(rows[1]) == len(header):
            start, end = parse_period(rows[1][header.index("청약기일")])
            pay = parse_dates(rows[1][header.index("납입기일")])
            if start:
                result = (start, end, pay[0] if pay else None)
    if result[0] is None:
        result = _schedule_from_terms(tbls)
    return result


def _schedule_from_terms(tbls) -> tuple[Optional[date], Optional[date], Optional[date]]:
    """표지 표가 없을 때: 공모 조건 표의 [일반청약자 | 개시일 | 날짜] / [종료일 | 날짜] / [납입기일 | 날짜]."""
    start = end = pay = None
    for rows in tbls:
        for i, row in enumerate(rows):
            keys = [_key(c) for c in row]
            if "일반청약자" in keys and "개시일" in keys and parse_dates(row[-1]):
                start = parse_dates(row[-1])[0]
                if i + 1 < len(rows) and _key(rows[i + 1][0]) == "종료일" and parse_dates(rows[i + 1][-1]):
                    end = parse_dates(rows[i + 1][-1])[0]
            if keys[0] == "납입기일" and len(row) == 2 and parse_dates(row[-1]):
                pay = parse_dates(row[-1])[0]
    return start, end or start, pay


_LEAD = re.compile(r"대표\s*주관\s*회사(?:인|는)?\s*([가-힣A-Za-z&]{2,12}(?:증권|투자증권))\s*(?:㈜|\(주\)|주식회사)?")


def _lead_underwriter(text: str) -> Optional[str]:
    """'대표주관회사인 미래에셋증권㈜' — 가장 자주 나오는 이름."""
    return _most_common(_LEAD.findall(text))


def extract(markup: str) -> dict:
    """신고서 한 건 → 판정 재료. 못 찾은 항목은 None."""
    tbls = tables(markup)
    text = plain_text(markup)
    squeezed = re.sub(r"\s+", "", text)
    low, high = _band(text)
    start, end, pay = _schedule(tbls)
    return {
        # 신규 상장 공모만 상장예비심사를 거친다. 상장사의 유상증자 신고서에는 이 말이 없다.
        "is_ipo": "상장예비심사" in squeezed,
        "is_spac": "기업인수목적" in squeezed[:20000],
        "band_low": low,
        "band_high": high,
        "confirmed_price": _confirmed_price(text),
        "inst_competition": _competition(tbls),
        "lockup_pct": _lockup_pct(tbls),
        "float_pct": _float_pct(tbls, text),
        "lead_underwriter": _lead_underwriter(text),
        "min_units": _min_units(tbls),
        "deposit_rate_pct": _deposit_rate(tbls),
        "sub_start": start.isoformat() if start else None,
        "sub_end": end.isoformat() if end else None,
        "pay_date": pay.isoformat() if pay else None,
    }
