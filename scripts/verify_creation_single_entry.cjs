'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('../desktop/electron/node_modules/playwright');
const root = path.resolve(__dirname, '..');
const base = process.env.JIURI_CREATION_BASE || 'http://127.0.0.1:5188';
const origin = new URL(base).origin;
const evidenceRoot = path.resolve(root, process.env.JIURI_CREATION_EVIDENCE || 'artifacts/creation-single-entry-20261111');
fs.mkdirSync(evidenceRoot, { recursive: true });
const runDir = fs.mkdtempSync(path.join(evidenceRoot, 'browser-'));
const sessionId = 'S-single-entry-fixture';
let selected = '';
let selectionRevision = 0;
const messages = [];
const report = { ok: false, base: origin, runDir, startedAt: new Date().toISOString(), checks: [], requests: [],
  counters: { createSession: 0, postMessage: 0, selectionWrite: 0, callTool: 0, createTask: 0, stream: 0 },
  externalRequests: [], unexpectedApi: [], pageErrors: [], consoleErrors: [], screenshots: [], layouts: [], paidCalls: 0 };
const snapshot = { session: { session_id: sessionId, workspace: 'agent', state: 'idle', material_root: '', output_dir: 'D:/fixture/output', plan_revision: 0, asset_manifest_revision: 0, last_run_id: '' },
  manifest: { revision: 0, assets: [], errors: [] }, plan: null, pending_confirmations: [], watching_tasks: [], active_run_id: '', tools: [], events_seq: 0 };
