"""显式原生视频策略：精确5请求、仅本地、无付费、缺项及越界必须红。"""
import copy
import importlib.util
from pathlib import Path
import pytest

spec=importlib.util.spec_from_file_location('native_policy_test',Path(__file__).resolve().parents[1]/'legacy/app/src/bch_hypit_local_video.py')
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

def policy(native=True):
    return m.LocalVideoPolicy(manifest_path='',manifest_sha256='',project_root=None,tools={},assets=[],native_video=native)

def document():
    p=policy()
    caps=sorted(p.CAPABILITY_ENDPOINTS)
    return {'format':m.PLAN_FORMAT,'ok':True,'requestCount':5,'requestIssueCount':0,'producerFailureCount':0,'choiceCount':0,
            'needs':[{'capability':c,'endpoint':p.CAPABILITY_ENDPOINTS[c]} for c in caps],
            'targets':['final.video'],'providerRequestCount':0,'localRequestCount':5,'unresolvedRequestCount':0,'unsupportedRequestCount':0,
            'providers':[{'capability':c,'endpoint':p.CAPABILITY_ENDPOINTS[c],'use':m.ENDPOINT_USES[p.CAPABILITY_ENDPOINTS[c]],'status':'resolved','pricing':{'kind':'local'}} for c in caps],
            'preflight':{'ok':True,'capabilityCount':5,'capabilities':caps,'diagnosticCount':0,'diagnostics':[]}}

def test_default_still_rejects_five_requests():
    with pytest.raises(m.LocalVideoRejected):
        policy(False).plan_summary(document(),stage='runtime')

def test_explicit_native_accepts_exact_five_local_requests():
    result=policy().plan_summary(document(),stage='runtime')
    assert result['local_only'] is True and result['requestCount']==5
    assert result['providerRequestCount']==0

@pytest.mark.parametrize('mutation', ['remote','paid','six','missing','duplicate','bad_use','preflight','provider_count'])
def test_native_rejects_out_of_contract(mutation):
    doc=copy.deepcopy(document())
    if mutation=='remote': doc['needs'][0]['endpoint']='cloud'
    elif mutation=='paid': doc['providers'][0]['pricing']={'kind':'paid'}
    elif mutation=='six': doc['requestCount']=6
    elif mutation=='missing': doc['needs'].pop()
    elif mutation=='duplicate': doc['needs'][0]=copy.deepcopy(doc['needs'][1])
    elif mutation=='bad_use': doc['providers'][0]['use']='remote-provider'
    elif mutation=='preflight': doc['preflight']['ok']=False
    elif mutation=='provider_count': doc['providerRequestCount']=1
    with pytest.raises(m.LocalVideoPolicyError):
        policy().plan_summary(doc,stage='runtime')

def test_truthy_string_is_not_opt_in():
    with pytest.raises(m.LocalVideoRejected):
        policy('true')
