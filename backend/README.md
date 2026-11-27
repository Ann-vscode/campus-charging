# 后端 R1.2 — Mock 闭环（FastAPI）+ R5.1 真实机器人数据源

> 校园共享电动车移动集群充电**仿真**系统后端。所有数据为仿真数据，非真实车辆数据。
> 契约：`contracts/api.md` v1.0.0｜参数：`contracts/simulation_params.md`

## 本轮实现范围（R1.2）
- ✅ 12 个 HTTP 端点 + WS `/ws`，统一信封 + `simulation:true` + 完整错误码
- ✅ **MockRobot** 不依赖 ROS 2：IDLE→NAVIGATING→DOCKING→CHARGING→DEPART→RETURNING→RECHARGING 状态机
- ✅ 五路独立充电：每路独立进度，单车完成不影响其他通道
- ✅ 调度打分（R2.2 逻辑）+ 能源模型（R2.3 逻辑）：移动/充电扣能、派单可行性校验、低电量返基站
- ✅ 后端唯一仿真时钟源，倍速 1/10/60，10Hz WS 推送
- ✅ 数据驱动：改 `scenarios/campus_basic.yaml` 即可改车辆数/电量/停车区

## R5.1 真实机器人数据源（`robot_source.py`）

把 MockRobot 换成 Gazebo + Nav2 的真实位姿，**不改任何契约端点/字段**（前端仍读 `GET /api/robot` 与 WS `RobotTelemetry`）。

| 项目 | 说明 |
|------|------|
| 开关 | `ROBOT_SOURCE=ros2`（默认 `mock`） |
| 订阅 | `/odom`（`nav_msgs/Odometry`，BEST_EFFORT）、`/plan`（`nav_msgs/Path`） |
| 写入 | 动作 `/navigate_to_pose`（发目标点）、服务 `/spawn_entity`（插 0.5×0.5×0.6 m 方块路障） |
| 状态派生 | 有目标且在动 → `NAVIGATING`；注障后 1.5 s → `REPLANNING`；否则 `IDLE`（枚举仍为契约固定值） |
| 单位 | **场景/前端是分米，ROS 是米**：内部 `SCENE_UNITS_PER_METER=10`，出口 ×10、入口 ÷10（`(70,40)` ↔ world `(7.0,4.0)`） |
| 降级 | `rclpy` 缺失、`/odom` 超时（默认 6 s）、ROS 初始化失败 → 自动回 MockRobot，并在启动日志打印原因 |
| SOC | 仍由后端能源模型给出（ROS 侧没有电池模型），真实源只覆盖位姿/朝向/速度/路径/状态 |

启动（ROS 侧已起 Gazebo + Nav2 时）：
```bash
source /opt/ros/humble/setup.bash
ROBOT_SOURCE=ros2 uvicorn backend.main:app --host 0.0.0.0 --port 8000
```
未设 `ROBOT_SOURCE` 或 ROS 侧未启动时行为与 R1.2 完全一致（Mock 闭环）。

实测（2026-11-27，WSL2 + Gazebo 11 + Nav2 Humble，脚本直连 `robot_source`）：
- `/api/robot` 视图返回 `x=69.995, y=40.003`（基站场景坐标），`soc=100` 来自能源模型，`status=IDLE`
- 发目标点 `(70,10)`（world `7.0,1.0`）→ `NAVIGATING`，`planned_path` 64 点，位姿持续更新
- 行驶中 `POST /api/demo/obstacle` 等价调用 → `robot_reaction=REPLANNING`，1 s 内状态出现 `REPLANNING`，随后继续导航
- `gz model -m web_obs_1 -p` → `7 2.6 0.3 0 -0 0`，确认方块真进了 world（单位换算正确）
- 目标点执行完毕后 `status=IDLE`、停在 B 区附近 `(71.0, 11.2)`

## R5.2 自动对接抽象（`docking.py`）

对接按 `docs/project_scope.md` §1.3 抽象为标准接口，**不建模机械插拔失败**；`docking.evaluate()` 只判定平台侧处置：

