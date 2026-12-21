# -*- coding: utf-8 -*-
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "legacy" / "app" / "src"))

import bch_v2_content_analysis_model as model  # noqa: E402


def test_text_batches_merge_adjacent_segments_and_keep_indexes():
    segments = [{"start": 0, "end": 5}, {"start": 5, "end": 10}, {"start": 10, "end": 15}]
    batches = model._text_batches(segments, "一段口播文稿", duration=15, max_chars=5000)
    assert len(batches) == 1
    assert batches[0][0] == [0, 1, 2]
    assert "segment=0" in batches[0][1]
    assert "segment=2" in batches[0][1]


def test_text_batches_split_when_character_budget_is_exceeded():
    segments = [{"start": i, "end": i + 1} for i in range(4)]
    batches = model._text_batches(segments, "x" * 2000, duration=4, max_chars=300)
    assert len(batches) > 1
    assert [index for batch in batches for index in batch[0]] == [0, 1, 2, 3]


def test_parse_text_batch_maps_segment_rows_and_falls_back_for_plain_text():
    parsed = model._parse_text_batch(
        '{"segments":[{"segment":0,"summary":"开场"},{"segment":2,"summary":"收束"}]}',
        [0, 2],
    )
    assert parsed[0][0] == "开场"
    assert parsed[2][0] == "收束"
    fallback = model._parse_text_batch("模型返回的纯文本", [3, 4])
    assert fallback[3][0] == "模型返回的纯文本"
    assert fallback[4][0] == "模型返回的纯文本"
