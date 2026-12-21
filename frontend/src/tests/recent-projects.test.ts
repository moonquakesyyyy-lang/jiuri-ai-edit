// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia, type Pinia } from 'pinia';
import { defineComponent, h, KeepAlive, nextTick, ref } from 'vue';
import RecentProjects from '../components/agent/RecentProjects.vue';
import { agentSessionApi, type ProjectSpaceRecord } from '../services/agent-session-api';
import { projectSpaceApi } from '../services/project-space-api';
import { useAppStore } from '../stores/app-state';
import { useProjectSpaceStore } from '../stores/project-space-store';

const SESSION_ID = 'sess_recent_123456789';
const wrappers: VueWrapper[] = [];

function project(): ProjectSpaceRecord {
  return {
    session_id: SESSION_ID,
    workspace: 'agent',
    state: 'idle',
    created_at: '2026-11-13T08:00:00+08:00',
    updated_at: '2026-11-13T09:00:00+08:00',
    plan_revision: 2,
    title: '图书带货混剪',
    archived: 0,
    index_revision: 1,
    summary: {
      kind: '批量混剪',
      asset_count: 3,
      task_count: 0,
      asset_names: ['封面.mp4', '书页.jpg'],
      story_title: '',
      speech_title: '',
      task_types: [],
      excerpt: '图书短视频',
      plan_revision: 2,
      workspace: 'agent',
      state: 'idle',
    },
  };
}

function render(): VueWrapper {
  const wrapper = mount(RecentProjects, { global: { plugins: [pinia] } });
  wrappers.push(wrapper);
  return wrapper;
}

let pinia: Pinia;

beforeEach(() => {
  localStorage.clear();
  pinia = createPinia();
  setActivePinia(pinia);
  vi.spyOn(projectSpaceApi, 'list').mockResolvedValue({ projects: [project()], count: 1 });
  vi.spyOn(projectSpaceApi, 'detail').mockResolvedValue(project());
  vi.spyOn(agentSessionApi, 'createSession').mockRejectedValue(new Error('不应创建会话'));
});

afterEach(() => {
  wrappers.splice(0).forEach((wrapper) => wrapper.unmount());
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('最近作品', () => {
  it('首页按固定参数读取六条作品且不创建会话', async () => {
    const wrapper = render();
    await flushPromises();

    expect(projectSpaceApi.list).toHaveBeenCalledTimes(1);
    expect(projectSpaceApi.list).toHaveBeenCalledWith('', false, 6);
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
    expect(wrapper.get('[data-testid="recent-projects"]').text()).toContain('图书带货混剪');
  });

  it('点击作品通过 store.open 读取详情并导航作品空间', async () => {
    const wrapper = render();
    await flushPromises();
    const space = useProjectSpaceStore(pinia);
    const open = vi.spyOn(space, 'open');

    await wrapper.get(`[data-testid="recent-project-${SESSION_ID}"]`).trigger('click');
    await flushPromises();

    expect(open).toHaveBeenCalledWith(SESSION_ID);
    expect(projectSpaceApi.detail).toHaveBeenCalledWith(SESSION_ID);
    expect(space.selected?.session_id).toBe(SESSION_ID);
    expect(useAppStore().currentView).toBe('projects');
    expect(agentSessionApi.createSession).not.toHaveBeenCalled();
  });

  it('读取失败显示错误并可按原参数重试', async () => {
    vi.mocked(projectSpaceApi.list)
      .mockRejectedValueOnce(new Error('作品索引暂不可用'))
      .mockResolvedValueOnce({ projects: [project()], count: 1 });
    const wrapper = render();
    await flushPromises();

    expect(wrapper.get('p[role="status"]').text()).toContain('最近作品读取失败');

    await wrapper.get('p[role="status"] button').trigger('click');
    await flushPromises();

    expect(wrapper.text()).toContain('图书带货混剪');
    expect(projectSpaceApi.list).toHaveBeenCalledTimes(2);
    expect(projectSpaceApi.list).toHaveBeenNthCalledWith(1, '', false, 6);
    expect(projectSpaceApi.list).toHaveBeenNthCalledWith(2, '', false, 6);
  });

  it('没有作品时显示空态', async () => {
    vi.mocked(projectSpaceApi.list).mockResolvedValue({ projects: [], count: 0 });
    const wrapper = render();
    await flushPromises();

    expect(wrapper.text()).toContain('开始创作后，可在这里续做作品。');
    expect(wrapper.find('ul').exists()).toBe(false);
  });

  it('挂载和激活共用加载守卫，激活后重新读取', async () => {
    let resolveList!: (value: { projects: ProjectSpaceRecord[]; count: number }) => void;
    const pending = new Promise<{ projects: ProjectSpaceRecord[]; count: number }>((resolve) => {
      resolveList = resolve;
    });
    vi.mocked(projectSpaceApi.list).mockReturnValueOnce(pending);
    const show = ref(true);
    const Harness = defineComponent({
      setup() {
        return () => h(KeepAlive, null, {
          default: () => show.value ? h(RecentProjects) : h('div'),
        });
      },
    });
    const wrapper = mount(Harness, { global: { plugins: [pinia] } });
    wrappers.push(wrapper);
    await nextTick();

    expect(projectSpaceApi.list).toHaveBeenCalledTimes(1);

    resolveList({ projects: [], count: 0 });
    await flushPromises();
    show.value = false;
    await nextTick();
    show.value = true;
    await nextTick();
    await flushPromises();

    expect(projectSpaceApi.list).toHaveBeenCalledTimes(2);
    expect(projectSpaceApi.list).toHaveBeenLastCalledWith('', false, 6);
  });
});