| 结果 | 触发条件 | 事件 | 任务 | 通道 |
|------|----------|------|------|------|
| `NORMAL` | 机器人到对接点偏差 ≤ 0.35 m，且车辆在线 | `DOCK_OK` | `DOCKING→CHARGING` | 占用 |
| `RETRY` | 未到位、且重试次数 < 1 | 无（契约无此类型） | 保持 | 不占 |
| `SKIP` | 车辆 `OFFLINE`/`STALE`，或重试用尽 | `DOCK_FAIL` | `FAILED` | 保持 `EMPTY` |

- 对接点 = 本批第一辆车的车位；坐标系与引擎一致为**场景单位（分米）**，容差 `TOLERANCE_SCENE = 3.5`。
- 跳过车辆后，剩余车辆重新绑定 `CH1..CHn`，任务 `channel` 字段同步重排；整批跳过则清空批次、回 `IDLE`。
- 重试/跳过判定历史留在 `engine._dock_history`（最多 50 条），供验收取证。
- 测试：`python3 -m pytest tests/test_r52_docking.py -q`（18 项）。
- **真链路到位判定**（`ROBOT_SOURCE=ros2`）：`TO_ZONE` 不再靠定时器，改为
  ① `_enter("TO_ZONE")` 立即把场景坐标目标点发给 `/navigate_to_pose`；
  ② 每 tick 用 `/odom` 同步位姿，`距目标 ≤ 0.35 m 且 |v| ≤ 0.06 m/s` 才进 `DOCKING`；
  ③ 等 120 s 还没到位 → 进对接判定（`RETRY` 重新发目标 / 重试用尽 `SKIP`）；
  ④ 返基站同理（`RETURN` 发基站目标 + 到位判定，超时 150 s）。
  位姿只在真链路下由 `/odom` 驱动，Mock 仍是等比插值，互不干扰。
- 验收脚本：`python3 backend/scripts/r52_live_check.py`（需 Gazebo + Nav2 已起），
  先把车开到 A 区门口，再让引擎按 `zone_focus="B"` 派往 B 区，输出 `results/r52_live_check.json`。
  2026-11-27 实跑：起点 (69.996, 40.003) → A 区门口到位 (21.46, 40.93) 用 32 s →
  引擎发 `(54,14)`（world 5.4,1.4）→ 60 s 时 `/odom` 到位 (52.37,14.95) → 进 `DOCKING` →
  偏差 0.16 m 判 `NORMAL` → 5 车 `DOCK_OK`、5 路 `CHARGING`（单路 t_total 173–406 s）。
- **已知项**：机器人移动能耗按"场景单位当米"计算（`campus_basic.yaml` 的
  `move_energy_per_100m_kwh=0.05`、触发器是场景分米），实测 90.7 单位只掉 0.94% SOC；
  按 10 单位/米换算后应约 0.09%——绝对值很小但口径需在 R2.3 复核时统一。

## R5.3 五路充电与连续任务

| 能力 | 实现 | 验证 |
|------|------|------|
| 连续 ≥3 批无人工确认 | `IDLE → _create_batch → TO_ZONE → DOCKING → CHARGING → DEPART → IDLE` 全自动循环 | `tests/test_r53_continuous.py`（Mock 倍速 60 连做 3 批、每批 5 路占满、同车不重复、批间通道回 `EMPTY`） |
| **跨区补位多站点** | `_build_stops()` 按停车区拆站点（先本区、其余按离机器人远近），`_go_stop()` 逐站发目标；每站只对接本站车辆，全部站点走完才开五路充电 | 实机：A 站 0.16 m、B 站 0.16 m、5 车 `DOCK_OK`、5 路 `CHARGING`（`results/r53_live_check.json`） |
| 对接重试不重复计数 | `_go_stop(reset_attempts=False)`：重发目标但保留 `_dock_attempts`，避免无限 RETRY | `tests/test_r52_docking.py::TestRealLinkArrival::test_timeout_retries_then_skips` |
| 低电返基站补能 | `can_dispatch` 储能不足 → `LOW_ENERGY` → `RETURN` → `RECHARGE`（3.5 kW/0.95 效率）→ 100% → `IDLE` | `SimulationEngine(robot_soc=25)` 演示口径：`LOW_ENERGY → RETURN_BASE → RECHARGE_DONE` 全链路 |
| 演示口径（低电） | `SimulationEngine(robot_soc=25)` 可覆盖初始 SOC；默认场景仍从 yaml 的 `initial_soc=100` 起 | 默认场景跑满 30 车也只掉到约 63%，故低电路径必须用该口径演示 |

