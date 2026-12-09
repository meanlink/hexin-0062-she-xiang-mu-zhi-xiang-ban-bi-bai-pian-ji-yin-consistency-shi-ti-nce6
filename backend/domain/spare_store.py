"""备用片借用存储。

两套实现实现同一接口：
* :class:`domain.spare_store.MemorySpareStore` —— 进程内实现，默认后端，
  零外部依赖，单进程下并发安全，满足 32 轮并发申请的延迟指标；
* :class:`domain.spare_pg_store.PostgresSpareStore` —— PostgreSQL 实现，
  与项目其余域一致，靠事务、行锁与 partial unique index 保证互斥。

接口语义（两套实现必须一致）：
* ``apply`` 幂等：同一 ``(round, class_role)`` 或同一 idempotency_key 重试，
  返回首条申请的当前状态，绝不改判、绝不换班；
* 一轮三班申请到齐后由存储层原子触发 :func:`domain.spare_policy.decide_allocation`；
* 到齐前调用阻塞至裁决完成（或 ``timeout`` 超时）。
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field

from domain import spare_policy

EXPECTED_APPLICATIONS_PER_ROUND = len(spare_policy.CLASS_ORDER)
DEFAULT_APPLY_TIMEOUT = 10.0


@dataclass
class Application:
    id: int
    round_no: int
    spare_set_code: str
    class_role: str
    clamp_id: str
    bass_delta: float
    bass_limit: float
    eligible: bool
    ineligible_reason: str | None
    idempotency_key: str
    decision: str = "pending"
    granted_pieces: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "spare_set_code": self.spare_set_code,
            "round_no": self.round_no,
            "class_role": self.class_role,
            "clamp_id": self.clamp_id,
            "bass_delta": self.bass_delta,
            "bass_limit": self.bass_limit,
            "eligible": self.eligible,
            "ineligible_reason": self.ineligible_reason,
            "decision": self.decision,
            "granted_pieces": list(self.granted_pieces),
            "idempotency_key": self.idempotency_key,
        }


@dataclass
class _Round:
    cond: threading.Condition
    apps: dict[str, Application]  # class_role -> Application
    idempotency: dict[str, str]   # idempotency_key -> class_role
    allocated: bool = False


class MemorySpareStore:
    """默认存储后端：进程内、线程安全、按轮条件变量栅栏。"""

    def __init__(self, *, apply_timeout: float = DEFAULT_APPLY_TIMEOUT):
        self._lock = threading.RLock()
        self._rounds: dict[tuple[str, int], _Round] = {}
        # 备用片档案 code -> (left_piece, right_piece)
        self._sets: dict[str, tuple[str, str]] = {}
        self._next_id = 0
        self._apply_timeout = apply_timeout

    def register_set(self, *, code: str, left_piece: str, right_piece: str) -> dict:
        if left_piece == right_piece:
            raise ValueError("left_piece and right_piece must differ")
        with self._lock:
            if code in self._sets:
                raise ValueError("spare set code already exists")
            for existing in self._sets.values():
                if left_piece in existing or right_piece in existing:
                    raise ValueError("a spare piece is already registered in another set")
            self._sets[code] = (left_piece, right_piece)
            return {"code": code, "left_piece": left_piece, "right_piece": right_piece}

    def list_sets(self) -> list[dict]:
        with self._lock:
            return [
                {"code": code, "left_piece": left, "right_piece": right}
                for code, (left, right) in sorted(self._sets.items())
            ]

    def _round(self, spare_set_code: str, round_no: int) -> _Round:
        key = (spare_set_code, round_no)
        rnd = self._rounds.get(key)
        if rnd is None:
            rnd = _Round(cond=threading.Condition(self._lock), apps={}, idempotency={})
            self._rounds[key] = rnd
        return rnd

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
        with self._lock:
            rnd = self._round(spare_set_code, round_no)
            # 幂等路径 1：同班重试
            existing = rnd.apps.get(class_role)
            if existing is not None:
                rnd.cond.wait_for(lambda: rnd.allocated, timeout=self._apply_timeout)
                return existing.to_dict()
            # 幂等路径 2：回执丢失后带同一 idempotency_key 重试
            if idempotency_key and idempotency_key in rnd.idempotency:
                owner = rnd.idempotency[idempotency_key]
                replay = rnd.apps[owner]
                rnd.cond.wait_for(lambda: rnd.allocated, timeout=self._apply_timeout)
                return replay.to_dict()

            key = idempotency_key or uuid.uuid4().hex
            self._next_id += 1
            app = Application(
                id=self._next_id,
                round_no=round_no,
                spare_set_code=spare_set_code,
                class_role=class_role,
                clamp_id=clamp_id,
                bass_delta=bass_delta,
                bass_limit=bass_limit,
                eligible=eligible,
                ineligible_reason=ineligible_reason,
                idempotency_key=key,
            )
            rnd.apps[class_role] = app
            rnd.idempotency[key] = class_role

            if len(rnd.apps) >= EXPECTED_APPLICATIONS_PER_ROUND and not rnd.allocated:
                self._allocate(rnd)
            rnd.cond.wait_for(lambda: rnd.allocated, timeout=self._apply_timeout)
            return app.to_dict()

    @staticmethod
    def _allocate(rnd: _Round) -> None:
        """调用方持有锁且本轮到齐。原子裁决并落定，无 double booking 可能。"""
        grants = spare_policy.decide_allocation(
            [{"class_role": role, "eligible": app.eligible} for role, app in rnd.apps.items()]
        )
        # 防御性校验：同一片不得许诺给两个班
        seen: set[str] = set()
        for role, pieces in grants.items():
            for piece in pieces:
                if piece in seen:
                    raise RuntimeError("double booking detected")
                seen.add(piece)
        for role, app in rnd.apps.items():
            pieces = grants.get(role, [])
            app.granted_pieces = pieces
            if pieces:
                app.decision = "granted"
            elif not app.eligible:
                app.decision = "ineligible"
            else:
                app.decision = "empty"
        rnd.allocated = True
        rnd.cond.notify_all()

    def get(self, *, spare_set_code: str, round_no: int, clamp_id: str) -> dict | None:
        with self._lock:
            rnd = self._rounds.get((spare_set_code, round_no))
            if rnd is None:
                return None
            for app in rnd.apps.values():
                if app.clamp_id == clamp_id:
                    return app.to_dict()
            return None

    def list_round(self, *, spare_set_code: str, round_no: int) -> list[dict]:
        with self._lock:
            rnd = self._rounds.get((spare_set_code, round_no))
            if rnd is None:
                return []
            order = spare_policy.CLASS_ORDER
            apps = sorted(rnd.apps.values(), key=lambda a: order.index(a.class_role))
            return [app.to_dict() for app in apps]


# 进程级单例：FastAPI 多线程共享同一内存后端
store = MemorySpareStore()
