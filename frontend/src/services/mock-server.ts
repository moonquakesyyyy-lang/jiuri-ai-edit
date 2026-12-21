import type {
  HealthCheckResponse,
  ImportAssetsResponse,
  VideoAsset,
} from '../types/api';
import type {
  CreateTaskPayload,
  CreateTaskResponse,
  TaskEventEnvelope,
  TaskSnapshot,
} from '../types/task';

class MockBackendService {
  private static instance: MockBackendService;
  private tasks: Map<string, TaskSnapshot> = new Map();
  private taskEvents: Map<string, TaskEventEnvelope[]> = new Map();
  private activeTimers: Map<string, number[]> = new Map();
  private assets: Map<string, VideoAsset> = new Map();

  public static getInstance(): MockBackendService {
    if (!MockBackendService.instance) {
      MockBackendService.instance = new MockBackendService();
      MockBackendService.instance.seedInitialAssets();
    }
    return MockBackendService.instance;
  }

  private seedInitialAssets() {
    const defaultAssets: VideoAsset[] = [
      {
        id: 'asset_demo_01',
        asset_id: 'asset_demo_01',
        path: 'D:\\素材\\口播开头_黄金三秒.mp4',
        name: '口播开头_黄金三秒.mp4',
        duration: 4.5,
        duration_seconds: 4.5,
        width: 1080,
        height: 1920,
        fps: 30,
        size_bytes: 8450120,
      },
      {
        id: 'asset_demo_02',
        asset_id: 'asset_demo_02',
        path: 'D:\\素材\\产品核心特写_01.mp4',
        name: '产品核心特写_01.mp4',
        duration: 6.2,
        duration_seconds: 6.2,
        width: 1080,
        height: 1920,
        fps: 30,
        size_bytes: 12450120,
      },
      {
        id: 'asset_demo_03',
        asset_id: 'asset_demo_03',
        path: 'D:\\素材\\效果对比展示_02.mp4',
        name: '效果对比展示_02.mp4',
        duration: 5.8,
        duration_seconds: 5.8,
        width: 1080,
        height: 1920,
        fps: 30,
        size_bytes: 11200120,
      },
      {
        id: 'asset_demo_04',
        asset_id: 'asset_demo_04',
        path: 'D:\\素材\\结尾引导点赞.mp4',
        name: '结尾引导点赞.mp4',
        duration: 3.5,
        duration_seconds: 3.5,
        width: 1080,
        height: 1920,
        fps: 30,
        size_bytes: 6100120,
      },
      {
        id: 'asset_demo_ref',
        asset_id: 'asset_demo_ref',
        path: 'D:\\素材\\爆款对标参考视频.mp4',
        name: '爆款对标参考视频.mp4',
        duration: 15.0,
        duration_seconds: 15.0,
        width: 1080,
        height: 1920,
        fps: 30,
        size_bytes: 25400120,
      },
    ];
    for (const a of defaultAssets) {
      this.assets.set(a.id, a);
    }
  }

  public getHealth(): HealthCheckResponse {
    return {
      status: 'ok',
      // 开发用的假后端：不编造版本号。真实版本只来自 `backend/jiuri/version.py`，
      // 经 bootstrap 注入；这里留空串，界面按「未注入」处理，免得又一个假版本源。
      app_version: '',
      api_version: '1.0.0',
      desktop: true,
      ffmpeg_available: true,
      ffprobe_available: true,
      capabilities: {
        mix: { available: true, reason: null },
        replicate: { available: true, reason: null },
        agent_plan: { available: true, reason: null },
      },
    };
  }

  public importAssets(paths: string[]): ImportAssetsResponse {
    const items: VideoAsset[] = [];
    const errors: { path: string; code: string; message: string }[] = [];

    for (const p of paths) {
      const fileName = p.split(/[\\/]/).pop() || p;
      if (fileName.includes('bad') || fileName.includes('corrupt') || fileName.endsWith('.txt')) {
        errors.push({
          path: p,
          code: 'INVALID_CODEC',
          message: '无法解析视频流或编码格式不兼容 (需 H.264/H.265/ProRes)',
        });
        continue;
      }

      const id = `asset_${Date.now()}_${Math.random().toString(36).substring(2, 6)}`;
      const dur = Math.floor(Math.random() * 8) + 4;
      const asset: VideoAsset = {
        id,
        asset_id: id,
        path: p,
        name: fileName,
        duration: dur,
        duration_seconds: dur,
        width: 1080,
        height: 1920,
        fps: 30,
        size_bytes: Math.floor(Math.random() * 20000000) + 5000000,
      };
      this.assets.set(id, asset);
      items.push(asset);
    }

    return { items, errors };
  }

  public getAsset(id: string): VideoAsset | null {
    return this.assets.get(id) || null;
  }

  public getAllAssets(): VideoAsset[] {
    return Array.from(this.assets.values());
  }

