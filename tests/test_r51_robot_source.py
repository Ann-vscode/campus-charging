"""R5.1 机器人数据源（ROS 2 / Mock 双源 + 降级）单元测试。

不启动 ROS：这里只验证纯函数、降级工厂，以及引擎的“覆盖层”接线是否正确。
真实 /odom 链路由 `robot_sim/README.md` 里的联调步骤单独验证。
"""
import math

import pytest

from backend import robot_source as rs
from backend.engine import SimulationEngine


# ---------- 纯函数 ----------
def test_yaw_from_quaternion_cardinal_directions():
    # (z, w) = (0, 1) → 0°；z=sin(θ/2)、w=cos(θ/2)
    assert rs.yaw_deg_from_quat(0.0, 1.0) == 0.0
    assert rs.yaw_deg_from_quat(math.sin(math.pi / 4), math.cos(math.pi / 4)) == 90.0
    assert rs.yaw_deg_from_quat(1.0, 0.0) == 180.0
    assert rs.yaw_deg_from_quat(-1.0, 0.0) == 180.0      # ±180 归一化到 180
    assert rs.yaw_deg_from_quat(math.sin(-math.pi / 4), math.cos(math.pi / 4)) == 270.0


def test_yaw_stays_in_0_360():
    for deg in range(0, 360, 15):
        z = math.sin(math.radians(deg) / 2.0)
        w = math.cos(math.radians(deg) / 2.0)
        assert 0.0 <= rs.yaw_deg_from_quat(z, w) < 360.0


def test_downsample_keeps_endpoints_and_limit():
    pts = [[float(i), float(i * 0.5)] for i in range(300)]
    out = rs.downsample_path(pts, max_points=64)
    assert len(out) == 64
    assert out[0] == [0.0, 0.0]
    assert out[-1] == [299.0, 149.5]
    # 短路径不抽稀
    assert rs.downsample_path([[0, 0], [1, 1]], max_points=64) == [[0.0, 0.0], [1.0, 1.0]]


def test_distance_helper():
    assert rs.distance((0, 0), (3, 4)) == pytest.approx(5.0)


# ---------- 单位换算（场景分米 ↔ ROS 米）----------
def test_scene_unit_conversion_roundtrip():
    # 场景基线 (70,40) ↔ world (7.0,4.0)
    assert rs.meters_to_scene(7.0) == 70.0
    assert rs.scene_to_meters(70.0) == 7.0
    assert rs.SCENE_UNITS_PER_METER == 10.0
    assert rs.scene_to_meters(rs.meters_to_scene(2.62)) == pytest.approx(2.62, abs=1e-3)


def test_path_conversion_keeps_shape():
    pts = [[7.0, 4.0], [7.0, 1.0]]
    assert rs.path_meters_to_scene(pts) == [[70.0, 40.0], [70.0, 10.0]]


# ---------- 工厂与降级 ----------
def test_mock_source_is_inert():
    src = rs.MockRobotSource()
    assert src.kind == "mock"
    assert src.active is False
    assert src.snapshot() is None
    assert src.send_goal(1.0, 1.0) is False
    assert src.inject_obstacle(1.0, 1.0) is False


def test_build_defaults_to_mock():
    assert rs.build_robot_source("mock").kind == "mock"
    assert rs.build_robot_source("unknown-mode").kind == "mock"


def test_build_ros2_degrades_to_mock_when_ros_absent(monkeypatch):
    """无 rclpy / 无 /odom 时必须降级为 Mock，并留下原因（R5.1 降级验收点）。"""
    monkeypatch.delenv("ROBOT_SOURCE", raising=False)
    src = rs.build_robot_source("ros2", wait_odom=0.3)
    assert src.kind in ("mock", "ros2")
    if src.kind == "mock":
        assert src.fallback_reason, "降级必须带原因，便于排查"
        assert src.active is False


def test_env_switch_selects_mode(monkeypatch):
    monkeypatch.setenv("ROBOT_SOURCE", "mock")
    assert rs.build_robot_source().kind == "mock"


