"""공모주: 신고서 파싱 → 규칙 판정 → 수집(과거 판정 고정) → 기록 손익 → API → 화면.

표 모양은 2026-12 실제 신고서(엠디에스코리아·제논·데스틴파워·우리투자제1호스팩·바이다)에서 본 그대로 줄였다.
네트워크는 타지 않는다 — OpenDART 는 가짜 클라이언트로 대신한다.
"""
from __future__ import annotations

import io
import os
import zipfile
from datetime import date, datetime, timedelta, timezone

import pytest

from alpha_server.ipo import dart, parse, rules, service, store


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))


# ---------- 신고서 조각 ----------

def _table(rows, cell="td"):
    body = "".join("<tr>" + "".join(f"<{cell}>{c}</{cell}>" for c in row) + "</tr>" for row in rows)
    return f"<table>{body}</table>"


COVER = _table([
    ["청약기일", "납입기일", "청약공고일", "배정공고일", "배정기준일"],
    ["2026년 12월 14일 ~ 2026년 12월 15일", "2026년 12월 17일", "2026년 12월 14일", "2026년 12월 17일", "-"],
])
COMPETITION = _table([
    ["구분", "국내 기관투자자", "외국 기관투자자", "합계"],
    ["건수", "284", "630", "52", "-", "1,962"],
    ["수량", "292,651,600", "358,089,400", "32,476,000", "-", "1,484,868,900"],
    ["경쟁률", "173.42", "212.20", "19.25", "-", "879.92"],
])
# 증권사는 확약 표를 국내 / 외국+합계 둘로 쪼갠다. 합계 수량이 가장 큰 표가 전체다.
LOCKUP_DOMESTIC = _table([
    ["구 분", "건수", "수량", "신청가격", "건수", "수량", "신청가격"],
    ["6개월 확약", "-", "-", "-", "8", "6,923,700", "11,500"],
    ["미확약", "281", "289,275,600", "11,468", "620", "351,144,600", "11,436"],
    ["합 계", "284", "292,651,600", "11,468", "630", "358,089,400", "11,437"],
])
LOCKUP_TOTAL = _table([
    ["구 분", "외국 기관투자자", "합 계"],
    ["6개월 확약", "-", "-", "-", "16", "10,814,000", "11,500"],
    ["15일 확약", "-", "-", "-", "5", "5,084,100", "11,500"],
    ["미확약", "52", "32,476,000", "11,497", "1,940", "1,468,970,800", "11,453"],
    ["합 계", "52", "32,476,000", "11,497", "1,962", "1,484,868,900", "11,454"],
])
FLOAT = _table([
    ["구분", "공모 후 기준"],
    ["주식수", "유통가능 주식수 비율"],
    ["상장일 유통가능 주식수", "2,250,000", "31.73%"],
    ["상장 후 6개월 뒤 유통가능 주식수", "2,855,834", "40.28%"],
])
UNITS = _table([
    ["청약주식수", "청약단위"],
    ["20주 이상 ~ 100주 이하", "10주"],
    ["100주 초과 ~ 5,000주 이하", "100주"],
])
DEPOSIT = _table([
    ["구 분", "일반청약자배정물량", "최고 청약한도", "청약증거금률"],
    ["미래에셋증권㈜", "562,500주", "주1)", "50%"],
])
BAND = "<p>대표주관회사와 발행회사가 협의하여 제시한 공모희망가액인 9,500원 ~ 11,500원 중 최저가액인 9,500원 기준입니다.</p>"
CONFIRMED = "<p>수요예측 결과를 반영하여 1주당 확정공모가액을 11,500원으로 최종 결정하였습니다.</p>"
IPO_MARK = "<p>당사는 한국거래소에 상장예비심사 신청서를 제출하여 승인을 받았습니다. 수요예측을 실시합니다.</p>"


def filing_doc(*parts, ipo=True):
    return "<html><body>" + (IPO_MARK if ipo else "<p>주주배정후 실권주 일반공모 유상증자</p>") + "".join(parts) + "</body></html>"


FIRST_FILING = filing_doc(COVER, BAND, FLOAT, UNITS, DEPOSIT)                       # 수요예측 전
PRICED_FILING = filing_doc(COVER, BAND, CONFIRMED, COMPETITION, LOCKUP_DOMESTIC, LOCKUP_TOTAL, FLOAT, UNITS, DEPOSIT)


# ---------- 파싱 ----------

def test_extract_reads_every_field_from_a_priced_filing():
    d = parse.extract(PRICED_FILING)
    assert d["is_ipo"] is True and d["is_spac"] is False
    assert (d["band_low"], d["band_high"], d["confirmed_price"]) == (9500, 11500, 11500)
    assert d["inst_competition"] == 879.92
    assert d["lockup_pct"] == pytest.approx((1_484_868_900 - 1_468_970_800) / 1_484_868_900 * 100, abs=0.01)
    assert d["float_pct"] == 31.73
    assert d["min_units"] == 20 and d["deposit_rate_pct"] == 50
    assert d["lead_underwriter"] is None                      # 본문에 주관사 문장이 없으면 비워 둔다
    assert (d["sub_start"], d["sub_end"], d["pay_date"]) == ("2026-12-14", "2026-12-15", "2026-12-17")


def test_extract_leaves_unpublished_values_empty_instead_of_guessing():
    d = parse.extract(FIRST_FILING)
    assert d["confirmed_price"] is None and d["inst_competition"] is None and d["lockup_pct"] is None
    assert d["band_high"] == 11500 and d["float_pct"] == 31.73     # 최초 신고서에 이미 있는 값은 읽는다


