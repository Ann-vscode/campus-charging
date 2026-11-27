#!/usr/bin/env python3
"""R5.3 真链路验收：跨区批次按区多站点对接 —— 机器人先跑 A 区站点，再去 B 区站点。

运行（WSL 内，先起 Gazebo + Nav2）：
    source /opt/ros/humble/setup.bash
    python3 backend/scripts/r53_live_check.py

场景构造：把 A 区 6 辆有效车抬到 80%（不再入选），A 区只剩 4 辆可派，调度从 B 区补 1 辆，
于是本批被拆成 A、B 两个站点，机器人必须依次真实导航过去，每站只对接本站车辆。
输出：`results/r53_live_check.json`（站点 / 目标点 / 到位偏差 / 对接判定 / 通道 / 事件）。
全部为仿真数据。
"""
import json
import os
import sys
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.engine import SimulationEngine                      # noqa: E402
from backend.robot_source import Ros2RobotSource, distance        # noqa: E402

TICK = 0.1
RUN_TIMEOUT = 260.0
RAISE_A_CARS = ("A01", "A04", "A06", "A07", "A10", "A11")

T0 = time.monotonic()


def log(msg):
    print("[%7.2fs] %s" % (time.monotonic() - T0, msg), flush=True)


def main():
    src = Ros2RobotSource()
    if not src.start(wait_odom=8.0):
        log("ROS 2 数据源没起来：%s" % src.fallback_reason)
        return 1

    snap = src.snapshot()
    log("起点位姿 = (%.2f, %.2f) 场景单位（= world %.2f, %.2f m）"
        % (snap["x"], snap["y"], snap["x"] / 10.0, snap["y"] / 10.0))
    timeline = [{"t": 0.0, "phase": "START", "x": snap["x"], "y": snap["y"],
                 "detail": "odom 首帧"}]

    goals = []
    raw_send = src.send_goal

    def send_goal(x, y, yaw_deg=0.0):
        ok = raw_send(x, y, yaw_deg)
        goals.append({"t": round(time.monotonic() - T0, 2),
                      "scene": [round(x, 2), round(y, 2)],
                      "world_m": [round(x / 10.0, 2), round(y / 10.0, 2)], "ok": ok})
        log("  发送目标点 场景(%.1f, %.1f) = world(%.1f, %.1f) m ok=%s"
            % (x, y, x / 10.0, y / 10.0, ok))
        return ok

    src.send_goal = send_goal

    engine = SimulationEngine()
    engine.attach_robot_source(src)
    engine.start(speed=10)
    # start(seed) 会整体 reset，所以手工构造必须放在 start 之后
    for vid in RAISE_A_CARS:
        engine.vehicles[vid]["soc"] = 80.0
    engine.zone_focus = "A"
    log("引擎启动：zone_focus=A（A 区只剩 4 辆可派，必然跨区补位到 B 区）")

    last_phase = engine._phase
    last_event = 0
    seen_docks = 0
    stop_snapshots = []
    deadline = time.monotonic() + RUN_TIMEOUT
    while time.monotonic() < deadline:
        engine.tick()
        if engine._phase != last_phase:
            snap = src.snapshot() or {}
            log("相位 %s → %s（位姿 %.2f, %.2f，状态 %s）"
                % (last_phase, engine._phase, engine.robot.x, engine.robot.y,
                   snap.get("status")))
            timeline.append({"t": round(time.monotonic() - T0, 2), "phase": engine._phase,
                             "x": round(engine.robot.x, 2), "y": round(engine.robot.y, 2),
                             "status": snap.get("status")})
            last_phase = engine._phase
        for ev in list(engine.events)[last_event:]:
            log("事件 %-16s %-5s %s" % (ev["type"], ev["vehicle_id"], ev["message"]))
        last_event = len(engine.events)

        docks = sum(1 for ev in engine.events if ev["type"] == "DOCK_OK")
        if docks != seen_docks:
            seen_docks = docks
            if engine._last_docking:
                d = dict(engine._last_docking)
                snap = src.snapshot() or {}
                d["robot_pose"] = [round(snap.get("x", 0.0), 2), round(snap.get("y", 0.0), 2)]
                stop_snapshots.append(d)
                log("  对接判定 @%s 站：%s（%s）"
                    % (d.get("stop_zone"), d["outcome"], d["reason"]))
        if any(ch.state == "CHARGING" for ch in engine.channels):
            break
        time.sleep(TICK)

    snap = src.snapshot()
    channels = [{"id": ch.id, "state": ch.state, "vehicle_id": ch.vehicle_id,
                 "t_total_s": round(ch.t_total, 1)} for ch in engine.channels]
    per_stop = [{"zone": st["zone"], "anchor": [round(st["anchor"][0], 2), round(st["anchor"][1], 2)],
                 "vids": st["vids"]} for st in engine._stops]
    goal_hit = {st["zone"]: any(abs(g["scene"][0] - st["anchor"][0]) < 0.5
                                and abs(g["scene"][1] - st["anchor"][1]) < 0.5 for g in goals)
                for st in engine._stops}
    result = {
        "simulation": True,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "scenario": "campus_basic.yaml（仿真数据）",
        "flow": "A 区不足 5 辆 → 跨区补位 → 多站点（A→B）依次真实导航 → 到站对接 → 五路充电",
        "stops": per_stop,
        "goals": goals,
        "timeline": timeline,
        "stop_docking": stop_snapshots,
        "dock_history": list(engine._dock_history),
        "channels": channels,
        "tasks": [{"task_id": t.task_id, "vehicle_id": t.vehicle_id, "zone": t.zone,
                   "channel": t.channel, "status": t.status, "progress": round(t.progress, 3)}
                  for t in engine.tasks],
        "events": [{"type": e["type"], "vehicle_id": e["vehicle_id"], "batch_id": e["batch_id"],
                    "message": e["message"]} for e in engine.events],
        "final_pose": None if not snap else {"x": snap["x"], "y": snap["y"],
                                             "speed": snap["speed"], "status": snap["status"]},
        "robot_soc": round(engine.robot.soc, 2),
        "checks": {
            "multi_stop": len(engine._stops) >= 2,
            "stop_zones": [st["zone"] for st in engine._stops],
            "goal_per_stop": goal_hit,
            "dock_outcomes": [d["outcome"] for d in stop_snapshots],
            "dock_ok_count": sum(1 for e in engine.events if e["type"] == "DOCK_OK"),
            "charging_channels": sum(1 for ch in engine.channels if ch.state == "CHARGING"),
        },
    }
    out = os.path.join(ROOT, "results", "r53_live_check.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    log("证据已写入 %s" % out)
    log("结果：%s" % json.dumps(result["checks"], ensure_ascii=False))

    try:
        src.shutdown()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
