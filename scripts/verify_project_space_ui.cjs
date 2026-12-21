'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { chromium } = require('../desktop/electron/node_modules/playwright');
assert.ok(process.env.JIURI_PROJECT_LAB);
const lab = path.resolve(process.env.JIURI_PROJECT_LAB);
const config = JSON.parse(fs.readFileSync(path.join(lab, 'server.json'), 'utf8'));
const scriptSha256 = crypto.createHash('sha256').update(fs.readFileSync(__filename)).digest('hex');
const report = { ok: false, scriptSha256, startedAt: new Date().toISOString(), lab,
  checks: [], screenshots: [], layouts: [], pageErrors: [], failedResponses: [], externalRequests: [] };
let browser, page;
function save() { fs.writeFileSync(path.join(lab, 'project-ui-report.json'), JSON.stringify(report,null,2)); }
async function api(endpoint, body, method = body === undefined ? 'GET' : 'POST') {
  const response = await fetch(config.base+'/api/v1'+endpoint, { method, signal: AbortSignal.timeout(30000),
    headers: { Authorization: 'Bearer '+config.token, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body) });
  const value = await response.json();
  assert.ok(response.ok, endpoint+' '+response.status+' '+JSON.stringify(value)); return value;
}
async function check(name, action) {
  try { const detail=await action(); report.checks.push({name,ok:true,detail}); save(); return detail; }
  catch(error) {report.checks.push({name,ok:false,error:error.message});save();throw error;}
}
async function poll(action, label) { const end=Date.now()+25000; while(Date.now()<end) {
  const result=await action();if(result)return result;await new Promise(resolve=>setTimeout(resolve,150));
} throw Error('Timeout: '+label); }
async function capture(name) {await page.screenshot({path:path.join(lab,name),fullPage:true,animations:'disabled'});report.screenshots.push(name);}
async function space() {
  await page.locator('.sidebar [data-view="projects"]').click();
  await page.getByTestId('project-space-view').waitFor({state:'visible'});
  const back=page.getByTestId('project-back'); if(await back.isVisible())await back.click();
  await page.getByTestId('project-refresh').click();
  await poll(async()=>!(await page.getByTestId('project-refresh').isDisabled()),'list refresh');
}
async function detail(sid) { await page.getByTestId('project-detail-'+sid).click(); await page.getByTestId('project-detail').waitFor({state:'visible'}); }
async function run() {try {
  browser=await chromium.launch({executablePath:config.chrome,headless:true});
  const ctx=await browser.newContext({viewport:{width:1340,height:954},serviceWorkers:'block'});
  await ctx.route('**/*',route=>{const url=new URL(route.request().url()); if(['http:','https:'].includes(url.protocol)&&!['127.0.0.1','localhost'].includes(url.hostname)){
    report.externalRequests.push(url.origin+url.pathname);return route.abort();}return route.continue();});
  page=await ctx.newPage();page.setDefaultTimeout(20000);
  page.on('pageerror',error=>report.pageErrors.push(error.message));
  page.on('response',response=>{if(response.status()>=400)report.failedResponses.push({status:response.status(),url:response.url()});});
  const {a,b,c}=config.sessionIds;
  const original=await api('/agent/sessions/'+a);
  await page.goto(config.base,{waitUntil:'domcontentloaded'});
  await page.getByTestId('creation-workbench').waitFor();
  await check('首页进入作品空间与分类摘要',async()=>{
    const recent=page.getByTestId('recent-project-'+a);await recent.waitFor();
    await recent.click();await page.getByTestId('project-detail').waitFor({state:'visible'});
    assert.equal(await page.getByTestId('project-title').inputValue(),config.titles.a);
    await page.getByTestId('project-back').click();
    await page.getByTestId('project-list').waitFor();
    await page.getByTestId('project-'+a).waitFor();
    assert.match(await page.getByTestId('project-'+a).innerText(),/真人精剪/);
    assert.match(await page.getByTestId('project-'+b).innerText(),/短剧/);
    assert.equal(await page.getByTestId('project-'+c).count(),0);
    await capture('project-list.png');return{visible:2,archived:1};
  });
  await check('检索素材与故事标题',async()=>{
    const search=page.getByTestId('project-search');await search.fill('三秒素材');
    await poll(async()=>await page.getByTestId('project-'+a).count()===1&&await page.getByTestId('project-'+b).count()===0,'asset search');
    await search.fill('月光书签');await page.getByTestId('project-'+b).waitFor();
    await poll(async()=>await page.getByTestId('project-'+a).count()===0,'story search');
    await capture('project-search.png');await search.fill('');await page.getByTestId('project-'+a).waitFor();return true;
  });
  await check('详情聚合字幕方案任务并播放成片',async()=>{
    await detail(a);await page.getByTestId('project-assets').waitFor();
    assert.match(await page.getByTestId('project-subtitle').innerText(),/字幕 v1/);
    assert.match(await page.getByTestId('project-plan').innerText(),/方案 v1/);
    await page.getByTestId('project-output-'+config.renderTaskId+'-0').click();
    const video=page.locator('video.video-player');await video.waitFor({state:'visible'});
    await poll(async()=>video.evaluate(v=>v.readyState>=2&&v.videoWidth>0),'metadata');
    await video.evaluate(async v=>{v.muted=true;v.currentTime=0;await v.play();});
    await poll(async()=>video.evaluate(v=>v.currentTime>.1),'playback');
    report.playback=await video.evaluate(v=>({readyState:v.readyState,currentTime:v.currentTime,width:v.videoWidth,height:v.videoHeight,error:v.error?.code??null}));
    await capture('project-playback.png');await page.getByRole('button',{name:'关闭预览',exact:true}).click();return report.playback;
  });
  await check('标题CAS保存与刷新恢复',async()=>{
    await page.getByTestId('project-title').fill('亲子阅读精剪作品');
    const wait=page.waitForResponse(r=>r.request().method()==='PUT'&&r.url().endsWith('/title'));
    await page.getByTestId('project-title-save').click();const response=await wait;assert.equal(response.status(),200);
    await poll(async()=>await page.getByTestId('project-detail').innerText().then(t=>t.includes('亲子阅读精剪作品')),'renamed');
    await page.reload({waitUntil:'domcontentloaded'});await space();await detail(a);
    assert.equal(await page.getByTestId('project-title').inputValue(),'亲子阅读精剪作品');
    await capture('project-detail.png');return{title:'亲子阅读精剪作品'};
  });
  await check('归档解除选择与恢复保留作品',async()=>{
    const before=await api('/agent/sessions/'+a);
    const wait=page.waitForResponse(r=>r.request().method()==='PUT'&&r.url().endsWith('/archive'));
    await page.getByTestId('project-detail-archive').click();assert.equal((await wait).status(),200);
    await poll(async()=>page.getByTestId('project-detail-archive').innerText().then(t=>t==='恢复作品'),'archived');
    const selection=await api('/agent/selection/agent');assert.equal(selection.session_id,'');
    const after=await api('/agent/sessions/'+a);
    assert.deepEqual(after.plan,before.plan);assert.deepEqual(after.manifest,before.manifest);
    await page.getByTestId('project-detail-archive').click();
    await poll(async()=>page.getByTestId('project-detail-archive').innerText().then(t=>t==='归档作品'),'restored');
    return{selectionCleared:true,planPreserved:true,manifestPreserved:true};
  });
  await check('原会话续做不创建副本与刷新恢复',async()=>{
    const before=(await api('/agent/sessions')).count;
    await page.getByTestId('project-detail-continue').click();
    await page.getByTestId('creation-conversation').waitFor({state:'visible'});
    await poll(async()=>await page.locator('[data-testid="agent-session-id"]').count()>0||await page.locator('body').innerText().then(t=>t.includes(a)),'A session');
    assert.equal((await api('/agent/selection/agent')).session_id,a);
    assert.equal((await api('/agent/sessions')).count,before);
    await page.reload({waitUntil:'domcontentloaded'});
    await page.getByTestId('creation-workbench').waitFor();
    await poll(async()=>page.locator('body').innerText().then(t=>t.includes(a)),'restored A');
    await capture('project-resumed.png');return{sessionId:a,sessionCount:before};
  });
  await check('切换故事与归档口播恢复',async()=>{
    await space();await detail(b);await page.getByTestId('project-story').waitFor();
    assert.match(await page.getByTestId('project-story').innerText(),/月光书签/);
    await page.getByTestId('project-detail-continue').click();await page.getByTestId('creation-conversation').waitFor({state:'visible'});
    assert.equal((await api('/agent/selection/agent')).session_id,b);
    await space();await page.getByTestId('project-show-archived').click();
    await page.getByTestId('project-restore-'+c).click();
    await page.getByTestId('project-back').click();await page.getByTestId('project-'+c).waitFor();await detail(c);
    await page.getByTestId('project-speech').waitFor();assert.match(await page.getByTestId('project-speech').innerText(),/每天睡前读一页/);
    await capture('project-speech.png');return{story:b,speech:c};
  });
  await check('待确认作品可续做并禁止归档和切走',async()=>{
    await space();await detail(a);await page.getByTestId('project-detail-continue').click();
    await page.getByTestId('creation-conversation').waitFor({state:'visible'});
    const prepared=await api('/agent/sessions/'+a+'/tools/start_render',{args:{plan_revision:original.plan.revision}});
    const confirmation=prepared.result.confirmation;
    const rawArchive=await fetch(config.base+'/api/v1/projects/'+a+'/archive',{method:'PUT',headers:{Authorization:'Bearer '+config.token,'Content-Type':'application/json'},body:JSON.stringify({archived:true,revision:(await api('/projects/'+a)).index_revision})});
    assert.equal(rawArchive.status,409);const archiveDenied=await rawArchive.json();assert.equal(archiveDenied.detail.code,'E_PROJECT_BUSY');
    const selection=await api('/agent/selection/agent');
    const rawOpen=await fetch(config.base+'/api/v1/projects/'+b+'/open',{method:'PUT',headers:{Authorization:'Bearer '+config.token,'Content-Type':'application/json'},body:JSON.stringify({expected_revision:selection.revision,current_session_id:a})});
    assert.equal(rawOpen.status,409);const openDenied=await rawOpen.json();assert.equal(openDenied.detail.code,'E_PROJECT_BUSY');
    await space();await detail(a);await page.getByTestId('project-pending').waitFor();
    assert.equal(await page.getByTestId('project-detail-archive').isDisabled(),true);
    await capture('project-pending.png');
    await page.getByTestId('project-detail-continue').click();await page.getByTestId('creation-conversation').waitFor({state:'visible'});
    assert.equal((await api('/agent/selection/agent')).revision,selection.revision);
    await api('/agent/sessions/'+a+'/confirmations/'+confirmation.confirmation_id,{decision:'reject',digest:confirmation.digest});
    await page.reload({waitUntil:'domcontentloaded'});await page.getByTestId('creation-workbench').waitFor();
    return{archiveCode:archiveDenied.detail.code,openCode:openDenied.detail.code,sameBusySessionOpened:true};
  });
  await check('跨工作区续做与刷新恢复保持同一会话',async()=>{
    const created=await api('/agent/sessions',{workspace:'mix'});const mix=created.session.session_id;
    await api('/projects/'+mix+'/title',{title:'跨工作区混剪作品',revision:1},'PUT');
    const count=(await api('/agent/sessions')).count;
    await space();await page.getByTestId('project-search').fill('跨工作区混剪作品');await page.getByTestId('project-'+mix).waitFor();
    await page.getByTestId('project-continue-'+mix).click();await page.getByTestId('creation-conversation').waitFor({state:'visible'});
    assert.equal((await api('/agent/selection/mix')).session_id,mix);
    await page.reload({waitUntil:'domcontentloaded'});await page.getByTestId('creation-workbench').waitFor();
    await poll(async()=>page.locator('body').innerText().then(t=>t.includes(mix)),'mix workspace restore');
    assert.equal((await api('/agent/sessions')).count,count);
    await space();await page.getByTestId('project-search').fill('');await page.getByTestId('project-'+a).waitFor();
    await page.getByTestId('project-continue-'+a).click();await page.getByTestId('creation-conversation').waitFor({state:'visible'});
    assert.equal((await api('/agent/selection/agent')).session_id,a);
    await capture('project-cross-workspace.png');return{mixSession:mix,agentSession:a,sessionCount:count};
  });
  await check('双视口操作可达与原始文件保持',async()=>{
    for(const viewport of [{width:1340,height:954},{width:683,height:512}]){
      await page.setViewportSize(viewport);await space();const button=page.getByTestId('project-continue-'+a);
      await button.scrollIntoViewIfNeeded();await button.click({trial:true});
      const overflow=await page.getByTestId('project-space-view').evaluate(el=>el.scrollWidth>el.clientWidth+2);
      assert.equal(overflow,false);report.layouts.push({...viewport,continueReachable:true,horizontalOverflow:false});
      await capture('project-layout-'+viewport.width+'.png');
    }
    const sourceHash=crypto.createHash('sha256').update(fs.readFileSync(config.sourcePath)).digest('hex').toUpperCase();
    assert.equal(sourceHash,config.sourceSha256);assert.deepEqual((await api('/agent/sessions/'+a)).plan,original.plan);
    return{sourcePreserved:true,planPreserved:true};
  });
  assert.deepEqual(report.pageErrors,[]);assert.deepEqual(report.externalRequests,[]);assert.deepEqual(report.failedResponses,[]);
  report.ok=true;
}catch(error){report.error=error.stack||error.message;process.exitCode=1;if(page){await capture('project-failure.png').catch(()=>{});fs.writeFileSync(path.join(lab,'project-failure.txt'),await page.locator('body').innerText().catch(()=>''));}}
finally{report.finishedAt=new Date().toISOString();save();if(browser)await browser.close();console.log(JSON.stringify({ok:report.ok,checks:report.checks.map(({name,ok,error})=>({name,ok,error})),error:report.error?.split('\n')[0]}));}}
run();
