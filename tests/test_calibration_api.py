"""端到端 API 测试：新色差仪标定、判号、失效与回退规则。"""
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.store import Store
import app.main as main_mod


BOARDS = [
    {"board_id": 1, "color_code": "GLAZE-A1", "lab": [50.0, 26.0, 19.0]},
    {"board_id": 2, "color_code": "GLAZE-B2", "lab": [55.0, -8.0, 31.0]},
    {"board_id": 3, "color_code": "GLAZE-C3", "lab": [42.0, 12.0, -24.0]},
    {"board_id": 4, "color_code": "GLAZE-D4", "lab": [63.0, 34.0, 6.0]},
]
# 新仪相对板库坐标的真实三轴偏移
SHIFT = (1.0, -0.5, 2.0)
TOL = [0.3, 0.3, 0.3]


def shifted_reading(lab, shift=SHIFT):
    return [lab[k] - shift[k] for k in range(3)]


@pytest.fixture()
def client():
    main_mod.store = Store()
    with TestClient(app) as c:
        assert c.put("/boards", json=BOARDS).status_code == 200
        yield c


def calibrate(client, readings=None, tolerance=TOL):
    if readings is None:
        readings = [
            {"board_id": b["board_id"], "lab": shifted_reading(b["lab"])}
            for b in BOARDS
        ]
    return client.post(
        "/calibrations", json={"readings": readings, "tolerance": tolerance}
    )


# ---------- 标定录入校验 ----------
def test_calibration_requires_4_to_16_boards(client):
    readings = [
        {"board_id": b["board_id"], "lab": shifted_reading(b["lab"])}
        for b in BOARDS[:3]
    ]
    r = client.post("/calibrations", json={"readings": readings, "tolerance": TOL})
    assert r.status_code == 422


def test_calibration_rejects_duplicate_and_unknown_board(client):
    payload = {
        "readings": [
            {"board_id": 1, "lab": [0, 0, 0]},
            {"board_id": 1, "lab": [1, 1, 1]},
            {"board_id": 2, "lab": [0, 0, 0]},
            {"board_id": 3, "lab": [0, 0, 0]},
        ],
        "tolerance": TOL,
    }
    assert client.post("/calibrations", json=payload).status_code == 422

    payload["readings"][1] = {"board_id": 99, "lab": [1, 1, 1]}
    r = client.post("/calibrations", json=payload)
    assert r.status_code == 404


def test_calibration_rejects_negative_tolerance(client):
    r = client.post(
        "/calibrations",
        json={
            "readings": [
                {"board_id": b["board_id"], "lab": shifted_reading(b["lab"])}
                for b in BOARDS
            ],
            "tolerance": [0.1, -0.1, 0.1],
        },
    )
    assert r.status_code == 422


# ---------- 标定成功 / 舍板 / 拒绝 ----------
def test_calibration_full_explanation(client):
    r = calibrate(client)
    assert r.status_code == 201
    body = r.json()
    assert body["accepted"] is True
    assert body["dropped_any"] is False
    assert len(body["scenarios"]) == 1
    sc = body["scenarios"][0]
    assert sc["dropped_board_id"] is None
    # 真实偏移必须落在返回的偏移闭盒子内
    for axis, key in enumerate(("L", "a", "b")):
        lo, hi = sc["offset_box"][key]
        assert lo <= SHIFT[axis] <= hi
    assert body["board_revision"] == client.get("/health").json()["revision"]


def test_calibration_drops_one_bad_board(client):
    readings = [
        {"board_id": b["board_id"], "lab": shifted_reading(b["lab"])}
        for b in BOARDS
    ]
    readings[3]["lab"] = [999.0, 999.0, 999.0]  # 板 4 坏读数
    r = calibrate(client, readings=readings, tolerance=[0.0, 0.0, 0.0])
    body = r.json()
    assert body["accepted"] is True
    assert body["dropped_any"] is True
    dropped = {s["dropped_board_id"] for s in body["scenarios"]}
    assert dropped == {4}
    # 零容差下偏移被精确锁定为 SHIFT
    box = body["scenarios"][0]["offset_box"]
    assert box["L"] == [SHIFT[0], SHIFT[0]]
    assert box["a"] == [SHIFT[1], SHIFT[1]]
    assert box["b"] == [SHIFT[2], SHIFT[2]]


