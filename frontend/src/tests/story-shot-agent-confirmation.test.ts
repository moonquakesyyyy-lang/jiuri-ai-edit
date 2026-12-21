// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import AgentChatView from '../views/AgentChatView.vue';
import StoryDraftWorkspace from '../components/agent/StoryDraftWorkspace.vue';
import { agentSessionApi, type AgentConfirmation, type AgentSessionSnapshot } from '../services/agent-session-api';
import type { StoryDraftContent, StoryDraftDocument } from '../types/story-draft';

vi.mock('../stores/app-state', () => ({ useAppStore: () => ({ addToast: vi.fn() }) }));

const wrappers: VueWrapper[] = [];

function storyContent(): StoryDraftContent {
  return {
    schema_version: 1,
    title: '阅读奇遇',
    synopsis: '',
    audience: '',
    purpose: '',
    style: '温暖',
    script: '小明走进图书馆。',
    episodes: [],
    characters: [],
    scenes: [],
    shots: [
      { shot_id: 'SH1', episode_id: '', order: 1, character_ids: [], scene_id: '', duration_seconds: 2,
        visual_prompt: '', video_prompt: '', dialogue: '', voiceover: '', continuity: '', source_asset_ids: [] },
      { shot_id: 'SH2', episode_id: '', order: 2, character_ids: [], scene_id: '', duration_seconds: 4,
        visual_prompt: '书页翻动', video_prompt: '缓慢推近', dialogue: '', voiceover: '', continuity: '', source_asset_ids: [] },
    ],
  };
}

function storyDocument(): StoryDraftDocument {
  return {
    story_id: 'STORY1', session_id: 'S1', revision: 4,
    content: storyContent(), created_at: '', updated_at: '',
  };
}

function confirmation(generationId: string, confirmationId: string): AgentConfirmation {
  return {
    confirmation_id: confirmationId,
    action: 'story_shot_generation',
    args: {
      generation_id: generationId,
      draft_digest: `draft-${generationId}`,
      story_id: 'STORY1',
      story_revision: 4,
      shot_id: 'SH2',
      provider: 'provider-a',
      model: 'video-model',
      options: { duration: 4, aspect: '9:16', resolution: '720p' },
      estimate: { amount: null, currency: null, source: 'unavailable', status: 'unavailable' },
      fee_confirmed: false,
    },
    digest: `digest-${confirmationId}`,
    state: 'pending',
  };
}

function snapshot(confirmations: AgentConfirmation[]): AgentSessionSnapshot {
  return {
    story_draft: storyDocument(),
    session: {
      session_id: 'S1', workspace: 'agent', state: 'idle', material_root: '', output_dir: '',
      plan_revision: 0, asset_manifest_revision: 0, last_run_id: '',
    },
    manifest: { revision: 0, assets: [], errors: [] },
    plan: null,
    pending_confirmations: confirmations,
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

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  vi.spyOn(agentSessionApi, 'getSelection').mockResolvedValue({ session_id: 'S1', revision: 1 });
  vi.spyOn(agentSessionApi, 'getSession').mockResolvedValue(snapshot([confirmation('G1', 'C1')]));
  vi.spyOn(agentSessionApi, 'listMessages').mockResolvedValue({ messages: [] });
  vi.spyOn(agentSessionApi, 'listEvents').mockResolvedValue({ events: [], latest_seq: 0 });
  vi.spyOn(agentSessionApi, 'eventStreamUrl').mockReturnValue('/stream');
  vi.spyOn(agentSessionApi, 'authHeaders').mockReturnValue({});
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => new Promise(() => {})));
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('短剧镜头 AgentChat 确认', () => {
  it('以分镜、模型、参数和费用说明展示单一确认入口', async () => {
    const decide = vi.spyOn(agentSessionApi, 'decide').mockResolvedValue({ ok: true });
    const wrapper = render();
    await flushPromises();

    const card = wrapper.get('[data-testid="execution-confirmation"]');
    const summary = card.get('[data-testid="story-confirmation-summary"]');
    expect(card.attributes('data-generation-id')).toBe('G1');
    expect(card.get('.confirm-title').text()).toContain('确认生成短剧镜头');
    expect(summary.text()).toContain('分镜 2 · 故事 v4');
    expect(summary.text()).toContain('provider-a · video-model');
    expect(summary.text()).toContain('4 秒 · 9:16 · 720p');
    expect(summary.text()).toContain('请到服务商页面核对实际费用');
    expect(card.findAll('[data-testid="confirm-execution"]')).toHaveLength(1);
    expect(card.get('[data-testid="confirm-execution"]').text()).toBe('确认生成');
    expect(decide).not.toHaveBeenCalled();

    await card.get('[data-testid="confirm-execution"]').trigger('click');
    await flushPromises();
    expect(decide).toHaveBeenCalledTimes(1);
    expect(decide).toHaveBeenCalledWith('S1', 'C1', 'approve', 'digest-C1', false);
  });

  it('收到 generation 定位事件后聚焦对应确认按钮并保留其他确认单', async () => {
    const decide = vi.spyOn(agentSessionApi, 'decide');
    vi.mocked(agentSessionApi.getSession).mockResolvedValue(snapshot([
      confirmation('G1', 'C1'),
      confirmation('G2', 'C2'),
    ]));
    const wrapper = render();
    await flushPromises();
    const focus = vi.spyOn(HTMLElement.prototype, 'focus');
    wrapper.getComponent(StoryDraftWorkspace).vm.$emit('confirmation-created', 'G2');
    await flushPromises();

    const cards = wrapper.findAll('[data-testid="execution-confirmation"]');
    expect(cards).toHaveLength(2);
    const target = cards.find(card => card.attributes('data-generation-id') === 'G2');
    expect(target).toBeDefined();
    const targetButton = target!.get('[data-testid="confirm-execution"]').element;
    expect(focus).toHaveBeenCalledWith({ preventScroll: true });
    expect(focus.mock.instances).toContain(targetButton);
    expect(decide).not.toHaveBeenCalled();
  });
});
