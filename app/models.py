"""Pydantic models for the glaze color-board replacement API."""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class BoardIn(BaseModel):
    """一块参考色板的登记信息。"""

    board_id: int = Field(..., ge=1, description="色板编号（正整数，同距时编号小者胜）")
    color_code: str = Field(..., min_length=1, description="色号")
    lab: List[float] = Field(
        ...,
        min_length=3,
        max_length=3,
        description="Lab 坐标 [L, a, b]，与色样区间同一测量坐标系",
    )

    @field_validator("color_code")
    @classmethod
    def _strip_code(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("color_code 不能为空")
        return v

    @field_validator("lab")
    @classmethod
    def _finite(cls, v: List[float]) -> List[float]:
        if any(not (x == x) or x in (float("inf"), float("-inf")) for x in v):
            raise ValueError("lab 必须是有限数值")
        return v


class SampleIntervalIn(BaseModel):
    """一件在用色样的 Lab 三轴闭区间。"""

    sample_id: str = Field(..., min_length=1, description="在用色样编号")
    L: List[float] = Field(..., min_length=2, max_length=2, description="L 轴闭区间 [下界, 上界]")
    a: List[float] = Field(..., min_length=2, max_length=2, description="a 轴闭区间 [下界, 上界]")
    b: List[float] = Field(..., min_length=2, max_length=2, description="b 轴闭区间 [下界, 上界]")

    @model_validator(mode="after")
    def _check_bounds(self) -> "SampleIntervalIn":
        for axis in ("L", "a", "b"):
            lo, hi = getattr(self, axis)
            if not (lo == lo and hi == hi and lo not in (float("inf"), float("-inf"))):
                raise ValueError(f"{axis} 轴区间必须是有限数值")
            if lo > hi:
                raise ValueError(f"{axis} 轴区间下界不得大于上界")
        self.sample_id = self.sample_id.strip()
        if not self.sample_id:
            raise ValueError("sample_id 不能为空")
        return self

    def as_box(self) -> List[List[float]]:
        return [self.L, self.a, self.b]


class TrialRequest(BaseModel):
    """试换请求：只改一块板的坐标。"""

    board_id: int = Field(..., ge=1, description="被更换的色板编号")
    new_lab: List[float] = Field(
        ..., min_length=3, max_length=3, description="更换后的新 Lab 坐标"
    )
    new_color_code: Optional[str] = Field(
        default=None,
        description="新色号；不填则沿用原板色号。换板仅改坐标，色号一般保持不变",
    )

    @field_validator("new_lab")
    @classmethod
    def _finite(cls, v: List[float]) -> List[float]:
        if any(not (x == x) or x in (float("inf"), float("-inf")) for x in v):
            raise ValueError("new_lab 必须是有限数值")
        return v


class Transition(BaseModel):
    """一次可能发生的旧色号 -> 新色号变化，附复核坐标。"""

    old_color_code: str
    new_color_code: str
    old_board_id: int
    new_board_id: int
    witness: List[float] = Field(..., description="区间内的一个复核坐标（Lab）")
    verified: bool = Field(
        ..., description="复核坐标按欧氏距离重算的最近板是否分别等于旧板/新板"
    )


class TrialResult(BaseModel):
    trial_id: int
    board_id: int
    new_lab: List[float]
    new_color_code: str
    transitions: List[Transition]
    can_confirm: bool = Field(..., description="整个闭区间都不会换号才为 true")
    status: str = Field(..., description="active / confirmed / applied / discarded")
    created_after_revision: int


class ConfirmResponse(BaseModel):
    trial_id: int
    applied: bool
    can_confirm: bool
    message: str
    active_board_revision: int


# ---------- 新色差仪标定 / 判号 ----------
class CalibrationReadingIn(BaseModel):
    """一块现用色板在新色差仪上的 Lab 读数。"""

    board_id: int = Field(..., ge=1, description="现用色板编号，必须存在于板库")
    lab: List[float] = Field(
        ..., min_length=3, max_length=3, description="新仪测得的 Lab 读数"
    )

    @field_validator("lab")
    @classmethod
    def _finite(cls, v: List[float]) -> List[float]:
        if any(not (x == x) or x in (float("inf"), float("-inf")) for x in v):
            raise ValueError("lab 必须是有限数值")
        return v


class CalibrationRequest(BaseModel):
    """标定请求：4~16 块现用色板的新仪读数 + 统一三轴容差。"""

    readings: List[CalibrationReadingIn] = Field(
        ..., min_length=4, max_length=16, description="4~16 块现用色板的新仪读数"
    )
    tolerance: List[float] = Field(
        ...,
        min_length=3,
        max_length=3,
        description="统一三轴容差 [tL, ta, tb]，逐轴闭区间，必须非负",
    )

    @field_validator("tolerance")
    @classmethod
    def _tolerance_valid(cls, v: List[float]) -> List[float]:
        if any(not (x == x) or x in (float("inf"), float("-inf")) for x in v):
            raise ValueError("tolerance 必须是有限数值")
        if any(x < 0 for x in v):
            raise ValueError("三轴容差必须非负")
        return v

    @model_validator(mode="after")
    def _unique_boards(self) -> "CalibrationRequest":
        ids = [r.board_id for r in self.readings]
        if len(set(ids)) != len(ids):
            raise ValueError("标定读数的色板编号不得重复")
        return self


class OffsetBoxOut(BaseModel):
    L: List[float] = Field(..., description="L 轴偏移闭区间 [下界, 上界]")
    a: List[float] = Field(..., description="a 轴偏移闭区间 [下界, 上界]")
    b: List[float] = Field(..., description="b 轴偏移闭区间 [下界, 上界]")


class CalibrationScenarioOut(BaseModel):
    dropped_board_id: Optional[int] = Field(
        ..., description="该场景舍去的色板编号；null 表示全部读数均可解释"
    )
    offset_box: OffsetBoxOut


class CalibrationResponse(BaseModel):
    calibration_id: int
    accepted: bool = Field(..., description="是否接受本次标定；false 时上一份有效标定继续使用")
    dropped_any: bool = Field(..., description="是否通过舍去一块板才得到可行偏移")
    scenarios: List[CalibrationScenarioOut]
    used_board_ids: List[int] = Field(..., description="本次标定涉及的全部色板编号")
    board_revision: int = Field(..., description="标定时刻的板库版本号")
    message: str


class GradingRequest(BaseModel):
    """釉样判号请求：釉样在新色差仪上的 Lab 读数。"""

    sample_id: Optional[str] = Field(
        default=None, description="釉样编号（可选，仅用于追溯）"
    )
    lab: List[float] = Field(
        ..., min_length=3, max_length=3, description="釉样在新仪上的 Lab 读数"
    )

    @field_validator("lab")
    @classmethod
    def _finite(cls, v: List[float]) -> List[float]:
        if any(not (x == x) or x in (float("inf"), float("-inf")) for x in v):
            raise ValueError("lab 必须是有限数值")
        return v


class GradingCandidate(BaseModel):
    board_id: int
    color_code: str
    witness_lab: List[float] = Field(
        ..., description="一个真实可校正到的复核点，该点的最近板即本板"
    )
    witness_offset: List[float] = Field(
        ..., description="得到该复核点所用的三轴偏移（落在某可行偏移盒子内）"
    )
    scenario_dropped_board_id: Optional[int]


class GradingResponse(BaseModel):
    grading_id: int
    sample_id: Optional[str]
    reading_lab: List[float]
    calibration_id: int
    board_revision: int = Field(..., description="本次判号使用的板库版本（与标定同一时刻快照）")
    decided: bool = Field(..., description="true=唯一色号直接判定；false=存在多个可能色号，需复测")
    color_codes: List[str] = Field(..., description="可能判到的全部色号（已去重，按色板编号升序）")
    candidates: List[GradingCandidate]
    message: str