真链路验收脚本（需 Gazebo + Nav2 已起）：
```bash
source /opt/ros/humble/setup.bash
python3 backend/scripts/r53_live_check.py      # 输出 results/r53_live_check.json
```
2026-11-27 实跑：起点基站 `(70.00, 40.00)` → A 区站点 `(29,17)`=world `(2.9,1.7)` **34 s** 到位
（偏差 **0.16 m**、`NORMAL`，A12/A09/A05/A02 四车 `DOCK_OK`）→ 自动续发 B 区站点 `(86,14)`=world `(8.6,1.4)`
**75 s** 到位（偏差 **0.16 m**、`NORMAL`，B10 `DOCK_OK`）→ **5 路 `CHARGING`**。

- **未完成**：真链路连续 3 批实跑（单批充电 173–406 s 仿真秒，按实时算一轮约 10 min）；移动能耗单位（见上）待 R2.3 统一。

## 启动
```bash
# 依赖（隔离环境）
pip install fastapi uvicorn pydantic pytest httpx websockets pyyaml

# 启动服务
uvicorn backend.main:app --reload --host 0.0.0.0 --port 8000
# 打开 http://localhost:8000/docs 看 Swagger
```

## 快速验证闭环
```bash
# 1. 启动
curl -X POST http://localhost:8000/api/simulation/start -H "Content-Type: application/json" -d '{"speed":60,"seed":20261118}'
# 2. 等几秒，看任务/事件
curl http://localhost:8000/api/tasks
curl http://localhost:8000/api/events
# 3. 看机器人
curl http://localhost:8000/api/robot
```

## 测试
```bash
pytest tests/test_r12_mock.py -v
pytest tests/test_r51_robot_source.py -v   # R5.1：双源工厂 / 降级 / 单位换算 / 覆盖层接线
```
覆盖：场景加载、调度可复现、有效车辆过滤、能源公式、控制状态机、自动完成两批、五路独立充电、WS 帧契约、障碍重规划。

## 目录
- `config.py` — 场景 YAML 加载（数据驱动）
- `scheduler.py` — 调度打分 + 跨区补位 + 能源估算（R2.2/R2.3）
- `engine.py` — 仿真引擎：时钟 + MockRobot + 五路充电 + 事件（R5.1 增加真实源覆盖层）
- `robot_source.py` — R5.1：ROS 2 机器人源（/odom + /plan + 导航/注障），缺失时降级 Mock
- `main.py` — FastAPI 端点 + WS

## 已知问题 / 未完成（按任务卡诚实记录）
1. **对接重试/失败跳过**（R5.2）：当前 Mock 全部对接成功；重试与连续失败跳过逻辑留到 P5 集成阶段。
2. **真实 MQTT 车辆遥测**（R2.1）：当前车辆数据从 YAML 加载，周期上报与离线/过期模拟在 R2.1 实现（Paho 参考见 `refs/paho.mqtt.python`）。
3. **车辆电量方向**：Mock 中车辆 SOC 单调上升至 80%（充电需求），未模拟车辆行驶耗电（车辆不自动驾驶，符合冻结边界）。
4. **仿真时间压缩**：`SIM_SEC_PER_TICK=0.5`（1x 时每 100ms tick 推进 0.5 仿真秒），为让答辩演示可在数秒内跑完；倍速 60x 下更快。此为仿真假设，可配置。
5. **WS 车辆轮转**：每 tick 推 5 辆，按 tick 轮转覆盖 30 辆；前端若需每辆高频刷新可调整。

## 仿真标注
所有 HTTP 响应含 `"simulation": true`，事件消息含「（仿真数据）」字样，符合方案"仿真数据必须明确标注"的冻结边界。
