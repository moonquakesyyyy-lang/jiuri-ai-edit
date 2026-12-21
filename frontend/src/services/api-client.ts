import type {
  HealthCheckResponse,
  ImportAssetsResponse,
  DetectShotsResponse,
  AssetQuality,
  VideoAsset,
  AppSettings,
  LLMSettings,
  VLMSettings,
  TTSSettings,
  TTSProbeResult,
  VideoProbeResult,
  LegacyServiceInfo,
  AIConnectionTestResult,
  AgentPlanRequest,
  AgentPlanData,
  AgentStatus,
  AgentJob,
  HypitStatusResponse,
  HypitDraftValidateRequest,
  HypitDraftValidateResponse,
  HypitHealthResponse,
  HypitAvailability,
  HypitCostEstimateResponse,
  HypitProvidersResponse,
  HypitTemplateId,
  ModelHub,
  HubProvider,
  HubFetchResult,
} from '../types/api';
import type {
  CreateTaskPayload,
  CreateTaskResponse,
  TaskCategory,
  TaskCategoryAssignResponse,
  TaskCategoryDeleteResponse,
  TaskCategoryListResponse,
  TaskDeleteResponse,
  TaskDeletionResult,
  TaskListQuery,
  TaskListResponse,
  TaskProject,
  TaskSnapshot,
} from '../types/task';
import type { AppBootstrap } from '../types/bootstrap';
import { mockBackend } from './mock-server';
import { desktopBridge } from './desktop-bridge';

export class ApiError extends Error {
  public status: number;
  public code?: string;
  public detail?: string;

