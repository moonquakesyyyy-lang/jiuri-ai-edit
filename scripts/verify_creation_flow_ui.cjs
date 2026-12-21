'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const root = path.resolve(__dirname, '..');
const lab = path.resolve(process.env.JIURI_VERIFY_LAB
  || path.join(root, 'artifacts', 'creation-p0-20261115', 'http-astra-serve-01'));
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
const pendingOnly = process.argv.includes('--pending-only');
const stamp = new Date().toISOString().replace(/[:.]/g, '-');
const shotDir = path.join(lab, `browser-creation-flow-${stamp}`);
fs.mkdirSync(shotDir, { recursive: true });

const report = {
  ok: false,
  status: 'running',
  base,
  lab,
  sessionId: config.sessionId,
  materials: config.materials || '',
  outputDir: config.outputDir || '',
  startedAt: new Date().toISOString(),
  checks: [],
  requests: [],
  failures: [],
  screenshots: [],
  layouts: [],
  sessions: {},
  drafts: {},
  flow: {},
  paidCalls: 0,
};
let browser;
let page;

async function check(name, action) {
  try {
    const detail = await action();
    report.checks.push({ name, ok: true, ...(detail === undefined ? {} : { detail }) });
    return detail;
  } catch (error) {
    report.checks.push({ name, ok: false, error: error.message });
    throw error;
  }
}

async function poll(action, timeout = 60000, label = '状态') {
  const until = Date.now() + timeout;
  let lastError = null;
  while (Date.now() < until) {
    try {
      const value = await action();
      if (value) return value;
    } catch (error) {
      lastError = error;
    }
    await page.waitForTimeout(200);
  }
  throw new Error(`等待${label}超时${lastError ? `: ${lastError.message}` : ''}`);
}

