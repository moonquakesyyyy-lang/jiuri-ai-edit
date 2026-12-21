'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const root = path.resolve(__dirname, '..');
const labArgument = process.argv.indexOf('--lab');
const lab = path.resolve(labArgument >= 0 ? process.argv[labArgument + 1]
  : process.env.JIURI_VERIFY_LAB || path.join(root, 'artifacts/creation-p2-20261115/source-http'));
const relative = path.relative(path.join(root, 'artifacts'), lab);
assert.ok(relative && !relative.startsWith('..') && !path.isAbsolute(relative), 'Lab must be under artifacts');
const server = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
assert.equal(server.state, 'running');
const base = server.base || server.baseUrl;
assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.ok(server.token && (server.sid || server.sessionId));
const runId = crypto.randomUUID();
const output = path.join(lab, `knowledge-ui-${new Date().toISOString().replace(/[:.]/g, '-')}`);
fs.mkdirSync(output);
const report = {
  ok: false, status: 'running', base, lab, startedAt: new Date().toISOString(),
  scriptSha256: crypto.createHash('sha256').update(fs.readFileSync(__filename)).digest('hex'),
  checks: [], screenshots: [], pageErrors: [], blockedRequests: [], paidCalls: 0,
  evidence: 'controlled local HTML source snapshots through real browser and HTTP API',
  publicRead: 'not attempted by UI script',
  forgedQuoteMethod: 'one outgoing PUT body altered; real server validates and returns 422; UI draft stays original',
};
let browser;
let context;
let page;
let sid;

function persist() {
  fs.writeFileSync(path.join(output, 'report.json'), JSON.stringify(report, null, 2));
}

async function api(endpoint, method = 'GET', body) {
  const response = await context.request.fetch(`${base}/api/v1${endpoint}`, {
    method, headers: { Authorization: `Bearer ${server.token}` },
    ...(body === undefined ? {} : { data: body }), timeout: 30000,
  });
  const payload = await response.json();
  assert.equal(response.status(), 200, `${method} ${endpoint}: ${JSON.stringify(payload)}`);
  return payload;
}

function panel() {
  return page.locator('[data-testid="project-knowledge-panel"]:visible').first();
}

async function showPanel() {
  await panel().waitFor();
  if (!(await panel().getAttribute('open')) && await panel().getAttribute('open') !== '') {
    await panel().locator('summary').click();
  }
  await panel().getByTestId('knowledge-notes').waitFor({ state: 'visible' });
}

async function openProject(identifier) {
  await page.locator('.sidebar [data-view="projects"]').click();
  const button = page.getByTestId(`project-continue-${identifier}`);
  await button.waitFor();
  await button.scrollIntoViewIfNeeded();
  await button.click();
  await page.locator('.chat-head').filter({ hasText: identifier }).waitFor();
  await showPanel();
}

async function waitFor(condition, label) {
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    if (await condition()) return;
    await page.waitForTimeout(100);
  }
  throw new Error(`Timed out: ${label}`);
}

async function snapshot(name) {
  const filename = `${name}.png`;
  await page.screenshot({ path: path.join(output, filename), fullPage: true });
  report.screenshots.push(filename);
}

async function check(name, action) {
  try {
    const detail = await action();
    await snapshot(name);
    report.checks.push({ name, ok: true, detail });
    persist();
    console.log(JSON.stringify({ check: name, ok: true }));
  } catch (error) {
    report.checks.push({ name, ok: false, error: error.message });
    throw error;
  }
}

function savedResponse() {
  return page.waitForResponse(response => response.url() === `${base}/api/v1/agent/sessions/${sid}/knowledge`
    && response.request().method() === 'PUT');
}

