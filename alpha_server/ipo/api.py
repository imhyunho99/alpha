"""공모주 API — 일정·판정 조회와 내 청약 기록. 주문 엔드포인트는 없다(청약·매도는 사용자가 증권사 앱에서)."""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from ..auth import UserPublic, require_user
from ..rate_limit import rate_limit

router = APIRouter(prefix="/ipo", tags=["ipo"])


def _view(username: str, state: Optional[dict] = None) -> dict:
    from . import service, store

    state = state if state is not None else store.load_state()
    return {
        "ipos": service.listing(state),
        "updated_at": state.get("updated_at"),
        "stale": service.is_stale(state),
        "has_key": service.dart_key(username) is not None,
        "errors": state.get("errors") or [],
        "rules": store.load_rules(),
        "rules_path": store.rules_path(),
    }


@router.get("", summary="공모주 일정·판정 (저장된 목록)")
def get_ipos(user: UserPublic = Depends(require_user)):
    return _view(user.username)


@router.post(
    "/refresh",
    summary="OpenDART 에서 공모 일정을 다시 모으고 판정",
    dependencies=[Depends(rate_limit("ipo_refresh", capacity=4, per_seconds=60))],
)
def post_refresh(user: UserPublic = Depends(require_user)):
    from . import service
    from .dart import DartClient, DartError

    key = service.dart_key(user.username)
    if not key:
        raise HTTPException(status_code=400, detail="OpenDART 인증키가 등록되지 않았습니다.")
    try:
        state = service.refresh(DartClient(key))
    except DartError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return _view(user.username, state)


class RecordPayload(BaseModel):
    id: Optional[str] = Field(None, max_length=32)
    name: str = Field(..., min_length=1, max_length=60)
    corp_code: Optional[str] = Field(None, max_length=16)
    offer_price: float = Field(..., gt=0, le=10_000_000)          # 공모가
    applied_shares: Optional[int] = Field(None, ge=1, le=10_000_000)  # 청약 주수 — 넣으면 필요 증거금을 계산
    deposit_rate_pct: float = Field(50, gt=0, le=100)             # 증거금률(%). 일반 청약은 보통 50
    shares: int = Field(..., ge=0, le=1_000_000)                  # 배정 주수 (0 = 미배정)
    sell_price: Optional[float] = Field(None, gt=0, le=100_000_000)   # 비우면 아직 보유 중
    fees: float = Field(0, ge=0, le=100_000_000)                  # 청약 수수료 + 매도 수수료·세금
    subscribed_on: Optional[str] = None
    sold_on: Optional[str] = None
    memo: str = Field("", max_length=200)

    @field_validator("subscribed_on", "sold_on")
    @classmethod
    def _iso_date(cls, value):
        if value in (None, ""):
            return None
        date.fromisoformat(value)     # 형식이 틀리면 ValueError → 422
        return value


@router.get("/records", summary="내 청약 기록과 누적 순손익")
def get_records(user: UserPublic = Depends(require_user)):
    from . import service

    return service.records_view(user.username)


@router.post(
    "/records",
    summary="청약 기록 추가/수정 — 배정 주수·매도가·수수료",
    dependencies=[Depends(rate_limit("ipo_records", capacity=30, per_seconds=60))],
)
def post_record(payload: RecordPayload, user: UserPublic = Depends(require_user)):
    from . import service, store

    store.upsert_record(user.username, payload.model_dump())
    return service.records_view(user.username)


@router.delete("/records/{record_id}", summary="청약 기록 삭제")
def delete_record(record_id: str, user: UserPublic = Depends(require_user)):
    from . import service, store

    if not store.delete_record(user.username, record_id):
        raise HTTPException(status_code=404, detail="기록을 찾지 못했습니다.")
    return service.records_view(user.username)
