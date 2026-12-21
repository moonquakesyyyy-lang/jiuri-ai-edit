'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { chromium } = require('../desktop/electron/node_modules/playwright');

assert.ok(process.env.JIURI_MOVE_LAB);
const lab = path.resolve(process.env.JIURI_MOVE_LAB);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const scriptSha256 = crypto.createHash('sha256').update(fs.readFileSync(__filename)).digest('hex');
const report = {
  ok: false, scriptSha256, startedAt: new Date().toISOString(), lab,
  checks: [], screenshots: [], layouts: [], pageErrors: [], failedResponses: [], externalRequests: [],
};
let browser;
let page;

function save() {
  fs.writeFileSync(path.join(lab, 'move-ui-report.json'), JSON.stringify(report, null, 2));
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

async function raw(endpoint, options) {
  return fetch(config.base + '/api/v1' + endpoint, {
    signal: AbortSignal.timeout(30000),
    headers: { Authorization: 'Bearer ' + config.token, 'Content-Type': 'application/json' },
    ...options,
  });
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
  const search = page.getByTestId('project-search');
  if (await search.isVisible() && (await search.inputValue()) !== '') {
    await search.fill('');
  }
  await page.getByTestId('project-refresh').click();
  await poll(async () => !(await page.getByTestId('project-refresh').isDisabled()), 'list refresh');
}

async function detail(sid) {
  await page.getByTestId('project-detail-' + sid).click();
  await page.getByTestId('project-detail').waitFor({ state: 'visible' });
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

    await page.goto(config.base, { waitUntil: 'domcontentloaded' });
    await page.getByTestId('creation-workbench').waitFor();
    const beforeMove = await api('/projects/' + config.movableId);
    const keeperBefore = await api('/projects/' + config.keeperId);

    await check('移动到批量混剪并保留内容', async () => {
      await space();
      await detail(config.movableId);
      assert.equal(await page.getByTestId('project-title').inputValue(), config.movableTitle);
      assert.match(await page.getByTestId('project-story').innerText(), /移动测试故事/);
      await page.getByTestId('project-move-target').selectOption('mix');
      const wait = page.waitForResponse(
        (response) => response.request().method() === 'PUT' && response.url().endsWith('/move'),
      );
      await page.getByTestId('project-detail-move').click();
      assert.equal((await wait).status(), 200);
      await poll(async () => (await api('/projects/' + config.movableId)).workspace === 'mix', 'workspace moved');
      const after = await api('/projects/' + config.movableId);
      assert.equal(after.workspace, 'mix');
      assert.equal(after.index_revision, beforeMove.index_revision + 1);
      assert.equal(after.snapshot.story_draft.content.title, '移动测试故事');
      assert.equal(after.snapshot.subtitle_draft.cues[0].text, '移动前字幕');
      assert.deepEqual(
        after.snapshot.manifest.assets.map((item) => item.asset_id),
        beforeMove.snapshot.manifest.assets.map((item) => item.asset_id),
      );
      const selection = await api('/agent/selection/agent');
      assert.equal(selection.session_id, '');
      await capture('move-result.png');
      return { workspace: after.workspace, revision: after.index_revision };
    });

    await check('移动后作品可继续打开', async () => {
      await space();
      await page.getByTestId('project-search').fill(config.movableTitle);
      await poll(async () => await page.getByTestId('project-' + config.movableId).count() > 0, 'moved row');
      await detail(config.movableId);
      assert.match(await page.getByTestId('project-detail').innerText(), /批量混剪/);
      const selectionBefore = await api('/agent/selection/mix');
      const wait = page.waitForResponse(
        (response) => response.request().method() === 'PUT' && response.url().endsWith('/open'),
      );
      await page.getByTestId('project-detail-continue').click();
      assert.equal((await wait).status(), 200);
      await page.getByTestId('creation-conversation').waitFor({ state: 'visible' });
      const selection = await api('/agent/selection/mix');
      assert.equal(selection.session_id, config.movableId);
      assert.equal(selection.revision, selectionBefore.revision + 1);
      return { selectionRevision: selection.revision };
    });

    await check('永久删除需二次确认且清空会话数据', async () => {
      await space();
      await detail(config.deletableId);
      const deleteButton = page.getByTestId('project-detail-delete');
      await deleteButton.click();
      await page.getByTestId('project-delete-warning').waitFor();
      assert.equal((await api('/projects/' + config.deletableId)).session_id, config.deletableId);
      const wait = page.waitForResponse(
        (response) => response.request().method() === 'DELETE',
      );
      await page.getByTestId('project-detail-delete').click();
      assert.equal((await wait).status(), 200);
      await poll(async () => {
        const response = await raw('/projects/' + config.deletableId);
        return response.status === 404;
      }, 'project deleted');
      const listing = await api('/projects');
      assert.equal(listing.projects.some((item) => item.session_id === config.deletableId), false);
      const keeper = await api('/projects/' + config.keeperId);
      assert.equal(keeper.snapshot.speech_draft.title, '对照口播');
      assert.equal(keeper.snapshot.manifest.assets[0].path, config.sourcePath);
      assert.equal(keeperBefore.snapshot.manifest.assets[0].path, config.sourcePath);
      await capture('delete-result.png');
      return { deleted: config.deletableId, keeper: config.keeperId };
    });

    await check('删除请求幂等重放', async () => {
      const revision = config.deletableRevision;
      const replay = await fetch(
        config.base + '/api/v1/projects/' + config.deletableId
        + '?revision=' + revision + '&client_request_id=delete-replay-probe',
        { method: 'DELETE', headers: { Authorization: 'Bearer ' + config.token } },
      );
      assert.equal(replay.status, 410);
      const body = await replay.json();
      assert.equal(body.detail.code, 'E_PROJECT_DELETED');
      return { status: replay.status, code: body.detail.code };
    });

    await check('小视口移动与删除入口可用', async () => {
      await page.setViewportSize({ width: 683, height: 512 });
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await space();
      await detail(config.movableId);
      assert.equal(await page.getByTestId('project-detail-move').isVisible(), true);
      assert.equal(await page.getByTestId('project-detail-delete').isVisible(), true);
      const layout = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
      }));
      assert.ok(layout.scrollWidth <= layout.clientWidth + 1, JSON.stringify(layout));
      report.layouts.push({ viewport: '683x512', ...layout });
      await capture('move-small-viewport.png');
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