def test_calibration_rejected_keeps_previous_active(client):
    # 先做一份有效标定
    r1 = calibrate(client)
    assert r1.json()["accepted"] is True
    first_id = r1.json()["calibration_id"]

    # 再提交一组完全无解的读数
    bad = [
        {"board_id": b["board_id"], "lab": [999.0 + b["board_id"], 0.0, 0.0]}
        for b in BOARDS
    ]
    r2 = calibrate(client, readings=bad, tolerance=[0.0, 0.0, 0.0])
    body = r2.json()
    assert body["accepted"] is False
    assert body["scenarios"] == []

    # 上一份标定仍为 active，判号继续可用
    health = client.get("/health").json()
    assert health["active_calibration_id"] == first_id
    r3 = client.post("/gradings", json={"lab": shifted_reading(BOARDS[0]["lab"])})
    assert r3.status_code == 201
    assert r3.json()["calibration_id"] == first_id


def test_grading_without_calibration_conflicts(client):
    r = client.post("/gradings", json={"lab": [50.0, 26.0, 19.0]})
    assert r.status_code == 409


# ---------- 判号：唯一判定 / 多色号复测 ----------
def test_grading_unique_decision(client):
    calibrate(client)
    # 读数就在板 1 校正位置附近，唯一指向 A1
    r = client.post(
        "/gradings",
        json={"sample_id": "G-1", "lab": shifted_reading(BOARDS[0]["lab"])},
    )
    body = r.json()
    assert body["decided"] is True
    assert body["color_codes"] == ["GLAZE-A1"]
    assert len(body["candidates"]) == 1
    cand = body["candidates"][0]
    assert cand["board_id"] == 1
    # 复核点 = 读数 + 复核偏移，且偏移落在可行盒子内
    cal = client.get("/calibrations/1").json()["scenarios"][0]["offset_box"]
    for k, key in enumerate(("L", "a", "b")):
        lo, hi = cal[key]
        assert lo - 1e-9 <= cand["witness_offset"][k] <= hi + 1e-9
        assert abs(
            cand["witness_lab"][k] - (body["reading_lab"][k] + cand["witness_offset"][k])
        ) < 1e-9


def test_grading_multiple_candidates_asks_rerun(client):
    # 板1=(50,26,19)，板2=(55,-8,31)，等距面中点=(52.5,9,25)。
    # 用 0.5 的三轴容差，使读数校正盒子跨过该等距面：
    # 等距面上同距取小编号（板1），板2 一侧严格更近 -> 两个色号都可能。
    midpoint = [52.5, 9.0, 25.0]
    readings = [
        {"board_id": b["board_id"], "lab": shifted_reading(b["lab"])}
        for b in BOARDS
    ]
    calibrate(client, readings=readings, tolerance=[0.5, 0.5, 0.5])
    reading = [midpoint[k] - SHIFT[k] for k in range(3)]
    r = client.post("/gradings", json={"sample_id": "G-TIE", "lab": reading})
    body = r.json()
    assert body["decided"] is False
    assert set(body["color_codes"]) == {"GLAZE-A1", "GLAZE-B2"}
    assert "复测" in body["message"]
    ids = {c["board_id"] for c in body["candidates"]}
    assert ids == {1, 2}
    # 每个复核点都必须真实以对应板为最近板（欧氏距离+同距取小编号）
    by_id = {c["board_id"]: c for c in body["candidates"]}
    boards_lab = {b["board_id"]: b["lab"] for b in client.get("/boards").json()}
    for bid, cand in by_id.items():
        w = cand["witness_lab"]
        best_id, best_d2 = None, None
        for other in sorted(boards_lab):
            d2 = sum((w[k] - boards_lab[other][k]) ** 2 for k in range(3))
            if best_d2 is None or d2 < best_d2 - 1e-12:
                best_id, best_d2 = other, d2
        assert best_id == bid
    # 板 2 的复核点必须严格偏向板 2（不能靠等距面平局取胜，因其编号更大）
    board2_w = by_id[2]["witness_lab"]
    d1 = sum((board2_w[k] - BOARDS[0]["lab"][k]) ** 2 for k in range(3))
    d2 = sum((board2_w[k] - BOARDS[1]["lab"][k]) ** 2 for k in range(3))
    assert d2 < d1 - 1e-12


def test_grading_exact_tie_point_decides_smaller_id(client):
    # 零容差把偏移锁死，校正点恰好是等距面上的单个点：按同距取小编号，直接判定
    midpoint = [52.5, 9.0, 25.0]
    readings = [
        {"board_id": b["board_id"], "lab": shifted_reading(b["lab"])}
        for b in BOARDS
    ]
    calibrate(client, readings=readings, tolerance=[0.0, 0.0, 0.0])
    reading = [midpoint[k] - SHIFT[k] for k in range(3)]
    body = client.post(
        "/gradings", json={"sample_id": "G-TIE2", "lab": reading}
    ).json()
    assert body["decided"] is True
    assert body["color_codes"] == ["GLAZE-A1"]


