# 进度看板 — 校园共享电动车移动集群充电仿真系统

> **当前状态：P5 全系统集成进行中（R5.1 Nav2 接入：后端侧已完成并实机验证，待全栈 + 前端端到端联调）**
> 更新时间：**2026-11-27** ｜ 维护人：协调层（阿岚）｜各 agent PR 合入后同步更新

> 编号体系以原方案 docx 为准（P0–P8 / R0.1–R8.2）。请勿自造 R 编号——一个 R 对应一个 Issue + 一个分支 + 一个 PR。

---

## 状态总览

| 状态 | 数量 | 说明 |
|------|------|------|
| 已完成 | 15 | R0.1/R0.2/R1.1（契约冻结）+ 仓库骨架 + **R1.2 后端 Mock** + **R1.3 前端** + **R2.1 遥测** + **R2.2 调度器** + **R2.3 能源模型** + **R3.1 Gazebo 场景** + **R3.2 Nav2 导航** + **R3.3 动态路障重规划** + **R4.1 实时地图** + **R4.2 任务与五路通道面板** + **R4.3 演示控制与日志导出** + **R5.2 自动对接抽象** |
| 进行中 | 2 | **R5.1 Nav2 接入**：后端 `robot_source.py` 已完成并实机验证，剩全栈 + 前端联调；**R5.3 五路充电与连续任务**：Mock 连续 3 批、跨区多站点、低电返基站均已验证，剩真链路连续 3 批实跑 |
| 待认领 | 0 | — |
| 未开始 | 8 | R6.x / R7.x / R8.x 待排期 |

> 2026-11-19 验证：全量 pytest **72/72 PASS**（R1.2 14 + R2.1 17 + R2.2 27 + R2.3 14）；R3.1 Gazebo headless 实测机器人成功 spawn、/cmd_vel /odom /scan /imu 话题齐全、无致命错误；修复能源模型倍速偏差 bug（按实际位移积分，能耗与倍速无关）。WSL2+ROS2 Humble 已可由助手侧直接调用。

> 2026-11-20 验证：R3.2 三区各 3 次共 **9/9 到达**（最大误差 0.191 m）；R3.3 两组验收——绕障 **3/3 到达**（最小体表间隙 0.08 m、无碰撞）、完全阻断 **0/2 到达**（规划器持续 `failed to create plan`，作为无解证据）；另加可点面板手动放路障，出发前放置→基站到 B 区绕行 0.182 m 到达、间隙 0.93 m。**口径边界：R3.3 为"静态插入路障"，尚不含移动障碍；A/B 线尚未打通，"自动充电"仍属 R5.1。**

> 2026-11-27 验证（P4 前端）：`npm run build`（tsc --noEmit + vite build）PASS；无头浏览器 CDP 实测「启动系统 → 点击地图放置临时路障 → 导出 CSV/JSON」全链路通过——地图点击场景坐标 (60,25) 回传 (59.9,24.9)（误差 0.1 m，仅点位取整）、地图渲染 1 个临时路障、两条事件（障碍检测/触发重规划）带真实坐标、CSV（UTF-8 BOM，10 列，含「数据性质=仿真模式·模拟车辆数据」）与 JSON（meta+events，可被解析）均落地成功；截图 `D:\WSL\r43_ui.png`、`r43_ui_events.png`。**口径边界：前端仍跑内置 Mock，尚未接入真实后端/ROS 2（属 R5.1）；界面「临时路障」是 Mock 事件 + 图形，不代表导航器真实重规划。**