async function api(endpoint, method = 'GET', body) {
  return page.evaluate(async ({ apiBase, token, endpoint, method, body }) => {
    const response = await fetch(`${apiBase}/api/v1${endpoint}`, {
      method,
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'application/json',
        ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const text = await response.text();
    let payload = null;
    try { payload = text ? JSON.parse(text) : null; } catch { payload = text; }
    if (!response.ok) {
      const message = payload?.detail?.message || payload?.detail || payload?.error?.message
        || payload?.message || text || `HTTP ${response.status}`;
      throw new Error(`${method} ${endpoint}: HTTP ${response.status} ${message}`);
    }
    return payload;
  }, { apiBase: base, token: config.token, endpoint, method, body });
}

async function gotoApp() {
  let lastError;
  for (let attempt = 0; attempt < 40; attempt += 1) {
    try {
      await page.goto(base, { waitUntil: 'domcontentloaded', timeout: 12000 });
      await page.getByTestId('creation-workbench').waitFor({ timeout: 8000 });
      return;
    } catch (error) {
      lastError = error;
      await page.waitForTimeout(500);
    }
  }
  throw new Error(`隔离前端未就绪: ${lastError?.message || ''}`);
}

async function openProject(sessionId) {
  await page.locator('.sidebar [data-view="projects"]').click();
  await page.getByTestId('project-list').waitFor();
  const continueButton = page.getByTestId(`project-continue-${sessionId}`);
  await continueButton.waitFor();
  await continueButton.scrollIntoViewIfNeeded();
  await continueButton.click();
  await page.getByTestId('creation-workbench').waitFor();
  await page.getByTestId('creation-conversation').waitFor({ state: 'visible' });
  await page.getByTestId('agent-message-input').waitFor();
  await page.locator('.chat-head').filter({ hasText: sessionId }).waitFor();
}

async function ensureConversation() {
  if (await page.getByTestId('agent-message-input').isVisible().catch(() => false)) return;
  await page.getByTestId('continue-session').click();
  await page.getByTestId('creation-conversation').waitFor({ state: 'visible' });
  await page.getByTestId('agent-message-input').waitFor();
}

function visiblePanel() {
  return page.locator('[data-testid="creation-project-panel"]:visible').first();
}

async function capture(filename) {
  const target = path.join(shotDir, filename);
  await page.screenshot({ path: target, fullPage: true });
  report.screenshots.push(path.relative(lab, target));
  return target;
}

async function checkNoHorizontalOverflow(name) {
  const metrics = await page.evaluate(() => {
    const width = window.innerWidth;
    const offenders = [];
    for (const element of document.querySelectorAll('body *')) {
      const style = getComputedStyle(element);
      if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      const rect = element.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) continue;
      if (rect.right > width + 2 || rect.left < -2) {
        offenders.push({
          tag: element.tagName,
          testid: element.getAttribute('data-testid') || '',
          className: String(element.className || '').slice(0, 80),
          left: Math.round(rect.left),
          right: Math.round(rect.right),
        });
        if (offenders.length >= 8) break;
      }
    }
    return {
      innerWidth: width,
      documentScrollWidth: document.documentElement.scrollWidth,
      bodyScrollWidth: document.body.scrollWidth,
      offenders,
    };
  });
  report.layouts.push({ name, ...metrics });
  assert.ok(metrics.documentScrollWidth <= metrics.innerWidth + 2,
    `${name} 文档横向溢出: ${metrics.documentScrollWidth} > ${metrics.innerWidth}`);
  assert.ok(metrics.bodyScrollWidth <= metrics.innerWidth + 2,
    `${name} body 横向溢出: ${metrics.bodyScrollWidth} > ${metrics.innerWidth}`);
  return metrics;
}

function countTaskPosts() {
  return report.requests.filter(item => item.method === 'POST' && /\/tasks$/.test(item.pathname)).length;
}

async function run() {
  try {
    const chrome = [
      'C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
    ].find(candidate => fs.existsSync(candidate));
    assert.ok(chrome, '找不到系统 Chrome');
    browser = await chromium.launch({ executablePath: chrome, headless: true });
    report.browser = browser.version();
    const context = await browser.newContext({
      viewport: { width: 1340, height: 954 },
      serviceWorkers: 'block',
    });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol)
          && !['127.0.0.1', 'localhost'].includes(url.hostname)) {
        report.failures.push(`外网请求被拦截: ${url.origin}${url.pathname}`);
        return route.abort('blockedbyclient');
      }
      return route.continue();
    });
    page = await context.newPage();
    page.setDefaultTimeout(20000);
    page.on('pageerror', error => report.failures.push(`pageerror: ${error.message}`));
    page.on('request', request => {
      const url = new URL(request.url());
      if (url.pathname.startsWith('/api/')) {
        report.requests.push({ method: request.method(), pathname: url.pathname });
      }
    });

    await gotoApp();
    const initial = await api(`/agent/sessions/${encodeURIComponent(config.sessionId)}/creation`);
    if (pendingOnly) {
      report.flow.pendingInitial = {
        state: initial.flow.state,
        nextAction: initial.flow.next_action,
        pending: initial.flow.pending_confirmation_ids,
        steps: Object.fromEntries(initial.flow.steps.map(step => [step.id, step.state])),
      };
      assert.equal(initial.flow.next_action.kind, 'confirm');
      assert.ok(initial.flow.pending_confirmation_ids.length > 0);
      assert.equal(initial.flow.steps.find(step => step.id === 'preview')?.state, 'waiting_confirmation');
      assert.notEqual(initial.flow.steps.find(step => step.id === 'render')?.state, 'waiting_confirmation');
      await openProject(config.sessionId);
      const panel = visiblePanel();
      const navigation = panel.getByTestId('flow-next-action');
      await poll(async () => await navigation.isEnabled(), 30000, '确认导航按钮 enabled');
      assert.match(await navigation.innerText(), /核对待确认操作/);
      const confirmation = page.getByTestId('execution-confirmation').last();
      await confirmation.waitFor();
      await navigation.click();
      await page.waitForTimeout(800);
      assert.equal(await page.evaluate(() =>
        document.activeElement?.getAttribute('data-testid') || ''), 'confirm-execution');
      const intersects = await confirmation.evaluate(element => {
        const rect = element.getBoundingClientRect();
        return rect.top < window.innerHeight && rect.bottom > 0;
      });
      assert.equal(intersects, true);
      await capture('creation-flow-confirm-navigation.png');
      report.checks.push({
        name: '待确认导航按钮 enabled 且点击聚焦确认卡',
        ok: true,
        detail: { enabled: true, activeElement: 'confirm-execution', intersects: true },
      });
      report.ok = true;
      report.status = 'passed';
      return;
    }
    report.flow.initial = {
      state: initial.flow.state,
      workflow: initial.flow.workflow,
      briefRevision: initial.brief.revision,
      planRevision: initial.flow.plan_revision,
      nextAction: initial.flow.next_action,
      stepStates: Object.fromEntries(initial.flow.steps.map(step => [step.id, step.state])),
    };
    assert.equal(initial.flow.workflow, 'mix');
    assert.equal(initial.flow.state, 'complete');
    assert.ok(initial.brief.revision >= 1);

    await check('当前已完成 mix 会话显示真实 brief 与 flow', async () => {
      await openProject(config.sessionId);
      const panel = visiblePanel();
      await panel.getByTestId('flow-state').waitFor();
      assert.equal((await panel.getByTestId('flow-state').innerText()).trim(), '已完成');
      assert.match(await panel.getByTestId('creation-brief-summary').innerText(), /档案 v\d+/);
      assert.equal(await panel.getByTestId('flow-step-plan').getAttribute('data-step-state'), 'complete');
      assert.equal(await panel.getByTestId('flow-step-render').getAttribute('data-step-state'), 'complete');
      assert.match(await panel.getByTestId('flow-step-state-render').innerText(), /成片待核对/);
      await capture('creation-flow-desktop-completed.png');
      await checkNoHorizontalOverflow('desktop-1340-conversation');
    });

    await check('614 窄屏会话与首页无横向溢出', async () => {
      await page.setViewportSize({ width: 614, height: 900 });
      await page.waitForTimeout(300);
      await checkNoHorizontalOverflow('narrow-614-conversation');
      await capture('creation-flow-narrow-614-conversation.png');
      await page.getByTestId('back-to-creation-start').click();
      await page.getByTestId('creation-prompt').waitFor();
      await checkNoHorizontalOverflow('narrow-614-home');
      await capture('creation-flow-narrow-614-home.png');
      await page.setViewportSize({ width: 1340, height: 954 });
      await page.waitForTimeout(300);
      await ensureConversation();
      await checkNoHorizontalOverflow('desktop-1340-restored');
    });

    await check('新开与切回会话隔离未保存草稿', async () => {
      const draftTitle = `S1 本地草稿 ${stamp}`;
      await visiblePanel().getByTestId('brief-title').fill(draftTitle);
      report.drafts.originalDraft = draftTitle;
      report.drafts.storageAfterEdit = await page.evaluate(
        key => localStorage.getItem(key), 'jiuri_creation_project_drafts_v1');
      await page.getByTestId('new-session').click();
      const newSessionId = await poll(async () => {
        const selection = await api('/agent/selection/agent');
        return selection.session_id && selection.session_id !== config.sessionId
          ? selection.session_id : '';
      }, 30000, '新会话选择');
      report.sessions.newSessionId = newSessionId;
      await page.locator('.chat-head').filter({ hasText: newSessionId }).waitFor();
      await poll(async () => (await visiblePanel().getByTestId('brief-title').inputValue()) === '',
        30000, '新会话空草稿');
      report.drafts.storageAfterNewSession = await page.evaluate(
        key => localStorage.getItem(key), 'jiuri_creation_project_drafts_v1');
      report.drafts.visibleInputsAfterNewSession = await page.locator(
        '[data-testid="creation-project-panel"]:visible [data-testid="brief-title"]').evaluateAll(
        elements => elements.map(element => element.value));
      await capture('creation-flow-new-session-empty.png');

      await openProject(config.sessionId);
      report.drafts.storageAfterReturn = await page.evaluate(
        key => localStorage.getItem(key), 'jiuri_creation_project_drafts_v1');
      report.drafts.visibleInputsAfterReturn = await page.locator(
        '[data-testid="creation-project-panel"]:visible [data-testid="brief-title"]').evaluateAll(
        elements => elements.map(element => element.value));
      await poll(async () => (await visiblePanel().getByTestId('brief-title').inputValue()) === draftTitle,
        30000, '原会话草稿恢复');
      await capture('creation-flow-draft-isolated.png');
      report.drafts.restoredDraft = draftTitle;
    });

    let savedBrief;
    await check('UI 修改档案保存并刷新旧方案失效状态', async () => {
      const panel = visiblePanel();
      const title = `${report.drafts.originalDraft} 已保存`;
      const objective = `${initial.brief.content.objective}｜UI 验收 ${stamp}`;
      await panel.getByTestId('brief-title').fill(title);
      await panel.getByTestId('brief-objective').fill(objective);
      const [response] = await Promise.all([
        page.waitForResponse(item => item.request().method() === 'PUT'
          && new URL(item.url()).pathname.endsWith(
            `/api/v1/agent/sessions/${config.sessionId}/creation/brief`)),
        panel.getByTestId('save-brief').click(),
      ]);
      assert.equal(response.status(), 200);
      savedBrief = await poll(async () => {
        const view = await api(`/agent/sessions/${encodeURIComponent(config.sessionId)}/creation`);
        return view.brief.content.title === title ? view : null;
      }, 30000, '档案保存回读');
      report.drafts.savedTitle = title;
      report.flow.afterBriefSave = {
        revision: savedBrief.brief.revision,
        state: savedBrief.flow.state,
        planStep: savedBrief.flow.steps.find(step => step.id === 'plan')?.state,
        nextAction: savedBrief.flow.next_action,
      };
      assert.ok(savedBrief.brief.revision > initial.brief.revision);
      assert.equal(savedBrief.flow.steps.find(step => step.id === 'plan')?.state, 'blocked');
      assert.equal(savedBrief.flow.next_action.kind, 'propose_plan');
      await poll(async () => await visiblePanel().getByTestId('flow-step-plan')
        .getAttribute('data-step-state') === 'blocked', 30000, 'UI 旧方案失效');
      assert.match(await visiblePanel().getByTestId('flow-next-action').innerText(), /重新生成方案/);
      await capture('creation-flow-old-plan-invalid.png');
    });

    await check('刷新后档案与流程持久', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await openProject(config.sessionId);
      await poll(async () => (await visiblePanel().getByTestId('brief-title').inputValue())
        === report.drafts.savedTitle, 30000, '刷新后档案恢复');
      const view = await api(`/agent/sessions/${encodeURIComponent(config.sessionId)}/creation`);
      assert.equal(view.brief.revision, savedBrief.brief.revision);
      assert.equal(view.flow.next_action.kind, 'propose_plan');
      await capture('creation-flow-reload-persisted.png');
    });

    await check('生成方案不直接建任务，preview 出现确认', async () => {
      const taskPostsBefore = countTaskPosts();
      const panel = visiblePanel();
      assert.equal((await api(`/agent/sessions/${encodeURIComponent(config.sessionId)}/creation`))
        .flow.next_action.kind, 'propose_plan');
      const [planResponse] = await Promise.all([
        page.waitForResponse(item => item.request().method() === 'POST'
          && new URL(item.url()).pathname.endsWith(
            `/api/v1/agent/sessions/${config.sessionId}/creation/continue`), { timeout: 60000 }),
        panel.getByTestId('flow-next-action').click(),
      ]);
      assert.equal(planResponse.status(), 200);
      const afterPlan = await poll(async () => {
        const view = await api(`/agent/sessions/${encodeURIComponent(config.sessionId)}/creation`);
        return view.flow.next_action.kind === 'preview'
          || view.flow.pending_confirmation_ids.length > 0 ? view : null;
      }, 60000, '方案生成后的预览入口');
      report.flow.afterPlan = {
        state: afterPlan.flow.state,
        planStep: afterPlan.flow.steps.find(step => step.id === 'plan')?.state,
        nextAction: afterPlan.flow.next_action,
        pending: afterPlan.flow.pending_confirmation_ids.length,
      };
      assert.equal(countTaskPosts(), taskPostsBefore);

      if (afterPlan.flow.next_action.kind === 'preview') {
        assert.equal(afterPlan.flow.pending_confirmation_ids.length, 0);
        assert.match(await visiblePanel().getByTestId('flow-next-action').innerText(), /准备预览/);
        const [previewResponse] = await Promise.all([
          page.waitForResponse(item => item.request().method() === 'POST'
            && new URL(item.url()).pathname.endsWith(
              `/api/v1/agent/sessions/${config.sessionId}/creation/continue`), { timeout: 60000 }),
          visiblePanel().getByTestId('flow-next-action').click(),
        ]);
        assert.equal(previewResponse.status(), 200);
        const pendingView = await poll(async () => {
          const view = await api(`/agent/sessions/${encodeURIComponent(config.sessionId)}/creation`);
          return view.flow.pending_confirmation_ids.length > 0 ? view : null;
        }, 60000, '预览确认');
        report.flow.afterPreview = {
          state: pendingView.flow.state,
          nextAction: pendingView.flow.next_action,
          pending: pendingView.flow.pending_confirmation_ids,
          steps: Object.fromEntries(pendingView.flow.steps.map(step => [step.id, step.state])),
        };
        assert.equal(pendingView.flow.pending_confirmation_ids.length, 1);
        assert.equal(pendingView.flow.next_action.kind, 'confirm');
        assert.equal(pendingView.flow.steps.find(step => step.id === 'preview')?.state,
          'waiting_confirmation');
        assert.notEqual(pendingView.flow.steps.find(step => step.id === 'render')?.state,
          'waiting_confirmation');
        assert.notEqual(await visiblePanel().getByTestId('flow-step-render')
          .getAttribute('data-step-state'), 'waiting_confirmation');
        await page.getByTestId('execution-confirmation').last().waitFor();
        assert.equal(countTaskPosts(), taskPostsBefore);
        const navigation = visiblePanel().getByTestId('flow-next-action');
        await poll(async () => await navigation.isEnabled(), 30000, '确认导航按钮 enabled');
        assert.match(await navigation.innerText(), /核对待确认操作/);
        await navigation.click();
        await page.waitForTimeout(800);
        assert.equal(await page.evaluate(() =>
          document.activeElement?.getAttribute('data-testid') || ''), 'confirm-execution');
        await capture('creation-flow-preview-confirmation.png');
      } else {
        report.flow.planConfirmationWithoutPreview = true;
        await page.getByTestId('execution-confirmation').last().waitFor();
        await capture('creation-flow-plan-confirmation.png');
      }
    });

    assert.deepEqual(report.failures, []);
    report.ok = true;
    report.status = 'passed';
  } catch (error) {
    report.status = 'failed';
    report.error = error.stack || error.message;
    if (page) {
      await page.screenshot({ path: path.join(shotDir, 'creation-flow-failure.png'), fullPage: true })
        .catch(() => {});
    }
  } finally {
    if (browser) await browser.close().catch(() => {});
    report.finishedAt = new Date().toISOString();
    const reportPath = path.join(lab, pendingOnly
      ? 'creation-flow-ui-pending-report.json'
      : 'creation-flow-ui-report.json');
    fs.writeFileSync(reportPath, JSON.stringify(report, null, 2) + '\n');
    console.log(JSON.stringify({
      ok: report.ok,
      status: report.status,
      checks: report.checks.length,
      report: reportPath,
      screenshots: shotDir,
      sessionId: report.sessionId,
    }));
    if (report.error) console.error(report.error);
    if (!report.ok) process.exitCode = 1;
  }
}

run();
