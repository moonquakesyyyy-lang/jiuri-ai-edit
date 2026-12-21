'use strict';
/**
 * T01 窗口/缩放视觉矩阵（Electron 薄壳，Playwright _electron）。
 *
 * 矩阵：1024x768 / 1366x768 / 1920x1080 × 100% / 125% / 150%，共 9 格。
 * 每格做**真实**检查并留证据（不是静态截图集）：
 *   - 实际内容区尺寸（窗框可能吃掉像素，记录实测值而不是请求值）
 *   - 无横向溢出（scrollWidth 超过 clientWidth 即失败）
 *   - 主内容区可见、可交互元素（按钮/输入框）数量与最小命中尺寸
 *   - 键盘可达：连按 Tab，焦点必须在多个可聚焦元素之间真实移动
 *   - 每格一张 PNG 截图
 *
 * 深度边界（写清楚，不冒充完整视觉走查）：
 *   - 本脚本不判断「滚到配置尾部时按钮是否被遮」这类语义布局，
 *     也不断言设计稿像素；scrollIntoView 和程序化滚动不证明滚轮/键盘可达。
 *     只覆盖默认页面；中心点命中和矩形裁切是诊断证据，不代表完整视觉验收。
 *   - 产品声明最小窗口 1024x640（desktop/electron/main.cjs），矩阵下界与之一致。
 *
 * 退出码：0 全过；1 有格子失败；2 环境冲突（窗口/缩放不可设置）；3 启动受阻。
 */
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const SHELL_DIR = path.join(ROOT, 'desktop', 'electron');
const RUN_ID = process.env.JIURI_RUN_ID || 'manual';
const EVIDENCE = process.env.JIURI_EVIDENCE_DIR
  ? path.resolve(process.env.JIURI_EVIDENCE_DIR)
  : path.join(ROOT, 'docs', 'evidence', 'electron-shell', RUN_ID);
const DATA_DIR = path.join(ROOT, '.pytest-tmp-gui-matrix', RUN_ID);
const SHOT_DIR = path.join(EVIDENCE, 'visual');
const LOG_PATH = path.join(EVIDENCE, 'p7-view-matrix.log');

const WINDOWS = [
  { width: 1024, height: 768 },
  { width: 1366, height: 768 },
  { width: 1920, height: 1080 },
];

/** CDP DPI 仿真，不代表真实系统 DPI。 */
const DPI_CELLS = [1.25, 1.5];
/** 1024x768@150% 是上一轮报告里「按钮被切掉」的现场，必须收进矩阵。 */
const DPI_SIZES = [
  { width: 1024, height: 768 },
  { width: 1366, height: 768 },
];
const ZOOMS = [1.0, 1.25, 1.5];
const TAB_STOPS = 6;
const MIN_HIT = 24; // CSS px，低于这个值认为点击目标过小

// Evidence is immutable: never reuse a run that already has any of our outputs.
const outputNames = WINDOWS.flatMap((size) => ZOOMS.map((zoom) =>
  `${size.width}x${size.height}-z${Math.round(zoom * 100)}.png`))
  .concat(DPI_SIZES.flatMap((size) => DPI_CELLS.map((dpi) =>
    `${size.width}x${size.height}-z100-dpi${Math.round(dpi * 100)}.png`)));
if ([LOG_PATH, path.join(EVIDENCE, 'p7-view-matrix.json'), ...outputNames.map((name) => path.join(SHOT_DIR, name))].some((file) => fs.existsSync(file))) {
  throw new Error(`拒绝覆盖既有矩阵证据: ${EVIDENCE}`);
}
fs.mkdirSync(EVIDENCE, { recursive: true });
fs.mkdirSync(DATA_DIR, { recursive: true });
fs.mkdirSync(SHOT_DIR, { recursive: true });

const lines = [];
function log(text) {
  const line = `[${new Date().toISOString()}] ${text}`;
  lines.push(line);
  process.stdout.write(line + '\n');
}

function appExePath() {
  if (process.env.JIURI_APP_EXE) return process.env.JIURI_APP_EXE;
  return path.join(ROOT, 'dist', 'electron-candidate', 'win-unpacked', '九日AI剪辑.exe');
}

