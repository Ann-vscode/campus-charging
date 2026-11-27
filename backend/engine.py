"""仿真引擎：仿真时钟 + MockRobot 状态机 + 五路充电 + 事件日志（R1.2 核心）。

- 后端是唯一仿真时钟源（api.md 第 2 节）。
- MockRobot 依次经过 IDLE→NAVIGATING→DOCKING→CHARGING→离开→RETURNING→RECHARGING。
- 所有数据为仿真数据。
"""
from __future__ import annotations

import math
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional

from .config import Scene, Vehicle, load_scenario
from . import docking
from . import scheduler as sch

UTC_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"
_PLATFORM_BUSY = {"SELECTED", "DOCKING", "CHARGING", "CHARGED"}


def now_iso() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime(UTC_FMT)[:-3] + "Z"


@dataclass
class Channel:
    id: str
    state: str = "EMPTY"          # EMPTY/CONNECTING/CHARGING/DONE/FAULT
    vehicle_id: Optional[str] = None
    progress: float = 0.0
    e_need: float = 0.0
    t_total: float = 0.0         # 充电总时长（仿真秒）
    t_elapsed: float = 0.0


@dataclass
class Task:
    task_id: str
    batch_id: str
    vehicle_id: str
    zone: str
    channel: int
    status: str = "PENDING"      # PENDING/NAVIGATING/DOCKING/CHARGING/COMPLETED/FAILED
    progress: float = 0.0
    created_at: str = ""
    updated_at: str = ""


@dataclass
class Robot:
    robot_id: str
    x: float
    y: float
    heading: float = 0.0
    speed: float = 0.0
    soc: float = 100.0
    status: str = "IDLE"
    planned_path: List[list] = field(default_factory=list)
    traveled_path: List[list] = field(default_factory=list)


