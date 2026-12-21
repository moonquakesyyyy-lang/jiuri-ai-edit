'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { chromium } = require('../desktop/electron/node_modules/playwright');

assert.ok(process.env.JIURI_COPY_LAB);
const lab = path.resolve(process.env.JIURI_COPY_LAB);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const scriptSha256 = crypto.createHash('sha256').update(fs.readFileSync(__filename)).digest('hex');
const report = {
  ok: false, scriptSha256, startedAt: new Date().toISOString(), lab,
  checks: [], screenshots: [], layouts: [], pageErrors: [], failedResponses: [], externalRequests: [],
};
let browser;
let page;

function save() {
  fs.writeFileSync(path.join(lab, 'copy-ui-report.json'), JSON.stringify(report, null, 2));
}

async function api(endpoint, body, method = body === undefined ? 'GET' : 'POST') {
  const response = await fetch(config.base + '/api/v1' + endpoint, {
    method, signal: AbortSignal.timeout(30000),
    headers: { Authorization: 'Bearer ' + config.token, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const value = await response.json();
  assert.ok(response.ok, endpoint + ' ' + response.status + ' ' + JSON.stringify(value));
  return value;
}

async function check(name, action) {
  try {
    const detail = await action();
    report.checks.push({ name, ok: true, detail });
    save();
    return detail;
  } catch (error) {
    report.checks.push({ name, ok: false, error: error.message });
    save();
    throw error;
  }
}

async function poll(action, label) {
  const end = Date.now() + 25000;
  while (Date.now() < end) {
    const result = await action();
    if (result) return result;
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
  throw Error('Timeout: ' + label);
}

async function capture(name) {
  await page.screenshot({ path: path.join(lab, name), fullPage: true, animations: 'disabled' });
  report.screenshots.push(name);
}

async function space() {
  await page.locator('.sidebar [data-view="projects"]').click();
  await page.getByTestId('project-space-view').waitFor({ state: 'visible' });
  const back = page.getByTestId('project-back');
  if (await back.isVisible()) await back.click();
  await page.getByTestId('project-refresh').click();
  await poll(async () => !(await page.getByTestId('project-refresh').isDisabled()), 'list refresh');
}

async function detail(sid) {
  await page.getByTestId('project-detail-' + sid).click();
  await page.getByTestId('project-detail').waitFor({ state: 'visible' });
}

function assertSameSource(sourceId, snapshot, label) {
  assert.equal(snapshot.story_draft?.content.title, '复制验收故事', label + ' story');
  assert.equal(snapshot.speech_draft?.title, '复制验收口播', label + ' speech');
  assert.equal(snapshot.subtitle_draft?.revision, config.subtitleRevision, label + ' subtitle');
  assert.equal(snapshot.plan?.revision, config.planRevision, label + ' plan');
  assert.equal(sourceId, config.sourceSessionId);
}

async function run() {
  try {
    browser = await chromium.launch({ executablePath: config.chrome, headless: true });
    const ctx = await browser.newContext({ viewport: { width: 1340, height: 954 }, serviceWorkers: 'block' });
    await ctx.route('**/*', (route) => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol)
          && !['127.0.0.1', 'localhost'].includes(url.hostname)) {
        report.externalRequests.push(url.origin + url.pathname);
        return route.abort();
      }
      return route.continue();
    });
    page = await ctx.newPage();
    page.setDefaultTimeout(20000);
    page.on('pageerror', (error) => report.pageErrors.push(error.message));
    page.on('response', (response) => {
      if (response.status() >= 400) {
        report.failedResponses.push({ status: response.status(), url: response.url() });
      }
    });
    const sourceId = config.sourceSessionId;
    const sourceBefore = await api('/projects/' + sourceId);

    await page.goto(config.base, { waitUntil: 'domcontentloaded' });
    await page.getByTestId('creation-workbench').waitFor();
    await check('作品空间打开源作品', async () => {
      await space();
      await page.getByTestId('project-' + sourceId).waitFor();
      await detail(sourceId);
      assert.equal(await page.getByTestId('project-title').inputValue(), config.sourceTitle);
      assert.match(await page.getByTestId('project-story').innerText(), /复制验收故事/);
      assert.match(await page.getByTestId('project-speech').innerText(), /复制验收口播/);
      assert.equal(await page.getByTestId('project-detail-copy').isDisabled(), false);
      await capture('copy-source-detail.png');
      return { sourceId, title: config.sourceTitle };
    });

    let copyId = '';
    await check('点击复制切换副本并给出提示', async () => {
      const wait = page.waitForResponse(
        (response) => response.request().method() === 'POST' && response.url().endsWith('/copy'),
      );
      await page.getByTestId('project-detail-copy').click();
      const response = await wait;
      assert.equal(response.status(), 200);
      const copied = await response.json();
      copyId = copied.session_id;
      assert.notEqual(copyId, sourceId);
      await page.getByTestId('project-copy-notice').waitFor();
      assert.match(await page.getByTestId('project-copy-notice').innerText(), /已复制/);
      assert.equal(await page.getByTestId('project-title').inputValue(), config.sourceTitle + ' 副本');
      assert.match(await page.getByTestId('project-story').innerText(), /复制验收故事/);
      assert.match(await page.getByTestId('project-speech').innerText(), /复制验收口播/);
      assert.match(await page.getByTestId('project-subtitle').innerText(), /字幕 v1/);
      assert.match(await page.getByTestId('project-plan').innerText(), /剪辑方案 v1/);
      await capture('copy-result-detail.png');
      return { copyId, title: copied.title };
    });

    await check('副本与源数据隔离', async () => {
      const sourceAfter = await api('/projects/' + sourceId);
      const copied = await api('/projects/' + copyId);
      assertSameSource(sourceId, sourceAfter.snapshot, 'source');
      assertSameSource(sourceId, sourceBefore.snapshot, 'source-before');
      assert.equal(copied.session_id, copyId);
      assert.notEqual(copied.snapshot.plan.plan_id, sourceAfter.snapshot.plan.plan_id);
      assert.notEqual(
        copied.snapshot.subtitle_draft.document_id,
        sourceAfter.snapshot.subtitle_draft.document_id,
      );
      assert.notEqual(
        copied.snapshot.story_draft.story_id,
        sourceAfter.snapshot.story_draft.story_id,
      );
      assert.deepEqual(
        copied.snapshot.manifest.assets.map((item) => item.asset_id),
        sourceAfter.snapshot.manifest.assets.map((item) => item.asset_id),
      );
      assert.equal(copied.snapshot.manifest.assets[0].path, config.sourcePath);
      return { copyId, planId: copied.snapshot.plan.plan_id };
    });

    await check('副本可再次复制', async () => {
      const wait = page.waitForResponse(
        (response) => response.request().method() === 'POST' && response.url().endsWith('/copy'),
      );
      await page.getByTestId('project-detail-copy').click();
      const response = await wait;
      assert.equal(response.status(), 200);
      const second = await response.json();
      assert.notEqual(second.session_id, copyId);
      assert.notEqual(second.session_id, sourceId);
      const sourceAfter = await api('/projects/' + sourceId);
      assertSameSource(sourceId, sourceAfter.snapshot, 'after-second-copy');
      return { secondId: second.session_id };
    });

    await check('归档作品禁止复制', async () => {
      await space();
      await page.getByTestId('project-show-archived').click();
      await poll(
        async () => await page.getByTestId('archived-project-' + config.archivedSessionId).count() > 0,
        'archived project row',
      );
      await page
        .locator('[data-testid="archived-project-' + config.archivedSessionId + '"] .project-title-button')
        .click();
      await page.getByTestId('project-detail').waitFor({ state: 'visible' });
      assert.equal(await page.getByTestId('project-detail-copy').isDisabled(), true);
      await capture('copy-archived-disabled.png');
      await page.getByTestId('project-back').click();
      return { archived: config.archivedSessionId };
    });

    await check('小视口可完成复制入口操作', async () => {
      await page.setViewportSize({ width: 683, height: 512 });
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await space();
      await detail(sourceId);
      const copyButton = page.getByTestId('project-detail-copy');
      assert.equal(await copyButton.isVisible(), true);
      const layout = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
      }));
      assert.ok(layout.scrollWidth <= layout.clientWidth + 1, JSON.stringify(layout));
      report.layouts.push({ viewport: '683x512', ...layout });
      await capture('copy-small-viewport.png');
      return layout;
    });

    report.ok = true;
  } finally {
    if (browser) await browser.close();
    save();
  }
}

run().catch((error) => {
  report.error = error.stack || error.message;
  save();
  console.error(error);
  process.exit(1);
});
