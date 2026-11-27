"""R5.2 自动对接抽象（正常 / 重试 / 跳过）自动化测试。

覆盖：
- 三态判定的纯逻辑：到位即 NORMAL、离线/过期逐车 SKIP、未到位且有重试余量 RETRY、重试用尽 SKIP
- 引擎集成：正常批 5 路充电；车辆中途离线 → 该车 DOCK_FAIL + 任务 FAILED，其余 4 路照常充电
- 引擎集成：永不站位 → 先 RETRY 再 SKIP，通道全部释放
全部为仿真数据，不依赖 ROS 2。
"""
import pytest

from backend import docking
from backend.engine import SimulationEngine


def veh(vid: str, **kw) -> dict:
    base = {"online": True, "stale": False, "status": "SELECTED",
            "x": 70.0, "y": 10.0, "soc": 20.0}
    base.update(kw)
    return base


def run_until(engine: SimulationEngine, cond, max_ticks: int = 400) -> bool:
    for _ in range(max_ticks):
        engine.tick()
        if cond(engine):
            return True
    return False


class TestPolicy:
    def test_normal_when_robot_at_anchor(self):
        vehicles = {f"V{i}": veh(f"V{i}") for i in range(5)}
        v = docking.evaluate(list(vehicles), vehicles, (70.0, 10.0), (70.0, 10.0))
        assert v.outcome == docking.NORMAL
        assert len(v.dockable) == 5
        assert not v.skipped

    def test_partial_skips_keep_others_dockable(self):
        vehicles = {f"V{i}": veh(f"V{i}") for i in range(5)}
        vehicles["V1"] = veh("V1", online=False, status="OFFLINE")
        vehicles["V3"] = veh("V3", stale=True, status="STALE")
        v = docking.evaluate(list(vehicles), vehicles, (70.0, 10.0), (70.0, 10.0))
        assert v.outcome == docking.NORMAL
        assert v.skipped == ["V1", "V3"]
        assert v.dockable == ["V0", "V2", "V4"]

    def test_retry_then_skip(self):
        vehicles = {f"V{i}": veh(f"V{i}") for i in range(5)}
        first = docking.evaluate(list(vehicles), vehicles, (90.0, 10.0), (70.0, 10.0), attempts=0)
        assert first.outcome == docking.RETRY
        assert first.dockable == [] and first.skipped == []
        second = docking.evaluate(list(vehicles), vehicles, (90.0, 10.0), (70.0, 10.0), attempts=1)
        assert second.outcome == docking.SKIP
        assert second.skipped == sorted(second.skipped) and len(second.skipped) == 5

    def test_tolerance_boundary(self):
        vehicles = {f"V{i}": veh(f"V{i}") for i in range(3)}
        inside = docking.TOLERANCE_SCENE - 0.05
        outside = docking.TOLERANCE_SCENE + 0.05
        ok = docking.evaluate(list(vehicles), vehicles, (70.0 + inside, 10.0), (70.0, 10.0))
        assert ok.outcome == docking.NORMAL
        far = docking.evaluate(list(vehicles), vehicles, (70.0 + outside, 10.0), (70.0, 10.0))
        assert far.outcome == docking.RETRY

    def test_all_offline_is_skip(self):
        vehicles = {f"V{i}": veh(f"V{i}", online=False, status="OFFLINE") for i in range(2)}
        v = docking.evaluate(list(vehicles), vehicles, (70.0, 10.0), (70.0, 10.0))
        assert v.outcome == docking.SKIP
        assert v.skipped == ["V0", "V1"] and not v.dockable

    def test_empty_batch(self):
        v = docking.evaluate([], {}, (0, 0), (0, 0))
        assert v.outcome == docking.SKIP
        assert not v.dockable

    @pytest.mark.parametrize("state,expected", [
        ({"online": True, "stale": False, "status": "SELECTED"}, True),
        ({"online": True, "stale": True, "status": "PARKED"}, False),
        ({"online": False, "stale": False, "status": "PARKED"}, False),
        ({"online": True, "stale": False, "status": "OFFLINE"}, False),
        ({"online": True, "stale": False, "status": "STALE"}, False),
    ])
    def test_is_available(self, state, expected):
        assert docking.is_available(state) is expected


