'use strict';
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const { spawnSync } = require('node:child_process');
const { _electron } = require('../desktop/electron/node_modules/playwright');

const root = path.resolve(__dirname, '..');
const args = {};
for (let index = 2; index < process.argv.length; index += 2) {
  const key = process.argv[index];
  assert.ok(['--lab', '--exe', '--source-lab', '--build-id', '--python'].includes(key)
    && process.argv[index + 1],
  'Usage: node scripts/verify_output_derivation_recovery_ui.cjs --lab NEW_LAB --exe J2_EXE --source-lab SOURCE_LAB --build-id EXACT_BUILD_ID [--python PYTHON]');
  assert.ok(!Object.hasOwn(args, key.slice(2)), 'Duplicate argument: ' + key);
  args[key.slice(2)] = process.argv[index + 1];
}
assert.ok(args.lab && args.exe && args['source-lab'] && args['build-id'],
  'Specify --lab, --exe, --source-lab, and --build-id');
const source = fs.realpathSync(path.resolve(args['source-lab']));
const lab = path.resolve(args.lab);
const seedData = path.join(lab, 'data');
const data = path.join(lab, 'runtime-data');
const exe = fs.realpathSync(path.resolve(args.exe));
const expectedBuildId = args['build-id'];
assert.equal(expectedBuildId, 'r55.derivation-navigation-recovery.20261118',
  '--build-id must match the approved r55 candidate');
const inside = (parent, child) => {
  const relative = path.relative(parent, child);
  return Boolean(relative && relative !== '..' && !relative.startsWith('..' + path.sep)
    && !path.isAbsolute(relative));
};
assert.ok(fs.existsSync(lab) && fs.statSync(lab).isDirectory()
  && lab !== source && !inside(source, lab) && !inside(lab, source),
  '--lab must be an existing isolated lab separate from the source lab');
assert.ok(fs.existsSync(path.join(seedData, 'tasks.db'))
  && fs.existsSync(path.join(seedData, 'config.json'))
  && fs.existsSync(path.join(lab, 'baseline', 'before.sqlite'))
  && fs.existsSync(path.join(lab, 'baseline', 'before.json')),
  '--lab must contain prepared data and baseline snapshots');
assert.ok(!fs.existsSync(data), '--lab/runtime-data must not already exist');
fs.mkdirSync(data, { recursive: true });
const readJson = filename => JSON.parse(fs.readFileSync(filename, 'utf8').replace(/^\uFEFF/, ''));
const hash = filename => crypto.createHash('sha256').update(fs.readFileSync(filename)).digest('hex');
const safeError = error => String(error?.message || error).replace(/Bearer\s+\S+/gi, 'Bearer [redacted]')
  .replace(/https?:\/\/[^\s"'<>]+/g, value => {
    try { const url = new URL(value); return url.origin + url.pathname; } catch { return '[url]'; }
  });
const sourceReport = readJson(path.join(source, 'report.json'));
assert.equal(sourceReport.ok, true);
const sid = sourceReport.session_id;
const parentId = sourceReport.parent_task_id;
assert.ok(typeof sid === 'string' && sid && typeof parentId === 'string' && parentId);
const report = { ok: false, mode: 'installed-electron-derivation-lost-response-recovery',
  lab, seedData, runtimeData: data, source, exe, expectedBuildId, session_id: sid, parent_task_id: parentId,
  output_index: 1, supplierCalls: 0, checks: [], requests: [], blocked: [], errors: [], screenshots: [] };
let app;
let page;
let sourceHashes = [];
let mediaHashes = [];
let planRequestBytes = null;
let faultInjected = false;
let backendCommitted = false;

