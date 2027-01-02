"""🧾 공모주 탭 — 청약 일정·판정을 보여주고 내 청약 결과를 기록한다. 주문 버튼은 없다.

청약과 매도는 사용자가 증권사 앱에서 한다. 이 화면은 '무엇을 청약할지'와 '실제로 얼마 남았는지'만 다룬다.
"""
from __future__ import annotations

from datetime import date, datetime

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from alpha import core
from alpha.widgets_common import _Worker, _make_table, _rows

OPENDART_URL = "https://opendart.fss.or.kr/uss/umt/EgovMberInsertView.do"

KEY_GUIDE = (
    "공모주 일정을 받으려면 금융감독원 OpenDART 인증키가 필요합니다 (무료, 한 번만).\n"
    "1. OpenDART → 인증키 신청 → 이메일 인증 (바로 발급됩니다)\n"
    "2. 받은 40자리 인증키를 [키 등록]에 붙여넣기\n"
    "그 뒤로는 서버가 6시간마다 알아서 새로 받고, 청약 판정이 난 종목은 청약일에 알려줍니다."
)

VERDICT_COLORS = {"청약": "#1b8a3a", "건너뛰기": "#8a8a8a", "보류": "#b7791f", "판정 없음": "#8a8a8a"}
SCHEDULE_HEADERS = ["판정", "종목", "상태", "청약일", "환불일", "공모가", "주관사", "최소 증거금",
                    "기관 경쟁률", "확약", "유통가능", "이유"]
RECORD_HEADERS = ["종목", "공모가", "필요 증거금", "배정", "매도가", "수수료·세금", "순손익", "수익률", "매매 흐름"]


def _error_text(result) -> str:
    err = result.get("error") if isinstance(result, dict) else result
    for _ in range(2):      # 서버 오류는 {"error": {"error": {"detail": ...}}} 로 겹쳐 온다
        if isinstance(err, dict):
            err = err.get("detail") or err.get("error") or err
    return str(err)


def won(value) -> str:
    return f"{value:,.0f}원" if isinstance(value, (int, float)) else "-"


def short_day(iso) -> str:
    try:
        d = date.fromisoformat(str(iso))
    except ValueError:
        return ""
    return f"{d.month}/{d.day}({'월화수목금토일'[d.weekday()]})"


def period_text(ipo: dict) -> str:
    start, end = short_day(ipo.get("sub_start")), short_day(ipo.get("sub_end"))
    if not start:
        return "미정"
    return start if not end or end == start else f"{start}~{end}"


def price_text(ipo: dict) -> str:
    """확정 전에는 희망 밴드를 보여준다."""
    if ipo.get("price"):
        return won(ipo["price"])
    low, high = ipo.get("band_low"), ipo.get("band_high")
    if low and high:
        return f"미확정 ({low:,.0f}~{high:,.0f})"
    return "미확정"


def deposit_text(ipo: dict) -> str:
    deposit = ipo.get("min_deposit")
    if not deposit:
        return "증권사 공지 확인"
    units = f"{ipo['min_units']}주" if ipo.get("min_units") else ""
    return f"{'최대 ' if ipo.get('min_deposit_estimated') else ''}{deposit:,.0f}원 ({units})"


def pct_text(value) -> str:
    return f"{value:.1f}%" if isinstance(value, (int, float)) else "-"


def schedule_row(ipo: dict) -> list[str]:
    verdict = ipo.get("verdict") or {}
    competition = ipo.get("inst_competition")
    name = str(ipo.get("name") or "") + (" (스팩)" if ipo.get("is_spac") and "스팩" not in str(ipo.get("name")) else "")
    return [
        str(verdict.get("verdict") or "-"),
        name,
        str(ipo.get("status") or ""),
        period_text(ipo),
        short_day(ipo.get("refund_date")) or "-",
        price_text(ipo),
        ", ".join(ipo.get("underwriters") or []) or "-",
        deposit_text(ipo),
        f"{competition:,.0f}:1" if isinstance(competition, (int, float)) else "-",
        pct_text(ipo.get("lockup_pct")),
        pct_text(ipo.get("float_pct")),
        " / ".join(verdict.get("reasons") or []) + (" · 청약 마감 당시 정보 기준" if verdict.get("frozen") else ""),
    ]


