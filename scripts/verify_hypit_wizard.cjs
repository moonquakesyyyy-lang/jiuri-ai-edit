'use strict';
/** 真实六步向导验收：仅原生桌面/正式API导入，UI亲自提交，禁止草稿及quick替代。 */
const {_electron}=require('../desktop/electron/node_modules/playwright');
const fs=require('node:fs');
const assert=require('node:assert/strict');
const path=require('node:path');
const exe=process.env.JIURI_VERIFY_EXE;
const data=process.env.JIURI_VERIFY_DATA;
const assets=JSON.parse(process.env.JIURI_VERIFY_ASSETS || '[]');
const reference=process.env.JIURI_VERIFY_REFERENCE;
const output=process.env.JIURI_VERIFY_OUTPUT || 'D:/hypit-lab/r20-wizard-out';
const reportPath=process.env.JIURI_VERIFY_REPORT || 'D:/hypit-lab/r20-wizard.json';
const template=process.env.JIURI_VERIFY_TEMPLATE || 'koubo';
const report={ok:false,exe,data,template,steps:[]};
let app;
(async()=>{
 try {
  assert.ok(exe && data && assets.length);
  const env={...process.env,JIURI_UPDATE_DISABLE:'1',BCH_AUTO_BROWSER:'0',JR_NO_BROWSER:'1'};
  delete env.ELECTRON_RUN_AS_NODE;
  app=await _electron.launch({executablePath:exe,args:[`--data-dir=${data}`],env,timeout:90000});
  let page=await app.firstWindow();
  await page.waitForFunction(()=>window.__JIURI_BOOTSTRAP__?.sessionToken,{timeout:90000});
  const api=async(route,body)=>page.evaluate(async({route,body})=>{
    const response=await fetch('/api/v1'+route,{method:body?'POST':'GET',headers:{'Content-Type':'application/json',Authorization:'Bearer '+window.__JIURI_BOOTSTRAP__.sessionToken},...(body?{body:JSON.stringify(body)}:{})});
    if(!response.ok) throw new Error('HTTP '+response.status+' '+route);
    return response.json();
  },{route,body});
  for(let i=0;i<90;i++){
    if((await api('/legacy/status')).ready) break;
    if(i===89) throw new Error('legacy not ready');
    await page.waitForTimeout(1000);
  }
  const imported=await api('/assets/import',{paths:assets});
  const ids=imported.assets.map(a=>a.asset_id||a.id);
  let ref=null;
  if(reference){const r=await api('/assets/import',{paths:[reference]});ref=r.assets[0].asset_id||r.assets[0].id;}
  // 刷新让界面按正式资产列表加载；不修改Pinia或伪造组件状态。
  await page.reload();
  await page.waitForFunction(()=>window.__JIURI_BOOTSTRAP__?.sessionToken && window.__JIURI_NATIVE_DROP__,{timeout:90000});
  // 按桌面真实拖放入口更新资产列表；应用未在刷新时自动载入历史素材。
  await page.evaluate(async paths=>window.__JIURI_NATIVE_DROP__(paths),[...assets,...(reference?[reference]:[])]);
  await page.locator('button.nav-item').filter({hasText:'爆款复刻'}).click();
  await page.getByTestId('hypit-wizard').waitFor();
  const next=async(step)=>{await page.getByTestId('hypit-step-'+step).waitFor();report.steps.push(step);await page.getByTestId('hypit-next').click();};
  if(ref) await page.getByTestId('hypit-reference-select').selectOption(ref);
  await next('reference');
  await page.getByTestId('hypit-template-'+template).click();
  await next('template');
  for(const id of ids) await page.getByTestId('hypit-asset-'+id).click();
  await next('assets');
  const values={TITLE:'六步界面实机验收',SUBTITLE:'原生素材与参考节奏',KICKER:'九日AI剪辑',FOOTNOTE:'本地渲染',ROW1:'第一镜',ROW2:'第二镜',ROW3:'第三镜',QUESTION:'参考节奏能否真实入片？',ANSWER:'检查画面与原声',LOCATION:'本地测试'};
  for(const field of await page.locator('input[data-testid^="hypit-replace-"], textarea[data-testid^="hypit-replace-"]').all()) {
    const key=(await field.getAttribute('data-testid')).replace('hypit-replace-','');
    await field.fill(values[key] || '实机内容');
  }
  await next('replace');
  await page.getByTestId('hypit-step-preview').waitFor();
  // 使用真实输出目录输入框，不向请求体注入脚本。
  await page.getByTestId('hypit-output-dir').fill(output);
  report.steps.push('preview');
  const submitted=page.waitForResponse(r=>r.url().endsWith('/api/v1/tasks') && r.request().method()==='POST',{timeout:30000});
  await page.getByTestId('hypit-next').click();
  const response=await submitted;
  const payload=response.request().postDataJSON();
  assert.equal(payload.type,'hypit_replicate');
  assert.deepEqual(payload.inputs.asset_ids,ids);
  assert.equal(payload.inputs.reference_asset_id,ref);
  assert.ok(!payload.inputs.hypit.draft_bundle);
  assert.equal(payload.inputs.hypit.template_id,template);
  assert.equal(response.status(),201);
  const created=await response.json();
  report.task_id=created.task_id;report.request=payload;
  await page.getByTestId('hypit-step-result').waitFor();report.steps.push('result');
  for(let i=0;i<600;i++){
    const task=await api('/tasks/'+created.task_id);
    if(['succeeded','failed','cancelled'].includes(task.state)){
      report.task={task_id:task.task_id,state:task.state,error:task.error,result:task.result};
      if(report.task.result) delete report.task.result.output_media_urls;
      break;
    }
    await page.waitForTimeout(1000);
  }
  assert.equal(report.task?.state,'succeeded',JSON.stringify(report.task));
  assert.ok(report.task.result.output_files.length);
  assert.ok(report.task.result.output_files.every(f=>fs.existsSync(f)));
  assert.ok(report.task.result.summary.native_video);
  report.ok=true;
  console.log(JSON.stringify({ok:true,task_id:report.task_id,steps:report.steps,files:report.task.result.output_files}));
 } catch(err){report.error=err.message;throw err;}
 finally{fs.mkdirSync(path.dirname(reportPath),{recursive:true});fs.writeFileSync(reportPath,JSON.stringify(report,null,2));if(app) await app.close();}
})().catch(err=>{console.error(err.message);process.exitCode=1;});
