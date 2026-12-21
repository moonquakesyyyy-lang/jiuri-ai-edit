/**
 * 模型类型判断：区分「看图/对话模型」与「视频生成模型」。
 *
 * 由来（老大实际踩过）：把 `seedance-2.5` 填进「视频大模型（视觉）」，
 * 点测试得到 `404 model_not_found`。厂商没错 —— Seedance 只在视频生成模型表里，
 * 而视觉那一格发的是 `/chat/completions`，对话接口根本没有这个模型。
 *
 * 这里只做**提示**，不做阻断：模型命名随厂商变化，代码不该替用户断定对错。
 * 判据也很朴素 —— 只认业界普遍用法里的强特征词，宁可漏报也不误报。
 *
 * 为什么全部改成「词边界」而不是裸子串（两头的坑都踩过）：
 *  - 聚合站的模型名带厂商前缀，`MiniMax-Hailuo-02` 用 `^hailuo` 永远匹配不到，
 *    所以不能锚行首；
 *  - 但反过来只写裸子串，`individual` 会命中 `vidu`、`gpt-4o-audio-preview` 会命中
 *    `audio`（后者真的发生过，见下面配音那一节），等于给界面塞假提示；
 *  - 前后各加一个「紧邻的不是字母」的断言（`(?<![a-z])…(?![a-z])`）两头都堵住，
 *    同时放行 `seedance2-5-t2v` 这种厂商名紧跟数字的写法（数字不算字母）。
 */

/** 出片模型的强特征：视频生成厂商名 / veo 系编号 / 三类能力后缀。 */
const GENERATOR =
  /(?<![a-z])(?:seedance|kling|hailuo|pixverse|vidu|runway|dreamactor|sora|pika(?:labs)?|luma|ltx[-_]?video|cogvideo[a-z0-9.\-]*|hunyuan[-_]?video)(?![a-z])|(?<![a-z])veo[-_.]?\d|(?<![a-z0-9])(?:t2v|i2v|r2v)(?![a-z0-9])/i;
// 关于 `sora`：它原来躺在 UNDERSTANDING 里，属于归错类 —— Sora 是 OpenAI 的**出片**模型，
// 放错一边会让「出片」那一格填了 `sora-2` 却提示「这像对话模型」，正好反了。
//
// 关于删掉的 `gen-?\d`：这是给 Runway Gen-3 留的野通配，实际会把 `gen-4`、`xxx-gen-2`
// 之类完全无关的名字一起吞进来。Runway 的真名本来就带 `runway`，宁可漏报不误报。

/**
 * 对话/看图模型的强特征：能回答问题的那一类。
 *
 * `gpt-` 后面不跟「不是字母」的断言，是因为 `gpt-4o` / `gpt-4.1` 的尾巴本身就是字母/数字，
 * 只能靠前面的 `(?<![a-z])` 保证不是从别的单词里截出来的。
 */
const UNDERSTANDING =
  /(?<![a-z])gpt-[3-9]|(?<![a-z])(?:claude|gemini|qwen|deepseek|kimi|glm-[45])|(?<![a-z0-9])vl(?![a-z0-9])|(?<![a-z])(?:vision|omni)(?![a-z])|glm-?[45]v|doubao-seed/i;

/**
 * 这个名字像不像「视频生成模型」。
 *
 * 同一家的两代产品可能撞词（比如 Seedance 既有出片也有资产接口），
 * 所以「同时命中两类特征」时一律返回 false —— 拿不准就不提示。
 */
export function looksLikeVideoGenerator(name: string | undefined | null): boolean {
  const m = String(name || '').trim();
  if (!m) return false;
  return GENERATOR.test(m) && !UNDERSTANDING.test(m);
}

/**
 * 这个名字像不像「对话/看图模型」（用于在出片那一格做反向提示）。
 */
export function looksLikeVisionChatModel(name: string | undefined | null): boolean {
  const m = String(name || '').trim();
  if (!m) return false;
  return UNDERSTANDING.test(m) && !GENERATOR.test(m) && !IMAGE_GEN.test(m);
}

/**
 * 这个模型名是否带厂商前缀（聚合站如 Crun 要求 `bytedance/seedance2-5-t2v`）。
 * 只给提示用：填错时厂商会回 model_not_found，界面原样透出。
 */
export function hasVendorPrefix(name: string | undefined | null): boolean {
  return String(name || '').includes('/');
}

// ---------------- 按渠道筛选「拉回来的模型清单」 ----------------
//
// 由来（老大实际踩过）：配音卡片填了聚合站（Crun）的地址点「拉取模型列表」，
// 回来 60 多个 gpt-4.x / claude / gemini —— 全是对话模型，一个 TTS 都没有，
// 等于白拉。聚合站的 /models 返回的是它代理的全部模型，不区分用途，
// 所以前端必须按当前渠道把「目标模型」挑出来，并且把不相关的折叠掉。

/**
 * 配音（语音合成）模型的强特征。
 *
 * 这里原来有一条裸 `audio`，把 `gpt-4o-audio-preview` 这种「能听音频的对话模型」
 * 挑到了配音清单第一位 —— 用户点一下就 404。`audio` 不能整条删掉（`fish-audio`
 * 这类真配音模型还要靠它），所以改成词边界命中 + 下面那条窄排除。
 * `chattts` / `cosyvoice` 单列，是因为它们内部并没有独立的 `tts` / `voice` 词。
 */
