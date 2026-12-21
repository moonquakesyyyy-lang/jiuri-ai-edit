"""故事内容结构、素材归属与图书样本校验。"""
from copy import deepcopy
import json

import pytest

from jiuri.story_draft_schema import (
    MAX_SCRIPT_LENGTH, MAX_SHOTS, MAX_TOTAL_TEXT_LENGTH, StoryDraftError,
    normalize_story_content, story_validation_issues,
)


def reading_story():
    return {
        'schema_version': 1, 'title': '一起读一页', 'synopsis': '家长与孩子从共读一页开始建立阅读习惯。',
        'audience': '小学生家庭', 'purpose': '图书内容介绍', 'style': '温暖日常',
        'script': '孩子遇到难句，家长陪读，孩子自己读完一页。',
        'episodes': [{'episode_id': 'ep-1', 'order': 0, 'title': '共读', 'content': '一起阅读一页图书。'}],
        'characters': [{'character_id': 'parent', 'name': '家长', 'appearance': '蓝色上衣', 'reference_asset_ids': ['family']},
                       {'character_id': 'child', 'name': '孩子', 'appearance': '白色上衣'}],
        'scenes': [{'scene_id': 'desk', 'name': '书桌', 'description': '窗边书桌', 'reference_asset_ids': ['cover']}],
        'shots': [dict(shot_id=f'shot-{index}', episode_id='ep-1', order=index,
                       character_ids=['parent', 'child'], scene_id='desk', duration_seconds=10,
                       visual_prompt=text, video_prompt='缓慢推进，观察人物翻书。',
                       dialogue='一起读这一页。', continuity='同一书桌与衣着', source_asset_ids=['pages'])
                  for index, text in enumerate(['孩子翻开书页', '家长指向文字', '孩子独立读完'])],
    }


ASSETS = {'family', 'cover', 'pages'}


def normalized(raw):
    return normalize_story_content(raw, allowed_asset_ids=ASSETS)


def assert_invalid(raw, code='E_STORY_SCHEMA'):
    with pytest.raises(StoryDraftError) as caught:
        normalized(raw)
    assert caught.value.code == code
    assert caught.value.status == 422
    assert caught.value.message
    assert isinstance(caught.value.detail, str)
    return caught.value


def test_three_shot_reading_story_preserves_text_and_defaults():
    raw = reading_story()
    raw['script'] = '  原始正文\n第二行。\n'
    original = deepcopy(raw)
    content = normalized(raw)
    assert raw == original
    assert content['script'] == original['script']
    assert sum(shot['duration_seconds'] for shot in content['shots']) == 30
    assert content['shots'][0]['voiceover'] == ''
    assert content['characters'][1]['reference_asset_ids'] == []
    assert story_validation_issues(content) == []
    assert json.loads(json.dumps(content, allow_nan=False)) == content


def test_empty_requirements_skeleton_is_valid_and_reports_missing_sections():
    content = normalized({'title': '图书情境短片', 'synopsis': '亲子共读'})
    assert content['schema_version'] == 1
    assert content['shots'] == content['episodes'] == content['characters'] == content['scenes'] == []
    assert {item['code'] for item in story_validation_issues(content)} >= {
        'STORY_NO_EPISODES', 'STORY_NO_CHARACTERS', 'STORY_NO_SCENES', 'STORY_NO_SHOTS'}


@pytest.mark.parametrize('group,key', [('episodes', 'episode_id'), ('characters', 'character_id'),
                                     ('scenes', 'scene_id'), ('shots', 'shot_id')])
def test_duplicate_entity_ids_are_rejected(group, key):
    raw = reading_story()
    raw[group].append(deepcopy(raw[group][0]))
    assert_invalid(raw)


@pytest.mark.parametrize('group', ['episodes', 'shots'])
def test_duplicate_order_in_same_scope_is_rejected(group):
    raw = reading_story()
    second = deepcopy(raw[group][0])
    second['episode_id' if group == 'episodes' else 'shot_id'] = 'another'
    raw[group].append(second)
    assert_invalid(raw)


def test_shot_orders_can_restart_in_another_episode():
    raw = reading_story()
    raw['episodes'].append({'episode_id': 'ep-2', 'order': 1, 'title': '续读'})
    raw['shots'][1]['episode_id'] = 'ep-2'
    raw['shots'][1]['order'] = 0
    assert len(normalized(raw)['shots']) == 3


@pytest.mark.parametrize('field,value', [('episode_id', 'missing'), ('scene_id', 'missing'),
                                      ('character_ids', ['missing'])])
def test_shot_references_must_exist(field, value):
    raw = reading_story()
    raw['shots'][0][field] = value
    assert_invalid(raw, 'E_STORY_REFERENCE')