def test_extract_takes_the_corrected_value_when_a_correction_repeats_the_table():
    before = FLOAT.replace("31.73%", "31.84%")
    d = parse.extract(filing_doc(before, "<p>확정공모가액을 결정할 예정입니다.</p>", FLOAT,
                                 "<p>확정공모가액인 9,000원 기준</p>", "<p>확정공모가액 11,500원 기준입니다</p>"))
    assert d["float_pct"] == 31.73 and d["confirmed_price"] == 11500


def test_extract_handles_other_underwriters_table_shapes():
    competition = _table([["건수", "16", "1,930"], ["수량", "61,223,000", "5,606,920,000"],
                          ["경쟁률(주2)", "12.56", "1,150.14"]])
    float_no_sign = _table([["구분", "추가 해제 물량", "누적 유통가능주식수", "유통가능 주식수비율"],
                            ["상장일 유통가능", "-", "5,841,640", "39.25"]])
    terms = _table([["청약기일주3)", "기관투자자", "개시일", "2026년 12월 14일(월)"], ["종료일", "2026년 12월 15일(화)"],
                    ["일반청약자", "개시일", "2026년 12월 14일(월)"], ["종료일", "2026년 12월 15일(화)"],
                    ["청약증거금주4)", "기관투자자", "0%"], ["일반청약자", "50%"],
                    ["납 입 기 일", "2026년 12월 17일(목)"]])
    d = parse.extract(filing_doc(competition, float_no_sign, terms))
    assert d["inst_competition"] == 1150.14
    assert d["float_pct"] == 39.25
    assert (d["sub_start"], d["sub_end"], d["pay_date"]) == ("2026-12-14", "2026-12-15", "2026-12-17")
    assert d["deposit_rate_pct"] == 50


def test_extract_reads_opendart_xml_cell_tags():
    xml = filing_doc(_table([["건수", "1,962"], ["수량", "1,484,868,900"], ["경쟁률", "879.92"]], cell="TE")
                     .replace("<table>", "<TABLE>").replace("</table>", "</TABLE>")
                     .replace("<tr>", "<TR>").replace("</tr>", "</TR>"))
    assert parse.extract(xml)["inst_competition"] == 879.92


def test_rights_offering_and_spac_are_told_apart():
    assert parse.extract(filing_doc(COVER, ipo=False))["is_ipo"] is False
    assert parse.extract(filing_doc("<p>우리투자제1호기업인수목적 주식회사</p>"))["is_spac"] is True


def test_parse_period_and_numbers():
    assert parse.parse_period("2026년 12월 14일 ~ 2026년 12월 15일") == (date(2026, 12, 14), date(2026, 12, 15))
    assert parse.parse_period("2027.01.25") == (date(2027, 1, 25), date(2027, 1, 25))
    assert parse.parse_period("2026.12.11(금)~12.14(월)") == (date(2026, 12, 11), date(2026, 12, 14))   # 끝에 연도 없음
    assert parse.parse_period("2026.12.30 ~ 1.2") == (date(2026, 12, 30), date(2027, 1, 2))
    assert parse.parse_period("-") == (None, None)
    assert parse.parse_period("2026년 13월 40일") == (None, None)
    assert parse.to_number("11,500원 주1)") == 11500 and parse.to_number("-") is None and parse.to_number("주1)") is None


# ---------- 판정 ----------

GOOD = {"price": 11500, "band_high": 11500, "inst_competition": 879.92, "float_pct": 31.73, "lockup_pct": 1.07}


def test_judge_subscribes_only_when_every_check_passes():
    v = rules.judge(GOOD)
    assert v["verdict"] == "청약" and len(v["reasons"]) == 3


@pytest.mark.parametrize("change, word", [
    ({"inst_competition": 65.52}, "기관 경쟁률"),
    ({"float_pct": 45.0}, "유통가능"),
    ({"price": 8000}, "밴드 상단"),
])
def test_judge_skips_on_any_failed_check(change, word):
    v = rules.judge({**GOOD, **change})
    assert v["verdict"] == "건너뛰기" and word in v["reasons"][0]


def test_judge_holds_when_a_value_is_not_published_yet():
    v = rules.judge({**GOOD, "price": None, "inst_competition": None})
    assert v["verdict"] == "보류" and len(v["reasons"]) == 2
    assert rules.judge({**GOOD, "float_pct": None})["verdict"] == "보류"


def test_judge_skip_beats_hold_and_withdrawn_or_spac_is_skipped():
    assert rules.judge({**GOOD, "inst_competition": None, "float_pct": 60})["verdict"] == "건너뛰기"
    assert rules.judge({**GOOD, "withdrawn": True})["reasons"] == ["공모 철회"]
    assert rules.judge({**GOOD, "is_spac": True})["verdict"] == "건너뛰기"
    assert rules.judge({**GOOD, "is_spac": True}, {"include_spac": True})["verdict"] == "청약"


def test_judge_thresholds_come_from_config_and_bad_values_fall_back():
    assert rules.judge(GOOD, {"min_inst_competition": 1000})["verdict"] == "건너뛰기"
    assert rules.judge({**GOOD, "price": 8000}, {"skip_below_band_top": False})["verdict"] == "청약"
    assert rules.judge(GOOD, {"min_lockup_pct": 5})["verdict"] == "건너뛰기"
    cfg = rules.normalize({"min_inst_competition": "많이", "max_float_pct": -1, "include_spac": "yes", "x": 1})
    assert cfg == rules.DEFAULT_RULES


# ---------- 저장 ----------

def test_rules_file_is_created_for_the_user_to_edit(tmp_path):
    assert store.load_rules() == rules.DEFAULT_RULES
    path = store.rules_path()
    assert os.path.exists(path) and path.startswith(str(tmp_path))
    with open(path, "w", encoding="utf-8") as f:
        f.write('{"min_inst_competition": 800, "max_float_pct": "x"}')
    loaded = store.load_rules()
    assert loaded["min_inst_competition"] == 800 and loaded["max_float_pct"] == 40
    with open(path, "w", encoding="utf-8") as f:
        f.write("{깨진 파일")
    assert store.load_rules() == rules.DEFAULT_RULES


