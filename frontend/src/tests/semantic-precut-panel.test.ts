// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { nextTick, reactive } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import SemanticPrecutPanel from '../components/agent/SemanticPrecutPanel.vue';

let store: any;
vi.mock('../stores/agent-session-store', () => ({ useAgentSessionStore: () => store }));
const wrappers: VueWrapper[] = [];
const response = (result: Record<string, any>) => ({ ok: true, result });

const candidates = [
  { candidate_id: 'sem-filler', source: 'semantic', category: 'filler', reason: 'filler', start: .2, end: .5,
    source_quotes: ['嗯'], kept_quotes: [], explanation: '独立语气词', decision: 'pending', stale: false },
  { candidate_id: 'sem-repeat', source: 'semantic', category: 'repetition', reason: 'repetition', start: .6, end: 1.2,
    source_quotes: ['一起读书'], kept_quotes: ['一起读书'], explanation: '前后重复', decision: 'pending', stale: false },
  { candidate_id: 'sem-stale', source: 'semantic', category: 'false_start', reason: 'false_start', start: 3.3, end: 3.7,
    source_quotes: ['读五分钟'], kept_quotes: ['不，读十分钟'], explanation: '后续更正', decision: 'pending', stale: true },
];

const precut = (values = candidates, revision = 3) => ({
  document_id: 'P1', session_id: 'S1', asset_id: 'A1', revision,
  source_fingerprint: { path: '/reading.mp4', size_bytes: 1000, mtime_ns: 1 },
  source_duration: 6, detector: { name: 'semantic_subtitles' }, candidates: values,
  created_at: '', updated_at: '',
});

const subtitle = { document_id: 'SUB1', session_id: 'S1', asset_id: 'A1', revision: 1, cues: [{ cue_id: 'c1', start: 0, end: 1, text: '嗯' }], created_at: '', updated_at: '' };
const review = (state: string) => ({
  session_id: 'S1', review_id: 'R1', asset_id: 'A1', state, base_revision: 2, subtitle_revision: 1,
  provider: { provider: 'custom', profile: 'fixture-chat', model: 'fixture-model' },
  estimate: { text_chars: 45, cue_count: 5, request_count: 1, price_known: false, cost: null, currency: 'CNY' },
  confirmation_id: 'CF1', candidate_count: state === 'succeeded' ? 3 : 0,
});

function render() {
  const wrapper = mount(SemanticPrecutPanel);
  wrappers.push(wrapper);
  return wrapper;
}

beforeEach(() => {
  setActivePinia(createPinia());
  store = reactive({
    sessionId: 'S1', running: false, pendingConfirmations: [],
    snapshot: { session: { session_id: 'S1' }, precut_draft: precut(),
      subtitle_draft: subtitle, semantic_reviews: [] },
    callTool: vi.fn(), refresh: vi.fn(async () => undefined),
  });
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Unexpected network request')));
});

