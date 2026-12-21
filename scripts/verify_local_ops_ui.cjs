'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('../desktop/electron/node_modules/playwright');
const { pathToFileURL } = require('node:url');

const root = path.resolve(__dirname, '..');
const evidenceRoot = path.resolve(root, process.env.JIURI_LOCAL_OPS_EVIDENCE
  || 'artifacts/local-ops-p6-20261122');
fs.mkdirSync(evidenceRoot, { recursive: true });
const runDir = fs.mkdtempSync(path.join(evidenceRoot, 'browser-'));

let cancelledTasks = [];
const overviewFixture = {
  scope: 'single-user-local',
  generated_at: '2026-11-22T09:12:00Z',
  runtime: { app_version: '2.5.1', api_version: 'v1', db_schema_version: 24, db_ok: true },
  tasks: { total: 5, queued: 1, running: 1, cancelling: 0, succeeded: 2, failed: 0, cancelled: 0, interrupted: 1 },
  pending: { confirmations: 1, unknown_submissions: 1, pending_submissions: 0 },
  models: {
    total_providers: 2,
    configured_uses: 3,
    unconfigured_uses: 4,
    uses: [
      { use: 'chat', label: '对话', configured: true, provider_name: '本地网关', model_id: 'gpt-6.2-astra', protocol: 'openai', gap_reason: null },
      { use: 'vision', label: '看图', configured: true, provider_name: '本地网关', model_id: 'gpt-6.2-astra', protocol: 'openai', gap_reason: null },
      { use: 'image', label: '文生图', configured: false, provider_name: null, model_id: null, protocol: null, gap_reason: '未分配模型' },
      { use: 'video_t2v', label: '文生视频', configured: false, provider_name: null, model_id: null, protocol: null, gap_reason: '未分配模型' },
      { use: 'video_i2v', label: '图生视频', configured: false, provider_name: null, model_id: null, protocol: null, gap_reason: '未分配模型' },
      { use: 'video_r2v', label: '参考生视频', configured: false, provider_name: null, model_id: null, protocol: null, gap_reason: '未分配模型' },
      { use: 'tts', label: '配音', configured: true, provider_name: 'Crun', model_id: 'voice-v1', protocol: 'crun', gap_reason: null },
    ],
  },
  usage: {
    ledger_available: false,
    total_cost_cny: null,
    total_tokens: 18420,
    note: '当前本机账本无真实费用字段，费用显示未知、不按请求数推算；Token 仅汇总账本中实际记录的数据。',
  },
};

const tasksFixture = [
  {
    task_id: 'T-ops-run-1',
    client_request_id: 'req-ops-1',
    type: 'mix',
    state: 'running',
    stage: 'render',
    progress: 0.55,
    message: '正在混剪 5 条 9:16 样片',
    duration_ms: 4200,
    created_at: '2026-11-22T09:10:00Z',
    started_at: '2026-11-22T09:10:01Z',
    finished_at: null,
    error_code: null,
    error_message: null,
    can_cancel: true,
  },
  {
    task_id: 'T-ops-int-2',
    client_request_id: 'req-ops-2',
    type: 'replicate',
    state: 'interrupted',
    stage: 'interrupted',
    progress: 0.2,
    message: '服务重启导致任务中断，未自动恢复',
    duration_ms: 1900,
    created_at: '2026-11-22T09:05:00Z',
    started_at: '2026-11-22T09:05:01Z',
    finished_at: '2026-11-22T09:05:03Z',
    error_code: 'E_INTERRUPTED',
    error_message: '服务重启导致任务中断，未自动恢复',
    can_cancel: false,
  },
];

const auditFixture = {
  total: 2,
  events: [
    {
      id: 'task::T-ops-run-1:2026-11-22T09:10:00Z',
      source: 'task',
      event_type: 'running',
      session_id: null,
      ref_id: 'T-ops-run-1',
      summary: '正在混剪 5 条 9:16 样片',
      usage_tokens: null,
      cost_cny: null,
      created_at: '2026-11-22T09:10:00Z',
    },
    {
      id: 'agent_session:S-1:run-1:2026-11-22T09:08:00Z',
      source: 'agent_session',
      event_type: 'tool_result',
      session_id: 'S-1',
      ref_id: 'run-1',
      summary: '完成真实测试素材扫描（2 段 MP4）',
      usage_tokens: 18420,
      cost_cny: null,
      created_at: '2026-11-22T09:08:00Z',
    },
  ],
  usage_note: overviewFixture.usage.note,
};

function json(res, status, data) {
  res.statusCode = status;
  res.setHeader('content-type', 'application/json');
  res.end(JSON.stringify(data));
}

