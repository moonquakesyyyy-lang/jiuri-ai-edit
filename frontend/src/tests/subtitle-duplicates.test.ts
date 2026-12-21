import { expect, it } from 'vitest';
import type { SubtitleCue } from '../types/subtitle';
import {
  areSubtitleTextsDuplicate,
  findDuplicateSubtitles,
  normalizeSubtitleText
} from '../utils/subtitle-duplicates';

const cue = (cue_id: string, start: number, end: number, text: string): SubtitleCue =>
  ({ cue_id, start, end, text });

it('标点与空白不同但文本相同的字幕归为候选，并带时间与编号', () => {
  const cues = [
    cue('a', 1.25, 3.5, '我们、今天 学习分数。'),
    cue('b', 8, 10, '我们今天学习分数'),
    cue('c', 20, 22, '接下来做一道练习题')
  ];
  const before = JSON.stringify(cues);
  const groups = findDuplicateSubtitles(cues);
  expect(groups).toHaveLength(1);
  expect(groups[0].candidates.map(item => item.cueNumber)).toEqual([1, 2]);
  expect(groups[0].candidates.map(item => item.cueId)).toEqual(['a', 'b']);
  expect(groups[0].candidates[0]).toMatchObject({ start: 1.25, end: 3.5 });
  expect(JSON.stringify(cues)).toBe(before);
});

it('OCR 错字造成的单字差异不报重复', () => {
  const cues = [
    cue('a', 0, 2, '把下面的假分数化成带分数'),
    cue('b', 3, 5, '把下面的假分数化成真分数'),
    cue('c', 6, 8, '长方形面积等于长乘宽'),
    cue('d', 9, 11, '长方形面积等于长成宽')
  ];
  expect(findDuplicateSubtitles(cues)).toEqual([]);
  expect(areSubtitleTextsDuplicate('长方形面积等于长乘宽', '长方形面积等于长成宽')).toBe(false);
});

it('数字不同的字幕不报重复，含小数与整数写法差异', () => {
  const cues = [
    cue('a', 0, 2, '第3题答案是12'),
    cue('b', 3, 5, '第4题答案是12'),
    cue('c', 6, 8, '2023年产量是100吨'),
    cue('d', 9, 11, '2024年产量是100吨'),
    cue('e', 12, 14, '1.5米长的绳子'),
    cue('f', 15, 17, '15米长的绳子')
  ];
  expect(normalizeSubtitleText(cues[4].text)).toBe(normalizeSubtitleText(cues[5].text));
  expect(findDuplicateSubtitles(cues)).toEqual([]);
});

it('短词不报重复', () => {
  const cues = [
    cue('a', 0, 1, '好的'),
    cue('b', 1, 2, '好的'),
    cue('c', 2, 3, '开始学习'),
    cue('d', 3, 4, '开始学习')
  ];
  expect(findDuplicateSubtitles(cues)).toEqual([]);
});

it.each([
  ['这道题12+3=15', '这道题12-3=15'],
  ['明天温度为-12度', '明天温度为12度'],
  ['今天的折扣为50%', '今天的折扣为50'],
  ['这道题答案为1/2', '这道题答案为12'],
  ['公式应该写成a×b', '公式应该写成ab'],
  ['计算结果(a+b)×c', '计算结果a+b×c'],
  ['集合表示为{1,2}', '集合表示为1,2'],
  ['区间范围为[1,2]', '区间范围为(1,2)'],
  ['区间范围为[1,2)', '区间范围为[1,2]'],
])('保留含义符号，避免误判不同表达：%s', (left, right) => {
  expect(areSubtitleTextsDuplicate(left, right)).toBe(false);
  expect(findDuplicateSubtitles([cue('a', 0, 2, left), cue('b', 3, 5, right)])).toEqual([]);
});

it('全角字符与符号差异不影响同文识别', () => {
  const cues = [
    cue('a', 0, 2, '第１题：１２＋３＝１５'),
    cue('b', 3, 5, '第1题:12+3=15')
  ];
  const groups = findDuplicateSubtitles(cues);
  expect(groups).toHaveLength(1);
  expect(groups[0].candidates).toHaveLength(2);
});

it('全角分组括号与半角等价，同文跨素材仍可比较', () => {
  const groups = findDuplicateSubtitles([
    cue('asset-a\u0000one', 0, 2, '计算结果（a＋b）×c'),
    cue('asset-b\u0000one', 3, 5, '计算结果(a+b)×c'),
    cue('asset-c\u0000one', 5, 7, '计算结果a+b×c'),
  ]);
  expect(groups).toHaveLength(1);
  expect(groups[0].candidates.map(item => item.cueId)).toEqual(['asset-a\u0000one', 'asset-b\u0000one']);
});

it('规范化文本相同但数字不同时分属不同候选组', () => {
  const cues = [
    cue('a', 0, 2, '1.5米长的绳子'),
    cue('b', 3, 5, '1.5米长的绳子'),
    cue('c', 6, 8, '15米长的绳子'),
    cue('d', 9, 11, '15米长的绳子')
  ];
  const groups = findDuplicateSubtitles(cues);
  expect(groups).toHaveLength(2);
  expect(groups.map(group => group.candidates.map(item => item.cueNumber))).toEqual([[1, 2], [3, 4]]);
});

it('三条以上同文合并为一组，短词与独有文本不进入候选', () => {
  const cues = [
    cue('a', 0, 2, '请把这道题抄在练习本上'),
    cue('b', 3, 5, '先暂停视频自己算一算'),
    cue('c', 6, 8, '请把这道题抄在练习本上！'),
    cue('d', 9, 11, '请把这道题抄在练习本上'),
    cue('e', 12, 13, '好了')
  ];
  const groups = findDuplicateSubtitles(cues);
  expect(groups).toHaveLength(1);
  expect(groups[0].candidates.map(item => item.cueNumber)).toEqual([1, 3, 4]);
  expect(groups[0].candidates.map(item => item.start)).toEqual([0, 6, 9]);
});
