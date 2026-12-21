'use strict';
/**
 * 包内验收：作品复制、移动、永久删除。
 *
 * 只启动已打包的 Electron 应用，不使用模型或供应商。
 * 用法：
 *   JIURI_APP_EXE=... JIURI_PACKAGE_LAB=... node scripts/verify_project_space_package.cjs
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { _electron } = require('../desktop/electron/node_modules/playwright');

for (const key of ['JIURI_APP_EXE', 'JIURI_PACKAGE_LAB']) {
  assert.ok(process.env[key], `Missing ${key}`);
}
const executablePath = path.resolve(process.env.JIURI_APP_EXE);
const lab = path.resolve(process.env.JIURI_PACKAGE_LAB);
const appData = path.resolve(process.env.JIURI_PACKAGE_DATA_DIR || path.join(lab, 'data'));
const materials = path.join(lab, 'materials');
const outputs = path.join(lab, 'outputs');
assert.ok(fs.existsSync(executablePath), 'packaged executable missing');
assert.ok(!fs.existsSync(lab), 'JIURI_PACKAGE_LAB must be a new directory');
fs.mkdirSync(materials, { recursive: true });
fs.mkdirSync(outputs, { recursive: true });

const sha = (file) => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex').toUpperCase();
const report = {
  ok: false, startedAt: new Date().toISOString(), executablePath,
  executableSha256: sha(executablePath), scriptSha256: sha(__filename),
  lab, checks: [], screenshots: [], pageErrors: [], failedResponses: [],
  externalRequests: [], paidCalls: 0,
};
let app;
let page;
let api;

function save() {
  fs.writeFileSync(path.join(lab, 'package-project-space-report.json'), JSON.stringify(report, null, 2));
}

async function poll(action, label, timeout = 120000) {
  const until = Date.now() + timeout;
  while (Date.now() < until) {
    const value = await action();
    if (value) return value;
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  throw new Error('Timeout: ' + label);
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

async function capture(name) {
  try {
    await page.screenshot({
      path: path.join(lab, name), fullPage: false, animations: 'disabled', timeout: 20000,
    });
    report.screenshots.push(name);
  } catch (error) {
    report.screenshotErrors = [...(report.screenshotErrors || []), { name, error: error.message }];
  }
}

async function space() {
  await page.locator('.sidebar [data-view="projects"]').click();
  await page.getByTestId('project-space-view').waitFor({ state: 'visible' });
  const back = page.getByTestId('project-back');
  if (await back.isVisible()) await back.click();
  const search = page.getByTestId('project-search');
  if ((await search.isVisible()) && (await search.inputValue()) !== '') await search.fill('');
  await page.getByTestId('project-refresh').click();
  await poll(async () => !(await page.getByTestId('project-refresh').isDisabled()), 'list refresh');
}

async function detail(sid) {
  const row = page.locator(`[data-testid="project-detail-${sid}"]`);
  await row.waitFor({ state: 'visible', timeout: 30000 });
  await row.click();
  await page.getByTestId('project-detail').waitFor({ state: 'visible' });
}

(async () => {
  try {
    const env = {
      ...process.env,
      JIURI_UPDATE_DISABLE: '1',
      JIURI_SHELL_HEADLESS: '1',
      ELECTRON_DISABLE_CRASH_REPORTER: '1',
    };
    delete env.ELECTRON_RUN_AS_NODE;
    delete env.JIURI_NO_LEGACY;
    app = await _electron.launch({
      executablePath,
      args: ['--data-dir=' + appData],
      cwd: path.dirname(executablePath),
      env,
      timeout: 180000,
    });
    page = await app.firstWindow({ timeout: 180000 });
    page.setDefaultTimeout(60000);
    page.on('pageerror', (error) => report.pageErrors.push(error.message));
    page.on('response', (response) => {
      if (response.status() >= 400) {
        report.failedResponses.push({ status: response.status(), url: response.url() });
      }
    });
    await page.route('**/*', (route) => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol)
          && !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) {
        report.externalRequests.push({ origin: url.origin, path: url.pathname });
        return route.abort();
      }
      return route.continue();
    });
    await page.waitForFunction(() => window.__JIURI_BOOTSTRAP__?.sessionToken);
    api = (endpoint, body, method = body === undefined ? 'GET' : 'POST') => page.evaluate(
      async ({ endpoint, body, method }) => {
        const boot = window.__JIURI_BOOTSTRAP__;
        const response = await fetch(`${boot.apiBaseUrl}/api/v1${endpoint}`, {
          method,
          headers: { Authorization: `Bearer ${boot.sessionToken}`, 'Content-Type': 'application/json' },
          body: body === undefined ? undefined : JSON.stringify(body),
        });
        const value = await response.json();
        return { status: response.status, ok: response.ok, value };
      },
      { endpoint, body, method },
    );
    const rawApi = async (endpoint, body, method) => {
      const result = await api(endpoint, body, method);
      assert.ok(result.ok, `${endpoint} HTTP ${result.status}: ${JSON.stringify(result.value)}`);
      return result.value;
    };

    const health = await rawApi('/health');
    report.version = { appVersion: health.version, schema: health.schema ?? health.contract };
    report.bootstrap = await page.evaluate(() => ({
      ...window.__JIURI_BOOTSTRAP__, sessionToken: '<redacted>',
    }));

    let sourceId = '';
    let copyId = '';
    let secondCopyId = '';
    let archivedId = '';

    await check('包内后端版本与数据库就绪', async () => {
      const sessions = await rawApi('/agent/sessions?limit=200');
      assert.ok(Array.isArray(sessions.sessions));
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('creation-workbench').waitFor();
      return { health, sessions: sessions.sessions.length };
    });

    await check('创建带故事与口播的作品', async () => {
      const created = await rawApi('/agent/sessions', {
        workspace: 'agent', material_root: materials, output_dir: outputs,
      });
      sourceId = created.session.session_id;
      const story = await rawApi(`/agent/sessions/${sourceId}/tools/prepare_story_draft`, {
        args: {
          content: {
            schema_version: 1, title: '包内复制故事', synopsis: '包内验收用。',
            episodes: [], characters: [], scenes: [], shots: [],
          },
          base_revision: 0,
          client_request_id: 'pkg-story-' + crypto.randomUUID(),
        },
      });
      assert.equal(story.ok, true, JSON.stringify(story));
      const speech = await rawApi(`/agent/sessions/${sourceId}/tools/prepare_speech_draft`, {
        args: {
          content: {
            schema_version: 1, title: '包内口播', script: '包内验收口播。',
            segments: [{ segment_id: 'seg-pkg', order: 0, text: '包内验收口播。' }],
          },
          base_revision: 0,
          client_request_id: 'pkg-speech-' + crypto.randomUUID(),
        },
      });
      assert.equal(speech.ok, true, JSON.stringify(speech));
      const titled = await rawApi(`/projects/${sourceId}/title`, {
        title: '包内复制作品', revision: 1,
      }, 'PUT');
      assert.equal(titled.title, '包内复制作品');
      const archived = await rawApi('/agent/sessions', { workspace: 'agent' });
      archivedId = archived.session.session_id;
      await rawApi(`/projects/${archivedId}/title`, { title: '包内归档作品', revision: 1 }, 'PUT');
      await rawApi(`/projects/${archivedId}/archive`, { archived: true, revision: 2 }, 'PUT');
      return { sourceId, archivedId };
    });

    await check('作品空间复制作品', async () => {
      await space();
      await detail(sourceId);
      assert.equal(await page.getByTestId('project-title').inputValue(), '包内复制作品');
      assert.match(await page.getByTestId('project-story').innerText(), /包内复制故事/);
      const wait = page.waitForResponse(
        (response) => response.request().method() === 'POST' && response.url().endsWith('/copy'),
      );
      await page.getByTestId('project-detail-copy').click();
      const copyResponse = await wait;
      assert.equal(copyResponse.status(), 200);
      const copyBody = await copyResponse.json();
      report.copyResponse = copyBody;
      copyId = copyBody.session_id || '';
      await page.getByTestId('project-copy-notice').waitFor();
      await poll(async () => page.getByTestId('project-copy-notice').innerText()
        .then((text) => text.includes('已复制')), 'copy notice');
      const detailValue = await rawApi(`/projects/${sourceId}`);
      assert.notEqual(copyId, sourceId);
      const copied = await rawApi(`/projects/${copyId}`);
      assert.equal(copied.snapshot.story_draft.content.title, '包内复制故事');
      assert.equal(copied.snapshot.speech_draft.title, '包内口播');
      assert.notEqual(
        copied.snapshot.story_draft.story_id,
        detailValue.snapshot.story_draft.story_id,
      );
      assert.notEqual(
        copied.snapshot.speech_draft.speech_id,
        detailValue.snapshot.speech_draft.speech_id,
      );
      await capture('package-copy-result.png');
      return { copyId };
    });

    await check('副本再次复制并保持源不变', async () => {
      const before = await rawApi(`/projects/${sourceId}`);
      const wait = page.waitForResponse(
        (response) => response.request().method() === 'POST' && response.url().endsWith('/copy'),
      );
      await page.getByTestId('project-detail-copy').click();
      const secondResponse = await wait;
      assert.equal(secondResponse.status(), 200);
      secondCopyId = (await secondResponse.json()).session_id;
      assert.notEqual(secondCopyId, copyId);
      const after = await rawApi(`/projects/${sourceId}`);
      assert.equal(after.snapshot.story_draft.content.title, before.snapshot.story_draft.content.title);
      assert.equal(after.snapshot.speech_draft.title, before.snapshot.speech_draft.title);
      return { secondCopyId };
    });

    await check('包内移动作品到批量混剪', async () => {
      const before = await rawApi(`/projects/${secondCopyId}`);
      await space();
      report.moveDebug = {
        secondCopyId,
        listing: (await rawApi('/projects')).projects.map((item) => ({
          session_id: item.session_id, title: item.title,
        })),
        domIds: await page.locator('[data-testid^="project-"]').evaluateAll(
          (nodes) => nodes.map((node) => node.getAttribute('data-testid')),
        ),
      };
      await detail(secondCopyId);
      await page.getByTestId('project-move-target').selectOption('mix');
      const wait = page.waitForResponse(
        (response) => response.request().method() === 'PUT' && response.url().endsWith('/move'),
      );
      await page.getByTestId('project-detail-move').click();
      assert.equal((await wait).status(), 200);
      const after = await poll(async () => {
        const value = await rawApi(`/projects/${secondCopyId}`);
        return value.workspace === 'mix' ? value : null;
      }, 'moved');
      assert.equal(after.index_revision, before.index_revision + 1);
      assert.equal(after.snapshot.story_draft.content.title, '包内复制故事');
      await capture('package-move-result.png');
      return { workspace: after.workspace, revision: after.index_revision };
    });

    await check('包内永久删除副本', async () => {
      await space();
      await detail(copyId);
      await page.getByTestId('project-detail-delete').click();
      await page.getByTestId('project-delete-warning').waitFor();
      const wait = page.waitForResponse(
        (response) => response.request().method() === 'DELETE',
      );
      await page.getByTestId('project-detail-delete').click();
      assert.equal((await wait).status(), 200);
      const missing = await poll(async () => {
        const result = await api(`/projects/${copyId}`);
        return result.status === 404 ? result : null;
      }, 'deleted');
      assert.equal(missing.status, 404);
      const keeper = await rawApi(`/projects/${sourceId}`);
      assert.equal(keeper.snapshot.story_draft.content.title, '包内复制故事');
      await capture('package-delete-result.png');
      return { deleted: copyId, sourceKept: sourceId };
    });

    await check('归档作品禁止复制', async () => {
      await space();
      await page.getByTestId('project-show-archived').click();
      const archivedRow = page.locator(
        `[data-testid="archived-project-${archivedId}"] .project-title-button`,
      );
      await archivedRow.waitFor({ state: 'visible', timeout: 30000 });
      await archivedRow.click();
      await page.getByTestId('project-detail').waitFor({ state: 'visible' });
      assert.equal(await page.getByTestId('project-detail-copy').isDisabled(), true);
      await capture('package-archived-disabled.png');
      return { archivedId };
    });

    await check('包内页面无错误与外部请求', async () => {
      assert.deepEqual(report.pageErrors, []);
      const unexpected = report.failedResponses.filter(
        (item) => !(item.status === 404 && item.url.includes(`/projects/${copyId}`)),
      );
      assert.deepEqual(unexpected, []);
      assert.deepEqual(report.externalRequests, []);
      return {
        pageErrors: 0, failedResponses: unexpected.length, externalRequests: 0,
        expectedDeleteProbe404: report.failedResponses.length - unexpected.length,
      };
    });

    report.ok = true;
  } catch (error) {
    report.error = error.stack || error.message;
    if (page) {
      report.body = await page.locator('body').innerText().catch(() => '');
      await capture('package-failure.png').catch(() => {});
    }
    process.exitCode = 1;
  } finally {
    if (app) await app.close().catch(() => {});
    save();
  }
})();
