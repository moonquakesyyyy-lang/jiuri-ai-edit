import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { flushPromises, mount } from '@vue/test-utils';
import HypitView from '../views/HypitView.vue';
import { apiClient } from '../services/api-client';
import { legacyApi } from '../services/legacy-api';

beforeEach(() => {
  setActivePinia(createPinia());
  vi.spyOn(apiClient, 'getHypitStatus').mockResolvedValue({enabled: true} as any);
  vi.spyOn(legacyApi, 'hypitProjectFiles').mockResolvedValue({task_id: 'bound', files: []});
  vi.spyOn(legacyApi, 'hypitTemplates').mockResolvedValue({task_id: 'bound', templates: [{template_id: 'test'}]});
  vi.spyOn(legacyApi, 'hypitProjectTemplate').mockResolvedValue({ok: true, template: {bundle: {run_path: 'main.svrun'}}});
  vi.spyOn(apiClient, 'requestLegacy').mockResolvedValue({result: {draft_ref: 'draft-issued'}});
});
afterEach(() => vi.restoreAllMocks());

it('工程操作始终使用对话指定任务，回执解包后依次开放审批、提交与回传', async () => {
  vi.spyOn(legacyApi, 'hypitExecutionStatus').mockResolvedValue({enabled: true});
  const list = vi.spyOn(legacyApi, 'listAgentTasks');
  const preflight = vi.spyOn(legacyApi, 'hypitPreflight').mockResolvedValue({ok: true, result: {preflight_ref: 'pf'}});
  const approve = vi.spyOn(legacyApi, 'hypitApprove').mockResolvedValue({ok: true, result: {approval_ref: 'ap'}});
  const submit = vi.spyOn(legacyApi, 'hypitSubmit').mockResolvedValue({ok: true, result: {operation_ref: 'op'}});
  const observe = vi.spyOn(legacyApi, 'hypitObserve').mockResolvedValue({ok: true});
  const sync = vi.spyOn(legacyApi, 'hypitSyncLocal').mockResolvedValue({ok: true});
  vi.spyOn(legacyApi, 'hypitArtifacts').mockResolvedValue({artifacts: []} as any);
  const wrapper = mount(HypitView, {props: {taskId: 'bound'}});
  await flushPromises();
  expect(list).not.toHaveBeenCalled();
  expect(wrapper.get('[data-testid="hypit-bound-task"]').text()).toContain('bound');
  const steps = wrapper.findAll('.step-btn');
  expect(steps.every(step => step.attributes('disabled') !== undefined)).toBe(true);
  await wrapper.get('select').setValue('test');
  await flushPromises();
  await wrapper.findAll('button').find(b => b.text().includes('校验草稿'))!.trigger('click');
  await flushPromises();
  for (const step of steps) {
    expect(step.attributes('disabled')).toBeUndefined();
    await step.trigger('click');
    await flushPromises();
  }
  expect(preflight).toHaveBeenCalledWith({task_id: 'bound', draft_ref: 'draft-issued'});
  expect(approve).toHaveBeenCalledWith({task_id: 'bound', preflight_ref: 'pf'});
  expect(submit).toHaveBeenCalledWith({task_id: 'bound', approval_ref: 'ap'});
  expect(observe).toHaveBeenCalledWith({task_id: 'bound', operation_ref: 'op'});
  expect(sync).toHaveBeenCalledWith({task_id: 'bound', operation_ref: 'op'});
  wrapper.unmount();
});

it('全局运行时可用时仍按指定任务的执行状态禁用预检', async () => {
  vi.spyOn(legacyApi, 'hypitExecutionStatus').mockResolvedValue({enabled: false, reason: 'execution_disabled'});
  const wrapper = mount(HypitView, {props: {taskId: 'bound'}});
  await flushPromises();
  await wrapper.get('select').setValue('test');
  await flushPromises();
  await wrapper.findAll('button').find(b => b.text().includes('校验草稿'))!.trigger('click');
  await flushPromises();
  expect(wrapper.text()).toContain('执行未开启');
  expect(wrapper.get('.step-btn').attributes('disabled')).toBeDefined();
  wrapper.unmount();
});
