'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('../desktop/electron/node_modules/playwright');

assert.ok(process.env.JIURI_STORY_LAB, '请指定 JIURI_STORY_LAB');
const lab = path.resolve(process.env.JIURI_STORY_LAB);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
assert.match(config.base, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.ok(config.token, 'server.json缺少本地鉴权信息');
const report = { ok: false, base: config.base, startedAt: new Date().toISOString(),
  modelMode: 'local-controlled', paidCalls: 0, checks: [], requests: [], externalRequests: [],
  errors: [], screenshots: [], layouts: [], taskWrites: 0 };
let browser;
let page;

async function api(endpoint, body, method = body === undefined ? 'GET' : 'POST') {
  const response = await fetch(`${config.base}/api/v1${endpoint}`, {
    method, headers: { Authorization: `Bearer ${config.token}`, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const value = await response.json();
  assert.ok(response.ok, `${endpoint}: HTTP ${response.status} ${value.error?.message || value.detail?.message || ''}`);
  return value;
}
async function poll(action, timeout = 20000) {
  const until = Date.now() + timeout;
  while (Date.now() < until) {
    const value = await action();
    if (value) return value;
    await page.waitForTimeout(100);
  }
  throw new Error('等待剧本草稿状态超时');
}
async function check(name, action) {
  try { const detail = await action(); report.checks.push({ name, ok: true, ...(detail === undefined ? {} : { detail }) }); }
  catch (error) { report.checks.push({ name, ok: false, error: error.message }); throw error; }
}

async function run() {
  try {
    const chrome = ['C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe', config.browser].find(value => value && fs.existsSync(value));
    assert.ok(chrome, '未找到浏览器');
    browser = await chromium.launch({ executablePath: chrome, headless: true });
    report.browser = browser.version();
    const context = await browser.newContext({ viewport: { width: 1340, height: 954 }, serviceWorkers: 'block' });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol) && !['127.0.0.1', 'localhost'].includes(url.hostname)) {
        report.externalRequests.push({ origin: url.origin, pathname: url.pathname });
        return route.abort('blockedbyclient');
      }
      return route.continue();
    });
    page = await context.newPage();
    page.setDefaultTimeout(15000);
    page.on('pageerror', error => report.errors.push(error.message));
    page.on('request', request => {
      const url = new URL(request.url());
      if (!url.pathname.startsWith('/api/')) return;
      report.requests.push({ method: request.method(), pathname: url.pathname });
      if (request.method() === 'POST' && /\/tasks(?:\/|$)/.test(url.pathname)) report.taskWrites += 1;
    });
    const workspace = () => page.getByTestId('story-draft-workspace');
    const title = () => page.getByTestId('story-title');
    const capture = async filename => {
      await page.screenshot({ path: path.join(lab, filename), fullPage: true });
      report.screenshots.push(filename);
    };
    const open = async () => {
      await page.locator('.sidebar [data-view="agent-chat"]').click();
      await page.getByTestId('agent-message-input').waitFor();
      await page.getByTestId('show-story-draft').click();
      await workspace().waitFor();
    };
    const titleIs = expected => page.waitForFunction(value => document.querySelector('[data-testid="story-title"]')?.value === value, expected);
    const save = async tool => {
      const response = page.waitForResponse(value => value.request().method() === 'POST' && value.url().endsWith(`/tools/${tool}`));
      await page.getByTestId('story-save').click();
      const received = await response;
      assert.equal(received.status(), 200);
      await poll(async () => !(await page.getByTestId('story-status').count()) ? false
        : (await page.getByTestId('story-status').innerText()).startsWith('已保存'));
      return received.json();
    };
    const selectSession = async sid => {
      const selection = await api('/agent/selection/agent');
      await api('/agent/selection/agent', { session_id: sid, expected_revision: selection.revision }, 'PUT');
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await page.getByTestId('current-session-id').filter({ hasText: sid }).waitFor();
      await open();
    };
    let sessionA;
    let sessionB;
    let original;
    await check('首页短剧入口恢复服务端模型三镜草稿', async () => {
      await page.goto(config.base, { waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      assert.equal(await page.locator('.sidebar [aria-current="page"]').getAttribute('data-view'), 'creation-home');
      await page.getByTestId('workflow-drama').click();
      await page.getByTestId('open-story-workspace').click();
      await workspace().waitFor();
      sessionA = (await api('/agent/selection/agent')).session_id;
      assert.ok(sessionA);
      original = (await poll(async () => {
        const snapshot = await api(`/agent/sessions/${sessionA}`);
        return snapshot.story_draft?.content.shots.length === 3 ? snapshot : null;
      })).story_draft;
      assert.equal(original.revision, 1);
      await titleIs(original.content.title);
      await page.getByTestId('story-tab-shots').click();
      assert.equal(await page.getByTestId('story-shot').count(), 3);
      const events = (await api(`/agent/sessions/${sessionA}/events`)).events;
      assert.ok(events.some(event => event.type === 'tool_result' && event.payload.tool === 'prepare_story_draft'));
      report.sessionA = sessionA;
      await capture('story-ui-model-three-shots.png');
    });
    const editedTitle = '家庭阅读短剧 · UI修订';
    const editedPrompt = '亲子共读时，镜头从书页缓慢推向孩子的表情';
    await check('UI编辑标题和分镜保存v2并检查准备缺项', async () => {
      await title().fill(editedTitle);
      await page.getByTestId('story-shot').first().locator('textarea').first().fill(editedPrompt);
      const response = await save('update_story_draft');
      assert.equal(response.result.story_draft.revision, 2);
      const saved = (await api(`/agent/sessions/${sessionA}`)).story_draft;
      assert.equal(saved.content.title, editedTitle);
      assert.equal(saved.content.shots[0].visual_prompt, editedPrompt);
      const validationResponse = page.waitForResponse(value => value.url().endsWith('/tools/validate_story_draft') && value.request().method() === 'POST');
      await page.getByTestId('story-validate').click();
      const validation = (await (await validationResponse).json()).result;
      assert.equal(validation.valid, true);
      assert.ok(Array.isArray(validation.issues));
      report.validationV2 = validation;
      await capture('story-ui-saved-v2.png');
    });
    await check('刷新首页后草稿工作区恢复保存版本', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await page.getByTestId('current-session-id').filter({ hasText: sessionA }).waitFor();
      await open();
      await titleIs(editedTitle);
      assert.match(await workspace().locator('.story-meta').innerText(), /v2/);
      await page.getByTestId('story-tab-shots').click();
      assert.equal(await page.getByTestId('story-shot').count(), 3);
      assert.equal(await page.getByTestId('story-shot').first().locator('textarea').first().inputValue(), editedPrompt);
      await capture('story-ui-recovered-v2.png');
    });
    await check('后台更新v3后冲突保留未保存输入并手动重载', async () => {
      const localTitle = '本窗口尚未保存的标题';
      await title().fill(localTitle);
      const content = JSON.parse(JSON.stringify((await api(`/agent/sessions/${sessionA}`)).story_draft.content));
      content.title = '后台已保存版本3';
      await api(`/agent/sessions/${sessionA}/tools/update_story_draft`, { args: { content, base_revision: 2,
        client_request_id: `story-ui-background-${Date.now()}`, source_text: content.script } });
      const rejected = page.waitForResponse(value => value.url().endsWith('/tools/update_story_draft') && value.request().method() === 'POST');
      await page.getByTestId('story-save').click();
      const conflictResponse = await rejected;
      assert.equal(conflictResponse.status(), 422);
      const conflictBody = await conflictResponse.json();
      assert.equal(conflictBody.detail?.code ?? conflictBody.error?.code, 'E_STORY_REVISION_CONFLICT');
      await page.getByTestId('story-error').waitFor();
      assert.equal(await title().inputValue(), localTitle);
      report.conflictMessage = await page.getByTestId('story-error').innerText();
      assert.ok(report.conflictMessage.length > 0);
      await capture('story-ui-conflict-preserved.png');
      await page.getByTestId('story-reload').click();
      await titleIs(content.title);
      await poll(async () => (await page.getByTestId('story-status').innerText()).includes('已重载 v3'));
      assert.equal(await page.getByTestId('story-unsaved').count(), 0);
    });
    await check('新会话通过UI手工创建空骨架v1', async () => {
      await page.getByTestId('new-session').click();
      sessionB = await poll(async () => {
        const sid = (await api('/agent/selection/agent')).session_id;
        return sid && sid !== sessionA ? sid : null;
      });
      await page.getByTestId('show-story-draft').click();
      await workspace().waitFor();
      await titleIs('');
      await title().fill('手工创建的家庭故事');
      await page.getByTestId('story-synopsis').fill('爸爸与孩子在睡前一起阅读。');
      await page.getByTestId('story-script').fill('孩子翻开图书，爸爸陪孩子读完一页。');
      const response = await save('prepare_story_draft');
      const document = response.result.story_draft;
      assert.equal(document.session_id, sessionB);
      assert.equal(document.revision, 1);
      for (const key of ['episodes', 'characters', 'scenes', 'shots']) assert.deepEqual(document.content[key], []);
      const validationResponse = page.waitForResponse(value => value.url().endsWith('/tools/validate_story_draft') && value.request().method() === 'POST');
      await page.getByTestId('story-validate').click();
      const validation = (await (await validationResponse).json()).result;
      assert.ok(validation.issues.length > 0, '空骨架应显示内容准备缺项');
      report.validationSkeleton = validation;
      report.sessionB = sessionB;
      await capture('story-ui-manual-skeleton.png');
    });
    await check('会话A与B内容隔离并分别刷新恢复', async () => {
      await selectSession(sessionA);
      await titleIs('后台已保存版本3');
      await page.getByTestId('story-tab-shots').click();
      assert.equal(await page.getByTestId('story-shot').count(), 3);
      await selectSession(sessionB);
      await titleIs('手工创建的家庭故事');
      await page.getByTestId('story-tab-shots').click();
      assert.equal(await page.getByTestId('story-shot').count(), 0);
      assert.equal((await api(`/agent/sessions/${sessionA}`)).story_draft.content.title, '后台已保存版本3');
    });
    for (const viewport of [{ width: 1340, height: 954 }, { width: 683, height: 512 }]) {
      await check(`${viewport.width}x${viewport.height}草稿布局与操作可达`, async () => {
        await page.setViewportSize(viewport);
        await title().scrollIntoViewIfNeeded();
        const geometry = await workspace().evaluate(element => {
          const rect = element.getBoundingClientRect();
          const content = document.querySelector('.content-viewport');
          return { width: rect.width, clientWidth: element.clientWidth, scrollWidth: element.scrollWidth,
            contentClientWidth: content.clientWidth, contentScrollWidth: content.scrollWidth,
            documentClientWidth: document.documentElement.clientWidth, documentScrollWidth: document.documentElement.scrollWidth };
        });
        assert.ok(geometry.width > 0);
        assert.ok(geometry.scrollWidth <= geometry.clientWidth + 1, '工作区横向溢出');
        assert.ok(geometry.contentScrollWidth <= geometry.contentClientWidth + 1, '主内容横向溢出');
        assert.ok(geometry.documentScrollWidth <= geometry.documentClientWidth + 1, '页面横向溢出');
        report.layouts.push({ viewport, ...geometry });
        await page.getByTestId('story-title').click({ trial: true });
        await page.getByTestId('story-tab-episodes').click();
        await page.getByTestId('story-add-item').click({ trial: true });
        await page.getByTestId('story-reload').click({ trial: true });
        await page.getByTestId('story-reload').scrollIntoViewIfNeeded();
        await capture(`story-ui-${viewport.width}x${viewport.height}.png`);
      });
    }
    await check('文本草稿旅程任务创建与外网请求计数', async () => {
      assert.deepEqual((await api('/tasks')).tasks, []);
      assert.equal(report.taskWrites, 0);
      assert.deepEqual(report.externalRequests, []);
      assert.deepEqual(report.errors, []);
      const verificationPath = path.join(lab, 'verification.json');
      if (fs.existsSync(verificationPath)) {
        const verification = JSON.parse(fs.readFileSync(verificationPath, 'utf8'));
        assert.equal(verification.paidCalls, 0);
      }
    });
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    process.exitCode = 1;
    if (page) await page.screenshot({ path: path.join(lab, 'story-ui-failure.png'), fullPage: true }).catch(() => {});
  } finally {
    if (browser) await browser.close().catch(() => {});
    report.finishedAt = new Date().toISOString();
    const filename = path.join(lab, 'story-ui-report.json');
    fs.writeFileSync(filename, JSON.stringify(report, null, 2) + '\n');
    console.log(JSON.stringify({ ok: report.ok, checks: report.checks.length, report: filename,
      screenshots: report.screenshots, taskWrites: report.taskWrites, paidCalls: report.paidCalls }));
    if (report.error) console.error(report.error);
  }
}

run().catch(error => { console.error(error.message); process.exitCode = 1; });
