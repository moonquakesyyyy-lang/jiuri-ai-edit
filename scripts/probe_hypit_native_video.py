"""仅离线CLI探针：原生视频Normalize→visual:Clip→html:Video，未接入生产门禁。"""
from pathlib import Path
import configparser
import json
import subprocess

LAB = Path('D:/hypit-lab/native-probe')
LAB.mkdir(parents=True, exist_ok=True)
(LAB/'package.json').write_text(json.dumps({'name':'jiuri-native-probe','private':True,'hypit':{'project':True}}), encoding='utf-8')
ffmpeg=Path('D:/hypit-lab/r20-desktop/resources/backend/legacy/tools/ffmpeg/ffmpeg.exe')
subprocess.run([str(ffmpeg),'-v','error','-y','-f','lavfi','-i','color=c=red:s=160x284:r=10:d=2','-f','lavfi','-i','color=c=blue:s=160x284:r=10:d=4','-filter_complex','[0:v][1:v]concat=n=2:v=1:a=0[v]','-map','[v]','-c:v','libx264','-pix_fmt','yuv420p',str(LAB/'input.mp4')], check=True, timeout=30)
(LAB/'main.svml').write_text('''<?svml using="@hypit/markup@1"?>
<svml>
 <import as="time" from="@hypit/timeline-author@1"/>
 <import as="space" from="@hypit/spatial@1"/>
 <import as="media" from="@hypit/media@1"/>
 <import as="op" from="@hypit/media-operations@1"/>
 <import as="visual" from="@hypit/visual-track@1"/>
 <import as="film" from="@hypit/film@1"/>
 <import as="html" from="@hypit/html-video@1"/>
 <import as="style" source="./main.svs"/>
 <time:Clock id="clock" frame-rate="30"/>
 <time:Timeline id="timeline" clock={clock} end="6s"/>
 <space:Canvas id="canvas" width="1080" height="1920"/>
 <space:Frame id="full" within={canvas.bounds} left="0px" top="0px" right="1080px" bottom="1920px"/>
 <media:Video id="source" src="./input.mp4"/>
 <op:Normalize id="prepared" source={source} video="primary-moving" audio="none" span-authority="video" clock={clock}/>
 <visual:Track id="picture" timeline={timeline.timeline}>
  <visual:Clip media={prepared.media} during={timeline.window} frame={full} z="10" fit="contain"/>
 </visual:Track>
 <film:Film id="main" canvas={canvas.canvas} timeline={timeline.timeline} appearance={style.film.main}>
  <film:Track source={picture.visual}/>
 </film:Film>
 <html:Video id="final" composition={main.composition} timeline={timeline.timeline}/>
</svml>
''', encoding='utf-8')
(LAB/'main.svs').write_text('<?svml using="@hypit/recipe@1"?>\n<sheet version="1">film.main { background: #000000; }</sheet>', encoding='utf-8')
(LAB/'main.svrun').write_text('<?svml using="@hypit/markup/run@1"?>\n<svrun version="1"><author source="./main.svml"/><target output="final.video"/></svrun>', encoding='utf-8')
root = Path('D:/hypit-lab/r20-desktop/resources/backend/legacy')
node = root/'vendor/hypit/node/node.exe'
cli = root/'vendor/hypit/bin/hypit.mjs'
cfg=configparser.ConfigParser()
cfg.read('D:/hypit-lab/r20-desktop-direct-data/legacy/engine-config.ini', encoding='utf-8')
profile=json.loads(Path(cfg['Hypit']['execution_runtime']).read_text(encoding='utf-8'))
assert not profile['credentials'] and not profile['bindings']
assert {key: value['use'] for key,value in profile['endpoints'].items()} == {'html.local':'@hypit/provider-html-local','media.local':'@hypit/media-local'}
assert all(not any(key in e.get('config',{}) for key in ('url','baseUrl','apiKey','browserVersion','browserDownloadBaseUrl')) for e in profile['endpoints'].values())
(LAB/'runtime.json').write_text(json.dumps(profile), encoding='utf-8')
for args, report in [(['check','main.svml','--json'], 'check.json'), (['plan','main.svrun','--json','--runtime','runtime.json','--verbose'], 'plan.json')]:
    result = subprocess.run([str(node), str(cli), *args], cwd=LAB, capture_output=True, timeout=90)
    (LAB/report).write_bytes(result.stdout)
    if result.returncode:
        print(result.stderr.decode('utf-8', 'replace')[-3000:])
        print(result.stdout.decode('utf-8', 'replace')[-3000:])
        raise SystemExit(result.returncode)
