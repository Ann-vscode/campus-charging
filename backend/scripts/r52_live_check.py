#!/usr/bin/env python3
"""R5.2 真链路验收：机器人从 A 区被派到 B 区车位，靠 `/odom` 到位后对接、开五路充电。

运行（WSL 内，先起 Gazebo + Nav2）：
    source /opt/ros/humble/setup.bash
    python3 backend/scripts/r52_live_check.py

输出：`results/r52_live_check.json`（时间线 / 事件 / 对接判定 / 通道状态）+ 控制台日志。
全部为仿真数据，不涉及真实车辆。
"""
import json
import os
import sys
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from backend.engine import SimulationEngine                     # noqa: E402
from backend.robot_source import Ros2RobotSource, distance      # noqa: E402

TICK = 0.1
MOVE_TIMEOUT = 70.0      # 先把车开到 A 区门口的等待上限
RUN_TIMEOUT = 200.0      # 派到 B 区并完成对接的上限
A_DOOR = (20.0, 40.0)    # 场景坐标（分米）= world (2.0, 4.0)，A 区门口
ARRIVE_TOL = 3.5         # 0.35 m


def log(msg):
    print("[%7.2fs] %s" % (time.monotonic() - T0, msg), flush=True)


def wait_arrival(src, target, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = src.snapshot()
        if snap and distance((snap["x"], snap["y"]), target) <= ARRIVE_TOL \
                and abs(snap["speed"]) <= 0.06:
            return snap
        time.sleep(TICK)
    return None


def main():
    global T0
    T0 = time.monotonic()
    src = Ros2RobotSource()
    if not src.start(wait_odom=8.0):
        log("ROS 2 数据源没起来：%s" % src.fallback_reason)
        return 1

    snap = src.snapshot()
    log("起点位姿 = (%.2f, %.2f) 场景单位" % (snap["x"], snap["y"]))
    timeline = [{"t": 0.0, "phase": "START", "x": snap["x"], "y": snap["y"],
                 "detail": "odom 首帧"}]

    # 1) 先把车开到 A 区门口（模拟"车在 A 区"，后续由引擎派往 B 区）
    log("→ 让车开到 A 区门口 (%.0f, %.0f)" % A_DOOR)
    goals = []
    raw_send = src.send_goal

    def send_goal(x, y, yaw_deg=0.0):
        ok = raw_send(x, y, yaw_deg)
        goals.append({"t": round(time.monotonic() - T0, 2),
                      "scene": [round(x, 2), round(y, 2)],
                      "world_m": [round(x / 10.0, 2), round(y / 10.0, 2)], "ok": ok})
        log("  发送目标点 场景(%.1f, %.1f) = world(%.1f, %.1f) m  ok=%s"
            % (x, y, x / 10.0, y / 10.0, ok))
        return ok

    src.send_goal = send_goal
    send_goal(*A_DOOR, 0.0)
    snap = wait_arrival(src, A_DOOR, MOVE_TIMEOUT)
    if not snap:
        log("!! 没能开到 A 区（Nav2 规划失败？），继续用当前位置派单")
    else:
        log("已到 A 区门口：位姿 (%.2f, %.2f)" % (snap["x"], snap["y"]))
        timeline.append({"t": round(time.monotonic() - T0, 2), "phase": "AT_A",
                         "x": snap["x"], "y": snap["y"], "detail": "A 区门口到位"})

    # 2) 引擎接管：目标区固定 B，验证"A 区 → B 区"派单与到位对接
    engine = SimulationEngine()
    engine.attach_robot_source(src)
    engine.zone_focus = "B"
    engine.ARRIVE_TIMEOUT_S = 90.0
    engine.start(speed=1)
    log("引擎启动：zone_focus=B，机器人当前在 (%.2f, %.2f)"
        % (engine.robot.x, engine.robot.y))

    last_phase = engine._phase
    last_event = 0
    docking = None
    deadline = time.monotonic() + RUN_TIMEOUT
    while time.monotonic() < deadline:
        engine.tick()
        if engine._phase != last_phase:
            log("相位 %s → %s（位姿 %.2f, %.2f）"
                % (last_phase, engine._phase, engine.robot.x, engine.robot.y))
            timeline.append({"t": round(time.monotonic() - T0, 2), "phase": engine._phase,
                             "x": round(engine.robot.x, 2), "y": round(engine.robot.y, 2)})
            last_phase = engine._phase
        for ev in list(engine.events)[last_event:]:
            log("事件 %-16s %-5s %s" % (ev["type"], ev["vehicle_id"], ev["message"]))
        last_event = len(engine.events)
        if engine._last_docking:
            docking = engine._last_docking
        if any(ch.state == "CHARGING" for ch in engine.channels):
            break
        time.sleep(TICK)

    snap = src.snapshot()
    channels = [{"id": ch.id, "state": ch.state, "vehicle_id": ch.vehicle_id,
                 "t_total_s": round(ch.t_total, 1)} for ch in engine.channels]
    result = {
        "simulation": True,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "scenario": "campus_basic.yaml（仿真数据）",
        "flow": "A 区门口 → 引擎派单 B 区 → /odom 到位 → 对接 → 五路充电",
        "goals": goals,
        "timeline": timeline,
        "docking": docking,
        "dock_history": list(engine._dock_history),
        "channels": channels,
        "tasks": [{"task_id": t.task_id, "vehicle_id": t.vehicle_id, "zone": t.zone,
                   "channel": t.channel, "status": t.status, "progress": round(t.progress, 3)}
                  for t in engine.tasks],
        "events": [{"type": e["type"], "vehicle_id": e["vehicle_id"],
                    "batch_id": e["batch_id"], "message": e["message"]} for e in engine.events],
        "final_pose": None if not snap else {"x": snap["x"], "y": snap["y"],
                                             "speed": snap["speed"], "status": snap["status"]},
        "robot_soc": round(engine.robot.soc, 2),
        "anchor": [round(engine._dock_anchor[0], 2), round(engine._dock_anchor[1], 2)],
        "checks": {
            "goal_sent_to_zone_B": any(abs(g["scene"][0] - engine._dock_anchor[0]) < 0.5
                                       and abs(g["scene"][1] - engine._dock_anchor[1]) < 0.5
                                       for g in goals),
            "arrived_by_odom": bool(docking),
            "docking_outcome": (docking or {}).get("outcome"),
            "dock_ok_count": sum(1 for e in engine.events if e["type"] == "DOCK_OK"),
            "charging_channels": sum(1 for ch in engine.channels if ch.state == "CHARGING"),
        },
    }
    out = os.path.join(ROOT, "results", "r52_live_check.json")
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
