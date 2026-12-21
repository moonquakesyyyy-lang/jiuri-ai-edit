// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { nextTick } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import AgentChatView from '../views/AgentChatView.vue';
import SubtitleWorkspace from '../components/agent/SubtitleWorkspace.vue';
import VideoPreviewModal from '../components/common/VideoPreviewModal.vue';
import { useAgentSessionStore } from '../stores/agent-session-store';
import { useAppStore } from '../stores/app-state';
import { agentSessionApi, type AgentSessionSnapshot } from '../services/agent-session-api';
import { apiClient } from '../services/api-client';
import { desktopBridge } from '../services/desktop-bridge';

const wrappers: VueWrapper[] = [];
function snapshot(sid = 'S1'): AgentSessionSnapshot {
  return { session: { session_id: sid, workspace: 'agent', state: 'idle', material_root: '', output_dir: '',
    plan_revision: 0, asset_manifest_revision: 1, last_run_id: '' },
    manifest: { revision: 1, assets: [{ asset_id: 'book-a', name: '阅读A.mp4', path: '/reading-a.mp4', duration: 4 },
      { asset_id: 'book-b', name: '阅读B.mp4', path: '/reading-b.mp4', duration: 4 }], errors: [] },
    plan: null, pending_confirmations: [], tools: [], active_run_id: '', watching_tasks: [], events_seq: 0 };
}
function render() {
  const wrapper = mount(AgentChatView);
  wrappers.push(wrapper);
  return wrapper;
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}
function resultEvent(kind: string, state: string, path = '/out/字幕.srt') {
  return { session_id: 'S1', run_id: '', seq: 1, timestamp: '', type: 'execution_result', payload: {
    task_id: 'T-subtitle', kind, state, output_dir: '/out', text: '字幕结果',
    files: state === 'succeeded' ? [{ index: 0, path, name: path.split('/').pop(), exists: true, size_bytes: 100 }] : [],
    error: state === 'failed' ? { code: 'E_INTERRUPTED', message: '执行因服务重启中断' } : null,
  } };
}
beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  useAppStore().currentView = 'agent-chat';
  vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
  vi.spyOn(agentSessionApi, 'getSession').mockImplementation(async sid => snapshot(sid));
  vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
  vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.spyOn(agentSessionApi, 'callTool');
  vi.spyOn(agentSessionApi, 'decide');
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
});
afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('字幕工作区父页面集成', () => {
  it('连续定位时先发的播放地址晚到仍保留最后一次定位', async () => {
    const first = deferred<any>();
    const second = deferred<any>();
    vi.spyOn(apiClient, 'getAsset').mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const wrapper = render();
    await flushPromises();
    const workspace = wrapper.getComponent(SubtitleWorkspace);
    workspace.vm.$emit('preview-position', 'book-a', .2);
    workspace.vm.$emit('preview-position', 'book-b', 1.2);
    second.resolve({ path: '/reading-b.mp4', media_url: 'https://local.test/b.mp4' });
    await flushPromises();
    first.resolve({ path: '/reading-a.mp4', media_url: 'https://local.test/a.mp4' });
    await flushPromises();
    const modal = wrapper.getComponent(VideoPreviewModal);
    expect(modal.props('videoUrl')).toBe('https://local.test/b.mp4');
    expect(modal.props('filePath')).toBe('/reading-b.mp4');
    expect(modal.props('initialTime')).toBe(1.2);
  });

  it('预览响应在关闭或切会话后返回不重新打开旧素材', async () => {
    const response = deferred<any>();
    vi.spyOn(apiClient, 'getAsset').mockReturnValue(response.promise);
    const wrapper = render();
    await flushPromises();
    wrapper.getComponent(SubtitleWorkspace).vm.$emit('preview-position', 'book-a', .2);
    await nextTick();
    wrapper.getComponent(VideoPreviewModal).vm.$emit('close');
    const store = useAgentSessionStore();
    store.snapshot = snapshot('S2');
    store.sessionId = 'S2';
    await nextTick();
    response.resolve({ path: '/reading-a.mp4', media_url: 'https://local.test/a.mp4' });
    await flushPromises();
    expect(wrapper.getComponent(VideoPreviewModal).props('isOpen')).toBe(false);
    expect(wrapper.getComponent(VideoPreviewModal).props('videoUrl')).toBe('');
  });

  it('字幕工作区准备确认后父页面显示执行摘要并等待用户点击', async () => {
    const wrapper = render();
    await flushPromises();
    useAgentSessionStore().snapshot!.pending_confirmations = [{ confirmation_id: 'C-subtitle', action: 'export_subtitle',
      args: { revision: 1, format: 'srt' }, digest: 'digest', state: 'pending' }];
    await wrapper.get('[data-testid="show-subtitle-workspace"]').trigger('click');
    wrapper.getComponent(SubtitleWorkspace).vm.$emit('confirm-export');
    await flushPromises();
    expect(wrapper.get('[data-testid="agent-plan-workspace"]').attributes('style') || '').not.toContain('display: none');
    expect(wrapper.get('[data-testid="execution-confirmation"]').attributes('data-confirmation-id')).toBe('C-subtitle');
    expect(agentSessionApi.decide).not.toHaveBeenCalled();
  });

  it('SRT 成功结果提供字幕文件入口并不进入播放器或音频处理', async () => {
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ events: [resultEvent('subtitle_srt', 'succeeded')], latest_seq: 1 });
    const open = vi.spyOn(desktopBridge, 'openPath').mockResolvedValue(undefined);
    const media = vi.spyOn(apiClient, 'getOutputMediaUrl');
    const wrapper = render();
    await flushPromises();
    const row = wrapper.get('[data-testid="execution-result"]');
    expect(row.find('[data-testid="result-preview"]').exists()).toBe(false);
    expect(row.find('[data-testid="result-audio"]').exists()).toBe(false);
    await row.get('[data-testid="result-open-subtitle"]').trigger('click');
    expect(open).toHaveBeenCalledWith('/out/字幕.srt');
    expect(media).not.toHaveBeenCalled();
    expect(wrapper.getComponent(VideoPreviewModal).props('isOpen')).toBe(false);
  });

  it('字幕中断结果回到工作区重新核对，旧剪辑重试工具不被调用', async () => {
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({ events: [resultEvent('subtitle_video', 'failed')], latest_seq: 1 });
    const wrapper = render();
    await flushPromises();
    const row = wrapper.get('[data-testid="execution-result"]');
    expect(row.find('[data-testid="retry-execution"]').exists()).toBe(false);
    await row.get('[data-testid="retry-subtitle-export"]').trigger('click');
    expect(wrapper.getComponent(SubtitleWorkspace).props('active')).toBe(true);
    expect(agentSessionApi.callTool).not.toHaveBeenCalled();
    expect(agentSessionApi.decide).not.toHaveBeenCalled();
  });
});