def test_records_are_kept_per_user_and_names_cannot_escape_the_folder(tmp_path):
    a = store.upsert_record("kim", {"name": "가", "offer_price": 10000, "shares": 1})
    store.upsert_record("kim", {**a, "shares": 2})
    assert [r["shares"] for r in store.load_records("kim")] == [2]
    assert store.load_records("lee") == []
    store.upsert_record("../../etc", {"name": "x"})
    assert os.path.exists(os.path.join(store.IPO_DIR, "records", "etc.json"))
    with pytest.raises(ValueError):
        store.load_records("../")
    assert store.delete_record("kim", a["id"]) is True and store.delete_record("kim", a["id"]) is False


# ---------- OpenDART 클라이언트 ----------

class _Resp:
    def __init__(self, payload=None, content=b""):
        self._payload, self.content = payload, content

    def raise_for_status(self):
        return None

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def test_dart_filings_walks_every_page():
    calls = []

    def get(url, params, timeout):
        calls.append(params)
        page = params["page_no"]
        return _Resp({"status": "000", "total_page": 2, "list": [{"rcept_no": f"{page}"}]})

    rows = dart.DartClient("k" * 40, get=get).filings(date(2026, 10, 1), date(2026, 12, 29))
    assert [r["rcept_no"] for r in rows] == ["1", "2"]
    assert calls[0]["bgn_de"] == "20261001" and calls[0]["pblntf_detail_ty"] == "C001"


def test_dart_no_data_is_empty_but_key_problems_are_explained():
    ok = dart.DartClient("k" * 40, get=lambda *a, **k: _Resp({"status": "013", "message": "조회된 데이타가 없습니다."}))
    assert ok.filings(date(2026, 12, 1), date(2026, 12, 2)) == [] and ok.equity_summary("1", date.today(), date.today()) == {}
    bad = dart.DartClient("k" * 40, get=lambda *a, **k: _Resp({"status": "010", "message": "등록되지 않은 키입니다."}))
    with pytest.raises(dart.DartError, match="인증키"):
        bad.filings(date(2026, 12, 1), date(2026, 12, 2))
    with pytest.raises(dart.DartError):
        dart.DartClient("  ")


def test_dart_connection_error_never_shows_the_key():
    import requests

    secret = "SECRETKEY" * 4

    def get(url, params, timeout):
        raise requests.ConnectionError(f"failed: {url}?crtfc_key={params['crtfc_key']}")

    with pytest.raises(dart.DartError) as err:
        dart.DartClient(secret, get=get).filings(date(2026, 12, 1), date(2026, 12, 2))
    assert secret not in str(err.value)


def test_dart_document_unzips_the_main_file_and_reports_errors():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("20261211000512_00001.xml", "<p>첨부</p>")
        z.writestr("20261211000512.xml", PRICED_FILING)
    client = dart.DartClient("k" * 40, get=lambda *a, **k: _Resp(content=buf.getvalue()))
    assert parse.extract(client.document("20261211000512"))["inst_competition"] == 879.92
    err = "<result><status>014</status><message>파일이 존재하지 않습니다.</message></result>".encode()
    with pytest.raises(dart.DartMissing):
        dart.DartClient("k" * 40, get=lambda *a, **k: _Resp(content=err)).document("1")


# ---------- 수집·판정 고정 ----------

class FakeDart:
    """filings: [(접수번호, 접수일 YYYYMMDD, 회사코드, 회사명, 보고서명)], docs: {접수번호: 본문}"""

    def __init__(self, filings, docs, summaries=None):
        self._filings, self.docs, self.summaries = filings, docs, summaries or {}
        self.document_calls = []

    def filings(self, begin, end):
        return [{"rcept_no": no, "rcept_dt": day, "corp_code": code, "corp_name": name, "report_nm": report,
                 "corp_cls": "E"} for no, day, code, name, report in self._filings
                if begin.strftime("%Y%m%d") <= day <= end.strftime("%Y%m%d")]

    def equity_summary(self, corp_code, begin, end):
        return self.summaries.get(corp_code, {})

    def document(self, rcept_no):
        self.document_calls.append(rcept_no)
        if rcept_no not in self.docs:
            raise dart.DartError("공시 원문이 없습니다.")
        return self.docs[rcept_no]


REG = "증권신고서(지분증권)"
MDS = [("100", "20261117", "C1", "엠디에스코리아", REG),
       ("200", "20261211", "C1", "엠디에스코리아", f"[발행조건확정]{REG}"),
       ("201", "20261211", "C1", "엠디에스코리아", "[기재정정]투자설명서")]
MDS_DOCS = {"100": FIRST_FILING, "200": PRICED_FILING}
SUMMARY = {"C1": {
    "일반사항": [{"rcept_no": "200", "sbd": "2026년 12월 14일 ~ 2026년 12월 15일", "pymd": "2026년 12월 17일"}],
    "인수인정보": [{"rcept_no": "200", "actsen": "인수", "actnmn": "한국투자증권㈜"},
               {"rcept_no": "200", "actsen": "대표", "actnmn": "미래에셋증권㈜"}],
}}


