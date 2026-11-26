"""标定/判号几何核心的单元测试。"""
import numpy as np

from app.calibration import (
    build_scenarios,
    corrected_box,
    intersect_boxes,
    reading_offset_box,
)
from app.geometry import nearest_board, possible_nearest_boards


# ---------- 偏移盒子运算 ----------
def test_reading_offset_box_bounds():
    box = reading_offset_box(
        reading=[10.0, 0.0, 2.0],
        board_lab=[11.0, 1.0, 0.0],
        tolerance=[0.5, 0.25, 1.0],
    )
    assert box == [[0.5, 1.5], [0.75, 1.25], [-3.0, -1.0]]


def test_intersect_boxes():
    b1 = [[0.0, 2.0], [-1.0, 1.0], [0.0, 5.0]]
    b2 = [[1.0, 3.0], [-2.0, 0.5], [2.0, 4.0]]
    assert intersect_boxes([b1, b2]) == [[1.0, 2.0], [-1.0, 0.5], [2.0, 4.0]]
    b3 = [[2.5, 4.0], [0.0, 0.0], [0.0, 0.0]]  # L 轴不相交
    assert intersect_boxes([b1, b3]) is None
    assert intersect_boxes([]) is None


def test_build_scenarios_full_explanation():
    # 真实偏移 (1, -1, 0)，所有读数都在容差内 -> 单场景、不舍板
    board_labs = [[0, 0, 0], [10, 10, 10], [20, -5, 7], [-3, 4, 9]]
    shift = [1.0, -1.0, 0.0]
    readings = [[p[k] - shift[k] for k in range(3)] for p in board_labs]
    scenarios = build_scenarios([1, 2, 3, 4], readings, board_labs, [0.2, 0.2, 0.2])
    assert len(scenarios) == 1
    assert scenarios[0].dropped_board_id is None
    box = scenarios[0].offset_box
    assert box[0] == [0.8, 1.2]
    assert box[1] == [-1.2, -0.8]
    assert box[2] == [-0.2, 0.2]


def test_build_scenarios_rejects_when_no_offsets():
    # 容差为 0 且读数互不相容：任何舍一块后其余仍互不相容 -> 拒绝
    board_labs = [[0, 0, 0], [10, 0, 0], [0, 10, 0], [0, 0, 10]]
    readings = [[0, 0, 0], [0, 0, 0], [0, 0, 0], [0, 0, 0]]
    scenarios = build_scenarios([1, 2, 3, 4], readings, board_labs, [0.0, 0.0, 0.0])
    assert scenarios == []


def test_build_scenarios_drops_one_bad_reading():
    # 板 4 读数损坏（偏移与其余三块不相容），容差 0 时只有舍板 4 可行
    shift = [1.0, 1.0, 1.0]
    board_labs = [[0, 0, 0], [10, 0, 0], [0, 10, 0], [0, 0, 10]]
    readings = [[p[k] - shift[k] for k in range(3)] for p in board_labs]
    readings[3] = [99.0, 99.0, 99.0]  # 坏点
    scenarios = build_scenarios([1, 2, 3, 4], readings, board_labs, [0.0, 0.0, 0.0])
    assert len(scenarios) == 1
    assert scenarios[0].dropped_board_id == 4
    # 偏移被精确锁成 shift
    assert scenarios[0].offset_box == [[1.0, 1.0], [1.0, 1.0], [1.0, 1.0]]


def test_corrected_box_is_minkowski_sum():
    box = corrected_box([10.0, 20.0, 30.0], [[0.0, 1.0], [-2.0, 2.0], [0.5, 0.5]])
    assert box == [[10.0, 11.0], [18.0, 22.0], [30.5, 30.5]]


# ---------- possible_nearest_boards：与密集网格暴力枚举交叉验证 ----------
def _grid_nearest_set(coords, box, step=0.2):
    ls = np.arange(box[0][0], box[0][1] + 1e-9, step)
    as_ = np.arange(box[1][0], box[1][1] + 1e-9, step)
    bs = np.arange(box[2][0], box[2][1] + 1e-9, step)
    labels = set()
    for L in ls:
        for a in as_:
            for b in bs:
                labels.add(nearest_board(np.array([L, a, b]), coords))
    return labels


def test_possible_nearest_boards_matches_grid():
    coords = np.array(
        [
            [50.0, 26.0, 19.0],
            [55.0, -8.0, 31.0],
            [42.0, 12.0, -24.0],
            [63.0, 34.0, 6.0],
        ]
    )
    box = [[48.0, 56.0], [10.0, 30.0], [5.0, 25.0]]
    got = {i for i, _ in possible_nearest_boards(box, coords)}
    truth = _grid_nearest_set(coords, box)
    assert got == truth
    # 每个复核点都必须真实以该板为最近板
    for i, point in possible_nearest_boards(box, coords):
        assert nearest_board(point, coords) == i
        for k in range(3):
            assert box[k][0] - 1e-9 <= point[k] <= box[k][1] + 1e-9


def test_possible_nearest_boards_tie_goes_to_smaller_id():
    # 两板在 x=±1，盒子跨过等分面：同距面按编号小者胜，板 2 只在严格右侧才可能胜
    coords = np.array([[-1.0, 0.0, 0.0], [1.0, 0.0, 0.0]])
    box = [[-0.5, 0.5], [-0.1, 0.1], [-0.1, 0.1]]
    got = dict(possible_nearest_boards(box, coords))
    assert set(got) == {0, 1}
    # 板 1（下标 1）的复核点必须严格在 x>0
    assert got[1][0] > 0.0
    # 板 0 的复核点可在等距面 x=0（同距取小编号）
    assert nearest_board(got[0], coords) == 0


def test_possible_nearest_boards_single_board():
    coords = np.array([[1.0, 2.0, 3.0]])
    box = [[0.0, 2.0], [0.0, 2.0], [0.0, 2.0]]
    got = possible_nearest_boards(box, coords)
    assert [i for i, _ in got] == [0]


def test_possible_nearest_boards_duplicate_coords():
    # 同坐标：编号小者始终胜，板 2 在盒内永远不可能成为最近板
    coords = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]])
    box = [[-1.0, 1.0], [-1.0, 1.0], [-1.0, 1.0]]
    assert [i for i, _ in possible_nearest_boards(box, coords)] == [0]


def test_possible_nearest_boards_random_fuzz_vs_grid():
    rng = np.random.default_rng(20261126)
    for _ in range(20):
        n = int(rng.integers(2, 7))
        coords = rng.uniform(-30, 70, size=(n, 3))
        center = rng.uniform(-20, 60, 3)
        half = rng.uniform(0.4, 3.0, 3)
        box = [[c - h, c + h] for c, h in zip(center, half)]
        got = {i for i, _ in possible_nearest_boards(box, coords)}
        truth = _grid_nearest_set(coords, box, step=0.4)
        assert truth.issubset(got)
        # LP 多报的候选必须在更细网格上也出现，否则为误报
        fine = _grid_nearest_set(coords, box, step=0.12)
        assert got.issubset(fine | truth)
