from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, HTTPException, Response, status
from utils.http_cache import cache_headers
from services.auth_service import auth_service
from models.model import ResponseModel

router = APIRouter()


@router.get("/daily", response_model=ResponseModel)
async def get_daily_summary(response: Response, date: Optional[str] = None):
    """구 클라이언트 호환. 언론 보도로 생성한 과거 요약도 제공하지 않는다."""
    response.headers.update(cache_headers(True))
    return {"success": True, "message": "보도 요약 제공 중단", "data": {"summary": None}}


@router.post("/daily", response_model=ResponseModel)
async def create_daily_summary(
    date: Optional[str] = None,
    current_user: Dict[str, Any] = Depends(auth_service.get_current_user)
):
    """일일 뉴스 요약 생성 (관리자만 가능)"""
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="권한이 없습니다."
        )

    raise HTTPException(status_code=status.HTTP_410_GONE, detail="언론사 보도 요약 생성을 중단했습니다.")