def test_refresh_holds_before_pricing_then_subscribes_once_priced():
    early = FakeDart(MDS[:1], MDS_DOCS, SUMMARY)
    ipo = service.refresh(early, today=date(2026, 12, 1))["ipos"]["C1"]
    assert ipo["verdict"]["verdict"] == "보류" and ipo["verdict"]["frozen"] is False
    assert ipo["status"] == "청약 예정" and ipo["price"] is None
    assert ipo["min_deposit"] == 20 * 11500 // 2 and ipo["min_deposit_estimated"] is True   # 밴드 상단 기준 '최대'

    ipo = service.refresh(FakeDart(MDS, MDS_DOCS, SUMMARY), today=date(2026, 12, 14))["ipos"]["C1"]
    assert ipo["verdict"]["verdict"] == "청약" and ipo["status"] == "청약 중"
    assert ipo["underwriters"] == ["미래에셋증권㈜", "한국투자증권㈜"]      # 대표주관사가 앞
    assert ipo["refund_date"] == "2026-12-17" and ipo["min_deposit"] == 115000 and ipo["min_deposit_estimated"] is False
    assert ipo["dart_url"].endswith("rcpNo=200") and ipo["first_seen"] == "2026-12-01"


def test_closed_ipo_verdict_is_frozen_against_later_filings_and_rule_changes():
    service.refresh(FakeDart(MDS, MDS_DOCS, SUMMARY), today=date(2026, 12, 15))
    # 마감 뒤: 경쟁률이 낮게 고쳐진 정정신고서가 나오고, 사용자가 기준도 올렸다
    later = PRICED_FILING.replace("879.92", "10.00")
    with open(store.rules_path(), "w", encoding="utf-8") as f:
        f.write('{"min_inst_competition": 5000}')
    filings = MDS + [("300", "20261220", "C1", "엠디에스코리아", f"[기재정정]{REG}")]
    ipo = service.refresh(FakeDart(filings, {**MDS_DOCS, "300": later}, SUMMARY), today=date(2026, 12, 21))["ipos"]["C1"]
    assert ipo["verdict"]["verdict"] == "청약" and ipo["verdict"]["frozen"] is True
    assert ipo["inst_competition"] == 879.92 and ipo["status"] == "청약 마감"
    again = service.refresh(FakeDart(filings, {**MDS_DOCS, "300": later}, SUMMARY), today=date(2026, 12, 28))["ipos"]["C1"]
    assert again["verdict"] == ipo["verdict"] and again["inst_competition"] == 879.92


def test_first_seen_after_close_is_judged_only_from_filings_known_by_then():
    later = PRICED_FILING.replace("879.92", "10.00")
    filings = MDS + [("300", "20261220", "C1", "엠디에스코리아", f"[기재정정]{REG}")]
    fake = FakeDart(filings, {**MDS_DOCS, "300": later}, SUMMARY)
    ipo = service.refresh(fake, today=date(2026, 12, 29))["ipos"]["C1"]
    assert ipo["verdict"]["verdict"] == "청약" and ipo["verdict"]["backfilled"] is True and ipo["verdict"]["frozen"] is True
    assert ipo["inst_competition"] == 879.92 and ipo["rcept_no"] == "200"


def test_closed_ipo_without_any_filing_from_before_the_close_gets_no_verdict():
    filings = [("300", "20261220", "C1", "엠디에스코리아", f"[기재정정]{REG}")]
    ipo = service.refresh(FakeDart(filings, {"300": PRICED_FILING}, SUMMARY), today=date(2026, 12, 29))["ipos"]["C1"]
    assert ipo["verdict"]["verdict"] == "판정 없음" and ipo["verdict"]["frozen"] is True


def test_refresh_drops_rights_offerings_and_marks_withdrawals():
    filings = [("400", "20261210", "C2", "한솔아이원스", f"[발행조건확정]{REG}"),
               ("500", "20261120", "C3", "아델", REG), ("501", "20261125", "C3", "아델", "철회신고서")]
    docs = {"400": filing_doc(COVER, ipo=False), "500": FIRST_FILING}
    state = service.refresh(FakeDart(filings, docs), today=date(2026, 12, 1))
    assert set(state["ipos"]) == {"C3"}
    assert state["ipos"]["C3"]["status"] == "철회" and state["ipos"]["C3"]["verdict"]["reasons"] == ["공모 철회"]


def test_schedule_falls_back_to_the_filing_when_summary_is_missing():
    ipo = service.refresh(FakeDart(MDS[:1], MDS_DOCS), today=date(2026, 12, 1))["ipos"]["C1"]
    assert (ipo["sub_start"], ipo["sub_end"], ipo["refund_date"]) == ("2026-12-14", "2026-12-15", "2026-12-17")
    assert ipo["underwriters"] == []
    lead = "<p>대표주관회사인 미래에셋증권㈜와 발행회사가 협의</p><p>대표주관회사인 미래에셋증권㈜의 본ㆍ지점</p><p>대표주관회사는 삼성증권㈜</p>"
    store.save_doc("100", parse.extract(FIRST_FILING + lead))          # 받아 둔 신고서를 바꿔 끼운다
    ipo = service.refresh(FakeDart(MDS[:1], MDS_DOCS), today=date(2026, 12, 1))["ipos"]["C1"]
    assert ipo["underwriters"] == ["미래에셋증권"]


def test_each_filing_is_downloaded_once_and_one_failure_does_not_stop_the_rest():
    filings = MDS + [("600", "20261210", "C4", "바이다", REG)]
    fake = FakeDart(filings, MDS_DOCS, SUMMARY)            # 600 원문 없음 → 그 회사만 실패
    state = service.refresh(fake, today=date(2026, 12, 14))
    assert set(state["ipos"]) == {"C1"} and "바이다" in state["errors"][0]
    first = list(fake.document_calls)
    service.refresh(fake, today=date(2026, 12, 14))
    assert fake.document_calls.count("200") == 1 and len(fake.document_calls) == len(first) + 1   # 실패한 600 만 다시


