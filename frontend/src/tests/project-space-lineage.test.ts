// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia, type Pinia } from 'pinia';
import ProjectSpaceView from '../views/ProjectSpaceView.vue';
import type { ProjectLineage, ProjectSpaceRecord } from '../services/agent-session-api';
import { projectSpaceApi } from '../services/project-space-api';

const SID = 'sess_lineage_000001';
const wrappers: VueWrapper[] = [];

function record(lineage?: ProjectLineage): ProjectSpaceRecord {
  return {
    session_id: SID,
    workspace: 'agent',
    state: 'idle',
    created_at: '2026-11-18T08:00:00+08:00',
    updated_at: '2026-11-18T09:00:00+08:00',
    plan_revision: 2,
    title: '来源链作品',
    archived: 0,
    index_revision: 1,
    busy: false,
    summary: {
      kind: '短剧/漫剧', asset_count: 2, task_count: 1,
      asset_names: ['素材甲.mp4', '素材乙.mp4'], story_title: '', speech_title: '',
      task_types: ['render'], excerpt: '来源链测试', plan_revision: 2,
      workspace: 'agent', state: 'idle',
    },
    tasks: [],
    ...(lineage ? { lineage } : {}),
  };
}

const lineage: ProjectLineage = {
  has_data: true,
  assets: [{ asset_id: 'asset_1', name: '素材甲.mp4' }, { asset_id: 'asset_2', name: '素材乙.mp4' }],
  plan: {
    revision: 2, mode: 'shots', generated_by: 'manual', shot_count: 3,
    derivation: { parent_task_id: 'task-parent', output_index: 1, name: '父成片.mp4',
      shot_count: 3, duration: 12.5 },
  },
  generations: [{
    generation_id: 'sg_1', family: 'story', label: '故事镜头', kind: 'keyframe',
    model: 'image-model', provider: 'relay', status: 'adopted', adopted: true,
    shot_id: 'shot-1', story_revision: 2, speech_revision: null, segment_count: null,
    created_at: '2026-11-18T08:00:00+08:00',
    outputs: [{ index: 0, name: '关键帧 1.png', available: true, asset_id: 'story_image_1' }],
  }],
  tasks: [
    { task_id: 'task-child', kind: 'render', type: 'mix', state: 'succeeded', output_count: 1 },
    { task_id: 'task-parent', kind: '来源批次', type: 'mix', state: 'succeeded',
      output_count: 0, linked: 'derivation_parent' },
  ],
  outputs: [{ task_id: 'task-child', kind: 'render', index: 0, name: '成片A.mp4',
    exists: true, state: 'succeeded' }],
};

let pinia: Pinia;
let lastLineage: ProjectLineage | undefined;

function render(): VueWrapper {
  const wrapper = mount(ProjectSpaceView, { global: { plugins: [pinia] } });
  wrappers.push(wrapper);
  return wrapper;
}

beforeEach(() => {
  localStorage.clear();
  pinia = createPinia();
  setActivePinia(pinia);
  vi.spyOn(projectSpaceApi, 'list').mockImplementation(async (_query = '', archived = false) => ({
    projects: archived ? [] : [record(lastLineage)],
    count: archived ? 0 : 1,
  }));
  vi.spyOn(projectSpaceApi, 'detail').mockImplementation(async () => record(lastLineage));
});

afterEach(() => {
  wrappers.splice(0).forEach((wrapper) => wrapper.unmount());
  vi.restoreAllMocks();
  localStorage.clear();
  lastLineage = undefined;
});

