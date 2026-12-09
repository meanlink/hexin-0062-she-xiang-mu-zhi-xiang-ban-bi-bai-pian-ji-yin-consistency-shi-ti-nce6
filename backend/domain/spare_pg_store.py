"""备用片借用的 PostgreSQL 后端，接口与 :class:`MemorySpareStore` 对齐。

并发模型：
* 每轮一行 ``spare_loan_rounds``，申请时用咨询锁串行化同轮写入（事务短、不在锁内 sleep）；
* 三班到齐后在同一事务内完成裁决与写入，未到齐的请求在事务外轮询等待裁决；
* 借片互斥由 partial unique index ``spare_piece_no_double_booking`` 兜底；
* 申请幂等由 ``(round_id, class_role)`` 与 ``(round_id, idempotency_key)`` 唯一约束保证，
  重试只返回首条申请的当前状态，不改判、不换班。
"""
from __future__ import annotations

import time
import uuid

from psycopg.errors import UniqueViolation

from core.db import transaction
from core.errors import DomainError
from domain import spare_policy

_EXPECTED = len(spare_policy.CLASS_ORDER)
_ROLE_TO_PIECE = {role: pieces for role, pieces in spare_policy.CLASS_NEEDS.items()}


class PostgresSpareStore:
    def __init__(self, *, poll_interval: float = 0.01, apply_timeout: float = 10.0):
        self._poll = poll_interval
        self._timeout = apply_timeout

    def register_set(self, *, code: str, left_piece: str, right_piece: str) -> dict:
        if left_piece == right_piece:
            raise ValueError("left_piece and right_piece must differ")
        with transaction() as conn:
            try:
                conn.execute(
                    "INSERT INTO spare_piece_sets(code,left_piece,right_piece) VALUES (%s,%s,%s)",
                    (code, left_piece, right_piece),
                )
            except UniqueViolation:
                raise ValueError("spare set code or piece already exists") from None
        return {"code": code, "left_piece": left_piece, "right_piece": right_piece}

    def list_sets(self) -> list[dict]:
        with transaction() as conn:
            rows = conn.execute(
                "SELECT code,left_piece,right_piece FROM spare_piece_sets ORDER BY code"
            ).fetchall()
            return [dict(r) for r in rows]

    def _round_id(self, conn, spare_set_code: str, round_no: int) -> int:
        row = conn.execute(
            "SELECT id FROM spare_loan_rounds r JOIN spare_piece_sets s ON s.id=r.spare_set_id "
            "WHERE s.code=%s AND r.round_no=%s",
            (spare_set_code, round_no),
        ).fetchone()
        if row is None:
            raise DomainError(404, "Loan round not found")
        return row["id"]

    def apply(
        self,
        *,
        spare_set_code: str,
        round_no: int,
        class_role: str,
        clamp_id: str,
        bass_delta: float,
        bass_limit: float,
        eligible: bool,
        ineligible_reason: str | None,
        idempotency_key: str | None,
    ) -> dict:
        key = idempotency_key or uuid.uuid4().hex
        deadline = time.monotonic() + self._timeout
        while True:
            try:
                with transaction() as conn:
                    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                                 (f"spare-round:{spare_set_code}:{round_no}",))
                    set_row = conn.execute(
                        "SELECT id FROM spare_piece_sets WHERE code=%s", (spare_set_code,)
                    ).fetchone()
                    if set_row is None:
                        raise DomainError(404, "Spare piece set not found")
                    rnd = conn.execute(
                        "INSERT INTO spare_loan_rounds(spare_set_id,round_no) VALUES (%s,%s) "
                        "ON CONFLICT(spare_set_id,round_no) DO UPDATE SET spare_set_id=EXCLUDED.spare_set_id "
                        "RETURNING id,state",
                        (set_row["id"], round_no),
                    ).fetchone()
                    round_id = rnd["id"]

                    existing = conn.execute(
                        "SELECT a.*, r.round_no, s.code AS spare_set_code, r.state AS round_state "
                        "FROM spare_piece_applications a "
                        "JOIN spare_loan_rounds r ON r.id=a.round_id "
                        "JOIN spare_piece_sets s ON s.id=r.spare_set_id "
                        "WHERE a.round_id=%s AND (a.class_role=%s OR a.idempotency_key=%s)",
                        (round_id, class_role, key),
                    ).fetchone()
                    if existing is not None:
                        if existing["round_state"] == "allocated":
                            return _serialize(existing)
                        # 未裁决：让本事务正常提交（不持锁 sleep），落到事务外轮询
                        already_waiting = True
                    else:
                        already_waiting = False

                    if not already_waiting:
                        conn.execute(
                            "INSERT INTO spare_piece_applications(round_id,class_role,clamp_id,"
                            "bass_delta,bass_limit,eligible,ineligible_reason,idempotency_key) "
                            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                            (round_id, class_role, clamp_id, bass_delta, bass_limit,
                             eligible, ineligible_reason, key),
                        )
                        count = conn.execute(
                            "SELECT count(*) AS n FROM spare_piece_applications WHERE round_id=%s",
                            (round_id,),
                        ).fetchone()["n"]
                        if count >= _EXPECTED:
                            self._allocate(conn, round_id)
            except UniqueViolation:
                # 并发下同班/同键抢先写入：转为幂等读取
                if time.monotonic() > deadline:
                    raise DomainError(504, "Timed out waiting for round allocation") from None
                time.sleep(self._poll)
                continue
            return self._wait_decision(spare_set_code, round_no, class_role, deadline)

    def _allocate(self, conn, round_id: int) -> None:
        rows = conn.execute(
            "SELECT id,class_role,eligible FROM spare_piece_applications WHERE round_id=%s",
            (round_id,),
        ).fetchall()
        grants = spare_policy.decide_allocation(
            [{"class_role": r["class_role"], "eligible": r["eligible"]} for r in rows]
        )
        used: set[str] = set()
        for r in rows:
            pieces = grants.get(r["class_role"], [])
            for piece in pieces:
                if piece in used:
                    raise RuntimeError("double booking detected")
                used.add(piece)
            if pieces:
                decision, granted, piece_col = "granted", True, pieces[0]
            elif not r["eligible"]:
                decision, granted, piece_col = "ineligible", False, None
            else:
                decision, granted, piece_col = "empty", False, None
            conn.execute(
                "UPDATE spare_piece_applications SET decision=%s,granted=%s,granted_piece=%s,"
                "decided_at=now() WHERE id=%s",
                (decision, granted, piece_col, r["id"]),
            )
        conn.execute(
            "UPDATE spare_loan_rounds SET state='allocated',allocated_at=now() WHERE id=%s",
            (round_id,),
        )

    def _wait_decision(self, spare_set_code, round_no, class_role, deadline) -> dict:
        while True:
            with transaction() as conn:
                round_id = self._round_id(conn, spare_set_code, round_no)
                row = conn.execute(
                    "SELECT a.*, r.round_no, s.code AS spare_set_code "
                    "FROM spare_piece_applications a "
                    "JOIN spare_loan_rounds r ON r.id=a.round_id "
                    "JOIN spare_piece_sets s ON s.id=r.spare_set_id "
                    "WHERE a.round_id=%s AND a.class_role=%s",
                    (round_id, class_role),
                ).fetchone()
                if row and row["decision"] != "pending":
                    return _serialize(row)
            if time.monotonic() > deadline:
                raise DomainError(504, "Timed out waiting for round allocation")
            time.sleep(self._poll)

    def get(self, *, spare_set_code: str, round_no: int, clamp_id: str) -> dict | None:
        with transaction() as conn:
            row = conn.execute(
                "SELECT a.*, r.round_no, s.code AS spare_set_code FROM spare_piece_applications a "
                "JOIN spare_loan_rounds r ON r.id=a.round_id "
                "JOIN spare_piece_sets s ON s.id=r.spare_set_id "
                "WHERE s.code=%s AND r.round_no=%s AND a.clamp_id=%s",
                (spare_set_code, round_no, clamp_id),
            ).fetchone()
            return _serialize(row) if row else None

    def list_round(self, *, spare_set_code: str, round_no: int) -> list[dict]:
        with transaction() as conn:
            rows = conn.execute(
                "SELECT a.*, r.round_no, s.code AS spare_set_code FROM spare_piece_applications a "
                "JOIN spare_loan_rounds r ON r.id=a.round_id "
                "JOIN spare_piece_sets s ON s.id=r.spare_set_id "
                "WHERE s.code=%s AND r.round_no=%s ORDER BY a.class_role",
                (spare_set_code, round_no),
            ).fetchall()
            return [_serialize(r) for r in rows]


def _serialize(row: dict) -> dict:
    pieces: list[str] = []
    if row["granted_piece"]:
        pieces.append(row["granted_piece"])
    if row["class_role"] == "morning" and row["decision"] == "granted":
        pieces = list(_ROLE_TO_PIECE["morning"])
    return {
        "id": row["id"],
        "spare_set_code": row["spare_set_code"],
        "round_no": row["round_no"],
        "class_role": row["class_role"],
        "clamp_id": row["clamp_id"],
        "bass_delta": float(row["bass_delta"]),
        "bass_limit": float(row["bass_limit"]),
        "eligible": row["eligible"],
        "ineligible_reason": row["ineligible_reason"],
        "decision": row["decision"],
        "granted_pieces": pieces,
        "idempotency_key": row["idempotency_key"],
    }
