# 釉面质检色板换板与色差仪标定/判号 API

两部分能力：

1. **换板流程**：更换磨损标准色板时，必须保证在用色样沿用原色号。登记 2~16 块
   参考色板（编号、色号、Lab 坐标）和在用色样的 Lab 三轴闭区间，支持
   “试换一块板 → 全量分析区间内可能的色号变化 → 确认/驳回”。
2. **新色差仪标定/判号**：换了色差仪后，录入 4~16 块现用色板在新仪上的 Lab
   读数与统一三轴容差，求出所有可行三轴偏移；釉样读数经可行偏移校正后，
   按欧氏距离取最近板判号，同距取编号较小者，多色号并列时提示复测。

## 判定规则

### 换板（trials）

- 最近板：欧氏距离最小；**同距取编号较小者**。
- 试换：一次只改一块板的坐标（色号默认沿用，也可显式指定）。
- 找全闭区间内所有可能的 `旧色号 → 新色号` 变化，每种附一个区间内复核坐标。
- **不逐点采样**：距离平方比较展开后为线性半空间约束，与盒子约束一起构成 3 维
  线性规划，用 `scipy.optimize.linprog`（HiGHS）判定可行域；可行解即复核坐标，
  再按欧氏距离+编号平局规则重算复核，保证坐标真实对应所述变化。
- 整个区间（多件色样时为所有区间）都不会换号，`can_confirm=true` 才可确认。
- 确认失败不修改板库，沿用现用板库。
- 板库或区间任何更新都会推进版本号，`active` 试算标记为 `discarded`，确认时
  再次校验版本，旧试算一律作废需重新试换。

### 新仪标定（calibrations）

- 录入 4~16 块**现用色板**各自的新仪 Lab 读数 `r_i` 与统一三轴容差
  `t = (tL, ta, tb)`（逐轴闭区间）。
- 三轴偏移 `δ` 能解释读数 i 当且仅当 `|(r_i + δ) - p_i| <= t`（`p_i` 为板库
  坐标），即 `δ` 落在一个 3 维闭盒子里；能解释全部读数的偏移是所有盒子的交集。
- **先保留能解释全部读数的所有偏移**（交集非空时只有一个偏移盒子场景）。
- 交集为空时，**允许舍去任意一块板的读数**，枚举每个单板子集的交集，保留所有
  非空结果（响应里每个场景给出被舍板编号与偏移盒子）。
- 仍无解则**拒绝本次标定**（`accepted=false`），上一份标定只要仍有效就继续使用。

### 釉样判号（gradings）

- 提交釉样在新仪上的 Lab 读数；对每个可行偏移场景，校正后的可能位置仍是一个
  3 维闭盒子（读数与偏移盒子的 Minkowski 和）。
- **不逐点采样**：对板库逐板做 Voronoi 半空间 LP，枚举盒子内所有可能成为最近板
  的色板；等距面按“同距取编号较小者”处理（严格 LP 找内点，闭 LP 处理等距面，
  再用真实距离复核）。
- 汇总全部场景：只有一个色号则 `decided=true` 直接判定；多个色号则列全
  （`color_codes` 去重、按色板编号升序）并在 `message` 中提示复测。
- 每个候选附复核点 `witness_lab` 与对应偏移 `witness_offset`，可独立复核。

### 标定失效规则

- 标定时刻快照所有参与标定板的坐标。**标定用过的板改坐标或被删除，立即停止用
  这份标定判号**（状态置 `invalid`），**改回原坐标也不自动恢复，必须重新标定**。
- 仅改色号不改坐标不致使标定失效，判号按新色号输出。
- **未参与标定的板有变动时，沿用标定并按新板库判号**。
- **一次判号使用同一时刻的标定和板库**：板库坐标与标定有效性在同一把锁内确定，
  响应回传 `board_revision`。

## 启动（Docker Compose）

```bash
docker compose up --build
# 服务位于 http://localhost:8000，交互式文档 http://localhost:8000/docs
```

`/docs` 可直接运行请求：各端点带 Schema 与示例说明，点 “Try it out” 即可。

## 请求示例

```bash
BASE=http://localhost:8000

# ---- 换板流程 ----
# 1. 登记色板（2~16 块，编号唯一）
curl -s -X PUT $BASE/boards -H 'Content-Type: application/json' \
  -d @examples/boards.json
# 2. 登记在用色样的 Lab 闭区间
curl -s -X PUT $BASE/samples -H 'Content-Type: application/json' \
  -d @examples/samples.json
# 3. 试换（会引起换号的移动 / 安全的小幅移动）
curl -s -X POST $BASE/trials -H 'Content-Type: application/json' \
  -d @examples/trial_change.json
curl -s -X POST $BASE/trials -H 'Content-Type: application/json' \
  -d @examples/trial_safe.json
# 4. 确认（把 <id> 换成返回的 trial_id）
curl -s -X POST $BASE/trials/<id>/confirm

# ---- 新色差仪标定 / 判号 ----
# 5. 标定：4 块板的新仪读数 + 统一三轴容差（全部读数可解释）
curl -s -X POST $BASE/calibrations -H 'Content-Type: application/json' \
  -d @examples/calibration.json
# 5b. 含一块坏读数的标定（响应 accepted=true 且给出舍去的板编号）
curl -s -X POST $BASE/calibrations -H 'Content-Type: application/json' \
  -d @examples/calibration_drop_one.json
# 6. 判号：提交釉样新仪读数（唯一色号直接判定；多色号时提示复测）
curl -s -X POST $BASE/gradings -H 'Content-Type: application/json' \
  -d @examples/grading.json
# 7. 查看历次标定 / 判号
curl -s $BASE/calibrations
curl -s $BASE/gradings
```

完整脚本：`bash examples/demo.sh`（换板流程）、
`bash examples/demo_calibration.sh`（标定/判号含失效与重标）。

## 端点一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 健康检查、当前板库版本号与有效标定 id |
| PUT | `/boards` | 整库登记 2~16 块色板 |
| POST | `/boards` | 新增/更新单块色板 |
| DELETE | `/boards/{id}` | 删除色板（至少保留 2 块） |
| GET | `/boards` | 查看现用板库 |
| PUT | `/samples` | 整库登记色样区间 |
| POST | `/samples` | 新增/更新单件色样区间 |
| DELETE | `/samples/{id}` | 删除色样 |
| GET | `/samples` | 查看色样区间 |
| POST | `/trials` | 试换一块板，返回全部潜在换号与复核坐标 |
| GET | `/trials`、`/trials/{id}` | 查看试算（含 active/discarded/applied 状态） |
| POST | `/trials/{id}/confirm` | 确认换板；有换号或试算已失效则驳回 |
| POST | `/calibrations` | 新仪标定：4~16 块板读数+三轴容差，返回全部可行偏移场景 |
| GET | `/calibrations`、`/calibrations/{id}` | 查看历次标定（active/superseded/invalid/rejected） |
| POST | `/gradings` | 釉样判号：枚举校正后所有可能色号，唯一即判定，多个提示复测 |
| GET | `/gradings`、`/gradings/{id}` | 查看历次判号记录 |

数据保存在进程内存中，重启即清空（本版无持久化，见“待完成事项”）。

## 本地开发 / 测试

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pytest httpx
pytest -q
python tests/fuzz_geometry.py   # 600 组随机 LP vs 网格暴力交叉验证
uvicorn app.main:app --reload
```