const TTS = /(?<![a-z])(?:tts|chattts|sovits|cosyvoice|elevenlabs?|speech|voice|audio)(?![a-z])/i;

/**
 * 「能听音频」不等于「会合成语音」：这几类名字里带 tts/audio/speech 却属于别的能力。
 *  - `audio-preview` / `realtime`：对话/实时语音理解模型（`gpt-4o-audio-preview`）；
 *  - `whisper` / `transcrib*` / `*-to-text` / `asr`：语音转写，方向正好相反。
 * 窄排除只收这些明确词，不碰 `tts-1` / `gpt-4o-mini-tts` 这类真配音模型。
 */
const NOT_TTS =
  /(?<![a-z])audio[-_]?preview|(?<![a-z])gpt-(?:[0-9.]+[a-z]?-)?audio(?![a-z])|(?<![a-z])realtime(?![a-z])|transcrib|whisper|[-_]to[-_]text|(?<![a-z])asr(?![a-z])/i;
// `gpt-audio` / `gpt-4o-audio`：OpenAI 的「能听能说的对话模型」，走 /chat/completions，
// 不是 /audio/speech 配音接口，挑进配音清单点一下就 404。`gpt-4o-mini-tts` 不受影响（尾巴是 tts）。

/**
 * 既不对话、也不看图的「非生成」模型：向量、重排、转写、审核。
 * 聚合站 /models 里大量是 `qwen3-embedding-8b` / `qwen3-reranker-8b` / `gpt-4o-transcribe`，
 * 它们带着 qwen/gpt 前缀，只靠家族名判会被当成对话或看图模型推荐出来。
 */
const NOT_CHAT =
  /(?<![a-z])(?:embed(?:ding)?s?|rerank(?:er)?|moderation|transcrib\w*|whisper)(?![a-z])|(?<![a-z])asr(?![a-z])|[-_]to[-_]text/i;

/**
 * 图像生成模型：2026 年聚合站的 /models 里它们和对话模型混在一起
 * （`gpt-image-2`、`doubao-seedream-5`、`qwen-image-3`、`flux-2-pro`、`imagen-4`…）。
 * 它们走 images 接口，不走 /chat/completions；其中 `qwen-image` / `doubao-seedream`
 * 还会命中家族名被当成对话模型推荐出来，用户点一下就 404。
 * 和 TTS 一样只收厂商强特征词 + `t2i`，宁可漏报也不误伤真对话模型。
 */
const IMAGE_GEN =
  /(?<![a-z])(?:dall-e|gpt-image|seedream|qwen-image|nano[-_]?banana|imagen|flux|ideogram|recraft|kolors|hidream|stable[-_ ]?diffusion|sdxl|midjourney|wanx)(?![a-z])|(?<![a-z0-9])t2i(?![a-z0-9])|(?<![a-z])gemini-[a-z0-9.\-]*image(?![a-z])/i;

/** 支持图片/视频输入的模型特征（视觉理解）。 */
const VISION_INPUT =
  /(?<![a-z])gpt-[3-9]|(?<![a-z])(?:claude|gemini|qwen|pixtral|llava|internvl|molmo)(?![a-z])|(?<![a-z0-9])vl(?![a-z0-9])|(?<![a-z])(?:vision|omni)(?![a-z])|doubao-(?:seed|vision)|glm-?[45]v|minicpm-?v|step-1v|yi-vl/i;

/** 模型用途渠道：语言 / 视觉理解 / 配音 / 出片。 */
export type ModelChannel = 'llm' | 'vision' | 'tts' | 'video';

/** 配音判据统一走这里，避免「选清单」和「排除视觉」两处各写一半、慢慢走样。 */
function isTtsModel(m: string): boolean {
  return TTS.test(m) && !NOT_TTS.test(m);
}

/** 这个模型 ID 像不像当前渠道要用的那一类。 */
export function matchesModelChannel(name: string | undefined | null, channel: ModelChannel): boolean {
  const m = String(name || '').trim();
  if (!m) return false;
  if (channel === 'tts') return isTtsModel(m);
  if (channel === 'video') return GENERATOR.test(m);
  // 对话/看图两格只发 /chat/completions：配音、出片、向量、重排、转写模型都不该被推荐进来。
  // 出片这里用 GENERATOR 而不是 looksLikeVideoGenerator：`doubao-seedance-*` 同时撞
  // `doubao-seed`（UNDERSTANDING），后者会判「拿不准」放行，它就被推荐进对话格了。
  // 图像生成同理：`qwen-image-*` / `doubao-seedream-*` 都带家族名，不排除就会被推荐进对话格。
  if (isTtsModel(m) || NOT_CHAT.test(m) || IMAGE_GEN.test(m) || GENERATOR.test(m)) return false;
  if (channel === 'vision') return VISION_INPUT.test(m);
  return UNDERSTANDING.test(m) || VISION_INPUT.test(m);
}

/** 渠道的中文名，用于界面提示。 */
export const MODEL_CHANNEL_LABEL: Record<ModelChannel, string> = {
  llm: '对话',
  vision: '看图',
  tts: '配音',
  video: '出片',
};
