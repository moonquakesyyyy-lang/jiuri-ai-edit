"""前端字段必须与真实随包模板参数逐项相同；不要再只测模拟接口。"""
import importlib.util
import json
from pathlib import Path
import re
import sys
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _ui_fields(template_id: str) -> dict:
    """从 constants.ts 抠出某个模板每个字段的 required / maxLength。

    这两个值现在也在前端硬编码，和 template.json 各存一份。只比字段名不够：
    模板改了上限，前端会继续收下门禁必拒的长文本，用户写完一大段才在渲染那步失败。
    """
    constants = (ROOT/'frontend/src/components/replicate/hypit/constants.ts').read_text(encoding='utf-8')
    section = re.search(r"id: '" + template_id + r"'.*?fields: \[(.*?)\]", constants, re.S).group(1)
    fields = {}
    for entry in re.findall(r"\{[^{}]*key: '[^']+'[^{}]*\}", section):
        key = re.search(r"key: '([^']+)'", entry).group(1)
        limit = re.search(r"maxLength: (\d+)", entry)
        fields[key] = {
            'required': 'required: true' in entry,
            'maxLength': int(limit.group(1)) if limit else None,
        }
    return fields


@pytest.mark.parametrize('template_id', ['koubo', 'ranking', 'street'])
def test_wizard_fields_match_shipped_template(template_id):
    constants = (ROOT/'frontend/src/components/replicate/hypit/constants.ts').read_text(encoding='utf-8')
    section = re.search(r"id: '" + template_id + r"'.*?fields: \[(.*?)\]", constants, re.S).group(1)
    ui_keys = re.findall(r"key: '([^']+)'", section)
    manifest = json.loads((ROOT/'legacy/hypit-templates'/template_id/'template.json').read_text(encoding='utf-8'))
    assert len(ui_keys) == len(set(ui_keys))
    assert set(ui_keys) == {p['key'] for p in manifest['parameters']}
    # 按页面填入的参数直接调用真实构建器，避免静态字段相同但转义/必填契约不通。
    src = ROOT/'legacy/app/src'
    spec = importlib.util.spec_from_file_location('ui_template_contract', src/'bch_hypit_templates.py')
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(src))
    try:
        spec.loader.exec_module(module)
        params = {p['key']: p.get('default', '测试内容') for p in manifest['parameters']}
        bundle = module.build_bundle(template_id, {'replace': params, 'asset_paths': [], 'reference_path': ''})
        assert bundle['files'] and bundle['run_path']
    finally:
        sys.path.remove(str(src))


@pytest.mark.parametrize('template_id', ['koubo', 'ranking', 'street'])
def test_wizard_required_and_max_length_match_shipped_template(template_id):
    """前端拦「必填没填 / 写太长」的判据必须和后端门禁同一套。"""
    ui = _ui_fields(template_id)
    manifest = json.loads((ROOT/'legacy/hypit-templates'/template_id/'template.json').read_text(encoding='utf-8'))
    for param in manifest['parameters']:
        key = param['key']
        assert key in ui, '%s/%s 前端没有这个字段' % (template_id, key)
        assert ui[key]['required'] == bool(param.get('required')), \
            '%s/%s 必填判据与模板不一致：前端 %s，模板 %s' % (
                template_id, key, ui[key]['required'], bool(param.get('required')))
        assert ui[key]['maxLength'] == param.get('maxLength'), \
            '%s/%s 字数上限与模板不一致：前端 %s，模板 %s' % (
                template_id, key, ui[key]['maxLength'], param.get('maxLength'))
