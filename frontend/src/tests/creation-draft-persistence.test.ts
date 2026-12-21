import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import {
  CREATION_DRAFTS_CORRUPT_STORAGE_KEY,
  CREATION_DRAFTS_STORAGE_KEY,
  MAX_AGENT_DRAFT_SESSIONS,
  MAX_DRAFT_TEXT_LENGTH,
  MAX_PROMPT_QUEUE,
  MAX_SERIALIZED_DRAFT_LENGTH,
  useCreationHandoffStore,
} from '../stores/creation-handoff-store';

function useFreshStore() {
  const pinia = createPinia();
  setActivePinia(pinia);
  return { pinia, store: useCreationHandoffStore() };
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('创作草稿持久化', () => {
  it('刷新后恢复首页、待接收队列和当前 Agent 会话草稿', () => {
    const first = useFreshStore();
    first.store.setHomeDraft('首页选题：图书开箱');
    expect(first.store.stagePrompt('补上封面特写')).toBe(true);
    expect(first.store.setAgentDraft('session-a', '保留这段未发送内容')).toBe(true);
    expect(first.store.pendingCount).toBe(1);
    first.store.$dispose();

    const stored = JSON.parse(localStorage.getItem(CREATION_DRAFTS_STORAGE_KEY) ?? '{}');
    expect(stored).toEqual({
      version: 1,
      homeDraft: '首页选题：图书开箱',
      prompts: ['补上封面特写'],
      agentDrafts: { 'session-a': '保留这段未发送内容' },
    });

    const restored = useFreshStore().store;
    expect(restored.homeDraft).toBe('首页选题：图书开箱');
    expect(restored.pendingPrompt).toBe('补上封面特写');
    expect(restored.getAgentDraft('session-a')).toBe('保留这段未发送内容');
  });

  it('刷新后恢复画布模式，兼容旧草稿记录', () => {
    const first = useFreshStore();
    first.store.setHomeDraft('图书阅读视频目标');
    first.store.creationMode = 'canvas';
    first.store.$dispose();

    const restored = useFreshStore().store;
    expect(restored.creationMode).toBe('canvas');
    expect(restored.homeDraft).toBe('图书阅读视频目标');
    localStorage.setItem(CREATION_DRAFTS_STORAGE_KEY,
      JSON.stringify({ version: 1, homeDraft: '旧版目标', prompts: [], agentDrafts: {} }));
    const previous = useFreshStore().store;
    expect(previous.homeDraft).toBe('旧版目标');
    expect(previous.creationMode).toBe('generate');
  });

  it('已接收草稿从队列移除并持久化，后续待接收项刷新后仍在', () => {
    const first = useFreshStore();
    first.store.stagePrompt('第一条');
    first.store.stagePrompt('第二条');
    expect(first.store.pendingPrompt).toBe('第一条');
    expect(first.store.pendingCount).toBe(2);
    expect(first.store.consumePrompt()).toBe('第一条');
    expect(first.store.pendingCount).toBe(1);
    first.store.$dispose();

    const second = useFreshStore().store;
    expect(second.pendingPrompt).toBe('第二条');
    expect(second.consumePrompt()).toBe('第二条');
    expect(second.pendingPrompt).toBe('');
    expect(JSON.parse(localStorage.getItem(CREATION_DRAFTS_STORAGE_KEY) ?? '{}').prompts)
      .toEqual([]);
  });

  it('不同 Agent 会话的草稿相互隔离，可单独清除', () => {
    const first = useFreshStore();
    first.store.setAgentDraft('session-a', '会话 A 草稿');
    first.store.setAgentDraft('session-b', '会话 B 草稿');
    first.store.clearAgentDraft('session-a');
    expect(first.store.getAgentDraft('session-a')).toBe('');
    expect(first.store.getAgentDraft('session-b')).toBe('会话 B 草稿');
    first.store.$dispose();

    const restored = useFreshStore().store;
    expect(restored.getAgentDraft('session-a')).toBe('');
    expect(restored.getAgentDraft('session-b')).toBe('会话 B 草稿');
  });

  it('畸形 JSON 会备份原值并从空白草稿安全恢复', () => {
    localStorage.setItem(CREATION_DRAFTS_STORAGE_KEY, '{"version":1');
    const store = useFreshStore().store;

    expect(store.homeDraft).toBe('');
    expect(store.pendingPrompt).toBe('');
    expect(store.draftStorageError).toContain('内容损坏');
    expect(localStorage.getItem(CREATION_DRAFTS_STORAGE_KEY)).toBeNull();
    expect(localStorage.getItem(CREATION_DRAFTS_CORRUPT_STORAGE_KEY)).toBe('{"version":1');

    store.setHomeDraft('恢复后的新草稿');
    expect(JSON.parse(localStorage.getItem(CREATION_DRAFTS_STORAGE_KEY) ?? '{}').homeDraft)
      .toBe('恢复后的新草稿');
  });

  it('字段类型不合法时备份原值，不加载半份坏数据', () => {
    const raw = JSON.stringify({
      version: 1,
      homeDraft: 42,
      prompts: ['仍可能有用的草稿'],
      agentDrafts: { 'session-a': '会话草稿' },
    });
    localStorage.setItem(CREATION_DRAFTS_STORAGE_KEY, raw);
    const store = useFreshStore().store;

    expect(store.homeDraft).toBe('');
    expect(store.pendingPrompt).toBe('');
    expect(store.getAgentDraft('session-a')).toBe('');
    expect(store.draftStorageError).toContain('内容损坏');
    expect(localStorage.getItem(CREATION_DRAFTS_CORRUPT_STORAGE_KEY)).toBe(raw);
  });

  it('localStorage 写入失败时保持内存草稿并提供可理解提示', () => {
    const store = useFreshStore().store;
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('Quota exceeded', 'QuotaExceededError');
    });

    expect(store.setAgentDraft('session-a', '仍应留在输入框')).toBe(true);
    expect(store.getAgentDraft('session-a')).toBe('仍应留在输入框');
    expect(store.draftStorageError).toBe('草稿保存在当前窗口，恢复存储后可继续保存');
  });

  it('超长更新保留完整内存原文并维持上一有效持久化版本', () => {
    const store = useFreshStore().store;
    expect(store.setAgentDraft('session-a', '上一有效版本')).toBe(true);
    const previousStoredValue = localStorage.getItem(CREATION_DRAFTS_STORAGE_KEY);
    const longDraft = '长'.repeat(MAX_DRAFT_TEXT_LENGTH + 1);
    expect(store.setAgentDraft('session-a', longDraft)).toBe(true);

    expect(store.getAgentDraft('session-a')).toBe(longDraft);
    expect(store.draftStorageError).toContain('已保留在当前窗口');
    expect(localStorage.getItem(CREATION_DRAFTS_STORAGE_KEY)).toBe(previousStoredValue);
    store.$dispose();

    const restored = useFreshStore().store;
    expect(restored.getAgentDraft('session-a')).toBe('上一有效版本');
  });

  it('空输入与满队列返回 false，已有队列和持久化顺序保持不变', () => {
    const store = useFreshStore().store;
    expect(store.stagePrompt('   ')).toBe(false);
    for (let index = 0; index < MAX_PROMPT_QUEUE; index += 1) {
      expect(store.stagePrompt(`待接收 ${index}`)).toBe(true);
    }
    expect(store.stagePrompt('第 21 条')).toBe(false);

    expect(store.pendingPrompt).toBe('待接收 0');
    expect(store.pendingCount).toBe(MAX_PROMPT_QUEUE);
    const persistedPrompts =
      JSON.parse(localStorage.getItem(CREATION_DRAFTS_STORAGE_KEY) ?? '{}').prompts;
    expect(persistedPrompts).toHaveLength(MAX_PROMPT_QUEUE);
    expect(persistedPrompts[0]).toBe('待接收 0');
    expect(persistedPrompts[MAX_PROMPT_QUEUE - 1]).toBe(
      `待接收 ${MAX_PROMPT_QUEUE - 1}`,
    );
    expect(store.draftStorageError).toContain(`已达 ${MAX_PROMPT_QUEUE} 条`);
  });

  it('危险 sessionId 按 own property 读写，不读取对象原型值', () => {
    const first = useFreshStore().store;
    expect(first.getAgentDraft('__proto__')).toBe('');
    expect(first.getAgentDraft('toString')).toBe('');

    first.setAgentDraft('__proto__', '原型键自有草稿');
    first.setAgentDraft('toString', '字符串键自有草稿');
    expect(first.getAgentDraft('__proto__')).toBe('原型键自有草稿');
    expect(first.getAgentDraft('toString')).toBe('字符串键自有草稿');
    first.$dispose();

    const restored = useFreshStore().store;
    expect(restored.getAgentDraft('__proto__')).toBe('原型键自有草稿');
    expect(restored.getAgentDraft('toString')).toBe('字符串键自有草稿');

    const stored = JSON.parse(localStorage.getItem(CREATION_DRAFTS_STORAGE_KEY) ?? '{}');
    expect(Object.prototype.hasOwnProperty.call(stored.agentDrafts, '__proto__')).toBe(true);
    expect(Object.prototype.hasOwnProperty.call(stored.agentDrafts, 'toString')).toBe(true);
    expect(stored.agentDrafts.__proto__).toBe('原型键自有草稿');
    expect(stored.agentDrafts.toString).toBe('字符串键自有草稿');
    expect(Object.prototype.toString).toBeTypeOf('function');
  });

  it('第 101 个会话拒绝内存接收，pending 队列保持原顺序和内容', () => {
    const store = useFreshStore().store;
    expect(store.stagePrompt('尚未接收的草稿')).toBe(true);
    expect(store.setAgentDraft('   ', '缺少会话标识')).toBe(false);
    for (let index = 0; index < MAX_AGENT_DRAFT_SESSIONS; index += 1) {
      expect(store.setAgentDraft(`session-${index}`, `会话草稿 ${index}`)).toBe(true);
    }

    expect(store.getAgentDraft('session-100')).toBe('');
    expect(store.setAgentDraft('session-100', '第 101 个会话草稿')).toBe(false);
    expect(store.getAgentDraft('session-100')).toBe('');
    expect(store.pendingPrompt).toBe('尚未接收的草稿');
    expect(store.pendingCount).toBe(1);
    expect(store.draftStorageError).toContain(`${MAX_AGENT_DRAFT_SESSIONS} 个会话草稿`);

    const persisted = JSON.parse(localStorage.getItem(CREATION_DRAFTS_STORAGE_KEY) ?? '{}');
    expect(Object.keys(persisted.agentDrafts)).toHaveLength(MAX_AGENT_DRAFT_SESSIONS);
    expect(persisted.prompts).toEqual(['尚未接收的草稿']);
  });

  it('读取前拒绝超长原始存储并保留恢复副本', () => {
    const raw = ' '.repeat(MAX_SERIALIZED_DRAFT_LENGTH + 1);
    localStorage.setItem(CREATION_DRAFTS_STORAGE_KEY, raw);

    const store = useFreshStore().store;
    expect(store.homeDraft).toBe('');
    expect(store.draftStorageError).toContain('内容损坏');
    expect(localStorage.getItem(CREATION_DRAFTS_CORRUPT_STORAGE_KEY)).toBe(raw);
  });

  it('读取时拒绝超出队列数量的 schema 并从空白草稿恢复', () => {
    const raw = JSON.stringify({
      version: 1,
      homeDraft: '',
      prompts: Array.from({ length: MAX_PROMPT_QUEUE + 1 }, (_, index) => `草稿 ${index}`),
      agentDrafts: {},
    });
    localStorage.setItem(CREATION_DRAFTS_STORAGE_KEY, raw);

    const store = useFreshStore().store;
    expect(store.pendingCount).toBe(0);
    expect(store.pendingPrompt).toBe('');
    expect(store.draftStorageError).toContain('内容损坏');
    expect(localStorage.getItem(CREATION_DRAFTS_CORRUPT_STORAGE_KEY)).toBe(raw);
  });

  it('window 不可用时 API 保持可用并由 draftStorageError 提示窗口内保存', () => {
    vi.stubGlobal('window', undefined);
    const store = useFreshStore().store;

    expect(() => store.setHomeDraft('仅当前窗口')).not.toThrow();
    expect(store.homeDraft).toBe('仅当前窗口');
    expect(store.stagePrompt('无存储环境')).toBe(true);
    expect(store.pendingCount).toBe(1);
    expect(store.consumePrompt()).toBe('无存储环境');
    expect(store.draftStorageError).toBe('草稿保存在当前窗口，恢复存储后可继续保存');
  });

  it('clear 同时清空内存与两个存储键', () => {
    const store = useFreshStore().store;
    store.setHomeDraft('首页草稿');
    store.stagePrompt('交接草稿');
    store.setAgentDraft('session-a', '会话草稿');
    localStorage.setItem(CREATION_DRAFTS_CORRUPT_STORAGE_KEY, '旧恢复数据');

    store.clear();

    expect(store.homeDraft).toBe('');
    expect(store.pendingPrompt).toBe('');
    expect(store.getAgentDraft('session-a')).toBe('');
    expect(localStorage.getItem(CREATION_DRAFTS_STORAGE_KEY)).toBeNull();
    expect(localStorage.getItem(CREATION_DRAFTS_CORRUPT_STORAGE_KEY)).toBeNull();
  });
});
