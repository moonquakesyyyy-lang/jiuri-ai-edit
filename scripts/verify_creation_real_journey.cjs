'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const root = path.resolve(__dirname, '..');
const lab = path.resolve(process.env.JIURI_VERIFY_LAB || '');
assert.ok(process.env.JIURI_VERIFY_LAB, '请指定隔离服务的 JIURI_VERIFY_LAB');
assert.ok(lab.startsWith(path.join(root, 'artifacts') + path.sep), '验收数据目录须位于项目artifacts内');
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
assert.match(config.base, /^http:\/\/127\.0\.0\.1:\d+$/);
const report = { ok: false, startedAt: new Date().toISOString(), base: config.base,
  modelMode: 'local-controlled', paidCalls: 0, checks: [], requests: [], errors: [], screenshots: [], media: [] };
let browser;
let page;

async function check(name, action) {
  try {
    const detail = await action();
    report.checks.push({ name, ok: true, ...(detail === undefined ? {} : { detail }) });
  } catch (error) {
    report.checks.push({ name, ok: false, error: error.message });
    throw error;
  }
}

async function poll(action, timeout = 45000) {
  const until = Date.now() + timeout;
  while (Date.now() < until) {
    const value = await action();
    if (value) return value;
    await page.waitForTimeout(150);
  }
  throw new Error('等待真实HTTP旅程状态超时');
}