def test_key_problem_stops_the_refresh_instead_of_hiding_it():
    class Broken(FakeDart):
        def document(self, rcept_no):
            raise dart.DartError("등록되지 않은 OpenDART 인증키입니다. 키를 다시 확인해 주세요.")

    with pytest.raises(dart.DartError):
        service.refresh(Broken(MDS, {}), today=date(2026, 12, 14))


def test_listing_puts_upcoming_first_and_rolls_status_forward():
    filings = MDS + [("600", "20261210", "C4", "바이다", REG)]
    later_cover = COVER.replace("2026년 12월 14일 ~ 2026년 12월 15일", "2027년 02월 02일 ~ 2027년 02월 03일")
    docs = {**MDS_DOCS, "600": filing_doc(later_cover, BAND, FLOAT)}
    state = service.refresh(FakeDart(filings, docs, SUMMARY), today=date(2026, 12, 14))
    assert [i["name"] for i in service.listing(state, date(2026, 12, 14))] == ["엠디에스코리아", "바이다"]
    rows = service.listing(state, date(2026, 12, 20))
    assert [i["name"] for i in rows] == ["바이다", "엠디에스코리아"] and rows[1]["status"] == "청약 마감"


def test_staleness():
    now = datetime(2026, 12, 29, tzinfo=timezone.utc)
    assert service.is_stale({}) and service.is_stale({"updated_at": "엉뚱한 값"})
    assert not service.is_stale({"updated_at": (now - timedelta(hours=1)).isoformat()}, now)
    assert service.is_stale({"updated_at": (now - timedelta(hours=7)).isoformat()}, now)


# ---------- 기록 손익 ----------

def test_record_net_subtracts_fees_and_leaves_unsold_open():
    sold = {"offer_price": 11500, "shares": 3, "sell_price": 22000, "fees": 2500}
    assert service.record_net(sold) == (22000 - 11500) * 3 - 2500
    assert service.record_net({"offer_price": 11500, "shares": 3, "sell_price": None, "fees": 2000}) is None
    assert service.record_net({"offer_price": 11500, "shares": 0, "fees": 2000}) == -2000     # 미배정: 청약 수수료만
    assert service.record_net({"offer_price": 8000, "shares": 2, "sell_price": 6000, "fees": 0}) == -4000


def test_records_view_totals_only_settled_rows():
    store.upsert_record("kim", {"name": "가", "offer_price": 11500, "shares": 3, "sell_price": 22000, "fees": 2500, "sold_on": "2026-12-22"})
    store.upsert_record("kim", {"name": "나", "offer_price": 8000, "shares": 2, "sell_price": 6000, "fees": 2000, "sold_on": "2026-12-23"})
    store.upsert_record("kim", {"name": "다", "offer_price": 9000, "shares": 0, "fees": 2000})
    store.upsert_record("kim", {"name": "라", "offer_price": 9000, "shares": 1, "fees": 2000})
    view = service.records_view("kim")
    assert view["summary"] == {"count": 4, "settled": 3, "pending": 1, "wins": 1,
                               "net_total": 29000 - 6000 - 2000, "fees_total": 8500,
                               "invested_total": 34500 + 16000, "return_pct": 41.6}
    assert view["records"][0]["name"] == "나"          # 최근 매도가 위


# ---------- 알림·자동 갱신 ----------

def test_notify_only_for_subscribe_verdicts_open_today(monkeypatch):
    from alpha_server import notify

    sent = []
    monkeypatch.setattr(notify, "send", lambda user, title, body, **kw: sent.append((title, body, kw["key"])) or {"sent": True})
    state = service.refresh(FakeDart(MDS, MDS_DOCS, SUMMARY), today=date(2026, 12, 14))
    assert service.notify_due("kim", state, date(2026, 12, 13)) == []
    assert service.notify_due("kim", state, date(2026, 12, 14)) == ["엠디에스코리아"]
    title, body, key = sent[0]
    assert "엠디에스코리아" in title and "미래에셋증권" in body and "115,000원" in body and key == "ipo:C1:2026-12-14"
    state["ipos"]["C1"]["verdict"]["verdict"] = "건너뛰기"
    assert service.notify_due("kim", state, date(2026, 12, 14)) == []


def test_background_tick_does_nothing_without_a_registered_key(monkeypatch):
    from alpha_server import credentials

    monkeypatch.setattr(credentials, "users_with", lambda broker: [])
    monkeypatch.setattr(service, "refresh", lambda *a, **k: pytest.fail("키가 없는데 갱신을 시도했다"))
    service.background_tick()


def test_background_tick_refreshes_when_stale_and_never_raises(monkeypatch):
    from alpha_server import credentials

    monkeypatch.setattr(credentials, "users_with", lambda broker: ["kim"])
    monkeypatch.setattr(service, "dart_key", lambda user: "k" * 40)
    refreshed, notified = [], []
    monkeypatch.setattr(service, "refresh", lambda client, today=None: refreshed.append(today) or store.load_state())
    monkeypatch.setattr(service, "notify_due", lambda user, state, today: notified.append(user))
    service.background_tick(datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc))      # 월요일 10:00 KST
    assert refreshed == [date(2026, 12, 14)] and notified == ["kim"]
    service.background_tick(datetime(2026, 12, 13, 1, 0, tzinfo=timezone.utc))      # 일요일 — 알리지 않는다
    assert notified == ["kim"]

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(service, "refresh", boom)
    service.background_tick(datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc))      # 예외가 서버 루프를 죽이지 않는다


# ---------- API ----------

