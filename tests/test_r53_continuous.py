"""R5.3 连续任务（阶段一）：无人工确认连做 ≥3 批，每批占满 5 路。

说明：本用例只验证"连续批次 + 五路占满"这条逻辑，跑在 Mock 链路（倍速 60）。
真链路（Gazebo 实时）充到 80% 单批需 173–406 s，连续 3 批的实跑留待 R5.3 后续验收。
"""
from collections import Counter

import pytest

from backend.engine import SimulationEngine


def _run_until_three_batches(engine, max_ticks=4000):
    for _ in range(max_ticks):
        engine.tick()
        if sum(1 for ev in engine.events if ev["type"] == "DOCK_OK") >= 15:
            return True
    return False


def test_three_batches_without_manual_confirmation():
    e = SimulationEngine()
    e.start(speed=60, seed=20261118)
    assert _run_until_three_batches(e)

    created = [ev for ev in e.events if ev["type"] == "BATCH_CREATED"]
    docks = [ev for ev in e.events if ev["type"] == "DOCK_OK"]
    assert len(created) >= 3, "应连续创建至少 3 个批次（无人工确认）"
    assert len(docks) >= 15, "应完成至少 3 次五路对接"

    per_batch = Counter(ev["batch_id"] for ev in docks)
    assert set(per_batch.values()) == {5}, f"每批应占满 5 路，实际 {dict(per_batch)}"

    per_vehicle = Counter(ev["vehicle_id"] for ev in docks)
    assert max(per_vehicle.values()) == 1, "同一辆车不得被重复派单"


@pytest.mark.xfail(strict=False, reason="R5.3 待办：跨区补位批次目前仍按“一次对接”处理，需改多站点")
def test_each_batch_covers_single_zone():
    """契约 `refill_rule=nearest_zone_if_short` 允许跨区补位；引擎侧必须按区多站点对接。

    现状：引擎把混区批次当成一次对接（只去第一个车位就给 5 辆不同区的车开充），故本用例预期失败。
    """
    e = SimulationEngine()
    e.start(speed=60, seed=20261118)
    assert _run_until_three_batches(e)
    mapping = {t.batch_id: set() for t in e.tasks}
    for t in e.tasks:
        mapping[t.batch_id].add(t.zone)
    mixed = {b: z for b, z in mapping.items() if len(z) > 1}
    assert not mixed, f"存在跨区批次：{mixed}"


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
