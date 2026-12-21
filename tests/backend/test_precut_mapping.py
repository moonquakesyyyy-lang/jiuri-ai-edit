"""精剪候选与字幕时间线映射测试。"""
from copy import deepcopy
import hashlib
import math

import pytest

from jiuri.precut_mapping import PrecutMappingError, build_precut_mapping


def candidate(candidate_id, start, end, decision):
    return {
        'candidate_id': candidate_id,
        'start': start,
        'end': end,
        'decision': decision,
    }


def precut(candidates, duration=10, asset_id='asset-a'):
    return {
        'source_duration': duration,
        'asset_id': asset_id,
        'candidates': candidates,
    }


def subtitles(cues, asset_id='asset-a', document_id='subtitle-1', revision=3):
    return {
        'document_id': document_id,
        'asset_id': asset_id,
        'revision': revision,
        'cues': cues,
    }


def test_cross_cut_cue_is_split_with_full_text_and_review_metadata():
    document = precut([
        candidate('cut-main', 2, 4, 'accept'),
        candidate('keep-pending', 5, 6, 'pending'),
        candidate('keep-reject', 7, 8, 'reject'),
    ])
    subtitle_document = subtitles([
        {
            'cue_id': 'cross',
            'start': 1,
            'end': 4.5,
            'text': '同一句原文\n保留换行',
        },
    ])

    result = build_precut_mapping(document, subtitle_document)

    assert result['keep_ranges'] == [
        {
            'source_start_seconds': 0.0,
            'source_end_seconds': 2.0,
            'timeline_start_seconds': 0.0,
            'timeline_end_seconds': 2.0,
        },
        {
            'source_start_seconds': 4.0,
            'source_end_seconds': 10.0,
            'timeline_start_seconds': 2.0,
            'timeline_end_seconds': 8.0,
        },
    ]
    assert result['cut_ranges'] == [
        {'candidate_id': 'cut-main', 'start': 2.0, 'end': 4.0},
    ]
    assert result['duration_seconds'] == 8.0
    assert len(result['subtitle_cues']) == 2
    assert [cue['text'] for cue in result['subtitle_cues']] == [
        '同一句原文\n保留换行',
        '同一句原文\n保留换行',
    ]
    assert [(cue['start'], cue['end']) for cue in result['subtitle_cues']] == [
        (1.0, 2.0),
        (2.0, 2.5),
    ]
    assert [cue['cut_span']['keep_index'] for cue in result['subtitle_cues']] == [0, 1]
    assert all(cue['needs_review'] for cue in result['subtitle_cues'])
    assert len({cue['cue_id'] for cue in result['subtitle_cues']}) == 2
    assert result['review_required'] is True
    assert result['subtitle_document_id'] == 'subtitle-1'
    assert result['subtitle_revision'] == 3


def test_partially_cut_cue_with_one_fragment_requires_review():
    document = precut([candidate('cut', 0.5, 2, 'accept')], duration=4)
    result = build_precut_mapping(
        document,
        subtitles([{'cue_id': 'tail', 'start': 1, 'end': 2.5, 'text': '后半句'}]),
    )

    assert [(cue['start'], cue['end']) for cue in result['subtitle_cues']] == [(0.5, 1.0)]
    assert result['subtitle_cues'][0]['cut_span'] == {
        'source_start_seconds': 2.0,
        'source_end_seconds': 2.5,
        'keep_index': 1,
    }
    assert result['subtitle_cues'][0]['needs_review'] is True
    assert result['review_required'] is True


def test_fully_removed_cue_is_omitted_and_recorded():
    document = precut([candidate('cut', 2, 4, 'accept')])
    result = build_precut_mapping(
        document,
        subtitles([{'cue_id': 'gone', 'start': 2.2, 'end': 3.8, 'text': '被整段删除'}]),
    )

    assert result['subtitle_cues'] == []
    assert result['removed_cue_ids'] == ['gone']
    assert result['review_required'] is True


