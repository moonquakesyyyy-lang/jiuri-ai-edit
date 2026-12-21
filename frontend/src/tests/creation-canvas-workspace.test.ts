import { describe, expect, it, vi, beforeEach } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { defineComponent, h } from 'vue';
import { ApiError } from '@/services/api-client';
import { creationCanvasApi } from '@/services/creation-canvas-api';
import { creationCanvasRunApi } from '@/services/creation-canvas-run-api';
import { validateCanvasConnection, downstreamNodeIds } from '@/components/creation-canvas/canvas-graph-utils';
import CreationCanvasWorkspace from '@/components/creation-canvas/CreationCanvasWorkspace.vue';
import type { CreationCanvasDocument, CreationCanvasFlow } from '@/types/creation-canvas';

vi.mock('@/components/creation-canvas/CreationCanvasFlowSurface.vue', () => ({
  default: defineComponent({
    name: 'CreationCanvasFlowSurface',
    props: ['canvasId', 'nodes', 'edges', 'projections', 'fitRevision', 'readOnly'],
    emits: ['node-selected', 'changed', 'invalidConnection'],
    setup(props, { emit }) {
      return () => h('div', { 'data-testid': 'mock-flow-surface', 'data-readonly': String(props.readOnly) }, [
        h('span', { 'data-testid': 'mock-node-count' }, String(props.nodes.length)),
        h('span', { 'data-testid': 'mock-projection-count' }, String(Object.keys(props.projections ?? {}).length)),
        h('button', {
          type: 'button',
          'data-testid': 'mock-select-first',
          onClick: () => emit('node-selected', props.nodes[0]?.id ?? null),
        }, 'select-first'),
        h('button', {
          type: 'button',
          'data-testid': 'mock-add-node',
          onClick: () => emit('changed', '新增测试节点', [
            ...props.nodes,
            {
              id: 'node-generation-test1',
              type: 'generation',
              position: { x: 400, y: 200 },
              data: { title: '测试生成节点', description: '用于测试', revision: 1, status: 'ready', refs: [] },
            },
          ], props.edges),
        }, 'add-node'),
      ]);
    },
  }),
}));

function makeServerDoc(revision = 2): CreationCanvasDocument {
  return {
    schema_version: 1,
    canvas_id: 'canvas-S-test',
    project_id: 'S-test',
    session_id: 'S-test',
    revision,
    owner_scope: 'single-user-local',
    nodes: [
      {
        id: 'asset-A1',
        type: 'asset',
        position: { x: 48, y: 80 },
        data: { title: '测试视频素材', description: '原始测试视频', revision: 1, status: 'ready', refs: ['A1'] },
      },
      {
        id: 'storyboard-P1',
        type: 'storyboard',
        position: { x: 340, y: 80 },
        data: { title: '混剪分镜', description: '5 条 30 秒候选', revision: 1, status: 'ready', refs: ['P1', 'A1'] },
      },
    ],
    edges: [
      { id: 'edge-1', source: 'asset-A1', target: 'storyboard-P1', type: 'smoothstep', label: '引用素材' },
    ],
  };
}

function makeFlow(overrides: Partial<CreationCanvasFlow> = {}): CreationCanvasFlow {
  return {
    session_id: 'S-test',
    source_version: 'a'.repeat(64),
    state: 'ready',
    next_action: { kind: 'inspect_materials', label: '核对当前素材', enabled: true },
    pending_confirmation_ids: [],
    steps: [],
    ...overrides,
  };
}

describe('canvas-graph-utils', () => {
  it('阻止自环、重复边与循环依赖并计算下游依赖节点', () => {
    const doc = makeServerDoc();
    expect(validateCanvasConnection({ source: 'asset-A1', target: 'asset-A1' }, doc.nodes, doc.edges).ok).toBe(false);
    expect(validateCanvasConnection({ source: 'asset-A1', target: 'storyboard-P1' }, doc.nodes, doc.edges).ok).toBe(false);
    const cycle = validateCanvasConnection({ source: 'storyboard-P1', target: 'asset-A1' }, doc.nodes, doc.edges);
    expect(cycle.ok).toBe(false);
    expect(cycle.reason).toContain('循环依赖');
    expect(downstreamNodeIds(doc.edges, 'asset-A1')).toEqual(['storyboard-P1']);
  });
});

