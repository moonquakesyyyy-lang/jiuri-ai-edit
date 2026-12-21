"""原生 Hypit 素材准备：参考切点→透明的顺序映射→只做标准化中间片。

最终视频、版式、音轨由 Hypit 渲染；本模块不发布成片，不调用模型服务。
"""
from pathlib import Path
import json
from .. import errors
from .ffmpeg import EngineError
from .shots import detect_shots
from .mix import render_plan


def plan_materials(assets, detection, limit):
    if not assets or len(assets)>32:
        raise EngineError(errors.E_VALIDATION, '原生复刻需要1至32个视频素材')
    if detection is not None:
        duration=min(float(detection['duration']),limit)
        spans=[(float(s['start']),min(float(s['end']),duration)) for s in detection['shots'] if float(s['start'])<duration]
    else:
        total=sum(float(a['duration']) for a in assets)
        duration=min(total,limit)
        spans=[]
        cursor=0.0
        for asset in assets:
            end=cursor+float(asset['duration'])*duration/total
            spans.append((cursor,end))
            cursor=end
    # 少镜多素材时细分最长一镜，让所有被选择的素材都有实际使用位。
    while len(spans)<len(assets):
        i=max(range(len(spans)),key=lambda k:spans[k][1]-spans[k][0])
        a,b=spans[i]; spans[i:i+1]=[(a,(a+b)/2),((a+b)/2,b)]
    plan=[]
    cursors={a['asset_id']:0.0 for a in assets}
    for i,(a,b) in enumerate(spans):
        asset=assets[i%len(assets)]
        length=round(b-a,3)
        if length<0.1 or float(asset['duration'])+0.04<length:
            raise EngineError(errors.E_VALIDATION,'素材不足以覆盖参考镜头时长；请调整素材或手动分镜',str(asset.get('name') or asset['asset_id']))
        start=cursors[asset['asset_id']]
        if start+length>float(asset['duration'])+0.04:
            start=0.0
        cursors[asset['asset_id']]=round(start+length,3)
        plan.append({'asset_id':asset['asset_id'],'start':start,'duration':length,'zoom':False,'fade_in':0.0,
                     'reference_start_seconds':round(a,3),'reference_end_seconds':round(b,3)})
    return plan


def prepare(ctx,request,payload):
    ctx.emit('hypit-validate',2,'本地分析参考节奏并准备原生素材')
    assets=[]
    for aid in request['inputs']['asset_ids']:
        asset=dict(ctx.assets.require(aid)); asset['asset_id']=aid
        assets.append(asset)
    ref_id=request['inputs'].get('reference_asset_id')
    detection=None
    if ref_id:
        ref=ctx.assets.require(ref_id)
        detection=detect_shots(ctx.runner,ref['path'],float(ref['duration']))
        ctx.log('[Hypit] 参考节奏检测：'+detection['method']+'；'+detection['note'])
    limit=min(120.0,max(0.1,float(request['options'].get('target_duration_seconds') or 30)))
    plan=plan_materials(assets,detection,limit)
    options={**request['options'],'width':1080,'height':1920,'fps':30}
    work=Path(ctx.work_dir)/ctx.task_id/'hypit-native'
    source=work/'source.mp4'
    stats=render_plan(ctx,plan,options,work/'segments',source,
                      on_progress=lambda f,msg='':ctx.emit('hypit-validate',2+6*f,msg),label='原生素材准备：')
    if source.stat().st_size>64*1024*1024:
        raise EngineError(errors.E_VALIDATION,'标准化素材超过本地安全配额64MB，请缩短时长')
    evidence={'schema_version':1,'method':detection['method'] if detection else 'selected-order',
              'note':detection['note'] if detection else '无参考片，按素材选择顺序',
              'mapping_mode':'selected-order-round-robin','semantic_matching':False,
              'source_asset_ids':request['inputs']['asset_ids'],'reference_asset_id':ref_id,
              'shots':plan,'duration':stats['duration'],'width':1080,'height':1920,'fps':30}
    (work/'plan.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding='utf-8')
    ctx.log('[Hypit] 原生素材：参考节奏检测，按选择顺序循环映射；保留原声，不做视觉语义匹配')
    # 参考已经参与切点计划，素材已全部进入标准化中间片；最终消费由原生引擎完成。
    return {**payload,'asset_paths':[str(source)],'reference_path':''},evidence