def rules_text(rules: dict, path: str = "") -> str:
    if not rules:
        return ""
    bits = [f"기관 경쟁률 {rules.get('min_inst_competition', 0):,.0f}:1 이상",
            f"상장일 유통가능 {rules.get('max_float_pct', 0):g}% 이하"]
    if rules.get("skip_below_band_top"):
        bits.append("공모가가 희망 밴드 상단 이상")
    if rules.get("min_lockup_pct"):
        bits.append(f"확약 {rules['min_lockup_pct']:g}% 이상")
    bits.append("스팩 포함" if rules.get("include_spac") else "스팩 제외")
    text = "청약 기준: " + " · ".join(bits) + ". 값이 아직 공시되지 않았으면 '보류'."
    return text + (f"\n기준 바꾸기: {path}" if path else "")


def summary_text(summary: dict) -> str:
    if not summary or not summary.get("count"):
        return "아직 기록이 없습니다. 청약 결과(배정 주수·매도가·수수료)를 적으면 실제로 남은 돈이 여기 쌓입니다."
    bits = [f"누적 순손익 {summary.get('net_total', 0):+,.0f}원",
            f"끝난 청약 {summary.get('settled', 0)}건 중 이익 {summary.get('wins', 0)}건",
            f"수수료·세금 {summary.get('fees_total', 0):,.0f}원"]
    if isinstance(summary.get("return_pct"), (int, float)):
        bits.insert(1, f"수익률 {summary['return_pct']:+.1f}% (주식값 {summary.get('invested_total', 0):,.0f}원 대비)")
    if summary.get("pending"):
        bits.append(f"보유 중 {summary['pending']}건")
    return " · ".join(bits)


def money_text(price, applied, rate, shares, sell, fees) -> str:
    """입력 중인 값으로 필요한 돈과 결과를 바로 보여준다. 값이 모자라면 아는 데까지만."""
    if not price:
        return "공모가와 청약 주수를 적으면 필요한 증거금이 여기 나옵니다."
    bits = []
    deposit = None
    if applied:
        deposit = price * applied * (rate or 50) / 100
        bits.append(f"필요 증거금 {deposit:,.0f}원 ({applied:,.0f}주 × {price:,.0f}원 × {rate or 50:g}%)")
    else:
        bits.append("청약 주수를 적으면 필요한 증거금이 나옵니다")
    if shares is None:
        return " · ".join(bits)
    invested = price * shares
    if shares <= 0:
        bits.append("배정 없음" + (" — 증거금 전액 환불" if deposit else ""))
        bits.append(f"수수료 {fees:,.0f}원 손실" if fees else "손익 없음")
        return " · ".join(bits)
    got = f"배정 {shares:,.0f}주 = {invested:,.0f}원"
    if deposit is not None and deposit > invested:
        got += f", 환불 {deposit - invested:,.0f}원"
    bits.append(got)
    if sell:
        net = (sell - price) * shares - (fees or 0)
        bits.append(f"순손익 {net:+,.0f}원 (수익률 {net / invested * 100:+.1f}%)")
    else:
        bits.append("매도가를 적으면 순손익·수익률이 나옵니다")
    return " · ".join(bits)


def _number(text: str):
    """'11,500' → 11500.0. 빈 칸은 None. 숫자가 아니면 ValueError."""
    cleaned = text.replace(",", "").replace("원", "").replace("주", "").strip()
    return float(cleaned) if cleaned else None


