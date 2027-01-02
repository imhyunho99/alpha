"""공모주 일정 수집 → 판정 → 기록 손익. 주문 기능은 없다(자동 청약·자동 매도 금지).

과거 판정의 원칙: 청약 마감일이 지난 공모는 **마감일까지 접수된 신고서만** 보고 판정하고, 그 뒤로는
고치지 않는다(frozen). 나중에 알게 된 정보나 바뀐 기준으로 과거 판정을 다시 쓰면 규칙이 실제보다
잘 맞은 것처럼 보인다.
"""
from __future__ import annotations

import os
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from . import parse, rules, store
from .dart import DartClient, DartError, DartMissing

KST = timezone(timedelta(hours=9))
LOOKBACK_DAYS = 85            # OpenDART 는 회사를 지정하지 않으면 3개월까지만 목록을 준다
SUMMARY_LOOKBACK_DAYS = 365   # 주요정보는 '최초 접수일' 기준 — 신고서를 여러 번 정정해도 잡히게 넉넉히
STALE_AFTER = timedelta(hours=6)
REGISTRATION = "증권신고서(지분증권)"
WITHDRAWAL = "철회신고서"
MARKETS = {"Y": "유가증권", "K": "코스닥", "N": "코넥스", "E": "상장 전"}
DEFAULT_UNITS_NOTE = "증권사 공지 확인"

_refresh_lock = threading.Lock()


def today_kst() -> date:
    return datetime.now(KST).date()


def dart_key(username: str) -> Optional[str]:
    """화면에서 등록한 키(암호화 저장)가 먼저, 없으면 .env 의 DART_API_KEY."""
    from .. import credentials

    stored = credentials.get_credentials(username, "dart") or {}
    key = str(stored.get("api_key") or "").strip() or os.getenv("DART_API_KEY", "").strip()
    return key or None


# ---------- 수집 ----------

def _iso(value) -> Optional[date]:
    try:
        return date.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def _filed_on(filing: dict) -> Optional[date]:
    raw = str(filing.get("rcept_dt") or "")
    try:
        return datetime.strptime(raw, "%Y%m%d").date()
    except ValueError:
        return None


def _details(client: DartClient, rcept_no: str) -> dict:
    """신고서에서 뽑은 값. 공시 원문은 바뀌지 않으니 한 번 받으면 다시 받지 않는다."""
    cached = store.load_doc(rcept_no)
    if cached is not None:
        return cached
    details = parse.extract(client.document(rcept_no))
    store.save_doc(rcept_no, details)
    return details


def _merged(client: DartClient, registrations: list[dict]) -> tuple[dict, Optional[dict]]:
    """신고서 묶음(접수순)에서 항목별로 가장 최근에 적힌 값을 모은다.

    [발행조건확정] 신고서에는 유통가능 비율·청약 단위가 빠져 있고, [첨부정정] 공시는 원문이 아예 없다.
    그래서 마지막 한 건만 보지 않고, 뒤 신고서에 없는 값은 앞 신고서 것을 쓴다.
    돌려주는 두 번째 값은 원문을 읽은 마지막 신고서(없으면 None).
    """
    merged: dict = {}
    last: Optional[dict] = None
    for filing in registrations:
        try:
            details = _details(client, str(filing["rcept_no"]))
        except DartMissing:
            continue
        last = filing
        for key, value in details.items():
            if value is not None:
                merged[key] = value
    return merged, last


def _latest(rows: list[dict]) -> dict:
    return max(rows, key=lambda r: str(r.get("rcept_no") or "")) if rows else {}


def _summary(client: DartClient, corp_code: str, today: date) -> dict:
    """OpenDART 주요정보에서 일정·주관사. 못 받으면 빈 값 — 신고서 본문 값으로 대신한다."""
    try:
        groups = client.equity_summary(corp_code, today - timedelta(days=SUMMARY_LOOKBACK_DAYS), today)
    except DartError:
        return {}
    general = _latest(groups.get("일반사항") or [])
    start, end = parse.parse_period(str(general.get("sbd") or ""))
    pay = parse.parse_dates(str(general.get("pymd") or ""))
    rcept_no = str(general.get("rcept_no") or "")
    underwriters: list[str] = []
    rows = [r for r in groups.get("인수인정보") or [] if not rcept_no or str(r.get("rcept_no")) == rcept_no]
    # 대표주관사를 앞에 둔다 — 청약은 보통 거기서 한다
    for row in sorted(rows, key=lambda r: 0 if "대표" in str(r.get("actsen") or "") else 1):
        name = str(row.get("actnmn") or "").strip()
        if name and name != "-" and name not in underwriters:
            underwriters.append(name)
    return {
        "sub_start": start.isoformat() if start else None,
        "sub_end": end.isoformat() if end else None,
        "pay_date": pay[0].isoformat() if pay else None,
        "underwriters": underwriters,
    }


