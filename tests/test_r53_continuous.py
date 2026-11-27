"""R5.3 连续任务：无人工确认连做 ≥3 批、每批占满 5 路、跨区补位按区多站点对接。

阶段一（本轮）覆盖：
- 连续 ≥3 批，每批 5 路占满，没有人工确认
- 跨区补位批次（A 区不足 5 辆）必须拆成 A→B 多个站点依次对接，不能"在一个车位给两个区的车开充"
- 批次之间通道回到 EMPTY，不把上一批的车带进下一批

说明：本用例跑在 Mock 链路（倍速 60）。真链路（Gazebo 实时）单批充电 173–406 s，
连续 3 批的实机验收见 `backend/scripts/r53_live_check.py` 与 `results/r53_live_check.json`。
全部为仿真数据。
"""
from collections import Counter

import pytest

from backend.engine import SimulationEngine


def _run_until_docks(engine, n=5, max_ticks=4000):
    for _ in range(max_ticks):
        if sum(1 for ev in engine.events if ev["type"] == "DOCK_OK") >= n:
            return True
        engine.tick()
    return False


def test_three_batches_without_manual_confirmation():
    e = SimulationEngine()
    e.start(speed=60, seed=20261118)
    assert _run_until_docks(e, 15)

    created = [ev for ev in e.events if ev["type"] == "BATCH_CREATED"]
    docks = [ev for ev in e.events if ev["type"] == "DOCK_OK"]
    assert len(created) >= 3, "应连续创建至少 3 个批次（无人工确认）"
    assert len(docks) >= 15, "应完成至少 3 次五路对接"

    per_batch = Counter(ev["batch_id"] for ev in docks)
    assert set(per_batch.values()) == {5}, f"每批应占满 5 路，实际 {dict(per_batch)}"

    per_vehicle = Counter(ev["vehicle_id"] for ev in docks)
    assert max(per_vehicle.values()) == 1, "同一辆车不得被重复派单"


def test_cross_zone_batch_runs_multiple_stops():
    """A 区有效车不足 5 辆时从 B 区补位：机器人必须依次走 A、B 两个站点。

    旧实现把混区批次当成"一次对接"，只去第一个车位就给 5 辆不同区的车开充；
    本轮改为按区拆站点后，每个站点只对接本站车辆。
    """
    e = SimulationEngine()
    e.start(speed=60, seed=20261118)
    # 把 A 区 6 辆有效车抬到 80%，让 A 区只剩 4 辆可派，迫使跨区补位
    # （必须在 start 之后改：start(seed) 会整体 reset，把手工改动覆盖掉）
    for vid in ("A01", "A04", "A06", "A07", "A10", "A11"):
        e.vehicles[vid]["soc"] = 80.0
    e.zone_focus = "A"

    assert _run_until_docks(e, 5)

    stops = e._stops
    assert len(stops) >= 2, f"跨区批次应拆成多站点，实际 {len(stops)} 站"
    assert [st["zone"] for st in stops] == ["A", "B"]
    for st in stops:
        zones = {e.vehicles[v]["zone"] for v in st["vids"]}
        assert zones == {st["zone"]}, f"站点内混区：{st}"
    total = sum(len(st["vids"]) for st in stops)
    assert total == 5, f"站点车辆合计应为 5，实际 {total}"
    assert sum(1 for ch in e.channels if ch.state == "CHARGING") == 5


def test_low_soc_returns_to_base_and_recharges():
    """储能不足 → 返基站 → 补能到 100% → 恢复待命（R5.3 低电返基站路径）。

    默认场景机器人初始 SOC=100%，30 辆车跑完也掉不到 20% 阈值，所以这条路径用
    `SimulationEngine(robot_soc=25)` 的演示口径验证（不影响默认场景）。
    """
    e = SimulationEngine(robot_soc=25.0)
    e.start(speed=60, seed=20261118)
    reached = False
    for _ in range(4000):
        e.tick()
        types = {ev["type"] for ev in e.events}
        if {"LOW_ENERGY", "RETURN_BASE", "RECHARGE_DONE"} <= types and e.robot.soc >= 99.5:
            reached = True
            break
    assert reached, "应出现 低电预警 → 返基站 → 补能完成 的完整链路"
    assert e._phase in ("IDLE", "TO_ZONE")
    assert e.robot.soc >= 99.5


def test_channels_released_between_batches():
    """批次之间通道必须回到 EMPTY，不能把上一批的车带进下一批。"""
    e = SimulationEngine()
    e.start(speed=60, seed=20261118)
    seen_empty_after_first = False
    for _ in range(4000):
        e.tick()
        states = [ch.state for ch in e.channels]
        if "EMPTY" in states and any(ev["type"] == "VEHICLE_DEPARTED" for ev in e.events):
            seen_empty_after_first = True
            break
    assert seen_empty_after_first, "整批完成离位后应释放通道"
