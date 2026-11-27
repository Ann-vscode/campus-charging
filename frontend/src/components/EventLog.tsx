/**
 * 事件日志：按事件类型筛选 + 列表（最新在上）+ 日志导出（CSV / JSON）。
 * 导出文件内置「仿真模式 · 模拟车辆数据」标识，避免被误当作真实数据。
 */
import { useState } from 'react';
import type { EventType, TaskEvent } from '../types';
import { EVENT_TYPES, EVENT_TYPE_LABEL, formatSimTime } from '../types';

const SIM_TAG = '仿真模式·模拟车辆数据';

interface Props {
  events: TaskEvent[];
}

/** 文件名时间戳：本地时间 YYYYMMDD-HHMM */
function fileStamp(): string {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}`;
}

function saveBlob(name: string, text: string, mime: string): void {
  const blob = new Blob([text], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function csvCell(v: string | number): string {
  const s = String(v);
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

export function EventLog({ events }: Props) {
  const [filter, setFilter] = useState<EventType | 'ALL'>('ALL');
  const shown = filter === 'ALL' ? events : events.filter((e) => e.type === filter);

  const exportCsv = () => {
    const header = ['序号', '仿真时间', '时间戳(ISO)', '事件类型', '类型代码', '车辆', '批次', '事件ID', '事件内容', '数据性质'];
    const rows = shown.map((e, i) => [
      i + 1, formatSimTime(e.timestamp), e.timestamp, EVENT_TYPE_LABEL[e.type], e.type,
      e.vehicle_id, e.batch_id, e.event_id, e.message, SIM_TAG,
    ]);
    const text = '\uFEFF' + [header, ...rows].map((r) => r.map(csvCell).join(',')).join('\r\n');
    saveBlob(`campus_events_${filter.toLowerCase()}_${fileStamp()}.csv`, text, 'text/csv;charset=utf-8');
  };

  const exportJson = () => {
    const payload = {
      meta: {
        数据性质: SIM_TAG,
        导出时间: new Date().toISOString(),
        筛选类型: filter === 'ALL' ? '全部类型' : EVENT_TYPE_LABEL[filter],
        条数: shown.length,
        说明: '本文件由校园共享电动车移动集群充电仿真系统生成，全部为仿真数据。',
      },
      events: shown,
    };
    saveBlob(`campus_events_${filter.toLowerCase()}_${fileStamp()}.json`, JSON.stringify(payload, null, 2), 'application/json');
  };

  return (
    <section className="panel event-log">
      <h2 className="panel-title">
        事件日志 <span className="tag-sim">仿真</span>
        <span className="panel-sub">类型筛选 · 最新在上 · 可导出</span>
      </h2>

      <div className="event-filter">
        <label htmlFor="event-filter-select">筛选类型</label>
        <select
          id="event-filter-select"
          value={filter}
          onChange={(e) => setFilter(e.target.value as EventType | 'ALL')}
        >
          <option value="ALL">全部类型</option>
          {EVENT_TYPES.map((t) => (
            <option key={t} value={t}>{EVENT_TYPE_LABEL[t]}</option>
          ))}
        </select>
        <span className="muted">共 {shown.length} 条（仿真数据）</span>

        <div className="event-actions">
          <button className="btn btn-mini" onClick={exportCsv} disabled={shown.length === 0}>
            导出 CSV
          </button>
          <button className="btn btn-mini" onClick={exportJson} disabled={shown.length === 0}>
            导出 JSON
          </button>
        </div>
      </div>

      <ul className="event-list">
        {shown.length === 0 && <li className="muted event-empty">暂无事件，点击「启动系统」开始仿真演示。</li>}
        {shown.map((e) => (
          <li key={e.event_id} className={`event-item ev-${e.type.toLowerCase()}`}>
            <span className="ev-time">{formatSimTime(e.timestamp)}</span>
            <span className="ev-type">{EVENT_TYPE_LABEL[e.type]}</span>
            <span className="ev-vehicle">{e.vehicle_id}</span>
            <span className="ev-msg">{e.message}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