@pytest.fixture
def api(monkeypatch):
    from cryptography.fernet import Fernet
    from fastapi.testclient import TestClient
    from importlib import reload

    monkeypatch.setenv("ALPHA_JWT_SECRET", "test-secret-do-not-use-in-prod")
    monkeypatch.setenv("ALPHA_VAULT_KEY", Fernet.generate_key().decode())
    from alpha_server import audit_log, auth, credentials, rate_limit
    reload(audit_log)
    reload(auth)
    reload(credentials)
    rate_limit._buckets.clear()
    from alpha_server.main import app

    client = TestClient(app)
    client.post("/auth/bootstrap", json={"username": "kim", "password": "StrongPass1!"})
    token = client.post("/auth/login", data={"username": "kim", "password": "StrongPass1!"}).json()["access_token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def test_api_requires_login(api):
    from fastapi.testclient import TestClient

    anonymous = TestClient(api.app)
    for method, path in (("get", "/ipo"), ("post", "/ipo/refresh"), ("get", "/ipo/records"),
                         ("post", "/ipo/records"), ("delete", "/ipo/records/x")):
        assert getattr(anonymous, method)(path).status_code == 401, path


def test_api_without_key_explains_and_with_key_refreshes(api, monkeypatch):
    body = api.get("/ipo").json()
    assert body["has_key"] is False and body["ipos"] == [] and body["stale"] is True
    assert body["rules"] == rules.DEFAULT_RULES and body["rules_path"].endswith("rules.json")
    assert api.post("/ipo/refresh").status_code == 400

    assert "error" not in api.post("/credentials", json={"broker": "dart", "fields": {"api_key": "k" * 40}}).json()
    assert api.get("/ipo").json()["has_key"] is True
    fake = FakeDart(MDS, MDS_DOCS, SUMMARY)
    monkeypatch.setattr(dart, "DartClient", lambda key: fake)
    monkeypatch.setattr(service, "today_kst", lambda: date(2026, 12, 14))
    body = api.post("/ipo/refresh").json()
    assert [i["name"] for i in body["ipos"]] == ["엠디에스코리아"] and body["stale"] is False
    assert body["ipos"][0]["verdict"]["verdict"] == "청약"
    assert "k" * 40 not in api.get("/credentials").text            # 키 원문은 응답에 나오지 않는다


def test_api_env_key_also_counts(api, monkeypatch):
    monkeypatch.setenv("DART_API_KEY", "e" * 40)
    assert api.get("/ipo").json()["has_key"] is True


def test_api_refresh_reports_dart_errors(api, monkeypatch):
    monkeypatch.setenv("DART_API_KEY", "e" * 40)

    def broken(client, today=None):
        raise dart.DartError("등록되지 않은 OpenDART 인증키입니다. 키를 다시 확인해 주세요.")

    monkeypatch.setattr(service, "refresh", broken)
    r = api.post("/ipo/refresh")
    assert r.status_code == 502 and "인증키" in r.text


def test_api_records_roundtrip_and_validation(api):
    r = api.post("/ipo/records", json={"name": "엠디에스코리아", "offer_price": 11500, "shares": 3,
                                       "sell_price": 22000, "fees": 2500, "sold_on": "2026-12-22"})
    assert r.status_code == 200 and r.json()["summary"]["net_total"] == 29000
    rec = r.json()["records"][0]
    r = api.post("/ipo/records", json={**rec, "sell_price": 20000})        # 같은 id → 수정
    assert r.json()["summary"] == {"count": 1, "settled": 1, "pending": 0, "wins": 1, "net_total": 23000, "fees_total": 2500,
                                   "invested_total": 34500, "return_pct": 66.7}
    for bad in ({"name": "", "offer_price": 1, "shares": 1}, {"name": "가", "offer_price": 0, "shares": 1},
                {"name": "가", "offer_price": 1, "shares": -1}, {"name": "가", "offer_price": 1, "shares": 1, "sold_on": "내일"}):
        assert api.post("/ipo/records", json=bad).status_code == 422, bad
    assert api.delete(f"/ipo/records/{rec['id']}").json()["summary"]["count"] == 0
    assert api.delete(f"/ipo/records/{rec['id']}").status_code == 404


# ---------- 화면 ----------

@pytest.fixture
def tab(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])  # noqa: F841 — 위젯 생성에 필요
    from alpha import core, ipo_widgets

    monkeypatch.setattr(core, "_handle_request", lambda *a, **k: {"error": "서버에 연결할 수 없습니다"})
    t = ipo_widgets.IpoTab()
    yield t
    for worker in list(t._workers):
        worker.wait(3000)
    t.deleteLater()


def _ipo(**over):
    base = {"corp_code": "C1", "name": "엠디에스코리아", "status": "청약 중", "sub_start": "2026-12-14", "sub_end": "2026-12-15",
            "refund_date": "2026-12-17", "price": 11500, "band_low": 9500, "band_high": 11500, "underwriters": ["미래에셋증권㈜"],
            "min_units": 20, "min_deposit": 115000, "min_deposit_estimated": False, "inst_competition": 879.92,
            "lockup_pct": 1.07, "float_pct": 31.73, "dart_url": "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=200",
            "verdict": {"verdict": "청약", "reasons": ["기관 경쟁률 880:1 (기준 500:1 이상)"], "frozen": False}}
    return {**base, **over}


def test_schedule_row_text():
    from alpha import ipo_widgets as w

    row = w.schedule_row(_ipo())
    assert row[:6] == ["청약", "엠디에스코리아", "청약 중", "12/14(월)~12/15(화)", "12/17(목)", "11,500원"]
    assert row[6:11] == ["미래에셋증권㈜", "115,000원 (20주)", "880:1", "1.1%", "31.7%"]
    early = w.schedule_row(_ipo(price=None, min_deposit=115000, min_deposit_estimated=True, inst_competition=None,
                                lockup_pct=None, verdict={"verdict": "보류", "reasons": ["공모가 확정 전"]}))
    assert early[5] == "미확정 (9,500~11,500)" and early[7].startswith("최대 ") and early[8] == "-" and early[9] == "-"
    unknown = w.schedule_row(_ipo(sub_start=None, sub_end=None, min_deposit=None, underwriters=[]))
    assert unknown[3] == "미정" and unknown[6] == "-" and unknown[7] == "증권사 공지 확인"
    assert "청약 마감 당시 정보 기준" in w.schedule_row(_ipo(verdict={"verdict": "청약", "reasons": ["a"], "frozen": True}))[-1]