  public createTask(payload: CreateTaskPayload): CreateTaskResponse {
    const taskId = `task_${Date.now().toString().slice(-6)}`;
    const now = new Date().toISOString();

    const snapshot: TaskSnapshot = {
      task_id: taskId,
      client_request_id: payload.client_request_id,
      type: payload.type,
      state: 'queued',
      stage: '排队就绪',
      progress: 0,
      seq: 0,
      output_dir: payload.output_dir,
      result: null,
      error: null,
      created_at: now,
      updated_at: now,
    };

    this.tasks.set(taskId, snapshot);
    this.taskEvents.set(taskId, []);

    // 启动模拟演进
    this.startMockTaskExecution(taskId, payload);

    return {
      task_id: taskId,
      client_request_id: payload.client_request_id,
      state: 'queued',
      created_at: now,
    };
  }

  public getTaskSnapshot(taskId: string): TaskSnapshot | null {
    return this.tasks.get(taskId) || null;
  }

  public getTasks(): TaskSnapshot[] {
    return Array.from(this.tasks.values()).reverse();
  }

  public cancelTask(taskId: string): boolean {
    const task = this.tasks.get(taskId);
    if (!task) return false;

    if (['succeeded', 'failed', 'cancelled'].includes(task.state)) {
      return false;
    }

    task.state = 'cancelling';
    task.updated_at = new Date().toISOString();

    // 清除运行计时器
    const timers = this.activeTimers.get(taskId) || [];
    timers.forEach((t) => clearTimeout(t));
    this.activeTimers.delete(taskId);

    // 延迟 500ms 后变为 cancelled
    setTimeout(() => {
      task.state = 'cancelled';
      task.stage = '已取消';
      task.updated_at = new Date().toISOString();
      const seq = task.seq + 1;
      task.seq = seq;
      const cancelEvent: TaskEventEnvelope = {
        task_id: taskId,
        seq,
        timestamp: new Date().toISOString(),
        event_type: 'status',
        state: 'cancelled',
        stage: '已取消',
        progress: task.progress,
        message: '用户已终止任务渲染',
        result: null,
        error: null,
      };
      this.pushEvent(taskId, cancelEvent);
    }, 500);

    return true;
  }

  private pushEvent(taskId: string, event: TaskEventEnvelope) {
    const list = this.taskEvents.get(taskId) || [];
    list.push(event);
    this.taskEvents.set(taskId, list);

    const snapshot = this.tasks.get(taskId);
    if (snapshot) {
      snapshot.seq = event.seq;
      snapshot.state = event.state;
      snapshot.stage = event.stage;
      snapshot.progress = event.progress;
      snapshot.result = event.result;
      snapshot.error = event.error;
      snapshot.updated_at = event.timestamp;
    }
  }

  public getEvents(taskId: string, afterSeq = -1): TaskEventEnvelope[] {
    const list = this.taskEvents.get(taskId) || [];
    return list.filter((e) => e.seq > afterSeq);
  }

  private startMockTaskExecution(taskId: string, payload: CreateTaskPayload) {
    const stages = [
      { delay: 400, state: 'running', stage: '预检与素材探查', progress: 10, msg: '正在校验素材编解码器与视频流...' },
      { delay: 1000, state: 'running', stage: '分镜头切片分析', progress: 28, msg: '正在执行镜头边界检测与特征提取...' },
      { delay: 1800, state: 'running', stage: '智能混剪策略合成', progress: 52, msg: '正在应用黄金三秒与节奏卡点算法...' },
      { delay: 2600, state: 'running', stage: '硬件加速并行渲染', progress: 75, msg: 'FFmpeg 正在渲染第 1 个成品视频...' },
      { delay: 3400, state: 'running', stage: '成片合规与音画校验', progress: 95, msg: '正在复核最终出片尺寸与音频响度...' },
      {
        delay: 4200,
        state: 'succeeded',
        stage: '出片完成',
        progress: 100,
        msg: '批量剪辑渲染全部成功完成！',
        result: {
          output_files: [
            `${payload.output_dir}\\九日AI剪辑_成品_01.mp4`,
            ...(payload.options.output_count > 1 ? [`${payload.output_dir}\\九日AI剪辑_成品_02.mp4`] : []),
          ],
          duration_seconds: payload.options.target_duration_seconds,
          total_frames: payload.options.target_duration_seconds * payload.options.fps,
        },
      },
    ];

    const timers: number[] = [];
    stages.forEach((st, index) => {
      const t = window.setTimeout(() => {
        const task = this.tasks.get(taskId);
        if (!task || task.state === 'cancelled' || task.state === 'cancelling') return;

        const seq = index + 1;
        const envelope: TaskEventEnvelope = {
          task_id: taskId,
          seq,
          timestamp: new Date().toISOString(),
          event_type: st.state === 'succeeded' ? 'result' : 'progress',
          state: st.state as any,
          stage: st.stage,
          progress: st.progress,
          message: st.msg,
          result: st.result || null,
          error: null,
        };
        this.pushEvent(taskId, envelope);
      }, st.delay);
      timers.push(t);
    });

    this.activeTimers.set(taskId, timers);
  }
}

export const mockBackend = MockBackendService.getInstance();