function python(code, values) {
  const result = spawnSync(args.python || 'python', ['-c', code, ...values],
    { encoding: 'utf8', windowsHide: true, timeout: 30000 });
  assert.equal(result.status, 0, safeError(result.stderr || result.error));
  return JSON.parse(result.stdout);
}
const ledgerCode = `import sqlite3,pathlib,sys,json,hashlib
db=sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri()+"?mode=ro",uri=True)
result={}
for table in ['tasks','agent_submission_intents','agent_session_confirmations']:
 rows=db.execute('SELECT * FROM '+table+' ORDER BY rowid').fetchall()
 result[table]={'count':len(rows),'sha256':hashlib.sha256(json.dumps(rows,ensure_ascii=True).encode()).hexdigest()}
db.close();print(json.dumps(result))`;
const ledger = () => python(ledgerCode, [path.join(data, 'tasks.db')]);
const planRevisions = () => python(`import sqlite3,pathlib,sys,json,hashlib
db=sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri()+"?mode=ro",uri=True)
rows=db.execute('SELECT plan_revision,plan FROM agent_session_plans WHERE session_id=? ORDER BY plan_revision',(sys.argv[2],)).fetchall()
rows=[[revision,hashlib.sha256(plan.encode('utf-8')).hexdigest()] for revision,plan in rows]
db.close();print(json.dumps(rows))`, [path.join(data, 'tasks.db'), sid]);
function check(name, details = {}) { report.checks.push({ name, ok: true, ...details }); }
async function capture(name) {
  await page.screenshot({ path: path.join(lab, name + '.png'), fullPage: true });
  report.screenshots.push(name + '.png');
}
async function call(method, endpoint, body) {
  return page.evaluate(async ({ method, endpoint, body }) => {
    const boot = window.__JIURI_BOOTSTRAP__;
    const response = await fetch(boot.apiBaseUrl + '/api/v1' + endpoint, { method,
      headers: { Authorization: 'Bearer ' + boot.sessionToken, 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body) });
    if (!response.ok) throw Error('HTTP ' + response.status + ' ' + endpoint);
    return response.json();
  }, { method, endpoint, body });
}

