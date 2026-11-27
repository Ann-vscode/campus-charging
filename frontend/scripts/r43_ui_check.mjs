/**
 * R4.3 前端交互自动化验收（CDP，无第三方依赖）。
 * 用真实浏览器跑通：启动系统 → 点击地图放置临时路障 → 导出 CSV/JSON，并截图。
 * 仅用于验收，不参与打包。
 */
import fs from 'node:fs';

const CDP = process.env.CDP || 'http://127.0.0.1:9222';
const URL = process.env.APP_URL || 'http://localhost:4173/';
const DL = process.env.DL_DIR || 'D:\\WSL\\dl_r43';
const SHOT = process.env.SHOT || 'D:\\WSL\\r43_ui.png';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const list = await (await fetch(`${CDP}/json/list`)).json();
  const page = list.find((t) => t.type === 'page');
  if (!page) throw new Error('未找到 page 目标');

  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    ws.addEventListener('open', res, { once: true });
    ws.addEventListener('error', rej, { once: true });
  });

  let seq = 0;
  const pending = new Map();
  ws.addEventListener('message', (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      pending.get(msg.id)(msg);
      pending.delete(msg.id);
    }
  });
  const send = (method, params = {}) =>
    new Promise((res) => {
      const id = ++seq;
      pending.set(id, res);
      ws.send(JSON.stringify({ id, method, params }));
    });

  const evalJs = async (expression) => {
    const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (r.result?.exceptionDetails) throw new Error(JSON.stringify(r.result.exceptionDetails));
    return r.result?.result?.value;
  };

  await send('Page.enable');
  await send('Runtime.enable');
  fs.mkdirSync(DL, { recursive: true });
  await send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: DL, eventsEnabled: true });
  await send('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1100, deviceScaleFactor: 1, mobile: false,
  });

  await send('Page.navigate', { url: URL });
  await sleep(2500);

  const title = await evalJs('document.querySelector("h1")?.textContent || ""');
  console.log('[1] 页面标题:', title);

  // 启动系统
  const started = await evalJs(`(()=>{const b=[...document.querySelectorAll('button')].find(x=>x.textContent.includes('启动系统'));if(!b)return 'no-btn';b.click();return b.disabled?'disabled':'clicked';})()`);
  console.log('[2] 启动系统:', started);
  await sleep(3000);

  // 读取事件条数（确认 Mock 已开始产事件）
  const evBefore = await evalJs('document.querySelectorAll(".event-item").length');
  console.log('[3] 启动后事件条数:', evBefore);

  // 在 svg 上按场景坐标 (60, 25) 派发真实鼠标点击
  const geo = await evalJs(`(()=>{const s=document.querySelector('svg.campus-map');const r=s.getBoundingClientRect();return {left:r.left,top:r.top,w:r.width,h:r.height};})()`);
  const tx = geo.left + (60 * 10 / 1460) * geo.w;
  const ty = geo.top + (25 * 10 / 500) * geo.h;
  for (const type of ['mousePressed', 'mouseReleased']) {
    await send('Input.dispatchMouseEvent', { type, x: tx, y: ty, button: 'left', clickCount: 1 });
  }
  console.log('[4] 地图点击坐标:', geo, '→ px', Math.round(tx), Math.round(ty), '（目标场景坐标约 60,25）');
  await sleep(500);

  const obText = await evalJs(`(()=>{const t=[...document.querySelectorAll('.event-item .ev-msg')].map(n=>n.textContent);return t.slice(0,3);})()`);
  console.log('[5] 最新事件:', obText);
  const obsCount = await evalJs(
    `[...document.querySelectorAll('.map-panel svg circle')].filter(c=>c.getAttribute('stroke')==='#ff5252').length`,
  );
  console.log('[6] 地图上临时路障图形数:', obsCount);

  // 控制条「添加临时路障」连点两次：确认按钮不是死按钮，且不会堆在同一点
  for (let i = 0; i < 2; i += 1) {
    const r = await evalJs(`(()=>{const b=[...document.querySelectorAll('button')].find(x=>x.textContent.includes('添加临时路障'));if(!b)return 'no-btn';b.click();return 'clicked';})()`);
    console.log(`[6b] 第 ${i + 1} 次点击「添加临时路障」:`, r);
    await sleep(300);
  }
  await sleep(300);
  const obsCount2 = await evalJs(
    `[...document.querySelectorAll('.map-panel svg circle')].filter(c=>c.getAttribute('stroke')==='#ff5252').length`,
  );
  console.log('[6c] 连点两次后路障数:', obsCount2, '（期望 3 = 1 次地图点击 + 2 次按钮）');
  console.log('[6d] 最近两条障碍事件:', await evalJs(
    `[...document.querySelectorAll('.event-item .ev-msg')].map(n=>n.textContent).filter(t=>t.includes('临时路障')).slice(0,2)`,
  ));

  // 导出 CSV / JSON
  const clickBtn = (label) => `(()=>{const b=[...document.querySelectorAll('button')].find(x=>x.textContent.trim()==='${label}');if(!b)return 'no-btn';b.click();return b.disabled?'disabled':'clicked';})()`;
  console.log('[7] 导出 CSV:', await evalJs(clickBtn('导出 CSV')));
  await sleep(800);
  console.log('[8] 导出 JSON:', await evalJs(clickBtn('导出 JSON')));
  await sleep(800);

  const files = fs.existsSync(DL) ? fs.readdirSync(DL) : [];
  console.log('[9] 下载目录文件:', files);

  const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  fs.writeFileSync(SHOT, Buffer.from(shot.result.data, 'base64'));
  console.log('[10] 截图已保存:', SHOT, fs.statSync(SHOT).size, 'bytes');

  // 滚到底部，单独拍「事件日志 + 导出按钮」区域
  await evalJs('window.scrollTo(0, document.body.scrollHeight)');
  await sleep(600);
  const shot2 = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  const shot2Path = SHOT.replace(/\.png$/, '_events.png');
  fs.writeFileSync(shot2Path, Buffer.from(shot2.result.data, 'base64'));
  console.log('[10b] 事件日志区截图:', shot2Path, fs.statSync(shot2Path).size, 'bytes');
  console.log('[10c] 导出按钮可见:', await evalJs(
    `[...document.querySelectorAll('.event-actions button')].map(b=>b.textContent.trim()+(b.disabled?'(禁用)':'(可用)')).join(' / ')`,
  ));

  const status = await evalJs(`(()=>{const s=document.querySelector('.control-status')?.textContent||'';return s.replace(/\\s+/g,' ').trim();})()`);
  console.log('[11] 控制条状态:', status);

  ws.close();
}

main().catch((e) => {
  console.error('FAILED:', e);
  process.exit(1);
});