class IpoTab(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._workers: list[_Worker] = []
        self._loaded_once = False
        self._refreshing = False
        self._ipos: list[dict] = []
        self._shown: list[dict] = []
        self._records: list[dict] = []
        self._editing_id = None
        self._editing_corp = None
        self._editing_rate = 50.0
        self._editing_subscribed = None
        self._build()

    # --- 화면 ---

    def _build(self):
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.refresh_btn = QPushButton("새로 받기")
        self.refresh_btn.clicked.connect(self.refresh)
        top.addWidget(self.refresh_btn)
        self.keys_btn = QPushButton("키 등록")
        self.keys_btn.clicked.connect(self._open_keys)
        top.addWidget(self.keys_btn)
        self.show_past = QCheckBox("지난 공모 보기")
        self.show_past.stateChanged.connect(lambda _s: self._render_schedule())
        top.addWidget(self.show_past)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        top.addWidget(self.status, 1)
        layout.addLayout(top)

        self.guide = QGroupBox("OpenDART 연결하기")
        g = QVBoxLayout(self.guide)
        g.addWidget(QLabel(KEY_GUIDE))
        row = QHBoxLayout()
        open_btn = QPushButton("OpenDART 인증키 신청 페이지 열기")
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(OPENDART_URL)))
        row.addWidget(open_btn)
        reg = QPushButton("키 등록")
        reg.clicked.connect(self._open_keys)
        row.addWidget(reg)
        row.addStretch(1)
        g.addLayout(row)
        self.guide.hide()
        layout.addWidget(self.guide)

        self.table = _make_table(SCHEDULE_HEADERS)
        self.table.setSelectionBehavior(self.table.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(self.table.SelectionMode.SingleSelection)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._open_filing())
        layout.addWidget(self.table, 3)

        actions = QHBoxLayout()
        self.filing_btn = QPushButton("신고서 열기")
        self.filing_btn.clicked.connect(self._open_filing)
        actions.addWidget(self.filing_btn)
        self.to_record_btn = QPushButton("이 종목 청약 결과 적기")
        self.to_record_btn.clicked.connect(self._prefill_from_schedule)
        actions.addWidget(self.to_record_btn)
        actions.addStretch(1)
        layout.addLayout(actions)

        self.rules_label = QLabel("")
        self.rules_label.setWordWrap(True)
        self.rules_label.setStyleSheet("color: gray;")
        self.rules_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.rules_label)

        box = QGroupBox("내 청약 기록 — 실제로 남은 돈")
        b = QVBoxLayout(box)
        self.summary = QLabel(summary_text({}))
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("font-weight: bold;")
        b.addWidget(self.summary)
        self.records = _make_table(RECORD_HEADERS)
        self.records.setSelectionBehavior(self.records.SelectionBehavior.SelectRows)
        self.records.setSelectionMode(self.records.SelectionMode.SingleSelection)
        self.records.itemSelectionChanged.connect(self._load_selected_record)
        b.addWidget(self.records)

        form = QHBoxLayout()
        self.f_name = self._field(form, "종목", "", 150)
        self.f_price = self._field(form, "공모가 (원)", "", 90)
        self.f_applied = self._field(form, "청약 주수", "신청한 주수", 80)
        self.f_shares = self._field(form, "배정 주수", "못 받았으면 0", 90)
        self.f_sell = self._field(form, "매도가 (원)", "보유 중이면 비움", 120)
        self.f_fees = self._field(form, "수수료·세금 합계 (원)", "청약 수수료 포함", 120)
        self.f_sold = self._field(form, "매도일", "2027-01-15", 100)
        self.f_memo = self._field(form, "메모", "", 120)
        b.addLayout(form)
        self.money = QLabel(money_text(None, None, 50, None, None, 0))
        self.money.setWordWrap(True)
        self.money.setStyleSheet("font-weight: bold;")
        b.addWidget(self.money)
        for edit in (self.f_price, self.f_applied, self.f_shares, self.f_sell, self.f_fees):
            edit.textChanged.connect(lambda _t: self._update_money())
        buttons = QHBoxLayout()
        self.save_btn = QPushButton("기록 저장")
        self.save_btn.clicked.connect(self._save_record)
        buttons.addWidget(self.save_btn)
        self.new_btn = QPushButton("새 기록")
        self.new_btn.clicked.connect(self._clear_form)
        buttons.addWidget(self.new_btn)
        self.delete_btn = QPushButton("선택한 기록 삭제")
        self.delete_btn.clicked.connect(self._delete_record)
        buttons.addWidget(self.delete_btn)
        self.record_status = QLabel("배정 0주면 청약 수수료만 손실로 잡힙니다.")
        self.record_status.setWordWrap(True)
        self.record_status.setStyleSheet("color: gray;")
        buttons.addWidget(self.record_status, 1)
        b.addLayout(buttons)
        layout.addWidget(box, 2)

    @staticmethod
    def _field(row: QHBoxLayout, caption: str, placeholder: str, width: int) -> QLineEdit:
        """이름표 + 입력란. 값을 적으면 안내 글자가 사라지므로 칸 이름은 위에 따로 둔다."""
        column = QVBoxLayout()
        label = QLabel(caption)
        label.setStyleSheet("color: gray; font-size: 11px;")
        column.addWidget(label)
        edit = QLineEdit()
        edit.setPlaceholderText(placeholder)
        edit.setMinimumWidth(width)
        column.addWidget(edit)
        row.addLayout(column)
        return edit

    # --- 동작 ---

    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded_once:
            self._loaded_once = True
            self.load()

    def _run(self, fn, callback, *args):
        worker = _Worker(fn, *args)
        self._workers.append(worker)
        worker.done.connect(callback)
        worker.finished.connect(lambda w=worker: self._workers.remove(w) if w in self._workers else None)
        worker.start()

    def load(self):
        """서버가 가진 목록과 기록을 바로 보여준다. 오래됐으면 이어서 새로 받는다."""
        self.status.setText("불러오는 중…")
        self._run(core.ipo_list, self._on_list)
        self._run(core.ipo_records, self._on_records)

    def refresh(self):
        if self._refreshing:
            return
        self._refreshing = True
        self.refresh_btn.setEnabled(False)
        self.status.setText("OpenDART 에서 받는 중… 처음엔 1~3분 걸릴 수 있습니다.")
        self._run(core.ipo_refresh, self._on_refreshed)

    def _on_refreshed(self, data):
        self._refreshing = False
        self.refresh_btn.setEnabled(True)
        if not isinstance(data, dict) or "error" in data:
            self.status.setText(f"⚠️ 새로 받지 못했습니다: {_error_text(data)}")
            return
        self._on_list(data, auto_refresh=False)

    def _on_list(self, data, auto_refresh: bool = True):
        if not isinstance(data, dict) or "error" in data:
            self.status.setText(f"불러오지 못했습니다: {_error_text(data)}")
            return
        self._ipos = _rows(data.get("ipos"))
        self.rules_label.setText(rules_text(data.get("rules") or {}, str(data.get("rules_path") or "")))
        self.guide.setVisible(not data.get("has_key"))
        self._render_schedule()
        if not data.get("has_key"):
            self.status.setText("OpenDART 인증키가 아직 없습니다.")
            return
        if auto_refresh and data.get("stale"):
            self.refresh()      # 사용자가 버튼을 누르지 않아도 최신으로
            return
        self.status.setText(self._status_line(data))

    def _status_line(self, data: dict) -> str:
        upcoming = [i for i in self._ipos if i.get("status") in ("청약 예정", "청약 중")]
        go = [i for i in upcoming if (i.get("verdict") or {}).get("verdict") == "청약"]
        when = ""
        try:
            when = datetime.fromisoformat(str(data.get("updated_at"))).astimezone().strftime(" · %m/%d %H:%M 기준")
        except ValueError:
            pass
        line = f"✅ 다가오는 청약 {len(upcoming)}건 · 그중 '청약' 판정 {len(go)}건{when}"
        if data.get("errors"):
            line += f" · 일부 실패 {len(data['errors'])}건 ({data['errors'][0]})"
        return line

    def _render_schedule(self):
        past = self.show_past.isChecked()
        self._shown = [i for i in self._ipos if past or i.get("status") in ("청약 예정", "청약 중", "일정 미정")]
        self.table.setRowCount(len(self._shown))
        for r, ipo in enumerate(self._shown):
            cells = schedule_row(ipo)
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c == 0:
                    item.setForeground(QBrush(QColor(VERDICT_COLORS.get(text, "#000000"))))
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                if c == len(cells) - 1:
                    item.setToolTip(text)
                self.table.setItem(r, c, item)
        if not self._shown and self._ipos:
            self.status.setText("다가오는 청약이 없습니다. [지난 공모 보기]로 지난 판정을 볼 수 있습니다.")

    def _selected_ipo(self):
        row = self.table.currentRow()
        return self._shown[row] if 0 <= row < len(self._shown) else None

    def _open_filing(self):
        ipo = self._selected_ipo()
        if ipo and ipo.get("dart_url"):
            QDesktopServices.openUrl(QUrl(ipo["dart_url"]))

    def _open_keys(self):
        from alpha.dialogs import ApiKeyDialog

        ApiKeyDialog(self, broker="dart").exec()
        self.load()

    # --- 기록 ---

    def _update_money(self):
        def num(edit):
            try:
                return _number(edit.text())
            except ValueError:
                return None
        self.money.setText(money_text(num(self.f_price), num(self.f_applied), self._editing_rate,
                                      num(self.f_shares), num(self.f_sell), num(self.f_fees) or 0))

    def _prefill_from_schedule(self):
        ipo = self._selected_ipo()
        if not ipo:
            self.record_status.setText("위 표에서 종목을 먼저 고르세요.")
            return
        self._clear_form()
        self._editing_corp = ipo.get("corp_code")
        self.f_name.setText(str(ipo.get("name") or ""))
        self._editing_rate = float(ipo.get("deposit_rate_pct") or 50)
        self._editing_subscribed = ipo.get("sub_start")
        # 공모가 확정 전이면 희망 밴드 상단으로 — 증거금은 그 이상 필요하지 않다
        price = ipo.get("price") or ipo.get("band_high")
        if price:
            self.f_price.setText(f"{price:,.0f}")
        if ipo.get("min_units"):
            self.f_applied.setText(str(ipo["min_units"]))
        if not ipo.get("price") and price:
            self.record_status.setText("공모가 확정 전이라 희망 밴드 상단을 넣었습니다. 확정되면 고쳐 주세요.")
        self.f_shares.setFocus()

    def _clear_form(self):
        self._editing_id = None
        self._editing_corp = None
        self._editing_rate = 50.0
        self._editing_subscribed = None
        self.records.clearSelection()
        for edit in (self.f_name, self.f_price, self.f_applied, self.f_shares, self.f_sell, self.f_fees, self.f_sold, self.f_memo):
            edit.clear()

    def _load_selected_record(self):
        row = self.records.currentRow()
        if not self.records.selectedItems() or not 0 <= row < len(self._records):
            return
        rec = self._records[row]
        self._editing_id = rec.get("id")
        self._editing_corp = rec.get("corp_code")
        self._editing_rate = float(rec.get("deposit_rate_pct") or 50)
        self._editing_subscribed = rec.get("subscribed_on")
        self.f_applied.setText(str(rec["applied_shares"]) if rec.get("applied_shares") else "")
        self.f_name.setText(str(rec.get("name") or ""))
        self.f_price.setText(f"{rec.get('offer_price') or 0:,.0f}")
        self.f_shares.setText(str(rec.get("shares") or 0))
        self.f_sell.setText(f"{rec['sell_price']:,.0f}" if rec.get("sell_price") else "")
        self.f_fees.setText(f"{rec.get('fees') or 0:,.0f}")
        self.f_sold.setText(str(rec.get("sold_on") or ""))
        self.f_memo.setText(str(rec.get("memo") or ""))

    def form_record(self) -> dict:
        """입력란 → 서버로 보낼 기록. 잘못 적었으면 ValueError(사용자에게 보일 문장)."""
        name = self.f_name.text().strip()
        if not name:
            raise ValueError("종목 이름을 적어 주세요.")
        try:
            price = _number(self.f_price.text())
            shares = _number(self.f_shares.text())
            applied = _number(self.f_applied.text())
            sell = _number(self.f_sell.text())
            fees = _number(self.f_fees.text()) or 0.0
        except ValueError:
            raise ValueError("공모가·청약 주수·배정 주수·매도가·수수료는 숫자로 적어 주세요.") from None
        if not price or price <= 0:
            raise ValueError("공모가를 적어 주세요.")
        if shares is None or shares < 0 or shares != int(shares):
            raise ValueError("배정 주수를 적어 주세요 (못 받았으면 0).")
        if applied is not None and (applied < 1 or applied != int(applied)):
            raise ValueError("청약 주수는 1 이상의 정수로 적어 주세요 (모르면 비워 두세요).")
        if applied is not None and shares > applied:
            raise ValueError("배정 주수가 청약 주수보다 많습니다.")
        sold = self.f_sold.text().strip()
        if sold:
            try:
                date.fromisoformat(sold)
            except ValueError:
                raise ValueError("매도일은 2027-01-15 처럼 적어 주세요.") from None
        elif sell:
            sold = date.today().isoformat()
        return {
            "id": self._editing_id, "name": name, "corp_code": self._editing_corp,
            "offer_price": price, "shares": int(shares), "sell_price": sell, "fees": fees,
            "applied_shares": int(applied) if applied else None, "deposit_rate_pct": self._editing_rate,
            "subscribed_on": self._editing_subscribed,
            "sold_on": sold or None, "memo": self.f_memo.text().strip(),
        }

    def _save_record(self):
        try:
            record = self.form_record()
        except ValueError as exc:
            self.record_status.setText(f"⚠️ {exc}")
            return
        self.save_btn.setEnabled(False)
        self._run(core.ipo_save_record, self._on_saved, record)

    def _on_saved(self, data):
        self.save_btn.setEnabled(True)
        if not isinstance(data, dict) or "error" in data:
            self.record_status.setText(f"⚠️ 저장하지 못했습니다: {_error_text(data)}")
            return
        self._clear_form()
        self.record_status.setText("저장했습니다.")
        self._on_records(data)

    def _delete_record(self):
        if not self._editing_id:
            self.record_status.setText("삭제할 기록을 표에서 고르세요.")
            return
        if QMessageBox.question(self, "확인", "이 기록을 삭제할까요?") != QMessageBox.Yes:
            return
        self._run(core.ipo_delete_record, self._on_saved, self._editing_id)

    def _on_records(self, data):
        if not isinstance(data, dict) or "error" in data:
            return
        self._records = _rows(data.get("records"))
        self.summary.setText(summary_text(data.get("summary") or {}))
        self.records.blockSignals(True)
        self.records.setRowCount(len(self._records))
        for r, rec in enumerate(self._records):
            net = rec.get("net")
            pct = rec.get("return_pct")
            story = str(rec.get("story") or "") + (f"  ({rec['memo']})" if rec.get("memo") else "")
            cells = [
                str(rec.get("name") or ""), won(rec.get("offer_price")),
                won(rec.get("deposit")) if rec.get("deposit") else "-", f"{rec.get('shares') or 0}주",
                won(rec.get("sell_price")) if rec.get("sell_price") else ("-" if not rec.get("shares") else "보유 중"),
                won(rec.get("fees") or 0), f"{net:+,.0f}원" if isinstance(net, (int, float)) else "미정",
                f"{pct:+.1f}%" if isinstance(pct, (int, float)) else "-", story,
            ]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c in (6, 7) and isinstance(net, (int, float)) and net != 0:
                    item.setForeground(QBrush(QColor("#c0392b" if net > 0 else "#2c5fb3")))   # 한국식: 이익 빨강
                if c == len(cells) - 1:
                    item.setToolTip(text)
                self.records.setItem(r, c, item)
        self.records.blockSignals(False)
