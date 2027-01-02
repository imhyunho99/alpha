"""OpenDART(금융감독원 전자공시 공식 API) 클라이언트. 무료 인증키가 필요하다.

쓰는 API 는 셋뿐이다:
  - list.json      증권신고서(지분증권) 공시 목록
  - estkRs.json    증권신고서 주요정보: 청약기일·납입기일·모집가액·인수인
  - document.xml   신고서 원문(zip) — 기관 경쟁률·확약·유통가능 비율은 여기에만 있다
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import date
from typing import Callable, Optional

import requests

BASE_URL = "https://opendart.fss.or.kr/api"
EQUITY_REGISTRATION = "C001"     # 공시 상세유형: 증권신고(지분증권)
NO_DATA = "013"
PAGE_SIZE = 100
MAX_PAGES = 20


class DartError(RuntimeError):
    """OpenDART 가 거절했거나 응답을 읽지 못했다. 메시지는 사용자에게 그대로 보여도 된다."""


class DartMissing(DartError):
    """해당 공시의 원문 파일이 없다(첨부정정·첨부추가처럼 본문이 따로 없는 공시)."""


NO_FILE = "014"

_KEY_PROBLEMS = {
    "010": "등록되지 않은 OpenDART 인증키입니다. 키를 다시 확인해 주세요.",
    "011": "사용이 중지된 OpenDART 인증키입니다.",
    "012": "이 IP 에서는 OpenDART 인증키를 쓸 수 없습니다.",
    "020": "OpenDART 하루 요청 한도를 넘었습니다. 내일 다시 시도해 주세요.",
    "901": "OpenDART 인증키의 개인정보 보유기간이 만료됐습니다. 홈페이지에서 갱신해 주세요.",
}


def _ymd(day: date) -> str:
    return day.strftime("%Y%m%d")


class DartClient:
    def __init__(self, api_key: str, get: Optional[Callable] = None, timeout: float = 30.0):
        if not api_key or not api_key.strip():
            raise DartError("OpenDART 인증키가 없습니다.")
        self._key = api_key.strip()
        self._get = get or requests.get
        self._timeout = timeout

    def _request(self, path: str, params: dict):
        try:
            response = self._get(f"{BASE_URL}/{path}", params={"crtfc_key": self._key, **params},
                                 timeout=self._timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            # 예외 문구에 요청 주소(인증키 포함)가 들어갈 수 있다 — 종류만 남긴다
            raise DartError(f"OpenDART 에 연결하지 못했습니다 ({type(exc).__name__}).") from None
        return response

    @staticmethod
    def _check(status: str, message: str) -> None:
        if status in ("000", NO_DATA):
            return
        if status == NO_FILE:
            raise DartMissing("공시 원문 파일이 없습니다.")
        raise DartError(_KEY_PROBLEMS.get(status) or f"OpenDART 오류 {status}: {message}")

    def _json(self, path: str, **params) -> dict:
        try:
            body = self._request(path, params).json()
        except ValueError:
            raise DartError("OpenDART 응답을 읽지 못했습니다.") from None
        if not isinstance(body, dict):
            raise DartError("OpenDART 응답을 읽지 못했습니다.")
        self._check(str(body.get("status", "")), str(body.get("message", "")))
        return body

    def filings(self, begin: date, end: date) -> list[dict]:
        """기간 안의 증권신고(지분증권) 공시 전부. 회사를 지정하지 않으면 최대 3개월까지만 조회된다."""
        found: list[dict] = []
        for page in range(1, MAX_PAGES + 1):
            body = self._json("list.json", bgn_de=_ymd(begin), end_de=_ymd(end),
                              pblntf_detail_ty=EQUITY_REGISTRATION, page_no=page, page_count=PAGE_SIZE)
            rows = body.get("list") or []
            found.extend(r for r in rows if isinstance(r, dict))
            if page >= int(body.get("total_page") or 1) or not rows:
                break
        return found

    def equity_summary(self, corp_code: str, begin: date, end: date) -> dict[str, list[dict]]:
        """증권신고서 주요정보. {'일반사항': [...], '증권의종류': [...], '인수인정보': [...], ...}"""
        body = self._json("estkRs.json", corp_code=corp_code, bgn_de=_ymd(begin), end_de=_ymd(end))
        groups: dict[str, list[dict]] = {}
        for group in body.get("group") or []:
            if isinstance(group, dict) and group.get("title"):
                groups[str(group["title"])] = [r for r in group.get("list") or [] if isinstance(r, dict)]
        return groups

    def document(self, rcept_no: str) -> str:
        """신고서 원문. zip 안에서 가장 큰 파일이 본문이다(나머지는 첨부)."""
        raw = self._request("document.xml", {"rcept_no": rcept_no}).content
        if not raw.startswith(b"PK"):
            text = raw.decode("utf-8", "replace")
            status = re.search(r"<status>\s*(\d+)\s*</status>", text)
            message = re.search(r"<message>\s*(.*?)\s*</message>", text, re.S)
            self._check(status.group(1) if status else "", message.group(1) if message else "원문을 받지 못했습니다")
            raise DartError("공시 원문이 없습니다.")
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                members = [m for m in archive.infolist() if not m.is_dir()]
                if not members:
                    raise DartError("공시 원문이 비어 있습니다.")
                body = archive.read(max(members, key=lambda m: m.file_size))
        except zipfile.BadZipFile:
            raise DartError("공시 원문 압축을 풀지 못했습니다.") from None
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError:
            return body.decode("euc-kr", "replace")   # 2010년대 초 문서
