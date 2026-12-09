"""备用片借用路由：并发申请、按夹座查询资格与借片结果、轮次总览。"""
from fastapi import APIRouter, Depends

from core.access import allow
from core.errors import DomainError
from domain import spare_service
from domain.spare_contracts import LoanApplicationInput, SpareSetInput

router = APIRouter(tags=["Spare piece loans"])


@router.post("/spare-loans/sets", status_code=201)
def register_set(body: SpareSetInput, user=Depends(allow("admin"))):
    """登记一对备用片（左右各一）。"""
    return spare_service.register_set(body)


@router.get("/spare-loans/sets")
def list_sets(_user=Depends(allow())):
    return spare_service.list_sets()


@router.post("/spare-loans/applications", status_code=201)
def apply(body: LoanApplicationInput, user=Depends(allow("operator", "admin"))):
    """三班并发申请。同轮三班到齐即原子裁决；请求阻塞至可查到结果。

    重试（含回执丢失后带同一 idempotency_key）返回同一条申请，不改判、不换班。
    """
    return spare_service.submit_application(body)


@router.get("/spare-loans/rounds/{spare_set_code}/{round_no}/clamps/{clamp_id}")
def get_by_clamp(spare_set_code: str, round_no: int, clamp_id: str,
                 _user=Depends(allow())):
    """按夹座查到资格与借片结果（题面要求的查询路径）。"""
    result = spare_service.find_by_clamp(
        spare_set_code=spare_set_code, round_no=round_no, clamp_id=clamp_id
    )
    if result is None:
        raise DomainError(404, "No application for this clamp in the round")
    return result


@router.get("/spare-loans/rounds/{spare_set_code}/{round_no}")
def get_round(spare_set_code: str, round_no: int, _user=Depends(allow())):
    rows = spare_service.round_detail(spare_set_code=spare_set_code, round_no=round_no)
    if not rows:
        raise DomainError(404, "Loan round not found")
    return {"spare_set_code": spare_set_code, "round_no": round_no, "applications": rows}
