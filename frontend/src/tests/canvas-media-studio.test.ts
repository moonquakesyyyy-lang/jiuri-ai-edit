// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { effectScope } from 'vue';
import { createPinia, setActivePinia } from 'pinia';
import CreationCanvasNode from '@/components/creation-canvas/CreationCanvasNode.vue';
import StoryboardSheetDialog from '@/components/creation-canvas/StoryboardSheetDialog.vue';
import CreationCanvasWorkspace from '@/components/creation-canvas/CreationCanvasWorkspace.vue';
import { useCreationCanvasDraft } from '@/stores/creation-canvas-store';
import { creationCanvasApi } from '@/services/creation-canvas-api';
import { creationCanvasRunApi } from '@/services/creation-canvas-run-api';
import { generationStreamApi } from '@/services/generation-stream-api';
import { apiClient } from '@/services/api-client';
import { freshCreationCanvasGraph, type CreationCanvasDocument } from '@/types/creation-canvas';

vi.mock('@vue-flow/core', async () => {
  const { defineComponent, h } = await import('vue');
  return {
    Position: { Left: 'left', Right: 'right' },
    Handle: defineComponent({ name: 'Handle', setup: () => () => h('span', { class: 'mock-handle' }) }),
  };
});

describe('Phase 3 真媒体无限画布与自动保存', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
    localStorage.clear();
  });

  it('画布自动保存遵守停手 3 秒防抖与连续操作 30 秒封顶', async () => {
    vi.useFakeTimers();
    vi.spyOn(apiClient, 'isMockEnabled').mockReturnValue(false);
    const initial = freshCreationCanvasGraph('sess_auto', 'canvas-auto', '自动保存测试');
    initial.revision = 1;
    vi.spyOn(creationCanvasApi, 'get').mockResolvedValue(initial);
    const saveSpy = vi.spyOn(creationCanvasApi, 'save').mockImplementation(async (doc, rev) => ({
      ...JSON.parse(JSON.stringify(doc)),
      revision: rev + 1,
    }));

    const scope = effectScope();
    const draft = scope.run(() => useCreationCanvasDraft('sess_auto', 'canvas-auto'))!;
    await draft.load(initial);

    // 1) 持续每 2 秒改一次（未停手满 3s），直到满 30 秒触发封顶保存
    for (let i = 1; i <= 15; i += 1) {
      const nodes = JSON.parse(JSON.stringify(draft.document.value!.nodes));
      nodes[0].data.title = `连续编辑-${i}`;
      draft.replaceGraph(nodes, draft.document.value!.edges);
      vi.advanceTimersByTime(2000);
      await flushPromises();
    }
    expect(saveSpy).toHaveBeenCalledTimes(1);

    // 2) 停手后 2.9 秒尚未触发，满 3 秒触发防抖保存
    const nodes2 = JSON.parse(JSON.stringify(draft.document.value!.nodes));
    nodes2[0].data.title = '停手测试';
    draft.replaceGraph(nodes2, draft.document.value!.edges);
    vi.advanceTimersByTime(2900);
    await flushPromises();
    expect(saveSpy).toHaveBeenCalledTimes(1);

    vi.advanceTimersByTime(200);
    await flushPromises();
    expect(saveSpy).toHaveBeenCalledTimes(2);
    scope.stop();
  });

  it('真媒体节点右上角 N ▾ 多结果历史网格可切换版本，分镜表摘要卡双击触发大弹窗', async () => {
    const mediaNode = mount(CreationCanvasNode, {
      props: {
        id: 'gen-1',
        type: 'generation',
        data: {
          title: '赛博镜头',
          description: '霓虹街道',
          revision: 1,
          status: 'ready',
          refs: ['m1', 'm2'],
          active_result_index: 0,
          results: [
            { kind: 'image', media_id: 'm1', url: '/api/v1/generation-stream/media/m1' },
            { kind: 'image', media_id: 'm2', url: '/api/v1/generation-stream/media/m2' },
          ],
        },
      },
    });
    expect(mediaNode.get('[data-testid="node-results-toggle-gen-1"]').text()).toContain('1/2');
    await mediaNode.get('[data-testid="node-results-toggle-gen-1"]').trigger('click');
    await mediaNode.get('[data-testid="node-result-pick-gen-1-1"]').trigger('click');
    expect(mediaNode.emitted('select-result')).toEqual([['gen-1', 1]]);

    // 分镜表 576x324 摘要卡双击打开大弹窗
    const sbNode = mount(CreationCanvasNode, {
      props: {
        id: 'sb-1',
        type: 'storyboard',
        data: {
          title: '短剧第一集分镜表',
          description: '2 镜',
          revision: 1,
          status: 'ready',
          refs: [],
          storyboard_sheet: {
            rows: [
              { id: 'r1', shot_no: 'S01', shot_size: '中景', camera_move: '推进', visual: '推门入画', dialogue: '你好', character: '林晓', duration_sec: 3 },
              { id: 'r2', shot_no: 'S02', shot_size: '特写', camera_move: '固定', visual: '眼神特写', dialogue: '久等了', character: '林晓', duration_sec: 4 },
            ],
          },
        },
      },
    });
    expect(sbNode.classes()).toContain('cc-storyboard-card');
    await sbNode.trigger('dblclick');
    expect(sbNode.emitted('open-storyboard')).toEqual([['sb-1']]);
  });

  it('无边框分镜电子表格大弹窗支持增行统计总时长并回写保存', async () => {
    const dialog = mount(StoryboardSheetDialog, {
      props: {
        open: true,
        title: '测试分镜',
        rows: [
          { id: 'r1', shot_no: 'S01', shot_size: '中景', camera_move: '固定', visual: '开场', dialogue: '', character: '', duration_sec: 3 },
        ],
      },
    });
    await flushPromises();
    expect(dialog.get('[data-testid="storyboard-sheet-summary"]').text()).toContain('共 1 镜');
    await dialog.get('[data-testid="storyboard-add-row"]').trigger('click');
    expect(dialog.get('[data-testid="storyboard-sheet-summary"]').text()).toContain('共 2 镜');
    await dialog.get('[data-testid="storyboard-save-btn"]').trigger('click');
    const saved = dialog.emitted('save');
    expect(saved).toBeTruthy();
    expect((saved![0][0] as any[]).length).toBe(2);
  });

  it('视频节点点击截尾帧续镜自动在画布右侧新增带连线的尾帧节点', async () => {
    const doc: CreationCanvasDocument = {
      schema_version: 1,
      canvas_id: 'canvas-S-vid',
      project_id: 'S-vid',
      session_id: 'S-vid',
      revision: 1,
      owner_scope: 'single-user-local',
      nodes: [
        {
          id: 'vid-node-1',
          type: 'generation',
          position: { x: 100, y: 120 },
          data: {
            title: '首镜视频',
            description: '雨巷推进',
            revision: 1,
            status: 'ready',
            refs: ['gm_v1'],
            media: { kind: 'video', media_id: 'gm_v1', url: '/api/v1/generation-stream/media/gm_v1' },
            results: [{ kind: 'video', media_id: 'gm_v1', url: '/api/v1/generation-stream/media/gm_v1' }],
            active_result_index: 0,
          },
        },
      ],
      edges: [],
    };
    vi.spyOn(creationCanvasApi, 'get').mockResolvedValue(doc);
    vi.spyOn(creationCanvasApi, 'flow').mockResolvedValue({
      session_id: 'S-vid',
      source_version: 'a'.repeat(64),
      state: 'ready',
      next_action: { kind: 'preview', label: '预览', enabled: true },
      pending_confirmation_ids: [],
      steps: [],
    });
    vi.spyOn(creationCanvasRunApi, 'getProjection').mockResolvedValue({
      canvas_id: 'canvas-S-vid',
      project_id: 'S-vid',
      session_id: 'S-vid',
      canvas_revision: 1,
      nodes: [],
    });
    const capSpy = vi.spyOn(generationStreamApi, 'captureMediaFrame').mockResolvedValue({
      media_id: 'gm_tail_png',
      media_type: 'image',
      mime: 'image/png',
      file_name: 'clip_tail.png',
      size_bytes: 2048,
      width: 1280,
      height: 720,
      at_seconds: 4.88,
      source_media_id: 'gm_v1',
      url: '/api/v1/generation-stream/media/gm_tail_png',
      download_url: '/api/v1/generation-stream/media/gm_tail_png?download=1',
    });

    const wrapper = mount(CreationCanvasWorkspace, {
      props: { sessionId: 'S-vid', projectTitle: '续镜作品', assets: [] },
      global: {
        stubs: {
          CreationCanvasFlowSurface: {
            props: ['nodes', 'edges'],
            emits: ['node-selected'],
            template: `<div><span data-testid="cnt">{{ nodes.length }}/{{ edges.length }}</span><button data-testid="sel" @click="$emit('node-selected', nodes[0].id)">sel</button></div>`,
          },
        },
      },
    });
    await flushPromises();
    await wrapper.get('[data-testid="sel"]').trigger('click');
    await wrapper.get('[data-testid="inspector-capture-tail"]').trigger('click');
    await flushPromises();

    expect(capSpy).toHaveBeenCalledWith('gm_v1', { position: 'last' });
    expect(wrapper.get('[data-testid="cnt"]').text()).toBe('2/1');
  });
});
