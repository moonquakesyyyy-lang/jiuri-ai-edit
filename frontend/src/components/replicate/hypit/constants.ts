/**
 * Hypit 向导的固定常量：三套内置模板、进度阶段中文、署名信息。
 *
 * 模板 id 是后端白名单枚举（`koubo | ranking | street`，契约 §2.1），
 * 中文名称与一句话说明只在这里维护，界面上不要再各写一份。
 */
import type { HypitStage, HypitTemplateId } from '@/types/api';

export interface HypitReplaceField {
  /** 模板占位键名，必须匹配后端键名正则 `[A-Za-z0-9_]{1,32}` */
  key: string;
  /** 给用户看的字段名 */
  label: string;
  /** 输入框占位示例 */
  placeholder: string;
  /**
   * 后端模板里是不是必填。对齐 `legacy/hypit-templates/<id>/template.json` 的
   * `required`：填了必填项才放行，否则一定在门禁 `bch_hypit_templates` 那步失败，
   * 用户却在填表时看不出问题。可选字段留空由模板的 `default` 兜底。
   */
  required?: boolean;
  /**
   * 后端模板的字符上限（同一个 `template.json` 的 `maxLength`）。
   *
   * 超了会在门禁校验里被拒，而请求体本身允许到 200 字，所以必须在这里就拦住——
   * 否则用户写完一整段文案、点出片，等到渲染才收到一句看不懂的模板错误。
   */
  maxLength?: number;
}

export interface HypitTemplateMeta {
  id: HypitTemplateId;
  /** 中文名称 */
  name: string;
  /** 一句话说明（小白看得懂「这套模板能出什么片子」） */
  desc: string;
  /** 这套模板建议的替换项 */
  fields: HypitReplaceField[];
}

export const HYPIT_TEMPLATES: HypitTemplateMeta[] = [
  {
    id: 'koubo',
    name: '口播',
    desc: '一个人对着镜头讲，字幕跟着语速走。适合知识分享、带货讲解、经验复盘。',
    fields: [
      { key: 'KICKER', label: '主播名字', placeholder: '小美', maxLength: 12 },
      { key: 'TITLE', label: '这期讲什么', placeholder: '3 个存钱小技巧', required: true, maxLength: 40 },
      { key: 'SUBTITLE', label: '补充说明', placeholder: '从今天开始', required: true, maxLength: 60 },
      { key: 'FOOTNOTE', label: '结尾口号', placeholder: '关注我，下期见', maxLength: 24 },
    ],
  },
  {
    id: 'ranking',
    name: '排行榜',
    desc: '第 1 名到第 N 名逐个揭晓，节奏快、有榜单感。适合盘点、榜单、对比类选题。',
    fields: [
      { key: 'TITLE', label: '榜单标题', placeholder: '国产剧 Top3', required: true, maxLength: 24 },
      { key: 'SUBTITLE', label: '榜单说明', placeholder: '本期精选', maxLength: 40 },
      { key: 'ROW1', label: '第一名', placeholder: '第 1 名《狂飙》', required: true, maxLength: 40 },
      { key: 'ROW2', label: '第二名', placeholder: '第 2 名《漫长的季节》', required: true, maxLength: 40 },
      { key: 'ROW3', label: '第三名', placeholder: '第 3 名《山海情》', required: true, maxLength: 40 },
      { key: 'FOOTNOTE', label: '数据来源', placeholder: '豆瓣评分', maxLength: 30 },
    ],
  },
  {
    id: 'street',
    name: '街访',
    desc: '街头一问一答，带大字幕条，真实感强。适合聊话题、做随机采访、测路人观点。',
    fields: [
      { key: 'KICKER', label: '受访者称呼', placeholder: '路过的大学生', maxLength: 10 },
      { key: 'QUESTION', label: '问什么', placeholder: '你一个月存多少钱', required: true, maxLength: 60 },
      { key: 'ANSWER', label: '回答内容', placeholder: '每月存下收入的一半', required: true, maxLength: 80 },
      { key: 'LOCATION', label: '在哪拍', placeholder: '大学城', maxLength: 30 },
    ],
  },
];

