// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import AgentChatView from '../views/AgentChatView.vue';
import SpeechDraftWorkspace from '../components/agent/SpeechDraftWorkspace.vue';
import SubtitleWorkspace from '../components/agent/SubtitleWorkspace.vue';
import { agentSessionApi, type AgentSessionSnapshot } from '../services/agent-session-api';
import { useAnalysisStore } from '../stores/analysis-store';
import { useReplicateStore } from '../stores/replicate-store';

vi.mock('../stores/app-state', () => ({ useAppStore: () => ({ addToast: vi.fn() }) }));

const wrappers: VueWrapper[] = [];

function snapshot(): AgentSessionSnapshot {
  return {
    session: {
      session_id: 'S1', workspace: 'agent', state: 'idle', material_root: '', output_dir: '',
      plan_revision: 0, asset_manifest_revision: 0, last_run_id: '',
    },
    manifest: { revision: 0, assets: [], errors: [] },
    plan: null,
    speech_draft: {
      speech_id: 'speech-1', session_id: 'S1', revision: 2, schema_version: 1,
      title: '家庭阅读口播', script: '第一段。第二段。', character_source: '',
      segments: [
        { segment_id: 'seg-1', order: 0, text: '第一段。' },
        { segment_id: 'seg-2', order: 1, text: '第二段。' },
      ],
      created_at: '', updated_at: '',
    },
    speech_generations: [],
    speech_audio_assets: [],
    pending_confirmations: [{
      confirmation_id: 'C-speech',
      action: 'speech_tts_generation',
      type: 'tts_generation',
      args: {
        generation_id: 'G1', draft_revision: 2, segment_ids: ['seg-1', 'seg-2'],
        profile: 'tts-profile', provider: 'openai', model: 'tts-model', voice: 'voice-a',
        estimate: { amount: null, currency: null, source: 'unavailable', status: 'unavailable' },
      },
      digest: 'speech-digest',
      state: 'pending',
    }],
    active_run_id: '',
    tools: [],
    events_seq: 0,
  };
}

function render() {
  const wrapper = mount(AgentChatView);
  wrappers.push(wrapper);
  return wrapper;
}

