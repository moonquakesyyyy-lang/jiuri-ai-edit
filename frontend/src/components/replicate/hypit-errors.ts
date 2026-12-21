/**
 * Hypit 门禁失败码 → 小白能懂的中文（P5 / 契约 §2.3）。
 *
 * 后端只回机器码（`E_HYPIT_*`），错误体里可能还夹着路径、ref、堆栈这类工程细节。
 * 页面上必须先给一句人话结论 + 一句「怎么办」，工程细节折叠起来给愿意看的人看。
 * 文案要求：不出现 task_id / ref / SVML / preflight 这类词，除非当成「细节」引用。
 */

export interface HypitErrorCopy {
  /** 失败码原文，方便日志与测试对齐 */
  code: string;
  /** 一句话结论：出了什么事 */
  title: string;
  /** 为什么会这样（小白能懂的因果，不是堆栈） */
  detail: string;
  /** 怎么办：可以照着做的动作 */
  action: string;
  /** 是否建议直接切「快速模式」先把片子出了 */
  suggestQuickMode: boolean;
}

/** 契约 §2.3 的全部失败码，顺序即优先级（页面只展示第一个命中的）。 */
export const HYPIT_ERROR_CODES = [
  'E_HYPIT_RUNTIME_MISSING',
  'E_HYPIT_BROWSER_ACL',
  'E_HYPIT_DISABLED',
  'E_HYPIT_DRAFT_INVALID',
  'E_HYPIT_PREFLIGHT',
  'E_HYPIT_CONTEXT',
  'E_HYPIT_SUBMIT',
  'E_HYPIT_OBSERVE',
  'E_HYPIT_SYNC',
  'E_HYPIT_ARTIFACT',
] as const;

export type HypitErrorCode = (typeof HYPIT_ERROR_CODES)[number];

