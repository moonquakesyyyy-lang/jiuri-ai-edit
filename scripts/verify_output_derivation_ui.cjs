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
  assert.ok(['--lab', '--exe', '--source-lab', '--python'].includes(key) && process.argv[index + 1],
    'Usage: node scripts/verify_output_derivation_ui.cjs --lab NEW_LAB --exe J2_EXE [--source-lab SOURCE_LAB] [--python PYTHON]');
  assert.ok(!Object.hasOwn(args, key.slice(2)), 'Duplicate argument: ' + key);
  args[key.slice(2)] = process.argv[index + 1];
}
assert.ok(args.lab && args.exe, 'Specify --lab and --exe after installation is ready');
const source = fs.realpathSync(path.resolve(args['source-lab'] || path.join(root, 'artifacts/output-derivation-http-20261117-c')));
const lab = path.resolve(args.lab);
const data = path.join(lab, 'data');
const exe = fs.realpathSync(path.resolve(args.exe));
const inside = (parent, child) => {
  const relative = path.relative(parent, child);
  return Boolean(relative && relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative));
};
assert.ok(!fs.existsSync(lab) && lab !== source && !inside(source, lab) && !inside(lab, source),
  '--lab must be a new directory separate from the source lab');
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
fs.mkdirSync(data, { recursive: true });
const report = { ok: false, mode: 'installed-electron-real-api-copied-sqlite', lab, source, exe,
  session_id: sid, parent_task_id: parentId, output_index: 1, supplierCalls: 0,
  checks: [], requests: [], blocked: [], errors: [], screenshots: [] };
let app;
let page;
let sourceHashes = [];
let mediaHashes = [];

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
function waitPost(suffix) {
  return page.waitForResponse(response => response.request().method() === 'POST'
    && new URL(response.url()).pathname === `/api/v1/agent/sessions/${sid}/output-derivation/${suffix}`,
  { timeout: 130000 });
}

