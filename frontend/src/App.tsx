/**
 * 主监控页面装配（R1.3 最小闭环）。
 * 页面顶部显著标注「仿真模式 · 模拟车辆数据」。
 */
import { useState } from 'react';
import { CampusMap } from './components/CampusMap';
import { ChargeChannels } from './components/ChargeChannels';
import { ControlBar } from './components/ControlBar';
import { EventLog } from './components/EventLog';
import { TaskPanel } from './components/TaskPanel';
import type { Obstacle } from './types';
import { useSimulation } from './useSimulation';

export default function App() {
  const sim = useSimulation();
  const [obstacles, setObstacles] = useState<Obstacle[]>([]);

  /**
   * 放置临时路障：同一位置 1 m 内不重复堆叠，最多保留 12 个（超出丢弃最早的一个）。
   * 返回是否真的放下了，便于调用处给出反馈。
   */
  const handleObstacleAt = (x: number, y: number): boolean => {
    if (obstacles.some((o) => Math.hypot(o.x - x, o.y - y) < 1.0)) return false;
    sim.addObstacle(x, y);
    setObstacles((prev) => [...prev, { x, y, radius: 1.5 }].slice(-12));
    return true;
  };

  /** 控制条按钮：从 (75,30) 起在附近找一个没被占的点，保证每次点击都有可见反馈（间距 3 m 免重叠） */
  const handleObstacle = () => {
    const cands: [number, number][] = [
      [75, 30], [75, 33], [75, 27], [78, 30], [72, 30],
      [78, 33], [72, 33], [78, 27], [72, 27], [75, 36],
      [81, 30], [75, 24], [69, 30],
    ];
    const free = cands.find(([x, y]) => !obstacles.some((o) => Math.hypot(o.x - x, o.y - y) < 1.0));
    if (free) handleObstacleAt(free[0], free[1]);
  };

  const handleReset = () => {
    sim.reset();
    setObstacles([]);
  };

  return (
    <div className="app">
      <header className="app-header">
        <div className="title-block">
          <h1>校园共享电动车移动集群充电仿真系统</h1>
          <div className="subtitle">监控平台 · 前端完整版（R4.1–R4.3）</div>
        </div>
        <div className="mode-banner">仿真模式 · 模拟车辆数据</div>
        <div className="header-meta">
          <span>数据源：<b>{sim.mode === 'mock' ? '内置 Mock' : '真实后端'}</b></span>
          <span>场景：campus_basic.yaml（30 辆 / 5 路通道）</span>
        </div>
      </header>

      {sim.error && (
        <div className="error-banner" role="alert">
          提示：{sim.error}（若未启动后端，请保持默认 Mock 模式或在 .env.local 中设置 VITE_USE_MOCK=true）
        </div>
      )}

      <main className="dashboard">
        <div className="slot-map">
          <CampusMap
            vehicles={sim.state.vehicles}
            robot={sim.state.robot}
            tasks={sim.state.tasks}
            obstacles={obstacles}
            onPlaceObstacle={handleObstacleAt}
          />
        </div>

        <div className="slot-right">
          <TaskPanel
            tasks={sim.state.tasks}
            vehicles={sim.state.vehicles}
            robot={sim.state.robot}
            clock={sim.state.clock}
          />
          <ChargeChannels channels={sim.state.channels} />
        </div>

        <div className="slot-control">
          <ControlBar
            clock={sim.state.clock}
            tick={sim.state.tick}
            connection={sim.connection}
            mode={sim.mode}
            onStart={() => sim.start(sim.state.clock.speed)}
            onPause={sim.pause}
            onResume={sim.resume}
            onReset={handleReset}
            onSpeed={sim.setSpeed}
            onObstacle={handleObstacle}
          />
        </div>

        <div className="slot-events">
          <EventLog events={sim.state.events} />
        </div>
      </main>

      <footer className="app-footer">
        本系统为课程项目仿真演示，所有车辆、机器人、电量、路径、事件均为
        <b> 仿真模式 · 模拟车辆数据</b>，非真实车辆数据。
      </footer>
    </div>
  );
}
