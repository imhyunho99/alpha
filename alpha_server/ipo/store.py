"""공모주 상태 저장. 전부 ~/AlphaModels/ipo/ 아래 JSON.

  ipos.json                 수집한 공모 일정·판정 (공시는 공개 정보라 사용자 공통)
  docs/<접수번호>.json       신고서에서 뽑은 값. 공시 원문은 바뀌지 않으므로 한 번만 받는다
  rules.json                판정 기준값 — 사용자가 고치는 설정 파일
  records/<사용자>.json      내 청약 기록(배정 주수·매도가·수수료)
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from typing import Optional

from . import rules as rule_defaults

IPO_DIR = os.path.expanduser("~/AlphaModels/ipo")

_lock = threading.RLock()


def _sanitize(name: str) -> str:
    return "".join(c for c in name if c.isalnum() or c in "-_")


def _path(*parts: str) -> str:
    path = os.path.join(IPO_DIR, *parts)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def _read(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return default
    return raw if isinstance(raw, type(default)) else default


def _write(path: str, data) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# ---------- 일정·판정 ----------

def load_state() -> dict:
    with _lock:
        state = _read(_path("ipos.json"), {})
    state.setdefault("ipos", {})
    state.setdefault("updated_at", None)
    return state


def save_state(state: dict) -> None:
    with _lock:
        _write(_path("ipos.json"), state)


# ---------- 신고서에서 뽑은 값 ----------

def load_doc(rcept_no: str) -> Optional[dict]:
    safe = _sanitize(rcept_no)
    if not safe:
        return None
    with _lock:
        doc = _read(_path("docs", f"{safe}.json"), {})
    return doc or None


def save_doc(rcept_no: str, details: dict) -> None:
    safe = _sanitize(rcept_no)
    if safe:
        with _lock:
            _write(_path("docs", f"{safe}.json"), details)


# ---------- 판정 기준 ----------

def rules_path() -> str:
    return _path("rules.json")


def load_rules() -> dict:
    """설정 파일이 없으면 기본값으로 만들어 둔다 — 사용자가 열어서 고칠 수 있게."""
    path = rules_path()
    with _lock:
        if not os.path.exists(path):
            _write(path, rule_defaults.DEFAULT_RULES)
        return rule_defaults.normalize(_read(path, {}))


# ---------- 내 청약 기록 ----------

def _records_path(username: str) -> str:
    safe = _sanitize(username)
    if not safe:
        raise ValueError("사용자 이름을 파일명으로 쓸 수 없습니다.")
    return _path("records", f"{safe}.json")


def load_records(username: str) -> list[dict]:
    with _lock:
        rows = _read(_records_path(username), [])
    return [r for r in rows if isinstance(r, dict)]


def upsert_record(username: str, record: dict) -> dict:
    with _lock:
        rows = load_records(username)
        record = dict(record)
        record["id"] = record.get("id") or uuid.uuid4().hex[:12]
        rows = [r for r in rows if r.get("id") != record["id"]] + [record]
        _write(_records_path(username), rows)
    return record


def delete_record(username: str, record_id: str) -> bool:
    with _lock:
        rows = load_records(username)
        kept = [r for r in rows if r.get("id") != record_id]
        if len(kept) == len(rows):
            return False
        _write(_records_path(username), kept)
    return True
