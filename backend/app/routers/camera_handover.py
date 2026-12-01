"""机位交接专用路由：场次编排的过门确认、门岗出场核对与接任记录查询。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.services import service_for

router = APIRouter(prefix="/api/camera_handover", tags=["机位交接"])


def handovers():
    return service_for("camera_handover")


@router.get("/gate-check", summary="过门确认")
def gate_check(
    slot_id: int = Query(..., description="场次 ID"),
    camera: str = Query(..., min_length=1, description="机位编号"),
    platform: str | None = Query(default=None, description="平台名称"),
    device: str | None = Query(default=None, description="设备编号"),
) -> dict:
    """过门确认：场次编排核对关联机位安排，给出本次可否放行及原因。"""
    return handovers().gate_check(slot_id, camera, platform, device)


@router.get("/lookup", summary="出场核对")
def lookup(
    camera: str = Query(..., min_length=1, description="机位编号"),
    platform: str = Query(..., min_length=1, description="原平台名称"),
    device: str | None = Query(default=None, description="设备编号"),
) -> dict:
    """出场核对：按原平台和机位定位已登记入场的设备。"""
    result = handovers().lookup_entry(camera, platform, device)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("message"))
    return result


@router.get("/entries/{entry_id}/conclusion", summary="单张交接单门岗结论")
def entry_conclusion(entry_id: int) -> dict:
    """单张交接单的过门结论：可放行、需验件、待接续还是等出场。"""
    service = handovers()
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"交接单 {entry_id} 不存在或已归档")
    return service.conclusion_for(entry)


@router.get("/slots/{slot_id}/handover", summary="并场接任记录")
def slot_handover(slot_id: int) -> dict:
    """接任记录：并场后原记录的权限、归属与完整交接链路。"""
    result = handovers().handover_record(slot_id)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("message"))
    return result
