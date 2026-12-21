'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const root = path.resolve(__dirname, '..');
let base = process.env.JIURI_CREATION_BASE || '';
let origin = base ? new URL(base).origin : '';
const evidenceRoot = path.resolve(root, process.env.JIURI_CREATION_EVIDENCE
  || 'artifacts/creation-workbench-stage1-20261111');
fs.mkdirSync(evidenceRoot, { recursive: true });
const runDir = fs.mkdtempSync(path.join(evidenceRoot,
  `browser-${new Date().toISOString().replace(/[:.]/g, '-')}-`));
const sessionId = 'S-creation-fixture';
const alternateSessionId = 'S-creation-fixture-alternate';
let selectedFixtureSession = sessionId;
const draftStorageKey = 'jiuri_creation_drafts_v1';
const taskId = 'T-creation-fixture';
const projectList = {
  projects: [{ session_id: sessionId, workspace: 'agent', state: 'idle', created_at: '2026-11-11T00:00:00Z',
    updated_at: '2026-11-11T00:01:00Z', plan_revision: 3, title: '图书阅读场景', archived: 0,
    index_revision: 1, busy: false, summary: { kind: '批量混剪', asset_count: 1,
      task_count: 1, asset_names: ['图书讲解.mp4'], task_types: ['agent_plan'], excerpt: '做一个图书阅读场景视频',
      plan_revision: 3, workspace: 'agent', state: 'idle' } }], count: 1,
};
const fixtureTask = { task_id: taskId, client_request_id: 'creation-fixture', type: 'agent_plan',
  state: 'failed', stage: 'render_failed', progress: 41, seq: 1,
  output_dir: 'D:/fixture/output', result: null,
  error: { code: 'E_FIXTURE_RENDER', message: '本地验收任务：素材读取失败' },
  created_at: '2026-11-11T00:00:00Z', updated_at: '2026-11-11T00:01:00Z' };
const fixtureMessages = [
  { message_id: 'M-creation-fixture', role: 'user', text: '做一个图书阅读场景视频',
    run_id: '', ts: '2026-11-11T00:00:00Z' },
];
let allowMessageWrite = false;
let rejectMessageWrite = false;
const snapshot = {
  session: { session_id: sessionId, workspace: 'agent', state: 'idle',
    material_root: 'D:/fixture/books', output_dir: 'D:/fixture/output',
    plan_revision: 3, asset_manifest_revision: 1, last_run_id: '' },
  manifest: { revision: 1, assets: [{ asset_id: 'book-fixture', name: '图书讲解.mp4',
    path: 'D:/fixture/books/book.mp4', duration: 30 }], errors: [] },
  plan: { plan_id: 'P-creation-fixture', session_id: sessionId, revision: 3, mode: 'shots',
    asset_manifest_revision: 1, generated_by: 'fixture',
    options: { width: 1080, height: 1920, fps: 30, output_count: 1 },
    shots: [{ index: 0, asset_id: 'book-fixture', asset_name: '图书讲解.mp4',
      source_start_seconds: 0, source_end_seconds: 20,
      timeline_start_seconds: 0, timeline_end_seconds: 20 },
    { index: 1, asset_id: 'book-fixture', asset_name: '图书讲解.mp4',
      source_start_seconds: 20, source_end_seconds: 30,
      timeline_start_seconds: 20, timeline_end_seconds: 30 }],
    unsupported: [], rationale: '突出三年级阅读场景' },
  pending_confirmations: [{ confirmation_id: 'C-creation-fixture', action: 'start_render',
    args: {}, digest: 'fixture-digest', state: 'pending' }],
  active_run_id: '', watching_tasks: [], tools: [], events_seq: 0,
};
const fixtureEvents = [
  { type: 'tool_result', payload: { tool_call_id: 'TC-research', tool: 'research_web', ok: true,
    result: { sources: [{ title: '图书场景调研资料', url: 'https://example.com/book-research' }] } } },
  { type: 'tool_result', payload: { tool_call_id: 'TC-plan', tool: 'propose_plan', ok: true,
    result: { plan: snapshot.plan } } },
  { type: 'execution_result', payload: { task_id: taskId, kind: 'render', state: 'failed', files: [],
    text: '本地验收任务失败', error: fixtureTask.error, output_dir: 'D:/fixture/output' } },
].map((event, index) => ({ session_id: sessionId, run_id: 'R-fixture-history', seq: index + 1,
  timestamp: '2026-11-11T00:00:00Z', ...event }));
const report = { ok: false, base: origin, sessionId, startedAt: new Date().toISOString(),
  checks: [], requests: [], pageErrors: [], consoleErrors: [], unexpectedApi: [],
  blockedExternal: [], screenshots: [], layouts: [], scrollInteractions: [], contentCaptures: [],
  counters: { postMessage: 0, callTool: 0, createTask: 0, createSession: 0,
    writes: 0, supplierRequests: 0, fixtureMessageWrites: 0, blockedWrites: 0 }, paidCalls: 0 };