def _status(withdrawn: bool, start: Optional[date], end: Optional[date], today: date) -> str:
    if withdrawn:
        return "철회"
    if not start or not end:
        return "일정 미정"
    if today < start:
        return "청약 예정"
    if today <= end:
        return "청약 중"
    return "청약 마감"


def _min_deposit(price, band_high, units, rate) -> tuple[Optional[int], bool]:
    """(최소 증거금, 추정 여부). 공모가 확정 전에는 밴드 상단으로 계산해 '최대'로 표시한다."""
    basis = price or band_high
    if not basis or not units or not rate:
        return None, False
    return int(round(basis * units * rate / 100)), price is None


def _build(corp: dict, filing: Optional[dict], details: dict, summary: dict, withdrawn: bool,
           today: date, previous: dict) -> dict:
    start = _iso(summary.get("sub_start")) or _iso(details.get("sub_start"))
    end = _iso(summary.get("sub_end")) or _iso(details.get("sub_end")) or start
    pay = _iso(summary.get("pay_date")) or _iso(details.get("pay_date"))
    price = details.get("confirmed_price")
    deposit, estimated = _min_deposit(price, details.get("band_high"), details.get("min_units"),
                                      details.get("deposit_rate_pct"))
    rcept_no = str((filing or {}).get("rcept_no") or "")
    name = str(corp.get("corp_name") or "")
    return {
        "corp_code": str(corp.get("corp_code") or ""),
        "name": name,
        "market": MARKETS.get(str(corp.get("corp_cls") or ""), ""),
        # 본문에 '기업인수목적'이 언급됐다고 스팩은 아니다(실데이터에서 일반 기업이 잘못 걸림) — 회사 이름으로만 가린다
        "is_spac": "스팩" in name or "기업인수목적" in name,
        "withdrawn": withdrawn,
        "status": _status(withdrawn, start, end, today),
        "sub_start": start.isoformat() if start else None,
        "sub_end": end.isoformat() if end else None,
        "refund_date": pay.isoformat() if pay else None,   # 납입일 = 미배정 증거금 환불일
        "listing_date": previous.get("listing_date"),      # 신고서에는 없다(거래소 공지) — 기록할 때 채운다
        "band_low": details.get("band_low"),
        "band_high": details.get("band_high"),
        "price": price,
        "underwriters": (summary.get("underwriters")
                         or ([details["lead_underwriter"]] if details.get("lead_underwriter") else [])
                         or previous.get("underwriters") or []),
        "min_units": details.get("min_units"),
        "deposit_rate_pct": details.get("deposit_rate_pct"),
        "min_deposit": deposit,
        "min_deposit_estimated": estimated,
        "inst_competition": details.get("inst_competition"),
        "lockup_pct": details.get("lockup_pct"),
        "float_pct": details.get("float_pct"),
        "rcept_no": rcept_no,
        "dart_url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}" if rcept_no else "",
        "first_seen": previous.get("first_seen") or today.isoformat(),
        "updated_at": today.isoformat(),
    }


def _one(client: DartClient, corp_filings: list[dict], previous: dict, cfg: dict, today: date) -> Optional[dict]:
    """회사 한 곳의 공시 묶음 → 공모 항목. 신규 상장 공모가 아니면 None."""
    filings = sorted(corp_filings, key=lambda f: str(f.get("rcept_no") or ""))
    registrations = [f for f in filings if REGISTRATION in str(f.get("report_nm") or "")]
    if not registrations:
        return None
    latest_details, latest = _merged(client, registrations)
    if latest is None or not latest_details.get("is_ipo"):
        return None
    withdrawn = any(WITHDRAWAL in str(f.get("report_nm") or "")
                    and str(f.get("rcept_no")) > str(latest.get("rcept_no")) for f in filings)

    frozen = bool((previous.get("verdict") or {}).get("frozen"))
    if frozen:
        # 마감된 공모: 판정과 당시 값은 그대로. 철회 여부만 따라간다.
        entry = dict(previous)
        if withdrawn and not entry.get("withdrawn"):
            entry.update(withdrawn=True, status="철회", updated_at=today.isoformat())
        return entry

    summary = _summary(client, str(latest.get("corp_code") or ""), today)
    end = _iso(summary.get("sub_end")) or _iso(latest_details.get("sub_end"))
    closed = bool(end and today > end)

    judged_from, details = latest, latest_details
    if closed:
        # 청약 마감일까지 접수된 신고서만 본다
        known = [f for f in registrations if (_filed_on(f) or today) <= end]
        details, judged_from = _merged(client, known)
        earlier = previous.get("verdict")
        if earlier and judged_from and previous.get("rcept_no") == str(judged_from["rcept_no"]):
            # 마감 전에 같은 신고서로 이미 판정했다 — 그때 본 판정을 그대로 굳힌다(지금 기준으로 다시 계산하지 않는다)
            entry = dict(previous, withdrawn=withdrawn, status=_status(withdrawn, _iso(previous.get("sub_start")), end, today),
                         updated_at=today.isoformat())
            entry["verdict"] = dict(earlier, frozen=True)
            return entry

    entry = _build(latest, judged_from or latest, details or latest_details, summary, withdrawn, today, previous)
    if closed and judged_from is None:
        earlier = previous.get("verdict")
        if earlier:      # 마감 전에 이미 판정해 둔 것이 있으면 그것이 당시 판정이다
            verdict = dict(earlier, frozen=True)
        else:
            verdict = {"verdict": rules.NO_VERDICT, "judged_on": today.isoformat(), "frozen": True, "backfilled": True,
                       "reasons": ["청약 마감 전에 접수된 신고서를 구하지 못해 당시 판정을 만들 수 없음"]}
    else:
        verdict = rules.judge(entry, cfg)
        verdict.update(judged_on=today.isoformat(), frozen=closed, backfilled=closed)
    entry["verdict"] = verdict
    return entry