export const HYPIT_ERROR_COPY: Record<HypitErrorCode, HypitErrorCopy> = {
  E_HYPIT_RUNTIME_MISSING: {
    code: 'E_HYPIT_RUNTIME_MISSING',
    title: '爆款复刻引擎的文件不全，现在出不了片',
    detail:
      '软件里自带的那套爆款复刻引擎缺文件（常见是安装包没带全，或者被安全软件清理掉了）。这不是你的素材问题。',
    action:
      '先重新安装一次最新版；装完还不行，就点右上角「⋯ → 关于 Hypit」把版本信息发给客服。急着出片可以先切「快速模式（不用 Hypit）」。',
    suggestQuickMode: true,
  },
  E_HYPIT_BROWSER_ACL: {
    code: 'E_HYPIT_BROWSER_ACL',
    title: '软件装在了一个权限受限的目录，浏览器起不来',
    detail:
      '爆款复刻出片要用内置浏览器渲染画面。你当前的安装目录被系统加了「禁止删除/修改子项」的权限限制，浏览器一启动就崩（表现为 0x80000003）。',
    action:
      '请把软件装到 D:\\JiuriAIEdit 这类新建目录（不要在 D:\\新 这种已有权限限制的目录里跑）；装好再重开软件。急着出片可以先切「快速模式（不用 Hypit）」。',
    suggestQuickMode: true,
  },
  E_HYPIT_DISABLED: {
    code: 'E_HYPIT_DISABLED',
    title: '爆款复刻的执行开关是关着的',
    detail:
      '为了安全，爆款复刻默认要你手动打开「允许在本机执行」才会真正渲染。现在这个开关没开，或者运行模式不是「只在本机跑」。',
    action:
      '到设置页把「允许本机执行爆款复刻」打开（运行模式保持「只在本机」），再回到这一页重试。',
    suggestQuickMode: true,
  },
  E_HYPIT_DRAFT_INVALID: {
    code: 'E_HYPIT_DRAFT_INVALID',
    title: '稿子没通过检查，改了好几遍还是不行',
    detail:
      '这次要用的画面方案（模板 + 你填的替换内容）有对不上的地方，软件自己修了 3 轮仍然没通过，所以停下来了，没有硬着头皮出片。',
    action:
      '少填几个替换项、把模板换回简单的一套再试；也可以切「快速模式（不用 Hypit）」按参考片逐镜出片。',
    suggestQuickMode: true,
  },
  E_HYPIT_PREFLIGHT: {
    code: 'E_HYPIT_PREFLIGHT',
    title: '出片前的环境检查没通过',
    detail:
      '正式渲染前会先做一遍环境与授权检查（素材、输出目录、执行授权都在内）。这次检查拒绝了，具体原因在下面的细节里。',
    action:
      '按细节里的提示改（常见是输出目录不可写、素材被占用）；改完点「重新出片」。',
    suggestQuickMode: false,
  },
  E_HYPIT_CONTEXT: {
    code: 'E_HYPIT_CONTEXT',
    title: '这次出片的项目信息对不上',
    detail:
      '任务已经建好了，但它的项目或授权信息跟当前不一致（常见于换过账号，或者任务是从别处带过来的）。',
    action: '换一个参考片重走一遍；还不行就点「新建任务」，别在旧任务上反复提交。',
    suggestQuickMode: false,
  },
  E_HYPIT_SUBMIT: {
    code: 'E_HYPIT_SUBMIT',
    title: '渲染任务没能提交上去',
    detail: '环境检查过了，但把任务交给渲染引擎的时候失败了，片子还没有开始做。',
    action: '点「重新出片」再试一次；连续失败就把细节发给客服。急着出片可以切「快速模式（不用 Hypit）」。',
    suggestQuickMode: true,
  },
  E_HYPIT_OBSERVE: {
    code: 'E_HYPIT_OBSERVE',
    title: '渲染中途失败或等太久了',
    detail:
      '任务已经提交，但渲染过程报错，或者超时没有等到结果。已经渲出来的部分不会保存。',
    action:
      '先确认磁盘空间够、别同时开太多出片任务，然后点「重新出片」；反复失败就切「快速模式（不用 Hypit）」。',
    suggestQuickMode: true,
  },
  E_HYPIT_SYNC: {
    code: 'E_HYPIT_SYNC',
    title: '片子做完了，但账本没记上',
    detail: '视频已经渲染出来，只是把这次出片登记进任务记录时失败了。任务中心可能看不到这一条。',
    action: '去输出目录看一眼成片在不在；在的话直接用。不在就点「重新出片」再跑一次。',
    suggestQuickMode: false,
  },
  E_HYPIT_ARTIFACT: {
    code: 'E_HYPIT_ARTIFACT',
    title: '片子导出或校验失败',
    detail: '渲染完成，但把成品复制到输出目录、或者校验成品尺寸时长的时候失败了。',
    action:
      '检查输出目录是否有写权限、磁盘是否满了，然后点「重新出片」。成品不会静默丢，失败就是没出。',
    suggestQuickMode: false,
  },
};

/** 从任意错误体 / 文案里抠出 `E_HYPIT_*`（后端有时把它塞在 message、detail 或 JSON 字符串里）。 */
export function matchHypitErrorCode(raw?: string | null): HypitErrorCode | null {
  if (!raw) return null;
  const text = String(raw);
  for (const code of HYPIT_ERROR_CODES) {
    if (text.includes(code)) return code;
  }
  return null;
}

/** 是 `E_HYPIT_*` 里的合法码。 */
export function isHypitErrorCode(code?: string | null): code is HypitErrorCode {
  return !!code && (HYPIT_ERROR_CODES as readonly string[]).includes(code);
}

/**
 * 取中文文案：先按码取，取不到就从文案里抠码。
 * 都不命中返回 null（调用方自己决定显示什么兜底文案，别把英文码甩给用户）。
 */
export function describeHypitError(raw?: string | null): HypitErrorCopy | null {
  if (!raw) return null;
  const code = isHypitErrorCode(raw) ? raw : matchHypitErrorCode(raw);
  return code ? HYPIT_ERROR_COPY[code] : null;
}

/** 一行式文案（toast / 行内提示用）。 */
export function hypitErrorLine(raw?: string | null): string {
  const copy = describeHypitError(raw);
  if (!copy) return '';
  return `${copy.title}。${copy.action}`;
}
