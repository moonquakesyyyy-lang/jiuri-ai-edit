import { describe, expect, it } from 'vitest';
import { clearWorkspaceDraft, readWorkspaceDraft, WORKSPACE_DRAFTS_KEY, writeWorkspaceDraft } from '../utils/workspace-drafts';

function memoryStorage(): Storage {
  const values = new Map<string, string>();
  return { get length() { return values.size; }, clear: () => values.clear(), key: index => [...values.keys()][index] ?? null,
    getItem: key => values.get(key) ?? null, removeItem: key => { values.delete(key); },
    setItem: (key, value) => { values.set(key, String(value)); } };
}

describe('unified workspace drafts', () => {
  it('隔离会话和文档，跨重新挂载保留基线与未决请求载荷', () => {
    const storage = memoryStorage();
    const original = { scope: 'S1', document: 'story', documentId: 'story-1', baseRevision: 7,
      baseline: '{"title":"saved"}', content: { title: 'edited' },
      pendingRequest: { id: 'request-original', payload: { base_revision: 7, content: { title: 'edited' } } } };
    expect(writeWorkspaceDraft(original, storage)).toBe('');
    const restored = readWorkspaceDraft<{ title: string }>('S1', 'story', storage);
    expect(restored.draft).toMatchObject({ ...original, version: 1 });
    expect(readWorkspaceDraft('S2', 'story', storage).draft).toBeNull();
    expect(readWorkspaceDraft('S1', 'speech', storage).draft).toBeNull();
    expect(JSON.parse(storage.getItem(WORKSPACE_DRAFTS_KEY)!).records['2:S1story'].pendingRequest.id).toBe('request-original');
  });

  it('格式损坏或配额写入失败给出提示并保留原存储记录', () => {
    const storage = memoryStorage();
    storage.setItem(WORKSPACE_DRAFTS_KEY, '{broken');
    expect(readWorkspaceDraft('S1', 'story', storage).notice).toContain('格式无法读取');
    expect(storage.getItem(`${WORKSPACE_DRAFTS_KEY}_corrupt`)).toBe('{broken');
    storage.setItem(WORKSPACE_DRAFTS_KEY, JSON.stringify({ version: 1, records: {} }));
    const failing = { ...storage, setItem: () => { throw new DOMException('quota', 'QuotaExceededError'); } } as Storage;
    expect(writeWorkspaceDraft({ scope: 'S1', document: 'story', baseRevision: 0, baseline: '', content: {} }, failing))
      .toContain('草稿保存失败');
    expect(JSON.parse(storage.getItem(WORKSPACE_DRAFTS_KEY)!).records).toEqual({});
  });

  it('容量达到上限时拒绝新增，不驱逐其他未保存记录', () => {
    const storage = memoryStorage();
    for (let index = 0; index < 128; index += 1) {
      expect(writeWorkspaceDraft({ scope: `S${index}`, document: 'story', baseRevision: 0, baseline: '', content: {} }, storage)).toBe('');
    }
    expect(writeWorkspaceDraft({ scope: 'new', document: 'story', baseRevision: 0, baseline: '', content: {} }, storage)).toContain('上限');
    expect(Object.keys(JSON.parse(storage.getItem(WORKSPACE_DRAFTS_KEY)!).records)).toHaveLength(128);
  });

  it('成功提交后只清理匹配的草稿记录', () => {
    const storage = memoryStorage();
    writeWorkspaceDraft({ scope: 'S1', document: 'story', baseRevision: 1, baseline: '', content: {} }, storage);
    writeWorkspaceDraft({ scope: 'S1', document: 'speech', baseRevision: 2, baseline: '', content: {} }, storage);
    expect(clearWorkspaceDraft('S1', 'story', storage)).toBe('');
    expect(readWorkspaceDraft('S1', 'story', storage).draft).toBeNull();
    expect(readWorkspaceDraft('S1', 'speech', storage).draft).not.toBeNull();
  });
});
