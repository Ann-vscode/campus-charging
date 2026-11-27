"""R5.1 机器人数据源：ROS 2（Gazebo + Nav2）与 MockRobot 双源，带自动降级。

设计约束（`contracts/api.md` 已冻结，本次不改契约）：
- 不新增、不修改任何 REST 端点或字段；真实位姿只是填进既有 `RobotTelemetry` 字段；
- 位姿/朝向/速度/规划路径来自 `/odom`、`/plan`；状态由本模块按契约枚举派生；
- 电量 SOC 仍由后端能源模型给出（ROS 侧没有电池模型），本模块不覆盖 `soc`；
- `rclpy` 不可用或 `/odom` 超时无数据时自动降级为 Mock（R5.1“含降级”验收点）。

坐标系：地图与场景均为 16 m×8 m、原点在左下角、`map` 与 `odom` 恒等（R3.2 的静态
`map→odom` 变换），所以 `/odom` 的 (x, y) 可直接当作场景坐标使用。
"""
from __future__ import annotations

import logging
import math
import threading
import time
from typing import List, Optional, Sequence

logger = logging.getLogger("campus.robot_source")

ROBOT_ID = "R01"
STALE_TIMEOUT_S = 2.0          # 超过这么久没有 /odom 就判定为陈旧
REPLAN_HOLD_S = 1.5            # 注入路障后保持 REPLANNING 的时长（让前端看得见）
CONTRACT_STATUS = ("IDLE", "NAVIGATING", "REPLANNING", "DOCKING",
                   "CHARGING", "RETURNING", "RECHARGING", "FAULT")

# 场景/前端坐标是“分米级”（基线 (70,40) 对应 world 的 (7.0,4.0)），ROS/Gazebo 用米。
# 所有跨源数据必须过这个换算，否则前端会把机器人画偏 10 倍。
SCENE_UNITS_PER_METER = 10.0


# ---------------------------------------------------------------------------
# 纯函数（不依赖 ROS，便于单测）
# ---------------------------------------------------------------------------
def yaw_deg_from_quat(z: float, w: float) -> float:
    """平面运动只用四元数的 z/w 分量求偏航角，避免引入 numpy。

    返回 [0, 360) 度的朝向，与前端“三角形按 heading 旋转”的约定一致。
    """
    yaw = 2.0 * math.atan2(z, w)
    return round((math.degrees(yaw) + 360.0) % 360.0, 2)


def downsample_path(points: Sequence[Sequence[float]], max_points: int = 64) -> List[List[float]]:
    """把路径抽稀到 max_points 以内，保留首尾点（前端只用折线，不需要原始密度）。"""
    pts = [[round(float(p[0]), 3), round(float(p[1]), 3)] for p in points]
    if len(pts) <= max_points or max_points < 3:
        return pts
    step = (len(pts) - 1) / (max_points - 1)
    out = [pts[round(i * step)] for i in range(max_points - 1)]
    out.append(pts[-1])
    return out


