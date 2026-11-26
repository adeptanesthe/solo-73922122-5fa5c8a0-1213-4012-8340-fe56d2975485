"""新色差仪标定与判号的几何/集合运算（不逐点采样）。

标定思路：每块色板 i 在新仪上的读数为 r_i，板库坐标为 p_i，统一三轴容差
为 t = (tL, ta, tb)。三轴偏移 δ 能解释读数 i 当且仅当
    |(r_i + δ) - p_i| <= t  （逐轴闭区间）
即 δ 落在一个 3 维闭盒子
    B_i = [p_i - r_i - t, p_i - r_i + t]
里。能同时解释全部读数的偏移即所有 B_i 的交集，仍是一个盒子。

若全集交集为空，允许舍去任意一块板：枚举每个单板子集的交集，保留所有
非空结果（不同舍板可能对应不同的可行偏移盒子）。仍全部为空则标定失败，
服务拒绝本次标定，继续沿用仍有效的上一份标定。

判号时，釉样读数 x 经某个可行偏移盒子 B 校正后落在盒子 x+B 内；对板库
逐板做 Voronoi 半空间 LP（见 geometry.possible_nearest_boards），枚举
该盒子内所有可能成为最近板的色板，即这个场景下可能判到的色号。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence

# 每个盒子表示为 [[Llo, Lhi], [alo, ahi], [blo, bhi]]
Box3 = List[List[float]]


@dataclass(frozen=True)
class CalibrationScenario:
    """一个可行场景：被舍去的板（None 表示一块都不舍）与其偏移可行盒子。"""

    dropped_board_id: Optional[int]
    offset_box: Box3


def reading_offset_box(
    reading: Sequence[float], board_lab: Sequence[float], tolerance: Sequence[float]
) -> Box3:
    """单块板对偏移 δ 的约束盒子：|(reading + δ) - board_lab| <= tolerance。"""
    box: Box3 = []
    for r, p, t in zip(reading, board_lab, tolerance):
        center = p - r
        box.append([center - t, center + t])
    return box


def intersect_boxes(boxes: Sequence[Box3]) -> Optional[Box3]:
    """闭盒子交集；任意轴下界超过上界即空交集，返回 None。"""
    if not boxes:
        return None
    out: Box3 = []
    for axis in range(3):
        lo = max(b[axis][0] for b in boxes)
        hi = min(b[axis][1] for b in boxes)
        if lo > hi:
            return None
        out.append([float(lo), float(hi)])
    return out


def build_scenarios(
    board_ids: Sequence[int],
    readings: Sequence[Sequence[float]],
    board_labs: Sequence[Sequence[float]],
    tolerance: Sequence[float],
) -> List[CalibrationScenario]:
    """计算全部可行偏移场景。

    1) 先求能解释全部读数的偏移盒子；非空则只返回这一个场景（无需舍板）。
    2) 为空时枚举舍去任意一块板后的交集，保留所有非空场景。
    3) 仍全部为空则返回空列表，由调用方拒绝标定。
    """
    per_board = [
        reading_offset_box(r, p, tolerance)
        for r, p in zip(readings, board_labs)
    ]
    full = intersect_boxes(per_board)
    if full is not None:
        return [CalibrationScenario(dropped_board_id=None, offset_box=full)]

    scenarios: List[CalibrationScenario] = []
    n = len(per_board)
    for drop in range(n):
        rest = [per_board[j] for j in range(n) if j != drop]
        hit = intersect_boxes(rest)
        if hit is not None:
            scenarios.append(
                CalibrationScenario(
                    dropped_board_id=board_ids[drop], offset_box=hit
                )
            )
    return scenarios


def corrected_box(reading: Sequence[float], offset_box: Box3) -> Box3:
    """读数 + 偏移盒子 -> 校正后的 Lab 闭盒子。"""
    return [
        [float(reading[k] + offset_box[k][0]), float(reading[k] + offset_box[k][1])]
        for k in range(3)
    ]