function toolResult(tool: string, result: Record<string, unknown>, seq: number) {
  return {
    session_id: 'S1',
    run_id: 'run-1',
    seq,
    timestamp: '',
    type: 'tool_result',
    payload: {
      tool_call_id: `${tool}-${seq}`,
      tool,
      ok: true,
      result,
      elapsed_ms: 10,
    },
  };
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
  vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshot());
  vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
  vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.spyOn(agentSessionApi, 'decide');
  vi.spyOn(agentSessionApi, 'callTool');
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('口播配音确认卡', () => {
  it('首页右栏打开口播工作区，摘要展示档案分段并只有一个 approve', async () => {
    const decide = vi.spyOn(agentSessionApi, 'decide').mockResolvedValue({ ok: true });
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="show-speech-workspace"]').trigger('click');
    expect(wrapper.getComponent(SpeechDraftWorkspace).isVisible()).toBe(true);

    const card = wrapper.get('[data-testid="execution-confirmation"]');
    const summary = card.get('[data-testid="speech-confirmation-summary"]');
    expect(card.get('.confirm-title').text()).toContain('确认生成口播配音');
    expect(summary.text()).toContain('口播文稿 v2');
    expect(summary.text()).toContain('tts-profile · openai · tts-model · voice-a');
    expect(summary.text()).toContain('分段：2 段');
    expect(summary.text()).toContain('服务商页面核对实际费用');
    expect(card.findAll('[data-testid="confirm-execution"]')).toHaveLength(1);
    expect(decide).not.toHaveBeenCalled();

    await card.get('[data-testid="confirm-execution"]').trigger('click');
    await flushPromises();
    expect(decide).toHaveBeenCalledTimes(1);
    expect(decide).toHaveBeenCalledWith('S1', 'C-speech', 'approve', 'speech-digest', false);
  });

  it('本地口播成片确认卡展示真实时长、替换音轨与字幕选项，按钮明确为确认制作', async () => {
    const value = snapshot();
    value.manifest.assets = [{
      asset_id: 'video-1',
      name: '六秒画面.mp4',
      path: 'D:/materials/six.mp4',
      duration: 6,
    }];
    value.pending_confirmations = [{
      confirmation_id: 'C-render',
      action: 'speech_render',
      type: 'speech_render',
      args: {
        type: 'speech_render',
        base_revision: 2,
        video_asset_id: 'video-1',
        audio_asset_ids: ['a1', 'a2'],
        burn_subtitles: true,
        client_request_id: 'render-request',
        summary: {
          cues: [],
          total_audio_duration: 4,
          video_duration: 6,
          video_asset_id: 'video-1',
          video_name: '六秒画面.mp4',
          voice_mode: 'replace',
          voice_description: '原视频音轨替换为分段配音；配音结束后保留静音画面',
          subtitle_description: '粗分段字幕烧录到成片',
          burn_subtitles: true,
          segment_count: 2,
          estimated_cost: { amount: 0, currency: 'CNY', source: 'local' },
        },
      },
      digest: 'render-digest',
      state: 'pending',
    }];
    vi.mocked(agentSessionApi.getSession).mockResolvedValue(value);
    const wrapper = render();
    await flushPromises();

    const card = wrapper.get('[data-testid="execution-confirmation"]');
    const summary = card.get('[data-testid="speech-render-confirmation-summary"]');
    expect(card.get('.confirm-title').text()).toContain('确认本地口播成片制作');
    expect(summary.text()).toContain('本地口播成片 · 文稿 v2');
    expect(summary.text()).toContain('视频：六秒画面.mp4');
    expect(summary.text()).toContain('配音 4.00 秒，视频 6.00 秒');
    expect(summary.text()).toContain('原视频音轨替换为分段配音');
    expect(summary.text()).toContain('粗分段字幕烧录到成片');
    expect(summary.text()).toContain('费用：0 元');
    expect(card.get('[data-testid="confirm-execution"]').text()).toBe('确认制作');
  });

  it('口播成片结果卡按一条视频加 SRT 展示，不把两个产物算成两条成片', async () => {
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({
      events: [{
        session_id: 'S1',
        run_id: 'run-render',
        seq: 9,
        timestamp: '',
        type: 'execution_result',
        payload: {
          task_id: 'TASK-RENDER',
          kind: 'speech_render',
          state: 'succeeded',
          files: [
            { index: 0, path: 'D:/outputs/口播成片.mp4', name: '口播成片.mp4', exists: true, size_bytes: 1000 },
            { index: 1, path: 'D:/outputs/口播成片.srt', name: '口播成片.srt', exists: true, size_bytes: 100 },
          ],
          output_dir: 'D:/outputs',
          text: '口播视频和字幕已生成',
        },
      }],
      latest_seq: 9,
    });
    const wrapper = render();
    await flushPromises();
    const result = wrapper.get('[data-testid="execution-result"]');
    expect(result.get('[data-testid="execution-result-summary"]').text())
      .toContain('已完成 · 1 条口播视频 + SRT');
  });

  it('Reference、Audio、Hypit 返回口播时保持单一工作区', async () => {
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({
      events: [
        toolResult('analyze_reference', {
          analysis: { analysis_id: 'A1', reference_asset_id: 'asset-1' },
        }, 1),
        toolResult('prepare_audio_post', {
          audio_draft: { task_id: 'T-audio', preset: 'voice_clear' },
        }, 2),
        toolResult('prepare_hypit_project', {
          hypit_draft: { task_id: 'H1' },
        }, 3),
      ],
      latest_seq: 3,
    });
    vi.mocked(agentSessionApi.callTool).mockResolvedValue({
      tool_call_id: 'audio',
      ok: true,
      result: { audio_draft: { task_id: 'T-audio', preset: 'voice_clear' } },
    });
    const replicate = useReplicateStore();
    vi.spyOn(replicate, 'restoreDraftAssets').mockResolvedValue(undefined);
    vi.spyOn(useAnalysisStore(), 'selectAnalysis').mockResolvedValue(undefined as never);
    const wrapper = render();
    await flushPromises();
    const speechWorkspace = () => wrapper.getComponent(SpeechDraftWorkspace);

    await wrapper.get('[data-testid="show-speech-workspace"]').trigger('click');
    await wrapper.get('[data-testid="open-hypit-draft"]').trigger('click');
    expect((speechWorkspace().element as HTMLElement).style.display).toBe('none');

    await wrapper.get('[data-testid="show-speech-workspace"]').trigger('click');
    await wrapper.get('[data-testid="open-audio-draft"]').trigger('click');
    await flushPromises();
    expect((speechWorkspace().element as HTMLElement).style.display).toBe('none');

    await wrapper.get('[data-testid="show-speech-workspace"]').trigger('click');
    await wrapper.get('[data-testid="open-reference-inline"]').trigger('click');
    await flushPromises();
    expect((speechWorkspace().element as HTMLElement).style.display).toBe('none');
  });

  it('字幕重试入口打开字幕工作区时关闭口播', async () => {
    vi.mocked(agentSessionApi.listEvents).mockResolvedValue({
      events: [{
        session_id: 'S1', run_id: 'run-1', seq: 1, timestamp: '', type: 'execution_result',
        payload: {
          task_id: 'T-subtitle', kind: 'subtitle_video', state: 'failed', files: [], output_dir: 'D:/out',
          error: { code: 'E_INTERRUPTED', message: '字幕任务中断' }, text: '失败',
        },
      }],
      latest_seq: 1,
    });
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="show-speech-workspace"]').trigger('click');
    await wrapper.get('[data-testid="retry-subtitle-export"]').trigger('click');
    expect((wrapper.getComponent(SpeechDraftWorkspace).element as HTMLElement).style.display).toBe('none');
    expect((wrapper.getComponent(SubtitleWorkspace).element as HTMLElement).style.display).not.toBe('none');
  });

  it.each([
    'show-precut-workspace',
    'show-subtitle-workspace',
    'show-story-draft',
    'show-agent-plan',
  ])('%s 打开时关闭口播工作区', async buttonId => {
    const wrapper = render();
    await flushPromises();
    await wrapper.get('[data-testid="show-speech-workspace"]').trigger('click');
    await wrapper.get(`[data-testid="${buttonId}"]`).trigger('click');
    expect((wrapper.getComponent(SpeechDraftWorkspace).element as HTMLElement).style.display).toBe('none');
  });
});
