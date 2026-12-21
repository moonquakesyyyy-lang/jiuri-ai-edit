'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const lab = path.resolve(process.env.JIURI_CANVAS_LAB);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const report = { ok: false, checks: [], screenshots: [], layouts: [], pageErrors: [], blockedExternal: [], paidCalls: 0 };
const origin = new URL(config.base).origin;
const chrome = ['C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe'].find(candidate => fs.existsSync(candidate));

async function main() {
  const browser = await chromium.launch({ executablePath: chrome, headless: true });
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await context.route('**/*', route => {
      const target = new URL(route.request().url());
      if (target.origin !== origin && !['data:', 'blob:'].includes(target.protocol)) {
        report.blockedExternal.push(target.origin);
        return route.abort();
      }
      return route.continue();
    });
    await context.addInitScript(() => localStorage.setItem('jiuri_theme', 'dark'));
    const page = await context.newPage();
    page.setDefaultTimeout(20000);
    page.on('pageerror', error => report.pageErrors.push(error.message));
    const screenshot = async name => {
      const file = path.join(lab, `${name}.png`);
      await page.screenshot({ path: file, fullPage: true });
      report.screenshots.push(file);
    };
    const layout = async name => {
      const result = await page.evaluate(() => ({ width: innerWidth, body: document.body.scrollWidth,
        className: document.body.className, background: getComputedStyle(document.body).backgroundColor,
        overflow: [...document.querySelectorAll('main, .settings-view, .agent-chat, .mh')]
          .filter(element => element.getClientRects().length && element.scrollWidth > element.clientWidth + 2)
          .map(element => ({ className: element.className, width: element.clientWidth, scrollWidth: element.scrollWidth })) }));
      report.layouts.push({ name, ...result });
      assert.ok(result.className.includes('theme-light'));
      assert.equal(result.body, result.width);
      assert.equal(result.overflow.length, 0, JSON.stringify(result));
    };
    await page.goto(config.base);
    await page.getByTestId('current-session-id').waitFor();
    assert.equal(await page.locator('.workflow-card').count(), 6);
    await layout('home-wide'); await screenshot('home-wide');
    await page.getByTestId('continue-session').click();
    const card = page.getByTestId('video-inspection-card').last();
    await card.waitFor();
    assert.equal(await card.locator('img').count(), 0);
    await card.getByTestId('video-inspection-frames').click();
    await card.locator('img').first().scrollIntoViewIfNeeded();
    await page.waitForFunction(() => [...document.querySelectorAll('[data-testid="video-inspection-card"] img')]
      .some(image => image.complete && image.naturalWidth > 0));
    await card.getByTestId('video-inspection-shot-0').click();
    await page.locator('.preview-modal video').waitFor();
    await page.waitForFunction(() => document.querySelector('.preview-modal video')?.readyState >= 2);
    await screenshot('video-frame-playback');
    await page.getByRole('button', { name: '关闭预览' }).click();
    report.checks.push('real_http_inspection_signed_frames_and_video_seek');
    const activity = page.getByTestId('agent-activity-summary').first();
    await activity.getByTestId('activity-toggle').click();
    assert.ok((await page.getByTestId('agent-activity-summary').textContent()).includes('本轮工具'));
    await page.getByTestId('inspect-video-asset').selectOption(config.assetId);
    await page.getByTestId('inspect-video-submit').click();
    await page.waitForFunction(() => [...document.querySelectorAll('[data-testid="inspect-video-submit"]')]
      .some(button => button.offsetParent && !button.disabled));
    await layout('agent-wide'); await screenshot('agent-wide');
    report.checks.push('inspection_from_workbench_entry');
    await page.locator('.sidebar [data-view="projects"]').click();
    await page.getByTestId(`project-detail-${config.sessionId}`).click();
    await page.getByTestId('project-lineage').waitFor();
    assert.ok((await page.getByTestId('project-lineage').textContent()).includes('图书工作区验收'));
    await screenshot('project-lineage');
    report.checks.push('real_project_lineage');
    await page.locator('.sidebar [data-view="settings"]').click();
    await page.getByTestId('hub-add-provider').waitFor();
    await page.getByTestId('hub-add-provider').click();
    await page.getByTestId('hub-connection-mode').selectOption('manual');
    await page.getByTestId('hub-field-name').fill('本地配置验收');
    await page.getByTestId('hub-field-base').fill(`${origin}/v1`);
    await page.getByTestId('hub-field-key').fill('local-fixture-not-a-provider-key');
    await page.getByTestId('hub-new-model').fill('fixture-text');
    await page.getByTestId('hub-new-model').press('Enter');
    await page.getByTestId('hub-model-search').fill('fixture-text');
    assert.equal(await page.getByTestId('hub-model').count(), 1);
    await page.getByTestId('hub-save').click();
    await page.getByTestId('hub-message').waitFor();
    await page.reload();
    await page.locator('.sidebar [data-view="settings"]').click();
    const savedProvider = page.getByTestId('hub-nav-provider').filter({ hasText: '本地配置验收' });
    await savedProvider.last().click();
    assert.equal(await page.getByTestId('hub-field-key').inputValue(), '');
    assert.ok((await page.getByTestId('hub-field-key').getAttribute('placeholder')).includes('已保存'));
    assert.equal(await page.getByTestId('hub-model').count(), 1);
    report.checks.push('model_config_real_save_reload_masked_key');
    await layout('settings-wide'); await screenshot('settings-wide');
    for (const width of [900, 683]) {
      await page.setViewportSize({ width, height: 800 });
      await layout(`settings-${width}`); await screenshot(`settings-${width}`);
    }
    await page.locator('.sidebar [data-view="creation-home"]').click();
    if (await page.getByTestId('back-to-creation-start').isVisible()) await page.getByTestId('back-to-creation-start').click();
    await layout('home-narrow'); await screenshot('home-narrow');
    assert.equal(report.pageErrors.length, 0, report.pageErrors.join('\n'));
    assert.equal(report.blockedExternal.length, 0);
    report.ok = true;
  } finally {
    fs.writeFileSync(path.join(lab, 'ui-report.json'), JSON.stringify(report, null, 2));
    await browser.close();
  }
}
main().then(() => console.log(JSON.stringify({ ok: report.ok, checks: report.checks, layouts: report.layouts })))
  .catch(error => { console.error(error); process.exitCode = 1; });