> 2026-11-27 验证（R5.1 后端侧）：`backend/robot_source.py` 接入真实 ROS 2，**不改契约**（仍走 `GET /api/robot` 与 WS `RobotTelemetry`）。WSL2 实跑 Gazebo 11 + Nav2 Humble：`ROBOT_SOURCE=ros2` 后 `/api/robot` 返回 `(69.995, 40.003)`（场景分米，SOC 仍取后端能源模型 100）、发目标 `(70,10)` → `NAVIGATING`、`planned_path` 64 点、位姿逐帧更新；行驶中注入路障 → `robot_reaction=REPLANNING` 且 1 s 内状态显示 `REPLANNING`，`gz model -m web_obs_1 -p` 返回 `7 2.6 0.3` 证明方块真进了 world；到达后 `IDLE`、停在 `(71.0, 11.2)`。单位口径：场景/前端是**分米**、ROS 是**米**，`SCENE_UNITS_PER_METER=10` 统一换算（此前若直接透传会把机器人画偏 10 倍，已修）。降级：`rclpy` 缺失 / `/odom` 6 s 无数据 / 初始化失败 → 自动回 MockRobot 并打印原因。单测 `tests/test_r51_robot_source.py` **17/17 PASS**（双源工厂、降级、单位换算、覆盖层不覆盖 SOC、REPLANNING 优先级）。**未完成：FastAPI 全栈 + 前端 `VITE_USE_MOCK=false` 联动（WSL 系统 Python 缺 fastapi/uvicorn，需装隔离 venv 后验证）**

> 2026-11-27 网页 Mock 功能核对 + R5.2 起步：新增 `docs/frontend_mock_audit.md`，逐项盘点网页 Mock 的 **12 类功能 / 14 条可观察效果**（30 车种子数据、15 步剧本、7 状态车辆、6 状态机器人、地图 9 种渲染要素、Mock 点图放路障、5 路通道派生、12 类事件、CSV/JSON 导出、双数据源），并与面板真链路逐条对照：**13 条可覆盖**；**1 条不做**（倍速 1x/10x/60x——Gazebo 是物理实时，属 Mock 时钟产物）；**2 条改等价形式**（30 车位小地图改按区聚合、CSV 导出改由面板写 `results/` 文件）。R5.2 起步：`backend/docking.py` 实现对接三态（`NORMAL` 到位 ≤0.35 m / `RETRY` 未到位且有余量 / `SKIP` 离线·过期·重试耗尽），引擎接入——跳过车辆记 `DOCK_FAIL` + 任务 `FAILED`、通道号随剩余车辆重排、整批跳过则清空批次回 `IDLE`；另补契约已有的 `LOW_ENERGY` 事件。`tests/test_r52_docking.py` **14/14 PASS**，全项目 **86 passed**（不含因缺 paho-mqtt 被跳过的 MQTT 用例）。**剩余**：真链路以 `/odom` 实际到位触发 `DOCKING`（当前用引擎内部坐标）。

> 2026-11-27 验证（R5.3 阶段一）：`tests/test_r53_continuous.py` 在 Mock 倍速 60 下确认**连做 3 批无人工确认**、每批占满 5 路、同车不重复派单、批间通道释放回 `EMPTY`；同时暴露两个待解项：① 批次会按契约跨区补位（`nearest_zone_if_short`），但引擎把混区批次当一次对接——用例 `test_each_batch_covers_single_zone` 以 `xfail` 记着这个缺口，R5.3 要改"按区多站点"；② 默认 30 车场景机器人 SOC 只掉到约 63%，到不了 20% 的 `RECHARGE` 阈值，返基站补能这条路径需要演示口径（调低初始 SOC 或加演示场景）。

> 2026-11-27 验证（R5.2 真链路）：Gazebo 11 + Nav2 Humble 实跑 `backend/scripts/r52_live_check.py`——`/odom` 首帧 (69.996, 40.003) → 32 s 开到 A 区门口 (21.46, 40.93)（偏差 0.17 m）→ 引擎按 `zone_focus=B` 建批次 B-0001（B06/B10/B03/B02/B09）并发目标 `(54,14)`=world 5.4,1.4 → 60 s 由 `/odom` 判到位 (52.37, 14.95) → `DOCKING` → 偏差 **0.16 m** 判 `NORMAL` → **5 车 DOCK_OK、5 路 CHARGING**（单路 t_total 173–406 s）。证据 `results/r52_live_check.json`（时间线/事件/对接判定/通道）。**边界**：只验证到"开始充电"，充到 80% 按 3.5 kW 需 173–406 s 仿真秒，连续批次属 R5.3；机器人移动能耗仍按场景单位当米计（90.7 单位掉 0.94% SOC，按 10 单位/米应约 0.09%），绝对值小但 R2.3 复核时统一。

