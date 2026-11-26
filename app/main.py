"""釉面质检标准色板换板 API + 新色差仪标定/判号 API（FastAPI）。"""
from __future__ import annotations

from typing import List

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from .models import (
    BoardIn,
    CalibrationRequest,
    CalibrationResponse,
    CalibrationScenarioOut,
    ConfirmResponse,
    GradingCandidate,
    GradingRequest,
    GradingResponse,
    OffsetBoxOut,
    SampleIntervalIn,
    Transition,
    TrialRequest,
    TrialResult,
)
from .store import Board, Calibration, GradingRecord, Sample, Store

app = FastAPI(
    title="釉面质检色板换板与色差仪标定/判号 API",
    version="2.0.0",
    description=(
        "登记 2~16 块参考色板与在用色样 Lab 闭区间；试换只改一块板坐标，"
        "用线性规划枚举区间内所有可能的色号变化（不逐点采样）。"
        "另支持新色差仪标定（4~16 块板读数+统一三轴容差，求全部可行偏移，"
        "必要时舍一块板）与釉样判号（校正后按欧氏距离取最近板，同距取小编号，"
        "多色号并列时提示复测）。"
    ),
)
store = Store()


def _board_out(b: Board) -> dict:
    return {"board_id": b.board_id, "color_code": b.color_code, "lab": b.lab}


def _sample_out(s: Sample) -> dict:
    return {"sample_id": s.sample_id, "L": s.box[0], "a": s.box[1], "b": s.box[2]}


def _calibration_out(c: Calibration) -> CalibrationResponse:
    if not c.accepted:
        message = "标定被拒绝：即便舍去任意一块板，仍无可行偏移，继续沿用上一份有效标定"
    elif any(s.dropped_board_id is not None for s in c.scenarios):
        dropped = sorted(
            {s.dropped_board_id for s in c.scenarios if s.dropped_board_id is not None}
        )
        message = f"标定已接受（舍去一块板后可行），可舍去的板：{dropped}"
    else:
        message = "标定已接受：存在能解释全部读数的三轴偏移范围"
    return CalibrationResponse(
        calibration_id=c.calibration_id,
        accepted=c.accepted,
        dropped_any=any(s.dropped_board_id is not None for s in c.scenarios),
        scenarios=[
            CalibrationScenarioOut(
                dropped_board_id=s.dropped_board_id,
                offset_box=OffsetBoxOut(
                    L=s.offset_box[0], a=s.offset_box[1], b=s.offset_box[2]
                ),
            )
            for s in c.scenarios
        ],
        used_board_ids=list(c.used_board_ids),
        board_revision=c.board_revision,
        message=message,
    )


def _grading_out(g: GradingRecord) -> GradingResponse:
    return GradingResponse(
        grading_id=g.grading_id,
        sample_id=g.sample_id,
        reading_lab=list(g.reading_lab),
        calibration_id=g.calibration_id,
        board_revision=g.board_revision,
        decided=g.decided,
        color_codes=list(g.color_codes),
        candidates=[
            GradingCandidate(
                board_id=c.board_id,
                color_code=c.color_code,
                witness_lab=list(c.witness_lab),
                witness_offset=list(c.witness_offset),
                scenario_dropped_board_id=c.scenario_dropped_board_id,
            )
            for c in g.candidates
        ],
        message=g.message,
    )


def _trial_out(t) -> TrialResult:
    return TrialResult(
        trial_id=t.trial_id,
        board_id=t.board_id,
        new_lab=t.new_lab,
        new_color_code=t.new_color_code,
        transitions=[
            Transition(
                old_color_code=tr.old_color_code,
                new_color_code=tr.new_color_code,
                old_board_id=tr.old_board_id,
                new_board_id=tr.new_board_id,
                witness=tr.witness,
                verified=tr.verified,
            )
            for tr in t.transitions
        ],
        can_confirm=t.can_confirm,
        status=t.status,
        created_after_revision=t.created_after_revision,
    )


@app.get("/health")
def health() -> dict:
    active = store.active_calibration()
    return {
        "status": "ok",
        "revision": store.revision,
        "active_calibration_id": active.calibration_id if active else None,
        "calibration_status": active.status if active else "none",
    }


# ---------- 色板管理 ----------
@app.get("/boards", response_model=List[dict])
def list_boards() -> List[dict]:
    return [_board_out(b) for b in store.list_boards()]


@app.put("/boards", response_model=List[dict])
def replace_all_boards(payload: List[BoardIn]) -> List[dict]:
    """整库登记/替换色板（2~16 块，编号唯一）。更新后旧试算全部作废。"""
    if not 2 <= len(payload) <= 16:
        raise HTTPException(422, "参考色板数量必须在 2~16 块之间")
    ids = [p.board_id for p in payload]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "色板编号不得重复")
    boards = [Board(p.board_id, p.color_code, list(p.lab)) for p in payload]
    store.replace_boards(boards)
    return [_board_out(b) for b in store.list_boards()]


@app.post("/boards", response_model=dict, status_code=201)
def upsert_board(payload: BoardIn) -> dict:
    """新增或更新单块色板。更新后旧试算全部作废。"""
    existing = {b.board_id for b in store.list_boards()}
    if payload.board_id not in existing and len(existing) >= 16:
        raise HTTPException(422, "参考色板最多 16 块")
    store.upsert_board(Board(payload.board_id, payload.color_code, list(payload.lab)))
    board = next(b for b in store.list_boards() if b.board_id == payload.board_id)
    return _board_out(board)


@app.delete("/boards/{board_id}", status_code=204)
def delete_board(board_id: int) -> JSONResponse:
    existing = {b.board_id for b in store.list_boards()}
    if board_id not in existing:
        raise HTTPException(404, f"色板 {board_id} 不存在")
    if len(existing) <= 2:
        raise HTTPException(422, "至少保留 2 块参考色板")
    store.delete_board(board_id)
    return JSONResponse(status_code=204, content=None)


