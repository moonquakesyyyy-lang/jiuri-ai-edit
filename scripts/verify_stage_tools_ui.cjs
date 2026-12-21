'use strict';

const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const root = path.resolve(__dirname, '..');
const args = process.argv.slice(2);
function option(name) {
  const inline = args.find(value => value.startsWith(name + '='));
  if (inline) return inline.slice(name.length + 1);
  const index = args.indexOf(name);
  return index >= 0 ? args[index + 1] : '';
}
const lab = path.resolve(option('--lab') || process.env.JIURI_VERIFY_LAB
  || path.join(root, 'artifacts', 'creation-p1-20261115', 'source-http'));
const configPath = path.join(lab, 'server.json');
if (!fs.existsSync(configPath)) {
  console.log(JSON.stringify({ ok: false, status: 'waiting-for-server', config: configPath }));
  process.exit(3);
}
const config = JSON.parse(fs.readFileSync(configPath, 'utf8'));
assert.equal(config.state, 'running', `隔离服务未运行: ${config.state}`);
assert.match(config.base, /^http:\/\/127\.0\.0\.1:\d+$/, '只允许本机隔离服务');
assert.ok(config.token, 'server.json 缺少 token');
assert.ok(config.sessionId, 'server.json 缺少 sessionId');
const base = config.base.replace(/\/+$/, '');
const requestedUnknown = option('--unknown-session') || process.env.JIURI_VERIFY_UNKNOWN_SESSION || '';
const reportPath = path.join(lab, 'stage-tools-ui-report.json');
const report = {
  ok: false,
  status: 'running',
  startedAt: new Date().toISOString(),
  script: { path: path.relative(root, __filename),
    sha256: crypto.createHash('sha256').update(fs.readFileSync(__filename)).digest('hex') },
  lab,
  base,
  selectedSessionId: config.sessionId,
  browser: '',
  paidCalls: 0,
  checks: [],
  fixtures: {},
  screenshots: [],
  pageErrors: [],
  failedResponses: [],
  externalRequests: [],
  taskPosts: 0,
};
let browser;
let page;

const STAGE_LABELS = {
  empty: '等待需求',
  materials: '素材准备',
  plan: '方案设计',
  story: '故事分镜',
  speech: '口播配音',
  subtitle: '字幕处理',
  precut: '精剪准备',
  pending: '等待处理',
  unknown: '状态待确认',
  result: '查看结果',
  archived: '已归档',
};

function write() {
  fs.writeFileSync(reportPath, JSON.stringify(report, null, 2));
}

async function check(name, action) {
  try {
    const detail = await action();
    report.checks.push({ name, ok: true, ...(detail === undefined ? {} : { detail }) });
    write();
    return detail;
  } catch (error) {
    report.checks.push({ name, ok: false, error: error.message });
    write();
    throw error;
  }
}

