'use strict';
const {_electron} = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const lab = process.env.JIURI_VERIFY_LAB;
assert.ok(lab && !fs.existsSync(lab), 'Use a new evidence directory');
fs.mkdirSync(lab, {recursive: true});
const report = {ok: false, paidCalls: 0, errors: [], timings: {}, screenshots: []};
let app;
(async () => {
  try {
    const env = {...process.env, JIURI_NO_LEGACY: '1', JIURI_UPDATE_DISABLE: '1', JIURI_SHELL_HEADLESS: '1'};
    delete env.ELECTRON_RUN_AS_NODE;
    app = await _electron.launch({executablePath: process.env.JIURI_APP_EXE,
      cwd: path.dirname(process.env.JIURI_APP_EXE), args: ['--data-dir=' + path.join(lab, 'data')], env});
    const page = await app.firstWindow({timeout: 90000});
    page.on('pageerror', error => report.errors.push(error.message));
    await page.getByTestId('agent-message-input').waitFor();
    const api = (route, body, method = 'POST') => page.evaluate(async ({route, body, method}) => {
      const response = await fetch('/api/v1' + route, {method,
        headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + window.__JIURI_BOOTSTRAP__.sessionToken},
        ...(body ? {body: JSON.stringify(body)} : {})});
      const value = await response.json();
      if (!response.ok) throw new Error(route + ': ' + JSON.stringify(value));
      return value;
    }, {route, body, method});
    const deadline = Date.now() + 30000;
    while (Date.now() < deadline && (await page.locator('.chat-head p').innerText()).includes('未创建')) {
      await page.waitForTimeout(100);
    }
    const selection = await api('/agent/selection/agent', null, 'GET');
    const sid = selection.session_id;
    assert.ok(sid);
    const started = Date.now();
    report.search = await api('/agent/sessions/' + sid + '/tools/research_web', {args: {query: '图书 短视频 开头'}});
    report.timings.searchMs = Date.now() - started;
    assert.ok(report.search.result.sources.length);
    const reference = path.resolve(__dirname, '../docs/evidence/optimization-20261110/frozen-flow/参考 视频.mp4');
    await api('/agent/sessions/' + sid + '/tools/inspect_materials', {args: {root: path.dirname(reference)}});
    const snapshot = await api('/agent/sessions/' + sid, null, 'GET');
    const asset = snapshot.manifest.assets.find(item => item.name === path.basename(reference));
    assert.ok(asset);
    report.analysis = await api('/agent/sessions/' + sid + '/tools/analyze_reference',
      {args: {reference_asset_id: asset.asset_id}});
    const aid = report.analysis.result.analysis.analysis_id;
    const end = Date.now() + 90000;
    while (Date.now() < end) {
      report.observed = await api('/agent/sessions/' + sid + '/tools/observe_reference', {args: {analysis_id: aid}});
      if (['succeeded', 'partial', 'failed', 'cancelled'].includes(report.observed.result.analysis.state)) break;
      await page.waitForTimeout(300);
    }
    assert.ok(report.observed.result.reference_summary);
    await page.reload();
    await page.locator('.research-sources a').first().waitFor();
    report.sourceCount = await page.locator('.research-sources a').count();
    assert.equal(report.sourceCount, report.search.result.sources.length);
    await app.evaluate(({clipboard}) => clipboard.writeText(''));
    await page.getByTestId('copy-research-source').first().click();
    await page.getByText('来源链接已复制', {exact: true}).waitFor();
    report.clipboardCopied = await app.evaluate(({clipboard}) => clipboard.readText());
    assert.equal(report.clipboardCopied, report.search.result.sources[0].url);
    await page.screenshot({path: path.join(lab, 'package-research-sources.png')});
    report.screenshots.push('package-research-sources.png');
    await page.getByTestId('open-reference-analysis').last().click();
    await page.getByTestId('analysis-select-pending').waitFor();
    await page.getByTestId('reference-analysis-panel').scrollIntoViewIfNeeded();
    await page.screenshot({path: path.join(lab, 'package-reference-analysis.png')});
    report.screenshots.push('package-reference-analysis.png');
    await page.locator('[data-view="agent-chat"]').click();
    await page.locator('.research-sources a').first().waitFor();
    assert.equal(report.errors.length, 0);
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    throw error;
  } finally {
    if (app) await app.close().catch(() => {});
    fs.writeFileSync(path.join(lab, 'research-package.json'), JSON.stringify(report, null, 2));
  }
})().then(() => console.log(JSON.stringify({ok: true, sources: report.sourceCount, paidCalls: 0})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
