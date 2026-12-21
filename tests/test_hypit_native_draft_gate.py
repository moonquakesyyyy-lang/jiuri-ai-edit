import sys
from pathlib import Path
from types import SimpleNamespace
import pytest
from tests.test_hypit_native_policy import document as policy_document


def document():
    result=policy_document()
    for need in result['needs']:
        need['pending']=[]
    return result

SRC=Path(__file__).resolve().parents[1]/'legacy/app/src'
sys.path.insert(0,str(SRC))
from bch_hypit_local_video import LocalVideoPolicy
from bch_hypit_draft_service import _local_video_plan_facts


def native():
    return LocalVideoPolicy(manifest_path='',manifest_sha256='',project_root=None,tools={},assets=[],native_video=True)


def test_independent_draft_gate_accepts_five_only_for_real_explicit_policy():
    assert _local_video_plan_facts(document())[0] is not None
    assert _local_video_plan_facts(document(),SimpleNamespace(_native_video=True))[0] is not None
    error,facts=_local_video_plan_facts(document(),native())
    assert error is None and facts['local_request_count']==5


@pytest.mark.parametrize('key',['needs','providers'])
def test_independent_gate_rejects_duplicate_capabilities(key):
    doc=document();doc[key][0]=doc[key][1].copy()
    assert _local_video_plan_facts(doc,native())[0] is not None


def test_registry_refuses_count_only_native_evidence():
    from bch_hypit_draft_registry import _local_video_facts,PublishRejected
    evidence={'check_plan':'local_video_check_plan','verified':True,'provider_request_count':0,'local_request_count':5}
    with pytest.raises(PublishRejected):
        _local_video_facts({'verification':{'local_video':evidence}},evidence,{})