def test_rules_and_summary_text():
    from alpha import ipo_widgets as w

    text = w.rules_text(rules.DEFAULT_RULES, "/x/rules.json")
    assert "500:1" in text and "40%" in text and "스팩 제외" in text and "/x/rules.json" in text
    assert "아직 기록이 없습니다" in w.summary_text({})
    s = w.summary_text({"count": 3, "settled": 2, "pending": 1, "wins": 1, "net_total": -3500, "fees_total": 6000})
    assert "-3,500원" in s and "2건 중 이익 1건" in s and "보유 중 1건" in s


def test_tab_shows_key_guide_then_schedule_and_hides_past_by_default(tab):
    tab._on_list({"ipos": [], "has_key": False, "stale": True, "rules": rules.DEFAULT_RULES, "rules_path": "/x"})
    assert not tab.guide.isHidden() and "인증키" in tab.status.text() and tab._refreshing is False

    ipos = [_ipo(), _ipo(corp_code="C2", name="제논", status="청약 마감", verdict={"verdict": "건너뛰기", "reasons": ["x"], "frozen": True})]
    tab._on_list({"ipos": ipos, "has_key": True, "stale": False, "rules": rules.DEFAULT_RULES, "rules_path": "/x",
                  "updated_at": "2026-12-14T01:00:00+00:00"})
    assert tab.guide.isHidden() and tab.table.rowCount() == 1 and tab.table.item(0, 1).text() == "엠디에스코리아"
    assert "다가오는 청약 1건" in tab.status.text() and "'청약' 판정 1건" in tab.status.text()
    tab.show_past.setChecked(True)
    assert tab.table.rowCount() == 2 and tab.table.item(1, 0).text() == "건너뛰기"


def test_tab_refreshes_by_itself_when_the_list_is_stale(tab, monkeypatch):
    from alpha import core

    called = []
    monkeypatch.setattr(core, "ipo_refresh", lambda: called.append(1) or {"error": "x"})
    tab._on_list({"ipos": [], "has_key": True, "stale": True, "rules": {}, "rules_path": ""})
    assert tab._refreshing is True
    tab.refresh()                                   # 받는 중에는 겹쳐 받지 않는다
    for worker in list(tab._workers):
        worker.wait(3000)
    assert called == [1]
    tab._on_refreshed({"error": {"error": {"detail": "OpenDART 하루 요청 한도"}}})
    assert tab._refreshing is False and "하루 요청 한도" in tab.status.text()


def test_record_form_validation_and_prefill(tab):
    tab._on_list({"ipos": [_ipo()], "has_key": True, "stale": False, "rules": {}, "rules_path": ""})
    tab.table.selectRow(0)
    tab._prefill_from_schedule()
    assert tab.f_name.text() == "엠디에스코리아" and tab.f_price.text() == "11,500"
    with pytest.raises(ValueError, match="배정 주수"):
        tab.form_record()
    tab.f_shares.setText("3")
    tab.f_sell.setText("22,000원")
    tab.f_fees.setText("2,500")
    rec = tab.form_record()
    assert rec["offer_price"] == 11500 and rec["shares"] == 3 and rec["sell_price"] == 22000 and rec["fees"] == 2500
    assert rec["corp_code"] == "C1" and rec["id"] is None and rec["sold_on"] == date.today().isoformat()
    tab.f_sold.setText("12월 22일")
    with pytest.raises(ValueError, match="매도일"):
        tab.form_record()
    tab.f_sold.setText("")
    tab.f_sell.setText("비쌈")
    with pytest.raises(ValueError, match="숫자"):
        tab.form_record()
    tab.f_sell.setText("")
    assert tab.form_record()["sell_price"] is None and tab.form_record()["sold_on"] is None     # 보유 중


def test_records_table_and_editing_a_row(tab):
    records = [{"id": "a1", "name": "엠디에스코리아", "offer_price": 11500, "shares": 3, "sell_price": 22000,
                "fees": 2500, "sold_on": "2026-12-22", "net": 29000, "memo": ""},
               {"id": "b2", "name": "제논", "offer_price": 8000, "shares": 1, "sell_price": None, "fees": 2000, "net": None}]
    tab._on_records({"records": records, "summary": {"count": 2, "settled": 1, "pending": 1, "wins": 1,
                                                    "net_total": 29000, "fees_total": 4500}})
    assert tab.records.rowCount() == 2 and tab.records.item(0, 6).text() == "+29,000원"
    assert tab.records.item(1, 4).text() == "보유 중" and tab.records.item(1, 6).text() == "미정"
    assert "+29,000원" in tab.summary.text()
    tab.records.selectRow(1)
    assert tab._editing_id == "b2" and tab.f_name.text() == "제논" and tab.f_sell.text() == ""
    tab._clear_form()
    assert tab._editing_id is None and tab.f_name.text() == ""


# ── 실데이터에서 드러난 경우: 원문 없는 공시, 확정 신고서에 빠진 값 ──────────────

def test_float_pct_from_sentence_with_share_count():
    from alpha_server.ipo import parse
    text = "상장예정주식수 12,048,564주 중 상장일 유통가능 물량은 4,218,360주(상장일 기준 35.01%), 상장 후 1개월 뒤 추가 유통가능 물량은 880,484주(상장일 기준 7.31%)"
    assert parse._float_pct([], text) == 35.01