export const DEFAULT_HYPIT_TEMPLATE_ID: HypitTemplateId = 'koubo';

export function getHypitTemplate(id: string | null | undefined): HypitTemplateMeta | null {
  if (!id) return null;
  return HYPIT_TEMPLATES.find((t) => t.id === id) || null;
}

/**
 * `stage` → 中文（契约 §2.2）。后端 stage 取值是契约的一部分，
 * 这里缺一个就会让用户在进度条上看到英文代码。
 */
export const HYPIT_STAGE_COPY: Record<HypitStage, string> = {
  starting: '已进入队列，马上开始',
  'hypit-validate': '正在校验画面方案（最多自动修 3 轮）',
  'hypit-preflight': '正在检查出片环境',
  'hypit-approve': '正在获取本机执行授权',
  'hypit-submit': '正在提交渲染任务',
  'hypit-observe': '正在渲染出片',
  'hypit-sync': '正在登记任务记录',
  publishing: '正在导出成品到输出目录',
};

/** 未知 stage 的中文兜底（后端加了新阶段时不会露出英文）。 */
export const HYPIT_STAGE_FALLBACK = '正在出片';

export function hypitStageLabel(stage?: string | null): string {
  if (!stage) return HYPIT_STAGE_FALLBACK;
  const clean = String(stage).trim();
  if (clean in HYPIT_STAGE_COPY) return HYPIT_STAGE_COPY[clean as HypitStage];
  return HYPIT_STAGE_FALLBACK;
}

/** 向导 6 步的中文标题与提示（P5 第 1 条），顺序即流程顺序。 */
export const HYPIT_WIZARD_STEPS = [
  { id: 'reference', title: '导入参考片', hint: '选一条想复刻节奏的爆款视频，没有也能出片' },
  { id: 'template', title: '选模板', hint: '口播 / 排行榜 / 街访，挑一套最接近你选题的' },
  { id: 'assets', title: '放素材', hint: '挑出要放进片子里的素材，至少 1 个' },
  { id: 'replace', title: '填替换内容', hint: '把模板里的占位词换成你的文案' },
  { id: 'preview', title: '预览', hint: '确认一遍参数，可选粘贴自己的画面方案' },
  { id: 'result', title: '出片', hint: '提交后看进度，完成就能打开成片' },
] as const;

export type HypitWizardStepId = (typeof HYPIT_WIZARD_STEPS)[number]['id'];

/**
 * 署名与版权（任务书 1.1 第 1(c) 条 / 红线）。
 *
 * `legacy/vendor/hypit/LICENSE` 原文：使用 Hypit 过程中，不得删除或修改其命令行界面、
 * 生成的运行报告与 manifest、以及任何面向用户的界面中呈现的名称、LOGO 与版权信息。
 * 所以这几行**只读展示**，任何 PR 都不许删改。
 */
export const HYPIT_ATTRIBUTION = {
  name: 'Hypit',
  cliVersion: '0.3.1',
  runtime: 'Node 22.18.0 · chrome-headless-shell 156',
  vendor: 'Hypit.AI',
  copyright: '© 2026 Hypit.AI',
  /** 出片报告里的一行式署名 */
  line: '本片由 Hypit（Hypit.AI）渲染 · © 2026 Hypit.AI',
  /** 关于页/报告里的完整说明 */
  notice:
    'Hypit 名称、LOGO 与版权信息按许可证第 1(c) 条原样保留，未做删改。出片成品的版权与使用权归你本人（许可证第 3 条）。',
  licenseHint:
    'Hypit 以修改版 Apache License 2.0 授权：自用与为客户制作可用；对外商业分发（含随包捆绑）需 Hypit.AI 书面授权。',
} as const;
