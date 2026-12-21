// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { nextTick, reactive } from 'vue';
import SpeechDraftWorkspace from '../components/agent/SpeechDraftWorkspace.vue';
import type { SpeechDraftContent, SpeechDraftDocument } from '../types/speech';
import { readWorkspaceDraft, WORKSPACE_DRAFTS_KEY, writeWorkspaceDraft } from '../utils/workspace-drafts';

const STORAGE_KEY = 'jiuri_speech_drafts_v1';

let store: {
  sessionId: string;
  snapshot: {
    session: { session_id: string };
    speech_draft?: SpeechDraftDocument | null;
    speech_generations?: [];
    speech_audio_assets?: [];
    pending_confirmations?: [];
  };
  callTool: ReturnType<typeof vi.fn>;
};
vi.mock('../stores/agent-session-store', () => ({ useAgentSessionStore: () => store }));

const wrappers: VueWrapper[] = [];

function document(revision = 1, title = '家庭阅读口播', sid = 'S1'): SpeechDraftDocument {
  return {
    speech_id: `speech-${sid}`,
    session_id: sid,
    revision,
    schema_version: 1,
    title,
    script: '第一段口播。\n\n第二段口播。',
    character_source: '',
    segments: [
      { segment_id: 'seg-1', order: 0, text: '第一段口播。' },
      { segment_id: 'seg-2', order: 1, text: '第二段口播。' },
    ],
    created_at: '',
    updated_at: '',
  };
}

function result(value: SpeechDraftDocument) {
  return { ok: true, result: { speech_draft: value } };
}

function content(title = '本地未保存', script = '本地新文稿。') {
  return {
    schema_version: 1 as const,
    title,
    script,
    character_source: '',
    segments: [{ segment_id: 'local-seg', order: 0, text: script }],
  };
}