def test_merged_fills_gaps_from_earlier_filing_and_skips_missing_document(monkeypatch):
    from alpha_server.ipo import service
    from alpha_server.ipo.dart import DartMissing

    docs = {
        "1": {"is_ipo": True, "is_spac": False, "float_pct": 30.83, "band_high": 5700, "confirmed_price": None},
        "2": {"is_ipo": True, "is_spac": False, "float_pct": None, "band_high": 5700, "confirmed_price": 5700},
    }

    def details(client, rcept_no):
        if rcept_no not in docs:
            raise DartMissing("공시 원문 파일이 없습니다.")
        return docs[rcept_no]

    monkeypatch.setattr(service, "_details", details)
    merged, last = service._merged(None, [{"rcept_no": "1"}, {"rcept_no": "2"}, {"rcept_no": "3"}])
    assert merged["float_pct"] == 30.83          # 확정 신고서에 없는 값은 앞 신고서에서
    assert merged["confirmed_price"] == 5700     # 뒤 신고서 값이 우선
    assert last == {"rcept_no": "2"}             # 원문 없는 3번은 건너뜀

    merged, last = service._merged(None, [{"rcept_no": "9"}])
    assert merged == {} and last is None


def test_dart_client_raises_missing_for_status_014():
    import pytest
    from alpha_server.ipo.dart import DartClient, DartMissing

    class R:
        content = b'<?xml version="1.0"?><result><status>014</status><message>x</message></result>'
        headers = {"Content-Type": "application/xml"}
        text = content.decode()
        def raise_for_status(self): pass
        def json(self): raise ValueError

    with pytest.raises(DartMissing):
        DartClient("k", get=lambda *a, **k: R()).document("20261215000440")


# ---------- 필요 금액 · 수익률 · 매매 흐름 ----------

def test_record_detail_shows_deposit_refund_return_and_story():
    rec = {"name": "가", "offer_price": 13000, "applied_shares": 20, "deposit_rate_pct": 50, "shares": 2,
           "sell_price": 27000, "fees": 2000, "subscribed_on": "2027-01-13", "sold_on": "2027-01-20"}
    d = service.record_detail(rec)
    assert d["deposit"] == 130000 and d["invested"] == 26000 and d["refund"] == 104000
    assert d["net"] == 26000 and d["return_pct"] == 100.0
    assert d["story"] == ("1/13 20주 청약 (증거금 130,000원) → 2주 배정 (26,000원) · 104,000원 환불"
                          " → 1/20 27,000원에 매도 → +26,000원 (+100.0%)")


def test_record_detail_unallocated_holding_and_old_records():
    none = service.record_detail({"offer_price": 9000, "applied_shares": 10, "shares": 0, "fees": 2000})
    assert none["deposit"] == 45000 and none["return_pct"] is None
    assert none["story"] == "10주 청약 (증거금 45,000원) → 배정 없음 · 전액 환불 → 수수료 2,000원 손실"
    holding = service.record_detail({"offer_price": 9000, "applied_shares": 10, "shares": 1, "fees": 0})
    assert holding["net"] is None and holding["story"].endswith("보유 중")
    old = service.record_detail({"offer_price": 11500, "shares": 3, "sell_price": 22000, "fees": 2500})   # 청약 주수 없는 옛 기록
    assert old["deposit"] is None and old["refund"] is None and old["return_pct"] == 84.1


def test_api_record_accepts_applied_shares_and_returns_breakdown(api):
    r = api.post("/ipo/records", json={"name": "가", "offer_price": 13000, "applied_shares": 20, "shares": 2,
                                       "sell_price": 27000, "fees": 2000})
    assert r.status_code == 200
    row = r.json()["records"][0]
    assert row["deposit"] == 130000 and row["return_pct"] == 100.0 and "환불" in row["story"]
    assert api.post("/ipo/records", json={"name": "가", "offer_price": 13000, "applied_shares": 0, "shares": 0}).status_code == 422


def test_money_text_updates_as_the_form_fills():
    from alpha import ipo_widgets as w
    assert "필요한 증거금" in w.money_text(None, None, 50, None, None, 0)
    t = w.money_text(13000, 20, 50, None, None, 0)
    assert "필요 증거금 130,000원 (20주 × 13,000원 × 50%)" in t
    t = w.money_text(13000, 20, 50, 2, 27000, 2000)
    assert "환불 104,000원" in t and "순손익 +26,000원 (수익률 +100.0%)" in t
    assert "전액 환불" in w.money_text(13000, 20, 50, 0, None, 2000)


def test_prefill_uses_band_top_and_min_units_and_form_sends_applied(tab):
    tab._on_list({"has_key": True, "stale": False, "rules": {}, "ipos": [
        {"corp_code": "1", "name": "제이앤티지", "status": "청약 예정", "sub_start": "2027-01-13", "sub_end": "2027-01-14",
         "band_low": 21000, "band_high": 26000, "price": None, "min_units": 10, "deposit_rate_pct": 50.0,
         "underwriters": [], "verdict": {"verdict": "보류", "reasons": []}}]}, auto_refresh=False)
    tab.table.selectRow(0)
    tab._prefill_from_schedule()
    assert tab.f_price.text() == "26,000" and tab.f_applied.text() == "10"
    assert "필요 증거금 130,000원" in tab.money.text()
    tab.f_shares.setText("1")
    rec = tab.form_record()
    assert rec["applied_shares"] == 10 and rec["subscribed_on"] == "2027-01-13" and rec["deposit_rate_pct"] == 50.0
    tab.f_shares.setText("11")
    import pytest
    with pytest.raises(ValueError, match="청약 주수보다"):
        tab.form_record()