async function poll(action, label, timeout = 45000) {
  const until = Date.now() + timeout;
  let lastError = null;
  while (Date.now() < until) {
    try {
      const value = await action();
      if (value) return value;
    } catch (error) {
      lastError = error;
    }
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  throw new Error(`等待${label}超时${lastError ? `: ${lastError.message}` : ''}`);
}

async function raw(endpoint, method = 'GET', body) {
  const response = await fetch(`${base}/api/v1${endpoint}`, {
    method,
    signal: AbortSignal.timeout(30000),
    headers: {
      Authorization: `Bearer ${config.token}`,
      Accept: 'application/json',
      ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const text = await response.text();
  let value = null;
  try { value = text ? JSON.parse(text) : null; } catch { value = text; }
  return { status: response.status, value };
}

async function api(endpoint, method = 'GET', body) {
  const result = await raw(endpoint, method, body);
  assert.ok(result.status < 400,
    `${method} ${endpoint}: HTTP ${result.status} ${JSON.stringify(result.value)}`);
  return result.value;
}

async function selectSession(sessionId) {
  const selection = await api('/agent/selection/agent');
  if (selection.session_id === sessionId) return selection;
  return api('/agent/selection/agent', 'PUT',
    { session_id: sessionId, expected_revision: selection.revision });
}

async function openSession(sessionId) {
  await selectSession(sessionId);
  await page.goto(base, { waitUntil: 'domcontentloaded', timeout: 20000 });
  await page.getByTestId('creation-workbench').waitFor({ timeout: 15000 });
  const continueButton = page.getByTestId('continue-session');
  if (await continueButton.isVisible().catch(() => false)) {
    await continueButton.click();
  } else {
    const back = page.getByTestId('back-to-creation-start');
    if (await back.isVisible().catch(() => false)) await back.click();
    await continueButton.waitFor({ state: 'visible', timeout: 15000 });
    await continueButton.click();
  }
  await page.getByTestId('creation-conversation').waitFor({ state: 'visible', timeout: 15000 });
  await page.getByTestId('agent-message-input').waitFor({ timeout: 15000 });
  await page.locator('.chat-head').filter({ hasText: sessionId }).waitFor({ timeout: 15000 });
  await page.getByTestId('creation-context-panel').waitFor({ timeout: 15000 });
}

async function capture(name) {
  const full = path.join(lab, name + '.png');
  const panel = path.join(lab, name + '-panel.png');
  await page.screenshot({ path: full, fullPage: true, animations: 'disabled' });
  await page.getByTestId('creation-context-panel').screenshot({ path: panel, animations: 'disabled' });
  report.screenshots.push(path.basename(full), path.basename(panel));
}

function toolLabelMap(snapshot) {
  return new Map((snapshot.tools || []).map(tool => [tool.name, tool.label]));
}

async function verifyPolicy(name, sessionId, snapshotOverride) {
  const snapshot = snapshotOverride || await api(`/agent/sessions/${sessionId}`);
  const policy = snapshot.tool_policy;
  assert.ok(policy, `${name}: get_session 缺少 tool_policy`);
  const stageLabel = STAGE_LABELS[policy.stage] || '当前阶段';
  const expected = {
    sessionId,
    stage: policy.stage,
    stageLabel,
    toolCount: policy.tools.length,
    groups: policy.groups,
    unavailable: policy.unavailable,
  };
  report.fixtures[name] = expected;
  await openSession(sessionId);
  await poll(async () => (await page.getByTestId('context-tool-policy-stage').innerText())
    .includes(stageLabel), `${name} 阶段标签`);
  const stageText = (await page.getByTestId('context-tool-policy-stage').innerText()).trim();
  const countText = (await page.getByTestId('context-tool-policy-count').innerText()).trim();
  assert.equal(stageText, `当前阶段：${stageLabel}`);
  assert.equal(countText, `可用 ${policy.tools.length} 项`);

  const details = page.getByTestId('context-tool-unavailable');
  if (policy.unavailable.length) {
    await details.waitFor({ state: 'visible' });
    const summary = details.locator('summary');
    assert.match(await summary.innerText(), new RegExp(`${policy.unavailable.length} 项不可用原因`));
    await summary.click();
    const panelText = await page.getByTestId('context-tool-policy').innerText();
    const labels = toolLabelMap(snapshot);
    for (const item of policy.unavailable) {
      const label = labels.get(item.tool) || '相关能力';
      assert.ok(panelText.includes(label), `${name}: 缺少中文工具标签 ${label}`);
      assert.ok(panelText.includes(item.reason), `${name}: 缺少不可用原因 ${item.reason}`);
      assert.ok(!panelText.includes(item.tool), `${name}: 泄露内部工具名 ${item.tool}`);
    }
  } else {
    assert.equal(await details.count(), 0, `${name}: 无阻断时不应显示不可用详情`);
    assert.match(await page.getByTestId('context-tool-policy').innerText(), /本地前提已满足/);
  }
  return expected;
}

async function createMaterialsFixture() {
  assert.ok(config.materials, 'server.json 缺少 materials');
  const created = await api('/agent/sessions', 'POST', {
    workspace: 'agent',
    material_root: config.materials,
    output_dir: config.outputDir || path.join(lab, 'outputs'),
  });
  const sessionId = created.session.session_id;
  const inspected = await api(`/agent/sessions/${sessionId}/tools/inspect_materials`, 'POST',
    { args: {} });
  assert.equal(inspected.ok, true, JSON.stringify(inspected));
  return sessionId;
}

async function createPlanFixture(sessionId) {
  const proposed = await api(`/agent/sessions/${sessionId}/tools/propose_plan`, 'POST', {
    args: {
      mode: 'strategy',
      options: { target_duration_seconds: 2, width: 320, height: 256, output_count: 1 },
    },
  });
  assert.equal(proposed.ok, true, JSON.stringify(proposed));
  return sessionId;
}

async function discoverUnknownReceipt() {
  if (requestedUnknown) return requestedUnknown;
  const sessions = (await api('/agent/sessions?limit=200')).sessions;
  let pendingCandidate = '';
  for (const item of sessions) {
    const snapshot = await api(`/agent/sessions/${item.session_id}`);
    const policy = snapshot.tool_policy;
    if (!policy) continue;
    if (policy.stage === 'unknown') return item.session_id;
    if (!pendingCandidate && policy.stage === 'pending' && !snapshot.plan
        && (policy.unavailable || []).length && item.session_id !== config.sessionId) {
      pendingCandidate = item.session_id;
    }
  }
  return pendingCandidate;
}

function seedUnknownIntent(sessionId) {
  const dataDir = config.dataDir || path.join(lab, 'data');
  const dbPath = path.join(dataDir, 'tasks.db');
  assert.ok(fs.existsSync(dbPath), `隔离数据库不存在: ${dbPath}`);
  const database = new DatabaseSync(dbPath);
  const stamp = new Date().toISOString();
  try {
    database.prepare(`INSERT OR REPLACE INTO agent_submission_intents
      (session_id,client_request_id,kind,plan_revision,confirmation_id,request_digest,state,task_id,created_at,updated_at)
      VALUES(?,?,?,?,?,?,?,?,?,?)`).run(
      sessionId, `ui-unknown-${Date.now()}`, 'render', 0, '', '', 'unknown', '', stamp, stamp);
  } finally {
    database.close();
  }
}

async function run() {
  try {
    const chromeCandidates = [
      config.browser,
      process.env.JIURI_CHROME,
      'C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
    ].filter(Boolean);
    const executablePath = chromeCandidates.find(candidate => fs.existsSync(candidate));
    assert.ok(executablePath, '找不到可用于验收的 Chrome');
    browser = await chromium.launch({ executablePath, headless: true });
    report.browser = browser.version();
    const context = await browser.newContext({
      viewport: { width: 1340, height: 954 },
      serviceWorkers: 'block',
    });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol)
          && !['127.0.0.1', 'localhost'].includes(url.hostname)) {
        report.externalRequests.push(url.origin + url.pathname);
        return route.abort();
      }
      return route.continue();
    });
    page = await context.newPage();
    page.setDefaultTimeout(20000);
    page.on('pageerror', error => report.pageErrors.push(error.message));
    page.on('response', response => {
      if (response.status() >= 400) {
        report.failedResponses.push({ status: response.status(), url: response.url() });
      }
    });
    page.on('request', request => {
      const url = new URL(request.url());
      if (request.method() === 'POST' && url.pathname === '/api/v1/tasks') report.taskPosts += 1;
    });

    await check('result 阶段真实快照与 UI 一致', async () =>
      verifyPolicy('result', config.sessionId));
    await capture('stage-tools-result');

    let materialsSession = '';
    await check('materials 阶段通过 HTTP 隔离 fixture', async () => {
      materialsSession = await createMaterialsFixture();
      const expected = await verifyPolicy('materials', materialsSession);
      assert.equal(expected.stage, 'materials');
      return expected;
    });
    await capture('stage-tools-materials');

    await check('plan 阶段通过 HTTP 隔离 fixture', async () => {
      await createPlanFixture(materialsSession);
      const expected = await verifyPolicy('plan', materialsSession);
      assert.equal(expected.stage, 'plan');
      return expected;
    });
    await capture('stage-tools-plan');

    await check('未知收据 fixture 使用真实策略且无提交按钮', async () => {
      const sessionId = await discoverUnknownReceipt();
      assert.ok(sessionId, 'recovery fixture 中找不到未知收据会话');
      const snapshot = await api(`/agent/sessions/${sessionId}`);
      const expected = await verifyPolicy('unknown-receipt', sessionId, snapshot);
      assert.ok(['pending', 'unknown'].includes(expected.stage));
      const taskPostsBefore = report.taskPosts;
      assert.equal(await page.locator('[data-testid="execution-confirmation"]').count(), 0);
      assert.equal(await page.getByRole('button', { name: '开始制作（需确认）', exact: true }).count(), 0);
      assert.equal(await page.getByRole('button', { name: '确认执行', exact: true }).count(), 0);
      assert.equal(report.taskPosts, taskPostsBefore, '未知收据不应提交任务');
      return { ...expected, submitButtons: 0, taskPosts: report.taskPosts };
    });
    await capture('stage-tools-unknown-receipt');

    await check('unknown 阶段真实 get_session 与面板提示', async () => {
      const created = await api('/agent/sessions', 'POST', {
        workspace: 'agent',
        output_dir: config.outputDir || path.join(lab, 'outputs'),
      });
      const sessionId = created.session.session_id;
      seedUnknownIntent(sessionId);
      const snapshot = await api(`/agent/sessions/${sessionId}`);
      assert.equal(snapshot.tool_policy.stage, 'unknown');
      const expected = await verifyPolicy('unknown-stage', sessionId, snapshot);
      assert.equal(expected.stage, 'unknown');
      assert.equal(expected.stageLabel, '状态待确认');
      assert.equal(await page.locator('[data-testid="execution-confirmation"]').count(), 0);
      assert.equal(await page.getByRole('button', { name: '开始制作（需确认）', exact: true }).count(), 0);
      assert.equal(await page.getByRole('button', { name: '确认执行', exact: true }).count(), 0);
      return { ...expected, seeded: true, submitButtons: 0 };
    });
    await capture('stage-tools-unknown-stage');

    assert.deepEqual(report.pageErrors, []);
    assert.deepEqual(report.externalRequests, []);
    report.status = 'passed';
    report.ok = true;
    report.finishedAt = new Date().toISOString();
  } catch (error) {
    report.status = 'failed';
    report.error = error.stack || error.message;
    if (page) {
      report.body = await page.locator('body').innerText().catch(() => '');
      await page.screenshot({ path: path.join(lab, 'stage-tools-ui-failure.png'),
        fullPage: true }).catch(() => {});
    }
    throw error;
  } finally {
    write();
    if (browser) await browser.close();
  }
}

run().then(() => {
  console.log(JSON.stringify({
    ok: true,
    report: reportPath,
    fixtures: Object.fromEntries(Object.entries(report.fixtures)
      .map(([name, value]) => [name, { sessionId: value.sessionId, stage: value.stage,
        tools: value.toolCount, unavailable: value.unavailable.length }])),
    screenshots: report.screenshots,
    paidCalls: 0,
  }));
}).catch(error => {
  console.error(error.stack || error.message);
  process.exitCode = 1;
});
