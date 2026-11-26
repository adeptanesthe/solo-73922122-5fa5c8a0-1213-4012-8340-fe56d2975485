"""进程内状态与试换/确认、新仪标定/判号业务逻辑（带版本号，更新即作废旧试算）。"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .calibration import (
    CalibrationScenario,
    build_scenarios,
    corrected_box,
)
from .geometry import TransitionSpec, analyze_box, possible_nearest_boards


@dataclass
class Board:
    board_id: int
    color_code: str
    lab: List[float]


@dataclass
class Sample:
    sample_id: str
    box: List[List[float]]  # [[Llo,Lhi],[alo,ahi],[blo,bhi]]


@dataclass
class Trial:
    trial_id: int
    board_id: int
    new_lab: List[float]
    new_color_code: str
    transitions: List[TransitionSpec]
    can_confirm: bool
    created_after_revision: int
    status: str = "active"  # active / confirmed(=applied) / discarded


@dataclass
class Calibration:
    """一次新仪标定记录。status: active / superseded / invalid / rejected。"""

    calibration_id: int
    readings: List[Tuple[int, List[float]]]
    tolerance: List[float]
    scenarios: List[CalibrationScenario]
    used_board_ids: List[int]
    board_snapshot: Dict[int, List[float]]  # 标定时刻各用板坐标
    board_revision: int
    status: str
    accepted: bool
    invalid_reason: Optional[str] = None


@dataclass
class GradingCandidateSpec:
    board_id: int
    color_code: str
    witness_lab: List[float]
    witness_offset: List[float]
    scenario_dropped_board_id: Optional[int]


@dataclass
class GradingRecord:
    grading_id: int
    sample_id: Optional[str]
    reading_lab: List[float]
    calibration_id: int
    board_revision: int
    candidates: List[GradingCandidateSpec]
    color_codes: List[str]
    decided: bool
    message: str


class Store:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._boards: Dict[int, Board] = {}
        self._samples: Dict[str, Sample] = {}
        self._trials: Dict[int, Trial] = {}
        self._calibrations: Dict[int, Calibration] = {}
        self._gradings: Dict[int, GradingRecord] = {}
        self._revision = 0
        self._next_trial_id = 1
        self._next_calibration_id = 1
        self._next_grading_id = 1

    # ---------- 基础查询 ----------
    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def list_boards(self) -> List[Board]:
        with self._lock:
            return [self._boards[k] for k in sorted(self._boards)]

    def list_samples(self) -> List[Sample]:
        with self._lock:
            return list(self._samples.values())

    def get_trial(self, trial_id: int) -> Optional[Trial]:
        with self._lock:
            return self._trials.get(trial_id)

    def list_trials(self) -> List[Trial]:
        with self._lock:
            return [self._trials[k] for k in sorted(self._trials)]

    def get_calibration(self, calibration_id: int) -> Optional[Calibration]:
        with self._lock:
            return self._calibrations.get(calibration_id)

    def list_calibrations(self) -> List[Calibration]:
        with self._lock:
            return [self._calibrations[k] for k in sorted(self._calibrations)]

    def get_grading(self, grading_id: int) -> Optional[GradingRecord]:
        with self._lock:
            return self._gradings.get(grading_id)

    def list_gradings(self) -> List[GradingRecord]:
        with self._lock:
            return [self._gradings[k] for k in sorted(self._gradings)]

    def active_calibration(self) -> Optional[Calibration]:
        with self._lock:
            self._invalidate_due_to_boards_locked()
            for cid in sorted(self._calibrations, reverse=True):
                cal = self._calibrations[cid]
                if cal.status == "active":
                    return cal
            return None

    # ---------- 板库 / 区间登记（更新即作废旧试算，并核对标定有效性） ----------
    def replace_boards(self, boards: List[Board]) -> None:
        with self._lock:
            self._boards = {b.board_id: b for b in boards}
            self._bump_revision_locked()
            self._invalidate_due_to_boards_locked()

    def upsert_board(self, board: Board) -> None:
        with self._lock:
            self._boards[board.board_id] = board
            self._bump_revision_locked()
            self._invalidate_due_to_boards_locked()

    def delete_board(self, board_id: int) -> bool:
        with self._lock:
            if board_id not in self._boards:
                return False
            del self._boards[board_id]
            self._bump_revision_locked()
            self._invalidate_due_to_boards_locked()
            return True

    def replace_samples(self, samples: List[Sample]) -> None:
        with self._lock:
            self._samples = {s.sample_id: s for s in samples}
            self._bump_revision_locked()

    def upsert_sample(self, sample: Sample) -> None:
        with self._lock:
            self._samples[sample.sample_id] = sample
            self._bump_revision_locked()

    def delete_sample(self, sample_id: str) -> bool:
        with self._lock:
            if sample_id not in self._samples:
                return False
            del self._samples[sample_id]
            self._bump_revision_locked()
            return True

    def _bump_revision_locked(self) -> None:
        self._revision += 1
        for t in self._trials.values():
            if t.status == "active":
                t.status = "discarded"

    def _invalidate_due_to_boards_locked(self) -> None:
        """标定用板被删除或坐标变化（含改回）即永久失效；未参与的板变动不影响。"""
        for cal in self._calibrations.values():
            if cal.status != "active":
                continue
            for bid, snapshot_lab in cal.board_snapshot.items():
                board = self._boards.get(bid)
                if board is None:
                    cal.status = "invalid"
                    cal.invalid_reason = f"标定用板 {bid} 已被删除，需重新标定"
                    break
                if board.lab != snapshot_lab:
                    cal.status = "invalid"
                    cal.invalid_reason = f"标定用板 {bid} 的坐标已变化，需重新标定"
                    break

    # ---------- 试换 ----------
    def create_trial(
        self, board_id: int, new_lab: List[float], new_color_code: Optional[str]
    ) -> Trial:
        with self._lock:
            if not 2 <= len(self._boards) <= 16:
                raise ValueError(
                    f"当前板库有 {len(self._boards)} 块板，要求在 2~16 块之间"
                )
            if board_id not in self._boards:
                raise KeyError(f"板库中不存在编号 {board_id} 的色板")
            if not self._samples:
                raise ValueError("尚未登记任何在用色样区间，无法评估试换")

            ordered_ids = sorted(self._boards)
            old_coords = np.array(
                [self._boards[i].lab for i in ordered_ids], dtype=float
            )
            old_codes = [self._boards[i].color_code for i in ordered_ids]

            new_boards = {
                i: Board(
                    board_id=i,
                    color_code=(
                        new_color_code
                        if new_color_code is not None
                        else self._boards[i].color_code
                    ),
                    lab=list(new_lab) if i == board_id else list(self._boards[i].lab),
                )
                for i in ordered_ids
            }
            new_coords = np.array(
                [new_boards[i].lab for i in ordered_ids], dtype=float
            )
            new_codes = [new_boards[i].color_code for i in ordered_ids]

            all_transitions: List[TransitionSpec] = []
            for sample in self._samples.values():
                all_transitions.extend(
                    analyze_box(
                        sample.box,
                        old_coords,
                        ordered_ids,
                        old_codes,
                        new_coords,
                        ordered_ids,
                        new_codes,
                    )
                )

            # 跨色样去重：同一 (旧色号, 新色号) 只保留一个复核坐标
            dedup: Dict[tuple, TransitionSpec] = {}
            for tr in all_transitions:
                key = (tr.old_color_code, tr.new_color_code)
                if key not in dedup:
                    dedup[key] = tr
            transitions = sorted(
                dedup.values(), key=lambda t: (t.old_color_code, t.new_color_code)
            )

            trial = Trial(
                trial_id=self._next_trial_id,
                board_id=board_id,
                new_lab=list(new_lab),
                new_color_code=new_boards[board_id].color_code,
                transitions=transitions,
                can_confirm=not transitions,
                created_after_revision=self._revision,
            )
            self._next_trial_id += 1
            self._trials[trial.trial_id] = trial
            return trial

    # ---------- 确认 ----------
    def confirm_trial(self, trial_id: int) -> Trial:
        with self._lock:
            trial = self._trials.get(trial_id)
            if trial is None:
                raise KeyError(f"试算 {trial_id} 不存在")
            if trial.status != "active":
                raise ValueError(
                    f"试算 {trial_id} 已失效（status={trial.status}）："
                    "区间或板库更新后旧试算作废，请重新试换"
                )
            if trial.created_after_revision != self._revision:
                trial.status = "discarded"
                raise ValueError(
                    f"试算 {trial_id} 基于旧版本 r{trial.created_after_revision}，"
                    f"当前为 r{self._revision}，旧试算已作废"
                )
            if not trial.can_confirm:
                # 确认失败：沿用现用板库，不做任何修改
                raise ValueError(
                    "确认失败：区间内存在色号变化，系统继续沿用现用板库"
                )

            board = self._boards[trial.board_id]
            board.lab = list(trial.new_lab)
            board.color_code = trial.new_color_code
            trial.status = "applied"
            self._bump_revision_locked()
            self._invalidate_due_to_boards_locked()
            # applied 的试算保持 applied 标记，不被 bump 改回 discarded
            trial.status = "applied"
            return trial

    # ---------- 新色差仪标定 ----------
    def create_calibration(
        self,
        readings: Sequence[Tuple[int, List[float]]],
        tolerance: List[float],
    ) -> Calibration:
        """录入 4~16 块现用色板的新仪读数与统一三轴容差，计算可行偏移。

        全部读数可解释则接受；否则允许舍去任意一块板，保留所有仍可解释其余
        读数的偏移场景；仍无解则拒绝（accepted=False），上一份有效标定不动。
        """
        with self._lock:
            cal_id = self._next_calibration_id
            self._next_calibration_id += 1

            board_ids = [bid for bid, _ in readings]
            missing = [bid for bid in board_ids if bid not in self._boards]
            if missing:
                raise KeyError(f"板库中不存在编号 {missing[0]} 的色板")
            if not 4 <= len(readings) <= 16:
                raise ValueError("标定读数必须在 4~16 块色板之间")

            board_labs = [list(self._boards[bid].lab) for bid in board_ids]
            scenarios = build_scenarios(
                board_ids, [r for _, r in readings], board_labs, tolerance
            )

            snapshot = {bid: list(self._boards[bid].lab) for bid in board_ids}
            if not scenarios:
                cal = Calibration(
                    calibration_id=cal_id,
                    readings=[(bid, list(r)) for bid, r in readings],
                    tolerance=list(tolerance),
                    scenarios=[],
                    used_board_ids=list(board_ids),
                    board_snapshot=snapshot,
                    board_revision=self._revision,
                    status="rejected",
                    accepted=False,
                    invalid_reason=None,
                )
                self._calibrations[cal_id] = cal
                return cal

            # 接受新标定：旧 active 标定转为 superseded
            for prev in self._calibrations.values():
                if prev.status == "active":
                    prev.status = "superseded"
            cal = Calibration(
                calibration_id=cal_id,
                readings=[(bid, list(r)) for bid, r in readings],
                tolerance=list(tolerance),
                scenarios=scenarios,
                used_board_ids=list(board_ids),
                board_snapshot=snapshot,
                board_revision=self._revision,
                status="active",
                accepted=True,
            )
            self._calibrations[cal_id] = cal
            return cal

    # ---------- 釉样判号 ----------
    def grade_sample(
        self, sample_id: Optional[str], reading: List[float]
    ) -> GradingRecord:
        """用当前有效标定对新仪读数判号；标定与板库取同一时刻快照。"""
        with self._lock:
            self._invalidate_due_to_boards_locked()
            cal = None
            for cid in sorted(self._calibrations, reverse=True):
                if self._calibrations[cid].status == "active":
                    cal = self._calibrations[cid]
                    break
            if cal is None:
                raise ValueError("当前没有有效标定，无法判号，请先完成标定")
            if len(self._boards) < 2:
                raise ValueError("板库色板不足 2 块，无法按最近板判号")

            # 同一时刻快照：板库坐标与标定有效性均在本锁内确定
            ordered_ids = sorted(self._boards)
            coords = np.array(
                [self._boards[i].lab for i in ordered_ids], dtype=float
            )

            seen_boards: Dict[int, GradingCandidateSpec] = {}
            for scenario in cal.scenarios:
                box = corrected_box(reading, scenario.offset_box)
                for idx, point in possible_nearest_boards(box, coords):
                    bid = ordered_ids[idx]
                    if bid in seen_boards:
                        continue
                    offset = [
                        float(point[k] - reading[k]) for k in range(3)
                    ]
                    seen_boards[bid] = GradingCandidateSpec(
                        board_id=bid,
                        color_code=self._boards[bid].color_code,
                        witness_lab=[float(x) for x in point],
                        witness_offset=offset,
                        scenario_dropped_board_id=scenario.dropped_board_id,
                    )

            candidates = [seen_boards[b] for b in sorted(seen_boards)]
            color_codes: List[str] = []
            for c in candidates:
                if c.color_code not in color_codes:
                    color_codes.append(c.color_code)
            decided = len(color_codes) == 1
            if decided:
                message = f"唯一可能色号 {color_codes[0]}，直接判定"
            else:
                message = (
                    f"存在 {len(color_codes)} 个可能色号，无法唯一判定，请复测釉样"
                )

            record = GradingRecord(
                grading_id=self._next_grading_id,
                sample_id=sample_id,
                reading_lab=list(reading),
                calibration_id=cal.calibration_id,
                board_revision=self._revision,
                candidates=candidates,
                color_codes=color_codes,
                decided=decided,
                message=message,
            )
            self._next_grading_id += 1
            self._gradings[record.grading_id] = record
            return record