class SimulationEngine:
    def __init__(self, scene: Optional[Scene] = None, robot_soc: Optional[float] = None):
        self.scene = scene or load_scenario()
        self._lock = threading.RLock()
        self._subscribers: set = set()   # asyncio Queue 集合（在 main 中注册）
        self.robot_source = None         # R5.1：None / MockRobotSource / Ros2RobotSource
        # 仅用于演示/验收：覆盖机器人初始 SOC（默认取场景 yaml 的 robot.initial_soc）
        self._robot_soc_override = robot_soc
        self.reset(seed=self.scene.seed)

    # ---------- R5.1 真实机器人数据源 ----------
    def attach_robot_source(self, source) -> None:
        """挂上机器人数据源；`source.snapshot()` 返回 None 时继续用 Mock 状态机。"""
        self.robot_source = source

    def _robot_overlay(self) -> Optional[dict]:
        """真实 ROS 2 位姿覆盖层：只覆盖运动学字段，SOC 仍由能源模型给出。"""
        src = self.robot_source
        if src is None:
            return None
        try:
            snap = src.snapshot()
        except Exception:
            return None
        return snap or None

    def robot_view(self) -> dict:
        """`GET /api/robot` 用的机器人视图（契约字段不变，仅数值来源可切换）。"""
        with self._lock:
            view = asdict(self.robot)
            snap = self._robot_overlay()
            if snap:
                for k in ("x", "y", "heading", "speed", "status",
                          "planned_path", "traveled_path"):
                    if k in snap:
                        view[k] = snap[k]
            return view

    # ---------- 生命周期 ----------
    def reset(self, seed: Optional[int] = None):
        with self._lock:
            s = self.scene
            self.seed = seed if seed is not None else s.seed
            self.running = False
            self.paused = False
            self.speed = 1
            self.sim_time_ms = 0
            self.tick_no = 0
            self._task_seq = 0
            self._batch_seq = 0
            self._event_seq = 0
            self._obs_seq = 0
            self.events: deque = deque(maxlen=1000)
            self.tasks: List[Task] = []
            self.obstacles: List[dict] = []
            self.vehicles: Dict[str, dict] = {}
            for v in s.vehicles:
                self.vehicles[v.id] = {
                    "vehicle_id": v.id, "zone": v.zone, "slot": v.slot,
                    "x": v.x, "y": v.y, "soc": v.soc,
                    "status": sch.SCENE_TO_CONTRACT.get(v.status, "PARKED"),
                    "stale": v.status == "stale",
                    "online": v.online,
                    "timestamp": now_iso(),
                }
            self.robot = Robot(s.robot_id if hasattr(s, "robot_id") else "R01",
                               s.base[0], s.base[1],
                               soc=(self._robot_soc_override if self._robot_soc_override is not None
                                    else s.robot_initial_soc))
            self.channels: List[Channel] = [
                Channel(id=cid) for cid in s.channel_ids
            ]
            # MockRobot 运行状态
            self._phase = "IDLE"           # IDLE/TO_ZONE/DOCKING/CHARGING/DEPART/RETURN/RECHARGE
            self._phase_t = 0.0
            self._phase_dur = 0.0
            self._phase_wall = time.monotonic()   # 真链路用的挂钟起点
            self._active_batch: List[str] = []
            self._batch_zone: Optional[str] = None
            self._need_recharge = False
            # 演示/验收用：强制指定本批目标区（None = 按"离机器人最近的区"自动选）
            self.zone_focus: Optional[str] = None
            # R5.2：对接站位与重试计数（场景坐标/分米）
            self._dock_attempts = 0
            self._dock_anchor = (s.base[0], s.base[1])
            self._last_docking: Optional[dict] = None
            self._dock_history: deque = deque(maxlen=50)
            # R5.3：本批站点队列（跨区批次多站点依次对接）
            self._stops: List[dict] = []
            self._stop_idx = 0
            self._docked: List[str] = []

    def upsert_vehicle_telemetry(self, payload: dict) -> bool:
        """写入一条 MQTT 车辆遥测（R2.1）。未知 vehicle_id 返回 False。

        平台正在服务的车辆（SELECTED/DOCKING/CHARGING/CHARGED）只刷新时间戳，
        不用上报值覆盖 soc —— 此时平台侧充电结果是权威，避免双写互相覆盖。
        OFFLINE/STALE 原样写入，供调度器 is_effective 过滤。
        """
        with self._lock:
            vid = payload.get("vehicle_id")
            if vid is None or vid not in self.vehicles:
                return False
            v = self.vehicles[vid]
            st = payload["status"]
            v["timestamp"] = payload["timestamp"]
            if v["status"] in _PLATFORM_BUSY and st == "PARKED":
                return True  # 平台服务中，忽略车辆侧陈旧 soc
            v["soc"] = float(payload["soc"])
            v["x"] = float(payload["x"])
            v["y"] = float(payload["y"])
            v["stale"] = bool(payload["stale"])
            v["status"] = st
            v["online"] = st != "OFFLINE"
            return True

    def start(self, speed: int = 1, seed: Optional[int] = None):
        with self._lock:
            if self.running:
                return False, 4001            # INVALID_STATE
            if seed is not None:
                self.reset(seed=seed)
            self.speed = speed if speed in self.scene.speed_options else 1
            self.running = True
            self.paused = False
            self._emit("SIM_STARTED", message="仿真已启动（仿真数据）")
            return True, 0

    def pause(self):
        with self._lock:
            if not self.running:
                return False, 5001            # SIM_NOT_RUNNING
            if self.paused:
                return False, 4001            # INVALID_STATE
            self.paused = True
            self._emit("SIM_PAUSED", message="仿真已暂停（仿真数据）")
            return True, 0

    def resume(self):
        with self._lock:
            if not self.running:
                return False, 5001            # SIM_NOT_RUNNING
            if not self.paused:
                return False, 4001            # INVALID_STATE
            self.paused = False
            self._emit("SIM_RESUMED", message="仿真已恢复（仿真数据）")
            return True, 0

    def set_speed(self, speed: int):
        with self._lock:
            if speed not in self.scene.speed_options:
                return False, 4005            # INVALID_SPEED
            self.speed = speed
            self._emit("SPEED_CHANGED", message=f"倍速切换为 {speed}x（仿真数据）")
            return True, 0

    # ---------- 事件 ----------
    def _emit(self, event_type: str, batch_id: str = "", vehicle_id: str = "", message: str = ""):
        self._event_seq += 1
        ev = {
            "event_id": f"E-{self._event_seq:06d}",
            "type": event_type,
            "batch_id": batch_id,
            "vehicle_id": vehicle_id,
            "message": message or f"{event_type}（仿真数据）",
            "timestamp": now_iso(),
        }
        self.events.append(ev)

    # ---------- 时钟推进（由后台任务每 100ms 调用） ----------
    BASE_TICK_MS = 100            # 10 Hz，倍速不改变频率
    SIM_SEC_PER_TICK = 0.5        # 1x 时每 tick 推进的仿真秒（仿真假设）

    def tick(self) -> Optional[dict]:
        with self._lock:
            self.tick_no += 1
            dt_sim = self.SIM_SEC_PER_TICK * self.speed
            if self.running and not self.paused:
                self.sim_time_ms += int(dt_sim * 1000)
                self._advance(dt_sim)
            return self.frame()

    def _advance(self, dt: float):
        """推进状态机与五路充电。

        真链路（`ROBOT_SOURCE=ros2`）下位姿来自 `/odom`，相位推进改为"按实际到位/超时"判定；
        Mock 链路仍是原来的等比插值。两条路共用后面的 DOCKING / CHARGING / DEPART / RECHARGE 逻辑。
        """
        s = self.scene
        r = self.robot
        real = self._real_active()
        if real:
            self._sync_from_source()       # 先把 /odom 同步进引擎，扣能也按真实位移算
        ph = self._phase

        if ph == "IDLE":
            self._create_batch()
            return

        elif ph == "TO_ZONE":
            self._phase_t += dt
            if real:
                # 真链路：等 Nav2 真到位（0.35 m 内且已停稳），超时则交给对接判定去 RETRY/SKIP
                if self._arrived(self._dock_anchor):
                    self._enter("DOCKING", duration=self.DOCK_SETTLE_S,
                                message="机器人已到位（/odom 确认），开始对接（仿真数据）")
                elif self._phase_elapsed > self.ARRIVE_TIMEOUT_S:
                    self._enter("DOCKING", duration=self.DOCK_SETTLE_S,
                                message="到位等待超时，进入对接判定（仿真数据）")
                return
            r.speed = s_base_speed()
            frac = min(1.0, self._phase_t / max(0.001, self._phase_dur))
            old_x, old_y = r.x, r.y
            if r.planned_path and len(r.planned_path) >= 2:
                a, b = r.planned_path[0], r.planned_path[-1]
                r.x = a[0] + (b[0] - a[0]) * frac
                r.y = a[1] + (b[1] - a[1]) * frac
                r.heading = __import__("math").degrees(__import__("math").atan2(b[1]-a[1], b[0]-a[0]))
            # 移动扣能：按本 tick 实际位移积分（与倍速无关，R2.3 修复）
            self._consume_move_energy(old_x, old_y)
            if frac >= 1.0:
                r.speed = 0.0
                self._enter("DOCKING", duration=1.0, message="机器人到达，开始对接（仿真数据）")

        elif ph == "DOCKING":
            self._phase_t += dt
            if self._phase_elapsed >= self._phase_dur:
                # R5.2/R5.3 对接三态：正常 / 重试 / 跳过（详见 backend/docking.py）
                # 只判当前站点本站车辆；跨区批次走完所有站点后才开充电
                stop_batch = self._stops[self._stop_idx]["vids"] if self._stops else self._active_batch
                verdict = docking.evaluate(
                    batch=stop_batch, vehicles=self.vehicles,
                    robot_pos=(r.x, r.y), anchor=self._dock_anchor,
                    attempts=self._dock_attempts,
                )
                self._last_docking = {
                    "outcome": verdict.outcome, "reason": verdict.reason,
                    "dockable": list(verdict.dockable), "skipped": list(verdict.skipped),
                    "attempts": verdict.attempts,
                    "stop_zone": self._stops[self._stop_idx]["zone"] if self._stops else "",
                    "stop_index": self._stop_idx,
                }
                self._dock_history.append(dict(self._last_docking))
                if verdict.outcome == docking.RETRY:
                    # 重新导航回本站：不动车辆状态、不占通道（契约无 RETRY 事件类型）
                    self._dock_attempts += 1
                    self._go_stop(reset_attempts=False)
                    return
                # 先处置跳过的车：任务 FAILED + DOCK_FAIL，通道留空
                for vid in verdict.skipped:
                    t = self._find_task_by_vehicle(vid)
                    if t and t.status not in ("COMPLETED", "FAILED"):
                        t.status = "FAILED"
                        t.updated_at = now_iso()
                        self._emit("DOCK_FAIL", batch_id=t.batch_id, vehicle_id=vid,
                                   message=f"车辆 {vid} 对接跳过（{verdict.reason}）（仿真数据）")
                    v = self.vehicles.get(vid)
                    # 已选但被跳过的车回 PARKED；本来就 OFFLINE/STALE 的保持原状态
                    if v and v["status"] == "SELECTED":
                        v["status"] = "PARKED"
                # 本站正常对接的车辆：逐车 DOCK_OK，累计到 _docked
                for vid in verdict.dockable:
                    t = self._find_task_by_vehicle(vid)
                    if t and t.status in ("PENDING", "NAVIGATING"):
                        t.status = "DOCKING"
                        t.updated_at = now_iso()
                        self.vehicles[vid]["status"] = "DOCKING"
                        self._emit("DOCK_OK", batch_id=t.batch_id, vehicle_id=vid,
                                   message=f"车辆 {vid} 对接成功（{self._stops[self._stop_idx]['zone']} 区站点，仿真数据）")
                    self._docked.append(vid)
                # 还有下一站（跨区补位批次）就继续走；否则开五路充电
                if self._stop_idx + 1 < len(self._stops):
                    self._stop_idx += 1
                    self._go_stop()
                    return
                if not self._docked:
                    # 本批全部跳过：清空批次、释放通道、回待命
                    self._active_batch = []
                    self._stops = []
                    self._reset_channels()
                    self._enter("IDLE", message=f"本批对接全部跳过（{verdict.reason}）（仿真数据）")
                    return
                self._active_batch = list(self._docked)
                self._start_charging()
                self._enter("CHARGING", message="五路开始独立充电（仿真数据）")

        elif ph == "CHARGING":
            all_done = True
            p_bat = s.power_kw * (1 - s.transfer_loss)   # kW
            for ch in self.channels:
                if ch.state == "CHARGING":
                    all_done = False
                    ch.t_elapsed += dt
                    ch.progress = min(1.0, ch.t_elapsed / max(0.001, ch.t_total))
                    v = self.vehicles.get(ch.vehicle_id)
                    t = self._find_task_by_vehicle(ch.vehicle_id)
                    if v and t:
                        delivered_kwh = p_bat * (dt / 3600.0)
                        v["soc"] = min(s.target_soc, v["soc"] + delivered_kwh / s.vehicle_cap_kwh * 100)
                        t.progress = ch.progress
                        t.status = "CHARGING"
                        t.updated_at = now_iso()
                        # 机器人储能扣减（储能侧）
                        p_store = s.power_kw / s.charge_efficiency
                        self.robot.soc = max(
                            0.0,
                            self.robot.soc - (p_store * (dt / 3600.0)) / s.robot_capacity_kwh * 100,
                        )
                    if ch.progress >= 1.0:
                        ch.state = "DONE"
                        if v:
                            v["soc"] = s.target_soc
                            v["status"] = "CHARGED"
                        if t:
                            t.status = "COMPLETED"
                            t.progress = 1.0
                            t.updated_at = now_iso()
                        self._emit("CHARGE_DONE", batch_id=t.batch_id if t else "",
                                   vehicle_id=ch.vehicle_id,
                                   message=f"车辆 {ch.vehicle_id} 充电至目标 SOC {s.target_soc:.0f}%（仿真数据）")
            if all_done:
                self._enter("DEPART", duration=1.0, message="整批完成，机器人离开（仿真数据）")

        elif ph == "DEPART":
            self._phase_t += dt
            if self._phase_t >= self._phase_dur:
                for vid in self._active_batch:
                    v = self.vehicles.get(vid)
                    if v:
                        v["status"] = "CHARGED"
                    self._emit("VEHICLE_DEPARTED", vehicle_id=vid,
                               message=f"车辆 {vid} 已完成充电（仿真数据）")
                self._active_batch = []
                self._stops = []
                self._docked = []
                self._reset_channels()
                if self.robot.soc <= s.low_energy_threshold:
                    self._need_recharge = True
                    self._emit("LOW_ENERGY",
                               message=f"机器人储能 {self.robot.soc:.1f}% 低于阈值 "
                                       f"{s.low_energy_threshold:.0f}%，准备返基站（仿真数据）")
                if self._need_recharge:
                    self._enter("RETURN", message="电量偏低，返回基站（仿真数据）")
                else:
                    self._enter("IDLE", message="返回待命，准备下一批（仿真数据）")

        elif ph == "RETURN":
            self._phase_t += dt
            if real:
                if self._arrived(s.base) or self._phase_elapsed > self.RETURN_TIMEOUT_S:
                    self._arrive_base()
                return
            r.speed = s_base_speed()
            frac = min(1.0, self._phase_t / max(0.001, self._phase_dur))
            old_x, old_y = r.x, r.y
            if r.planned_path and len(r.planned_path) >= 2:
                a, b = r.planned_path[0], r.planned_path[-1]
                r.x = a[0] + (b[0] - a[0]) * frac
                r.y = a[1] + (b[1] - a[1]) * frac
            # 移动扣能：按本 tick 实际位移积分（与倍速无关，R2.3 修复）
            self._consume_move_energy(old_x, old_y)
            if frac >= 1.0:
                r.speed = 0.0
                self._arrive_base()

        elif ph == "RECHARGE":
            self._phase_t += dt
            # 补能速率：3.5 kW / 效率，按容量折算
            p = s.power_kw / s.charge_efficiency
            self.robot.soc = min(100.0, self.robot.soc + (p * (dt / 3600.0)) / s.robot_capacity_kwh * 100)
            if self.robot.soc >= 99.5:
                self.robot.soc = 100.0
                self._need_recharge = False
                self._emit("RECHARGE_DONE", message="机器人补能完成（仿真数据）")
                self._enter("IDLE", message="补能完成，恢复待命（仿真数据）")

    # ---------- R5.2 真链路：/odom 到位判定 ----------
    ARRIVE_TOL = 3.5            # 场景单位（分米）= 0.35 m，与 docking.TOLERANCE_SCENE 一致
    ARRIVE_TIMEOUT_S = 120.0    # 等 Nav2 到位的挂钟超时（秒）
    RETURN_TIMEOUT_S = 150.0    # 返基站等待超时
    DOCK_SETTLE_S = 1.0         # 到位后停稳 1 s 再判对接
    GOAL_STOP_SPEED = 0.06      # m/s，低于此值才算"停稳"

    def _real_active(self) -> bool:
        src = self.robot_source
        return bool(src is not None and getattr(src, "active", False))

    @property
    def _phase_elapsed(self) -> float:
        """相位已历时：真链路按挂钟算，Mock 按仿真秒算（倍速才有效）。"""
        if self._real_active():
            return time.monotonic() - self._phase_wall
        return self._phase_t

    def _sync_from_source(self) -> bool:
        """把 `/odom` 位姿同步进引擎内部 robot，并按真实位移扣储能。"""
        snap = self._robot_overlay()
        if not snap:
            return False
        r = self.robot
        old = (r.x, r.y)
        r.x = float(snap.get("x", r.x))
        r.y = float(snap.get("y", r.y))
        r.heading = float(snap.get("heading", r.heading))
        r.speed = float(snap.get("speed", r.speed))
        if snap.get("planned_path"):
            r.planned_path = snap["planned_path"]
        if snap.get("traveled_path"):
            r.traveled_path = snap["traveled_path"]
        self._consume_move_energy(old[0], old[1])
        return True

    def _arrived(self, target) -> bool:
        """真链路到位判定：距目标 ≤ 0.35 m 且已停稳。无 /odom 数据时返回 False。"""
        if not self._real_active() or not self._robot_overlay():
            return False
        r = self.robot
        dist = sch.distance((r.x, r.y), (float(target[0]), float(target[1])))
        return dist <= self.ARRIVE_TOL and abs(r.speed) <= self.GOAL_STOP_SPEED

    def _send_goal_scene(self, target) -> bool:
        """把场景坐标（分米）的目标点交给 Nav2（源内部换回米）。"""
        src = self.robot_source
        if src is None or not getattr(src, "active", False):
            return False
        try:
            dx = float(target[0]) - self.robot.x
            dy = float(target[1]) - self.robot.y
            yaw = math.degrees(math.atan2(dy, dx)) if (dx or dy) else float(self.robot.heading)
            return bool(src.send_goal(float(target[0]), float(target[1]), yaw))
        except Exception:
            return False

    def _create_batch(self) -> bool:
        """选批次 → 建任务 → 定站点 → 前往第一站（真链路在这里发 Nav2 目标）。"""
        s = self.scene
        r = self.robot
        # 选取一个批次：优先机器人当前所在区/最近区；使用动态车辆视图
        nearest_zone = self._nearest_zone((r.x, r.y))
        batch = sch.select_batch(s, self.vehicles, (r.x, r.y), r.soc,
                                 zone_focus=nearest_zone)
        if not batch:
            return False
        if not sch.can_dispatch(s, batch, self.vehicles, (r.x, r.y), r.soc):
            self._need_recharge = True
            self._emit("LOW_ENERGY",
                       message=f"预计储能不足（机器人 {r.soc:.1f}%），先返回基站补能（仿真数据）")
            self._enter("RETURN", message="预计储能不足，先返回基站补能（仿真数据）")
            return False
        self._batch_seq += 1
        self._batch_zone = nearest_zone
        self._active_batch = list(batch)
        self._emit("BATCH_CREATED", batch_id=f"B-{self._batch_seq:04d}",
                   message=f"创建批次 B-{self._batch_seq:04d}，{len(batch)} 辆（仿真数据）")
        for i, vid in enumerate(batch):
            self._task_seq += 1
            tid = f"T-{self._task_seq:04d}"
            bid = f"B-{self._batch_seq:04d}"
            t = Task(tid, bid, vid, self.vehicles[vid]["zone"], i + 1,
                     status="PENDING", created_at=now_iso(), updated_at=now_iso())
            self.tasks.append(t)
            self.vehicles[vid]["status"] = "SELECTED"
            self._emit("TASK_ASSIGNED", batch_id=bid, vehicle_id=vid,
                       message=f"任务 {tid} 分配给机器人 R01（仿真数据）")
        # R5.3：跨区补位批次按区拆成多个站点，依次前往；每站只对接本站车辆
        self._stops = self._build_stops(batch)
        self._stop_idx = 0
        self._docked = []
        self._go_stop()
        return True

    def _zone_centers(self) -> Dict[str, tuple]:
        centers = {}
        for z in self.scene.zones:
            vs = [v for v in self.scene.vehicles if v.zone == z["id"]]
            if vs:
                centers[z["id"]] = (sum(v.x for v in vs) / len(vs), sum(v.y for v in vs) / len(vs))
        return centers

    def _build_stops(self, batch) -> List[dict]:
        """把一批车按停车区拆成站点：先本区，其余按离机器人远近排；每站锚点=本站首车车位。"""
        groups: Dict[str, List[str]] = {}
        for vid in batch:
            groups.setdefault(self.vehicles[vid]["zone"], []).append(vid)
        first = self.vehicles[batch[0]]["zone"]
        centers = self._zone_centers()
        order = [first] + sorted(
            (z for z in groups if z != first),
            key=lambda z: sch.distance((self.robot.x, self.robot.y), centers.get(z, (1e9, 1e9))),
        )
        stops = []
        for z in order:
            vids = groups[z]
            lead = self.vehicles[vids[0]]
            stops.append({"zone": z, "anchor": (lead["x"], lead["y"]), "vids": list(vids)})
        return stops

    def _go_stop(self, reset_attempts: bool = True):
        """前往当前站点；真链路在这里把该站点的场景坐标目标发给 Nav2。

        `reset_attempts=False` 用于对接重试：重发目标点但不能把重试计数清零，否则会无限重试。
        """
        if not self._stops:
            return
        stop = self._stops[self._stop_idx]
        self._dock_anchor = tuple(stop["anchor"])
        if reset_attempts:
            self._dock_attempts = 0
        msg = f"机器人前往 {stop['zone']} 区站点（第 {self._stop_idx + 1}/{len(self._stops)} 站，仿真数据）"
        if self._real_active():
            self._enter("TO_ZONE", message=msg)
        else:
            r = self.robot
            r.planned_path = [[r.x, r.y], [self._dock_anchor[0], self._dock_anchor[1]]]
            self._enter("TO_ZONE", duration=self._path_len(r.planned_path) / s_base_speed(), message=msg)

    def _arrive_base(self):
        s = self.scene
        self._emit("RETURN_BASE", message="机器人到达基站（仿真数据）")
        if self.robot.soc <= s.low_energy_threshold or self._need_recharge:
            self._enter("RECHARGE", message="开始基站补能（仿真数据）")
        else:
            self._need_recharge = False
            self._enter("IDLE", message="返回待命（仿真数据）")

    def _enter(self, phase: str, duration: float = 0.0, message: str = ""):
        """状态迁移；message 仅作为可选的状态变更记录事件。

        真链路（ROS 2）下：进入导航相位时立即把场景坐标目标点发给 Nav2，
        返回相位则发基站目标点；相位推进由 `/odom` 到位/超时决定，不靠定时器。
        """
        self._phase = phase
        self._phase_t = 0.0
        self._phase_dur = duration
        self._phase_wall = time.monotonic()
        self.robot.status = {
            "IDLE": "IDLE", "TO_ZONE": "NAVIGATING", "DOCKING": "DOCKING",
            "CHARGING": "CHARGING", "DEPART": "NAVIGATING",
            "RETURN": "RETURNING", "RECHARGE": "RECHARGING",
        }.get(phase, phase)
        if self._real_active():
            if phase == "TO_ZONE":
                self._send_goal_scene(self._dock_anchor)
            elif phase == "RETURN":
                self._send_goal_scene(self.scene.base)

    def _start_charging(self):
        s = self.scene
        p_bat = s.power_kw * (1 - s.transfer_loss)
        for i, vid in enumerate(self._active_batch):
            if i >= len(self.channels):
                break
            ch = self.channels[i]
            v = self.vehicles[vid]
            e_need = (s.target_soc - v["soc"]) / 100 * s.vehicle_cap_kwh
            t_total = e_need / p_bat * 3600 if p_bat > 0 else 0
            ch.state = "CHARGING"
            ch.vehicle_id = vid
            ch.e_need = e_need
            ch.t_total = t_total
            ch.t_elapsed = 0.0
            ch.progress = 0.0
            t = self._find_task_by_vehicle(vid)
            if t:
                t.status = "CHARGING"
                t.channel = i + 1       # 跳过车辆后通道号重排，任务侧同步
                t.updated_at = now_iso()

    def _reset_channels(self):
        for ch in self.channels:
            ch.state = "EMPTY"
            ch.vehicle_id = None
            ch.e_need = 0.0
            ch.t_total = 0.0
            ch.t_elapsed = 0.0
            ch.progress = 0.0

    def _find_task_by_vehicle(self, vid: str) -> Optional[Task]:
        for t in reversed(self.tasks):
            if t.vehicle_id == vid and t.status not in ("COMPLETED", "FAILED"):
                return t
        return None

    def _nearest_zone(self, pos) -> str:
        if self.zone_focus:
            return self.zone_focus
        centers = self._zone_centers()
        return min(centers, key=lambda z: sch.distance(pos, centers[z])) if centers else "A"

    def _consume_move_energy(self, old_x: float, old_y: float):
        """按本 tick 的实际位移扣减机器人储能（R2.3 修复）。

        位移由插值后的位置差决定，而非 speed*dt —— 后者在高倍速下会越过终点
        仍按整段 dt 扣能，导致能耗随倍速放大、与契约 §2.2 的"按里程"模型不符。
        """
        s = self.scene
        r = self.robot
        import math
        moved = math.hypot(r.x - old_x, r.y - old_y)
        if moved <= 0:
            return
        r.soc = max(
            0.0,
            r.soc - (s.move_energy_per_100m * moved / 100) / s.robot_capacity_kwh * 100,
        )

    @staticmethod
    def _path_len(path) -> float:
        if len(path) < 2:
            return 0.0
        return sch.distance(tuple(path[0]), tuple(path[-1]))

    def inject_obstacle(self, x, y, radius, ttl_seconds):
        with self._lock:
            self._obs_seq += 1
            from datetime import datetime, timedelta, timezone
            exp = (datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)).strftime(UTC_FMT)[:-3] + "Z"
            obs = {
                "obstacle_id": f"O-{self._obs_seq:06d}", "x": x, "y": y,
                "radius": radius, "expires_at": exp,
            }
            self.obstacles.append(obs)
            self._emit("OBSTACLE_DETECTED", message=f"临时障碍 O-{self._obs_seq:06d} 已注入（仿真数据）")
            reaction = "IDLE"
            moving = self._phase == "TO_ZONE"
            snap = self._robot_overlay()
            if snap and snap.get("status") in ("NAVIGATING", "REPLANNING"):
                moving = True
            if moving:
                self._emit("REPLAN_TRIGGERED", message="检测到临时障碍，触发重新规划（仿真数据）")
                reaction = "REPLANNING"
            obs["robot_reaction"] = reaction

        # R5.1：真实链路下同时把方块放进 Gazebo（与 goal_panel 面板同一机制）
        src = self.robot_source
        if src is not None and getattr(src, "active", False):
            try:
                src.inject_obstacle(float(x), float(y), float(radius))
            except Exception:
                pass
        return obs

    # ---------- 快照 / WS 帧 ----------
    def frame(self) -> dict:
        with self._lock:
            r = self.robot
            robot_payload = {
                "robot_id": r.robot_id, "x": round(r.x, 3), "y": round(r.y, 3),
                "heading": round(r.heading, 2), "speed": round(r.speed, 3),
                "soc": round(r.soc, 2), "status": r.status,
                "planned_path": r.planned_path, "traveled_path": r.traveled_path,
                "timestamp": now_iso(),
            }
            snap = self._robot_overlay()
            if snap:
                for k in ("x", "y", "heading", "speed", "status",
                          "planned_path", "traveled_path"):
                    if k in snap:
                        robot_payload[k] = snap[k]
            msgs = [{"type": "RobotTelemetry", "payload": robot_payload}]
            # 每帧推 5 辆，按帧序号轮转，覆盖全部 30 辆
            self._frame_seq = getattr(self, "_frame_seq", 0) + 1
            all_v = list(self.vehicles.values())
            n = len(all_v)
            offset = (self._frame_seq * 5) % n if n else 0
            for i in range(min(5, n)):
                v = all_v[(offset + i) % n]
                msgs.append({
                    "type": "VehicleTelemetry",
                    "payload": {k: v[k] for k in
                                ("vehicle_id", "zone", "slot", "x", "y", "soc", "status", "stale", "timestamp")},
                })
            recent = list(self.events)[-5:]
            for ev in recent:
                msgs.append({"type": "TaskEvent", "payload": ev})
            return {
                "type": "tick", "simulation": True, "timestamp": now_iso(),
                "tick": self.tick_no,
                "clock": {"sim_time": now_iso(), "speed": self.speed,
                          "state": "RUNNING" if self.running and not self.paused
                          else "PAUSED" if self.paused else "IDLE"},
                "messages": msgs,
            }

    def snapshot(self) -> dict:
        with self._lock:
            robot = asdict(self.robot)
            snap = self._robot_overlay()
            if snap:
                for k in ("x", "y", "heading", "speed", "status",
                          "planned_path", "traveled_path"):
                    if k in snap:
                        robot[k] = snap[k]
            return {
                "type": "snapshot", "simulation": True, "timestamp": now_iso(),
                "vehicles": list(self.vehicles.values()),
                "robot": robot,
                "tasks": [asdict(t) for t in self.tasks],
                "events": list(self.events),
            }

    def scenario_data(self) -> dict:
        s = self.scene
        return {
            "scenario_id": s.scenario_id, "name": s.name, "version": s.version,
            "clock": {"source": "backend", "speed": self.speed,
                      "sim_time": now_iso(),
                      "running": self.running and not self.paused,
                      "state": "RUNNING" if self.running and not self.paused
                      else "PAUSED" if self.paused else "IDLE"},
            "zones": [z["id"] for z in s.zones],
            "vehicles": {"total": len(s.vehicles),
                         "by_zone": {z["id"]: sum(1 for v in s.vehicles if v.zone == z["id"])
                                     for z in s.zones}},
            "robot": {"robot_id": "R01", "battery_capacity_kwh": s.robot_capacity_kwh},
            "charging_channels": s.channels,
            "seed": self.seed,
        }


def s_base_speed() -> float:
    """机器人仿真移动速度（单位/仿真秒），仿真假设。"""
    return 3.0
