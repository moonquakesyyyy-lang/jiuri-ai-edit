import sys
from pathlib import Path
import pytest
from jiuri.engine.hypit_native import plan_materials
from jiuri.engine.ffmpeg import EngineError

SRC=Path(__file__).resolve().parents[1]/'legacy/app/src'


def test_reference_timeline_preserved_and_every_material_used():
    assets=[{'asset_id':'a','duration':6},{'asset_id':'b','duration':6}]
    detection={'duration':6,'shots':[{'start':0,'end':2},{'start':2,'end':6}]}
    result=plan_materials(assets,detection,30)
    assert [(p['asset_id'],p['duration']) for p in result]==[('a',2),('b',4)]
    assert result[-1]['reference_end_seconds']==6


def test_one_source_keeps_contiguous_reference_cut_positions():
    result=plan_materials([{'asset_id':'a','duration':6}],
                          {'duration':6,'shots':[{'start':0,'end':2},{'start':2,'end':6}]},30)
    assert [(p['start'],p['duration']) for p in result]==[(0,2),(2,4)]


def test_short_material_fails_instead_of_silently_shortening_reference():
    with pytest.raises(EngineError):
        plan_materials([{'asset_id':'a','duration':1}],{'duration':6,'shots':[{'start':0,'end':6}]},30)


def test_uneven_sources_keep_their_own_available_duration():
    result=plan_materials([{'asset_id':'a','duration':1},{'asset_id':'b','duration':9}],None,30)
    assert [p['duration'] for p in result]==[1,9]


def test_no_reference_never_fabricates_source_duration():
    result=plan_materials([{'asset_id':'a','duration':6}],None,30)
    assert sum(p['duration'] for p in result)==6


@pytest.mark.parametrize('template',['koubo','ranking','street'])
def test_native_bundle_preserves_text_and_includes_picture_and_audio(template):
    sys.path.insert(0,str(SRC))
    try:
        from bch_hypit_native_session import build_bundle
        import json
        manifest=json.loads((SRC.parents[1]/'hypit-templates'/template/'template.json').read_text(encoding='utf-8'))
        values={p['key']:p.get('default','测试内容') for p in manifest['parameters']}
        bundle=build_bundle({'template_id':template,'replace':values},6)
        text=next(f['content'] for f in bundle['files'] if f['path'].endswith('.svml'))
        assert 'native-prepared.media' in text
        assert '<film:Track source={native-picture.visual}/>' in text
        assert '<film:Track source={native-sound.audio}/>' in text
        assert 'end="180f"' in text
        assert '../../assets/source.mp4' in text
    finally:
        sys.path.remove(str(SRC))
