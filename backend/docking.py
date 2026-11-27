"""R5.2 自动对接抽象：正常 / 重试 / 跳过三种结果。

范围边界（`docs/project_scope.md` §1.3、§3.2）：对接被抽象为「标准化自动对接接口」，
**不建模机械插拔失败**。因此这里判定的是"平台侧对对接结果的处置"，而不是硬件故障：

- `NORMAL`：机器人已到批次对接点（偏差 ≤ 0.35 m）且车辆在线 → 进入充电
- `RETRY` ：车辆在线、但机器人没到对接点 → 重新导航到车位（默认最多重试 1 次）
- `SKIP`  ：车辆离线 / 数据过期（STALE），或重试次数用尽 → 该车本批不充电

事件映射（契约 `contracts/api.md:274` 只固定了 `DOCK_OK` / `DOCK_FAIL`，据此**不新增事件类型**）：

| 结果 | 事件 | 任务状态 | 通道 |
|------|------|----------|------|
| NORMAL | `DOCK_OK` | `DOCKING` → `CHARGING` | 占用 |
| RETRY | 无（下一轮再判） | 保持 `PENDING/NAVIGATING` | 不占 |
| SKIP | `DOCK_FAIL` | `FAILED` | 保持 `EMPTY` |

坐标系：本模块与引擎一致使用**场景坐标（分米）**，因此 `TOLERANCE_SCENE = 3.5`（= 0.35 m × 10）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple

TOLERANCE_SCENE = 3.5   # 场景单位（分米），= 0.35 m
MAX_RETRIES = 1         # 允许的额外重试次数

NORMAL = "NORMAL"
RETRY = "RETRY"
SKIP = "SKIP"

# 车辆视角里不可用的两种状态（契约 api.md:153）
UNAVAILABLE = ("OFFLINE", "STALE")


@dataclass(frozen=True)
class DockingVerdict:
    """一次对接判定的结果。"""
    outcome: str                     # NORMAL / RETRY / SKIP
    reason: str
    dockable: List[str] = field(default_factory=list)   # 可进入充电的车辆
    skipped: List[str] = field(default_factory=list)    # 本批跳过的车辆
    attempts: int = 0                # 本次判定前已发生的重试次数

    @property
    def has_dockable(self) -> bool:
        return bool(self.dockable)


def _distance(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def is_available(vehicle: Dict) -> bool:
    """车辆是否还能对接：在线、非过期、状态未被判离线。"""
    if not vehicle:
        return False
    if not vehicle.get("online", True):
        return False
    if vehicle.get("stale", False):
        return False
    return vehicle.get("status") not in UNAVAILABLE


def evaluate(batch: Sequence[str],
             vehicles: Dict[str, dict],
             robot_pos: Tuple[float, float],
             anchor: Tuple[float, float] | None,
             attempts: int = 0,
             tolerance: float = TOLERANCE_SCENE,
             max_retries: int = MAX_RETRIES) -> DockingVerdict:
    """判定本批对接结果。

    anchor = 批次对接点（本批第一辆车的车位）。为 None 时退化为"机器人当前位置即锚点"，
    这样纯 Mock（机器人被插值到车位）永远判 NORMAL，不影响既有闭环测试。
    """
    batch = [vid for vid in batch if vid in vehicles]
    if not batch:
        return DockingVerdict(SKIP, "本批没有可对接车辆", [], [], attempts)

    # 1) 逐车过滤：离线/过期直接跳过，其余进入站位判定
    available = [vid for vid in batch if is_available(vehicles[vid])]
    unavailable = [vid for vid in batch if vid not in available]

    if not available:
        return DockingVerdict(
            SKIP, "本批车辆全部离线或数据过期", [], unavailable, attempts)

    # 2) 站位判定（对接点与机器人位置，场景单位）
    ref = anchor if anchor is not None else robot_pos
    offset = _distance(robot_pos, ref)
    if offset <= tolerance:
        return DockingVerdict(
            NORMAL,
            "机器人到位（偏差 %.2f m）" % (offset / 10.0),
            available, unavailable, attempts)

    # 3) 没到位：还有重试就 RETRY，否则整批跳过
    if attempts < max_retries:
        return DockingVerdict(
            RETRY,
            "机器人未到车位（偏差 %.2f m，第 %d 次重试）" % (offset / 10.0, attempts + 1),
            [], [], attempts)

    return DockingVerdict(
        SKIP,
        "重试 %d 次仍未到车位（偏差 %.2f m）" % (attempts, offset / 10.0),
        [], list(batch), attempts)
