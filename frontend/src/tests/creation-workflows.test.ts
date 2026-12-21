import { describe, expect, it } from 'vitest';
import {
  CREATION_WORKFLOWS,
  getCreationWorkflow,
  type CreationWorkflowId,
} from '@/data/creation-workflows';

const workflowIds: readonly CreationWorkflowId[] = [
  'free',
  'mix',
  'replicate',
  'drama',
  'avatar',
  'refine',
];

describe('creation workflow contract', () => {
  it('keeps the six creation workflow IDs unique and stable', () => {
    expect(CREATION_WORKFLOWS).toHaveLength(6);
    expect(CREATION_WORKFLOWS.map(({ id }) => id)).toEqual(workflowIds);
    expect(new Set(CREATION_WORKFLOWS.map(({ id }) => id)).size).toBe(6);
  });

  it('maps available workflows to existing frontend views', () => {
    expect(
      CREATION_WORKFLOWS.filter(({ status }) => status === 'available').map(
        ({ id, targetView }) => [id, targetView],
      ),
    ).toEqual([
      ['free', 'agent-chat'],
      ['mix', 'mix'],
      ['replicate', 'replicate'],
    ]);
  });

  it('keeps planned workflows behind explicit stage gates', () => {
    const planned = CREATION_WORKFLOWS.filter(
      ({ status }) => status === 'planned',
    );

    expect(planned.map(({ id }) => id)).toEqual(['drama', 'avatar', 'refine']);
    for (const workflow of planned) {
      expect(workflow.targetView).toBeNull();
      expect(workflow.actionLabel).toBe(
        workflow.id === 'avatar' ? '进入文稿与配音' : '查看接入条件',
      );
      expect(workflow.prompt).toContain(workflow.id === 'avatar' ? '口播配音' : '接入条件');
      expect(workflow.requirements.length).toBeGreaterThanOrEqual(workflow.id === 'avatar' ? 4 : 5);
    }
  });

  it('describes verified short-drama subcapabilities without promoting the full workflow', () => {
    const drama = getCreationWorkflow('drama');
    expect(drama?.status).toBe('planned');
    expect(drama?.targetView).toBeNull();
    expect(drama?.validationGate).toBe('paid-provider-quality');
    expect(drama?.subCapabilities?.map(({ id, status }) => [id, status])).toEqual([
      ['story-draft', 'local-verified'],
      ['source-video', 'local-verified'],
      ['t2v', 'local-verified'],
      ['keyframe', 'local-verified'],
      ['i2v', 'local-verified'],
      ['edit-plan', 'local-verified'],
    ]);
    expect(drama?.description).toContain('T2V');
    expect(drama?.description).toContain('关键帧');
    expect(drama?.description).toContain('I2V');
  });

  it('describes the speech writing, audio and rendering workflow', () => {
    const avatar = getCreationWorkflow('avatar');
    expect(avatar?.status).toBe('planned');
    expect(avatar?.targetView).toBeNull();
    expect(avatar?.actionLabel).toBe('进入文稿与配音');
    expect(avatar?.description).toContain('文稿');
    expect(avatar?.description).toContain('配音');
    expect(avatar?.title).toBe('口播配音');
    expect(avatar?.description).toContain('字幕');
    expect(avatar?.validationGate).toBe('paid-provider-quality');
    expect(
      avatar?.subCapabilities?.map(({ id, status }) => [id, status]),
    ).toEqual([
      ['speech-draft', 'local-verified'],
      ['tts-generation', 'local-verified'],
      ['audio-review', 'local-verified'],
      ['speech-render', 'local-verified'],
    ]);
  });

  it('provides first-person requests ready to send from every card', () => {
    for (const workflow of CREATION_WORKFLOWS) {
      expect(workflow.prompt.startsWith('帮我')).toBe(true);
      expect(workflow.prompt.length).toBeLessThanOrEqual(120);
    }
  });

  it('routes only implemented workflows to a generation workspace', () => {
    for (const workflow of CREATION_WORKFLOWS) {
      if (workflow.status === 'planned') {
        expect(workflow.targetView).toBeNull();
      } else {
        expect(['agent-chat', 'mix', 'replicate']).toContain(
          workflow.targetView,
        );
      }
    }
  });

  it('looks up a workflow by its typed ID', () => {
    expect(getCreationWorkflow('replicate')?.title).toBe('参考片复刻');
    expect(getCreationWorkflow('avatar')?.status).toBe('planned');
  });
});