def refresh(client: DartClient, today: Optional[date] = None) -> dict:
    """OpenDART 에서 최근 공모를 다시 모은다. 목록에서 빠진(3개월 넘은) 항목은 저장된 그대로 둔다."""
    today = today or today_kst()
    with _refresh_lock:
        filings = client.filings(today - timedelta(days=LOOKBACK_DAYS), today)
        by_corp: dict[str, list[dict]] = {}
        for filing in filings:
            if filing.get("corp_code") and filing.get("rcept_no"):
                by_corp.setdefault(str(filing["corp_code"]), []).append(filing)

        state = store.load_state()
        cfg = store.load_rules()
        errors: list[str] = []
        for corp_code, corp_filings in by_corp.items():
            previous = state["ipos"].get(corp_code) or {}
            try:
                entry = _one(client, corp_filings, previous, cfg, today)
            except DartError as exc:
                # 한 회사가 실패해도 나머지는 계속. 키·한도 문제면 전부 실패하니 첫 오류에서 멈춘다.
                errors.append(f"{corp_filings[0].get('corp_name', corp_code)}: {exc}")
                if "인증키" in str(exc) or "한도" in str(exc):
                    raise
                continue
            if entry is not None:
                state["ipos"][corp_code] = entry
        _roll_status(state, today)
        state["updated_at"] = datetime.now(timezone.utc).isoformat()
        state["errors"] = errors[:10]
        store.save_state(state)
    return state


def _roll_status(state: dict, today: date) -> None:
    """목록에서 빠진 항목도 날짜가 지나면 상태를 넘긴다(청약 중 → 청약 마감)."""
    for entry in state["ipos"].values():
        entry["status"] = _status(bool(entry.get("withdrawn")), _iso(entry.get("sub_start")),
                                  _iso(entry.get("sub_end")), today)


def is_stale(state: dict, now: Optional[datetime] = None) -> bool:
    updated = state.get("updated_at")
    if not updated:
        return True
    try:
        return (now or datetime.now(timezone.utc)) - datetime.fromisoformat(updated) > STALE_AFTER
    except (TypeError, ValueError):
        return True


def listing(state: Optional[dict] = None, today: Optional[date] = None) -> list[dict]:
    """화면용 목록. 다가오는 청약이 위, 지난 것은 최근 순으로 아래."""
    state = state if state is not None else store.load_state()
    today = today or today_kst()
    _roll_status(state, today)
    entries = list(state["ipos"].values())

    def order(entry: dict):
        end = _iso(entry.get("sub_end"))
        start = _iso(entry.get("sub_start"))
        if end is None:
            return (1, 0, entry.get("name") or "")
        if end >= today:
            return (0, (start or end).toordinal(), entry.get("name") or "")
        return (2, -end.toordinal(), entry.get("name") or "")

    return sorted(entries, key=order)


# ---------- 내 청약 기록 ----------

def record_net(record: dict) -> Optional[float]:
    """수수료·세금을 뺀 실제 손익. 아직 안 판 주식이 있으면 None(미정)."""
    shares = record.get("shares") or 0
    fees = float(record.get("fees") or 0)
    if shares <= 0:
        return -fees          # 청약했지만 0주 배정 — 청약 수수료만 나간다
    sell = record.get("sell_price")
    if sell is None:
        return None
    return (float(sell) - float(record.get("offer_price") or 0)) * shares - fees


def _md(iso) -> str:
    try:
        d = date.fromisoformat(str(iso))
    except ValueError:
        return ""
    return f"{d.month}/{d.day} "