> 2026-11-27 验证（R5.3 多站点）：引擎改为**按区拆站点**（`_build_stops` / `_go_stop` / `_docked`）：跨区补位批次依次前往 A、B 两个站点，每站只对接本站车辆；对接重试用 `_go_stop(reset_attempts=False)` 重发目标但不清零重试计数（否则会无限重试）。实机（Gazebo 11 + Nav2 Humble）跑 `backend/scripts/r53_live_check.py`：起点基站 (70.00, 40.00) → A 区站点目标 (29,17) = world (2.9, 1.7) → 34 s 由 `/odom` 判到位（偏差 **0.16 m**、`NORMAL`、A12/A09/A05/A02 四车 `DOCK_OK`）→ 自动继续发 B 区站点 (86,14) = world (8.6, 1.4) → 75 s 到位（偏差 **0.16 m**、`NORMAL`、B10 `DOCK_OK`）→ **5 路 CHARGING**；证据 `results/r53_live_check.json`（站点 / 目标点 / 时间线 / 对接判定 / 通道）。低电返基站路径用 `SimulationEngine(robot_soc=25)` 演示口径验证 `LOW_ENERGY → RETURN_BASE → RECHARGE_DONE` 全链路（默认 100% 场景掉不到 20% 阈值，故用该演示口径）。单测全量 **94 passed**（不含缺 paho-mqtt 的 MQTT 用例）。**仍未做**：真链路连续 3 批实跑（单批充电 173–406 s 仿真秒）；移动能耗把场景单位当米计的 10× 偏差（R2.3 待统一）。

> 「点图放路障」有两套，别混为一谈（2026-11-27 澄清）：① **`robot_sim/scripts/goal_panel.py`（2026-11-20 已实现，真实链路）**——tkinter 面板小地图左键点击 → `/spawn_entity` 在 Gazebo 生成 0.5×0.5×0.6 m 方块 → Nav2 costmap 吃到 → 真实绕行；含右键撤销/清除全部、0.8 m 离车校验、0.65 m 间距校验、0.35 s 去抖、`/tmp/goal_panel.pid` 单实例锁、3 m 雷达虚线圈，实测终点误差 0.182 m / 最小间隙 0.93 m / 路径 5.1 m，见 `robot_sim/README.md` §2.3 与 `results/figs/ui_obstacle_demo.gif|png`。② **网页地图（2026-11-27 新增，Mock 链路）**——只在前端 Mock 状态里加图形与 `OBSTACLE_DETECTED`/`REPLAN_TRIGGERED` 事件，**不调用 `/spawn_entity`、不驱动 Nav2**，属 R4.3「路障」验收的前端侧实现。两套不要互相替代，答辩按对象区分措辞。

> 契约基线：`contracts/api.md` v1.0.0、`telemetry.json`、`state_machines.md`、`simulation_params.md` 已冻结。
> 变更须走 `[CONTRACT]` 变更 PR + 三轨评审（见 AGENTS.md）。

---

## 任务进度表（R0.1 → R8.2，权威编号）

