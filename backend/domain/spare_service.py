"""备用片借用服务层：装配存储后端并编排资格判定与申请。"""
from __future__ import annotations

import os

from domain import spare_policy, spare_store
from domain.spare_contracts import LoanApplicationInput


def _build_store():
    backend = os.environ.get("SPARE_STORE", "memory").lower()
    if backend == "memory":
        return spare_store.store
    if backend == "postgres":
        from domain.spare_pg_store import PostgresSpareStore

        return PostgresSpareStore()
    raise RuntimeError(f"Unknown SPARE_STORE backend: {backend}")


backend = _build_store()

# 内存模式预置演示档案，与 PG 种子（seed.py 的 SPARE-PAIR-1）对齐
if os.environ.get("SPARE_STORE", "memory").lower() == "memory":
    try:
        backend.register_set(
            code="SPARE-PAIR-1", left_piece="SPARE-L-1", right_piece="SPARE-R-1"
        )
    except ValueError:
        pass


def register_set(body) -> dict:
    try:
        return backend.register_set(
            code=body.code, left_piece=body.left_piece, right_piece=body.right_piece
        )
    except ValueError as exc:
        from core.errors import DomainError

        raise DomainError(409, str(exc)) from None


def list_sets() -> list[dict]:
    return backend.list_sets()


def submit_application(body: LoanApplicationInput) -> dict:
    eligible, reason = spare_policy.evaluate_eligibility(body.delta_ratio, body.limit_ratio)
    result = backend.apply(
        spare_set_code=body.spare_set_code,
        round_no=body.round_no,
        class_role=body.class_role,
        clamp_id=body.clamp_id,
        bass_delta=body.delta_ratio,
        bass_limit=body.limit_ratio,
        eligible=eligible,
        ineligible_reason=reason,
        idempotency_key=body.idempotency_key,
    )
    result.setdefault("spare_set_code", body.spare_set_code)
    if "round_no" not in result or result.get("round_no") != body.round_no:
        result["round_no"] = body.round_no
    result["bass_delta_points"] = round(result["bass_delta"] * 100, 4)
    result["bass_limit_points"] = round(result["bass_limit"] * 100, 4)
    return result


def find_by_clamp(*, spare_set_code: str, round_no: int, clamp_id: str) -> dict | None:
    result = backend.get(
        spare_set_code=spare_set_code, round_no=round_no, clamp_id=clamp_id
    )
    if result is not None:
        result["spare_set_code"] = spare_set_code
        result["round_no"] = round_no
        result["bass_delta_points"] = round(result["bass_delta"] * 100, 4)
        result["bass_limit_points"] = round(result["bass_limit"] * 100, 4)
    return result


def round_detail(*, spare_set_code: str, round_no: int) -> list[dict]:
    rows = backend.list_round(spare_set_code=spare_set_code, round_no=round_no)
    for result in rows:
        result["spare_set_code"] = spare_set_code
        result["round_no"] = round_no
        result["bass_delta_points"] = round(result["bass_delta"] * 100, 4)
        result["bass_limit_points"] = round(result["bass_limit"] * 100, 4)
    return rows