function render() {
  const wrapper = mount(SpeechDraftWorkspace);
  wrappers.push(wrapper);
  return wrapper;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

beforeEach(() => {
  localStorage.clear();
  store = reactive({
    sessionId: 'S1',
    snapshot: { session: { session_id: 'S1' }, speech_draft: null },
    callTool: vi.fn(),
  });
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unexpected request')));
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  expect(fetch).not.toHaveBeenCalled();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('口播文稿工作区', () => {
  it('文稿按段落生成 segments 并创建 v1', async () => {
    store.callTool.mockImplementation(async (_tool, args) => {
      const content = args.content;
      return result({
        ...document(1, content.title),
        script: content.script,
        character_source: content.character_source,
        segments: content.segments,
      });
    });
    const wrapper = render();
    await wrapper.get('[data-testid="speech-draft-title"]').setValue('家庭阅读口播');
    await wrapper.get('[data-testid="speech-draft-script"]').setValue('第一段口播。\n\n第二段口播。');
    await wrapper.get('[data-testid="speech-draft-split"]').trigger('click');
    expect(wrapper.findAll('[data-testid="speech-segment"]')).toHaveLength(2);
    await wrapper.get('[data-testid="speech-draft-save"]').trigger('click');
    await flushPromises();

    expect(store.callTool).toHaveBeenCalledWith('prepare_speech_draft', expect.objectContaining({
      base_revision: 0,
      source_text: '第一段口播。\n\n第二段口播。',
      client_request_id: expect.any(String),
      content: expect.objectContaining({
        schema_version: 1,
        title: '家庭阅读口播',
        segments: [
          expect.objectContaining({ order: 0, text: '第一段口播。' }),
          expect.objectContaining({ order: 1, text: '第二段口播。' }),
        ],
      }),
    }));
    expect(wrapper.get('[data-testid="speech-draft-status"]').text()).toBe('已保存文稿 v1');
    expect(wrapper.find('[data-testid="speech-generation-panel"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="speech-render-panel"]').exists()).toBe(true);
  });

  it('内容编辑使用当前 revision CAS，冲突保留输入', async () => {
    store.snapshot.speech_draft = document(2);
    store.callTool.mockRejectedValueOnce(new Error('口播文稿已更新，请重新读取'));
    const wrapper = render();
    await wrapper.get('[data-testid="speech-draft-title"]').setValue('保留当前标题');
    await wrapper.get('[data-testid="speech-draft-save"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('update_speech_draft', expect.objectContaining({
      base_revision: 2,
      content: expect.objectContaining({ title: '保留当前标题' }),
    }));
    expect(wrapper.get('[data-testid="speech-draft-error"]').text()).toContain('口播文稿已更新');
    expect(wrapper.get('[data-testid="speech-draft-title"]').element).toHaveProperty('value', '保留当前标题');
  });

  it('分段可新增、删除、排序，未确认替换时停止重新分段', async () => {
    store.snapshot.speech_draft = document(1);
    const wrapper = render();
    await wrapper.get('[data-testid="speech-add-segment"]').trigger('click');
    expect(wrapper.findAll('[data-testid="speech-segment"]')).toHaveLength(3);
    const newCard = wrapper.findAll('[data-testid="speech-segment"]')[2];
    await newCard.get('textarea').setValue('第三段口播。');
    await newCard.findAll('button')[0].trigger('click');
    expect(wrapper.findAll('[data-testid="speech-segment"]')[1].get('textarea').element)
      .toHaveProperty('value', '第三段口播。');
    await wrapper.get('[data-testid="speech-draft-split"]').trigger('click');
    expect(wrapper.get('[data-testid="speech-draft-error"]').text()).toContain('确认替换现有分段');
  });

  it('会话切换保留未保存文稿并隔离服务器草稿', async () => {
    store.snapshot.speech_draft = document(2);
    const wrapper = render();
    await wrapper.get('[data-testid="speech-draft-title"]').setValue('S1 未保存');
    store.sessionId = 'S2';
    store.snapshot = { session: { session_id: 'S2' }, speech_draft: document(1, 'S2 文稿', 'S2') };
    await nextTick();
    expect(wrapper.get('[data-testid="speech-draft-title"]').element).toHaveProperty('value', 'S2 文稿');
    store.sessionId = 'S1';
    store.snapshot = { session: { session_id: 'S1' }, speech_draft: document(3) };
    await nextTick();
    expect(wrapper.get('[data-testid="speech-draft-title"]').element).toHaveProperty('value', 'S1 未保存');
  });

  it('刷新后按 session 与 baseRevision 恢复未保存文稿', async () => {
    store.snapshot.speech_draft = document(2);
    const first = render();
    await first.get('[data-testid="speech-draft-title"]').setValue('刷新后保留的口播');
    await first.get('[data-testid="speech-draft-script"]').setValue('刷新后保留的文稿内容。');
    await nextTick();
    const stored = JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}');
    expect(stored.version).toBe(1);
    expect(stored.records.S1).toMatchObject({
      baseRevision: 2,
      speechId: 'speech-S1',
      content: expect.objectContaining({ title: '刷新后保留的口播', script: '刷新后保留的文稿内容。' }),
    });
    first.unmount();
    wrappers.splice(0);

    const restored = render();
    expect(restored.get('[data-testid="speech-draft-title"]').element).toHaveProperty('value', '刷新后保留的口播');
    expect(restored.get('[data-testid="speech-draft-script"]').element).toHaveProperty('value', '刷新后保留的文稿内容。');
    expect(restored.get('[data-testid="speech-draft-status"]').text()).toBe('已恢复未保存口播文稿');
    expect(restored.find('[data-testid="speech-draft-unsaved"]').exists()).toBe(true);
  });

  it('服务器版本更新时不覆盖本地稿，保存冲突后继续保留并按新版本提示', async () => {
    store.snapshot.speech_draft = document(2);
    const wrapper = render();
    await wrapper.get('[data-testid="speech-draft-title"]').setValue('冲突前本地稿');
    await nextTick();
    store.snapshot.speech_draft = document(3, '服务器版本3');
    await nextTick();
    expect(wrapper.get('[data-testid="speech-draft-title"]').element).toHaveProperty('value', '冲突前本地稿');
    expect(wrapper.get('[data-testid="speech-draft-new-version"]').text()).toContain('v3');
    expect(JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}').records.S1.baseRevision).toBe(2);
  });

  it('保存响应返回前继续编辑时保留新输入并在刷新后恢复当前稿', async () => {
    store.snapshot.speech_draft = document(2);
    const gate = deferred<unknown>();
    let submittedContent: any;
    store.callTool.mockImplementation(async (_tool, args) => {
      submittedContent = args.content;
      return gate.promise;
    });
    const first = render();
    await first.get('[data-testid="speech-draft-title"]').setValue('提交时的标题');
    void first.get('[data-testid="speech-draft-save"]').trigger('click');
    await nextTick();
    await first.get('[data-testid="speech-draft-title"]').setValue('保存过程中继续输入');
    gate.resolve(result({
      ...document(3, submittedContent.title),
      script: submittedContent.script,
      character_source: submittedContent.character_source,
      segments: submittedContent.segments,
    }));
    await flushPromises();
    expect(first.get('[data-testid="speech-draft-title"]').element)
      .toHaveProperty('value', '保存过程中继续输入');
    expect(first.find('[data-testid="speech-draft-unsaved"]').exists()).toBe(true);
    const stored = JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}');
    expect(stored.records.S1.baseRevision).toBe(3);
    expect(stored.records.S1.content.title).toBe('保存过程中继续输入');

    store.snapshot.speech_draft = {
      ...document(3, submittedContent.title),
      script: submittedContent.script,
      character_source: submittedContent.character_source,
      segments: submittedContent.segments,
    };
    first.unmount();
    wrappers.splice(0);
    const restored = render();
    expect(restored.get('[data-testid="speech-draft-title"]').element)
      .toHaveProperty('value', '保存过程中继续输入');
  });

  it('重载未保存文稿需要显式勾选替换', async () => {
    store.snapshot.speech_draft = document(2);
    const wrapper = render();
    await wrapper.get('[data-testid="speech-draft-title"]').setValue('本地新输入');
    await wrapper.get('[data-testid="speech-draft-reload"]').trigger('click');
    expect(store.callTool).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="speech-draft-error"]').text()).toContain('确认替换');
    await wrapper.get('[data-testid="speech-draft-confirm-reload"]').setValue(true);
    store.callTool.mockResolvedValue(result(document(2)));
    await wrapper.get('[data-testid="speech-draft-reload"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="speech-draft-title"]').element).toHaveProperty('value', '家庭阅读口播');
    expect(wrapper.find('[data-testid="speech-draft-unsaved"]').exists()).toBe(false);
  });

  it('损坏草稿存储备份原文并从服务器安全恢复', async () => {
    localStorage.setItem(STORAGE_KEY, '{"version":1');
    store.snapshot.speech_draft = document(2);
    const wrapper = render();
    expect(wrapper.get('[data-testid="speech-draft-title"]').element).toHaveProperty('value', '家庭阅读口播');
    expect(wrapper.get('[data-testid="speech-draft-storage-notice"]').text()).toContain('存储内容损坏');
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
    expect(localStorage.getItem('jiuri_speech_drafts_v1_corrupt')).toBe('{"version":1');
  });

  it('刷新时快照未到也恢复本地旧版本，后到新版本不改旧 revision 和基线', async () => {
    writeWorkspaceDraft({
      scope: 'S1', document: 'speech', documentId: 'speech-S1', baseRevision: 2,
      baseline: JSON.stringify(content('旧服务器标题', '旧服务器文稿。')),
      content: content('本地未保存', '本地新文稿。'), pendingRequest: null,
    });
    const wrapper = render();
    expect(wrapper.get('[data-testid="speech-draft-title"]').element).toHaveProperty('value', '本地未保存');
    expect(wrapper.get('[data-testid="speech-draft-status"]').text()).toBe('已恢复未保存口播文稿');

    store.snapshot.speech_draft = document(4, '服务器新稿');
    await nextTick();
    expect(wrapper.get('[data-testid="speech-draft-title"]').element).toHaveProperty('value', '本地未保存');
    expect(wrapper.get('[data-testid="speech-draft-new-version"]').text()).toContain('v4');

    store.callTool.mockRejectedValueOnce(new Error('口播文稿已更新，请重新读取'));
    await wrapper.get('[data-testid="speech-draft-save"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('update_speech_draft', expect.objectContaining({
      base_revision: 2,
      content: expect.objectContaining({ title: '本地未保存' }),
    }));
    const saved = readWorkspaceDraft<ReturnType<typeof content>>('S1', 'speech').draft;
    expect(saved?.baseRevision).toBe(2);
    expect(saved?.baseline).toContain('旧服务器标题');
  });

  it('失败保存的请求 id 刷新后复用，且 S1/S2 会话切换不串用', async () => {
    store.snapshot.speech_draft = document(2);
    const first = render();
    await first.get('[data-testid="speech-draft-title"]').setValue('S1 待重试');
    store.callTool.mockRejectedValueOnce(new Error('网络中断'));
    await first.get('[data-testid="speech-draft-save"]').trigger('click');
    await flushPromises();
    const firstId = store.callTool.mock.calls[0][1].client_request_id as string;
    first.unmount();
    wrappers.splice(0);

    const restored = render();
    expect(restored.get('[data-testid="speech-draft-title"]').element).toHaveProperty('value', 'S1 待重试');
    store.callTool.mockRejectedValueOnce(new Error('网络中断'));
    await restored.get('[data-testid="speech-draft-save"]').trigger('click');
    await flushPromises();
    expect(store.callTool.mock.calls[1][1].client_request_id).toBe(firstId);

    store.sessionId = 'S2';
    store.snapshot = { session: { session_id: 'S2' }, speech_draft: document(1, 'S2 文稿', 'S2') };
    await nextTick();
    await restored.get('[data-testid="speech-draft-title"]').setValue('S2 待重试');
    expect(readWorkspaceDraft('S2', 'speech').draft?.pendingRequest).toBeNull();
    store.callTool.mockRejectedValueOnce(new Error('网络中断'));
    await restored.get('[data-testid="speech-draft-save"]').trigger('click');
    await flushPromises();
    const secondId = store.callTool.mock.calls[2][1].client_request_id as string;
    expect(secondId).not.toBe(firstId);

    store.sessionId = 'S1';
    store.snapshot = { session: { session_id: 'S1' }, speech_draft: document(3) };
    await nextTick();
    store.callTool.mockRejectedValueOnce(new Error('网络中断'));
    await restored.get('[data-testid="speech-draft-save"]').trigger('click');
    await flushPromises();
    expect(store.callTool.mock.calls[3][1].client_request_id).toBe(firstId);
  });

  it('坏本地基线不崩溃并保留本地稿与旧 revision', async () => {
    writeWorkspaceDraft({
      scope: 'S1', document: 'speech', documentId: 'speech-S1', baseRevision: 5,
      baseline: '{', content: content('坏基线本地稿', '仍可恢复。'), pendingRequest: null,
    });
    const wrapper = render();
    expect(wrapper.get('[data-testid="speech-draft-title"]').element).toHaveProperty('value', '坏基线本地稿');
    expect(wrapper.get('[data-testid="speech-draft-status"]').text()).toBe('已恢复未保存口播文稿');
    expect(wrapper.text()).toContain('文稿 v5');
  });

  it('坏本地内容安全回退服务器文稿', async () => {
    writeWorkspaceDraft({
      scope: 'S1', document: 'speech', documentId: 'speech-S1', baseRevision: 7,
      baseline: JSON.stringify(content('坏基线标题')), content: { schema_version: 1, title: '坏', script: '坏', segments: 'bad' },
      pendingRequest: null,
    });
    store.snapshot.speech_draft = document(2);
    const wrapper = render();
    expect(wrapper.get('[data-testid="speech-draft-title"]').element).toHaveProperty('value', '家庭阅读口播');
    expect(wrapper.find('[data-testid="speech-draft-error"]').exists()).toBe(false);
  });

  it('unified 写入失败显示恢复入口，重试后保存本地稿', async () => {
    store.snapshot.speech_draft = document(2);
    const originalSetItem = localStorage.setItem.bind(localStorage);
    const setItem = vi.spyOn(localStorage, 'setItem').mockImplementation((key, value) => {
      if (key === WORKSPACE_DRAFTS_KEY) throw new Error('quota exceeded');
      originalSetItem(key, value);
    });
    const wrapper = render();
    await wrapper.get('[data-testid="speech-draft-title"]').setValue('恢复入口重试标题');
    expect(wrapper.find('[data-testid="speech-storage-retry"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="speech-draft-storage-notice"]').text()).toContain('quota exceeded');
    expect(readWorkspaceDraft('S1', 'speech').draft).toBeNull();

    setItem.mockRestore();
    await wrapper.get('[data-testid="speech-storage-retry"]').trigger('click');
    await nextTick();
    expect(readWorkspaceDraft<SpeechDraftContent>('S1', 'speech').draft?.content.title)
      .toBe('恢复入口重试标题');
    expect(wrapper.find('[data-testid="speech-draft-storage-notice"]').exists()).toBe(false);
  });
});