  constructor(message: string, status = 500, code?: string, detail?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

/** 程序缺少某个接口时给用户看的话（原始信息放进 detail，界面可展开查看）。 */
export const MISSING_FEATURE_MESSAGE = '当前程序缺少这个功能，可能是前后端版本不一致，请重新安装最新版本';

/**
 * 把「接口不存在」类错误翻译成人话。
 * 只处理确定是「路由缺失」的情形：405、兜底路由的「资源不存在: api/…」、FastAPI 默认的 Not Found。
 * 业务 404（会话/素材/任务不存在）带具体文案，原样保留。
 */
export function humanizeApiError(err: ApiError): ApiError {
  const raw = err.message || '';
  const routeMissing =
    err.status === 405 ||
    /Method Not Allowed/i.test(raw) ||
    (err.status === 404 && (/资源不存在:\s*\/?api\//.test(raw) || /^Not Found$/i.test(raw.trim())));
  if (!routeMissing) return err;
  const detail = [`HTTP ${err.status}`, err.code, raw, err.detail].filter(Boolean).join(' · ');
  return new ApiError(MISSING_FEATURE_MESSAGE, err.status, 'E_FEATURE_MISSING', detail);
}

/**
 * 「接口不存在」判定：老后端缺路由（404 / 405 / 兜底路由文案）。
 * 这类错误可以安全降级到备用接口，不该被当成真故障弹给用户。
 */
export function isMissingRouteError(err: unknown): boolean {
  if (!(err instanceof ApiError)) return false;
  if (err.code === 'E_FEATURE_MISSING') return true;
  if (err.status === 405) return true;
  if (err.status === 404 && (/资源不存在|Not Found|Method Not Allowed/i.test(err.message || '') || err.code === 'HTTP_ERROR')) {
    return true;
  }
  return false;
}

/**
 * 冷启动竞态：窗口会先于原引擎就绪加载（实测窗口 08:02:17 加载、引擎 08:02:21 就绪）。
 * 引擎未就绪时后端返回 503 / E_LEGACY_API，此时请求根本没到达引擎，
 * 因此对任何方法重试都是安全的。有界退避重试，避免用户看到
 * 「模块清单加载失败」这种假死错误而以为程序坏了。
 */
const ENGINE_WARMUP_TIMEOUT_MS = 90_000;
const ENGINE_WARMUP_INTERVAL_MS = 800;
// 冷启动 20 秒里固定 800ms 重试会打出上百个 503（实测 118 个），既刷控制台也抢 IO。
// 退避到 5 秒后，同样窗口内每端点只剩个位数请求，就绪探测仍然及时。
const ENGINE_WARMUP_MAX_INTERVAL_MS = 5_000;

/**
 * 冷启动「探路闸门」：原引擎就绪状态是全局的，没必要让每个只读请求各自退避。
 * 第一个撞到 503 的请求当探针继续重试；其余请求等它的结果，再各试一次。
 * 探针自己失败（超时、被取消、非冷启动错误）时闸门照常打开，等待者接手接力。
 */
interface WarmupGate {
  done: Promise<boolean>;
  settle: (ready: boolean) => void;
}

/** 可中断的睡眠：用户取消或超时不该被最长 5 秒的退避拖住。 */
function sleepUntil(ms: number, signal?: AbortSignal | null): Promise<void> {
  if (signal?.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finish = () => {
      if (timer !== undefined) clearTimeout(timer);
      signal?.removeEventListener('abort', finish);
      resolve();
    };
    timer = setTimeout(finish, ms);
    signal?.addEventListener('abort', finish, { once: true });
  });
}

/** 等探针结果，同时受调用方取消与自身总时限约束，避免无限挂起。 */
function waitForWarmupGate(
  gate: WarmupGate,
  deadline: number,
  signal?: AbortSignal | null,
): Promise<boolean> {
  if (signal?.aborted) return Promise.resolve(false);
  return new Promise((resolve) => {
    let settled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finish = (ready: boolean) => {
      if (settled) return;
      settled = true;
      if (timer !== undefined) clearTimeout(timer);
      signal?.removeEventListener('abort', onAbort);
      resolve(ready);
    };
    const onAbort = () => finish(false);
    timer = setTimeout(() => finish(false), Math.max(0, deadline - Date.now()));
    signal?.addEventListener('abort', onAbort, { once: true });
    void gate.done.then(finish);
  });
}

/** 扫描结果里的单个素材（后端固定字段，前端不得自行编造 duration）。 */
export interface MaterialScanFile {
  asset_id: string;
  name: string;
  path: string;
  duration?: number;
  width?: number;
  height?: number;
  fps?: number;
  has_audio?: boolean;
}

/** `POST /api/v1/assets/scan` 的响应契约（与 backend/jiuri/assets.py 一致）。 */
export interface MaterialScanResponse {
  state: 'idle' | 'ready' | 'empty' | 'partial' | 'error';
  root: string;
  normalized_root?: string;
  scanned: number;
  valid: number;
  failed: number;
  total_duration: number;
  files: MaterialScanFile[];
  assets?: MaterialScanFile[];
  errors: { path: string; code: string; message: string }[];
  truncated: boolean;
  depth?: number;
  limit?: number;
  code?: string;
  message?: string;
  analysis?: { metadata_only: boolean; visual_semantics: boolean; note: string };
}

export class ApiClient {
  private static instance: ApiClient;
  // 默认生产模式不开启 mock，直接连接真实后端
  private mockEnabled = false;
  private mockTaskCategories: TaskCategory[] = [];
  private mockTaskCategoryAssignments = new Map<string, string>();
  private mockTaskCategorySeq = 0;
  private mockDeletedTaskIds = new Set<string>();
  /** 冷启动时唯一在探路的请求；其余只读请求等它出结果。 */
  private warmupGate: WarmupGate | null = null;

  public static getInstance(): ApiClient {
    if (!ApiClient.instance) {
      ApiClient.instance = new ApiClient();
    }
    return ApiClient.instance;
  }

  /** 重置单例（主要用于测试） */
  public static resetInstance(): void {
    ApiClient.instance = new ApiClient();
  }

  public getBootstrap(): AppBootstrap {
    const injected = window.__JIURI_BOOTSTRAP__;
    if (injected) {
      return injected;
    }
    const origin = typeof window !== 'undefined' && window.location?.origin ? window.location.origin : 'http://127.0.0.1:8760';
    return {
      apiBaseUrl: import.meta.env.VITE_JIURI_API_BASE_URL || origin,
      sessionToken: import.meta.env.VITE_JIURI_TOKEN || '',
      // 版本只有一个真相源（后端 bootstrap / health）；这里没有就留空，
      // 由展示层显示「未知」，绝不回落成写死的版本号。
      appVersion: '',
      desktop: false,
      frontendMode: 'dev',
    };
  }

  public setMockEnabled(enabled: boolean) {
    // 生产构建环境下，严格禁止开启 Mock 模式
    if (import.meta.env.PROD && enabled) {
      console.warn('[ApiClient] 生产模式下严禁开启 Mock 契约模式，操作已被安全拦截');
      this.mockEnabled = false;
      return;
    }
    this.mockEnabled = enabled;
    console.info(`[ApiClient] 切换 Mock 模式: ${enabled}`);
  }

  public isMockEnabled(): boolean {
    // 生产模式无论如何均返回 false
    if (import.meta.env.PROD) {
      return false;
    }
    return this.mockEnabled;
  }

  private getHeaders(): HeadersInit {
    const bootstrap = this.getBootstrap();
    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    };
    if (bootstrap.sessionToken) {
      headers.Authorization = `Bearer ${bootstrap.sessionToken}`;
    }
    return headers;
  }

  private getUrl(path: string): string {
    const base = this.getBootstrap().apiBaseUrl.replace(/\/+$/, '');
    const cleanPath = path.startsWith('/') ? path : `/${path}`;
    if (!base) {
      return cleanPath;
    }
    return `${base}${cleanPath}`;
  }

  private async request<T>(endpoint: string, options: RequestInit = {}, timeoutMs?: number): Promise<T> {
    const deadline = Date.now() + ENGINE_WARMUP_TIMEOUT_MS;
    let delay = ENGINE_WARMUP_INTERVAL_MS;
    let gate: WarmupGate | null = null;
    try {
      for (;;) {
        try {
          const result = await this.requestOnce<T>(endpoint, options, timeoutMs);
          if (gate) {
            // 探路成功：等着的请求立刻各试一次，不必再各自退避一轮。
            const opened = gate;
            gate = null;
            this.openWarmupGate(opened, true);
          }
          return result;
        } catch (err) {
          const warmingUp =
            ['GET', 'HEAD'].includes((options.method || 'GET').toUpperCase()) &&
            err instanceof ApiError &&
            err.status === 503 &&
            (err.code === 'E_LEGACY_API' || /未就绪|连接失败/.test(err.message));
          if (!warmingUp || options.signal?.aborted || Date.now() >= deadline) throw err;

          if (!gate) {
            const active = this.warmupGate;
            if (active) {
              const ready = await waitForWarmupGate(active, deadline, options.signal);
              if (options.signal?.aborted) throw err;
              if (ready) continue;
            }
            gate = this.beginWarmupGate();
          }

          await sleepUntil(delay, options.signal);
          if (options.signal?.aborted) throw err;
          delay = Math.min(delay * 2, ENGINE_WARMUP_MAX_INTERVAL_MS);
        }
      }
    } finally {
      // 探针没能把引擎等起来：闸门打开但判为未就绪，等待者接手当下一任探针。
      if (gate) this.openWarmupGate(gate, false);
    }
  }

  private beginWarmupGate(): WarmupGate {
    let settle!: (ready: boolean) => void;
    const done = new Promise<boolean>((resolve) => { settle = resolve; });
    const gate: WarmupGate = { done, settle };
    this.warmupGate = gate;
    return gate;
  }

  private openWarmupGate(gate: WarmupGate, ready: boolean) {
    if (this.warmupGate === gate) this.warmupGate = null;
    gate.settle(ready);
  }

  private async requestOnce<T>(endpoint: string, options: RequestInit = {}, timeoutMs?: number): Promise<T> {
    const url = this.getUrl(`/api/v1${endpoint}`);
    const headers = {
      ...this.getHeaders(),
      ...(options.headers || {}),
    };

    const controller = new AbortController();
    const abort = () => controller.abort();
    options.signal?.addEventListener('abort', abort, { once: true });
    if (options.signal?.aborted) controller.abort();
    const timer = setTimeout(abort, timeoutMs ?? (endpoint === '/ai/test' ? 120000 : 30000));
    try {
      const response = await fetch(url, {
        ...options,
        signal: controller.signal,
        headers,
      });

      if (!response.ok) {
        let errCode = 'HTTP_ERROR';
        let errMsg = `请求失败: HTTP ${response.status}`;
        let errDetail: string | undefined;
        try {
          const body = await response.json();
          if (body?.error?.message) errMsg = body.error.message;
          if (body?.error?.code) errCode = body.error.code;
          if (body?.message) errMsg = body.message;
          if (typeof body?.detail === 'string') errMsg = body.detail;
          if (body?.detail && typeof body.detail === 'object') {
            if (typeof body.detail.message === 'string') errMsg = body.detail.message;
            if (typeof body.detail.code === 'string') errCode = body.detail.code;
            if (typeof body.detail.detail === 'string') errDetail = body.detail.detail;
          }
          if (typeof body?.error?.detail === 'string') errDetail = body.error.detail;
          if (typeof body?.error === 'string') errMsg = body.error;
        } catch {
          // 忽略非 JSON 响应
        }
        throw humanizeApiError(new ApiError(errMsg, response.status, errCode, errDetail));
      }

      return (await response.json()) as T;
    } catch (err) {
      if (err instanceof ApiError) {
        throw err;
      }
      throw new ApiError(controller.signal.aborted ? '请求已停止或超时' : (err as Error).message || '网络连接失败', 0, 'NETWORK_ERROR');
    } finally {
      clearTimeout(timer);
      options.signal?.removeEventListener('abort', abort);
    }
  }

  /**
   * 通用适配层请求：`path` 为 `/api/v1` 之后的路径。
   * 供 legacy 能力适配层（模块/任务/存储/AI/Agent/工具/Hypit）复用同一套
   * 鉴权、错误归一与超时逻辑，避免各视图自行 fetch。
   */
  public async requestLegacy<T>(
    path: string,
    options: RequestInit & { timeoutMs?: number } = {}
  ): Promise<T> {
    const { timeoutMs, ...rest } = options;
    return this.request<T>(path, rest, timeoutMs);
  }

  /**
   * 目录扫描：一次请求读回真实素材清单（后端只读枚举 + 元数据探测）。
   * 后端强制限根/限深/限数量、不跟随符号链接；目录**不能**塞给 importAssets，
   * 那会把一个目录当成单个文件路径导入。
   */
  public async scanAssets(
    root: string,
    options: { maxDepth?: number; maxFiles?: number; signal?: AbortSignal } = {}
  ): Promise<MaterialScanResponse> {
    const { maxDepth, maxFiles, signal } = options;
    return this.request<MaterialScanResponse>('/assets/scan', {
      method: 'POST',
      body: JSON.stringify({
        root,
        max_depth: maxDepth ?? 2,
        max_files: maxFiles ?? 200,
      }),
      signal,
    });
  }

  // 1. 服务与引擎能力检查
  public async getHealth(): Promise<HealthCheckResponse> {
    if (this.mockEnabled) {
      return this.normalizeHealth(mockBackend.getHealth());
    }
    const raw = await this.request<any>('/health');
    return this.normalizeHealth(raw);
  }

  // 2. 导入本地素材路径 (同时兼容后端原始 assets 与 items 字段，并逐项执行标准化转换与安全断言)
  public async importAssets(paths: string[]): Promise<ImportAssetsResponse> {
    if (this.mockEnabled) {
      const mockRes = mockBackend.importAssets(paths);
      return {
        items: mockRes.items.map((item) => this.normalizeAsset(item)),
        errors: mockRes.errors,
      };
    }
    const rawRes = await this.request<any>('/assets/import', {
      method: 'POST',
      body: JSON.stringify({ paths }),
    });

    const rawList: any[] = rawRes.assets || rawRes.items || [];
    const normalizedItems: VideoAsset[] = [];

    for (const rawItem of rawList) {
      try {
        const item = this.normalizeAsset(rawItem);
        // 运行时断言：杜绝空或非法的素材 ID
        if (item.id && item.id.trim().length > 0) {
          normalizedItems.push(item);
        } else {
          console.error('[ApiClient] 素材缺失有效 ID，已被安全过滤:', rawItem);
        }
      } catch (err) {
        console.error('[ApiClient] 素材数据转换异常:', err, rawItem);
      }
    }

    return {
      items: normalizedItems,
      errors: rawRes.errors || [],
    };
  }

  // 3. 获取素材元数据
  public async getAsset(assetId: string): Promise<VideoAsset> {
    if (this.mockEnabled) {
      const a = mockBackend.getAsset(assetId);
      if (!a) throw new ApiError('素材未找到', 404, 'ASSET_NOT_FOUND');
      return this.normalizeAsset(a);
    }
    const raw = await this.request<any>(`/assets/${assetId}`);
    return this.normalizeAsset(raw);
  }

  // 3b. 参考视频自动拆分镜头（只读，后端用画面检测找切点）
  public async detectShots(assetId: string): Promise<DetectShotsResponse> {
    if (this.mockEnabled) {
      const a = mockBackend.getAsset(assetId);
      const duration = Number(a?.duration_seconds || 0);
      const shots: { start: number; end: number }[] = [];
      for (let t = 0; t < duration; t += 3) {
        shots.push({ start: t, end: Math.min(duration, t + 3) });
      }
      return { asset_id: assetId, method: 'interval', note: '', duration, cut_count: 0, shots };
    }
    // 后端场景检测最多 120s，这里多留 15s，不能用默认的 30s
    return this.request<DetectShotsResponse>(`/assets/${encodeURIComponent(assetId)}/shots`, {
      method: 'POST',
      body: '{}',
    }, 135000);
  }

  public async analyzeAssetQuality(assetIds: string[]): Promise<{ analyzer_version: string; items: AssetQuality[] }> {
    return this.request('/assets/quality', {
      method: 'POST',
      body: JSON.stringify({ asset_ids: assetIds.slice(0, 4) }),
    }, 120000);
  }

  /**
   * 集中规范化素材对象（对齐后端 assets.py 真实 DTO 与前端领域模型）
   */
  public normalizeAsset(raw: any): VideoAsset {
    if (!raw || typeof raw !== 'object') {
      throw new Error('无效的素材数据格式');
    }

    // 核心 ID 映射：优先取 asset_id，兜底取 id，严格转为非空字符串
    const id = String(raw.asset_id || raw.id || '').trim();
    if (!id) {
      console.warn('[ApiClient] 收到空 asset_id / id 的素材对象:', raw);
    }

    // 时长映射：对齐 duration (秒) 与 duration_seconds
    const duration = Number(raw.duration ?? raw.duration_seconds ?? 0);
    const validDuration = isNaN(duration) ? 0 : Math.max(0, duration);

    // 缩略图地址转换：优先使用后端生成的签名 URL 并补齐 baseUrl
    const bootstrap = this.getBootstrap();
    const baseUrl = bootstrap.apiBaseUrl.replace(/\/+$/, '');

    let thumbnailUrl = '';
    if (raw.thumbnail_url) {
      thumbnailUrl = raw.thumbnail_url.startsWith('http')
        ? raw.thumbnail_url
        : `${baseUrl}${raw.thumbnail_url.startsWith('/') ? '' : '/'}${raw.thumbnail_url}`;
    } else if (id) {
      thumbnailUrl = `${baseUrl}/api/v1/assets/${encodeURIComponent(id)}/thumbnail`;
    }

    // 媒体流读取通道：优先使用后端支持 Range / Seek 的媒体签名 URL
    let mediaUrl = '';
    if (raw.media_url) {
      mediaUrl = raw.media_url.startsWith('http')
        ? raw.media_url
        : `${baseUrl}${raw.media_url.startsWith('/') ? '' : '/'}${raw.media_url}`;
    } else if (id) {
      mediaUrl = `${baseUrl}/api/v1/assets/${encodeURIComponent(id)}/media`;
    }

    return {
      id,
      asset_id: id,
      path: String(raw.path || ''),
      name: String(raw.name || ''),
      duration: validDuration,
      duration_seconds: validDuration,
      width: Number(raw.width || 0),
      height: Number(raw.height || 0),
      fps: Number(raw.fps || 0),
      size_bytes: Number(raw.size_bytes || 0),
      thumbnail: String(raw.thumbnail || raw.thumb || ''),
      thumbnail_url: thumbnailUrl,
      media_url: mediaUrl,
      has_audio: Boolean(raw.has_audio),
      video_codec: String(raw.video_codec || ''),
      created_at: raw.created_at || new Date().toISOString(),
    };
  }

  private blobCache = new Map<string, string>();

  /**
   * 带 Bearer 鉴权拉取二进制数据并转换为 Object URL (双重兜底方案)
   */
  public async getAuthenticatedBlobUrl(url: string, { strict = false }: { strict?: boolean } = {}): Promise<string> {
    if (!url) return '';
    if (url.startsWith('blob:') || url.startsWith('data:')) return url;
    let requestUrl = url;
    if (strict) {
      const baseUrl = this.getBootstrap().apiBaseUrl;
      let base: URL;
      let target: URL;
      try {
        base = new URL(baseUrl);
        target = new URL(url, base);
      } catch {
        throw new Error('媒体地址无法读取');
      }
      if (target.origin !== base.origin) {
        throw new Error('媒体地址不属于当前服务');
      }
      requestUrl = target.href;
    }
    if (this.blobCache.has(url)) {
      return this.blobCache.get(url)!;
    }

    try {
      const headers = { ...this.getHeaders() };
      const res = await fetch(requestUrl, { headers });
      if (!res.ok) {
        throw new Error(`获取媒体流失败: HTTP ${res.status}`);
      }
      const blob = await res.blob();
      const blobUrl = URL.createObjectURL(blob);
      this.blobCache.set(url, blobUrl);
      return blobUrl;
    } catch (err) {
      if (strict) throw err instanceof Error ? err : new Error('获取媒体流失败');
      console.warn('[ApiClient] 认证 Blob 兜底获取异常，保留原始 URL:', err);
      return url;
    }
  }

  public revokeBlobUrl(url: string): void {
    if (this.blobCache.has(url)) {
      const blobUrl = this.blobCache.get(url)!;
      URL.revokeObjectURL(blobUrl);
      this.blobCache.delete(url);
    }
  }

  public clearAuthenticatedBlobCache(): void {
    for (const blobUrl of this.blobCache.values()) URL.revokeObjectURL(blobUrl);
    this.blobCache.clear();
  }

  /**
   * 集中规范化健康状态响应（对齐后端 api.py 真实健康响应结构）
   */
  public normalizeHealth(raw: any): HealthCheckResponse {
    if (!raw || typeof raw !== 'object') {
      return {
        status: 'degraded',
        // 没有健康响应时不编造版本号，交给展示层显示「未知」
        app_version: '',
        api_version: 'v1',
        desktop: false,
        ffmpeg_available: false,
        ffprobe_available: false,
        capabilities: {
          mix: { available: false, reason: '未获取到后端健康响应' },
          replicate: { available: false, reason: '未获取到后端健康响应' },
          agent_plan: { available: false, reason: '未获取到后端健康响应' },
        },
      };
    }

    // 优先读取后端的 engine 节点
    const engine = raw.engine || {};
    const ffmpegOk = Boolean(engine.ffmpeg_available ?? raw.ffmpeg_available ?? raw.ffmpeg);
    const ffprobeOk = Boolean(engine.ffprobe_available ?? raw.ffprobe_available ?? raw.ffprobe);
    const statusOk = raw.status === 'ok';

    const capabilities = raw.capabilities || {};
    const mixAvailable = Boolean(capabilities.mix?.available ?? (statusOk && ffmpegOk));
    const replicateAvailable = Boolean(capabilities.replicate?.available ?? (statusOk && ffmpegOk));
    const agentAvailable = Boolean(capabilities.agent_plan?.available ?? (statusOk && ffmpegOk));

    return {
      status: raw.status || (ffmpegOk ? 'ok' : 'degraded'),
      // 版本只有一个真相源：后端响应里有什么就显示什么，取不到留空。
      app_version: String(raw.app?.version || raw.app_version || raw.version || ''),
      api_version: String(raw.app?.api_version || raw.api_version || 'v1'),
      desktop: Boolean(raw.desktop ?? true),
      ffmpeg_available: ffmpegOk,
      ffprobe_available: ffprobeOk,
      engine: {
        ffmpeg_available: ffmpegOk,
        ffprobe_available: ffprobeOk,
        ffmpeg: engine.ffmpeg || '',
        ffprobe: engine.ffprobe || '',
        ffmpeg_version: engine.ffmpeg_version || '',
        ffprobe_version: engine.ffprobe_version || '',
      },
      capabilities: {
        mix: {
          available: mixAvailable,
          reason: capabilities.mix?.reason || (mixAvailable ? null : '缺少 ffmpeg/ffprobe 依赖'),
        },
        replicate: {
          available: replicateAvailable,
          reason: capabilities.replicate?.reason || (replicateAvailable ? null : '缺少 ffmpeg/ffprobe 依赖'),
        },
        agent_plan: {
          available: agentAvailable,
          reason: capabilities.agent_plan?.reason || null,
          ...(capabilities.agent_plan || {}),
        },
      },
    };
  }

  // 4. 创建任务
  /**
   * 创建任务。
   *
   * `type='hypit_replicate'`（契约 §2.1）走**同一个端点**，载荷是
   * `HypitReplicateTaskPayload`：`inputs.hypit` 取代 `shot_mapping`。
   * 它结构上是 `CreateTaskPayload` 的同构变体（`shot_mapping` 已改为可选、
   * `type` 联合已含 `hypit_replicate`），所以这里不需要重载或额外封装。
   */
  public async createTask(payload: CreateTaskPayload): Promise<CreateTaskResponse> {
    if (this.mockEnabled) {
      return mockBackend.createTask(payload);
    }
    return await this.request<CreateTaskResponse>('/tasks', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  }

  public async retryTask(taskId: string, clientRequestId: string): Promise<CreateTaskResponse> {
    return await this.request<CreateTaskResponse>(`/tasks/${encodeURIComponent(taskId)}/retry`, {
      method: 'POST',
      body: JSON.stringify({ client_request_id: clientRequestId }),
    });
  }

  // 5. 查询任务列表
  public async getTasks(params?: TaskListQuery): Promise<TaskListResponse> {
    if (this.mockEnabled) {
      if (!params) {
        return {
          tasks: mockBackend.getTasks().filter((task) => !this.mockDeletedTaskIds.has(task.task_id)),
        };
      }
      let tasks = mockBackend.getTasks()
        .filter((task) => !this.mockDeletedTaskIds.has(task.task_id))
        .map((task) => this.withMockTaskMeta(task));
      if (params?.state) tasks = tasks.filter((task) => task.state === params.state);
      if (params?.session_id) {
        const sessionId = params.session_id === '__unassigned__' ? '' : params.session_id;
        tasks = tasks.filter((task) => (task.session_id || '') === sessionId);
      }
      if (params?.category_id) {
        const categoryId = params.category_id === '__uncategorized__' ? '' : params.category_id;
        tasks = tasks.filter((task) => (task.category_id || '') === categoryId);
      }
      if (params?.query) {
        const needle = params.query.trim().toLowerCase();
        tasks = tasks.filter((task) =>
          [task.task_id, task.project_title, task.category_name, task.stage]
            .filter(Boolean)
            .some((value) => String(value).toLowerCase().includes(needle)));
      }
      const offset = params?.offset ?? 0;
      const limit = params?.limit ?? 50;
      const page = tasks.slice(offset, offset + limit);
      return {
        tasks: page,
        count: page.length,
        total: tasks.length,
        has_more: offset + page.length < tasks.length,
      };
    }

    const query = new URLSearchParams();
    if (params) {
      query.set('limit', String(params.limit ?? 50));
      query.set('offset', String(params.offset ?? 0));
      if (params.query?.trim()) query.set('query', params.query.trim());
      if (params.state) query.set('state', params.state);
      if (params.session_id) query.set('session_id', params.session_id);
      if (params.category_id) query.set('category_id', params.category_id);
    }
    const suffix = query.toString();
    const raw = await this.request<any>(`/tasks${suffix ? `?${suffix}` : ''}`);
    const tasks: TaskSnapshot[] = Array.isArray(raw) ? raw : raw?.tasks || [];
    if (!params) return { tasks };
    const total = Number.isFinite(raw?.total) ? Number(raw.total) : tasks.length;
    return {
      tasks,
      count: Number.isFinite(raw?.count) ? Number(raw.count) : tasks.length,
      total,
      has_more: typeof raw?.has_more === 'boolean'
        ? raw.has_more
        : (params?.offset ?? 0) + tasks.length < total,
    };
  }

  public async getTaskCategories(): Promise<TaskCategoryListResponse> {
    if (this.mockEnabled) {
      const tasks = mockBackend.getTasks();
      const projects: TaskProject[] = [];
      const seen = new Set<string>();
      for (const task of tasks) {
        const sessionId = task.session_id || '';
        if (!sessionId || seen.has(sessionId)) continue;
        seen.add(sessionId);
        projects.push({
          session_id: sessionId,
          title: task.project_title || '未命名项目',
          archived: false,
        });
      }
      return {
        categories: this.mockTaskCategories.map((category) => ({
          ...category,
          task_count: [...this.mockTaskCategoryAssignments.values()]
            .filter((categoryId) => categoryId === category.category_id).length,
        })),
        projects,
        total: tasks.length,
      };
    }
    const raw = await this.request<any>('/task-categories');
    return {
      categories: Array.isArray(raw?.categories) ? raw.categories : [],
      projects: Array.isArray(raw?.projects) ? raw.projects : [],
      total: Number(raw?.total) || 0,
    };
  }

  public async createTaskCategory(name: string, clientRequestId: string): Promise<TaskCategory> {
    if (this.mockEnabled) {
      const category: TaskCategory = {
        category_id: `cat_mock_${++this.mockTaskCategorySeq}`,
        name: name.trim(),
        revision: 1,
        task_count: 0,
      };
      this.mockTaskCategories.push(category);
      return { ...category };
    }
    return await this.request<TaskCategory>('/task-categories', {
      method: 'POST',
      body: JSON.stringify({ name, client_request_id: clientRequestId }),
    });
  }

  public async renameTaskCategory(categoryId: string, name: string, revision: number): Promise<TaskCategory> {
    if (this.mockEnabled) {
      const category = this.mockTaskCategories.find((item) => item.category_id === categoryId);
      if (!category) throw new ApiError('分类不存在', 404, 'CATEGORY_NOT_FOUND');
      if (category.revision !== revision) throw new ApiError('分类已被其他操作修改，请刷新后重试', 409, 'CATEGORY_REVISION_CONFLICT');
      category.name = name.trim();
      category.revision += 1;
      return { ...category };
    }
    return await this.request<TaskCategory>(`/task-categories/${encodeURIComponent(categoryId)}`, {
      method: 'PUT',
      body: JSON.stringify({ name, revision }),
    });
  }

  public async deleteTaskCategory(categoryId: string, revision: number): Promise<TaskCategoryDeleteResponse> {
    if (this.mockEnabled) {
      this.mockTaskCategories = this.mockTaskCategories.filter((item) => item.category_id !== categoryId);
      for (const [taskId, assigned] of this.mockTaskCategoryAssignments) {
        if (assigned === categoryId) this.mockTaskCategoryAssignments.delete(taskId);
      }
      return { deleted: true, category_id: categoryId };
    }
    return await this.request<TaskCategoryDeleteResponse>(
      `/task-categories/${encodeURIComponent(categoryId)}?revision=${encodeURIComponent(String(revision))}`,
      { method: 'DELETE' },
    );
  }

  public async assignTaskCategory(taskIds: string[], categoryId: string): Promise<TaskCategoryAssignResponse> {
    if (this.mockEnabled) {
      for (const taskId of taskIds) {
        if (categoryId) this.mockTaskCategoryAssignments.set(taskId, categoryId);
        else this.mockTaskCategoryAssignments.delete(taskId);
      }
      return { updated: taskIds, category_id: categoryId };
    }
    return await this.request<TaskCategoryAssignResponse>('/tasks/category', {
      method: 'PUT',
      body: JSON.stringify({ task_ids: taskIds, category_id: categoryId }),
    });
  }

  public async deleteTasks(taskIds: string[], removeOutputs = false): Promise<TaskDeleteResponse> {
    if (this.mockEnabled) {
      const deleted: string[] = [];
      const failed: Array<{ task_id: string; message: string }> = [];
      const results: TaskDeletionResult[] = [];
      for (const taskId of taskIds) {
        try {
          const result = await this.deleteTask(taskId, removeOutputs);
          if (result.deleted) deleted.push(taskId);
          else failed.push({ task_id: taskId, message: '任务未被移除' });
          results.push(result);
        } catch (err) {
          failed.push({ task_id: taskId, message: (err as Error).message });
        }
      }
      return { deleted, failed, results };
    }
    const raw = await this.request<any>('/tasks/delete', {
      method: 'POST',
      body: JSON.stringify({ task_ids: taskIds, remove_outputs: removeOutputs }),
    }, 60000);
    return {
      deleted: Array.isArray(raw?.deleted) ? raw.deleted : [],
      failed: Array.isArray(raw?.failed) ? raw.failed : [],
      results: Array.isArray(raw?.results) ? raw.results : [],
    };
  }

  public async deleteTask(taskId: string, removeOutputs = false): Promise<TaskDeletionResult> {
    if (this.mockEnabled) {
      const task = mockBackend.getTaskSnapshot(taskId);
      if (!task) throw new ApiError('任务不存在', 404, 'TASK_NOT_FOUND');
      if (this.mockDeletedTaskIds.has(taskId)) throw new ApiError('任务不存在', 404, 'TASK_NOT_FOUND');
      if (['queued', 'running', 'cancelling'].includes(task.state)) {
        throw new ApiError('运行中的任务不能移除', 409, 'TASK_ACTIVE');
      }
      this.mockDeletedTaskIds.add(taskId);
      this.mockTaskCategoryAssignments.delete(taskId);
      return {
        task_id: taskId,
        deleted: true,
        removed_files: removeOutputs ? [...(task.result?.output_files || [])] : [],
        retained_files: removeOutputs
          ? []
          : (task.result?.output_files || []).map((path) => ({ path, reason: '已保留成片' })),
        cleanup_errors: [],
      };
    }
    const query = `?remove_outputs=${removeOutputs ? 'true' : 'false'}`;
    const raw = await this.request<any>(
      `/tasks/${encodeURIComponent(taskId)}${query}`, { method: 'DELETE' }, 60000);
    return {
      task_id: raw?.task_id || taskId,
      deleted: raw?.deleted === true,
      removed_files: Array.isArray(raw?.removed_files) ? raw.removed_files : [],
      retained_files: Array.isArray(raw?.retained_files) ? raw.retained_files : [],
      cleanup_errors: Array.isArray(raw?.cleanup_errors) ? raw.cleanup_errors : [],
    };
  }

  private withMockTaskMeta(task: TaskSnapshot): TaskSnapshot {
    const categoryId = this.mockTaskCategoryAssignments.get(task.task_id) || '';
    const category = this.mockTaskCategories.find((item) => item.category_id === categoryId);
    const sessionId = task.session_id || '';
    return {
      ...task,
      session_id: sessionId,
      project_title: task.project_title || (sessionId ? '未命名项目' : ''),
      projects: task.projects || [],
      category_id: categoryId,
      category_name: category?.name || '',
      history_hidden: false,
    };
  }

  // 6. 获取任务快照
  public async getTaskSnapshot(taskId: string): Promise<TaskSnapshot> {
    if (this.mockEnabled) {
      if (this.mockDeletedTaskIds.has(taskId)) throw new ApiError('任务不存在', 404, 'TASK_NOT_FOUND');
      const snap = mockBackend.getTaskSnapshot(taskId);
      if (!snap) throw new ApiError('任务不存在', 404, 'TASK_NOT_FOUND');
      return snap;
    }
    return await this.request<TaskSnapshot>(`/tasks/${taskId}`);
  }

  /**
   * 成片预览地址：<video> 不能读 file://（页面是 http://127.0.0.1），
   * 必须走后端签名流 `/tasks/{id}/outputs/{i}/media`。快照里没有时返回空串。
   */
  public async getOutputMediaUrl(taskId: string, index: number): Promise<string> {
    if (this.mockEnabled) return '';
    const snap = await this.getTaskSnapshot(taskId);
    const rel = (snap.result as { output_media_urls?: string[] } | undefined)?.output_media_urls?.[index];
    if (!rel) return '';
    if (/^https?:/i.test(rel)) return rel;
    const base = this.getBootstrap().apiBaseUrl.replace(/\/+$/, '');
    return `${base}${rel.startsWith('/') ? '' : '/'}${rel}`;
  }

  // 7. 取消任务
  public async cancelTask(taskId: string): Promise<{ task_id: string; state: string }> {
    if (this.mockEnabled) {
      const ok = mockBackend.cancelTask(taskId);
      if (!ok) throw new ApiError('任务无法取消或已处于终态', 400, 'CANNOT_CANCEL');
      return { task_id: taskId, state: 'cancelling' };
    }
    return await this.request<{ task_id: string; state: string }>(`/tasks/${taskId}/cancel`, {
      method: 'POST',
    });
  }

  // 8. 获取系统与模型配置 (GET /api/v1/settings)
  public async getSettings(): Promise<AppSettings> {
    if (this.mockEnabled) {
      return {
        schema_version: 1,
        output_dir: 'D:\\九日AI剪辑输出',
        ffmpeg_dir: '',
        theme: 'light',
        llm: {
          base_url: 'https://api.deepseek.com/v1',
          model: 'deepseek-chat',
          api_key_set: true,
          api_key_masked: 'sk-...abcd',
          timeout_seconds: 60,
        },
      };
    }
    return await this.request<AppSettings>('/settings');
  }

  // 9. 更新系统与模型配置 (PUT /api/v1/settings)
  public async updateSettings(payload: Partial<AppSettings>): Promise<AppSettings> {
    if (this.mockEnabled) {
      return {
        schema_version: 1,
        output_dir: payload.output_dir || 'D:\\九日AI剪辑输出',
        ffmpeg_dir: payload.ffmpeg_dir || '',
        theme: 'light',
        llm: {
          base_url: payload.llm?.base_url || 'https://api.deepseek.com/v1',
          model: payload.llm?.model || 'deepseek-chat',
          api_key_set: Boolean(payload.llm?.api_key || payload.llm?.api_key_set),
          api_key_masked: payload.llm?.api_key ? 'sk-...saved' : 'sk-...abcd',
          timeout_seconds: payload.llm?.timeout_seconds || 60,
        },
      };
    }
    return await this.request<AppSettings>('/settings', {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
  }

  // 9.1 模型配置中心：服务商（显式协议）+ 用途分配
  public async getModelHub(): Promise<ModelHub> {
    return await this.request<ModelHub>('/settings/models');
  }

  public async resolveModelConnection(payload: { base_url: string; category: string; model_id?: string }): Promise<{
    status: 'resolved' | 'needs_configuration'; base_url: string; protocol?: string;
    list_protocol?: string; list_models?: boolean; reason: string; evidence: unknown;
  }> {
    return await this.request('/settings/models/resolve', { method: 'POST', body: JSON.stringify(payload) });
  }

  public async saveModelHub(payload: {
    providers: HubProvider[];
    assignments: ModelHub['assignments'];
  }): Promise<ModelHub> {
    return await this.request<ModelHub>('/settings/models', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }, 120000);
  }

  /** 拉某个服务商的模型列表：未保存的表单优先；留空用已存密钥，明确清除则不回退。 */
  public async fetchHubModels(payload: {
    provider_id: string;
    base_url: string;
    protocol: string;
    list_models?: boolean;
    api_key?: string;
    clear_api_key?: boolean;
  }): Promise<HubFetchResult> {
    return await this.request<HubFetchResult>('/settings/models/fetch', {
      method: 'POST',
      body: JSON.stringify(payload),
    }, 30000);
  }

  // 10.1 视频（视觉）大模型连通测试：真发一次最小多模态请求
  public async testVlmConnection(
    vlmConfig: VLMSettings,
  ): Promise<{ ok: boolean; latency_ms?: number; response_text?: string; error_message?: string; model?: string }> {
    try {
      const res = await this.request<any>('/settings/test-vlm', {
        method: 'POST',
        body: JSON.stringify(vlmConfig),
      });
      return {
        ok: res.ok === true,
        latency_ms: res.latency_ms,
        response_text: res.response_text || '',
        error_message: res.error_message || '',
        model: res.model || vlmConfig.model,
      };
    } catch (err: any) {
      return { ok: false, error_message: err?.message || '请求失败，请检查接入地址与网络' };
    }
  }

  // 10.2 配音连通检查：解析原引擎配音档案，不真发计费请求
  public async testTtsConnection(
    ttsConfig?: Partial<TTSSettings>,
  ): Promise<TTSProbeResult> {
    try {
      return await this.request<TTSProbeResult>('/settings/test-tts', {
        method: 'POST',
        body: JSON.stringify(ttsConfig || {}),
      });
    } catch (err: any) {
      return { ok: false, error_message: err?.message || '请求失败' };
    }
  }

  // 10.3 视频生成档案解析检查：只验档案，不真发单（出片按秒计费）
  public async testVideoConnection(
    role: 't2v' | 'i2v' | 'r2v' = 't2v',
  ): Promise<VideoProbeResult> {
    try {
      return await this.request<VideoProbeResult>('/settings/test-video', {
        method: 'POST',
        body: JSON.stringify({ role }),
      });
    } catch (err: any) {
      return { ok: false, error_message: err?.message || '请求失败' };
    }
  }

  // 10. AI 连接真实测试
  public async testAIConnection(llmConfig: LLMSettings): Promise<AIConnectionTestResult> {
    const startTime = Date.now();
    try {
      // 优先请求后端代理测试接口，避免浏览器跨域拦截
      const res = await this.request<any>('/ai/test', {
        method: 'POST',
        body: JSON.stringify(llmConfig),
      });

      return {
        ok: res.ok === true,
        latency_ms: res.latency_ms ?? (Date.now() - startTime),
        response_text: res.response_text || res.message || '连接正常',
        status_code: res.status_code || 200,
        model: llmConfig.model,
        error_message: res.error || res.error_message,
      };
    } catch (err: any) {
      return {
        ok: false,
        latency_ms: Date.now() - startTime,
        status_code: err.status || 0,
        error_message: err.message || '网络连接失败，请检查 Base URL 与网络环境',
      };
    }
  }

  public normalizeLegacyStatus(raw: any): LegacyServiceInfo {
    const ready = Boolean(raw?.ready ?? raw?.available ?? (raw?.status === 'running'));
    const url = String(raw?.baseUrl ?? raw?.url ?? (raw?.port ? `http://127.0.0.1:${raw.port}` : ''));
    const workbench = String(raw?.workbenchUrl ?? raw?.workbench_url ?? '');
    return {
      available: ready,
      url,
      // 原工作台自带 fetch 需要兼容层签发的 HttpOnly 会话，裸 origin 会 401。
      workbench_url: ready ? (workbench || url) : '',
      session_auth: Boolean(raw?.sessionAuth ?? raw?.session_auth),
      port: raw?.port || (url ? Number(new URL(url).port) : 0),
      status: ready ? 'running' : (raw?.error ? 'error' : raw?.status || 'starting'),
      version: raw?.sourceVersion ?? raw?.version,
      module_count: raw?.moduleCount ?? raw?.module_count,
      modules: raw?.modules || [],
      error: raw?.error || undefined,
    };
  }

  public async getLegacyStatus(): Promise<LegacyServiceInfo> {
    // 原生字段 ready 为权威值；桥故障仍可通过受认证 HTTP 接口重试。
    if (desktopBridge.isAvailable()) {
      try {
        const raw = await desktopBridge.getLegacyInfo();
        if (raw && typeof raw === 'object') return this.normalizeLegacyStatus(raw);
      } catch { /* HTTP fallback */ }
    }
    return this.normalizeLegacyStatus(await this.request('/legacy/status'));
  }

  public async getAgentStatus(signal?: AbortSignal): Promise<AgentStatus> {
    return this.request('/agent/status', { signal });
  }

  public async getAgentJob(id: string, signal?: AbortSignal): Promise<AgentJob> {
    return this.request(`/agent/jobs/${encodeURIComponent(id)}`, { signal });
  }

  public normalizeAgentPlan(raw: any): AgentPlanData {
    if (!raw?.plan_id || !Array.isArray(raw.scenes)) throw new ApiError('规划方案缺少 plan_id 或 scenes', 502);
    return {
      ...raw,
      rationale: raw.rationale || '',
      total_duration_seconds: Number(raw.total_duration_seconds ?? raw.target_sec ?? 0),
      created_at: raw.created_at ?? raw.created,
      scenes: raw.scenes.map((sc: any, i: number) => ({
        ...sc,
        index: Number(sc.index ?? sc.idx ?? i + 1),
        duration: Number(sc.duration ?? sc.sec ?? 0),
        title: sc.title || sc.shot_class || '',
        voiceover: sc.voiceover || '',
        visual_intent: sc.visual_intent ?? sc.visual ?? '',
        source_asset: sc.source_asset ?? sc.clip,
      })),
    };
  }

  public async getAgentPlan(id: string, signal?: AbortSignal): Promise<AgentPlanData> {
    const res = await this.request<{ plan: unknown }>(`/agent/plans/${encodeURIComponent(id)}`, { signal });
    return this.normalizeAgentPlan(res.plan);
  }

  // 12. 真实 Agent 规划请求 (POST /api/v1/agent/plan 或 /api/agent/plan)
  public async requestAgentPlan(req: AgentPlanRequest, signal?: AbortSignal): Promise<{ job_id?: string; plan?: AgentPlanData }> {
    if (this.mockEnabled) {
      throw new ApiError('生产环境或真实规划模式下请配置真实 AI 模型 API Key', 400, 'AI_KEY_REQUIRED');
    }
    return await this.request<{ job_id?: string; plan?: AgentPlanData }>('/agent/plan', {
      signal,
      method: 'POST',
      body: JSON.stringify(req),
    });
  }

  // 13. 获取 Agent 规划方案列表
  public async getAgentPlans(): Promise<AgentPlanData[]> {
    if (this.mockEnabled) {
      return [];
    }
    const res = await this.request<any>('/agent/plans');
    return res.plans || [];
  }

  // 14. 执行 Agent 方案成片
  public async executeAgentPlan(planId: string, signal?: AbortSignal): Promise<{ job_id: string }> {
    if (this.mockEnabled) {
      throw new ApiError('生产模式需真实执行成片', 400);
    }
    return await this.request<{ job_id: string }>('/agent/execute', {
      signal,
      method: 'POST',
      body: JSON.stringify({ plan_id: planId }),
    });
  }

  // 15. 查询 Hypit 专业工程复刻状态 (GET /api/hypit/status)
  public async getHypitStatus(): Promise<HypitStatusResponse> {
    return this.request<HypitStatusResponse>('/hypit/status');
  }

  // 16. Hypit 草稿校验 (POST /api/hypit/drafts/validate)
  public async validateHypitDraft(payload: HypitDraftValidateRequest): Promise<HypitDraftValidateResponse> {
    if (this.mockEnabled) {
      return {
        ok: true,
        accepted: true,
        compile_verified: true,
        draft_ref: `${payload.task_id || 'task_hypit'}/${payload.draft_id}`,
      };
    }
    return await this.request<HypitDraftValidateResponse>('/hypit/drafts/validate', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  }

  // 17. Hypit 环境自检 (GET /api/v1/hypit/health，P1 新增)
  public async getHypitHealth(): Promise<HypitHealthResponse> {
    return this.request<HypitHealthResponse>('/hypit/health');
  }

  /**
   * 出片前的费用预估（P4，只读）。
   *
   * 价格**只以后端为准**：前端不写死 0、不自己乘算，`billable/total` 原样透出。
   * 这个接口可能还不存在（老后端 404）或超时 —— 调用方必须自己 catch 并照常放行，
   * 费用预估不允许成为新的单点故障。
   */
  public async getHypitCostEstimate(templateId?: HypitTemplateId | string): Promise<HypitCostEstimateResponse> {
    const q = templateId ? `?template_id=${encodeURIComponent(String(templateId))}` : '';
    return this.request<HypitCostEstimateResponse>(`/hypit/cost/estimate${q}`);
  }

  /** 付费生成模型能力状态（P4，只读，响应里不该有路径/密钥） */
  public async getHypitProviders(): Promise<HypitProvidersResponse> {
    return this.request<HypitProvidersResponse>('/hypit/providers');
  }

  /**
   * Hypit 可用性总判定（推荐页顶部黄条用）。
   *
   * 顺序：先问 `/hypit/health`（能区分「缺运行时」「浏览器 ACL 坏」「执行开关关」），
   * 该接口在装到用户机器上的老后端里还不存在（404 / 405），此时**降级**退回
   * `/hypit/status` 的粗结论，并在 `healthAvailable=false` 里标明，页面照常渲染黄条。
   * 两个接口都失败也返回结论对象，绝不抛错、绝不白屏。
   */
  public async resolveHypitAvailability(): Promise<HypitAvailability> {
    const unavailableBase = {
      ok: false,
      enabled: false,
      reason: '',
      code: null as string | null,
      browser: null,
      healthAvailable: false,
    };

    try {
      const health = await this.getHypitHealth();
      const browser = health.browser ?? null;
      const enabled = health.enabled !== false;
      const browserOk = !browser || browser.ok !== false;
      const ok = health.ok !== false && enabled && browserOk;
      const code = String(health.code || browser?.code || '').trim() || null;
      const runtimeDetail = typeof health.runtime?.detail === 'string' ? health.runtime.detail : '';
      const reason = String(health.reason || browser?.detail || runtimeDetail || '').trim();
      return {
        ok,
        enabled,
        code,
        browser,
        healthAvailable: true,
        reason: ok ? '' : reason || '爆款复刻所需的本地环境还没准备好',
      };
    } catch (err) {
      if (!isMissingRouteError(err)) {
        // 真故障（后端离线/超时）也按不可用处理，但原因写清楚是哪一步断了
        console.warn('[ApiClient] /hypit/health 自检失败，退回 /hypit/status', err);
      }
    }

    // 降级：老后端只有 /hypit/status
    try {
      const status = await this.getHypitStatus();
      const enabled = status.enabled !== false && status.ok !== false;
      const reason = String(status.reason || '').trim();
      return {
        ...unavailableBase,
        ok: enabled,
        enabled,
        code: enabled ? null : (reason ? null : 'E_HYPIT_DISABLED'),
        reason: enabled ? '' : reason || '爆款复刻执行开关没打开',
      };
    } catch (err) {
      const msg = (err as Error)?.message || '';
      return {
        ...unavailableBase,
        reason: msg
          ? `查不到爆款复刻环境状态（${msg}）。可以先用快速模式出片`
          : '查不到爆款复刻环境状态。可以先用快速模式出片',
      };
    }
  }
}

export const apiClient = ApiClient.getInstance();