def record_detail(record: dict) -> dict:
    """기록 한 건의 돈 흐름: 필요했던 증거금 → 배정·환불 → 매도 → 순손익·수익률.

    수익률은 실제로 주식값으로 들어간 돈(배정 주수 × 공모가) 대비다. 증거금은 이틀 묶였다 돌아오는 돈이라 분모로 쓰지 않는다.
    """
    price = float(record.get("offer_price") or 0)
    shares = int(record.get("shares") or 0)
    applied = record.get("applied_shares")
    rate = float(record.get("deposit_rate_pct") or 50)
    fees = float(record.get("fees") or 0)
    sell = record.get("sell_price")
    net = record_net(record)
    invested = price * shares
    deposit = round(price * applied * rate / 100) if applied else None
    refund = round(deposit - invested) if deposit is not None else None
    return_pct = round(net / invested * 100, 1) if net is not None and invested > 0 else None

    steps = []
    if applied:
        steps.append(f"{_md(record.get('subscribed_on'))}{applied:,}주 청약 (증거금 {deposit:,.0f}원)")
    if shares <= 0:
        steps.append("배정 없음 · 전액 환불" if applied else "배정 없음")
        steps.append(f"수수료 {fees:,.0f}원 손실" if fees else "손익 없음")
    else:
        got = f"{shares:,}주 배정 ({invested:,.0f}원)"
        if refund is not None and refund > 0:
            got += f" · {refund:,.0f}원 환불"
        elif refund is not None and refund < 0:
            got += f" · {-refund:,.0f}원 추가 납입"
        steps.append(got)
        if sell is None:
            steps.append("보유 중")
        else:
            steps.append(f"{_md(record.get('sold_on'))}{float(sell):,.0f}원에 매도")
            steps.append(f"{net:+,.0f}원 ({return_pct:+.1f}%)")
    return {"net": net, "deposit": deposit, "invested": round(invested), "refund": refund,
            "return_pct": return_pct, "story": " → ".join(steps)}


def records_view(username: str) -> dict:
    rows = sorted(store.load_records(username),
                  key=lambda r: (str(r.get("sold_on") or r.get("subscribed_on") or ""), str(r.get("id"))), reverse=True)
    settled = wins = 0
    total = fees = invested = 0.0
    for row in rows:
        row.update(record_detail(row))
        net = row["net"]
        fees += float(row.get("fees") or 0)
        if net is not None:
            settled += 1
            total += net
            invested += row["invested"]
            wins += 1 if net > 0 else 0
    return {
        "records": rows,
        "summary": {
            "count": len(rows),
            "settled": settled,
            "pending": len(rows) - settled,
            "wins": wins,
            "net_total": round(total),
            "fees_total": round(fees),
            "invested_total": round(invested),      # 끝난 청약에서 주식값으로 들어간 돈
            "return_pct": round(total / invested * 100, 1) if invested > 0 else None,
        },
    }


# ---------- 청약일 알림 ----------

def notify_due(username: str, state: Optional[dict] = None, today: Optional[date] = None) -> list[str]:
    """오늘 청약할 수 있는 '청약' 판정 종목을 알린다. 종목·날짜마다 한 번."""
    from .. import notify

    today = today or today_kst()
    sent = []
    for entry in listing(state, today):
        if entry.get("status") != "청약 중" or (entry.get("verdict") or {}).get("verdict") != rules.SUBSCRIBE:
            continue
        bits = [f"청약 마감 {entry.get('sub_end')}"]
        if entry.get("underwriters"):
            bits.append(entry["underwriters"][0])
        if entry.get("min_deposit"):
            bits.append(f"최소 증거금 {entry['min_deposit']:,}원")
        result = notify.send(username, f"공모주 청약: {entry.get('name')}", " · ".join(bits),
                             key=f"ipo:{entry.get('corp_code')}:{today.isoformat()}",
                             min_interval=timedelta(hours=20))
        if result.get("sent"):
            sent.append(str(entry.get("name")))
    return sent


def background_tick(now: Optional[datetime] = None) -> None:
    """서버가 한 시간마다 부른다. 키를 등록한 사용자가 있으면 6시간마다 새로 모으고, 청약일 낮에 알린다.
    예외를 밖으로 던지지 않는다 — 공모주 때문에 서버가 멈추면 안 된다."""
    from .. import credentials

    try:
        now = now or datetime.now(timezone.utc)
        users = credentials.users_with("dart")
        if not users:
            return
        state = store.load_state()
        if is_stale(state, now):
            key = dart_key(users[0])
            if key:
                state = refresh(DartClient(key), now.astimezone(KST).date())
        local = now.astimezone(KST)
        if local.weekday() < 5 and 8 <= local.hour < 15:     # 청약은 평일 낮에만 받는다
            for username in users:
                notify_due(username, state, local.date())
    except Exception as exc:
        print(f"[ipo] 자동 갱신 오류: {type(exc).__name__}: {exc}", flush=True)