async function run() {
  let server;
  let browser;
  const pageErrors = [];
  const screenshots = [];
  const layouts = [];
  try {
    const { createServer } = await import(pathToFileURL(
      path.join(root, 'frontend/node_modules/vite/dist/node/index.js')).href);
    server = await createServer({
      root: path.join(root, 'frontend'),
      configFile: path.join(root, 'frontend/vite.config.ts'),
      cacheDir: path.join(runDir, 'vite-cache'),
      optimizeDeps: { noDiscovery: true, include: [], entries: [] },
      server: { host: '127.0.0.1', port: 0, strictPort: false, open: false, proxy: {}, hmr: false },
      plugins: [{
        name: 'local-ops-p6-fixture',
        configureServer(vite) {
          vite.middlewares.use((req, res, next) => {
            const url = new URL(req.url || '/', 'http://127.0.0.1');
            if (!/^\/api(?:\/|$)/.test(url.pathname)) return next();
            const method = String(req.method || 'GET').toUpperCase();
            const ep = url.pathname.replace(/^\/api(?:\/v1)?/, '');
            if (method === 'POST' && /^\/tasks\/([^/]+)\/cancel$/.test(ep)) {
              const id = /^\/tasks\/([^/]+)\/cancel$/.exec(ep)[1];
              cancelledTasks.push(id);
              return json(res, 200, { ok: true, task_id: id, state: 'cancelling' });
            }
            if (ep === '/health') return json(res, 200, { ok: true, app: { version: '2.5.1', api_version: 'v1' }, legacy: { ready: true, available: true } });
            if (ep === '/agent/status') return json(res, 200, { ready: true, configured: true, reason: '' });
            if (ep === '/agent/selection/agent') return json(res, 200, { session_id: '', revision: 0 });
            if (ep === '/tasks') return json(res, 200, { tasks: [] });
            if (ep === '/settings/models') return json(res, 200, { providers: [], assignments: {} });
            if (ep === '/projects') return json(res, 200, { projects: [], count: 0 });
            if (ep === '/ops/local/overview') return json(res, 200, overviewFixture);
            if (ep === '/ops/local/tasks') {
              const st = url.searchParams.get('state') || '';
              const items = st ? tasksFixture.filter(t => t.state === st) : tasksFixture;
              return json(res, 200, { total: items.length, items });
            }
            if (ep === '/ops/local/audit') return json(res, 200, auditFixture);
            return json(res, 200, {});
          });
        },
      }],
    });
    await server.listen();
    const { port } = server.httpServer.address();
    const baseUrl = `http://127.0.0.1:${port}/`;

    const executablePath = [
      process.env.CHROME_PATH,
      'C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    ].find(file => file && fs.existsSync(file));
    assert.ok(executablePath, '找不到系统 Chrome/Edge');
    browser = await chromium.launch({ executablePath, headless: true });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on('pageerror', err => pageErrors.push(err.message));

    await page.goto(baseUrl, { waitUntil: 'networkidle' });
    await page.locator('[data-view="local-ops"]').click();
    await page.locator('[data-testid="local-ops-view"]').waitFor({ state: 'visible', timeout: 10000 });
    await page.locator('[data-testid="ops-metric-usage"]').waitFor({ state: 'visible' });

    const overviewText = await page.locator('[data-testid="local-ops-view"]').textContent();
    assert.ok(overviewText.includes('单机本机模式'));
    assert.ok(overviewText.includes('未知'));
    assert.ok(overviewText.includes('18,420'));
    assert.ok(overviewText.includes('1 条状态未知提交'));
    assert.ok(overviewText.includes('托管团队版'));

    const shotOverview = path.join(runDir, 'local-ops-overview-1440x900.png');
    await page.screenshot({ path: shotOverview });
    screenshots.push(shotOverview);

    const checkOverflow = async (label, vw, vh) => {
      await page.setViewportSize({ width: vw, height: vh });
      await page.waitForTimeout(150);
      const metrics = await page.evaluate(() => ({
        docWidth: document.documentElement.clientWidth,
        docScroll: document.documentElement.scrollWidth,
      }));
      assert.ok(metrics.docScroll <= metrics.docWidth + 1, `${label} 横向溢出: ${metrics.docScroll} > ${metrics.docWidth}`);
      layouts.push({ label, viewport: `${vw}x${vh}`, ...metrics });
    };

    await checkOverflow('overview-1440', 1440, 900);

    // 任务队列 + 二次确认取消
    await page.locator('[data-testid="ops-tab-tasks"]').click();
    await page.locator('[data-testid="ops-task-row-T-ops-run-1"]').waitFor({ state: 'visible' });
    await page.locator('[data-testid="ops-cancel-trigger-T-ops-run-1"]').click();
    assert.equal(cancelledTasks.length, 0, '未确认前不得调用取消');
    await page.locator('[data-testid="ops-cancel-confirm-T-ops-run-1"]').click();
    await page.locator('[data-testid="ops-action-message"]').waitFor({ state: 'visible' });
    assert.deepEqual(cancelledTasks, ['T-ops-run-1']);
    const shotTasks = path.join(runDir, 'local-ops-tasks-1440x900.png');
    await page.screenshot({ path: shotTasks });
    screenshots.push(shotTasks);

    // 模型与通道
    await page.locator('[data-testid="ops-tab-models"]').click();
    await page.locator('[data-testid="ops-model-row-chat"]').waitFor({ state: 'visible' });
    await page.locator('[data-testid="ops-model-filter"]').selectOption('image');
    assert.equal(await page.locator('[data-testid="ops-model-row-chat"]').count(), 0);
    assert.equal(await page.locator('[data-testid="ops-model-row-image"]').count(), 1);

    // 用量与审计
    await page.locator('[data-testid="ops-tab-audit"]').click();
    await page.locator('[data-testid="ops-panel-audit"]').waitFor({ state: 'visible' });
    assert.ok((await page.locator('[data-testid="ops-panel-audit"]').textContent()).includes('完成真实测试素材扫描'));

    // 窄屏 390x844
    await page.locator('[data-testid="ops-tab-overview"]').click();
    await checkOverflow('overview-390', 390, 844);
    const shotNarrow = path.join(runDir, 'local-ops-overview-390x844.png');
    await page.screenshot({ path: shotNarrow });
    screenshots.push(shotNarrow);

    assert.deepEqual(pageErrors, [], `存在页面错误: ${pageErrors.join('; ')}`);
    const reportPath = path.join(runDir, 'local-ops-report.json');
    const summary = { ok: true, layouts, cancelledTasks, pageErrors, screenshots, report: reportPath };
    fs.writeFileSync(reportPath, JSON.stringify(summary, null, 2));
    console.log(JSON.stringify(summary));
  } finally {
    if (browser) await browser.close();
    if (server) await server.close();
  }
}

run().catch(err => {
  console.error(err);
  process.exitCode = 1;
});
