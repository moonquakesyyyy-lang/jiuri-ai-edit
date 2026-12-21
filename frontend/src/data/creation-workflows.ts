export type CreationWorkflowId =
  | 'free'
  | 'mix'
  | 'replicate'
  | 'drama'
  | 'avatar'
  | 'refine';

export interface CreationSubCapability {
  id: string;
  label: string;
  status: 'local-verified' | 'planned';
}

export interface CreationWorkflow {
  id: CreationWorkflowId;
  title: string;
  description: string;
  status: 'available' | 'planned';
  actionLabel: string;
  targetView: 'agent-chat' | 'mix' | 'replicate' | null;
  prompt: string;
  requirements: readonly string[];
  subCapabilities?: readonly CreationSubCapability[];
  validationGate?: 'paid-provider-quality';
}

export const CREATION_WORKFLOWS: readonly CreationWorkflow[] = [
  {
    id: 'free',
    title: '自由创作',
    description: '直接说清想做的视频，整理本地素材与资料，生成可修改的剪辑方案。',
    status: 'available',
    actionLabel: '开始创作',
    targetView: 'agent-chat',
    prompt: '帮我梳理这次视频创作目标和可执行方案；需要时先询问素材目录、目标平台、时长、风格、数量和输出要求，再读取素材、按需调研并生成可编辑剪辑方案。',
    requirements: [
      '已配置可用的对话模型',
      '混剪或复刻执行需选择素材并满足对应服务条件',
    ],
  },
  {
    id: 'mix',
    title: '批量混剪',
    description: '选定素材目录、比例和时长，批量生成多条可微调的竖屏或横屏成片。',
    status: 'available',
    actionLabel: '开始混剪',
    targetView: 'mix',
    prompt: '帮我制定批量混剪方案；先询问素材目录、片段策略、目标时长、比例、画面数量、节奏和输出要求，再生成可编辑镜头表供我核对。',
    requirements: [
      '已选择可读取的视频素材目录',
      '已生成并通过服务端校验的镜头方案',
      '正式制作前完成预览和制作确认',
    ],
  },
  {
    id: 'replicate',
    title: '参考片复刻',
    description: '拆解参考片的镜头与节奏，逐镜替换成你的素材并核对参数后合成。',
    status: 'available',
    actionLabel: '开始复刻',
    targetView: 'replicate',
    prompt: '帮我梳理参考片复刻方案；先询问参考片、目标素材、需要保留的元素、逐镜改写要求、视频模型和费用上限，再拆解镜头供我确认。',
    requirements: [
      '已选择当前素材清单中的参考片',
      '使用画面描述和提示词时已配置看图模型',
      '已为逐镜生成分配视频模型并核对单次费用',
      '已由用户确认镜头映射和生成参数',
    ],
  },
  {
    id: 'drama',
    title: '短剧/漫剧',
    description: '已支持剧本分镜、原素材、T2V、关键帧、I2V 和转剪辑方案，整剧流程逐步完善中。',
    status: 'planned',
    actionLabel: '查看接入条件',
    targetView: null,
    prompt: '帮我整理短剧/漫剧创作需求与分镜接入条件；先确认故事梗概、篇幅或集数、目标平台、画风、人物设定和关键场景。',
    requirements: [
      '已保存含角色、场景与至少一个分镜的故事草稿',
      '镜头引用当前创作中的原视频或已采纳生成视频',
      'T2V 与 I2V 模型已配置，并逐镜核对服务商费用',
      '关键帧已生成、预览并独立采纳后再用于 I2V',
      '转为剪辑方案前为每镜选择有效素材区间',
    ],
    subCapabilities: [
      { id: 'story-draft', label: '剧本、角色、场景与镜头草稿', status: 'local-verified' },
      { id: 'source-video', label: '原素材逐镜区间', status: 'local-verified' },
      { id: 't2v', label: '文生视频', status: 'local-verified' },
      { id: 'keyframe', label: '关键帧生成与独立采纳', status: 'local-verified' },
      { id: 'i2v', label: '关键帧图生视频', status: 'local-verified' },
      { id: 'edit-plan', label: '转剪辑方案与预览成片', status: 'local-verified' },
    ],
    validationGate: 'paid-provider-quality',
  },
  {
    id: 'avatar',
    title: '口播配音',
    description: '写好口播文稿、分段配音并试听采纳，叠加字幕直接导出 MP4 与 SRT。',
    status: 'planned',
    actionLabel: '进入文稿与配音',
    targetView: null,
    prompt: '帮我制作口播配音；先确认文稿、目标平台、配音档案、音色、视频素材、字幕和导出规格。',
    requirements: [
      '口播文案与目标平台',
      '已配置的配音模型与默认音色',
      '分段音轨试听与逐段采纳',
      '视频素材、字幕与导出规格',
    ],
    subCapabilities: [
      { id: 'speech-draft', label: '口播文稿与分段', status: 'local-verified' },
      { id: 'tts-generation', label: '配音生成、查询与恢复', status: 'local-verified' },
      { id: 'audio-review', label: '音轨试听与逐段采纳', status: 'local-verified' },
      { id: 'speech-render', label: '视频配音、字幕与中断重试', status: 'local-verified' },
    ],
    validationGate: 'paid-provider-quality',
  },
  {
    id: 'refine',
    title: '真人精剪',
    description: '识别真人口播字幕，挑出停顿、口误和重复段，核对删减后同步导出。',
    status: 'planned',
    actionLabel: '查看接入条件',
    targetView: null,
    prompt: '帮我整理真人精剪需求与接入条件；先确认源素材、目标时长、字幕、删改重点、包装风格和导出规格。',
    requirements: [
      '真人源素材与现有剪辑版本',
      '目标时长与内容保留重点',
      '需要删除的停顿、重复段或赘词',
      '字幕样式与识别要求',
      '包装风格、画幅和导出规格',
    ],
  },
];

export function getCreationWorkflow(
  id: CreationWorkflowId,
): CreationWorkflow | undefined {
  return CREATION_WORKFLOWS.find((workflow) => workflow.id === id);
}
