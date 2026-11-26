#!/usr/bin/env bash
# 新色差仪标定/判号端到端演示：
#   登记板库 -> 标定（全部读数可解释）-> 判号（唯一色号）
#   -> 含坏读数的标定（舍一块板）-> 板库变动导致标定失效 -> 重新标定
# 用法：先 docker compose up -d，再 bash examples/demo_calibration.sh
set -euo pipefail
BASE="${BASE:-http://localhost:8000}"
here="$(cd "$(dirname "$0")" && pwd)"

echo "== 1. 登记 4 块参考色板 =="
curl -s -X PUT "$BASE/boards" -H 'Content-Type: application/json' \
  -d @"$here/boards.json" | python3 -m json.tool

echo "== 2. 标定：4 块板的新仪读数 + 统一三轴容差（预期 accepted=true，不舍板） =="
curl -s -X POST "$BASE/calibrations" -H 'Content-Type: application/json' \
  -d @"$here/calibration.json" | python3 -m json.tool

echo "== 3. 判号：提交釉样新仪读数（预期唯一色号 GLAZE-A1，decided=true） =="
curl -s -X POST "$BASE/gradings" -H 'Content-Type: application/json' \
  -d @"$here/grading.json" | python3 -m json.tool

echo "== 4. 再次标定：板 4 读数损坏，容差收紧（预期 accepted=true 且舍去板 4） =="
curl -s -X POST "$BASE/calibrations" -H 'Content-Type: application/json' \
  -d @"$here/calibration_drop_one.json" | python3 -m json.tool

echo "== 5. 标定用板坐标变动 -> 标定立即失效，判号返回 409 =="
curl -s -X POST "$BASE/boards" -H 'Content-Type: application/json' \
  -d '{"board_id": 1, "color_code": "GLAZE-A1", "lab": [50.5, 26.0, 19.0]}' \
  | python3 -m json.tool
curl -s -o /dev/null -w "gradings HTTP %{http_code}\n" \
  -X POST "$BASE/gradings" -H 'Content-Type: application/json' \
  -d @"$here/grading.json"

echo "== 6. 改回原坐标也不恢复，重新标定后判号恢复正常 =="
curl -s -X POST "$BASE/boards" -H 'Content-Type: application/json' \
  -d '{"board_id": 1, "color_code": "GLAZE-A1", "lab": [50.0, 26.0, 19.0]}' > /dev/null
curl -s -X POST "$BASE/calibrations" -H 'Content-Type: application/json' \
  -d @"$here/calibration.json" | python3 -m json.tool
curl -s -X POST "$BASE/gradings" -H 'Content-Type: application/json' \
  -d @"$here/grading.json" | python3 -m json.tool

echo "== 历次标定与判号记录 =="
curl -s "$BASE/calibrations" | python3 -m json.tool
curl -s "$BASE/gradings" | python3 -m json.tool