async function run() {
  try {
    sourceHashes = ['tasks.db', 'config.json', 'tasks.db-wal'].map(name => path.join(source, 'data', name))
      .filter(filename => fs.existsSync(filename)).map(filename => ({ path: filename, sha256: hash(filename) }));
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
    [path.join(source, 'data/tasks.db'), path.join(data, 'tasks.db')]);
    assert.equal(backup.integrity, 'ok');
    fs.copyFileSync(path.join(source, 'data/config.json'), path.join(data, 'config.json'));
    check('sqlite_backup_and_config_copy', backup);
    report.beforeLedger = ledger();
    const env = { ...process.env, JIURI_UPDATE_DISABLE: '1', JIURI_SHELL_HEADLESS: '1', NO_PROXY: '127.0.0.1,localhost' };
    delete env.ELECTRON_RUN_AS_NODE;
    app = await _electron.launch({ executablePath: exe, cwd: path.dirname(exe), args: ['--data-dir=' + data], env, timeout: 90000 });
    const userData = await app.evaluate(({ app }) => app.getPath('userData'));
    assert.ok(path.resolve(userData) === data || inside(data, path.resolve(userData)));
    page = await app.firstWindow(); page.setDefaultTimeout(30000);
    page.on('pageerror', error => report.errors.push({ type: 'pageerror', message: safeError(error) }));
    page.on('console', message => {
      if (message.type() === 'error') report.errors.push({ type: 'console', message: safeError(message.text()) });
    });
    await app.context().route('**/*', route => {
      const request = route.request(); const url = new URL(request.url());
      const method = request.method();
      const isHttp = ['http:', 'https:'].includes(url.protocol);
      if (isHttp) report.requests.push({ method, path: url.pathname });
      const allowedWrite = (method === 'PUT' && url.pathname === '/api/v1/agent/selection/agent')
        || (method === 'POST' && ['prepare', 'plan'].some(suffix =>
          url.pathname === `/api/v1/agent/sessions/${sid}/output-derivation/${suffix}`));
      if (isHttp && ((!['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname) || url.port === '9')
        || (!['GET', 'HEAD', 'OPTIONS'].includes(method) && !allowedWrite))) {
        report.blocked.push({ method, path: url.pathname }); return route.abort();
      }
      return route.continue();
    });
    await page.getByTestId('creation-workbench').waitFor({ timeout: 90000 });
    report.buildId = await page.evaluate(() => window.__JIURI_BOOTSTRAP__.buildId);
    assert.match(report.buildId, /^r53\./, 'Install r53 before running this acceptance');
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
    report.actualFirstSource = actualShots[0];
    assert.deepEqual(ledger(), report.beforeLedger);
    await page.locator('[data-view="tasks"]').click();
    await page.getByTestId('task-search').fill(parentId);
    await page.getByTestId('task-search').press('Enter');
    await page.getByTestId(`task-select-${parentId}`)
      .locator('xpath=ancestor::*[contains(concat(" ",normalize-space(@class)," ")," task-item ")][1]').click();
    await page.locator('.task-title').filter({ hasText: parentId }).waitFor();
    await page.getByTestId('derive-output-plan-1').click();
    const dialog = page.getByTestId('derive-output-plan-dialog'); await dialog.waitFor();
    assert.equal(await dialog.getByTestId('derive-output-index').innerText(), '第 2 条');
    assert.equal(await dialog.getByTestId('derive-current-session').innerText(), sid);
    const preparedResponse = waitPost('prepare');
    await dialog.getByTestId('derive-prepare-confirm').click();
    const response = await preparedResponse;
    const prepareText = await response.text();
    fs.writeFileSync(path.join(lab, 'prepare-response.json'), prepareText);
    report.prepareHttp = { status: response.status(), path: new URL(response.url()).pathname };
    assert.equal(response.status(), 200);
    const prepared = await response.json();
    assert.deepEqual(response.request().postDataJSON(), { parent_task_id: parentId, output_index: 1 });
    assert.equal(prepared.summary.parent_task_id, parentId); assert.equal(prepared.summary.output_index, 1);
    assert.equal(prepared.summary.shots, actualShots.length);
    assert.equal(prepared.summary.output_sha256, sourceReport.original_output_hashes[parent.result.output_files[1]]);
    assert.equal(typeof prepared.source_version, 'string');
    assert.ok(prepared.source_version.trim() && Buffer.byteLength(prepared.source_version, 'utf8') <= 128 * 1024);
    const proof = python(`import json,sys
outer=json.load(open(sys.argv[1],encoding='utf-8'))
proof=json.loads(outer['source_version'])
assert proof['parent_task_id']==sys.argv[2] and proof['output_index']==1
assert len(proof['protected_outputs'])==5
media=proof['source_assets'][sys.argv[3]]['media']
print(json.dumps({'path':media['path'],'sha256':media['sha256']}))`,
    [path.join(lab, 'prepare-response.json'), parentId, actualShots[0].asset_id]);
    assert.equal(hash(proof.path), proof.sha256);
    const summary = dialog.getByTestId('derive-summary'); await summary.waitFor();
    const summaryText = await summary.innerText();
    assert.ok(summaryText.includes(`${actualShots.length} 镜 / ${prepared.summary.duration} 秒`));
    assert.ok(summaryText.includes(`${prepared.summary.width} × ${prepared.summary.height} / ${prepared.summary.fps} fps`));
    assert.ok(summaryText.includes(prepared.summary.output_sha256));
    report.prepared = prepared;
    const save = dialog.getByTestId('derive-plan-confirm');
    assert.ok(await save.isDisabled());
    assert.equal(report.requests.filter(request => request.method === 'POST' && request.path.endsWith('/output-derivation/plan')).length, 0);
    assert.deepEqual(ledger(), report.beforeLedger);
    await capture('01-second-output-prepared');
    check('second_output_summary_and_actual_source_verified', { firstSource: proof.path });
    await dialog.getByTestId('derive-replace-confirm').check();
    assert.ok(await save.isEnabled());
    const savedResponse = waitPost('plan'); await save.click();
    const saved = await savedResponse;
    fs.writeFileSync(path.join(lab, 'plan-request.json'), saved.request().postData());
    const body = saved.request().postDataJSON();
    report.planRequest = body;
    assert.equal(typeof body.source_version, 'string');
    assert.equal(body.source_version, prepared.source_version);
    check('opaque_source_version_returned_byte_for_byte', {
      bytes: Buffer.byteLength(body.source_version, 'utf8'),
      sha256: crypto.createHash('sha256').update(body.source_version, 'utf8').digest('hex'),
    });
    const planResponseText = await saved.text();
    fs.writeFileSync(path.join(lab, 'plan-response.json'), planResponseText);
    report.planHttp = { status: saved.status(), path: new URL(saved.url()).pathname,
      response: JSON.parse(planResponseText) };
    report.selectionAtSave = await call('GET', '/agent/selection/agent');
    const snapshotAtSave = await call('GET', `/agent/sessions/${sid}`);
    report.sessionAtSave = { session_id: snapshotAtSave.session.session_id,
      revision: snapshotAtSave.plan?.revision, plan_id: snapshotAtSave.plan?.plan_id };
    assert.equal(saved.status(), 200);
    assert.equal(body.parent_task_id, parentId); assert.equal(body.output_index, 1);
    assert.equal(body.base_plan_revision, report.baseRevision); assert.equal(body.replace_existing_plan, true);
    assert.ok(body.client_request_id);
    const receipt = await saved.json(); assert.equal(receipt.ready, true); assert.equal(receipt.validation.ok, true);
    assert.equal(receipt.plan.session_id, sid); assert.equal(receipt.plan.revision, report.baseRevision + 1);
    const editor = page.getByTestId('agent-plan-workspace'); await editor.waitFor();
    await page.getByTestId('creation-conversation').waitFor();
    await editor.getByText(new RegExp(`v${receipt.plan.revision} ·`)).waitFor();
    await page.getByTestId('derived-plan-provenance').waitFor();
    assert.match(await page.getByTestId('derived-plan-provenance').innerText(), /第 2 条/);
    const current = await call('GET', `/agent/sessions/${sid}`);
    assert.equal(current.plan.revision, receipt.plan.revision); assert.equal(current.plan.session_id, sid);
    assert.equal(current.plan.plan_id, receipt.plan.plan_id); assert.equal(current.plan.options.output_count, 1);
    assert.equal(current.plan.shots.length, actualShots.length);
    for (let index = 0; index < actualShots.length; index++) {
      const actual = actualShots[index]; const shot = current.plan.shots[index];
      assert.equal(shot.asset_id, actual.asset_id);
      assert.ok(Math.abs(shot.source_start_seconds - actual.start) < 0.0011);
      assert.ok(Math.abs(shot.source_end_seconds - actual.start - actual.duration) < 0.0011);
      const row = page.getByTestId(`agent-shot-${index}`); await row.waitFor();
      assert.equal(await row.locator('select').inputValue(), actual.asset_id);
      assert.equal(Number(await row.locator('input[type="number"]').nth(0).inputValue()), shot.source_start_seconds);
      assert.equal(Number(await row.locator('input[type="number"]').nth(1).inputValue()), shot.source_end_seconds);
    }
    report.saved = receipt; report.currentPlan = current.plan;
    await capture('02-derived-plan-editor');
    check('explicit_replace_saved_and_navigated_to_verified_shot_editor', { revision: receipt.plan.revision });
    report.afterLedger = ledger(); assert.deepEqual(report.afterLedger, report.beforeLedger);
    check('task_submission_and_confirmation_ledgers_unchanged');
    assert.equal(report.requests.filter(request => request.method === 'POST' && request.path.endsWith('/output-derivation/plan')).length, 1);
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
      assert.deepEqual(report.finalLedger, report.beforeLedger);
      assert.ok(report.sourceUnchanged && report.mediaUnchanged);
      check('source_database_config_five_parent_and_input_files_preserved');
    } catch (error) { report.ok = false; report.preservationError = safeError(error); }
    if (report.errors.length || report.blocked.length) report.ok = false;
    report.finishedAt = new Date().toISOString();
    fs.writeFileSync(path.join(lab, 'report.json'), JSON.stringify(report, null, 2));
    console.log(JSON.stringify({ ok: report.ok, buildId: report.buildId, checks: report.checks,
      report: path.join(lab, 'report.json'), error: report.error, preservationError: report.preservationError }, null, 2));
    if (!report.ok) process.exitCode = 1;
  }
}
run().catch(error => { console.error(safeError(error)); process.exitCode = 1; });