@pytest.mark.parametrize('decision', ['pending', 'reject'])
def test_non_accepted_candidates_leave_source_and_subtitles_intact(decision):
    document = precut([candidate('keep', 2, 4, decision)], duration=4)
    result = build_precut_mapping(
        document,
        subtitles([{'cue_id': 'full', 'start': 1, 'end': 3, 'text': '完整字幕'}]),
    )

    assert result['keep_ranges'] == [{
        'source_start_seconds': 0.0,
        'source_end_seconds': 4.0,
        'timeline_start_seconds': 0.0,
        'timeline_end_seconds': 4.0,
    }]
    assert result['cut_ranges'] == []
    assert result['subtitle_cues'][0]['text'] == '完整字幕'
    assert result['subtitle_cues'][0]['needs_review'] is False
    assert result['review_required'] is False


def test_changing_accept_to_pending_restores_original_keep_range():
    accepted = precut([candidate('undoable', 2, 4, 'accept')], duration=6)
    undone = precut([candidate('undoable', 2, 4, 'pending')], duration=6)

    mapped = build_precut_mapping(accepted, None)
    restored = build_precut_mapping(undone, None)

    assert len(mapped['keep_ranges']) == 2
    assert restored['keep_ranges'] == [{
        'source_start_seconds': 0.0,
        'source_end_seconds': 6.0,
        'timeline_start_seconds': 0.0,
        'timeline_end_seconds': 6.0,
    }]


def test_accepted_cuts_are_output_in_time_order():
    document = precut([
        candidate('later', 6, 7, 'accept'),
        candidate('earlier', 2, 3, 'accept'),
    ], duration=8)

    result = build_precut_mapping(document, None)

    assert result['cut_ranges'] == [
        {'candidate_id': 'earlier', 'start': 2.0, 'end': 3.0},
        {'candidate_id': 'later', 'start': 6.0, 'end': 7.0},
    ]


@pytest.mark.parametrize('change,code', [
    ({'candidate_id': 'first'}, 'E_PRECUT_ID'),
    ({'decision': 'remove'}, 'E_PRECUT_DECISION'),
    ({'start': float('nan')}, 'E_PRECUT_RANGE'),
    ({'start': -0.1}, 'E_PRECUT_RANGE'),
    ({'end': 4.1}, 'E_PRECUT_RANGE'),
])
def test_invalid_candidate_shape_is_rejected(change, code):
    document = precut([
        candidate('first', 1, 2, 'pending'),
        {**candidate('second', 2, 3, 'pending'), **change},
    ], duration=4)
    with pytest.raises(PrecutMappingError) as error:
        build_precut_mapping(document, None)
    assert error.value.code == code


def test_duplicate_candidate_id_is_rejected_even_when_decisions_differ():
    document = precut([
        candidate('same', 1, 2, 'accept'),
        candidate('same', 3, 4, 'reject'),
    ])
    with pytest.raises(PrecutMappingError) as error:
        build_precut_mapping(document, None)
    assert error.value.code == 'E_PRECUT_ID'


def test_overlapping_accepted_cut_is_rejected_but_pending_overlap_is_allowed():
    document = precut([
        candidate('first', 1, 3, 'accept'),
        candidate('second', 2, 4, 'accept'),
    ])
    with pytest.raises(PrecutMappingError) as error:
        build_precut_mapping(document, None)
    assert error.value.code == 'E_PRECUT_OVERLAP'

    allowed = precut([
        candidate('accepted', 1, 3, 'accept'),
        candidate('pending', 2, 4, 'pending'),
    ])
    assert build_precut_mapping(allowed, None)['cut_ranges'] == [
        {'candidate_id': 'accepted', 'start': 1.0, 'end': 3.0},
    ]


@pytest.mark.parametrize('duration', [
    0,
    -1,
    float('nan'),
    float('inf'),
    True,
    '10',
    900.001,
    10**1000,
])
def test_source_duration_scope(duration):
    document = precut([], duration=duration)
    with pytest.raises(PrecutMappingError) as error:
        build_precut_mapping(document, None)
    assert error.value.code == 'E_PRECUT_DURATION'


def test_source_duration_accepts_exactly_900_seconds():
    result = build_precut_mapping(precut([], duration=900), None)
    assert result['duration_seconds'] == 900.0


def test_subtitle_asset_and_normalize_cue_contract_are_enforced():
    document = precut([], duration=4)
    with pytest.raises(PrecutMappingError) as asset_error:
        build_precut_mapping(
            document,
            subtitles([], asset_id='asset-b'),
        )
    assert asset_error.value.code == 'E_PRECUT_ASSET'

    with pytest.raises(PrecutMappingError) as cue_error:
        build_precut_mapping(
            document,
            subtitles([{'cue_id': 'bad', 'start': 0, 'end': math.nan, 'text': 'x'}]),
        )
    assert cue_error.value.code == 'E_SUBTITLE_SCHEMA'