class TestEngineIntegration:
    def test_batch_docks_normally(self):
        e = SimulationEngine()
        e.start(speed=1)
        assert run_until(e, lambda en: any(ch.state == "CHARGING" for ch in en.channels))
        assert e._last_docking["outcome"] == docking.NORMAL
        assert len(e._last_docking["dockable"]) == 5
        docks = [ev for ev in e.events if ev["type"] == "DOCK_OK"]
        assert len(docks) >= 5
        assert all(ch.state == "CHARGING" for ch in e.channels)

    def test_offline_vehicle_is_skipped_others_charge(self):
        e = SimulationEngine()
        e.start(speed=1)
        assert run_until(e, lambda en: bool(en.tasks))
        vid = e.tasks[0].vehicle_id
        e.vehicles[vid]["online"] = False
        e.vehicles[vid]["status"] = "OFFLINE"

        assert run_until(e, lambda en: any(ch.state == "CHARGING" for ch in en.channels))
        assert e._last_docking["outcome"] == docking.NORMAL
        assert vid in e._last_docking["skipped"]

        task = next(t for t in e.tasks if t.vehicle_id == vid)
        assert task.status == "FAILED"
        assert "DOCK_FAIL" in {ev["type"] for ev in e.events}

        charging = [ch for ch in e.channels if ch.state == "CHARGING"]
        assert len(charging) == 4
        assert vid not in {ch.vehicle_id for ch in charging}
        # 跳过车辆后通道号重排：任务 side 与实际通道一致
        for ch in charging:
            t = next(t for t in e.tasks if t.vehicle_id == ch.vehicle_id)
            assert t.channel == e.channels.index(ch) + 1

    def test_whole_batch_unavailable_skips_and_releases(self):
        """整批车辆都不可用 → SKIP：全车 DOCK_FAIL + 任务 FAILED，通道全空，回到待命。"""
        e = SimulationEngine()
        e.start(speed=1)
        assert run_until(e, lambda en: bool(en.tasks))
        for t in e.tasks:
            e.vehicles[t.vehicle_id]["online"] = False
            e.vehicles[t.vehicle_id]["status"] = "OFFLINE"

        assert run_until(e, lambda en: en._last_docking is not None
                         and en._last_docking["outcome"] == docking.SKIP, 200)
        assert "DOCK_FAIL" in {ev["type"] for ev in e.events}
        assert all(ch.state == "EMPTY" for ch in e.channels)
        assert all(t.status == "FAILED" for t in e.tasks)
        assert e._phase == "IDLE"


class FakeSource:
    """假 ROS 2 数据源：位姿由测试直接改，用于验证"按 /odom 到位推进"。"""

    kind = "fake"
    fallback_reason = ""

    def __init__(self, x: float, y: float, speed: float = 0.0):
        self.active = True
        self.x, self.y, self.speed = x, y, speed
        self.goals: list = []
        self.injected: list = []

    def snapshot(self):
        return {"robot_id": "R01", "x": self.x, "y": self.y, "heading": 90.0,
                "speed": self.speed, "status": "NAVIGATING" if self.speed else "IDLE",
                "planned_path": [], "traveled_path": []}

    def send_goal(self, x, y, yaw_deg=0.0):
        self.goals.append((round(x, 2), round(y, 2)))
        return True

    def inject_obstacle(self, x, y, radius=0.5):
        self.injected.append((x, y, radius))
        return True


class TestRealLinkArrival:
    """R5.2 剩余项：真链路下用 /odom 判到位才进入对接。"""

    def _engine(self, x=70.0, y=40.0, speed=0.0):
        e = SimulationEngine()
        src = FakeSource(x, y, speed)
        e.attach_robot_source(src)
        e.DOCK_SETTLE_S = 0.0        # 测试里不等待停稳时间
        e.zone_focus = "B"           # 固定目标区，避免依赖最近区推断
        e.start(speed=1)
        return e, src

    def test_sends_real_goal_on_batch(self):
        e, src = self._engine()
        assert run_until(e, lambda en: bool(en.tasks))
        anchor = e._dock_anchor
        assert src.goals, "真链路必须把目标点发给 Nav2"
        assert src.goals[-1] == (round(anchor[0], 2), round(anchor[1], 2))
        assert e._phase == "TO_ZONE"

    def test_does_not_interpolate_without_odom_motion(self):
        e, src = self._engine()
        assert run_until(e, lambda en: bool(en.tasks))
        for _ in range(20):
            e.tick()
        assert (e.robot.x, e.robot.y) == (src.x, src.y), "真链路位姿只能来自 /odom"

    def test_arrival_from_odom_triggers_docking(self):
        e, src = self._engine()
        assert run_until(e, lambda en: bool(en.tasks))
        src.x, src.y = e._dock_anchor     # 模拟 Nav2 把车开到车位
        src.speed = 0.0
        assert run_until(e, lambda en: any(ch.state == "CHARGING" for ch in en.channels), 20)
        assert e._last_docking["outcome"] == docking.NORMAL
        assert len(e._last_docking["dockable"]) == 5
        assert len([ev for ev in e.events if ev["type"] == "DOCK_OK"]) >= 5

    def test_timeout_retries_then_skips(self):
        e, src = self._engine()
        e.ARRIVE_TIMEOUT_S = 0.0          # 立刻超时，但从未到位
        assert run_until(e, lambda en: en._last_docking is not None, 10)
        assert e._last_docking["outcome"] == docking.RETRY
        assert len(src.goals) >= 2, "重试必须重新发目标点"

        assert run_until(e, lambda en: en._last_docking is not None
                         and en._last_docking["outcome"] == docking.SKIP, 10)
        assert "DOCK_FAIL" in {ev["type"] for ev in e.events}
        assert all(ch.state == "EMPTY" for ch in e.channels)