function fixture(url) {
  const endpoint = url.pathname.replace(/^\/api(?:\/v1)?/, '');
  if (endpoint.startsWith(`/agent/sessions/${alternateSessionId}`)) {
    const alternate = fixture(new URL(url.href.replace(alternateSessionId, sessionId)));
    if (endpoint === `/agent/sessions/${alternateSessionId}`) {
      return { ...alternate, session: { ...alternate.session, session_id: alternateSessionId },
        plan: { ...alternate.plan, session_id: alternateSessionId } };
    }
    if (endpoint === `/agent/sessions/${alternateSessionId}/events`) {
      return { ...alternate, events: alternate.events.map(event => ({ ...event, session_id: alternateSessionId })) };
    }
    return alternate;
  }
  if (endpoint === '/health') return { status: 'ok', desktop: true,
    ffmpeg_available: true, ffprobe_available: true,
    capabilities: { mix: { available: true }, replicate: { available: true },
      agent_plan: { available: true } } };
  if (endpoint === '/agent/status') return { ready: true, configured: true, reason: '' };
  if (endpoint === '/legacy/status') return { ready: true, available: true, status: 'running' };
  if (endpoint === '/agent/selection/agent') return { session_id: sessionId, revision: 1 };
  if (endpoint === '/agent/sessions') return { sessions: [
    { session_id: sessionId, workspace: 'agent', state: 'idle', created_at: '2026-11-11T00:00:00Z',
      updated_at: '2026-11-11T00:01:00Z', plan_revision: 3 },
    { session_id: alternateSessionId, workspace: 'agent', state: 'idle', created_at: '2026-11-10T00:00:00Z',
      updated_at: '2026-11-10T00:01:00Z', plan_revision: 2 },
  ], count: 2 };
  if (endpoint.endsWith(`/agent/sessions/${sessionId}/creation`)
    || endpoint.endsWith(`/agent/sessions/${alternateSessionId}/creation`)) return { brief: null, flow: null };
  if (endpoint === '/projects') {
    return { ...projectList, projects: [...projectList.projects, {
      session_id: alternateSessionId, workspace: 'agent', state: 'idle', created_at: '2026-11-10T00:00:00Z',
      updated_at: '2026-11-10T00:01:00Z', plan_revision: 2, title: '年级阅读方案', archived: 0,
      index_revision: 1, busy: false, summary: { ...projectList.projects[0].summary,
        excerpt: '保留会话切换 fixture', plan_revision: 2 },
    }] };
  }
  if (endpoint === '/projects/' && url.searchParams.has('limit')) return projectList;
  if (endpoint === `/projects/${sessionId}`) return { ...projectList.projects[0], ...projectList.projects[0],
    source_version: 'v1', available_source_version: 'v1', resources: [], lineage: {},
    tasks: [{ task_id: taskId, kind: 'render', system: 'v2', state: 'failed', files: [] }] };
  if (endpoint === `/agent/sessions/${sessionId}`) return snapshot;
  if (endpoint === `/agent/sessions/${sessionId}/messages`) return { messages: fixtureMessages };
  if (endpoint === `/agent/sessions/${sessionId}/events`) return {
    events: fixtureEvents.filter(event => event.seq > Number(url.searchParams.get('after_seq') || 0)),
    latest_seq: fixtureEvents.length };
  if (endpoint === '/tasks') return { tasks: [fixtureTask] };
  if (endpoint === `/tasks/${taskId}`) return fixtureTask;
  if (endpoint === '/settings') return { schema_version: 1, output_dir: 'D:/fixture/output',
    ffmpeg_dir: '', theme: 'light', llm: { base_url: '', model: 'fixture',
      api_key_set: false, api_key_masked: '', timeout_seconds: 30 } };
  if (endpoint === '/task-categories') return { categories: [], projects: [], total: 0 };
  if (endpoint === '/hypit/health') return { ok: false, enabled: false,
    reason: 'Fixture 环境仅验收入口', code: 'E_FIXTURE', browser: null };
  if (endpoint === '/hypit/status') return { enabled: false, available: false,
    reason: 'Fixture 环境仅验收入口' };
  if (endpoint === '/hypit/templates') return { templates: [] };
  if (endpoint === '/hypit/providers') return { providers: [] };
  if (endpoint === '/hypit/cost/estimate') return { items: [], total: 0, billable: false };
  if (endpoint === '/remix/audio/profiles') return { presets: [] };
  return undefined;
}

async function check(name, action) {
  try {
    const detail = await action();
    report.checks.push({ name, ok: true, ...(detail === undefined ? {} : { detail }) });
  } catch (error) {
    report.checks.push({ name, ok: false, error: error.message });
    throw error;
  }
}