def distance(a: Sequence[float], b: Sequence[float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def meters_to_scene(v: float) -> float:
    """ROS/Gazebo（米）→ 场景/前端（分米）。"""
    return round(float(v) * SCENE_UNITS_PER_METER, 3)


def scene_to_meters(v: float) -> float:
    """场景/前端（分米）→ ROS/Gazebo（米）。"""
    return round(float(v) / SCENE_UNITS_PER_METER, 4)


def path_meters_to_scene(points: Sequence[Sequence[float]]) -> List[List[float]]:
    return [[meters_to_scene(p[0]), meters_to_scene(p[1])] for p in points]


# ---------------------------------------------------------------------------
# 数据源接口
# ---------------------------------------------------------------------------
class MockRobotSource:
    """默认数据源：不覆盖任何字段，完全由后端 MockRobot 状态机产生。"""

    kind = "mock"
    active = False
    fallback_reason = ""

    def snapshot(self) -> Optional[dict]:
        return None

    def send_goal(self, x: float, y: float, yaw_deg: float = 0.0) -> bool:
        return False

    def inject_obstacle(self, x: float, y: float, radius: float = 0.5) -> bool:
        return False

    def diagnostics(self) -> dict:
        return {"kind": "mock", "active": False, "fallback_reason": self.fallback_reason}

    def shutdown(self) -> None:
        return None


class Ros2RobotSource:
    """真实数据源：订阅 /odom 与 /plan，动作接口发导航目标，服务接口插路障。

    线程模型：`start()` 里 `rclpy.init()` 并起一个 executor 线程持续 spin；
    FastAPI 线程只读 `snapshot()`（加锁），写操作通过 `call_async` 投递。
    """

    kind = "ros2"
    fallback_reason = ""

    def __init__(self, robot_id: str = ROBOT_ID, odom_topic: str = "/odom",
                 plan_topic: str = "/plan", stale_timeout: float = STALE_TIMEOUT_S):
        self.robot_id = robot_id
        self.odom_topic = odom_topic
        self.plan_topic = plan_topic
        self.stale_timeout = stale_timeout
        self._lock = threading.RLock()
        self._x = 0.0
        self._y = 0.0
        self._heading = 0.0
        self._speed = 0.0
        self._planned: List[List[float]] = []
        self._traveled: List[List[float]] = []
        self._last_odom_at: Optional[float] = None
        self._goal_active = False
        self._replanning_until = 0.0
        self._obstacle_seq = 0
        self._status_override: Optional[str] = None
        self._node = None
        self._executor = None
        self._thread: Optional[threading.Thread] = None
        self._started = False
        self._owns_context = False

    # ---------- 生命周期 ----------
    @property
    def active(self) -> bool:
        """是否真的接上了 ROS 2（引擎据此决定要不要往 Gazebo 插路障）。"""
        return self._started

    def start(self, wait_odom: float = 6.0) -> bool:
        """启动并等待第一帧 /odom；超时返回 False（由上层降级为 Mock）。"""
        try:
            import rclpy                                  # noqa: F401  (延迟导入便于降级)
            from rclpy.node import Node
            from rclpy.executors import SingleThreadedExecutor
        except Exception as e:                            # pragma: no cover - 无 ROS 环境
            self.fallback_reason = f"rclpy 不可用：{e}"
            logger.warning("R5.1 机器人源降级为 Mock：%s", self.fallback_reason)
            return False

        import rclpy
        from rclpy.node import Node
        from rclpy.executors import SingleThreadedExecutor
        from nav_msgs.msg import Odometry, Path
        from rclpy.qos import QoSProfile, ReliabilityPolicy, HistoryPolicy

        try:
            if not rclpy.ok():
                rclpy.init(args=None)
                self._owns_context = True
            self._node: Node = Node("campus_backend_robot_source")
            qos = QoSProfile(depth=10, history=HistoryPolicy.KEEP_LAST,
                             reliability=ReliabilityPolicy.BEST_EFFORT)
            self._node.create_subscription(Odometry, self.odom_topic, self._on_odom, qos)
            self._node.create_subscription(Path, self.plan_topic, self._on_plan, qos)

            self._executor = SingleThreadedExecutor()
            self._executor.add_node(self._node)
            self._thread = threading.Thread(target=self._spin, name="ros2-robot-spin", daemon=True)
            self._thread.start()
            self._started = True
        except Exception as e:                            # pragma: no cover - 环境缺 RMW 等
            self.fallback_reason = f"ROS 2 初始化失败：{e}"
            logger.warning("R5.1 机器人源降级为 Mock：%s", self.fallback_reason)
            self.shutdown()
            return False

        deadline = time.monotonic() + wait_odom
        while time.monotonic() < deadline:
            if self.snapshot() is not None:
                logger.info("R5.1 机器人源已切到 ROS 2（%s 首帧已到）", self.odom_topic)
                return True
            time.sleep(0.1)

        self.fallback_reason = f"{self.odom_topic} 在 {wait_odom:.0f}s 内没有数据（Nav2/Gazebo 未起？）"
        logger.warning("R5.1 机器人源降级为 Mock：%s", self.fallback_reason)
        self.shutdown()
        return False

    def _spin(self) -> None:
        try:
            self._executor.spin()
        except Exception as e:                            # pragma: no cover
            logger.error("ROS 2 spin 线程退出：%s", e)

    def shutdown(self) -> None:
        self._started = False
        try:
            if self._executor is not None:
                self._executor.shutdown()
        except Exception:
            pass
        # 先把 spin 线程收干净，再销毁节点、关上下文，否则解释器退出时会 core dump
        try:
            if self._thread is not None and self._thread.is_alive():
                self._thread.join(timeout=2.0)
        except Exception:
            pass
        try:
            if self._node is not None:
                self._node.destroy_node()
        except Exception:
            pass
        try:
            import rclpy
            # 只关闭自己 init 的上下文，避免影响同进程内其他 ROS 节点
            if self._owns_context and rclpy.ok():
                rclpy.shutdown()
        except Exception:
            pass
        self._node = None
        self._executor = None
        self._thread = None

    # ---------- 订阅回调 ----------
    def _on_odom(self, msg) -> None:
        q = msg.pose.pose.orientation
        # twist 是 base_link 系速度，直行时 linear.x 即前进速度（保留 m/s 口径）
        speed = float(msg.twist.twist.linear.x)
        pos = msg.pose.pose.position
        sx, sy = meters_to_scene(pos.x), meters_to_scene(pos.y)
        with self._lock:
            moved = (self._x, self._y) != (sx, sy)
            self._x = sx
            self._y = sy
            self._heading = yaw_deg_from_quat(q.z, q.w)
            self._speed = speed
            self._last_odom_at = time.monotonic()
            # 每移动 1 个场景单位（0.1 m）记一个轨迹点，避免噪声堆积
            if moved and (not self._traveled or distance(self._traveled[-1], (sx, sy)) >= 1.0):
                self._traveled.append([sx, sy])
                if len(self._traveled) > 600:
                    self._traveled = downsample_path(self._traveled, 300)

    def _on_plan(self, msg) -> None:
        pts = path_meters_to_scene([[p.pose.position.x, p.pose.position.y] for p in msg.poses])
        with self._lock:
            self._planned = downsample_path(pts, 64) if pts else []
            if self._goal_active and self._planned:
                self._status_override = "NAVIGATING"

    # ---------- 读取 ----------
    def snapshot(self) -> Optional[dict]:
        with self._lock:
            if self._last_odom_at is None:
                return None
            age = time.monotonic() - self._last_odom_at
            if age > self.stale_timeout:
                return None
            status = self._derive_status()
            return {
                "robot_id": self.robot_id,
                "x": round(self._x, 3), "y": round(self._y, 3),
                "heading": self._heading, "speed": round(self._speed, 3),
                "status": status,
                "planned_path": list(self._planned),
                "traveled_path": list(self._traveled[-300:]),
            }

    def _derive_status(self) -> str:
        # 重规划窗口优先：注入路障后即使 /plan 已经刷新，也要让前端看到 REPLANNING
        if time.monotonic() < self._replanning_until:
            return "REPLANNING"
        if self._status_override in CONTRACT_STATUS:
            override = self._status_override
            self._status_override = None
            return override
        if self._goal_active:
            return "NAVIGATING"
        if abs(self._speed) > 0.02:
            return "NAVIGATING"
        return "IDLE"

    # ---------- 写操作 ----------
    def send_goal(self, x: float, y: float, yaw_deg: float = 0.0) -> bool:
        """向 Nav2 的 `/navigate_to_pose` 发目标点；失败返回 False（不抛异常）。"""
        if not self._started or self._node is None:
            return False
        try:
            from rclpy.action import ActionClient
            from nav2_msgs.action import NavigateToPose
            import math as _m
        except Exception as e:                            # pragma: no cover
            logger.warning("发目标点失败（消息包缺失）：%s", e)
            return False

        if getattr(self, "_nav_client", None) is None:
            self._nav_client = ActionClient(self._node, NavigateToPose, "navigate_to_pose")
        if not self._nav_client.wait_for_server(timeout_sec=3.0):
            logger.warning("Nav2 `/navigate_to_pose` 不在线，目标点未发送")
            return False

        goal = NavigateToPose.Goal()
        goal.pose.header.frame_id = "map"
        # 入参是场景单位（分米），发给 Nav2 前换回米
        goal.pose.pose.position.x = scene_to_meters(x)
        goal.pose.pose.position.y = scene_to_meters(y)
        yaw = _m.radians(yaw_deg)
        goal.pose.pose.orientation.z = _m.sin(yaw / 2.0)
        goal.pose.pose.orientation.w = _m.cos(yaw / 2.0)

        with self._lock:
            self._goal_active = True
            self._status_override = "NAVIGATING"

        fut = self._nav_client.send_goal_async(goal, feedback_callback=self._on_feedback)
        fut.add_done_callback(self._on_goal_response)
        return True

    def _on_goal_response(self, future) -> None:
        try:
            handle = future.result()
            if not handle or not handle.accepted:
                with self._lock:
                    self._goal_active = False
                logger.warning("Nav2 拒绝了目标点")
                return
            handle.get_result_async().add_done_callback(self._on_result)
        except Exception as e:                            # pragma: no cover
            logger.warning("目标点响应异常：%s", e)
            with self._lock:
                self._goal_active = False

    def _on_result(self, future) -> None:
        with self._lock:
            self._goal_active = False
            self._status_override = "IDLE"
        logger.info("Nav2 目标点已结束：%s", getattr(future.result(), "status", "?"))

    def _on_feedback(self, fb) -> None:
        # 有反馈说明导航在执行；重规划窗口仍然优先（_derive_status 里判断）
        pass

    def inject_obstacle(self, x: float, y: float, radius: float = 0.5) -> bool:
        """在 Gazebo 里放一个方块路障（`/spawn_entity`），与 goal_panel 面板同一机制。"""
        if not self._started or self._node is None:
            return False
        try:
            from gazebo_msgs.srv import SpawnEntity
        except Exception as e:                            # pragma: no cover
            logger.warning("插路障失败（gazebo_msgs 缺失）：%s", e)
            return False

        if getattr(self, "_spawn_cli", None) is None:
            self._spawn_cli = self._node.create_client(SpawnEntity, "/spawn_entity")
        if not self._spawn_cli.wait_for_service(timeout_sec=2.0):
            logger.warning("`/spawn_entity` 服务不在线，路障未注入 Gazebo")
            return False

        with self._lock:
            self._obstacle_seq += 1
            name = f"web_obs_{self._obstacle_seq}"
            self._replanning_until = time.monotonic() + REPLAN_HOLD_S

        size = 0.5   # 与 goal_panel 面板一致：0.5×0.5×0.6 m 方块
        sdf = (
            f'<sdf version="1.6"><model name="{name}"><static>true</static>'
            f'<link name="link"><collision name="c"><geometry><box>'
            f'<size>{size} {size} 0.6</size></box></geometry></collision>'
            f'<visual name="v"><geometry><box><size>{size} {size} 0.6</size></box></geometry>'
            f'<material><ambient>0.95 0.35 0.1 1</ambient><diffuse>0.95 0.35 0.1 1</diffuse></material>'
            f'</visual></link></model></sdf>')

        req = SpawnEntity.Request()
        req.name = name
        req.xml = sdf
        # 入参是场景单位（分米），spawn 到 world 前换回米
        req.initial_pose.position.x = scene_to_meters(x)
        req.initial_pose.position.y = scene_to_meters(y)
        req.initial_pose.position.z = 0.3
        req.reference_frame = "world"
        fut = self._spawn_cli.call_async(req)
        fut.add_done_callback(self._on_spawned)
        return True

    def _on_spawned(self, future) -> None:
        try:
            ok = bool(future.result() and future.result().success)
        except Exception:
            ok = False
        if not ok:
            logger.warning("路障生成失败（同名残留？）")

    def diagnostics(self) -> dict:
        with self._lock:
            age = None if self._last_odom_at is None else round(time.monotonic() - self._last_odom_at, 2)
            return {
                "kind": "ros2", "active": self._started,
                "odom_topic": self.odom_topic, "plan_topic": self.plan_topic,
                "odom_age_s": age, "goal_active": self._goal_active,
                "planned_points": len(self._planned), "traveled_points": len(self._traveled),
                "obstacles_spawned": self._obstacle_seq,
            }


# ---------------------------------------------------------------------------
# 工厂：带降级
# ---------------------------------------------------------------------------
def build_robot_source(mode: Optional[str] = None, wait_odom: float = 6.0):
    """按 `ROBOT_SOURCE`（mock|ros2）建数据源；ros2 失败则降级 Mock 并记录原因。"""
    import os
    mode = (mode or os.environ.get("ROBOT_SOURCE") or "mock").strip().lower()
    if mode not in ("mock", "ros2"):
        logger.warning("未知 ROBOT_SOURCE=%s，按 mock 处理", mode)
        return MockRobotSource()

    if mode == "mock":
        return MockRobotSource()

    src = Ros2RobotSource()
    if src.start(wait_odom=wait_odom):
        return src
    fallback = MockRobotSource()
    fallback.fallback_reason = src.fallback_reason
    return fallback