# ---------- 色样区间管理 ----------
@app.get("/samples", response_model=List[dict])
def list_samples() -> List[dict]:
    return [_sample_out(s) for s in store.list_samples()]


@app.put("/samples", response_model=List[dict])
def replace_all_samples(payload: List[SampleIntervalIn]) -> List[dict]:
    ids = [p.sample_id for p in payload]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "色样编号不得重复")
    samples = [Sample(p.sample_id, p.as_box()) for p in payload]
    # 先整体替换再保证状态一致：直接走底层批量
    store.replace_samples(samples)
    return [_sample_out(s) for s in store.list_samples()]


@app.post("/samples", response_model=dict, status_code=201)
def upsert_sample(payload: SampleIntervalIn) -> dict:
    store.upsert_sample(Sample(payload.sample_id, payload.as_box()))
    return _sample_out(
        next(s for s in store.list_samples() if s.sample_id == payload.sample_id)
    )


@app.delete("/samples/{sample_id}", status_code=204)
def delete_sample(sample_id: str) -> JSONResponse:
    if not store.delete_sample(sample_id):
        raise HTTPException(404, f"色样 {sample_id} 不存在")
    return JSONResponse(status_code=204, content=None)


# ---------- 试换 / 确认 ----------
@app.post("/trials", response_model=TrialResult, status_code=201)
def create_trial(payload: TrialRequest) -> TrialResult:
    try:
        trial = store.create_trial(
            payload.board_id, list(payload.new_lab), payload.new_color_code
        )
    except KeyError as e:
        raise HTTPException(404, str(e).strip("'"))
    except ValueError as e:
        raise HTTPException(422, str(e))
    return _trial_out(trial)


@app.get("/trials", response_model=List[TrialResult])
def list_trials() -> List[TrialResult]:
    return [_trial_out(t) for t in store.list_trials()]


@app.get("/trials/{trial_id}", response_model=TrialResult)
def get_trial(trial_id: int) -> TrialResult:
    t = store.get_trial(trial_id)
    if t is None:
        raise HTTPException(404, f"试算 {trial_id} 不存在")
    return _trial_out(t)


@app.post("/trials/{trial_id}/confirm", response_model=ConfirmResponse)
def confirm_trial(trial_id: int) -> ConfirmResponse:
    try:
        t = store.confirm_trial(trial_id)
    except KeyError as e:
        raise HTTPException(404, str(e).strip("'"))
    except ValueError as e:
        stale = store.get_trial(trial_id)
        return ConfirmResponse(
            trial_id=trial_id,
            applied=False,
            can_confirm=bool(stale and stale.can_confirm),
            message=str(e),
            active_board_revision=store.revision,
        )
    return ConfirmResponse(
        trial_id=trial_id,
        applied=True,
        can_confirm=True,
        message=f"换板已生效：板 {t.board_id} 坐标更新为 {t.new_lab}",
        active_board_revision=store.revision,
    )


# ---------- 新色差仪标定 ----------
@app.post("/calibrations", response_model=CalibrationResponse, status_code=201)
def create_calibration(payload: CalibrationRequest) -> CalibrationResponse:
    """录入 4~16 块现用色板的新仪 Lab 读数与统一三轴容差，计算全部可行偏移。

    先求能解释全部读数的偏移；无解则枚举舍去任意一块板后的可行偏移；
    仍无解则拒绝本次标定，上一份有效标定继续使用。
    """
    readings = [(r.board_id, list(r.lab)) for r in payload.readings]
    try:
        cal = store.create_calibration(readings, list(payload.tolerance))
    except KeyError as e:
        raise HTTPException(404, str(e).strip("'"))
    except ValueError as e:
        raise HTTPException(422, str(e))
    return _calibration_out(cal)


@app.get("/calibrations", response_model=List[CalibrationResponse])
def list_calibrations() -> List[CalibrationResponse]:
    """查看历次标定（active / superseded / invalid / rejected）。"""
    return [_calibration_out(c) for c in store.list_calibrations()]


@app.get("/calibrations/{calibration_id}", response_model=CalibrationResponse)
def get_calibration(calibration_id: int) -> CalibrationResponse:
    cal = store.get_calibration(calibration_id)
    if cal is None:
        raise HTTPException(404, f"标定 {calibration_id} 不存在")
    return _calibration_out(cal)


# ---------- 釉样判号 ----------
@app.post("/gradings", response_model=GradingResponse, status_code=201)
def grade_sample(payload: GradingRequest) -> GradingResponse:
    """提交釉样在新仪上的 Lab 读数，按当前有效标定校正后枚举所有可能色号。

    唯一色号直接判定；多个色号全部列出并提示复测。标定与板库取同一时刻
    快照；标定用板坐标变化或被删除后，本接口返回 409 要求重新标定。
    """
    sample_id = payload.sample_id.strip() if payload.sample_id else None
    try:
        record = store.grade_sample(sample_id, list(payload.lab))
    except ValueError as e:
        msg = str(e)
        code = 409 if "标定" in msg else 422
        raise HTTPException(code, msg)
    return _grading_out(record)


@app.get("/gradings", response_model=List[GradingResponse])
def list_gradings() -> List[GradingResponse]:
    """查看历次判号记录。"""
    return [_grading_out(g) for g in store.list_gradings()]


@app.get("/gradings/{grading_id}", response_model=GradingResponse)
def get_grading(grading_id: int) -> GradingResponse:
    g = store.get_grading(grading_id)
    if g is None:
        raise HTTPException(404, f"判号记录 {grading_id} 不存在")
    return _grading_out(g)