@pytest.mark.parametrize('value', [float('nan'), float('inf'), float('-inf'), 0, -1, 600.01, True, '10'])
def test_invalid_duration_is_rejected(value):
    raw = reading_story()
    raw['shots'][0]['duration_seconds'] = value
    assert_invalid(raw)


def test_maximum_duration_is_valid():
    raw = reading_story()
    raw['shots'][0]['duration_seconds'] = 600
    assert normalized(raw)['shots'][0]['duration_seconds'] == 600


@pytest.mark.parametrize('group,field', [('characters', 'reference_asset_ids'), ('scenes', 'reference_asset_ids'),
                                      ('shots', 'source_asset_ids')])
def test_asset_references_must_belong_to_current_manifest(group, field):
    raw = reading_story()
    raw[group][0][field] = ['foreign-asset']
    assert_invalid(raw, 'E_STORY_ASSET')


@pytest.mark.parametrize('key', ['session_id', 'revision', 'story_id', 'api_key', 'token', 'credentials', 'unknown'])
def test_server_metadata_and_unknown_top_level_fields_are_rejected(key):
    raw = reading_story()
    raw[key] = 'private-value-123'
    error = assert_invalid(raw)
    assert 'private-value-123' not in error.message + error.detail


@pytest.mark.parametrize('group', ['episodes', 'characters', 'scenes', 'shots'])
def test_nested_credential_fields_are_rejected(group):
    raw = reading_story()
    raw[group][0]['authorization'] = 'private-value-123'
    error = assert_invalid(raw)
    assert 'private-value-123' not in error.message + error.detail


@pytest.mark.parametrize('field,value', [('schema_version', True), ('schema_version', '1'), ('schema_version', 2),
                                      ('title', 123), ('synopsis', None), ('shots', {}), ('episodes', ())])
def test_types_are_strict(field, value):
    raw = reading_story()
    raw[field] = value
    assert_invalid(raw)


@pytest.mark.parametrize('value', ['', 'two words', 'line\nbreak', 'x' * 129])
def test_identifiers_are_bounded_and_nonblank(value):
    raw = reading_story()
    raw['shots'][0]['shot_id'] = value
    assert_invalid(raw)


@pytest.mark.parametrize('value', [-1, True, '1', 10_001])
def test_orders_are_strict_nonnegative_bounded_integers(value):
    raw = reading_story()
    raw['shots'][0]['order'] = value
    assert_invalid(raw)


@pytest.mark.parametrize('field,value', [('title', '长' * 201), ('synopsis', '长' * 6001),
                                      ('script', '长' * (MAX_SCRIPT_LENGTH + 1))], ids=['title', 'synopsis', 'script'])
def test_oversized_text_is_rejected(field, value):
    raw = reading_story()
    raw[field] = value
    assert_invalid(raw)


def test_shot_list_is_bounded():
    raw = reading_story()
    raw['shots'] = [{**raw['shots'][0], 'shot_id': f'shot-{i}', 'order': i} for i in range(MAX_SHOTS + 1)]
    assert_invalid(raw)


def test_total_document_text_is_bounded():
    raw = reading_story()
    raw['episodes'] = [{'episode_id': f'ep-{i}', 'order': i, 'title': f'章节{i}', 'content': '长' * 30_000}
                       for i in range(MAX_TOTAL_TEXT_LENGTH // 30_000 + 1)]
    assert_invalid(raw)


@pytest.mark.parametrize('group,field', [('characters', 'reference_asset_ids'), ('shots', 'character_ids'),
                                      ('shots', 'source_asset_ids')])
def test_duplicate_reference_ids_are_rejected(group, field):
    raw = reading_story()
    value = raw[group][0][field][0]
    raw[group][0][field] = [value, value]
    assert_invalid(raw)


def test_dialogue_remains_plain_text():
    raw = reading_story()
    raw['shots'][0]['dialogue'] = [{'character_id': 'child', 'text': '我来读'}]
    assert_invalid(raw)


def test_validation_reports_missing_content_without_mutating_draft():
    content = normalized(reading_story())
    content['episodes'][0]['content'] = ''
    content['shots'][0]['visual_prompt'] = ''
    original = deepcopy(content)
    issues = story_validation_issues(content)
    assert content == original
    assert {item['code'] for item in issues} == {'STORY_EPISODE_EMPTY', 'STORY_SHOT_NO_VISUAL'}
    assert all(item['severity'] == 'warning' and item['path'] for item in issues)


def test_validation_rejects_hard_reference_errors():
    content = reading_story()
    content['shots'][0]['scene_id'] = 'missing'
    with pytest.raises(StoryDraftError, match='引用') as caught:
        story_validation_issues(content)
    assert caught.value.code == 'E_STORY_REFERENCE'


@pytest.mark.parametrize('raw', [None, [], 'story', 1])
def test_content_must_be_a_dictionary(raw):
    assert_invalid(raw)