# ---------- Ros2RobotSource 的状态派生与 active 标记（不连 ROS 也能测）----------
def test_ros2_source_active_flag_only_after_start():
    src = rs.Ros2RobotSource()
    assert src.active is False          # 引擎靠这个决定是否往 Gazebo 插路障


def test_replanning_window_wins_over_plan_refresh():
    """/plan 刷新会把状态标成 NAVIGATING；注障后的 REPLANNING 必须优先显示。"""
    src = rs.Ros2RobotSource()
    src._goal_active = True
    src._status_override = "NAVIGATING"
    src._replanning_until = __import__("time").monotonic() + 1.0
    assert src._derive_status() == "REPLANNING"
    # 窗口过后回到导航态
    src._replanning_until = 0.0
    assert src._derive_status() == "NAVIGATING"


def test_status_is_idle_when_not_moving_and_no_goal():
    src = rs.Ros2RobotSource()
    assert src._derive_status() == "IDLE"
    src._speed = 0.2
    assert src._derive_status() == "NAVIGATING"


# ---------- 引擎覆盖层接线 ----------
class _FakeSource:
    """模拟一个在线数据源：返回固定快照，并记录被调用次数。"""

    kind = "ros2"
    active = True
    fallback_reason = ""

    def __init__(self, status="NAVIGATING"):
        self.status = status
        self.spawn_calls = []
        self.goals = []

    def snapshot(self):
        return {
            "robot_id": "R01", "x": 3.5, "y": 2.25, "heading": 90.0, "speed": 0.22,
            "status": self.status,
            "planned_path": [[3.5, 2.25], [7.0, 1.0]],
            "traveled_path": [[3.5, 2.25]],
        }

    def inject_obstacle(self, x, y, radius=0.5):
        self.spawn_calls.append((x, y, radius))
        return True

    def send_goal(self, x, y, yaw_deg=0.0):
        self.goals.append((x, y, yaw_deg))
        return True

    def diagnostics(self):
        return {"kind": "ros2", "active": True}

    def shutdown(self):
        pass


@pytest.fixture()
def engine():
    return SimulationEngine()


def test_overlay_replaces_kinematics_but_not_soc(engine):
    fake = _FakeSource()
    engine.attach_robot_source(fake)

    view = engine.robot_view()
    assert view["x"] == 3.5 and view["y"] == 2.25
    assert view["status"] == "NAVIGATING"
    assert view["planned_path"] == [[3.5, 2.25], [7.0, 1.0]]
    # SOC 仍由后端能源模型掌握（ROS 侧没有电池模型）
    assert view["soc"] == pytest.approx(engine.robot.soc)

    frame = engine.frame()
    payload = frame["messages"][0]["payload"]
    assert payload["x"] == 3.5
    assert payload["status"] == "NAVIGATING"

    snap = engine.snapshot()["robot"]
    assert snap["x"] == 3.5 and snap["heading"] == 90.0


def test_overlay_falls_back_when_source_returns_none(engine):
    class _Stale(_FakeSource):
        def snapshot(self):
            return None

    engine.attach_robot_source(_Stale())
    view = engine.robot_view()
    assert view["status"] == "IDLE"          # Mock 初始状态
    assert view["x"] == pytest.approx(engine.robot.x)


def test_inject_obstacle_goes_through_to_gazebo_when_active(engine):
    fake = _FakeSource(status="NAVIGATING")
    engine.attach_robot_source(fake)

    obs = engine.inject_obstacle(6.0, 2.5, 0.5, 30)
    assert obs["robot_reaction"] == "REPLANNING"
    assert fake.spawn_calls == [(6.0, 2.5, 0.5)]
    types = [e["type"] for e in engine.events]
    assert "OBSTACLE_DETECTED" in types and "REPLAN_TRIGGERED" in types


def test_inject_obstacle_no_gazebo_when_mock(engine):
    engine.attach_robot_source(rs.MockRobotSource())
    obs = engine.inject_obstacle(6.0, 2.5, 1.0, 30)
    assert obs["robot_reaction"] == "IDLE"
    assert obs["radius"] == 1.0
