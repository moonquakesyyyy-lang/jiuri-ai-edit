'use strict';
const {chromium} = require('../desktop/electron/node_modules/playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const lab = process.env.JIURI_VERIFY_LAB;
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const live = JSON.parse(fs.readFileSync(path.join(lab, 'research-reference-live.json'), 'utf8'));
const report = {ok: false, errors: [], paidCalls: 0, screenshots: []};
let browser;
(async () => {
  try {
    browser = await chromium.launch({executablePath: config.browser, headless: true});
    const page = await browser.newPage({viewport: {width: 1340, height: 954}});
    page.on('pageerror', error => report.errors.push(error.message));
    await page.route('**/*', route => ['127.0.0.1', 'localhost'].includes(new URL(route.request().url()).hostname)
      ? route.continue() : route.abort());
    await page.addInitScript(() => {
      window.jiuriDesktop = {host: 'electron', protocol: 1, notifyReady: async () => true,
        onNativeDrop: () => () => {}, takeDroppedFiles: () => [], appInfo: async () => ({}),
        legacyInfo: async () => ({ready: true}), pickDirectory: async () => null,
        pickFiles: async () => [], openPath: async p => p};
    });
    await page.goto(config.base);
    await page.getByTestId('agent-message-input').waitFor();
    report.startup = await page.evaluate(() => ({
      active: document.querySelector('[aria-current="page"]')?.getAttribute('data-view'),
      navigation: performance.getEntriesByType('navigation')[0]?.toJSON(),
      resources: performance.getEntriesByType('resource').filter(item => item.name.endsWith('.js'))
        .map(item => ({name: item.name, bytes: item.decodedBodySize})),
    }));
    assert.equal(report.startup.active, 'agent-chat');
    const deadline = Date.now() + 30000;
    while (Date.now() < deadline) {
      if (!(await page.locator('.chat-head').innerText()).includes('未创建')) break;
      await page.waitForTimeout(100);
    }
    await page.evaluate(async sid => {
      const headers = {Authorization: 'Bearer ' + window.__JIURI_BOOTSTRAP__.sessionToken,
        'Content-Type': 'application/json'};
      const selected = await (await fetch('/api/v1/agent/selection/agent', {headers})).json();
      const response = await fetch('/api/v1/agent/selection/agent', {method: 'PUT', headers,
        body: JSON.stringify({session_id: sid, expected_revision: selected.revision})});
      if (!response.ok) throw new Error('Could not select research session: ' + response.status);
    }, live.session_id);
    await page.reload();
    await page.locator('.research-sources a').first().waitFor();
    report.sources = await page.locator('.research-sources a').evaluateAll(links =>
      links.map(link => ({title: link.textContent, url: link.href})));
    assert.equal(report.sources.length, live.research.result.sources.length);
    assert.ok(report.sources.every(item => /^https?:\/\//.test(item.url)));
    await page.screenshot({path: path.join(lab, 'agent-research-sources.png')});
    report.screenshots.push('agent-research-sources.png');
    await page.getByTestId('open-reference-analysis').last().click();
    await page.getByTestId('replicate-quick-mode').waitFor();
    await page.getByTestId('analysis-select-pending').waitFor();
    await page.getByTestId('reference-analysis-panel').scrollIntoViewIfNeeded();
    report.reference = await page.evaluate(() => ({
      active: document.querySelector('[aria-current="page"]')?.getAttribute('data-view'),
      draft: JSON.parse(localStorage.getItem('jiuri_replicate_draft_v1')),
    }));
    assert.equal(report.reference.active, 'replicate');
    assert.equal(report.reference.draft.referenceAssetId, live.analysis.result.analysis.reference_asset_id);
    await page.screenshot({path: path.join(lab, 'agent-reference-workspace.png')});
    report.screenshots.push('agent-reference-workspace.png');
    await page.locator('[data-view="agent-chat"]').click();
    await page.locator('.research-sources a').first().waitFor();
    assert.equal(await page.locator('.research-sources a').count(), report.sources.length);
    assert.equal(report.errors.length, 0, report.errors.join('\n'));
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    throw error;
  } finally {
    fs.writeFileSync(path.join(lab, 'research-ui.json'), JSON.stringify(report, null, 2));
    if (browser) await browser.close();
  }
})().then(() => console.log(JSON.stringify({ok: true, sources: report.sources.length})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