function fixture(endpoint) {
  if (endpoint === '/health') return { status: 'ok', desktop: true, ffmpeg_available: true, ffprobe_available: true, capabilities: { mix: { available: true }, replicate: { available: true }, agent_plan: { available: true } } };
  if (endpoint === '/agent/status') return { ready: true, configured: true, reason: '' };
  if (endpoint === '/legacy/status') return { ready: true, available: true, status: 'running' };
  if (endpoint === '/agent/selection/agent') return { session_id: selected, revision: selectionRevision };
  if (endpoint === `/agent/sessions/${sessionId}`) return snapshot;
  if (endpoint === `/agent/sessions/${sessionId}/messages`) return { messages };
  if (endpoint === `/agent/sessions/${sessionId}/events`) return { events: [], latest_seq: 0 };
  if (endpoint === '/tasks') return { tasks: [] };
  if (endpoint === '/assets') return { assets: [] };
  if (endpoint === '/settings') return { schema_version: 1, output_dir: 'D:/fixture/output', ffmpeg_dir: '', theme: 'light', llm: { base_url: '', model: 'fixture', api_key_set: false, api_key_masked: '', timeout_seconds: 30 } };
  if (endpoint === '/remix/audio/profiles') return { presets: [] };
  if (endpoint === '/hypit/health' || endpoint === '/hypit/status') return { ok: false, enabled: false, available: false, reason: '本地入口验收' };
  if (endpoint === '/hypit/templates') return { templates: [] };
  if (endpoint === '/hypit/providers') return { providers: [] };
  if (endpoint === '/hypit/cost/estimate') return { items: [], total: 0, billable: false };
  return undefined;
}
async function run() {
  let browser;
  try {
    const executablePath = ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe'].find(file => fs.existsSync(file));
    assert.ok(executablePath, '找不到系统 Chrome');
    browser = await chromium.launch({ executablePath, headless: true }); report.browser = browser.version();
    const context = await browser.newContext({ viewport: { width: 1340, height: 954 }, serviceWorkers: 'block' });
    await context.route('**/*', async route => {
      const request = route.request(); const url = new URL(request.url());
      if (!['http:', 'https:'].includes(url.protocol)) return route.continue();
      if (url.origin !== origin) { report.externalRequests.push({ origin: url.origin, pathname: url.pathname }); return route.abort('blockedbyclient'); }
      if (!/^\/api(?:\/|$)/.test(url.pathname)) return route.continue();
      const endpoint = url.pathname.replace(/^\/api(?:\/v1)?/, '');
      const method = request.method(); report.requests.push({ method, pathname: url.pathname });
      if (method === 'POST' && endpoint === '/agent/sessions') {
        report.counters.createSession += 1;
        return route.fulfill({ status: 200, json: snapshot });
      }
      if (method === 'PUT' && endpoint === '/agent/selection/agent') {
        const payload = request.postDataJSON();
        if (payload.expected_revision !== selectionRevision) return route.fulfill({ status: 409, json: { detail: { code: 'E_SELECTION_CONFLICT', message: '选择已更新' } } });
        assert.equal(payload.session_id, sessionId); selected = sessionId; selectionRevision += 1; report.counters.selectionWrite += 1;
        return route.fulfill({ status: 200, json: { session_id: selected, revision: selectionRevision } });
      }
      if (method === 'POST' && endpoint === `/agent/sessions/${sessionId}/messages`) {
        const payload = request.postDataJSON(); report.counters.postMessage += 1;
        assert.equal(typeof payload.text, 'string'); assert.ok(payload.client_message_id);
        messages.push({ message_id: `M-${messages.length + 1}`, role: 'user', text: payload.text, run_id: 'R-fixture', ts: new Date().toISOString() });
        return route.fulfill({ status: 200, json: { run_id: 'R-fixture', duplicate: false } });
      }
      if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
        if (endpoint.includes('/tools/')) report.counters.callTool += 1;
        if (endpoint === '/tasks') report.counters.createTask += 1;
        report.unexpectedApi.push({ method, endpoint });
        return route.fulfill({ status: 403, json: { detail: { code: 'E_FIXTURE_WRITE', message: '本地验收仅允许会话和消息 fixture 写入' } } });
      }
      if (endpoint.endsWith('/events/stream')) { report.counters.stream += 1; return route.fulfill({ status: 200, contentType: 'text/event-stream', body: ': fixture\n\n' }); }
      const body = fixture(endpoint);
      if (body === undefined) { report.unexpectedApi.push({ method, endpoint }); return route.fulfill({ status: 404, json: { detail: { code: 'E_FIXTURE_UNKNOWN', message: '缺少本地 fixture' } } }); }
      return route.fulfill({ status: 200, json: body });
    });
    await context.addInitScript(({ baseOrigin }) => { window.__JIURI_BOOTSTRAP__ = { apiBaseUrl: baseOrigin, sessionToken: '', appVersion: '', desktop: false, frontendMode: 'dist' }; }, { baseOrigin: origin });
    const page = await context.newPage(); page.setDefaultTimeout(15000);
    page.on('pageerror', error => report.pageErrors.push(error.message));
    page.on('console', message => { if (message.type() === 'error') report.consoleErrors.push(message.text()); });
    const check = async (name, action) => { try { const detail = await action(); report.checks.push({ name, ok: true, detail }); } catch (error) { report.checks.push({ name, ok: false, error: error.message }); throw error; } };
    const activeView = () => page.locator('.sidebar [aria-current="page"]').getAttribute('data-view');
    const agentInput = () => page.getByTestId('agent-message-input');
    const visibleInputs = () => page.locator('textarea:visible').count();
    const capture = async (state, viewport) => {
      await page.setViewportSize(viewport);
      let smallViewportInteractive;
      let previousDraft;
      if (state === 'conversation' && viewport.width === 683) {
        previousDraft = await agentInput().inputValue();
        const postsBefore = report.counters.postMessage;
        const sampleDraft = '小视口输入操作验收';
        await agentInput().scrollIntoViewIfNeeded();
        await agentInput().fill(sampleDraft);
        const send = page.locator('.send-btn');
        await send.scrollIntoViewIfNeeded();
        await send.click({ trial: true });
        const inputBounds = await agentInput().evaluate(element => {
          const rect = element.getBoundingClientRect();
          const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
          return { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom,
            width: rect.width, height: rect.height, hit: element.contains(document.elementFromPoint(x, y)),
            viewportWidth: innerWidth, viewportHeight: innerHeight };
        });
        const sendBounds = await send.evaluate(element => {
          const rect = element.getBoundingClientRect();
          const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
          return { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom,
            width: rect.width, height: rect.height, hit: element.contains(document.elementFromPoint(x, y)),
            viewportWidth: innerWidth, viewportHeight: innerHeight };
        });
        for (const [label, bounds] of [['输入框', inputBounds], ['发送按钮', sendBounds]]) {
          assert.ok(bounds.width > 8 && bounds.height > 8, `小视口${label}尺寸无效`);
          assert.ok(bounds.left >= 0 && bounds.top >= 0 && bounds.right <= bounds.viewportWidth
            && bounds.bottom <= bounds.viewportHeight, `滚动后小视口${label}未完整进入视口`);
          assert.equal(bounds.hit, true, `小视口${label}中心被遮挡或被容器裁剪`);
        }
        assert.equal(await agentInput().inputValue(), sampleDraft);
        assert.equal(report.counters.postMessage, postsBefore);
        smallViewportInteractive = { input: inputBounds, send: sendBounds,
          filled: true, sendTrial: true, messagePostsBefore: postsBefore, messagePostsAfter: report.counters.postMessage };
      }
      const metrics = await page.evaluate(() => {
        const visible = element => Boolean(element.getBoundingClientRect().width && element.getBoundingClientRect().height);
        return { documentWidth: document.documentElement.clientWidth, documentScrollWidth: document.documentElement.scrollWidth,
          textareas: Array.from(document.querySelectorAll('textarea')).filter(visible).map(element => element.dataset.testid),
          preferences: Array.from(document.querySelectorAll('select[data-testid$="-aspect-ratio"], input[data-testid$="-target-duration"], input[data-testid$="-research"], input[data-testid$="-material-root"]'))
            .filter(visible).map(element => ({ testId: element.dataset.testid, value: element.value, checked: element.type === 'checkbox' ? element.checked : undefined })) };
      });
      assert.equal(metrics.textareas.length, 1, '当前画面须只有一个可见消息输入框');
      const prefix = state === 'start' ? 'creation' : 'agent';
      assert.deepEqual(metrics.preferences.map(item => item.testId).sort(),
        ['material-root', 'aspect-ratio', 'target-duration', 'research'].map(key => `${prefix}-${key}`).sort(),
        '当前画面须只有当前输入区域的一组创作偏好');
      assert.ok(metrics.documentScrollWidth <= metrics.documentWidth, '页面出现横向溢出');
      const filename = `${state}-${viewport.width}x${viewport.height}.png`;
      await page.screenshot({ path: path.join(runDir, filename), fullPage: true });
      if (previousDraft !== undefined) await agentInput().fill(previousDraft);
      report.screenshots.push(filename); report.layouts.push({ state, viewport, ...metrics, smallViewportInteractive });
      return smallViewportInteractive;
    };
    await page.goto(base, { waitUntil: 'domcontentloaded' }); await page.getByTestId('creation-workbench').waitFor();
    await check('首页单一入口与空选择恢复', async () => {
      assert.equal(await activeView(), 'creation-home'); assert.equal(await page.locator('.sidebar [data-view="creation-home"]').count(), 1); assert.equal(await page.locator('.sidebar [data-view="agent-chat"]').count(), 0);
      await page.getByTestId('creation-prompt').waitFor(); assert.equal(await visibleInputs(), 1); assert.equal(await agentInput().count(), 1);
      await page.waitForTimeout(150); assert.equal(report.counters.createSession, 0); assert.equal(report.counters.postMessage, 0);
      for (const viewport of [{ width: 1340, height: 954 }, { width: 683, height: 512 }]) await capture('start', viewport);
    });
    await page.setViewportSize({ width: 1340, height: 954 });
    await check('首页单次发送直接提交并展示消息', async () => {
      await page.getByTestId('creation-aspect-ratio').selectOption('16:9');
      await page.getByTestId('creation-target-duration').fill('2');
      await page.getByTestId('creation-research').check();
      await page.getByTestId('creation-prompt').fill('做三条图书视频'); await page.getByTestId('start-creation').click();
      await page.waitForFunction(() => document.querySelector('[data-testid="agent-message-input"]')?.getBoundingClientRect().width > 0);
      await page.locator('.msg.user').filter({ hasText: '做三条图书视频' }).waitFor();
      assert.equal(report.counters.createSession, 1); assert.equal(report.counters.postMessage, 1); assert.equal(report.counters.callTool, 0); assert.equal(await activeView(), 'creation-home'); assert.equal(await visibleInputs(), 1);
      assert.match(messages[0].text, /画幅：16:9/); assert.match(messages[0].text, /目标时长：2 秒/);
      assert.match(messages[0].text, /联网资料/);
      assert.equal(await page.getByTestId('agent-aspect-ratio').inputValue(), '16:9');
      assert.equal(await page.getByTestId('agent-target-duration').inputValue(), '2');
      assert.equal(await page.getByTestId('agent-research').isChecked(), true);
      let smallViewportInteractive;
      for (const viewport of [{ width: 1340, height: 954 }, { width: 683, height: 512 }]) {
        smallViewportInteractive = await capture('conversation', viewport) || smallViewportInteractive;
      }
      return { smallViewportInteractive };
    });
    await page.setViewportSize({ width: 1340, height: 954 });
    await check('第二条消息沿用当前会话', async () => {
      await agentInput().fill('第二条开头突出年级'); await page.locator('.send-btn').click(); await page.locator('.msg.user').filter({ hasText: '第二条开头突出年级' }).waitFor();
      assert.equal(report.counters.postMessage, 2); assert.equal(report.counters.createSession, 1); assert.equal(selected, sessionId); assert.equal(await activeView(), 'creation-home');
    });
    await check('返回创作起点保留对话草稿', async () => {
      await agentInput().fill('保留当前对话草稿'); await page.getByTestId('back-to-creation-start').click(); await page.getByTestId('creation-prompt').waitFor();
      assert.equal(await visibleInputs(), 1); await page.getByTestId('continue-session').click(); await agentInput().waitFor(); assert.equal(await agentInput().inputValue(), '保留当前对话草稿');
    });
    await check('专业混剪与复刻往返保留同会话内容', async () => {
      for (const [view, heading] of [['mix', '批量混剪'], ['replicate', '爆款复刻']]) {
        await page.getByTestId('back-to-creation-start').click();
        await page.getByTestId(`workflow-${view}`).click();
        await page.getByRole('heading', { name: heading, exact: true }).waitFor();
        await page.locator('.sidebar [data-view="creation-home"]').click();
        await page.getByTestId('creation-workbench').waitFor();
        if (!(await page.getByTestId('creation-conversation').isVisible())) await page.getByTestId('continue-session').click();
        await agentInput().waitFor(); assert.equal(await activeView(), 'creation-home');
        assert.equal(await agentInput().inputValue(), '保留当前对话草稿'); assert.equal(await page.locator('.agent-chat').count(), 1);
      }
      assert.equal(report.counters.postMessage, 2); assert.equal(report.counters.createSession, 1);
    });
    await check('刷新恢复选择与历史消息', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' }); await page.getByTestId('creation-workbench').waitFor();
      const conversation = page.getByTestId('creation-conversation');
      if (!(await conversation.isVisible())) await page.getByTestId('continue-session').click();
      await agentInput().waitFor(); await page.locator('.msg.user').filter({ hasText: '做三条图书视频' }).waitFor();
      assert.equal(await agentInput().inputValue(), '保留当前对话草稿'); assert.equal(await activeView(), 'creation-home'); assert.equal(report.counters.postMessage, 2); assert.equal(report.counters.createSession, 1);
      assert.equal(await page.getByTestId('agent-aspect-ratio').inputValue(), '16:9');
      assert.equal(await page.getByTestId('agent-target-duration').inputValue(), '2');
      assert.equal(await page.getByTestId('agent-research').isChecked(), true);
      await page.getByTestId('back-to-creation-start').click();
      assert.equal(await page.getByTestId('creation-aspect-ratio').inputValue(), '16:9');
      assert.equal(await page.getByTestId('creation-target-duration').inputValue(), '2');
      assert.equal(await page.getByTestId('creation-research').isChecked(), true);
    });
    assert.deepEqual(report.pageErrors, []); assert.deepEqual(report.consoleErrors, []); assert.deepEqual(report.unexpectedApi, []); assert.deepEqual(report.externalRequests, []); assert.equal(report.counters.callTool, 0); assert.equal(report.counters.createTask, 0);
    report.ok = true;
  } finally {
    report.finishedAt = new Date().toISOString(); fs.writeFileSync(path.join(runDir, 'creation-single-entry-report.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify({ ok: report.ok, checks: report.checks.length, runDir })); if (browser) await browser.close();
  }
}
run().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