async function run() {
  try {
    const chrome = ['C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe'].find(value => fs.existsSync(value));
    assert.ok(chrome, '找不到系统Chrome');
    browser = await chromium.launch({ executablePath: chrome, headless: true });
    const context = await browser.newContext({ viewport: { width: 1340, height: 954 }, serviceWorkers: 'block' });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol) && !['127.0.0.1', 'localhost'].includes(url.hostname)) {
        report.errors.push(`浏览器外网请求被拦截：${url.origin}${url.pathname}`);
        return route.abort('blockedbyclient');
      }
      return route.continue();
    });
    page = await context.newPage();
    page.setDefaultTimeout(20000);
    page.on('pageerror', error => report.errors.push(error.message));
    page.on('request', request => {
      const url = new URL(request.url());
      if (url.pathname.startsWith('/api/')) report.requests.push({ method: request.method(), pathname: url.pathname });
    });
    const api = route => page.evaluate(async endpoint => {
      const bootstrap = window.__JIURI_BOOTSTRAP__;
      const response = await fetch(`${bootstrap.apiBaseUrl}/api/v1${endpoint}`, {
        headers: { Authorization: `Bearer ${bootstrap.sessionToken}` },
      });
      if (!response.ok) throw new Error(`${endpoint}: HTTP ${response.status} ${await response.text()}`);
      return response.json();
    }, route);
    const home = async () => {
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('creation-workbench').waitFor();
      if (await page.getByTestId('creation-conversation').isVisible()) {
        await page.getByTestId('back-to-creation-start').click();
      }
      await page.getByTestId('creation-prompt').waitFor();
    };
    const agent = async () => {
      await page.locator('.sidebar [data-view="creation-home"]').click();
      await page.getByTestId('creation-workbench').waitFor();
      if (!(await page.getByTestId('creation-conversation').isVisible())) {
        await page.getByTestId('continue-session').click();
      }
      await page.getByTestId('agent-message-input').waitFor();
      assert.equal(await page.locator('.sidebar [aria-current="page"]').getAttribute('data-view'), 'creation-home');
    };
    const messagePosts = () => report.requests.filter(item => item.method === 'POST'
      && /\/agent\/sessions\/[^/]+\/messages$/.test(item.pathname));
    const capture = async filename => {
      await page.screenshot({ path: path.join(lab, filename), fullPage: true });
      report.screenshots.push(filename);
    };
    let sid;
    let prefix;
    let revision;
    await check('当前dist首页启动与空选择只读恢复', async () => {
      await page.goto(config.base, { waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      assert.equal((await api('/agent/selection/agent')).session_id, '');
      assert.equal(await page.getByTestId('agent-message-input').isVisible(), false);
      assert.equal(await page.getByTestId('creation-prompt').isVisible(), true);
      assert.equal(report.requests.filter(item => item.method === 'POST' && item.pathname.endsWith('/agent/sessions')).length, 0);
      assert.equal(messagePosts().length, 0);
    });
    await check('首页填写素材目录与画幅时长偏好', async () => {
      await page.getByTestId('creation-material-root').fill(config.materials);
      await page.getByTestId('creation-aspect-ratio').selectOption('16:9');
      await page.getByTestId('creation-target-duration').fill('2');
      await page.getByTestId('creation-research').uncheck();
      assert.equal((await api('/agent/selection/agent')).session_id, '');
      assert.equal(report.requests.filter(item => item.method === 'POST' && item.pathname.endsWith('/agent/sessions')).length, 0);
      assert.equal(messagePosts().length, 0);
    });
    await check('首页单次发送自动读取素材并生成真实方案', async () => {
      const before = messagePosts().length;
      const prompt = '选清晰的素材，避开黑场，生成2秒方案';
      const submittedPrompt = `${prompt}\n\n创作偏好：\n画幅：16:9\n目标时长：2 秒`;
      await page.getByTestId('creation-prompt').fill(prompt);
      const sent = page.waitForResponse(response => response.request().method() === 'POST'
        && /\/agent\/sessions\/[^/]+\/messages$/.test(new URL(response.url()).pathname));
      await page.getByTestId('start-creation').click();
      const response = await sent;
      assert.equal(response.status(), 200);
      assert.equal(response.request().postDataJSON().text, submittedPrompt);
      sid = await poll(async () => (await api('/agent/selection/agent')).session_id);
      prefix = `/agent/sessions/${sid}`;
      report.sessionId = sid;
      assert.ok(new URL(response.url()).pathname.endsWith(`${prefix}/messages`));
      await page.getByTestId('agent-message-input').waitFor();
      const snapshot = await poll(async () => {
        const value = await api(prefix);
        return value.plan && value.session.state !== 'running' ? value : null;
      });
      assert.equal(messagePosts().length - before, 1, '首页单次发送须对应唯一 messages POST');
      assert.equal(messagePosts().length, 1);
      assert.equal((await api('/agent/selection/agent')).session_id, sid);
      assert.equal(await page.locator('.sidebar [aria-current="page"]').getAttribute('data-view'), 'creation-home');
      assert.equal(snapshot.plan.mode, 'shots');
      assert.equal(snapshot.plan.generated_by, 'model');
      assert.match(snapshot.plan.shots[0].asset_name, /主体画面/);
      assert.equal(snapshot.manifest.assets.length, 2);
      assert.equal(snapshot.session.material_root, config.materials);
      const inspectPosts = report.requests.filter(item => item.method === 'POST'
        && item.pathname.endsWith(`${prefix}/tools/inspect_materials`));
      assert.equal(inspectPosts.length, 1, '首次发送前应读取一次素材');
      const inspectIndex = report.requests.indexOf(inspectPosts[0]);
      const messageIndex = report.requests.findIndex(item => item.method === 'POST'
        && item.pathname.endsWith(`${prefix}/messages`));
      assert.ok(inspectIndex < messageIndex, '素材读取应先于消息发送');
      report.initial = snapshot;
      report.initialHomeMessagePosts = messagePosts().length - before;
    });
    await check('镜头导航定位并通过方案编辑提交修改', async () => {
      await page.getByTestId('context-shot-0').click();
      const row = page.getByTestId('agent-shot-0');
      await row.locator('input').nth(0).fill('0.5');
      await row.locator('input').nth(1).fill('2.5');
      await row.getByRole('button', { name: '应用', exact: true }).click();
      const snapshot = await poll(async () => {
        const value = await api(prefix);
        return value.plan.shots[0].source_start_seconds === 0.5
          && value.plan.shots[0].source_end_seconds === 2.5 ? value : null;
      });
      revision = snapshot.plan.revision;
      report.modified = snapshot;
      await capture('creation-real-plan-edited.png');
    });
    await check('真实FFmpeg预览任务完成', async () => {
      await page.getByRole('button', { name: '渲染前 10 秒预览', exact: true }).click();
      await poll(async () => (await api(`${prefix}/events`)).events.some(event => event.type === 'execution_result'
        && event.payload.kind === 'preview' && event.payload.state === 'succeeded'));
      await page.getByTestId('execution-result').first().waitFor({ timeout: 45000 });
    });
    await check('执行摘要确认后真实FFmpeg成片任务完成', async () => {
      await page.getByRole('button', { name: '开始制作（需确认）', exact: true }).click();
      const confirmation = page.getByTestId('execution-confirmation').last();
      await confirmation.waitFor();
      report.beforeConfirmTasks = (await api('/tasks')).tasks.length;
      assert.equal(report.beforeConfirmTasks, 1);
      await confirmation.getByTestId('confirm-execution').click();
      report.events = (await poll(async () => {
        const value = await api(`${prefix}/events`);
        return value.events.some(event => event.type === 'execution_result' && event.payload.kind === 'render'
          && event.payload.state === 'succeeded') ? value : null;
      })).events;
      const taskIds = new Set(report.events.filter(event => event.type === 'execution_result').map(event => event.payload.task_id));
      report.tasks = (await api('/tasks')).tasks.filter(task => taskIds.has(task.task_id));
      assert.equal(report.tasks.length, 2);
      for (const task of report.tasks) assert.equal(task.state, 'succeeded');
      await poll(async () => await page.getByTestId('execution-result').count() === 2);
      await page.getByTestId('execution-result').last().getByTestId('result-preview').click();
      await page.waitForFunction(() => [...document.querySelectorAll('video')].some(video => video.readyState >= 2 && video.videoWidth > 0));
      await capture('creation-real-render-playback.png');
      await page.keyboard.press('Escape');
    });
    await check('预览与成片文件独立FFmpeg解码', async () => {
      for (const task of report.tasks) {
        for (const output of task.result.output_files) {
          const resolved = path.resolve(output);
          assert.ok(resolved.startsWith(lab + path.sep), '输出文件必须位于隔离数据目录');
          assert.ok(fs.existsSync(resolved));
          const decoded = spawnSync('ffmpeg', ['-hide_banner', '-v', 'error', '-i', resolved, '-f', 'null', '-'],
            { encoding: 'utf8', timeout: 30000, windowsHide: true });
          assert.equal(decoded.status, 0, decoded.stderr);
          report.media.push({ taskId: task.task_id, path: resolved, bytes: fs.statSync(resolved).size, decoded: true });
        }
      }
      assert.equal(report.media.length, 2);
    });
    await check('刷新同页恢复方案任务与首页摘要', async () => {
      const postsBefore = messagePosts().length;
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('creation-workbench').waitFor();
      await agent();
      await poll(async () => await page.getByTestId('execution-result').count() === 2);
      report.recovered = await api(prefix);
      assert.equal(report.recovered.plan.revision, revision);
      assert.equal(report.recovered.plan.shots[0].source_start_seconds, 0.5);
      assert.equal(report.recovered.plan.shots[0].source_end_seconds, 2.5);
      await home();
      await page.getByTestId('current-session-id').filter({ hasText: sid }).waitFor();
      assert.match(await page.getByTestId('plan-summary').innerText(), new RegExp(`v${revision}`));
      assert.match(await page.getByTestId('asset-summary').innerText(), /主体画面/);
      await capture('creation-real-home-recovered.png');
      await agent();
      await poll(async () => await page.getByTestId('execution-result').count() === 2);
      await page.getByTestId('execution-result').last().getByTestId('result-preview').click();
      await page.waitForFunction(() => [...document.querySelectorAll('video')].some(video => video.readyState >= 2 && video.videoWidth > 0));
      await capture('creation-real-recovered-playback.png');
      await page.keyboard.press('Escape');
      assert.equal(messagePosts().length, postsBefore);
    });
    await check('原有混剪及参考片复刻导航', async () => {
      await home();
      await page.getByTestId('workflow-mix').click();
      await page.getByRole('heading', { name: '批量混剪', exact: true }).waitFor();
      await home();
      await page.getByTestId('workflow-replicate').click();
      await page.getByRole('heading', { name: '爆款复刻', exact: true }).waitFor();
      await home();
      await agent();
      assert.equal((await api('/agent/selection/agent')).session_id, sid);
      assert.equal((await api(prefix)).plan.revision, revision);
      await poll(async () => await page.getByTestId('execution-result').count() === 2);
      assert.equal(messagePosts().length, 1);
      assert.deepEqual(report.errors, []);
    });
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    process.exitCode = 1;
    if (page) await page.screenshot({ path: path.join(lab, 'creation-real-failure.png'), fullPage: true }).catch(() => {});
  } finally {
    if (browser) await browser.close().catch(() => {});
    report.finishedAt = new Date().toISOString();
    const filename = path.join(lab, 'creation-real-journey-report.json');
    fs.writeFileSync(filename, JSON.stringify(report, null, 2) + '\n');
    console.log(JSON.stringify({ ok: report.ok, checks: report.checks.length, report: filename, media: report.media }));
    if (report.error) console.error(report.error);
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
