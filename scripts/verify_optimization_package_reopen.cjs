'use strict';
const {_electron} = require('../desktop/electron/node_modules/playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const lab = path.resolve(process.env.JIURI_VERIFY_LAB);
const previous = path.resolve(process.env.JIURI_VERIFY_PREVIOUS);
const executablePath = process.env.JIURI_APP_EXE;
const baseline = JSON.parse(fs.readFileSync(path.join(previous, 'package-flow.json'), 'utf8'));
assert.equal(baseline.ok, true);
assert.ok(!fs.existsSync(lab), 'Use a new evidence directory');
fs.mkdirSync(lab, {recursive: true});
const report = {ok: false, executablePath, previous, paidCalls: 0, errors: [], network: []};
let app;
(async () => {
  try {
    const env = {...process.env, JIURI_UPDATE_DISABLE: '1', JIURI_SHELL_HEADLESS: '1'};
    delete env.ELECTRON_RUN_AS_NODE;
    delete env.JIURI_NO_LEGACY;
    app = await _electron.launch({executablePath,
      args: ['--data-dir=' + path.join(previous, 'data')],
      cwd: path.dirname(executablePath), env, timeout: 90000});
    const page = await app.firstWindow({timeout: 90000});
    page.on('pageerror', error => report.errors.push(error.message));
    await page.route('**/*', route => {
      const host = new URL(route.request().url()).hostname;
      if (['127.0.0.1', 'localhost'].includes(host)) return route.continue();
      report.network.push(host);
      return route.abort();
    });
    await page.waitForFunction(() => window.__JIURI_BOOTSTRAP__?.sessionToken);
    const api = route => page.evaluate(async route => {
      const boot = window.__JIURI_BOOTSTRAP__;
      const response = await fetch(boot.apiBaseUrl + '/api/v1' + route,
        {headers: {Authorization: 'Bearer ' + boot.sessionToken}});
      if (!response.ok) throw new Error(route + ': ' + response.status);
      return response.json();
    }, route);
    await page.locator('[data-view="agent-chat"]').click();
    await page.getByTestId('execution-result').last().waitFor({timeout: 60000});
    assert.equal(await page.getByTestId('execution-result').count(), 2);
    const sid = baseline.agent.session.session_id;
    const selected = await api('/agent/selection/agent');
    assert.equal(selected.session_id, sid);
    const snapshot = await api('/agent/sessions/' + sid);
    assert.equal(snapshot.plan.revision, 3);
    assert.equal(snapshot.plan.generated_by, 'manual');
    assert.equal(snapshot.plan.shots[0].source_start_seconds, 0.5);
    assert.equal(snapshot.plan.shots[0].source_end_seconds, 2.5);
    assert.equal(snapshot.session.output_dir, baseline.savedSystem.output_dir);
    assert.equal(snapshot.plan.options.width, 320);
    assert.equal(snapshot.plan.options.height, 256);
    report.session = {id: sid, revision: snapshot.plan.revision,
      outputDir: snapshot.session.output_dir, generatedBy: snapshot.plan.generated_by};
    report.taskIds = [];
    for (const original of baseline.agentTasks) {
      const task = await api('/tasks/' + original.task_id);
      assert.equal(task.state, 'succeeded');
      assert.deepEqual(task.result.output_files, original.result.output_files);
      report.taskIds.push(task.task_id);
    }
    await page.getByTestId('execution-result').last().getByTestId('result-preview').click();
    await page.waitForFunction(() => [...document.querySelectorAll('video')]
      .some(video => video.readyState >= 2 && video.videoWidth > 0));
    report.playback = await page.locator('video').evaluate(video => ({
      width: video.videoWidth, height: video.videoHeight, duration: video.duration}));
    assert.equal(report.playback.width, 320);
    assert.equal(report.playback.height, 256);
    await page.screenshot({path: path.join(lab, 'reopened-agent-preview.png')});
    assert.deepEqual(report.errors, []);
    assert.deepEqual(report.network, []);
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    throw error;
  } finally {
    if (app) await app.close().catch(() => {});
    fs.writeFileSync(path.join(lab, 'reopen.json'), JSON.stringify(report, null, 2));
  }
})().then(() => console.log(JSON.stringify({ok: true, tasks: report.taskIds.length,
  paidCalls: 0})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