async function main() {
  try {
    const executable = [process.env.JIURI_CHROME_EXE,
      'C:/Program Files/Google/Chrome/Application/chrome.exe',
      'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe']
      .find(candidate => candidate && fs.existsSync(candidate));
    assert.ok(executable, 'Chrome executable required');
    browser = await chromium.launch({ executablePath: executable, headless: true });
    context = await browser.newContext({ viewport: { width: 1440, height: 1100 }, serviceWorkers: 'block' });
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (['http:', 'https:'].includes(url.protocol) && url.origin !== base) {
        report.blockedRequests.push({ origin: url.origin, pathname: url.pathname });
        return route.abort('blockedbyclient');
      }
      return route.continue();
    });
    page = await context.newPage();
    page.setDefaultTimeout(20000);
    page.on('pageerror', error => report.pageErrors.push(error.message));
    const sourceSid = server.sid || server.sessionId;
    const original = await api(`/projects/${sourceSid}`);
    const copied = await api(`/projects/${sourceSid}/copy`, 'POST', {
      base_revision: original.index_revision, source_version: original.source_version,
      client_request_id: `ui-copy-${runId}`, title: `知识UI验收 ${runId.slice(0, 8)}`,
    });
    sid = copied.session_id;
    report.sessionId = sid;
    const other = await api('/agent/sessions', 'POST', { workspace: 'agent', output_dir: path.join(lab, 'outputs') });
    const otherSid = other.session.session_id;
    report.otherSessionId = otherSid;
    const initial = await api(`/agent/sessions/${sid}/knowledge`);
    const source = initial.sources.find(item => item.revision === 1);
    assert.ok(source, 'Copied fixture source revision 1 required');
    const full = await api(`/agent/sessions/${sid}/knowledge/sources/${source.source_id}`);
    const quote = '亲子共读建议每天安排十分钟';
    assert.ok(full.text.includes(quote));
    const claim = `UI确认事实-${runId.slice(0, 8)}`;
    await page.goto(base, { waitUntil: 'domcontentloaded' });
    await page.getByTestId('creation-workbench').waitFor();
    await openProject(sid);

    await check('sources_and_full_text', async () => {
      const item = panel().getByTestId(`knowledge-source-${source.source_id}`);
      await item.waitFor();
      await item.getByTestId('knowledge-view-source').click();
      await panel().getByTestId('knowledge-source-text').waitFor();
      assert.equal(await panel().getByTestId('knowledge-source-text').innerText(), full.text);
      assert.equal(await panel().getByTestId('knowledge-view-source').count(), initial.sources.length);
      return { sources: initial.sources.length, sourceId: source.source_id };
    });

    await check('claim_save_and_reload', async () => {
      await panel().getByTestId('knowledge-quote').fill(quote);
      await panel().getByTestId('knowledge-claim').fill(claim);
      await panel().getByTestId('knowledge-add-entry').click();
      const responsePromise = savedResponse();
      await panel().getByTestId('knowledge-save').click();
      assert.equal((await responsePromise).status(), 200);
      await waitFor(async () => (await panel().getByTestId('knowledge-status').innerText()).includes('已保存'), 'saved');
      await page.reload({ waitUntil: 'domcontentloaded' });
      await openProject(sid);
      await panel().getByTestId('knowledge-entries').getByText(claim, { exact: true }).waitFor();
      const stored = await api(`/agent/sessions/${sid}/knowledge`);
      assert.ok(stored.document.content.entries.some(entry => entry.claim === claim && entry.quote === quote));
      return { revision: stored.document.revision };
    });

    const rejectedDraft = `422后保留草稿-${runId}`;
    await check('real_422_preserves_draft', async () => {
      await panel().getByTestId('knowledge-notes').fill(rejectedDraft);
      const url = `${base}/api/v1/agent/sessions/${sid}/knowledge`;
      let intercepted = false;
      const alter = async route => {
        if (route.request().method() !== 'PUT') return route.fallback();
        intercepted = true;
        const body = route.request().postDataJSON();
        body.content.entries[0].quote = '受控伪造引文，不存在于来源正文';
        return route.continue({ postData: JSON.stringify(body) });
      };
      await page.route(url, alter);
      try {
        const responsePromise = savedResponse();
        await panel().getByTestId('knowledge-save').click();
        const response = await responsePromise;
        assert.equal(response.status(), 422);
        const result = await response.json();
        assert.equal(result.detail.code, 'E_KNOWLEDGE_QUOTE');
      } finally {
        await page.unroute(url, alter);
      }
      assert.ok(intercepted);
      await panel().getByTestId('knowledge-save-error').waitFor();
      assert.equal(await panel().getByTestId('knowledge-notes').inputValue(), rejectedDraft);
      await panel().getByTestId('knowledge-entries').getByText(claim, { exact: true }).waitFor();
      assert.notEqual((await api(`/agent/sessions/${sid}/knowledge`)).document.content.notes, rejectedDraft);
    });

    const localDraft = `CAS本地草稿-${runId}`;
    const remoteNotes = `另一窗口已保存-${runId}`;
    await check('cas_conflict_refresh_and_restore', async () => {
      await panel().getByTestId('knowledge-notes').fill(localDraft);
      const latest = (await api(`/agent/sessions/${sid}/knowledge`)).document;
      await api(`/agent/sessions/${sid}/knowledge`, 'PUT', {
        content: { ...latest.content, notes: remoteNotes }, base_revision: latest.revision,
        client_request_id: `remote-${runId}`,
      });
      const responsePromise = savedResponse();
      await panel().getByTestId('knowledge-save').click();
      const response = await responsePromise;
      assert.equal(response.status(), 409);
      assert.equal((await response.json()).detail.code, 'E_KNOWLEDGE_REVISION_CONFLICT');
      await panel().getByTestId('knowledge-conflict').waitFor();
      assert.equal(await panel().getByTestId('knowledge-notes').inputValue(), localDraft);
      await panel().getByTestId('knowledge-load-latest').click();
      await waitFor(async () => await panel().getByTestId('knowledge-notes').inputValue() === remoteNotes, 'load latest');
      await panel().getByTestId('knowledge-restore-copy').click();
      assert.equal(await panel().getByTestId('knowledge-notes').inputValue(), localDraft);
    });

    await check('session_isolation', async () => {
      await openProject(otherSid);
      await waitFor(async () => await panel().getByTestId('knowledge-view-source').count() === 0, 'empty sources');
      assert.equal(await panel().getByTestId('knowledge-notes').inputValue(), '');
      assert.equal(await panel().getByTestId('knowledge-entries').count(), 0);
      const otherData = await api(`/agent/sessions/${otherSid}/knowledge`);
      assert.equal(otherData.document.revision, 0);
      assert.deepEqual(otherData.sources, []);
      await openProject(sid);
      await panel().getByTestId('knowledge-entries').getByText(claim, { exact: true }).waitFor();
      assert.equal(await panel().getByTestId('knowledge-view-source').count(), initial.sources.length);
      return { otherSessionId: otherSid };
    });
    assert.deepEqual(report.pageErrors, []);
    assert.deepEqual(report.blockedRequests, []);
    report.ok = true;
    report.status = 'passed';
  } catch (error) {
    report.status = 'failed';
    report.error = error.stack || error.message;
    if (page) await snapshot('failure').catch(() => {});
  } finally {
    if (browser) await browser.close();
    report.finishedAt = new Date().toISOString();
    persist();
  }
  console.log(JSON.stringify({ ok: report.ok, checks: report.checks.length, report: path.join(output, 'report.json'), error: report.error }));
  process.exitCode = report.ok ? 0 : 1;
}

main();