describe('CreationCanvasWorkspace', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('加载服务器画布与运行态投影、支持撤销重做，并在 409 冲突时要求二次确认才重读', async () => {
    const serverDoc = makeServerDoc(2);
    const getSpy = vi.spyOn(creationCanvasApi, 'get').mockResolvedValue(serverDoc);
    vi.spyOn(creationCanvasApi, 'flow').mockResolvedValue(makeFlow());
    const saveSpy = vi.spyOn(creationCanvasApi, 'save').mockRejectedValue(
      new ApiError('画布已在其他窗口更新，请重新读取', 409, 'E_CANVAS_REVISION_CONFLICT'),
    );
    vi.spyOn(creationCanvasRunApi, 'getProjection').mockResolvedValue({
      canvas_id: 'canvas-S-test',
      project_id: 'S-test',
      session_id: 'S-test',
      canvas_revision: 2,
      nodes: [
        {
          node_id: 'asset-A1',
          canvas_revision: 2,
          upstream_digest: 'd1',
          is_stale: false,
          action_kind: 'workflow.mix',
          backend_kind: 'task',
          ref_id: 'T-1',
          client_request_id: 'req-1',
          runtime_state: 'succeeded',
          error: null,
          outputs: [],
          cost_summary: null,
          updated_at: '2026-11-22T07:50:00Z',
        },
      ],
    });

    const wrapper = mount(CreationCanvasWorkspace, {
      props: {
        sessionId: 'S-test',
        projectTitle: '测试作品',
        assets: [{ asset_id: 'A1', name: '测试视频素材' }],
      },
    });
    await flushPromises();

    expect(wrapper.get('[data-testid="canvas-save-state"]').text()).toContain('已保存 · rev v2');
    expect(wrapper.get('[data-testid="mock-node-count"]').text()).toBe('2');
    expect(wrapper.get('[data-testid="mock-projection-count"]').text()).toBe('1');

    // 新增节点并验证撤销 / 重做
    await wrapper.get('[data-testid="mock-add-node"]').trigger('click');
    expect(wrapper.get('[data-testid="mock-node-count"]').text()).toBe('3');
    await wrapper.get('[data-testid="canvas-undo"]').trigger('click');
    expect(wrapper.get('[data-testid="mock-node-count"]').text()).toBe('2');
    await wrapper.get('[data-testid="canvas-redo"]').trigger('click');
    expect(wrapper.get('[data-testid="mock-node-count"]').text()).toBe('3');

    // 手动保存命中 409 冲突
    await wrapper.get('[data-testid="canvas-save-now"]').trigger('click');
    await flushPromises();
    expect(saveSpy).toHaveBeenCalledTimes(1);
    expect(wrapper.find('[data-testid="canvas-conflict-banner"]').exists()).toBe(true);
    expect(wrapper.get('[data-testid="mock-flow-surface"]').attributes('data-readonly')).toBe('true');

    // 点击“读取服务器版本…”只打开二次确认，尚未调用 reload
    const beforeTriggerCalls = getSpy.mock.calls.length;
    await wrapper.get('[data-testid="canvas-conflict-reload-trigger"]').trigger('click');
    expect(wrapper.find('[data-testid="canvas-conflict-confirm-hint"]').exists()).toBe(true);
    expect(getSpy.mock.calls.length).toBe(beforeTriggerCalls);

    // 取消二次确认仍保留本地草稿（3 个节点）
    await wrapper.get('[data-testid="canvas-conflict-reload-cancel"]').trigger('click');
    expect(wrapper.get('[data-testid="mock-node-count"]').text()).toBe('3');

    // 明确确认后才重读服务器最新修订（v3，2 个节点）
    getSpy.mockResolvedValueOnce(makeServerDoc(3));
    await wrapper.get('[data-testid="canvas-conflict-reload-trigger"]').trigger('click');
    await wrapper.get('[data-testid="canvas-conflict-reload-confirm"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="canvas-save-state"]').text()).toContain('已保存 · rev v3');
    expect(wrapper.get('[data-testid="mock-node-count"]').text()).toBe('2');
  });

  it('支持当前步骤执行与原请求丢失回执后仅允许核查恢复', async () => {
    vi.spyOn(creationCanvasApi, 'get').mockResolvedValue(makeServerDoc(3));
    vi.spyOn(creationCanvasApi, 'flow').mockResolvedValue(makeFlow());
    vi.spyOn(creationCanvasRunApi, 'getProjection').mockResolvedValue(null);
    const execSpy = vi.spyOn(creationCanvasApi, 'execute').mockRejectedValue(
      new Error('网络中断，未读到回执'),
    );
    const recoverSpy = vi.spyOn(creationCanvasApi, 'recoverExecution').mockImplementation(
      async (_sid, _cid, clientRequestId) => ({
        canvas_id: 'canvas-S-test',
        canvas_revision: 3,
        node_id: 'asset-A1',
        node_revision: 1,
        action: 'inspect_materials',
        client_request_id: clientRequestId,
        run_id: 'run-rec-1',
        receipt_state: 'done',
        result: {
          action: 'inspect_materials',
          result: { ok: true, tool: 'inspect_materials', result: { count: 2 } },
          post_binding: 'b'.repeat(64),
        },
        flow: makeFlow({ state: 'complete' }),
      }),
    );

    const wrapper = mount(CreationCanvasWorkspace, {
      props: {
        sessionId: 'S-test',
        projectTitle: '测试作品',
        assets: [{ asset_id: 'A1', name: '测试视频素材' }],
      },
    });
    await flushPromises();

    // 选中素材节点并点击继续当前步骤（模拟网络丢回执）
    await wrapper.get('[data-testid="mock-select-first"]').trigger('click');
    await wrapper.get('[data-testid="inspector-prepare-run"]').trigger('click');
    await flushPromises();
    expect(execSpy).toHaveBeenCalledTimes(1);

    // 丢回执后只显示核查原请求，禁止重复派发
    expect(wrapper.find('[data-testid="inspector-recovery-box"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="inspector-prepare-run"]').exists()).toBe(false);

    // 点击核查原请求，恢复结果并展示
    await wrapper.get('[data-testid="inspector-recover-run"]').trigger('click');
    await flushPromises();
    expect(recoverSpy).toHaveBeenCalledTimes(1);
    expect(wrapper.get('[data-testid="inspector-execution-result"]').text()).toContain('run-rec-1');
  });
});
