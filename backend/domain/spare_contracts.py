"""备用片借用的请求契约。

低频差在库内以 0..1 比率存储；为贴合业务口径“8 个百分点”，
请求接受 ``bass_delta_points``（百分点，8.0 即 0.08）或 ``bass_delta``（比率，0.08）。
"""
from typing import Annotated, Literal

from pydantic import Field, model_validator

from domain.contracts import Body

ClassRole = Literal["morning", "evening_a", "evening_b"]
Points = Annotated[float, Field(ge=0, le=100)]
Ratio = Annotated[float, Field(ge=0, le=1)]

# 夹座约定限值：8 个百分点，判定为含限值（<=），压线有资格，超一点即排除
DEFAULT_BASS_LIMIT_POINTS = 8.0
POINT = 0.01


class SpareSetInput(Body):
    code: str = Field(min_length=1, max_length=64)
    left_piece: str = Field(min_length=1, max_length=64)
    right_piece: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def _pieces_must_differ(self):
        if self.left_piece == self.right_piece:
            raise ValueError("left_piece and right_piece must differ")
        return self


class LoanApplicationInput(Body):
    spare_set_code: str = Field(min_length=1, max_length=64)
    round_no: int = Field(ge=1)
    class_role: ClassRole
    clamp_id: str = Field(min_length=1, max_length=64)
    # 二选一：百分点口径或比率口径
    bass_delta_points: Points | None = None
    bass_delta: Ratio | None = None
    bass_limit_points: Points | None = None
    # 回执丢失重试时携带；首次不填则服务端生成
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=80)

    @model_validator(mode="after")
    def _exactly_one_measure(self):
        if (self.bass_delta_points is None) == (self.bass_delta is None):
            raise ValueError("Provide exactly one of bass_delta_points or bass_delta")
        return self

    @property
    def delta_ratio(self) -> float:
        if self.bass_delta_points is not None:
            return round(self.bass_delta_points * POINT, 6)
        return round(self.bass_delta, 6)

    @property
    def limit_ratio(self) -> float:
        points = (
            self.bass_limit_points
            if self.bass_limit_points is not None
            else DEFAULT_BASS_LIMIT_POINTS
        )
        return round(points * POINT, 6)