def test_grading_witness_points_are_real_nearest_boards(client):
    calibrate(client)
    r = client.post(
        "/gradings",
        json={"lab": shifted_reading([52.0, 10.0, 22.0])},
    )
    body = r.json()
    boards = {b["board_id"]: b["lab"] for b in client.get("/boards").json()}
    for cand in body["candidates"]:
        w = cand["witness_lab"]
        # 复核点按真实欧氏距离+编号平局规则，最近板必须就是候选板
        best_id, best_d2 = None, None
        for bid in sorted(boards):
            d2 = sum((w[k] - boards[bid][k]) ** 2 for k in range(3))
            if best_d2 is None or d2 < best_d2 - 1e-12:
                best_id, best_d2 = bid, d2
        assert best_id == cand["board_id"]


# ---------- 标定失效规则 ----------
def test_used_board_coordinate_change_invalidates_calibration(client):
    cal_id = calibrate(client).json()["calibration_id"]

    client.post(
        "/boards",
        json={"board_id": 1, "color_code": "GLAZE-A1", "lab": [50.5, 26.0, 19.0]},
    )
    cal = client.get(f"/calibrations/{cal_id}").json()
    # 失效标定不再出现在 active 列表里；判号被拒绝
    assert client.get("/health").json()["active_calibration_id"] is None
    r = client.post("/gradings", json={"lab": shifted_reading(BOARDS[0]["lab"])})
    assert r.status_code == 409

    # 改回原坐标也不自动恢复，必须重新标定
    client.post(
        "/boards",
        json={"board_id": 1, "color_code": "GLAZE-A1", "lab": BOARDS[0]["lab"]},
    )
    assert client.get("/health").json()["active_calibration_id"] is None
    assert client.post("/gradings", json={"lab": [0, 0, 0]}).status_code == 409

    recal = calibrate(client)
    assert recal.status_code == 201
    assert recal.json()["accepted"] is True
    # 旧标定已被新标定取代
    assert client.get(f"/calibrations/{cal_id}").json()["calibration_id"] == cal_id


def test_used_board_deletion_invalidates_calibration(client):
    calibrate(client)
    # 删到只剩 2 块：板 4 参与过标定，删除即失效
    client.delete("/boards/4")
    assert client.get("/health").json()["active_calibration_id"] is None
    r = client.post("/gradings", json={"lab": shifted_reading(BOARDS[0]["lab"])})
    assert r.status_code == 409


def test_unused_board_change_keeps_calibration(client):
    # 用板 1~4 标定；再登记一块未参与标定的板 5 并改动它，标定保持有效
    calibrate(client)
    client.post(
        "/boards",
        json={"board_id": 5, "color_code": "GLAZE-E5", "lab": [70.0, 0.0, 0.0]},
    )
    client.post(
        "/boards",
        json={"board_id": 5, "color_code": "GLAZE-E5", "lab": [71.0, 1.0, 0.0]},
    )
    health = client.get("/health").json()
    assert health["active_calibration_id"] == 1
    r = client.post(
        "/gradings", json={"lab": shifted_reading(BOARDS[0]["lab"])}
    )
    assert r.status_code == 201
    # 判号按新板库进行：板 5 参与最近板竞争
    assert r.json()["board_revision"] == health["revision"]


def test_color_code_change_does_not_invalidate(client):
    # 仅改色号不改坐标：标定仍有效，判号按新色号输出
    calibrate(client)
    client.post(
        "/boards",
        json={"board_id": 1, "color_code": "GLAZE-A1-NEW", "lab": BOARDS[0]["lab"]},
    )
    r = client.post(
        "/gradings", json={"lab": shifted_reading(BOARDS[0]["lab"])}
    )
    assert r.status_code == 201
    assert r.json()["color_codes"] == ["GLAZE-A1-NEW"]


def test_grading_uses_consistent_snapshot_revision(client):
    calibrate(client)
    r = client.post(
        "/gradings", json={"lab": shifted_reading(BOARDS[0]["lab"])}
    )
    body = r.json()
    cal = client.get(f"/calibrations/{body['calibration_id']}").json()
    assert body["board_revision"] == cal["board_revision"]
    g = client.get(f"/gradings/{body['grading_id']}").json()
    assert g["reading_lab"] == body["reading_lab"]
