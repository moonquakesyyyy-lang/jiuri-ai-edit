/*
 * Horizontal Wheel Glide (adapted from Horizontal Wheel Strip for Vue 3)
 * Copyright (c) 2026 PROJECT Y/O. Effect Atlas License 1.0 (effectatlas.com/license)
 * Keep this notice when you copy or adapt the code; no visible credit is needed in your project.
 */
import { onBeforeUnmount, watch, type Ref } from 'vue';

export interface HorizontalWheelGlideOptions {
  /** 指数衰减时间常数（ms），越小越跟手，越大滑行越绵长 */
  glideMs?: number;
  /** 鼠标竖滚轮映射倍率 */
  wheelGain?: number;
}

/**
 * 为横向滚动容器赋予「普通鼠标竖向滚轮 -> 丝滑指数惯性横向滑行」能力：
 * - 静止时 rAF 完全休眠，0 空闲 CPU 占用；
 * - 抵达左右边界时自动释放事件交还页面纵向滚动，绝不卡死页面；
 * - 原生尊重 prefers-reduced-motion: reduce。
 */
export function useHorizontalWheelGlide(
  containerRef: Ref<HTMLElement | null>,
  options: HorizontalWheelGlideOptions = {},
): void {
  const glideMs = Math.max(80, Math.min(600, options.glideMs ?? 200));
  const wheelGain = Math.max(0.5, Math.min(3, options.wheelGain ?? 1.35));

  let aimX = 0;
  let currentX = 0;
  let rafId = 0;
  let lastTs = 0;
  let boundEl: HTMLElement | null = null;

  const isReducedMotion = () =>
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function stopLoop() {
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
    lastTs = 0;
  }

  function step(ts: number) {
    rafId = 0;
    if (!boundEl) return;
    const maxScroll = Math.max(0, boundEl.scrollWidth - boundEl.clientWidth);
    aimX = Math.max(0, Math.min(maxScroll, aimX));

    if (!lastTs) lastTs = ts;
    const dt = Math.min(66, Math.max(1, ts - lastTs));
    lastTs = ts;

    const factor = 1 - Math.exp(-dt / glideMs);
    currentX += (aimX - currentX) * factor;

    if (Math.abs(aimX - currentX) < 0.5) {
      currentX = aimX;
      boundEl.scrollLeft = currentX;
      lastTs = 0;
      return;
    }

    boundEl.scrollLeft = currentX;
    rafId = requestAnimationFrame(step);
  }

  function onWheel(event: WheelEvent) {
    if (!boundEl || event.ctrlKey || event.metaKey) return;
    const maxScroll = boundEl.scrollWidth - boundEl.clientWidth;
    if (maxScroll <= 1) return;

    // 优先取更明显的滚动轴，兼容触控板原生横滑与普通鼠标竖向滚轮
    const dominant = Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : event.deltaY;
    if (dominant === 0) return;

    const unitScale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? boundEl.clientWidth * 0.8 : 1;
    const delta = dominant * unitScale * wheelGain;

    const atLeftEdge = boundEl.scrollLeft <= 0 && delta < 0;
    const atRightEdge = boundEl.scrollLeft >= maxScroll - 1 && delta > 0;
    if (atLeftEdge || atRightEdge) {
      // 到达两端边界时放行事件，让外层页面正常上下滚动
      return;
    }

    event.preventDefault();

    if (isReducedMotion()) {
      boundEl.scrollLeft = Math.max(0, Math.min(maxScroll, boundEl.scrollLeft + delta));
      return;
    }

    if (!rafId) {
      currentX = boundEl.scrollLeft;
      aimX = currentX;
    }
    aimX = Math.max(0, Math.min(maxScroll, aimX + delta));
    if (!rafId) {
      rafId = requestAnimationFrame(step);
    }
  }

  function detach() {
    stopLoop();
    if (boundEl) {
      boundEl.removeEventListener('wheel', onWheel);
      boundEl = null;
    }
  }

  function attach(el: HTMLElement | null) {
    detach();
    if (!el) return;
    boundEl = el;
    el.addEventListener('wheel', onWheel, { passive: false });
  }

  watch(containerRef, (el) => attach(el), { immediate: true });
  onBeforeUnmount(detach);
}
