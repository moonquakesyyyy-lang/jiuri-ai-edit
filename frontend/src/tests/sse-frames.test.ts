/**
 * SSE 帧解析器回归：CRLF、分块边界、多行 data、keep-alive 注释。
 *
 * 这些用例对应任务书 S5「事件流可靠性」——旧解析器在 CRLF 下会吞事件，
 * 症状是"后端已经跑完了，界面还停在进行中"。
 */
import { describe, expect, it } from 'vitest';
import { createSseParser, type SseFrame } from '../services/sse-frames';

function collect(): { frames: SseFrame[]; feed: (chunk: string) => void } {
  const frames: SseFrame[] = [];
  const feed = createSseParser((frame) => frames.push(frame));
  return { frames, feed };
}

describe('SSE 帧解析器', () => {
  it('LF 分帧', () => {
    const { frames, feed } = collect();
    feed('id: 1\ndata: {"a":1}\n\n');
    expect(frames).toEqual([{ id: '1', data: '{"a":1}' }]);
  });

  it('CRLF 分帧（Windows 代理常见）', () => {
    const { frames, feed } = collect();
    feed('id: 2\r\ndata: {"b":2}\r\n\r\n');
    expect(frames).toEqual([{ id: '2', data: '{"b":2}' }]);
  });

  it('跨分块边界不丢帧', () => {
    const { frames, feed } = collect();
    feed('id: 3\nda');
    expect(frames).toHaveLength(0);
    feed('ta: {"c":3}\n\n');
    expect(frames).toEqual([{ id: '3', data: '{"c":3}' }]);
  });

  it('多行 data 用换行连接', () => {
    const { frames, feed } = collect();
    feed('data: line1\ndata: line2\n\n');
    expect(frames).toEqual([{ data: 'line1\nline2' }]);
  });

  it('忽略 keep-alive 注释与空块', () => {
    const { frames, feed } = collect();
    feed(': keep-alive\n\n');
    feed('\n\n');
    feed('data: ok\n\n');
    expect(frames).toEqual([{ data: 'ok' }]);
  });

  it('一次喂入多帧按序解析', () => {
    const { frames, feed } = collect();
    feed('data: 1\n\ndata: 2\n\ndata: 3\n\n');
    expect(frames.map((frame) => frame.data)).toEqual(['1', '2', '3']);
  });
});