describe('作品来源摘要', () => {
  it('展示素材、方案版本、生成记录、任务和成片来源', async () => {
    lastLineage = lineage;
    const wrapper = render();
    await flushPromises();

    await wrapper.get(`[data-testid="project-detail-${SID}"]`).trigger('click');
    await flushPromises();

    const section = wrapper.get('[data-testid="project-lineage"]');
    expect(section.text()).toContain('素材甲.mp4');
    expect(section.text()).toContain('剪辑方案 v2 · 3 个镜头');
    expect(wrapper.get('[data-testid="lineage-derivation"]').text())
      .toContain('派生自任务 task-parent 第 2 条成片（父成片.mp4）');
    expect(section.text()).toContain('故事镜头 · keyframe · image-model · 已采纳');
    expect(section.text()).toContain('render · 已完成');
    expect(section.text()).toContain('来源批次');
    expect(section.text()).toContain('成片A.mp4 · 任务 task-child');
  });

  it('没有来源数据时不渲染来源摘要', async () => {
    lastLineage = undefined;
    const wrapper = render();
    await flushPromises();

    await wrapper.get(`[data-testid="project-detail-${SID}"]`).trigger('click');
    await flushPromises();

    expect(wrapper.find('[data-testid="project-lineage"]').exists()).toBe(false);
  });

  it('逐任务展示历史方案和素材，并区分未记录与未绑定', async () => {
    lastLineage = {
      ...lineage,
      tasks: [
        { ...lineage.tasks[0], task_id: 'old', plan_revision: 1,
          plan: { revision: 1, mode: 'shots', generated_by: 'manual', shot_count: 1,
            asset_ids: ['asset_1'], derivation: null } },
        { ...lineage.tasks[0], task_id: 'new', plan_revision: 2,
          plan: { ...lineage.plan!, asset_ids: ['asset_2'] } },
        { ...lineage.tasks[0], task_id: 'unbound', plan_revision: 0, plan: null },
        { ...lineage.tasks[0], task_id: 'unknown' },
        { ...lineage.tasks[0], task_id: 'missing', plan_revision: 7, plan: null },
      ],
    };
    const wrapper = render();
    await flushPromises();
    await wrapper.get(`[data-testid="project-detail-${SID}"]`).trigger('click');
    await flushPromises();

    const oldTask = wrapper.get('[data-testid="lineage-task-old"]').text();
    expect(oldTask).toContain('素材 素材甲.mp4 → 剪辑方案 v1 → 本任务');
    expect(oldTask).not.toContain('剪辑方案 v2');
    expect(oldTask).not.toContain('父成片');
    const newTask = wrapper.get('[data-testid="lineage-task-new"]').text();
    expect(newTask).toContain('素材 素材乙.mp4 → 剪辑方案 v2 → 本任务');
    expect(newTask).toContain('派生自任务 task-parent 第 2 条成片');
    expect(wrapper.get('[data-testid="lineage-task-unbound"]').text()).toContain('未绑定剪辑方案');
    expect(wrapper.get('[data-testid="lineage-task-unknown"]').text()).toContain('方案版本未记录');
    expect(wrapper.get('[data-testid="lineage-task-missing"]').text()).toContain('剪辑方案 v7（历史内容不可读取）');
  });

  it('显示口播文稿版本分段和旧数据未知版本', async () => {
    lastLineage = {
      ...lineage,
      plan: { ...lineage.plan!, revision: null, derivation: null },
      generations: [{ ...lineage.generations[0], family: 'speech', label: '口播音轨', kind: 'tts',
        shot_id: '', story_revision: null, speech_revision: 4, segment_count: 2,
        segment_ids: ['seg-a', 'seg-z'] }],
      warnings: ['部分历史记录格式异常，复制版本暂不可用。'],
    };
    const wrapper = render();
    await flushPromises();
    await wrapper.get(`[data-testid="project-detail-${SID}"]`).trigger('click');
    await flushPromises();

    expect(wrapper.get('[data-testid="lineage-generations"]').text()).toContain('口播文稿 v4 · 2 个分段');
    expect(wrapper.get('[data-testid="lineage-plan"]').text()).toContain('方案版本未记录');
    expect(wrapper.get('[data-testid="lineage-plan"]').text()).not.toContain('vnull');
    expect(wrapper.text()).toContain('复制版本暂不可用');
  });
});