afterEach(() => {
  wrappers.splice(0).forEach(wrapper => wrapper.unmount());
  expect(fetch).not.toHaveBeenCalled();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('SemanticPrecutPanel', () => {
  it('prepares a frozen analysis from saved subtitle and candidate revisions', async () => {
    store.callTool.mockResolvedValueOnce(response({ semantic_review: review('pending_confirmation'),
      requires_confirmation: true, confirmation: { confirmation_id: 'CF1' } }));
    store.pendingConfirmations = [{ confirmation_id: 'CF1', action: 'precut_semantic_analysis',
      args: { review_id: 'R1' }, digest: 'digest', state: 'pending' }];
    const wrapper = render();
    await wrapper.get('[data-testid="semantic-prepare"]').trigger('click');
    await flushPromises();
    expect(store.callTool).toHaveBeenCalledTimes(1);
    expect(store.callTool).toHaveBeenCalledWith('prepare_semantic_review', {
      asset_id: 'A1', subtitle_revision: 1, base_revision: 3, client_request_id: expect.any(String),
    });
    expect(wrapper.text()).toContain('fixture-chat');
    expect(wrapper.text()).toContain('价格未知');
    expect(wrapper.emitted('confirmation-created')).toEqual([['R1']]);
  });

  it('shows exact source and kept evidence and routes each decision through the precut CAS', async () => {
    store.snapshot.precut_draft = precut(candidates.map(item => ({ ...item, stale: false })));
    const wrapper = render();
    expect(wrapper.text()).toContain('原字幕：一起读书');
    expect(wrapper.text()).toContain('保留证据：不，读十分钟');
    store.callTool.mockImplementation(async (_tool: string, args: Record<string, any>) => {
      store.snapshot.precut_draft = precut(candidates.map(item => item.candidate_id === args.decisions[0].candidate_id
        ? { ...item, decision: args.decisions[0].decision, stale: false } : { ...item, stale: false }), 4);
      return response({ precut_draft: store.snapshot.precut_draft });
    });
    await wrapper.get('[data-testid="semantic-candidate-sem-filler"]')
      .findAll('button').find(button => button.text() === '采纳')!.trigger('click');
    await flushPromises();
    const call = store.callTool.mock.calls[0];
    expect(call[0]).toBe('decide_precut_candidates');
    expect(call[1]).toEqual({ base_revision: 3, decisions: [{ candidate_id: 'sem-filler', decision: 'accept' }],
      client_request_id: expect.any(String) });
    expect(store.refresh).toHaveBeenCalledTimes(1);
    expect(wrapper.get('[data-testid="semantic-candidate-sem-filler"]').text()).toContain('已采纳');
  });

  it('blocks stale acceptance while allowing preservation and source playback', async () => {
    store.snapshot.precut_draft = precut();
    const wrapper = render();
    const stale = wrapper.get('[data-testid="semantic-candidate-sem-stale"]');
    expect(stale.text()).toContain('已过期');
    const buttons = stale.findAll('button');
    expect(buttons.find(button => button.text() === '采纳')!.attributes('disabled')).toBeDefined();
    expect(buttons.find(button => button.text() === '保留')!.attributes('disabled')).toBeUndefined();
    expect(buttons.find(button => button.text() === '撤销')!.attributes('disabled')).toBeDefined();
    await buttons.find(button => button.text() === '定位原片')!.trigger('click');
    expect(wrapper.emitted('preview-position')).toEqual([['A1', 3.3]]);
    expect(store.callTool).not.toHaveBeenCalled();
  });

  it('requires a matching saved subtitle in the current session', async () => {
    store.snapshot.subtitle_draft = null;
    const wrapper = render();
    expect(wrapper.get('[data-testid="semantic-prepare"]').attributes('disabled')).toBeDefined();
    store.sessionId = 'S2';
    store.snapshot = { session: { session_id: 'S1' }, precut_draft: precut(), subtitle_draft: subtitle, semantic_reviews: [] };
    await nextTick();
    expect(wrapper.get('[data-testid="semantic-prepare"]').attributes('disabled')).toBeDefined();
    expect(store.callTool).not.toHaveBeenCalled();
  });

  it('restores a finished review and refreshed candidate revision from the session snapshot', async () => {
    store.snapshot.precut_draft = precut(candidates.map(item => ({ ...item, stale: false })), 4);
    store.snapshot.semantic_reviews = [review('succeeded')];
    const wrapper = render();
    await flushPromises();
    expect(wrapper.get('[data-testid="semantic-review-card"]').text()).toContain('已完成');
    expect(wrapper.findAll('[data-testid^="semantic-candidate-"]')).toHaveLength(3);
    expect(wrapper.get('[data-testid="semantic-candidate-sem-stale"]').text()).toContain('待核对');
  });
  it('allows undoing an accepted stale candidate with the current precut revision', async () => {
    store.snapshot.precut_draft = precut(candidates.map(item => item.candidate_id === 'sem-stale'
      ? { ...item, decision: 'accept' } : item), 7);
    store.callTool.mockResolvedValueOnce(response({}));
    const wrapper = render();
    const undo = wrapper.get('[data-testid="semantic-candidate-sem-stale"]').findAll('button')
      .find(button => button.text() === '撤销')!;
    expect(undo.attributes('disabled')).toBeUndefined();
    await undo.trigger('click'); await flushPromises();
    expect(store.callTool).toHaveBeenCalledWith('decide_precut_candidates', {
      base_revision: 7, decisions: [{ candidate_id: 'sem-stale', decision: 'pending' }],
      client_request_id: expect.any(String),
    });
  });
  it('discards a prepared analysis response after switching sessions', async () => {
    let finish!: (value: any) => void;
    store.callTool.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    const wrapper = render();
    await wrapper.get('[data-testid="semantic-prepare"]').trigger('click');
    store.sessionId = 'S2';
    store.snapshot = { session: { session_id: 'S2' }, subtitle_draft: null, semantic_reviews: [] };
    await nextTick();
    finish(response({ semantic_review: review('pending_confirmation'), confirmation: { confirmation_id: 'CF1' } }));
    await flushPromises();
    expect(wrapper.find('[data-testid="semantic-review-card"]').exists()).toBe(false);
    expect(wrapper.emitted('confirmation-created')).toBeUndefined();
    expect(store.refresh).not.toHaveBeenCalled();
  });
});