async function run() {
  try {
    sourceHashes = ['tasks.db', 'config.json', 'tasks.db-wal'].map(name => path.join(source, 'data', name))
      .filter(filename => fs.existsSync(filename)).map(filename => ({ path: filename, sha256: hash(filename) }));
    report.seedHashes = ['tasks.db', 'config.json', 'tasks.db-shm', 'tasks.db-wal']
      .map(name => path.join(seedData, name)).filter(filename => fs.existsSync(filename))
      .map(filename => ({ path: filename, sha256: hash(filename) }));
    const inputs = readJson(path.join(source, 'inputs.json'));
    assert.ok(Array.isArray(inputs) && inputs.length > 0);
    const parents = Object.entries(sourceReport.original_output_hashes || {});
    assert.equal(parents.length, 5);
    mediaHashes = [...parents.map(([filename, sha256]) => ({ path: filename, sha256, kind: 'parent' })),
      ...inputs.map(input => ({ path: input.path, sha256: input.sha256, kind: 'input' }))];
    for (const media of mediaHashes) {
      assert.ok(path.isAbsolute(media.path)); assert.equal(hash(media.path), media.sha256, media.path);
    }
    report.mediaBefore = mediaHashes;
    check('five_parent_and_input_hashes_match_source_report');
    const config = readJson(path.join(source, 'data/config.json'));
    assert.equal(config.legacyEnabled, false);
    for (const section of ['llm', 'vlm', 'tts', 'video']) {
      assert.equal(config[section]?.base_url, 'http://127.0.0.1:9');
      assert.ok(!config[section].api_key && !config[section].api_key2 && !config[section].model);
    }
    const backup = python(`import sqlite3,pathlib,sys,json
src=sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri()+"?mode=ro",uri=True)
dst=sqlite3.connect(sys.argv[2]);src.backup(dst)
integrity=dst.execute('PRAGMA integrity_check').fetchone()[0]
dst.close();src.close();print(json.dumps({'integrity':integrity}))`,
    [path.join(seedData, 'tasks.db'), path.join(data, 'tasks.db')]);
    assert.equal(backup.integrity, 'ok');
    fs.mkdirSync(data, { recursive: true });
    const isolatedConfig = readJson(path.join(source, 'data/config.json'));
    isolatedConfig.legacyEnabled = false;
    fs.writeFileSync(path.join(data, 'config.json'), JSON.stringify(isolatedConfig, null, 2));
    check('prepared_sqlite_copied_and_legacy_runtime_isolated', backup);
    report.beforeLedger = ledger();
    report.beforePlanRevisions = planRevisions();
    assert.ok(report.beforePlanRevisions.length > 0);
    const env = { ...process.env, JIURI_UPDATE_DISABLE: '1', JIURI_SHELL_HEADLESS: '1', JIURI_NO_LEGACY: '1',
      NO_PROXY: '127.0.0.1,localhost' };
    delete env.ELECTRON_RUN_AS_NODE;
    app = await _electron.launch({ executablePath: exe, cwd: path.dirname(exe),
      args: ['--data-dir=' + data], env, timeout: 90000 });
    const userData = await app.evaluate(({ app }) => app.getPath('userData'));
    assert.ok(path.resolve(userData) === data || inside(data, path.resolve(userData)));
    page = await app.firstWindow(); page.setDefaultTimeout(30000);
    const expectedConsoleErrors = [];
    page.on('pageerror', error => report.errors.push({ type: 'pageerror', message: safeError(error) }));
    page.on('response', async response => {
      const url = new URL(response.url());
      if (url.pathname !== '/api/v1/tasks') return;
      try {
        const body = await response.json();
        report.taskListResponses ||= [];
        report.taskListResponses.push({ status: response.status(), count: body.count, total: body.total,
          has_more: body.has_more, task_ids: (body.tasks || []).map(task => task.task_id) });
      } catch (error) {
        report.taskListResponseError = safeError(error);
      }
    });
    page.on('console', message => {
      if (message.type() !== 'error') return;
      const text = safeError(message.text());
      if (faultInjected && /Failed to load resource: the server responded with a status of 408 \(Request Timeout\)/.test(text)) {
        expectedConsoleErrors.push({ type: 'console', message: text });
      } else report.errors.push({ type: 'console', message: text });
    });
    await app.context().route('**/*', async route => {
      const request = route.request(); const url = new URL(request.url());
      const method = request.method(); const isHttp = ['http:', 'https:'].includes(url.protocol);
      if (isHttp) report.requests.push({ method, path: url.pathname });
      const planPath = `/api/v1/agent/sessions/${sid}/output-derivation/plan`;
      const allowedWrite = (method === 'PUT' && url.pathname === '/api/v1/agent/selection/agent')
        || (method === 'POST' && ['/prepare', '/plan'].some(suffix =>
          url.pathname === `/api/v1/agent/sessions/${sid}/output-derivation${suffix}`));
      if (isHttp && ((!['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname) || url.port === '9')
        || (!['GET', 'HEAD', 'OPTIONS'].includes(method) && !allowedWrite))) {
        report.blocked.push({ method, path: url.pathname }); return route.abort();
      }
      if (isHttp && method === 'POST' && url.pathname === planPath && !faultInjected) {
        faultInjected = true;
        const raw = request.postDataBuffer();
        assert.ok(raw && raw.length > 0, 'plan request body must be captured as bytes');
        planRequestBytes = Buffer.from(raw);
        const backendResponse = await route.fetch();
        report.firstBackendResponse = { status: backendResponse.status(),
          path: url.pathname, body_sha256: crypto.createHash('sha256').update(await backendResponse.body()).digest('hex') };
        assert.equal(backendResponse.status(), 200, 'the real backend must save the first request successfully');
        backendCommitted = true;
        report.backendCommitted = true;
        report.firstDeliveredResponse = 408;
        return route.fulfill({ response: backendResponse, status: 408,
          body: 'Simulated lost response after backend save' });
      }
      if (isHttp && method === 'POST' && url.pathname === planPath && faultInjected) {
        const retryBytes = request.postDataBuffer();
        report.retryRequestBytes = retryBytes ? Buffer.from(retryBytes) : null;
        return route.continue();
      }
      return route.continue();
    });
    await page.getByTestId('creation-workbench').waitFor({ timeout: 90000 });
    report.buildId = await page.evaluate(() => window.__JIURI_BOOTSTRAP__.buildId);
    assert.equal(report.buildId, expectedBuildId, 'Installed build ID must exactly match --build-id');
    const selection = await call('GET', '/agent/selection/agent');
    if (selection.session_id !== sid) {
      await call('PUT', '/agent/selection/agent', { session_id: sid, expected_revision: selection.revision });
    }
    await page.reload(); await page.getByTestId('creation-workbench').waitFor();
    const selected = await call('GET', '/agent/selection/agent'); assert.equal(selected.session_id, sid);
    const beforeSnapshot = await call('GET', `/agent/sessions/${sid}`);
    assert.equal(beforeSnapshot.session.session_id, sid); assert.ok(beforeSnapshot.plan.revision > 0);
    report.baseRevision = beforeSnapshot.plan.revision;
    const parent = await call('GET', `/tasks/${parentId}`);
    assert.equal(parent.state, 'succeeded'); assert.equal(parent.type, 'mix');
    assert.equal(parent.result.output_files.length, 5);
    assert.ok(parent.projects.some(project => project.session_id === sid));
    const actualShots = parent.result.outputs[1].plan;
    assert.ok(actualShots?.length > 0);
    report.actualShots = actualShots;
    assert.deepEqual(ledger(), report.beforeLedger);
    await page.locator('[data-view="tasks"]').click();
    await page.getByTestId(`task-select-${parentId}`).waitFor({ timeout: 120000 });
    const originalParentRow = page.locator('.task-item').filter({ has: page.getByTestId(`task-select-${parentId}`) });
    await originalParentRow.click();
    await page.locator('.tasks-main .task-title').filter({ hasText: parentId }).waitFor();
    await page.getByTestId('derive-output-plan-1').click();
    const dialog = page.getByTestId('derive-output-plan-dialog'); await dialog.waitFor();
    assert.equal(await dialog.getByTestId('derive-output-index').innerText(), '第 2 条');
    assert.equal(await dialog.getByTestId('derive-current-session').innerText(), sid);
    const prepareResponsePromise = page.waitForResponse(response => response.request().method() === 'POST'
      && new URL(response.url()).pathname === `/api/v1/agent/sessions/${sid}/output-derivation/prepare`,
    { timeout: 130000 });
    await dialog.getByTestId('derive-prepare-confirm').click();
    const prepareResponse = await prepareResponsePromise;
    assert.equal(prepareResponse.status(), 200);
    const prepared = await prepareResponse.json();
    assert.deepEqual(prepareResponse.request().postDataJSON(), { parent_task_id: parentId, output_index: 1 });
    assert.equal(prepared.summary.shots, actualShots.length);
    const sourceSummary = dialog.getByTestId('derive-summary'); await sourceSummary.waitFor();
    await dialog.getByTestId('derive-replace-confirm').check();
    const planResponsePromise = page.waitForResponse(response => response.request().method() === 'POST'
      && new URL(response.url()).pathname === `/api/v1/agent/sessions/${sid}/output-derivation/plan`,
    { timeout: 130000 });
    await dialog.getByTestId('derive-plan-confirm').click();
    const delivered408 = await planResponsePromise;
    assert.equal(delivered408.status(), 408);
    assert.equal(faultInjected, true);
    assert.equal(report.firstBackendResponse.status, 200);
    report.afterLostResponseRevision = planRevisions();
    assert.equal(report.afterLostResponseRevision.length, report.beforePlanRevisions.length + 1,
      'the first backend request must have committed exactly one plan revision');
    await capture('01-first-save-response-lost');
    check('real_backend_saved_then_first_response_fulfilled_as_408', {
      backendStatus: report.firstBackendResponse.status, deliveredStatus: delivered408.status(),
      revisionCount: report.afterLostResponseRevision.length,
    });
    await page.getByRole('button', { name: '关闭派生方案' }).click();
    await page.locator('[data-view="creation-home"]').click();
    await page.getByTestId('creation-workbench').waitFor();
    await page.locator('[data-view="tasks"]').waitFor();
    await page.locator('[data-view="tasks"]').click();
    check('material_view_reload_forces_task_monitor_remount');
    const historyRefresh = page.getByTestId('refresh-tasks');
    await historyRefresh.waitFor();
    await page.waitForFunction(() => document.querySelector('[data-testid="refresh-tasks"]')?.disabled === false,
      null, { timeout: 120000 });
    await historyRefresh.click();
    await page.getByTestId(`task-select-${parentId}`).waitFor({ timeout: 120000 });
    const restoredParentRow = page.locator('.task-item').filter({ has: page.getByTestId(`task-select-${parentId}`) });
    await restoredParentRow.click();
    await page.locator('.tasks-main .task-title').filter({ hasText: parentId }).waitFor();
    await page.getByTestId('derive-output-plan-1').click();
    const restoredDialog = page.getByTestId('derive-output-plan-dialog'); await restoredDialog.waitFor();
    const retryButton = restoredDialog.getByTestId('derive-plan-confirm');
    await retryButton.waitFor();
    assert.equal(await retryButton.innerText(), '使用原请求重试');
    assert.equal(await restoredDialog.getByTestId('derive-output-index').innerText(), '第 2 条');
    const retryResponsePromise = page.waitForResponse(response => response.request().method() === 'POST'
      && new URL(response.url()).pathname === `/api/v1/agent/sessions/${sid}/output-derivation/plan`,
    { timeout: 130000 });
    await retryButton.click();
    const retryResponse = await retryResponsePromise;
    assert.equal(retryResponse.status(), 200);
    const retryBody = retryResponse.request().postDataBuffer();
    assert.ok(planRequestBytes && retryBody);
    assert.deepEqual(retryBody, planRequestBytes, 'recovery retry payload bytes must exactly match the original');
    report.retry = { status: retryResponse.status(), path: new URL(retryResponse.url()).pathname,
      request_bytes: retryBody.length,
      request_sha256: crypto.createHash('sha256').update(retryBody).digest('hex'),
      body_matches_original_bytes: true };
    report.retryResponse = await retryResponse.json();
    const afterRetryRevisions = planRevisions();
    assert.deepEqual(afterRetryRevisions, report.afterLostResponseRevision,
      'idempotent retry must not create a second plan revision');
    report.afterRetryRevisions = afterRetryRevisions;
    const receipt = report.retryResponse;
    assert.equal(receipt.ready, true); assert.equal(receipt.validation.ok, true);
    assert.equal(receipt.plan.session_id, sid);
    assert.equal(receipt.plan.revision, report.baseRevision + 1);
    const editor = page.getByTestId('agent-plan-workspace'); await editor.waitFor();
    await page.getByTestId('creation-conversation').waitFor();
    await editor.getByText(new RegExp(`v${receipt.plan.revision} ·`)).waitFor();
    await page.getByTestId('derived-plan-provenance').waitFor();
    assert.match(await page.getByTestId('derived-plan-provenance').innerText(), /第 2 条/);
    const current = await call('GET', `/agent/sessions/${sid}`);
    assert.equal(current.plan.revision, receipt.plan.revision);
    assert.equal(current.plan.session_id, sid);
    assert.equal(current.plan.plan_id, receipt.plan.plan_id);
    assert.equal(current.plan.options.output_count, 1);
    assert.equal(current.plan.shots.length, actualShots.length);
    for (let shotIndex = 0; shotIndex < actualShots.length; shotIndex++) {
      const actual = actualShots[shotIndex]; const shot = current.plan.shots[shotIndex];
      assert.equal(shot.asset_id, actual.asset_id);
      assert.ok(Math.abs(shot.source_start_seconds - actual.start) < 0.0011);
      assert.ok(Math.abs(shot.source_end_seconds - actual.start - actual.duration) < 0.0011);
      const row = page.getByTestId(`agent-shot-${shotIndex}`); await row.waitFor();
      assert.equal(await row.locator('select').inputValue(), actual.asset_id);
      assert.equal(Number(await row.locator('input[type="number"]').nth(0).inputValue()), shot.source_start_seconds);
      assert.equal(Number(await row.locator('input[type="number"]').nth(1).inputValue()), shot.source_end_seconds);
    }
    report.savedPlan = current.plan;
    await capture('02-recovered-derived-plan-editor');
    check('cross_page_remount_restored_original_request_and_actual_second_output_sources', {
      revision: receipt.plan.revision, shots: actualShots.length,
    });
    report.afterLedger = ledger(); assert.deepEqual(report.afterLedger, report.beforeLedger);
    check('tasks_confirmations_and_submission_ledgers_unchanged');
    report.planRequests = report.requests.filter(request => request.method === 'POST'
      && request.path.endsWith('/output-derivation/plan')).length;
    assert.equal(report.planRequests, 2, 'exactly two HTTP attempts: original and idempotent recovery retry');
    report.expectedConsoleErrors = expectedConsoleErrors;
    assert.equal(expectedConsoleErrors.length, 1, 'the injected 408 should produce exactly one expected browser log');
    assert.deepEqual(report.errors, []); assert.deepEqual(report.blocked, []);
    report.ok = true;
  } catch (error) {
    report.error = safeError(error);
    if (page) await capture('failure').catch(() => {});
  } finally {
    if (app) await app.close().catch(error => report.errors.push({ type: 'close', message: safeError(error) }));
    try {
      report.sourceUnchanged = sourceHashes.length >= 2 && sourceHashes.every(item => hash(item.path) === item.sha256);
      report.mediaAfter = mediaHashes.map(item => ({ ...item, sha256: hash(item.path) }));
      report.mediaUnchanged = mediaHashes.length >= 6 && JSON.stringify(report.mediaAfter) === JSON.stringify(mediaHashes);
      report.finalLedger = ledger();
      report.finalPlanRevisions = planRevisions();
      assert.deepEqual(report.finalLedger, report.beforeLedger);
      if (report.beforePlanRevisions) {
        const expected = backendCommitted
          ? [...report.beforePlanRevisions, report.afterLostResponseRevision?.at(-1)]
          : report.beforePlanRevisions;
        if (backendCommitted) {
          assert.ok(report.afterLostResponseRevision);
          assert.equal(report.afterLostResponseRevision.length, report.beforePlanRevisions.length + 1);
        }
        assert.deepEqual(report.finalPlanRevisions, expected);
      }
      report.seedAfter = ['tasks.db', 'config.json', 'tasks.db-shm', 'tasks.db-wal']
        .map(name => path.join(seedData, name)).filter(filename => fs.existsSync(filename))
        .map(filename => ({ path: filename, sha256: hash(filename) }));
      assert.deepEqual(report.seedAfter, report.seedHashes);
      assert.ok(report.sourceUnchanged && report.mediaUnchanged);
      check('source_database_config_five_parent_and_input_files_preserved');
      check('plan_revision_count_is_exactly_one_after_original_save');
    } catch (error) { report.ok = false; report.preservationError = safeError(error); }
    if (report.errors.length || report.blocked.length) report.ok = false;
    report.finishedAt = new Date().toISOString();
    fs.writeFileSync(path.join(lab, 'report.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify({ ok: report.ok, buildId: report.buildId, checks: report.checks,
      report: path.join(lab, 'report.json'), error: report.error,
      preservationError: report.preservationError }, null, 2));
    if (!report.ok) process.exitCode = 1;
  }
}
run().catch(error => { console.error(safeError(error)); process.exitCode = 1; });
