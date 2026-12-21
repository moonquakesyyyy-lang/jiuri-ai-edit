'use strict';
const {_electron} = require('../desktop/electron/node_modules/playwright');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const requiredPath = name => {
  assert.ok(process.env[name], name + ' is required');
  return path.resolve(process.env[name]);
};
const lab = requiredPath('JIURI_VERIFY_LAB');
const previous = requiredPath('JIURI_VERIFY_PREVIOUS');
const executablePath = requiredPath('JIURI_APP_EXE');
const python = process.env.JIURI_VERIFY_PYTHON || process.env.JIURI_PYTHON || 'python';
const baseline = JSON.parse(fs.readFileSync(path.join(previous, 'package-flow.json'), 'utf8'));
assert.equal(baseline.ok, true);
assert.equal(baseline.paidCalls, 0);
assert.equal(baseline.agentTasks.length, 2);
assert.equal(new Set(baseline.agentTasks.map(task => task.task_id)).size, 2);
assert.equal(new Set(baseline.agentTasks.map(task => task.client_request_id)).size, 2);
assert.ok(fs.statSync(executablePath).isFile());
assert.ok(!fs.existsSync(lab), 'Use a new evidence directory');
const separate = (left, right) => left !== right && !left.startsWith(right + path.sep) && !right.startsWith(left + path.sep);
assert.ok(separate(lab.toLowerCase(), previous.toLowerCase()), 'Use separate evidence roots');
fs.mkdirSync(lab, {recursive: true});
const dataDir = path.join(lab, 'data');
const originalDb = path.join(previous, 'data', 'tasks.db');
const copiedDb = path.join(dataDir, 'tasks.db');
const sha256 = file => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const originalDbSha256 = sha256(originalDb);
const report = {ok: false, paidCalls: 0, executablePath, previous, dataDir, originalDb,
  originalDbSha256, errors: [], network: [], observeRequests: 0, taskSubmissionRequests: 0,
  modelRequests: 0, launches: [], screenshots: []};
let app;
let page;

const prepareDatabase = String.raw`
import hashlib, json, sqlite3, sys
from pathlib import Path
data=json.load(sys.stdin)
lab=Path(data['lab']).resolve(strict=True)
db=Path(data['db']).resolve(strict=True)
original=Path(data['originalDb']).resolve(strict=True)
assert db == lab/'data'/'tasks.db' and db.is_relative_to(lab) and db != original
assert not db.samefile(original)
ids=data['taskIds']; sid=data['sessionId']
assert len(ids)==len(set(ids))==2
conn=sqlite3.connect(str(db)); conn.row_factory=sqlite3.Row
def counts():
    return {name:conn.execute('SELECT COUNT(*) FROM '+name).fetchone()[0] for name in
            ('tasks','agent_submission_intents','agent_session_events','agent_session_messages')}
def tasks():
    return [dict(row) for row in conn.execute('SELECT task_id,client_request_id,state FROM tasks ORDER BY task_id')]
before=counts(); tasks_before=tasks()
events=[]
for row in conn.execute('SELECT seq,payload FROM agent_session_events WHERE session_id=? AND event_type=?',
                        (sid,'execution_result')):
    payload=json.loads(row['payload'])
    if payload.get('task_id') in ids:
        events.append({'seq':row['seq'],'payload':payload})
assert len(events)==2 and {event['payload']['task_id'] for event in events}==set(ids)
messages=[]
for event in events:
    text=event['payload']['text']
    found=[dict(row) for row in conn.execute('SELECT message_id,text FROM agent_session_messages '
          'WHERE session_id=? AND role=? AND text=?',(sid,'assistant',text))]
    assert len(found)==1
    messages.extend(found)
conn.execute('BEGIN IMMEDIATE')
try:
    for event in events:
        deleted=conn.execute('DELETE FROM agent_session_events WHERE session_id=? AND seq=? AND event_type=?',
                             (sid,event['seq'],'execution_result')).rowcount
        assert deleted==1
    for message in messages:
        deleted=conn.execute('DELETE FROM agent_session_messages WHERE session_id=? AND message_id=? '
                             'AND role=? AND text=?',(sid,message['message_id'],'assistant',message['text'])).rowcount
        assert deleted==1
    conn.commit()
except BaseException:
    conn.rollback(); raise
after=counts(); tasks_after=tasks()
assert tasks_after==tasks_before
assert after['tasks']==before['tasks'] and after['agent_submission_intents']==before['agent_submission_intents']
assert before['agent_session_events']-after['agent_session_events']==2
assert before['agent_session_messages']-after['agent_session_messages']==2
assert not list(conn.execute('SELECT 1 FROM agent_session_events WHERE session_id=? AND event_type=?',
                            (sid,'execution_result')))
print(json.dumps({'database':str(db),'originalDatabase':str(original),'before':before,'after':after,
                  'taskIds':ids,'tasksBefore':tasks_before,'tasksAfter':tasks_after,
                  'removedEvents':events,'removedMessages':messages},ensure_ascii=False))
conn.close()
`;