def test_full_deletion_and_short_target_are_rejected():
    full = precut([candidate('all', 0, 10, 'accept')])
    with pytest.raises(PrecutMappingError) as empty_error:
        build_precut_mapping(full, None)
    assert empty_error.value.code == 'E_PRECUT_EMPTY'

    short = precut([candidate('most', 0.5, 10, 'accept')])
    with pytest.raises(PrecutMappingError) as short_error:
        build_precut_mapping(short, None)
    assert short_error.value.code == 'E_PRECUT_DURATION_SHORT'


def test_each_keep_range_must_exceed_fifty_milliseconds():
    document = precut([candidate('tiny-gap', 1, 2, 'accept')], duration=2.05)
    with pytest.raises(PrecutMappingError) as error:
        build_precut_mapping(document, None)
    assert error.value.code == 'E_PRECUT_FRAGMENT'


def _segmented_candidates(keep_count):
    return [
        candidate(f'cut-{index}', 0.1 + index * 0.2, 0.2 + index * 0.2, 'accept')
        for index in range(keep_count - 1)
    ]


def test_sixty_keep_ranges_are_allowed_and_sixty_one_are_rejected():
    sixty_duration = 60 * 0.1 + 59 * 0.1
    sixty = build_precut_mapping(
        precut(_segmented_candidates(60), duration=sixty_duration),
        None,
    )
    assert len(sixty['keep_ranges']) == 60
    assert sixty['duration_seconds'] == 6.0

    sixty_one_duration = 61 * 0.1 + 60 * 0.1
    with pytest.raises(PrecutMappingError) as error:
        build_precut_mapping(
            precut(_segmented_candidates(61), duration=sixty_one_duration),
            None,
        )
    assert error.value.code == 'E_PRECUT_KEEP_LIMIT'


def test_millisecond_outputs_do_not_overlap_or_exceed_duration():
    document = precut([
        candidate('first', 1.2344, 2.3456, 'accept'),
        candidate('second', 3.4567, 4.5678, 'accept'),
    ], duration=6.7894)
    subtitle_document = subtitles([
        {'cue_id': 'a', 'start': 0.1234, 'end': 1.4, 'text': 'A'},
        {'cue_id': 'b', 'start': 1.4, 'end': 2.6, 'text': 'B'},
        {'cue_id': 'c', 'start': 2.6, 'end': 3.6, 'text': 'C'},
        {'cue_id': 'd', 'start': 3.6, 'end': 4.7, 'text': 'D'},
        {'cue_id': 'e', 'start': 4.7, 'end': 6.7894, 'text': 'E'},
    ])

    result = build_precut_mapping(document, subtitle_document)

    for key in ('keep_ranges', 'cut_ranges', 'subtitle_cues'):
        for item in result[key]:
            start = item.get('start', item.get('source_start_seconds'))
            end = item.get('end', item.get('source_end_seconds'))
            assert start == round(start, 3)
            assert end == round(end, 3)
    for previous, current in zip(
        result['subtitle_cues'],
        result['subtitle_cues'][1:],
    ):
        assert previous['end'] <= current['start']
    assert all(
        cue['end'] <= result['duration_seconds'] + 1e-9
        for cue in result['subtitle_cues']
    )


def test_mapping_inputs_are_not_mutated_and_cue_ids_are_stable():
    document = precut([candidate('cut', 2, 4, 'accept')])
    subtitle_document = subtitles([
        {'cue_id': 'original-cue', 'start': 1, 'end': 3, 'text': '原文'},
    ])
    original_document = deepcopy(document)
    original_subtitles = deepcopy(subtitle_document)

    first = build_precut_mapping(document, subtitle_document)
    second = build_precut_mapping(document, subtitle_document)
    expected = hashlib.sha256(b'original-cue/0').hexdigest()[:32]

    assert document == original_document
    assert subtitle_document == original_subtitles
    assert first == second
    assert first['subtitle_cues'][0]['cue_id'] == f'precut_{expected}'
    assert len(first['subtitle_cues'][0]['cue_id']) <= 128