| 任务号 | 任务名称 | 阶段 | 状态 | 负责人 agent | 依赖 | 备注 |
|--------|---------|------|------|-------------|------|------|
| R0.1 | 项目范围说明 | P0 | 已完成 | Kimi | 无 | `docs/project_scope.md`，冻结仿真边界 |
| R0.2 | 标准仿真场景 | P0 | 已完成 | Kimi | R0.1 | `scenarios/campus_basic.yaml`，30 车/A12 B10 C8 |
| R1.1 | 接口与状态机 | P1 | 已完成 | Kimi | R0.1,R0.2 | contracts 全套 v1.0.0 + 时钟/变更治理 |
| R1.2 | 后端 Mock 闭环 | P1 | 已完成 | 阿岚（主代理） | R1.1 | pytest 14/14 PASS；12 端点+WS+状态机+五路充电+能源模型；修复重复派单bug |
| R1.3 | 前端最小闭环 | P1 | 已完成 | 前端子代理 | R1.1 | React+TS+Vite 17 文件，Mock 模式可演示；tsc+vite build PASS；修复 Obstacle.r 类型错误 |
| R2.1 | 车辆遥测模拟器 | P2 | 已完成 | 阿岚（主代理） | R1.1 | Paho 二次开发；29/30 帧上报(A03离线)；契约校验；后端 MQTT 接入层；E2E 自检脚本 |
| R2.2 | 充电批次调度器 | P2 | 已完成 | 子代理验收 | R2.1 | 27 用例 PASS；可复现/权重/跨区补位/能源守门；见 R22_R23_ACCEPTANCE.md |
| R2.3 | 机器人能源模型 | P2 | 已完成 | 子代理验收+阿岚 | R2.2 | 14 用例 PASS；修复倍速能耗偏差（按实际位移积分） |
| R3.1 | Gazebo 场景与模型 | P3 | 已完成 | 机器人子代理 | R1.1 | campus.world(A/B/C区+5充电桩+基站)+自包含差速机器人+launch；WSL 实测 spawn 成功、4 话题齐全 |
| R3.2 | Nav2 点到点导航 | P3 | 已完成 | 机器人 agent | R3.1 | 三区各 3 次共 9/9 成功，最大到达误差 0.191 m；静态地图+costmap+RPP，里程计定位（未启用 AMCL）；见 results/r32_nav_trials.json |
| R3.3 | 动态路障与重规划 | P3 | 已完成 | 机器人 agent | R3.2 | 两组记录：绕障 3/3 到达（最小体表间隙 0.08 m，无碰撞，中途 34.7 次重规划）；完全阻断 0/2 到达（16 m 隔墙，规划器持续报 failed to create plan，无碰撞）；见 results/r33_obstacle_trials.json。另有可点面板手动放路障演示：出发前在 (7.0, 2.62) 放方块，基站→B 区绕行到达，误差 0.182 m、最小体表间隙 0.93 m、路径 5.1 m，见 results/figs/ui_obstacle_demo.gif / .png |
| R4.1 | 校园实时地图 | P4 | 已完成 | 前端 agent | R1.3 | SVG（viewBox 1460×500，10 px/m）：基站、A12/B10/C8 车位、车辆编号与电量填充色、状态描边、目标车白环、机器人三角朝向、已走/规划路径、静态与临时障碍、图例；点击地图可按场景坐标放临时路障 |
| R4.2 | 任务与五路充电面板 | P4 | 已完成 | 前端 agent | R4.1 | 任务面板（当前任务/5 目标车/机器人状态与电量/本批 x/5）；五路卡片固定 5 张、状态机各自独立渲染，单路故障只染红本卡（CH1–CH5 布局 1700px 以下缩字号防裁切） |
| R4.3 | 演示控制与日志 | P4 | 已完成 | 前端 agent | R4.1 | 启动/暂停/恢复/复位 + 1x/10x/60x + 添加临时路障（按状态禁用，无死按钮）；事件日志 17 类中文筛选、最新在上；**日志导出 CSV/JSON**（作业：CSV 带 BOM+「数据性质」列，JSON 带 meta），CDP 全链路实测见 `scripts/r43_ui_check.mjs` |
| R5.1 | Nav2 接入（含降级） | P5 | 进行中 | 机器人+后端 agent | R3.3,R1.2 | **后端侧已完成并实机验证**：`backend/robot_source.py` 用 `/odom`+`/plan` 填 `GET /api/robot`/WS 既有字段，`/navigate_to_pose` 发目标、`/spawn_entity` 插方块，`ROBOT_SOURCE=ros2` 开启，缺 rclpy/`/odom` 超时自动回 MockRobot；单位换算 10（场景分米↔ROS 米）；15 项单测 PASS；实测 `/api/robot` 返回 (69.995,40.003)、发 (70,10) 后 NAVIGATING+计划 64 点、注障后 1 s 内 REPLANNING、`gz model` 确认 `web_obs_1` 在 world (7,2.6)。**待办：FastAPI 全栈 + 前端 `VITE_USE_MOCK=false` 端到端联调（WSL 缺 fastapi/uvicorn）** |
| R5.2 | 自动对接抽象 | P5 | 已完成 | 机器人+后端 agent | R5.1,R2.3 | 正常/重试/跳过三种。`backend/docking.py`：到位（≤0.35 m）且在线→`NORMAL`；未到位且有余量→`RETRY`（不新增事件）；离线/过期/重试用尽→`SKIP`（`DOCK_FAIL`+任务 `FAILED`，其余通道照常充电），通道号随跳过重排。**真链路**：`TO_ZONE` 发 `/navigate_to_pose`，每 tick 用 `/odom` 同步位姿，0.35 m 内且停稳才进 `DOCKING`，120 s 不到位→`RETRY`/`SKIP`；返基站同理。18 项单测 + 实机脚本 `backend/scripts/r52_live_check.py`（A 区门口 → 派 B 区 → 60 s 到位 0.16 m → 5 车 DOCK_OK、5 路充电） |
| R5.3 | 五路充电与连续任务 | P5 | 进行中 | 后端 agent | R5.2 | **已完成**：Mock 倍速 60 连做 3 批、每批 5 路占满、同车不重复派单、批间通道回 `EMPTY`；**跨区补位多站点**（按区拆站、A→B 依次真实导航，实机 0.16 m/0.16 m、5 路充电，`results/r53_live_check.json`）；低电返基站 `LOW_ENERGY→RETURN_BASE→RECHARGE_DONE`（`SimulationEngine(robot_soc=25)` 演示口径）。**剩余**：① 真链路连续 3 批未实跑（单批充电 173–406 s 仿真秒）；② 移动能耗把场景单位当米用（10× 偏差）待 R2.3 统一 |
| R6.1 | 低压小车演示 | P6 | 未开始 | 实体 agent | R5.3（可选） | 不阻塞核心验收 |
| R6.2 | 五路 LED 演示板 | P6 | 未开始 | 实体 agent | R5.3 | 独立充电/完成/故障 |
| R6.3 | 实体接入前端 | P6 | 未开始 | 实体+前端 agent | R6.1,R4.3 | "仿真/实体"标识 |
| R7.1 | 系统测试 | P7 | 未开始 | 测试 agent | 各模块 | 纳入 CI |
| R7.2 | 实验数据图表 | P7 | 未开始 | 测试 agent | R7.1 | 输出至 `results/` |
| R7.3 | 批判性价值分析 | P7 | 未开始 | Kimi | R7.2 | 含成本/安全局限性 |
| R8.1 | 可复现交付 | P8 | 未开始 | Kimi+用户 | R7 | 一键启动 + README |
| R8.2 | 最终材料与答辩 | P8 | 未开始 | Kimi+用户 | R8.1 | 报告/PPT/90 秒脚本 |

---

## 阶段说明（权威，源自原方案）
- **P0** 冻结需求与场景｜**P1** 接口冻结与最小闭环｜**P2** 物联网与调度｜**P3** 机器人导航仿真
- **P4** 完整前端｜**P5** 全系统集成（三线汇合）｜**P6** 可选实体 Demo｜**P7** 测试与价值分析｜**P8** 冻结与答辩

## 更新约定
- 各 agent 每完成一个 R，PR 合入后由协调层更新状态与备注。
- 状态取值仅限：`未开始` / `待认领` / `进行中` / `已完成`。
- 依赖未完成的任务不得标记"进行中"；跨模块问题在每周三/日集成窗口统一处理。
- R 编号与依赖以原方案 docx 为准，禁止自造或改写。

*最后更新：2026-11-27（R4.1 / R4.2 / R4.3 已完成：点击地图放路障 + 日志 CSV/JSON 导出，CDP 实测通过）*