plan=json.loads((LAB/'plan.json').read_text(encoding='utf-8'))
# 用生产策略复核真实CLI文档；默认三需求模式必须拒绝，显式原生模式才可通过。
import sys
import hashlib
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'legacy/app/src'))
import bch_hypit_local_video as local_policy
manifest=json.loads(Path(cfg['Hypit']['local_video_tools']).read_text(encoding='utf-8'))
manifest['assets']=[{'path':'input.mp4','sha256':hashlib.sha256((LAB/'input.mp4').read_bytes()).hexdigest(),'bytes':(LAB/'input.mp4').stat().st_size}]
(LAB/'tools.json').write_text(json.dumps(manifest),encoding='utf-8')
default_policy=local_policy.LocalVideoPolicy.from_manifest(LAB/'tools.json',project_root=LAB)
try:
    default_policy.plan_summary(plan,stage='runtime')
except local_policy.LocalVideoPolicyError:
    pass
else:
    raise AssertionError('默认策略不应接受原生五需求')
manifest['native_video']=True
(LAB/'tools-native.json').write_text(json.dumps(manifest),encoding='utf-8')
native_policy=local_policy.LocalVideoPolicy.from_manifest(LAB/'tools-native.json',project_root=LAB)
assert native_policy.plan_summary(plan,stage='runtime')['local_only'] is True
assert plan['providerRequestCount'] == 0 and plan['localRequestCount'] == 5
assert plan['unresolvedRequestCount'] == plan['unsupportedRequestCount'] == 0
assert plan['preflight']['ok'] is True
assert all(p['pricing'] == {'kind':'local'} and p['endpoint'] in ('html.local','media.local') and p['status']=='resolved' for p in plan['providers'])
print(json.dumps({'format':plan.get('format'), 'ok':plan.get('ok'), 'requests':plan.get('requestCount'), 'needs':[n.get('capability') for n in plan.get('needs',[])], 'unresolved':plan.get('unresolvedRequestCount')}, ensure_ascii=False))
result=subprocess.run([str(node),str(cli),'build','main.svrun','--json','--runtime','runtime.json','--follow'], cwd=LAB, capture_output=True, timeout=240)
(LAB/'build.json').write_bytes(result.stdout)
if result.returncode:
    print(result.stdout.decode('utf-8','replace')[-3000:]); print(result.stderr.decode('utf-8','replace')[-3000:])
    raise SystemExit(result.returncode)
build=json.loads(result.stdout)
build_id=build['build']['id']
result_paths=list((LAB/'.hypit/results').glob('*/'+build_id+'/result.json'))
assert len(result_paths)==1, '缺少真实Build完成证据'
receipt=json.loads(result_paths[0].read_text(encoding='utf-8'))
assert receipt['outcome']=='complete'
output=result_paths[0].parent/receipt['outputs']['final.video']['value']['path']
assert output.is_file()
subprocess.run([str(ffmpeg),'-v','error','-i',str(output),'-f','null','-'],check=True,timeout=30)

def measure(path):
    pixels=[]
    for at in ('1','3'):
        p=subprocess.run([str(ffmpeg),'-v','error','-ss',at,'-i',str(path),'-frames:v','1','-vf','crop=100:100:490:910,scale=1:1','-pix_fmt','rgb24','-f','rawvideo','-'],capture_output=True,timeout=20,check=True)
        assert len(p.stdout)==3
        pixels.append(list(p.stdout))
    a,b=pixels
    return {'rgb_at_1s':a,'rgb_at_3s':b,'pass': a[0]>180 and a[1]<60 and a[2]<60 and b[2]>180 and b[0]<60 and b[1]<60}
old=Path('D:/hypit-lab/r20-out/task_54b6a753faca__file-0001.mp4')
assert old.is_file()
old_measure=measure(old)
new_measure=measure(output)
assert old_measure['pass'] is False, '反向对照必须判红'
assert new_measure['pass'] is True, '新片必须含已知两镜头及其2秒切点'
report={'scope':'仅原生CLI探针，非安装版门禁验收','build_id':build_id,'output':str(output),'old_control':old_measure,'native_video':new_measure,'provider_request_count':plan['providerRequestCount'],'local_request_count':plan['localRequestCount']}
(LAB/'verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(report,ensure_ascii=False))
