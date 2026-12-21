"""会话故事草稿的内容契约、素材引用与审阅提示。"""
from __future__ import annotations

import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

MAX_EPISODES = 50
MAX_CHARACTERS = 100
MAX_SCENES = 100
MAX_SHOTS = 240
MAX_SCRIPT_LENGTH = 100_000
MAX_TOTAL_TEXT_LENGTH = 250_000

Identifier = Annotated[str, StringConstraints(
    min_length=1, max_length=128, pattern=r"^[^\s\x00-\x1f\x7f]+$")]
Title = Annotated[str, StringConstraints(max_length=200)]
Description = Annotated[str, StringConstraints(max_length=6_000)]
Prompt = Annotated[str, StringConstraints(max_length=6_000)]
Order = Annotated[int, Field(ge=0, le=10_000)]
AssetIds = Annotated[list[Identifier], Field(max_length=32)]


class StoryDraftError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, detail: str = ''):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.detail = detail


class _StrictContent(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class StoryEpisode(_StrictContent):
    episode_id: Identifier
    order: Order
    title: Title
    content: Annotated[str, StringConstraints(max_length=30_000)] = ''
    synopsis: Description = ''


class StoryCharacter(_StrictContent):
    character_id: Identifier
    name: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    appearance: Description = ''
    role: Annotated[str, StringConstraints(max_length=1_000)] = ''
    reference_asset_ids: AssetIds = Field(default_factory=list)


class StoryScene(_StrictContent):
    scene_id: Identifier
    name: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    description: Description = ''
    lighting: Annotated[str, StringConstraints(max_length=1_000)] = ''
    reference_asset_ids: AssetIds = Field(default_factory=list)


class StoryShot(_StrictContent):
    shot_id: Identifier
    episode_id: Identifier
    order: Order
    character_ids: Annotated[list[Identifier], Field(max_length=MAX_CHARACTERS)] = Field(default_factory=list)
    scene_id: Identifier
    duration_seconds: Annotated[float, Field(gt=0, le=600, allow_inf_nan=False)]
    visual_prompt: Prompt = ''
    video_prompt: Prompt = ''
    dialogue: Annotated[str, StringConstraints(max_length=4_000)] = ''
    voiceover: Annotated[str, StringConstraints(max_length=4_000)] = ''
    continuity: Description = ''
    source_asset_ids: AssetIds = Field(default_factory=list)


class StoryContent(_StrictContent):
    schema_version: Literal[1] = 1
    title: Title
    synopsis: Description
    audience: Annotated[str, StringConstraints(max_length=1_000)] = ''
    purpose: Annotated[str, StringConstraints(max_length=1_000)] = ''
    style: Annotated[str, StringConstraints(max_length=1_000)] = ''
    script: Annotated[str, StringConstraints(max_length=MAX_SCRIPT_LENGTH)] = ''
    episodes: Annotated[list[StoryEpisode], Field(max_length=MAX_EPISODES)] = Field(default_factory=list)
    characters: Annotated[list[StoryCharacter], Field(max_length=MAX_CHARACTERS)] = Field(default_factory=list)
    scenes: Annotated[list[StoryScene], Field(max_length=MAX_SCENES)] = Field(default_factory=list)
    shots: Annotated[list[StoryShot], Field(max_length=MAX_SHOTS)] = Field(default_factory=list)

    @field_validator('schema_version', mode='before')
    @classmethod
    def _integer_version(cls, value):
        if type(value) is not int:
            raise ValueError('schema_version 必须是整数')
        return value


def _schema_error(message: str, path: str) -> StoryDraftError:
    return StoryDraftError('E_STORY_SCHEMA', message, detail=json.dumps(
        {'path': path}, ensure_ascii=False))


def _parse_content(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise _schema_error('故事内容必须是 JSON 对象', '')
    try:
        content = StoryContent.model_validate(raw).model_dump(mode='json')
    except ValidationError as exc:
        errors = [{'path': '.'.join(str(part)[:128] for part in item['loc']),
                   'type': item['type']}
                  for item in exc.errors(include_input=False, include_url=False)[:20]]
        first = errors[0]
        reason = {
            'extra_forbidden': '含有未定义字段',
            'string_too_long': '文本超过长度上限',
            'too_long': '数量超过上限',
            'finite_number': '数值必须有限',
            'greater_than': '数值必须大于 0',
            'less_than_equal': '数值超过上限',
            'missing': '缺少必填字段',
        }.get(first['type'], '字段类型或取值无效')
        raise StoryDraftError('E_STORY_SCHEMA',
                              f"故事内容{reason}（{first['path'] or '内容'}）",
                              detail=json.dumps({'errors': errors}, ensure_ascii=False)) from None
    if _text_length(content) > MAX_TOTAL_TEXT_LENGTH:
        raise _schema_error('故事内容文本总量超过上限', '')
    _check_unique(content)
    _check_references(content)
    return content


def _text_length(value) -> int:
    if isinstance(value, str):
        return len(value)
    if isinstance(value, dict):
        return sum(_text_length(item) for item in value.values())
    if isinstance(value, list):
        return sum(_text_length(item) for item in value)
    return 0


def _check_unique(content: dict) -> None:
    for group, key in (('episodes', 'episode_id'), ('characters', 'character_id'),
                       ('scenes', 'scene_id'), ('shots', 'shot_id')):
        ids: set[str] = set()
        orders: set[tuple[str, int]] = set()
        for index, item in enumerate(content[group]):
            path = f'{group}.{index}'
            if item[key] in ids:
                raise _schema_error('故事内容存在重复 ID', f'{path}.{key}')
            ids.add(item[key])
            if 'order' in item:
                scope = item.get('episode_id', '') if group == 'shots' else ''
                order_key = (scope, item['order'])
                if order_key in orders:
                    raise _schema_error('同一章节内的排序号重复' if group == 'shots'
                                        else '章节排序号重复', f'{path}.order')
                orders.add(order_key)
            for field in ('character_ids', 'reference_asset_ids', 'source_asset_ids'):
                values = item.get(field, [])
                if len(values) != len(set(values)):
                    raise _schema_error('引用列表存在重复 ID', f'{path}.{field}')


def _check_references(content: dict) -> None:
    episodes = {item['episode_id'] for item in content['episodes']}
    characters = {item['character_id'] for item in content['characters']}
    scenes = {item['scene_id'] for item in content['scenes']}
    for index, shot in enumerate(content['shots']):
        for field, valid in (('episode_id', episodes), ('scene_id', scenes),
                             ('character_ids', characters)):
            values = shot[field] if field == 'character_ids' else [shot[field]]
            if any(value not in valid for value in values):
                raise StoryDraftError('E_STORY_REFERENCE', '镜头引用的章节、角色或场景不存在',
                                      detail=json.dumps({'path': f'shots.{index}.{field}'}, ensure_ascii=False))


def normalize_story_content(raw: dict, *, allowed_asset_ids: set[str]) -> dict:
    content = _parse_content(raw)
    for group, field in (('characters', 'reference_asset_ids'),
                          ('scenes', 'reference_asset_ids'), ('shots', 'source_asset_ids')):
        for index, item in enumerate(content[group]):
            if any(asset_id not in allowed_asset_ids for asset_id in item[field]):
                raise StoryDraftError('E_STORY_ASSET', '故事素材引用不在当前会话素材清单中',
                                      detail=json.dumps({'path': f'{group}.{index}.{field}'}, ensure_ascii=False))
    return content


def story_validation_issues(content: dict) -> list[dict]:
    document = _parse_content(content)
    issues: list[dict] = []

    def add(code: str, path: str, message: str):
        issues.append({'code': code, 'path': path, 'message': message, 'severity': 'warning'})

    for field, name in (('title', '标题'), ('synopsis', '故事梗概')):
        if not document[field].strip():
            add('STORY_MISSING_TEXT', field, f'请补充{name}')
    for field, name in (('episodes', '章节'), ('characters', '角色'),
                        ('scenes', '场景'), ('shots', '分镜')):
        if not document[field]:
            add(f'STORY_NO_{field.upper()}', field, f'尚未整理{name}')
    for index, episode in enumerate(document['episodes']):
        shots = [shot for shot in document['shots'] if shot['episode_id'] == episode['episode_id']]
        if not episode['content'].strip():
            add('STORY_EPISODE_EMPTY', f'episodes.{index}.content', '该章节尚未补充正文')
        if not shots:
            add('STORY_EPISODE_NO_SHOTS', f'episodes.{index}', '该章节尚未拆分镜头')
    for index, shot in enumerate(document['shots']):
        if not shot['visual_prompt'].strip():
            add('STORY_SHOT_NO_VISUAL', f'shots.{index}.visual_prompt', '该镜头尚未补充画面描述')
    return issues