async function api(route) {
  return page.evaluate(async route => {
    const boot = window.__JIURI_BOOTSTRAP__;
    const response = await fetch(boot.apiBaseUrl + '/api/v1' + route,
      {headers: {Authorization: 'Bearer ' + boot.sessionToken}});
    if (!response.ok) throw new Error(route + ': ' + response.status);
    return response.json();
  }, route);
}

async function launchAndVerify(index) {
  const env = {...process.env, JIURI_UPDATE_DISABLE: '1', JIURI_SHELL_HEADLESS: '1',
    ELECTRON_DISABLE_CRASH_REPORTER: '1'};
  delete env.ELECTRON_RUN_AS_NODE;
  delete env.JIURI_NO_LEGACY;
  app = await _electron.launch({executablePath, args: ['--data-dir=' + dataDir],
    cwd: path.dirname(executablePath), env, timeout: 90000});
  page = await app.firstWindow({timeout: 90000});
  page.setDefaultTimeout(30000);
  page.on('pageerror', error => report.errors.push(error.message));
  page.on('request', request => {
    if (request.method() !== 'POST') return;
    const pathname = new URL(request.url()).pathname;
    if (pathname.endsWith('/tools/observe_execution')) report.observeRequests += 1;
    if (pathname === '/api/v1/tasks' || /\/tools\/(render_preview|start_render)$/.test(pathname) ||
      /\/confirmations\//.test(pathname)) report.taskSubmissionRequests += 1;
    if (/\/(video\/gen|ai\/chat)$/.test(pathname)) report.modelRequests += 1;
  });
  await page.route('**/*', route => {
    const host = new URL(route.request().url()).hostname;
    if (['127.0.0.1', 'localhost'].includes(host)) return route.continue();
    report.network.push(host);
    return route.abort();
  });
  await page.waitForFunction(() => window.__JIURI_BOOTSTRAP__?.sessionToken);
  await page.locator('[data-view="agent-chat"]').click();
  await page.waitForFunction(() => document.querySelectorAll('[data-testid="execution-result"]').length === 2,
    null, {timeout: 60000});
  const sid = baseline.agent.session.session_id;
  const selected = await api('/agent/selection/agent');
  assert.equal(selected.session_id, sid);
  const snapshot = await api('/agent/sessions/' + sid);
  assert.equal(snapshot.plan.revision, baseline.agent.plan.revision);
  assert.equal(snapshot.plan.revision, 3);
  assert.equal(snapshot.plan.generated_by, 'manual');
  assert.deepEqual(snapshot.plan.shots, baseline.agent.plan.shots);
  assert.deepEqual(snapshot.plan.options, baseline.agent.plan.options);
  assert.equal(snapshot.plan.shots[0].source_start_seconds, 0.5);
  assert.equal(snapshot.plan.shots[0].source_end_seconds, 2.5);
  assert.equal(snapshot.plan.options.width, 320);
  assert.equal(snapshot.plan.options.height, 256);
  assert.equal(snapshot.session.output_dir, baseline.savedSystem.output_dir);
  assert.deepEqual(snapshot.session.task_binding, baseline.agent.session.task_binding);
  const tasks = (await api('/tasks')).tasks;
  assert.equal(tasks.length, report.prepared.after.tasks);
  assert.deepEqual(tasks.map(task => ({task_id: task.task_id, client_request_id: task.client_request_id,
    state: task.state})).sort((left, right) => left.task_id.localeCompare(right.task_id)), report.prepared.tasksAfter);
  const results = (await api('/agent/sessions/' + sid + '/events?after_seq=0&limit=1000')).events
    .filter(event => event.type === 'execution_result');
  assert.equal(results.length, 2);
  assert.deepEqual(results.map(event => event.payload.task_id).sort(),
    baseline.agentTasks.map(task => task.task_id).sort());
  const messages = (await api('/agent/sessions/' + sid + '/messages?limit=500')).messages;
  const checks = [];
  for (const original of baseline.agentTasks) {
    const task = await api('/tasks/' + original.task_id);
    assert.equal(task.state, 'succeeded');
    assert.equal(task.client_request_id, original.client_request_id);
    assert.deepEqual(task.result.output_files, original.result.output_files);
    assert.equal(tasks.filter(item => item.client_request_id === original.client_request_id).length, 1);
    const matching = results.filter(event => event.payload.task_id === original.task_id);
    assert.equal(matching.length, 1);
    const result = matching[0];
    assert.equal(messages.filter(message => message.role === 'assistant' && message.text === result.payload.text).length, 1);
    checks.push({taskId: original.task_id, clientRequestId: original.client_request_id,
      resultSeq: result.seq, kind: result.payload.kind, messageCount: 1,
      files: result.payload.files.map(file => ({...file, sha256: sha256(file.path)}))});
  }
  const playback = [];
  for (let resultIndex = 0; resultIndex < 2; resultIndex++) {
    const card = page.getByTestId('execution-result').nth(resultIndex);
    await card.scrollIntoViewIfNeeded();
    await card.getByTestId('result-preview').click();
    await page.waitForFunction(() => [...document.querySelectorAll('[role="dialog"] video')]
      .some(video => video.readyState >= 2 && video.videoWidth > 0));
    const media = await page.locator('[role="dialog"] video').evaluate(video => ({
      width: video.videoWidth, height: video.videoHeight, duration: video.duration}));
    assert.equal(media.width, 320);
    assert.equal(media.height, 256);
    assert.ok(Math.abs(media.duration - 2) < 0.15);
    playback.push(media);
    const screenshot = 'startup-' + index + '-result-' + resultIndex + '.png';
    await page.screenshot({path: path.join(lab, screenshot)});
    report.screenshots.push(screenshot);
    await page.getByRole('button', {name: '关闭预览', exact: true}).click();
  }
  const state = {index, sessionId: sid, revision: snapshot.plan.revision,
    outputDir: snapshot.session.output_dir, tasks: checks, resultEvents: results,
    messages, totalTasks: tasks.length, playback};
  if (report.launches.length) {
    assert.deepEqual(state.resultEvents, report.launches[0].resultEvents);
    assert.deepEqual(state.messages, report.launches[0].messages);
  }
  report.launches.push(state);
  await app.close();
  app = null;
  page = null;
}

(async () => {
  try {
    fs.cpSync(path.join(previous, 'data'), dataDir, {recursive: true, errorOnExist: true,
      force: false, filter: source => {
        assert.ok(!fs.lstatSync(source).isSymbolicLink(), 'Test data must not contain links');
        return true;
      }});
    report.prepared = JSON.parse(execFileSync(python, ['-X', 'utf8', '-c', prepareDatabase], {
      input: JSON.stringify({lab, db: copiedDb, originalDb,
        sessionId: baseline.agent.session.session_id,
        taskIds: baseline.agentTasks.map(task => task.task_id)}), encoding: 'utf8',
      windowsHide: true, maxBuffer: 1024 * 1024}));
    assert.equal(sha256(originalDb), originalDbSha256);
    await launchAndVerify(1);
    await launchAndVerify(2);
    assert.equal(report.observeRequests, 0);
    assert.equal(report.taskSubmissionRequests, 0);
    assert.equal(report.modelRequests, 0);
    assert.deepEqual(report.errors, []);
    assert.deepEqual(report.network, []);
    report.originalDbSha256After = sha256(originalDb);
    assert.equal(report.originalDbSha256After, originalDbSha256);
    report.ok = true;
  } catch (error) {
    report.error = error.stack;
    if (page) {
      report.body = await page.locator('body').innerText().catch(() => '');
      await page.screenshot({path: path.join(lab, 'startup-recovery-failure.png')}).catch(() => {});
    }
    throw error;
  } finally {
    if (app) await app.close().catch(() => {});
    report.originalDbSha256After = sha256(originalDb);
    report.originalDatabasePreserved = report.originalDbSha256After === originalDbSha256;
    fs.writeFileSync(path.join(lab, 'package-startup-recovery.json'), JSON.stringify(report, null, 2));
  }
})().then(() => console.log(JSON.stringify({ok: true, launches: report.launches.length,
  restoredTasks: report.launches[0].tasks.length, observeRequests: 0, paidCalls: 0})))
  .catch(error => {console.error(error.stack); process.exitCode = 1;});
