'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('../desktop/electron/node_modules/playwright');

const lab = path.resolve(process.env.JIURI_CANVAS_LAB);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const report = { ok: false, checks: [], pageErrors: [], blockedExternal: [], screenshots: [], skillStateReadbacks: [] };
const origin = new URL(config.base).origin;
const chrome = ['C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe'].find(candidate => fs.existsSync(candidate));
const storyContent = title => ({ schema_version: 1, title, synopsis: '图书阅读', audience: '学生', purpose: '推广',
  style: '自然', script: '翻开这本书。', episodes: [], characters: [], scenes: [], shots: [] });
const speechContent = title => ({ schema_version: 1, title, script: '翻开这本书。', character_source: '',
  segments: [{ segment_id: 'recovery-speech', order: 0, text: '翻开这本书。' }] });

async function request(url, body) {
  const response = await fetch(`${config.base}${url}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { Authorization: `Bearer ${config.token}`, 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const data = await response.json();
  assert.ok(response.ok, JSON.stringify(data));
  return data;
}
const toolsPath = `/api/v1/agent/sessions/${config.sessionId}/tools/`;
const tool = async (name, args) => (await request(`${toolsPath}${name}`, { args })).result;

async function main() {
  const seedId = `recovery-${Date.now()}`;
  let snapshot = await request(`/api/v1/agent/sessions/${config.sessionId}`);
  const storyBase = snapshot.story_draft?.revision || 0;
  const story = (await tool(storyBase ? 'update_story_draft' : 'prepare_story_draft', {
    content: storyContent('已保存故事'), base_revision: storyBase, client_request_id: `${seedId}-story`,
  })).story_draft;
  const speech = (await tool(snapshot.speech_draft ? 'update_speech_draft' : 'prepare_speech_draft', {
    content: speechContent('已保存口播'), base_revision: snapshot.speech_draft?.revision || 0,
    client_request_id: `${seedId}-speech`,
  })).speech_draft;
  const subtitle = (await tool('save_subtitle_draft', {
    asset_id: config.assetId, cues: [{ cue_id: 'recovery-cue', start: 0, end: 2, text: '已保存字幕' }],
    base_revision: snapshot.subtitle_draft?.revision || 0, client_request_id: `${seedId}-subtitle`,
  })).subtitle_draft;
  const browser = await chromium.launch({ executablePath: chrome, headless: true });
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    await context.route('**/*', route => {
      const target = new URL(route.request().url());
      if (target.origin !== origin && !['blob:', 'data:'].includes(target.protocol)) {
        report.blockedExternal.push(target.origin);
        return route.abort();
      }
      return route.continue();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    page.on('pageerror', error => report.pageErrors.push(error.message));
    page.on('response', async response => {
      if (!/\/api\/v1\/agent\/skills\/[^/]+\/state$/.test(response.url())) return;
      try { report.skillStateReadbacks.push({ status: response.status(), body: await response.json() }); } catch { /* invalid response is asserted via API readback */ }
    });
    const openWorkspace = async testId => {
      if (await page.locator('[data-testid="show-agent-plan"]').count()) {
        await page.locator('[data-testid="show-agent-plan"]:visible').waitFor();
      } else {
        await page.goto(config.base);
        if (await page.locator('[data-view="creation-home"]').count()) {
          await page.locator('[data-view="creation-home"]').click();
        }
        if (await page.locator('[data-testid="continue-session"]:visible').count()) {
          await page.locator('[data-testid="continue-session"]:visible').last().click();
        }
      }
      await page.getByTestId(testId).click();
    };
    await page.goto(config.base);
    await page.getByTestId('continue-session').click();
    const changes = await request(`/api/v1/agent/sessions/${config.sessionId}/runs/canvas-undo/changes`);
    const change = changes.changes.find(item => item.kind === 'plan' && item.reversible);
    if (change) {
      await page.locator('[data-testid="run-change-undo"]:enabled').first().click();
      await page.waitForFunction(() => [...document.querySelectorAll('[data-testid="run-change-undo"]')]
        .every(button => button.disabled));
      const undone = await request(`/api/v1/agent/sessions/${config.sessionId}`);
      const restored = (await request(`/api/v1/agent/sessions/${config.sessionId}/plans/${change.before_revision}`)).plan;
      assert.equal(undone.plan.revision, change.after_revision + 1);
      assert.equal(undone.plan.shots[0].source_start_seconds, restored.shots[0].source_start_seconds);
      assert.equal(undone.plan.shots[0].source_end_seconds, restored.shots[0].source_end_seconds);
      report.checks.push('run change: explicit undo created a new revision and restored shot timing');
    }
    const verifyDraft = async ({ open, field, save, error, name, revision, update, content, read }) => {
      await openWorkspace(open);
      await page.getByTestId(field).fill(`${name}本地未保存`);
      const stored = await page.evaluate(() => JSON.parse(localStorage.getItem('jiuri_workspace_drafts_v1')));
      assert.ok(Object.values(stored.records).some(record => record.scope === config.sessionId && record.baseRevision === revision));
      await update();
      await openWorkspace(open);
      assert.equal(await page.getByTestId(field).inputValue(), `${name}本地未保存`);
      await page.getByTestId(save).click();
      await page.getByTestId(error).waitFor();
      assert.equal(await page.getByTestId(field).inputValue(), `${name}本地未保存`);
      assert.equal(content(await read()), `${name}远端新版本`);
      const file = path.join(lab, `recovery-${name}.png`);
      await page.screenshot({ path: file, fullPage: true });
      report.screenshots.push(file);
      report.checks.push(`${name}: refresh preserved input, stale revision rejected, remote content retained`);
    };
    await verifyDraft({ open: 'show-story-draft', field: 'story-title', save: 'story-save', error: 'story-error',
      name: '故事', revision: story.revision,
      update: () => tool('update_story_draft', { content: storyContent('故事远端新版本'), base_revision: story.revision, client_request_id: `${seedId}-story-remote` }),
      read: async () => (await tool('get_story_draft', {})).story_draft, content: value => value.content.title });
    await verifyDraft({ open: 'show-speech-workspace', field: 'speech-draft-title', save: 'speech-draft-save', error: 'speech-draft-error',
      name: '口播', revision: speech.revision,
      update: () => tool('update_speech_draft', { content: speechContent('口播远端新版本'), base_revision: speech.revision, client_request_id: `${seedId}-speech-remote` }),
      read: async () => (await tool('get_speech_draft', {})).speech_draft, content: value => value.title });
    await verifyDraft({ open: 'show-subtitle-workspace', field: 'subtitle-cue-text', save: 'subtitle-save', error: 'subtitle-error',
      name: '字幕', revision: subtitle.revision,
      update: () => tool('save_subtitle_draft', { asset_id: config.assetId, cues: [{ cue_id: 'recovery-cue', start: 0, end: 2, text: '字幕远端新版本' }],
        base_revision: subtitle.revision, client_request_id: `${seedId}-subtitle-remote` }),
      read: async () => (await tool('get_subtitle_draft', {})).subtitle_draft, content: value => value.cues[0].text });

    await openWorkspace('show-sentence-workspace');
    await page.getByTestId('sentence-asset').selectOption(config.assetId);
    const localSrt = '1\n00:00:00,000 --> 00:00:02,000\n刷新后继续按句整理';
    await page.getByTestId('sentence-srt-text').fill(localSrt);
    await openWorkspace('show-sentence-workspace');
    assert.equal(await page.getByTestId('sentence-srt-text').inputValue(), localSrt);
    report.checks.push('sentence: unsaved SRT restored after actual page reload');

    await openWorkspace('show-precut-workspace');
    await page.getByTestId('precut-asset').selectOption(config.assetId);
    await page.getByTestId('precut-noise').fill('-42');
    await openWorkspace('show-precut-workspace');
    assert.equal(await page.getByTestId('precut-asset').inputValue(), config.assetId);
    assert.equal(await page.getByTestId('precut-noise').inputValue(), '-42');
    report.checks.push('precut: material and detection settings restored before any detection job');

    await page.locator('.sidebar [data-view="settings"]').click();
    await page.getByTestId('skill-settings').locator('summary').click();
    await page.getByTestId('skill-create').click();
    await page.getByLabel('技能名称', { exact: true }).fill(`浏览器版本验收-${seedId}`);
    await page.getByLabel('技能指引', { exact: true }).fill('按图书素材的章节顺序剪辑。');
    await page.getByRole('button', { name: '保存新版本', exact: true }).click();
    await page.getByRole('button', { name: '启用技能', exact: true }).waitFor();
    await page.getByRole('button', { name: '启用技能', exact: true }).click();
    await page.waitForFunction(() => document.querySelector('[data-testid="skill-panel"]')?.textContent?.includes('生效 v1 · 最新 v1 · 已启用'));
    await page.getByRole('button', { name: '停用技能', exact: true }).waitFor();
    await page.getByLabel('技能指引', { exact: true }).fill('按场景节奏整理素材，再核对章节顺序。');
    await page.getByRole('button', { name: '保存新版本', exact: true }).click();
    await page.getByLabel('查看技能版本').selectOption('2');
    await page.getByRole('button', { name: '设为生效版本', exact: true }).click();
    await page.waitForFunction(() => document.querySelector('[data-testid="skill-panel"]')?.textContent?.includes('生效 v2 · 最新 v2 · 已启用'));
    await page.getByLabel('查看技能版本').selectOption('1');
    await page.getByRole('button', { name: '回滚到此版本', exact: true }).click();
    await page.waitForFunction(() => document.querySelector('[data-testid="skill-panel"]')?.textContent?.includes('生效 v1 · 最新 v2 · 已启用'));
    const listing = await request('/api/v1/agent/skills');
    const skill = listing.skills.find(item => item.active.title === `浏览器版本验收-${seedId}`);
    assert.equal(skill.latest_revision, 2);
    assert.equal(skill.active_revision, 1);
    assert.equal(skill.enabled, true);
    assert.deepEqual(report.skillStateReadbacks.map(item => [item.status, item.body.active_revision]), [[200, 1], [200, 2], [200, 1]]);
    assert.equal((await request(`/api/v1/agent/skills/${encodeURIComponent(skill.skill_id)}/versions/1`)).content,
      '按图书素材的章节顺序剪辑。');
    report.checks.push('skills: create, enable, save immutable v2, activate, rollback v1 with HTTP readback');
    await page.getByLabel('运行记录会话编号').fill(config.sessionId);
    await page.getByRole('button', { name: '读取运行版本', exact: true }).click();
    await page.getByTestId('skill-run-canvas-undo').waitFor();
    assert.ok((await page.getByTestId('skill-run-canvas-undo').textContent()).includes('验收剪辑技能 v1'));
    report.checks.push('skills: run-pinned versions visible in settings');
    await page.screenshot({ path: path.join(lab, 'skill-versions.png'), fullPage: true });
    report.screenshots.push(path.join(lab, 'skill-versions.png'));
    assert.equal(report.pageErrors.length, 0, report.pageErrors.join('\n'));
    assert.equal(report.blockedExternal.length, 0);
    report.ok = true;
  } finally {
    fs.writeFileSync(path.join(lab, 'recovery-ui-report.json'), JSON.stringify(report, null, 2));
    await browser.close();
  }
}
main().then(() => console.log(JSON.stringify(report))).catch(error => { console.error(error); process.exitCode = 1; });