async function run() {
  let browser;
  let devServer;
  try {
    if (!base) {
      const port = await new Promise((resolve, reject) => {
        const probe = net.createServer();
        probe.on('error', reject);
        probe.listen(0, '127.0.0.1', () => {
          const selected = probe.address().port;
          probe.close(error => error ? reject(error) : resolve(selected));
        });
      });
      const { createServer } = await import(pathToFileURL(
        path.join(root, 'frontend/node_modules/vite/dist/node/index.js')).href);
      devServer = await createServer({
        root: path.join(root, 'frontend'),
        configFile: path.join(root, 'frontend/vite.config.ts'),
        cacheDir: path.join(runDir, 'vite-cache'),
        optimizeDeps: { noDiscovery: true, include: [], entries: [] },
        server: { host: '127.0.0.1', port, strictPort: true, open: false, proxy: {}, hmr: false },
      });
      await devServer.listen();
      base = `http://127.0.0.1:${devServer.httpServer.address().port}`;
      origin = new URL(base).origin;
    }
    const chromeCandidates = [
      'C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
    ];
    const executablePath = chromeCandidates.find(candidate => fs.existsSync(candidate));
    assert.ok(executablePath, '找不到系统 Chrome');
    browser = await chromium.launch({ executablePath, headless: true });
    report.browser = browser.version();
    const context = await browser.newContext({ viewport: { width: 1340, height: 954 },
      serviceWorkers: 'block' });
    const fixtureRoute = async (route, selection = selectedFixtureSession) => {
      const request = route.request();
      const url = new URL(request.url());
      if (!['http:', 'https:'].includes(url.protocol)) return route.continue();
      if (url.origin !== origin) {
        report.blockedExternal.push({ origin: url.origin, pathname: url.pathname });
        report.counters.supplierRequests += 1;
        return route.abort('blockedbyclient');
      }
      if (!/^\/api(?:\/|$)/.test(url.pathname)) return route.continue();
      const method = request.method();
      report.requests.push({ method, pathname: url.pathname });
      if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
        report.counters.writes += 1;
        if (/\/sessions\/[^/]+\/messages$/.test(url.pathname)) report.counters.postMessage += 1;
        if (/\/tools\//.test(url.pathname)) report.counters.callTool += 1;
        if (/\/tasks(?:\/|$)/.test(url.pathname)) report.counters.createTask += 1;
        if (/\/agent\/sessions$/.test(url.pathname)) report.counters.createSession += 1;
        if (method === 'PUT' && url.pathname === `/projects/${alternateSessionId}/open`) {
          selectedFixtureSession = alternateSessionId;
          return route.fulfill({ status: 200, json: { session_id: alternateSessionId, revision: 2 } });
        }
        if (method === 'POST' && url.pathname.endsWith(`/agent/sessions/${sessionId}/messages`)
            && allowMessageWrite) {
          report.counters.fixtureMessageWrites += 1;
          if (rejectMessageWrite) return route.fulfill({ status: 400,
            json: { error: { code: 'E_FIXTURE_MESSAGE', message: '本地验收：发送失败' } } });
          const payload = request.postDataJSON();
          assert.equal(typeof payload.text, 'string');
          fixtureMessages.push({ message_id: `M-fixture-${fixtureMessages.length}`,
            role: 'user', text: payload.text, run_id: 'R-fixture-local', ts: new Date().toISOString() });
          return route.fulfill({ status: 200, json: { run_id: 'R-fixture-local', duplicate: false } });
        }
        report.counters.blockedWrites += 1;
        return route.fulfill({ status: 403, json: { error: { code: 'E_FIXTURE_WRITE',
          message: '验收脚本拦截了业务写请求' } } });
      }
      if (url.pathname.replace(/^\/api(?:\/v1)?/, '') === '/agent/selection/agent') {
        return route.fulfill({ status: 200, json: { session_id: selection, revision: 1 } });
      }
      if (url.pathname.endsWith('/events/stream')) {
        return route.fulfill({ status: 200, contentType: 'text/event-stream', body: ': fixture\n\n' });
      }
      const body = fixture(url);
      if (body === undefined) {
        report.unexpectedApi.push({ method, pathname: url.pathname });
        return route.fulfill({ status: 404, json: { error: { code: 'E_FIXTURE_UNKNOWN',
          message: `缺少 fixture: ${url.pathname}` } } });
      }
      return route.fulfill({ status: 200, json: body });
    };
    await context.route('**/*', route => fixtureRoute(route));
    await context.addInitScript(({ baseOrigin }) => {
      window.__JIURI_BOOTSTRAP__ = { apiBaseUrl: baseOrigin, sessionToken: '',
        appVersion: '', desktop: false, frontendMode: 'dist' };
    }, { baseOrigin: origin });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    page.on('pageerror', error => report.pageErrors.push(error.message));
    page.on('console', message => {
      if (message.type() === 'error') report.consoleErrors.push(message.text());
    });
    const agentInput = () => page.getByTestId('agent-message-input');
    const inputValue = () => agentInput().inputValue();
    const home = async () => {
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('creation-workbench').waitFor();
    };
    const activeView = () => page.locator('.sidebar [aria-current="page"]').getAttribute('data-view');
    const sidebarRoot = page.locator('.sidebar');
    const waitInput = expected => page.waitForFunction(value =>
      document.querySelector('[data-testid="agent-message-input"]')?.value === value, expected);
    const openAgent = async (expectedSession = selectedFixtureSession) => {
      await page.locator('.sidebar [data-view="agent-chat"]').click();
      await agentInput().waitFor();
      await page.locator('.chat-head').filter({ hasText: expectedSession }).waitFor();
    };
    const readDraftStorage = () => page.evaluate(key => JSON.parse(localStorage.getItem(key) || '{}'), draftStorageKey);
    const reloadAgent = async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await openAgent();
    };
    const capture = async filename => {
      await page.screenshot({ path: path.join(runDir, filename), fullPage: true });
      report.screenshots.push(filename);
    };
    const workbenchMetrics = () => page.getByTestId('creation-workbench').evaluate(element => {
      const rect = element.getBoundingClientRect();
      return { top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right,
        scrollTop: element.scrollTop, clientHeight: element.clientHeight, scrollHeight: element.scrollHeight };
    });
    const wheelWorkbench = async delta => {
      const before = await workbenchMetrics();
      await page.mouse.move((before.left + before.right) / 2, (before.top + before.bottom) / 2);
      await page.mouse.wheel(0, delta);
      await page.waitForFunction(previous => {
        const element = document.querySelector('[data-testid="creation-workbench"]');
        return Math.abs(element.scrollTop - previous) > 1;
      }, before.scrollTop, { timeout: 2500 });
      return { before, after: await workbenchMetrics(), delta };
    };
    const reachByWheel = async testId => {
      const steps = [];
      for (let attempt = 0; attempt < 35; attempt += 1) {
        const state = await page.getByTestId(testId).evaluate(element => {
          const rect = element.getBoundingClientRect();
          const container = document.querySelector('[data-testid="creation-workbench"]');
          const outer = container.getBoundingClientRect();
          const x = (rect.left + rect.right) / 2;
          const y = (rect.top + rect.bottom) / 2;
          return { x, y, targetTop: rect.top, targetBottom: rect.bottom,
            outerTop: outer.top, outerBottom: outer.bottom,
            scrollTop: container.scrollTop,
            reachable: y > outer.top + 8 && y < outer.bottom - 8
              && x > outer.left && x < outer.right
              && element.contains(document.elementFromPoint(x, y)) };
        });
        if (state.reachable) {
          const result = { testId, steps, final: state };
          report.scrollInteractions.push(result);
          return result;
        }
        const direction = state.y > (state.outerTop + state.outerBottom) / 2 ? 1 : -1;
        steps.push(await wheelWorkbench(direction * 240));
      }
      throw new Error(`内部纵向滚动后仍无法点击: ${testId}`);
    };
    const clickByWheel = async testId => {
      const reached = await reachByWheel(testId);
      await page.mouse.click(reached.final.x, reached.final.y);
      return reached;
    };

    await check('默认首页与空选择启动保留零会话创建', async () => {
      const fresh = await browser.newContext({ viewport: { width: 1340, height: 954 }, serviceWorkers: 'block' });
      await fresh.route('**/*', route => fixtureRoute(route, ''));
      await fresh.addInitScript(({ baseOrigin }) => {
        window.__JIURI_BOOTSTRAP__ = { apiBaseUrl: baseOrigin, sessionToken: '',
          appVersion: '', desktop: false, frontendMode: 'dist' };
      }, { baseOrigin: origin });
      const coldPage = await fresh.newPage();
      coldPage.on('pageerror', error => report.pageErrors.push(error.message));
      try {
        await coldPage.goto(base, { waitUntil: 'domcontentloaded' });
        await coldPage.getByTestId('creation-workbench').waitFor();
        assert.equal(await coldPage.locator('.sidebar [aria-current="page"]').getAttribute('data-view'), 'creation-home');
        await coldPage.waitForTimeout(300);
        assert.equal(report.counters.createSession, 0);
        assert.equal(report.counters.writes, 0);
        assert.equal(await coldPage.getByTestId('agent-message-input').count(), 0);
        assert.equal(await coldPage.getByTestId('current-session-id').count(), 0);
      } finally { await fresh.close(); }
    });
    await check('默认首页与独立Agent入口恢复已选会话', async () => {
      await page.goto(base, { waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      assert.equal(await activeView(), 'creation-home');
      assert.equal((await page.locator('.sidebar [data-view="creation-home"] .nav-label').innerText()).trim(), '创作工作台');
      await sidebarRoot.getByTestId('toggle-session-list').click();
      await sidebarRoot.getByTestId(`sidebar-session-${sessionId}`).waitFor();
      await sidebarRoot.getByTestId('toggle-session-list').click();
      await page.locator('.sidebar [data-view="agent-chat"]').click();
      await openAgent();
      assert.equal(await activeView(), 'agent-chat');
      assert.equal(await inputValue(), '');
    });
    await check('首页刷新直接只读恢复已选会话及当前创作摘要', async () => {
      const writesBefore = report.counters.writes;
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await page.getByTestId('current-session-id').filter({ hasText: sessionId }).waitFor();
      assert.equal(await activeView(), 'creation-home');
      assert.equal(await page.getByTestId('agent-message-input').count(), 0);
      assert.match(await page.getByTestId('asset-summary').innerText(), /图书讲解/);
      assert.match(await page.getByTestId('plan-summary').innerText(), /v3/);
      assert.match(await page.getByTestId('last-creation-prompt').innerText(), /做一个图书阅读场景视频/);
      assert.match(await page.getByTestId('confirmation-summary').innerText(), /1 项操作/);
      assert.equal(report.counters.writes, writesBefore);
      assert.equal(report.counters.createSession, 0);
    });
    await check('对话和画布分组连接同一会话与作品', async () => {
      const writesBefore = report.counters.writes;
      await sidebarRoot.getByTestId('toggle-project-list').click();
      await sidebarRoot.getByTestId(`sidebar-session-${alternateSessionId}`).waitFor();
      await sidebarRoot.getByTestId('toggle-session-list').click();
      await sidebarRoot.getByTestId(`sidebar-project-${sessionId}`).waitFor();
      assert.equal(report.counters.writes, writesBefore);
      assert.equal(await page.getByTestId('creation-mode-generate').getAttribute('aria-selected'), 'true');
      await sidebarRoot.getByTestId('open-creation-canvas').click();
      await page.getByTestId('creation-mode-panel-canvas').waitFor();
      assert.match(await page.getByTestId('canvas-current-project').innerText(), /做一个图书阅读场景视频/);
      assert.match(await page.getByTestId('canvas-workflow-nodes').innerText(), /图书讲解|3|人工审核/);
      await capture('creation-canvas-project.png');
      await page.getByTestId('creation-mode-generate').click();
      assert.equal(await page.getByTestId('creation-mode-generate').getAttribute('aria-selected'), 'true');
      await page.setViewportSize({ width: 390, height: 844 });
      const narrow = await page.getByTestId('creation-workbench').evaluate(element => ({
        width: element.clientWidth, scrollWidth: element.scrollWidth,
        documentWidth: document.documentElement.clientWidth, documentScrollWidth: document.documentElement.scrollWidth,
      }));
      assert.ok(narrow.scrollWidth <= narrow.width + 1);
      assert.ok(narrow.documentScrollWidth <= narrow.documentWidth + 1);
      report.layouts.push({ viewport: { width: 390, height: 844 }, kind: 'generation', ...narrow });
      await capture('creation-generation-390x844.png');
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.getByTestId('creation-mode-canvas').click();
      const canvasWide = await page.getByTestId('creation-workbench').evaluate(element => ({
        width: element.clientWidth, scrollWidth: element.scrollWidth,
        documentWidth: document.documentElement.clientWidth, documentScrollWidth: document.documentElement.scrollWidth,
      }));
      assert.ok(canvasWide.scrollWidth <= canvasWide.width + 1);
      assert.ok(canvasWide.documentScrollWidth <= canvasWide.documentWidth + 1);
      report.layouts.push({ viewport: { width: 1440, height: 900 }, kind: 'canvas', ...canvasWide });
      await capture('creation-canvas-1440x900.png');
      await page.setViewportSize({ width: 390, height: 844 });
      const canvasNarrow = await page.getByTestId('creation-workbench').evaluate(element => ({
        width: element.clientWidth, scrollWidth: element.scrollWidth,
        documentWidth: document.documentElement.clientWidth, documentScrollWidth: document.documentElement.scrollWidth,
      }));
      assert.ok(canvasNarrow.scrollWidth <= canvasNarrow.width + 1);
      assert.ok(canvasNarrow.documentScrollWidth <= canvasNarrow.documentWidth + 1);
      report.layouts.push({ viewport: { width: 390, height: 844 }, kind: 'canvas', ...canvasNarrow });
      await capture('creation-canvas-390x844.png');
      await page.setViewportSize({ width: 1340, height: 954 });
      await page.getByTestId('creation-mode-generate').click();
      await sidebarRoot.getByTestId('toggle-session-list').click();
      const sessionWrites = report.counters.writes;
      await sidebarRoot.getByTestId(`sidebar-session-${alternateSessionId}`).click();
      assert.equal(await activeView(), 'creation-home');
      await page.getByTestId('current-session-id').filter({ hasText: alternateSessionId }).waitFor();
      await page.getByTestId('continue-session').click();
      await page.locator('.chat-head').filter({ hasText: alternateSessionId }).waitFor();
      assert.equal(report.counters.writes, sessionWrites + 1);
      assert.equal(report.counters.supplierRequests, 0);
    });
    await check('首页当前创作摘要', async () => {
      await home();
      assert.equal(await activeView(), 'creation-home');
      assert.match(await page.getByTestId('current-session-id').innerText(), /S-creation-fixture/);
      assert.match(await page.getByTestId('asset-summary').innerText(), /图书讲解/);
      assert.match(await page.getByTestId('plan-summary').innerText(), /v3/);
      assert.match(await page.getByTestId('confirmation-summary').innerText(), /1 项操作/);
      assert.equal(await page.getByTestId('start-creation').isDisabled(), true);
    });
    await check('首页草稿刷新与同源窗口重开恢复', async () => {
      const text = '首页未发送草稿：三年级阅读视频';
      await page.getByTestId('creation-prompt').fill(text);
      await page.waitForFunction(({ key, expected }) => {
        try { return JSON.parse(localStorage.getItem(key) || '{}').homeDraft === expected; }
        catch { return false; }
      }, { key: draftStorageKey, expected: text });
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      assert.equal(await page.getByTestId('creation-prompt').inputValue(), text);
      const reopened = await context.newPage();
      try {
        await reopened.goto(base, { waitUntil: 'domcontentloaded' });
        await reopened.getByTestId('creation-workbench').waitFor();
        assert.equal(await reopened.getByTestId('creation-prompt').inputValue(), text);
      } finally { await reopened.close(); }
      await page.getByTestId('creation-prompt').fill('');
      await openAgent();
      await home();
    });
    await check('六类创作状态与规划展开', async () => {
      assert.equal(await page.locator('.workflow-card').count(), 6);
      for (const id of ['free', 'mix', 'replicate', 'drama', 'avatar', 'refine']) {
        const card = page.getByTestId(`workflow-${id}`);
        const planned = ['drama', 'avatar', 'refine'].includes(id);
        assert.equal(await card.getAttribute('data-status'), planned ? 'planned' : 'available');
        if (planned) {
          await card.click();
          assert.equal(await card.getAttribute('aria-expanded'), 'true');
          assert.equal(await page.getByTestId('workflow-details').locator('ol li').count(), 4);
          assert.equal(await activeView(), 'creation-home');
        }
      }
    });
    await check('续做入口复用现有 Agent', async () => {
      await page.getByTestId('continue-session').click();
      await agentInput().waitFor();
      assert.equal(await activeView(), 'agent-chat');
      assert.match(await page.locator('.chat-head').innerText(), /S-creation-fixture/);
      await home();
    });
    await check('Agent草稿按会话恢复并隔离', async () => {
      await openAgent();
      const original = '原会话草稿：保留书本翻页';
      const alternate = '另一个会话草稿：突出年级';
      await agentInput().fill(original);
      await reloadAgent();
      await waitInput(original);
      assert.equal((await readDraftStorage()).agentDrafts[sessionId], original);
      selectedFixtureSession = alternateSessionId;
      await reloadAgent();
      await waitInput('');
      await agentInput().fill(alternate);
      await reloadAgent();
      await waitInput(alternate);
      selectedFixtureSession = sessionId;
      await reloadAgent();
      await waitInput(original);
      assert.equal((await readDraftStorage()).agentDrafts[alternateSessionId], alternate);
      await agentInput().fill('');
      await home();
    });
    let plannedPrompt;
    await check('规划需求交接至空草稿', async () => {
      await page.getByTestId('workflow-refine').click();
      await page.getByTestId('stage-workflow-prompt').click();
      await agentInput().waitFor();
      await page.waitForFunction(() =>
        document.querySelector('[data-testid="agent-message-input"]')?.value.includes('真人精剪'));
      plannedPrompt = await inputValue();
      assert.match(plannedPrompt, /真人精剪需求与接入条件/);
      assert.equal(await activeView(), 'agent-chat');
      assert.equal(await page.getByTestId('creation-handoff-pending').count(), 0);
    });
    const extraPrompt = '加入书本翻页特写，并保留阅读场景';
    await check('已有草稿保留并手动追加', async () => {
      await home();
      await page.getByTestId('creation-prompt').fill(extraPrompt);
      await page.getByTestId('start-creation').click();
      await agentInput().waitFor();
      assert.equal(await inputValue(), plannedPrompt);
      assert.match(await page.getByTestId('creation-handoff-pending').innerText(), /加入书本翻页特写/);
      const stored = await readDraftStorage();
      assert.equal(stored.agentDrafts[sessionId], plannedPrompt);
      assert.ok(stored.prompts.includes(extraPrompt));
      await reloadAgent();
      await waitInput(plannedPrompt);
      assert.match(await page.getByTestId('creation-handoff-pending').innerText(), /加入书本翻页特写/);
      await page.getByTestId('append-creation-prompt').click();
      await waitInput(`${plannedPrompt}\n\n${extraPrompt}`);
      assert.equal(await page.getByTestId('creation-handoff-pending').count(), 0);
    });
    await check('KeepAlive 往返仅消费一次与自由创作入口', async () => {
      await home();
      await page.getByTestId('workflow-free').click();
      await agentInput().waitFor();
      assert.equal(await inputValue(), `${plannedPrompt}\n\n${extraPrompt}`);
      assert.equal(await page.getByTestId('creation-handoff-pending').count(), 0);
      await agentInput().fill('');
      await home();
      await page.getByTestId('creation-prompt').fill('用图书素材做三条20秒短视频');
      await page.getByTestId('start-creation').click();
      await waitInput('用图书素材做三条20秒短视频');
    });
    await check('本地消息发送成功清除当前会话草稿', async () => {
      allowMessageWrite = true;
      const sent = await inputValue();
      try {
        await page.getByRole('button', { name: '发送', exact: true }).click();
        await waitInput('');
        assert.equal(fixtureMessages.at(-1).text, sent);
        assert.equal((await readDraftStorage()).agentDrafts[sessionId] || '', '');
        await reloadAgent();
        await waitInput('');
        assert.equal((await readDraftStorage()).agentDrafts[alternateSessionId], '另一个会话草稿：突出年级');
      } finally { allowMessageWrite = false; }
    });
    await check('本地消息发送失败保留草稿', async () => {
      allowMessageWrite = true;
      rejectMessageWrite = true;
      const text = '发送失败仍保留：补充阅读特写';
      try {
        await agentInput().fill(text);
        const response = page.waitForResponse(res => res.request().method() === 'POST'
          && res.url().endsWith(`/agent/sessions/${sessionId}/messages`));
        await page.getByRole('button', { name: '发送', exact: true }).click();
        assert.equal((await response).status(), 400);
        await page.locator('.error-bar').filter({ hasText: '本地验收：发送失败' }).waitFor();
        assert.equal(await inputValue(), text);
        await reloadAgent();
        await waitInput(text);
      } finally { allowMessageWrite = false; rejectMessageWrite = false; }
    });
    await check('当前方案镜头选择与方案定位', async () => {
      const panel = page.getByTestId('creation-context-panel');
      await panel.waitFor();
      assert.match(await page.getByTestId('context-plan').innerText(), /v3.*2 镜/);
      assert.match(await page.getByTestId('context-assets').innerText(), /图书讲解/);
      assert.match(await page.getByTestId('context-confirmation-count').innerText(), /1 项/);
      await panel.locator('[data-shot-index="1"]').click();
      await page.waitForFunction(() => document.activeElement?.getAttribute('data-testid') === 'agent-shot-1');
      assert.equal(await page.getByTestId('agent-shot-1').getAttribute('data-selected'), 'true');
      assert.equal(await panel.locator('[data-shot-index="1"]').getAttribute('aria-current'), 'true');
      assert.match(await page.getByTestId('context-selected-shot').innerText(), /第 2 镜/);
      await page.getByTestId('context-focus-plan').click();
      assert.equal(await page.getByTestId('agent-plan-workspace').isVisible(), true);
    });
    await check('镜头修改需求追加并刷新恢复', async () => {
      const previous = await inputValue();
      await page.getByTestId('context-use-shot').click();
      const appended = await inputValue();
      assert.ok(appended.startsWith(`${previous}\n\n`));
      assert.match(appended, /当前方案 v3 的第 2 镜/);
      assert.match(appended, /20–30 秒/);
      await reloadAgent();
      await waitInput(appended);
    });
    await check('调研方案轨迹与任务状态定位', async () => {
      await page.getByTestId('context-trace').getByRole('link', { name: '图书场景调研资料' }).waitFor();
      assert.equal(await page.getByTestId('context-trace').getByRole('link').getAttribute('href'),
        'https://example.com/book-research');
      await page.getByTestId('trace-focus-plan').click();
      assert.equal(await page.getByTestId('agent-plan-workspace').isVisible(), true);
      const taskButton = page.locator(`[data-context-task="${taskId}"]`);
      assert.match(await taskButton.innerText(), /失败/);
      assert.match(await taskButton.innerText(), /render_failed/);
      await taskButton.click();
      await page.waitForFunction(expected => document.activeElement?.getAttribute('data-task-id') === expected, taskId);
      assert.match(await page.locator(`[data-testid="execution-result"][data-task-id="${taskId}"]`).innerText(), /素材读取失败/);
      await page.locator('.sidebar [data-view="tasks"]').click();
      await page.getByRole('heading', { name: taskId, exact: true }).waitFor();
      assert.match(await page.locator('.task-detail-container').innerText(), /素材读取失败/);
      await openAgent();
    });
    await check('批量混剪原页可达', async () => {
      await home();
      await page.getByTestId('workflow-mix').click();
      await page.getByRole('heading', { name: '批量混剪', exact: true }).waitFor();
      assert.equal(await activeView(), 'mix');
    });
    await check('参考片复刻原页可达', async () => {
      await home();
      await page.getByTestId('workflow-replicate').click();
      await page.getByRole('heading', { name: '爆款复刻', exact: true }).waitFor();
      assert.equal(await activeView(), 'replicate');
    });
    await home();
    if (await page.getByTestId('workflow-refine').getAttribute('aria-expanded') !== 'true') {
      await page.getByTestId('workflow-refine').click();
    }
    for (const viewport of [{ width: 1340, height: 954 }, { width: 683, height: 512 }]) {
      await check(`${viewport.width}x${viewport.height} 工作台布局`, async () => {
        await page.setViewportSize(viewport);
        await page.getByTestId('creation-workbench').evaluate(element => { element.scrollTop = 0; });
        await page.evaluate(() => document.fonts.ready);
        const geometry = await page.evaluate(() => {
          const workbench = document.querySelector('[data-testid="creation-workbench"]');
          const viewportElement = document.querySelector('.content-viewport');
          const rect = workbench.getBoundingClientRect();
          const parentRect = viewportElement.getBoundingClientRect();
          return { viewportWidth: innerWidth, workbench: { x: rect.x, right: rect.right,
            width: rect.width, clientWidth: workbench.clientWidth, scrollWidth: workbench.scrollWidth },
          content: { x: parentRect.x, right: parentRect.right,
            clientWidth: viewportElement.clientWidth, scrollWidth: viewportElement.scrollWidth },
          document: { clientWidth: document.documentElement.clientWidth,
            scrollWidth: document.documentElement.scrollWidth } };
        });
        report.layouts.push({ viewport, ...geometry });
        assert.ok(geometry.workbench.width > 0, '工作台宽度为零');
        assert.ok(geometry.workbench.x >= geometry.content.x - 1
          && geometry.workbench.right <= geometry.content.right + 1, '工作台边界超出主内容区');
        assert.ok(geometry.workbench.scrollWidth <= geometry.workbench.clientWidth + 1, '工作台内部横向溢出');
        assert.ok(geometry.content.scrollWidth <= geometry.content.clientWidth + 1, '主内容区横向溢出');
        assert.ok(geometry.document.scrollWidth <= geometry.document.clientWidth + 1, '页面横向溢出');
        await capture(`creation-${viewport.width}x${viewport.height}.png`);
        if (viewport.width === 1340) {
          const allCardsVisible = await page.locator('.workflow-card').evaluateAll(cards => {
            const outer = document.querySelector('[data-testid="creation-workbench"]').getBoundingClientRect();
            return cards.every(card => {
              const rect = card.getBoundingClientRect();
              return rect.top >= outer.top && rect.bottom <= outer.bottom;
            });
          });
          if (!allCardsVisible) {
            const tiles = [];
            for (let tile = 0; tile < 25; tile += 1) {
              const metrics = await workbenchMetrics();
              const filename = `creation-1340x954-content-${String(tile + 1).padStart(2, '0')}.png`;
              await capture(filename);
              tiles.push({ filename, ...metrics });
              if (metrics.scrollTop + metrics.clientHeight >= metrics.scrollHeight - 1) break;
              await wheelWorkbench(Math.max(100, Math.floor(metrics.clientHeight * 0.75)));
            }
            const last = tiles[tiles.length - 1];
            assert.ok(last.scrollTop + last.clientHeight >= last.scrollHeight - 1,
              '工作台完整内容截图未覆盖到底部');
            report.contentCaptures.push({ viewport, tiles });
          }
        }
        return geometry;
      });
      await check(`${viewport.width}x${viewport.height} Agent镜头面板布局与定位`, async () => {
        await openAgent();
        const panel = page.getByTestId('creation-context-panel');
        await panel.waitFor();
        await page.getByTestId('context-shot-0').click();
        await page.waitForFunction(() => document.activeElement?.getAttribute('data-testid') === 'agent-shot-0');
        const geometry = await panel.evaluate(element => {
          const rect = element.getBoundingClientRect();
          const content = document.querySelector('.content-viewport');
          return { viewportWidth: innerWidth, x: rect.x, right: rect.right,
            width: rect.width, clientWidth: element.clientWidth, scrollWidth: element.scrollWidth,
            contentClientWidth: content.clientWidth, contentScrollWidth: content.scrollWidth,
            documentClientWidth: document.documentElement.clientWidth,
            documentScrollWidth: document.documentElement.scrollWidth };
        });
        report.layouts.push({ viewport, kind: 'agent-context', ...geometry });
        assert.ok(geometry.width > 0);
        assert.ok(geometry.scrollWidth <= geometry.clientWidth + 1, '镜头面板内部横向溢出');
        assert.ok(geometry.contentScrollWidth <= geometry.contentClientWidth + 1, 'Agent主内容区横向溢出');
        assert.ok(geometry.documentScrollWidth <= geometry.documentClientWidth + 1, 'Agent页面横向溢出');
        await panel.scrollIntoViewIfNeeded();
        await capture(`agent-context-${viewport.width}x${viewport.height}.png`);
        await home();
        return geometry;
      });
    }
    await check('683x512 内部纵滚动到达并点击六卡与规划展开', async () => {
      for (const id of ['free', 'mix', 'replicate', 'drama', 'avatar', 'refine']) {
        const cardId = `workflow-${id}`;
        if (['drama', 'avatar', 'refine'].includes(id)) {
          if (await page.getByTestId(cardId).getAttribute('aria-expanded') === 'true') {
            await clickByWheel(cardId);
          }
          await clickByWheel(cardId);
          assert.equal(await page.getByTestId(cardId).getAttribute('aria-expanded'), 'true');
          await reachByWheel('stage-workflow-prompt');
          assert.equal(await page.getByTestId('workflow-details').locator('ol li').count(), 4);
          await capture(`creation-683x512-expanded-${id}.png`);
        } else {
          await clickByWheel(cardId);
          const target = id === 'free' ? 'agent-chat' : id;
          await page.waitForFunction(expected =>
            document.querySelector('.sidebar [aria-current="page"]')?.getAttribute('data-view') === expected, target);
          if (id === 'free') await agentInput().waitFor();
          else await page.getByRole('heading', { name: id === 'mix' ? '批量混剪' : '爆款复刻', exact: true }).waitFor();
          await home();
        }
      }
      assert.ok(report.scrollInteractions.some(item => item.steps.length > 0), '缺少真实滚轮滚动证据');
    });
    await check('683x512 滚动到达开始创作并交接文本', async () => {
      await page.locator('.sidebar [data-view="agent-chat"]').click();
      await agentInput().waitFor();
      await agentInput().fill('');
      await home();
      await reachByWheel('creation-prompt');
      const text = '小视口滚动验收：图书阅读场景短视频';
      await page.getByTestId('creation-prompt').fill(text);
      await reachByWheel('start-creation');
      await capture('creation-683x512-start-reachable.png');
      await clickByWheel('start-creation');
      await agentInput().waitFor();
      await waitInput(text);
      assert.equal(await page.getByTestId('creation-handoff-pending').count(), 0);
    });
    await check('页面错误与请求隔离计数', async () => {
      assert.deepEqual(report.pageErrors, []);
      assert.deepEqual(report.unexpectedApi, [], '存在未配置的 API fixture');
      assert.equal(report.consoleErrors.length, 1, '控制台仅应记录一次模拟发送失败');
      assert.match(report.consoleErrors[0], /status of 400 \(Bad Request\)/);
      assert.deepEqual(report.counters, { postMessage: 2, callTool: 0, createTask: 0,
        createSession: 0, writes: 2, supplierRequests: 0, fixtureMessageWrites: 2, blockedWrites: 0 });
    });
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    process.exitCode = 1;
  } finally {
    if (browser) await browser.close().catch(() => {});
    if (devServer) await devServer.close().catch(() => {});
    report.finishedAt = new Date().toISOString();
    const reportPath = path.join(runDir, 'creation-browser-report.json');
    fs.writeFileSync(reportPath, JSON.stringify(report, null, 2) + '\n', 'utf8');
    console.log(JSON.stringify({ ok: report.ok, checks: report.checks.length,
      report: reportPath, screenshots: report.screenshots, counters: report.counters }));
    if (report.error) console.error(report.error);
  }
}

run().catch(error => { console.error(error.message); process.exitCode = 1; });