async function main() {
  const { _electron } = require(path.join(SHELL_DIR, 'node_modules', 'playwright'));
  const exe = appExePath();
  if (!fs.existsSync(exe)) {
    log(`启动受阻：找不到候选主程序 ${exe}`);
    return 3;
  }
  if (process.env.ELECTRON_RUN_AS_NODE) delete process.env.ELECTRON_RUN_AS_NODE;

  const env = { ...process.env, JIURI_COMPAT_MODE: '1', JIURI_RUN_ID: RUN_ID };
  delete env.ELECTRON_RUN_AS_NODE;

  log(`runId=${RUN_ID} exe=${exe} data=${DATA_DIR}`);
  const app = await _electron.launch({
    executablePath: exe,
    args: [`--data-dir=${DATA_DIR}`, '--compat-mode'],
    env,
    timeout: 120000,
  });

  const cells = [];
  try {
    const win = await app.firstWindow({ timeout: 120000 });
    await win.waitForFunction(
      () => Boolean(window.__JIURI_BOOTSTRAP__ && document.querySelector('#app')),
      null,
      { timeout: 120000 },
    );
    await win.waitForTimeout(1500);

    for (const size of WINDOWS) {
      for (const zoom of ZOOMS) {
        const cell = await runCell(app, win, size, zoom);
        cells.push(cell);
        log(`${cell.ok ? 'PASS' : 'FAIL'} ${cell.label} :: ${cell.detail}`);
      }
    }

    // 真 DPI 仿真格：1024x768@150% 是上一轮报出「按钮被切掉」的现场。
    // setZoomFactor 只放大页面，不改 CSS 视口，测不出「150% 下可用区只剩 683x512」，
    // 所以单独用 CDP device metrics 再加一组。
    for (const dpi of DPI_CELLS) {
      for (const size of DPI_SIZES) {
        const cell = await runCell(app, win, size, 1, dpi);
        cells.push(cell);
        log(`${cell.ok ? 'PASS' : 'FAIL'} ${cell.label} :: ${cell.detail}`);
      }
    }
  } finally {
    try { await app.close(); } catch { /* 已退出 */ }
  }

  const failed = cells.filter((cell) => !cell.ok).length;
  const summary = {
    runId: RUN_ID,
    appExe: exe,
    windows: WINDOWS,
    zooms: ZOOMS,
    cells,
    passed: cells.length - failed,
    failed,
  };
  fs.writeFileSync(path.join(EVIDENCE, 'p7-view-matrix.json'),
    JSON.stringify(summary, null, 2), 'utf8');
  fs.writeFileSync(LOG_PATH, lines.join('\n') + '\n', 'utf8');
  log(`SUMMARY cells=${cells.length} pass=${summary.passed} fail=${failed}`);
  return failed === 0 ? 0 : 1;
}

