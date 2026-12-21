'use strict';
/** 安装树实机验收：真实冻结后端提交任务，轮询终态，要求实际 MP4。只运行本地 Hypit。 */
const { _electron } = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const assert = require('node:assert/strict');
const path = require('node:path');
const exe = process.env.JIURI_VERIFY_EXE || 'D:/hypit-lab/r20-desktop/jiuri-shell.exe';
const data = process.env.JIURI_VERIFY_DATA || 'D:/hypit-lab/r20-desktop-data';
const output = process.env.JIURI_VERIFY_OUTPUT || 'D:/hypit-lab/r20-out';
const asset = process.env.JIURI_VERIFY_ASSET || 'D:/hypit-lab/p3/out/file-0001.mp4';
const reference = process.env.JIURI_VERIFY_REFERENCE;
const report = { ok: false, exe, data, output };
const reportPath = process.env.JIURI_VERIFY_REPORT || 'D:/hypit-lab/r20-verification.json';
const env = { ...process.env, JIURI_UPDATE_DISABLE: '1', BCH_AUTO_BROWSER: '0', JR_NO_BROWSER: '1' };
delete env.ELECTRON_RUN_AS_NODE;
let app;
(async () => {
  try {
    app = await _electron.launch({ executablePath: exe, args: [`--data-dir=${data}`], env, timeout: 90000 });
    const page = await app.firstWindow();
    await page.waitForFunction(() => window.__JIURI_BOOTSTRAP__?.sessionToken, { timeout: 90000 });
    async function api(route, body) {
      return page.evaluate(async ({ route, body }) => {
        const res = await fetch('/api/v1' + route, { method: body ? 'POST' : 'GET',
          headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + window.__JIURI_BOOTSTRAP__.sessionToken },
          ...(body ? { body: JSON.stringify(body) } : {}) });
        return { status: res.status, body: await res.json() };
      }, { route, body });
    }
    // 等待原引擎启动；health 不触发渲染。
    for (let i = 0; i < 60; i++) {
      report.health = await api('/hypit/health');
      if (report.health.status === 200 && report.health.body.ok) break;
      await page.waitForTimeout(1000);
    }
    fs.writeFileSync(reportPath, JSON.stringify(report, null, 2));
    assert.equal(report.health.body.ok, true, JSON.stringify(report.health));
    for (let i = 0; i < 90; i++) {
      const legacy = (await api('/legacy/status')).body;
      // 只记录健康事实，不把短期工作台凭据带入验收报告。
      report.legacy = { ready: legacy.ready, status: legacy.status, version: legacy.version, error: legacy.error };
      if (report.legacy.ready) break;
      await page.waitForTimeout(1000);
    }
    assert.equal(report.legacy.ready, true, JSON.stringify(report.legacy));
    const imported = await api('/assets/import', { paths: [asset] });
    assert.equal(imported.status, 200, JSON.stringify(imported));
    const id = imported.body.assets[0].asset_id || imported.body.assets[0].id;
    report.imported = { asset_id: id };
    let referenceId = null;
    if (reference) {
      const ref = await api('/assets/import', { paths: [reference] });
      assert.equal(ref.status, 200, JSON.stringify(ref));
      referenceId = ref.body.assets[0].asset_id || ref.body.assets[0].id;
    }
    const start = Date.now();
    const submitted = await api('/tasks', { schema_version: 1, client_request_id: 'r20-packaged-' + Date.now(),
      type: 'hypit_replicate', inputs: { asset_ids: [id], reference_asset_id: referenceId, hypit: { template_id: 'koubo',
        replace: { TITLE: '九日AI剪辑', SUBTITLE: '安装包真实出片验收' },
        ...(process.env.JIURI_VERIFY_BUNDLE ? { draft_bundle: JSON.parse(fs.readFileSync(process.env.JIURI_VERIFY_BUNDLE, 'utf8')) } : {}) } }, options: {}, output_dir: output });
    report.submitSeconds = (Date.now() - start) / 1000;
    report.submitted = submitted;
    assert.ok([200, 201, 202].includes(submitted.status), JSON.stringify(submitted));
    const task = submitted.body.task_id;
    assert.ok(task);
    for (let i = 0; i < 600; i++) {
      report.task = (await api('/tasks/' + task)).body;
      fs.writeFileSync(reportPath, JSON.stringify(report, null, 2));
      if (['succeeded', 'failed', 'cancelled'].includes(report.task.state)) break;
      await page.waitForTimeout(1000);
    }
    assert.equal(report.task.state, 'succeeded', JSON.stringify({ task_id: report.task.task_id, state: report.task.state, error: report.task.error }));
    const files = report.task.result?.output_files;
    assert.ok(files?.length && files.every(f => fs.existsSync(f)));
    report.ok = true;
    console.log(JSON.stringify({ ok: true, submitSeconds: report.submitSeconds, files }));
  } catch (err) {
    report.error = err.message;
    throw err;
  } finally {
    fs.mkdirSync(path.dirname(reportPath), { recursive: true });
    fs.writeFileSync(reportPath, JSON.stringify(report, null, 2));
    if (app) await app.close();
  }
})().catch(err => { console.error(err.message); process.exitCode = 1; });
