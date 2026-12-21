/**
 * 后台轮询的统一节流：页面看不见就不打。
 *
 * 由来（流畅性排查）：App 用 <KeepAlive> 缓存页面，切走的页面不会卸载，
 * 它在 onMounted 里起的 setInterval 也就一直跑——Agent 工作台切走后仍每 5 秒打
 * /agent/tasks + /agent/runtime/status，最小化窗口时也照打。请求本身不重，但每一轮
 * 都会触发响应式更新与重渲染，后台页一多，前台点按就开始发涩。
 *
 * 规则：
 *  - 只有「组件处于激活状态 且 窗口可见」时才 tick；
 *  - 从不可见/未激活恢复时立即补一次，界面不会停在旧数据上；
 *  - 上一轮还没回来就跳过这一轮，慢接口不会把请求叠起来。
 */
import { onActivated, onBeforeUnmount, onDeactivated, onMounted } from 'vue';

export interface VisiblePollOptions {
  /** 首次挂载时是否立刻跑一次（默认 false：调用方通常已经自己 load 过）。 */
  immediate?: boolean;
}

export function useVisiblePoll(tick: () => unknown | Promise<unknown>, intervalMs: number,
  options: VisiblePollOptions = {}) {
  let timer: ReturnType<typeof setInterval> | null = null;
  let active = false;
  let running = false;
  let missed = false;

  const visible = () => typeof document === 'undefined' || document.visibilityState !== 'hidden';

  async function run() {
    if (!active || !visible()) {
      missed = true;
      return;
    }
    if (running) return;
    running = true;
    missed = false;
    try {
      await tick();
    } catch {
      /* tick 自己负责报错；这里只保证节拍不断 */
    } finally {
      running = false;
    }
  }

  function start() {
    if (timer) return;
    timer = setInterval(() => void run(), intervalMs);
  }

  function stop() {
    if (timer) clearInterval(timer);
    timer = null;
  }

  function resume() {
    active = true;
    start();
    if (missed) void run();
  }

  function pause() {
    active = false;
    stop();
    missed = true;
  }

  const onVisibility = () => {
    if (visible() && active && missed) void run();
  };

  onMounted(() => {
    active = true;
    missed = false;
    start();
    if (options.immediate) void run();
    document.addEventListener('visibilitychange', onVisibility);
  });
  // KeepAlive：首次挂载时 onActivated 也会触发，resume 里 missed=false 不会重复补跑
  onActivated(resume);
  onDeactivated(pause);
  onBeforeUnmount(() => {
    active = false;
    stop();
    document.removeEventListener('visibilitychange', onVisibility);
  });

  return { run, pause, resume };
}