async function runCell(app, win, size, zoom, dpi) {
  const label = dpi
    ? `${size.width}x${size.height}@${Math.round(dpi * 100)}%-dpi`
    : `${size.width}x${size.height}@${Math.round(zoom * 100)}%`;
  const shot = path.join(SHOT_DIR, `${size.width}x${size.height}-z${Math.round(zoom * 100)}`
    + `${dpi ? `-dpi${Math.round(dpi * 100)}` : ''}.png`);
  let cdp = null;
  try {
    // 1) 内容区尺寸：请求值可能被 minWidth/minHeight 夹住，实测值才是真的
    //    DPI 格：屏幕物理像素 → DIP 要除以缩放比，这才是 150% 下的真实窗口尺寸
    const requestW = dpi ? Math.round(size.width / dpi) : size.width;
    const requestH = dpi ? Math.round(size.height / dpi) : size.height;
    const content = await app.evaluate(async ({ BrowserWindow }, payload) => {
      const win = BrowserWindow.getAllWindows()[0];
      if (payload.simulateWorkArea) {
        // DPI 格模拟「主屏可用区 = 请求尺寸」。产品 main.cjs 的 fitWindowSize 规则是
        // min(设计下限 1024x640, 可用区)，本机真实可用区更大，这里按同一规则施加，
        // 测的是「收敛后的最小尺寸下布局是否可用」，不是 screen API 本身。
        win.setMinimumSize(Math.min(1024, payload.width), Math.min(640, payload.height));
      }
      win.setContentSize(payload.width, payload.height);
      await new Promise((resolve) => setTimeout(resolve, 250));
      return win.getContentSize();
    }, { width: requestW, height: requestH, simulateWorkArea: Boolean(dpi) });
    const [actualW, actualH] = content;

    // Establish the host DPR independently of the previous page zoom.
    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].webContents.setZoomFactor(1));
    await win.waitForTimeout(250);
    const baselineDpr = await win.evaluate(() => window.devicePixelRatio);
    // Every cell starts with its own explicit zoom; never inherit the previous cell.
    const actualZoom = await app.evaluate(async ({ BrowserWindow }, factor) => {
      const contents = BrowserWindow.getAllWindows()[0].webContents;
      contents.setZoomFactor(factor);
      await new Promise((resolve) => setTimeout(resolve, 250));
      return contents.getZoomFactor();
    }, dpi ? 1 : zoom);
    if (dpi) {
      // 2a) CDP 仿真，不等同真实系统 DPI：改 devicePixelRatio 与 CSS 视口，
      //     比 setZoomFactor（只放大页面）更接近 1024x768@150% 的真实处境。
      cdp = await win.context().newCDPSession(win);
      await cdp.send('Emulation.setDeviceMetricsOverride', {
        width: actualW,
        height: actualH,
        deviceScaleFactor: dpi,
        mobile: false,
      });
    }
    await win.waitForTimeout(350);
    // Reset focus and every scroll position so the preceding cell cannot affect this one.
    await win.evaluate(() => {
      if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
      for (const el of document.querySelectorAll('*')) { el.scrollTop = 0; el.scrollLeft = 0; }
      window.scrollTo(0, 0);
    });

    // 3) 布局与可达性实测
    const probe = await win.evaluate((minHit) => {
      const doc = document.documentElement;
      const body = document.body;
      const scrollWidth = Math.max(doc.scrollWidth, body ? body.scrollWidth : 0);
      const clientWidth = doc.clientWidth || window.innerWidth;
      const viewW = window.innerWidth;
      const viewH = window.innerHeight;
      const visible = (el) => {
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden'
          && style.display !== 'none' && Number(style.opacity) > 0.05;
      };
      const controls = Array.from(document.querySelectorAll('button, [role="button"], input, textarea, select'))
        .filter(visible);
      const focusable = Array.from(document.querySelectorAll(
        'button, [role="button"], a[href], input, textarea, select, [tabindex]:not([tabindex="-1"])'))
        .filter((el) => visible(el) && !el.disabled);
      const small = controls.filter((el) => {
        const rect = el.getBoundingClientRect();
        return rect.width < minHit || rect.height < minHit;
      });
      const main = document.querySelector('#app > *, main, [role="main"]');
      const mainRect = main ? main.getBoundingClientRect() : null;

      // 裁切判定：区分「滚动可达」与「真的够不着」。
      // 只看矩形是否在视口内会把「在可滚区域内、滚一下就能看到」误判成缺陷；
      // 真正的缺陷是滚到底也拿不到（被 overflow:hidden 容器切死，或横向切掉）。
      const clipped = [];
      const reachableByScroll = [];
      const outOfView = (rect) => {
        if (rect.width === 0 || rect.height === 0) return false;
        return rect.left < -1 || rect.top < -1
          || rect.right > viewW + 1 || rect.bottom > viewH + 1;
      };
      const describe = (el) => {
        const text = (el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 20);
        return `${el.tagName}${el.id ? '#' + el.id : ''}:${text}`;
      };

      // 3a) 对话框 / 弹层：覆盖层不该要求滚动，必须整体可见
      for (const el of Array.from(document.querySelectorAll(
        '[role="dialog"], [aria-modal="true"], dialog[open], .modal, .dialog'))) {
        if (!visible(el)) continue;
        const rect = el.getBoundingClientRect();
        if (outOfView(rect)) {
          clipped.push(`对话框越界 ${describe(el)} `
            + `(${Math.round(rect.left)},${Math.round(rect.top)} `
            + `${Math.round(rect.width)}x${Math.round(rect.height)})`);
        }
      }

      const rectData = (el) => {
        const r = el.getBoundingClientRect();
        return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
      };
      const styleData = (el) => {
        const s = getComputedStyle(el);
        return { overflowX: s.overflowX, overflowY: s.overflowY, position: s.position, zIndex: s.zIndex, pointerEvents: s.pointerEvents, opacity: s.opacity };
      };
      const visibilityEvidence = [];
      // scrollIntoView is diagnostic only, not proof of wheel/keyboard reachability.
      for (const el of controls) {
        const rect = el.getBoundingClientRect();
        const beforeRect = rectData(el);
        const before = { right: Math.round(rect.right), bottom: Math.round(rect.bottom) };
        try {
          el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
        } catch { /* 老引擎没有即忽略 */ }
        const after = el.getBoundingClientRect();
        const ancestors = [];
        for (let parent = el.parentElement; parent; parent = parent.parentElement) {
          const s = getComputedStyle(parent);
          if (/(hidden|clip|scroll|auto)/.test(`${s.overflowX} ${s.overflowY}`)) {
            const r = parent.getBoundingClientRect();
            ancestors.push({ element: describe(parent), rect: rectData(parent), style: styleData(parent),
              // 与 outOfView 同一口径的 1px 容差：亚像素布局（如 bottom=768.3 vs 768）不算裁切
              clips: ((s.overflowX !== 'visible' && (after.left < r.left - 1 || after.right > r.right + 1)) ||
                (s.overflowY !== 'visible' && (after.top < r.top - 1 || after.bottom > r.bottom + 1))) });
          }
        }
        const cx = after.left + after.width / 2, cy = after.top + after.height / 2;
        const hit = cx >= 0 && cy >= 0 && cx < viewW && cy < viewH ? document.elementFromPoint(cx, cy) : null;
        // 禁用控件（含 .btn:disabled 的 pointer-events:none）命中测试必然穿透到父级，
        // 那不是「被遮挡」，单独记为 notHitTestable，不计入遮挡。
        const notHitTestable = Boolean(el.disabled) || getComputedStyle(el).pointerEvents === 'none';
        visibilityEvidence.push({ target: describe(el), before: beforeRect, after: rectData(el), style: styleData(el), ancestors,
          hit: hit ? { element: describe(hit), rect: rectData(hit), style: styleData(hit) } : null,
          notHitTestable,
          centerHit: Boolean(hit && (hit === el || el.contains(hit))) });
        if (outOfView(after) || ancestors.some((a) => a.clips)) {
          clipped.push(`够不着 ${describe(el)} before(right=${before.right},`
            + `bottom=${before.bottom}) after(right=${Math.round(after.right)},`
            + `bottom=${Math.round(after.bottom)}) view=${viewW}x${viewH}`);
        } else {
          reachableByScroll.push(describe(el));
        }
      }
      window.scrollTo(0, 0);

      // 3c) 遮挡判定：控件中心点做命中测试，打到底下的东西说明被盖住了
      const obstructed = visibilityEvidence.filter((item) => item.hit && !item.centerHit && !item.notHitTestable)
        .map((item) => `${item.target} ← ${item.hit.element}`);

      return {
        scrollWidth,
        clientWidth,
        innerWidth: viewW,
        innerHeight: viewH,
        controls: controls.length,
        focusable: focusable.length,
        smallTargets: small.length,
        smallSamples: small.slice(0, 3).map((el) => (el.textContent
          || el.getAttribute('aria-label') || el.tagName).trim().slice(0, 24)),
        mainVisible: Boolean(mainRect && mainRect.width > 0 && mainRect.height > 0),
        clipped: clipped.slice(0, 5),
        clippedCount: clipped.length,
        reachableByScroll: reachableByScroll.length,
        reachableSamples: reachableByScroll.slice(0, 3),
        obstructed: obstructed.slice(0, 5),
        obstructedCount: obstructed.length,
        visibilityEvidence,
        devicePixelRatio: window.devicePixelRatio,
      };
    }, MIN_HIT);

    // 4) 键盘可达：连按 Tab，焦点必须真的移动
    const stops = [];
    for (let index = 0; index < TAB_STOPS; index += 1) {
      await win.keyboard.press('Tab');
      const stop = await win.evaluate(() => {
        const el = document.activeElement;
        if (!el || el === document.body) return 'body';
        const label = (el.textContent || el.getAttribute('aria-label')
          || el.getAttribute('placeholder') || '').trim().slice(0, 20);
        return `${el.tagName}${el.id ? '#' + el.id : ''}:${label}`;
      });
      stops.push(stop);
    }
    const distinctStops = new Set(stops.filter((stop) => stop !== 'body')).size;

    // 5) 滚动到底：矮窗口下最容易出现「配置尾部够不着」
    const scrollDescent = await win.evaluate(() => {
      const root = document.scrollingElement || document.documentElement;
      const scrollers = [root, ...Array.from(document.querySelectorAll('*')).filter((el) => {
        const s = getComputedStyle(el);
        return el !== root && /(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight + 1;
      })];
      return scrollers.map((el) => {
        const before = el.scrollTop;
        const rect = el.getBoundingClientRect();
        const maxTop = Math.max(0, el.scrollHeight - el.clientHeight);
        el.scrollTop = maxTop;
        const after = el.scrollTop;
        el.scrollTop = before;
        return { element: `${el.tagName}${el.id ? '#' + el.id : ''}`, rect: { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom },
          overflowY: getComputedStyle(el).overflowY, scrollHeight: el.scrollHeight, clientHeight: el.clientHeight,
          before, after, maxTop, reached: after >= maxTop - 2, method: 'programmatic; not wheel or keyboard' };
      });
    });

    await win.screenshot({ path: shot, fullPage: false });

    const overflow = probe.scrollWidth - probe.clientWidth;
    const problems = [];
    const expectedZoom = dpi ? 1 : zoom;
    const expectedDpr = dpi || baselineDpr * zoom;
    const expectedViewport = { width: actualW / expectedZoom, height: actualH / expectedZoom };
    if (Math.abs(actualZoom - expectedZoom) > 0.01) problems.push(`zoom 实测 ${actualZoom} != ${expectedZoom}`);
    if (Math.abs(probe.devicePixelRatio - expectedDpr) > 0.03) problems.push(`DPR 实测 ${probe.devicePixelRatio} != ${expectedDpr}`);
    if (Math.abs(probe.innerWidth - expectedViewport.width) > 2 || Math.abs(probe.innerHeight - expectedViewport.height) > 2) problems.push(`viewport 实测 ${probe.innerWidth}x${probe.innerHeight} != ${expectedViewport.width}x${expectedViewport.height}`);
    if (actualW !== requestW || actualH !== requestH) problems.push(`内容区受限 请求=${requestW}x${requestH} 实测=${actualW}x${actualH}`);
    if (overflow > 1) problems.push(`横向溢出 ${overflow}px`);
    if (!probe.mainVisible) problems.push('主内容区不可见');
    if (probe.controls < 1) problems.push('没有可见控件');
    if (probe.focusable < 2) problems.push(`可聚焦元素过少 ${probe.focusable}`);
    if (distinctStops < 2) problems.push(`Tab 焦点未移动（${stops.join('|')}）`);
    // 下面三条是 A4 的实质强化：以前 smallTargets 只统计不判定，等于没测
    if (probe.smallTargets > 0) {
      problems.push(`命中区过小 ${probe.smallTargets} 个（<${MIN_HIT}px：`
        + `${probe.smallSamples.join('/')}）`);
    }
    if (probe.clippedCount > 0) {
      problems.push(`控件/弹层够不着 ${probe.clippedCount} 处（${probe.clipped.join('；')}）`);
    }
    if (probe.obstructedCount > 0) {
      problems.push(`控件被遮挡 ${probe.obstructedCount} 处（${probe.obstructed.join('；')}）`);
    }
    for (const scroller of scrollDescent) {
      if (!scroller.reached) problems.push(`容器滚动无法到底 ${scroller.element} maxTop=${scroller.maxTop} after=${scroller.after}`);
    }

    const detail = [
      `content=${actualW}x${actualH}`,
      `viewport=${probe.innerWidth}x${probe.innerHeight}`,
      `dpr=${probe.devicePixelRatio}`,
      `overflow=${overflow}`,
      `controls=${probe.controls}`,
      `focusable=${probe.focusable}`,
      `smallTargets=${probe.smallTargets}`,
      `clipped=${probe.clippedCount}`,
      `obstructed=${probe.obstructedCount}`,
      `scrollers=${scrollDescent.length}`, 
      `tabStops=${distinctStops}`,
      `shot=${path.basename(shot)}`,
      problems.length ? `problems=${problems.join('；')}` : 'ok',
    ].join(' ');

    return {
      label,
      requested: size,
      zoom,
      dpi: dpi || null,
      requestedContent: { width: requestW, height: requestH },
      actualContent: { width: actualW, height: actualH },
      state: { actualZoom, expectedZoom, baselineDpr, expectedDpr, expectedViewport, emulated: Boolean(dpi) },
      probe,
      stops,
      scrollDescent,
      screenshot: path.relative(EVIDENCE, shot).replace(/\\/g, '/'),
      ok: problems.length === 0,
      detail,
    };
  } catch (err) {
    return {
      label,
      requested: size,
      zoom,
      dpi: dpi || null,
      ok: false,
      detail: `异常: ${err && err.message ? err.message : String(err)}`,
    };
  } finally {
    if (cdp) {
      try { await cdp.send('Emulation.clearDeviceMetricsOverride'); } catch { /* 会话已关 */ }
      try { await cdp.detach(); } catch { /* 已分离 */ }
    }
  }
}

main().then((code) => process.exit(code)).catch((err) => {
  log(`启动受阻: ${err && err.stack ? err.stack : String(err)}`);
  try { fs.writeFileSync(LOG_PATH, lines.join('\n') + '\n', 'utf8'); } catch { /* 忽略 */ }
  process.exit(3);
});
