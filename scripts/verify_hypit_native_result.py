"""正式桌面参考任务成片尺：已知2秒红蓝切点 + 440Hz原声；同尺旧片判红。"""
import argparse
import array
import hashlib
import json
import math
from pathlib import Path
import subprocess


def measure(ffmpeg,video):
    colors=[]
    for time in (1,3):
        raw=subprocess.run([str(ffmpeg),'-v','error','-ss',str(time),'-i',str(video),'-frames:v','1','-vf','crop=64:64:32:32,scale=1:1','-pix_fmt','rgb24','-f','rawvideo','-'],capture_output=True,check=True).stdout
        colors.append(list(raw[:3]))
    audio=subprocess.run([str(ffmpeg),'-v','error','-ss','1','-t','1','-i',str(video),'-vn','-ac','1','-ar','8000','-f','s16le','-'],capture_output=True,check=True).stdout
    values=array.array('h');values.frombytes(audio)
    rms=math.sqrt(sum(x*x for x in values)/max(1,len(values)))
    power=sum(x*x for x in values)
    real=sum(x*math.cos(2*math.pi*440*i/8000) for i,x in enumerate(values))
    imag=sum(x*math.sin(2*math.pi*440*i/8000) for i,x in enumerate(values))
    tone_ratio=2*(real*real+imag*imag)/max(1,len(values)*power)
    red,blue=colors
    picture=red[0]>180 and red[1]<60 and red[2]<60 and blue[2]>180 and blue[0]<60 and blue[1]<60
    return {'rgb_at_1s':red,'rgb_at_3s':blue,'audio_rms':round(rms,2),
            'tone_440hz_energy_ratio':round(tone_ratio,4),'picture_pass':picture,
            'original_sound_pass':rms>200 and tone_ratio>0.7,'pass':picture and rms>200 and tone_ratio>0.7}


def main():
    p=argparse.ArgumentParser();p.add_argument('--report',required=True);p.add_argument('--control',required=True);p.add_argument('--ffmpeg',required=True);p.add_argument('--output',required=True)
    args=p.parse_args()
    report=json.loads(Path(args.report).read_text(encoding='utf-8'))
    assert report['ok'] and report['task']['state']=='succeeded'
    video=Path(report['task']['result']['output_files'][0])
    evidence=report['task']['result']['summary']['native_video']
    assert evidence['method']=='scene' and evidence['reference_asset_id']
    assert [s['duration'] for s in evidence['shots']]==[2,4]
    assert [s['reference_start_seconds'] for s in evidence['shots']]==[0,2]
    assert [s['start'] for s in evidence['shots']]==([0,2] if len(evidence['source_asset_ids'])==1 else [0,0])
    assert {s['asset_id'] for s in evidence['shots']}==set(evidence['source_asset_ids'])
    result={'scope':'冻结桌面普通参考任务正式五步门禁成片',
            'task_id':report['task']['task_id'],'output':str(video),
            'sha256':hashlib.sha256(video.read_bytes()).hexdigest(),'native_plan':evidence,
            'old_control':measure(args.ffmpeg,args.control),'new_output':measure(args.ffmpeg,video)}
    subprocess.run([args.ffmpeg,'-v','error','-i',str(video),'-f','null','-'],check=True,capture_output=True)
    result['full_decode_pass']=True
    result['pass']=not result['old_control']['pass'] and result['new_output']['pass']
    Path(args.output).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False))
    assert result['pass']


if __name__=='__main__': main()
