<script setup lang="ts">
/*
 * Redrawn Arrow (adapted for Vue 3)
 * Copyright (c) 2026 PROJECT Y/O. Effect Atlas License 1.0 (effectatlas.com/license)
 * Keep this notice when you copy or adapt the code; no visible credit is needed in your project.
 */
withDefaults(
  defineProps<{
    size?: number;
    direction?: 'right' | 'left';
  }>(),
  {
    size: 14,
    direction: 'right',
  },
);
</script>

<template>
  <span
    class="ea-redrawn-arrow"
    :class="`ea-ra-dir-${direction}`"
    :style="{ '--ra-size': `${size}px` }"
    aria-hidden="true"
  >
    <svg class="ea-ra-svg ea-ra-spent" viewBox="0 0 24 12" fill="none">
      <path class="ea-ra-shaft" d="M2 6H22" pathLength="1" />
      <path class="ea-ra-barb" d="M22 6L17.2 1.6" pathLength="1" />
      <path class="ea-ra-barb" d="M22 6L17.2 10.4" pathLength="1" />
    </svg>
    <svg class="ea-ra-svg ea-ra-fresh" viewBox="0 0 24 12" fill="none">
      <path class="ea-ra-shaft" d="M2 6H22" pathLength="1" />
      <path class="ea-ra-barb" d="M22 6L17.2 1.6" pathLength="1" />
      <path class="ea-ra-barb" d="M22 6L17.2 10.4" pathLength="1" />
    </svg>
  </span>
</template>

<style>
.ea-redrawn-arrow {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: calc(var(--ra-size, 14px) * 1.25);
  height: var(--ra-size, 14px);
  overflow: hidden;
  flex-shrink: 0;
  vertical-align: middle;
}

.ea-redrawn-arrow.ea-ra-dir-left {
  transform: scaleX(-1);
}

.ea-redrawn-arrow .ea-ra-svg {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  overflow: visible;
}

.ea-redrawn-arrow .ea-ra-shaft,
.ea-redrawn-arrow .ea-ra-barb {
  stroke: currentColor;
  stroke-width: 1.85;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-dasharray: 1;
  stroke-dashoffset: 0;
}

.ea-redrawn-arrow .ea-ra-fresh .ea-ra-shaft,
.ea-redrawn-arrow .ea-ra-fresh .ea-ra-barb {
  stroke-dashoffset: 1;
}

/* 仅作用于 .ea-redrawn-arrow 内部 SVG 路径，绝不影响外层按钮本体 */
button:hover .ea-redrawn-arrow .ea-ra-spent,
button:focus-visible .ea-redrawn-arrow .ea-ra-spent,
a:hover .ea-redrawn-arrow .ea-ra-spent,
a:focus-visible .ea-redrawn-arrow .ea-ra-spent,
.workflow-card:hover .ea-redrawn-arrow .ea-ra-spent,
.workflow-card:focus-visible .ea-redrawn-arrow .ea-ra-spent {
  animation: ea-ra-push 240ms cubic-bezier(0.64, 0, 0.78, 0) forwards;
}

button:hover .ea-redrawn-arrow .ea-ra-spent .ea-ra-shaft,
button:focus-visible .ea-redrawn-arrow .ea-ra-spent .ea-ra-shaft,
a:hover .ea-redrawn-arrow .ea-ra-spent .ea-ra-shaft,
a:focus-visible .ea-redrawn-arrow .ea-ra-spent .ea-ra-shaft,
.workflow-card:hover .ea-redrawn-arrow .ea-ra-spent .ea-ra-shaft,
.workflow-card:focus-visible .ea-redrawn-arrow .ea-ra-spent .ea-ra-shaft {
  animation: ea-ra-wipe-shaft 240ms cubic-bezier(0.64, 0, 0.78, 0) forwards;
}

button:hover .ea-redrawn-arrow .ea-ra-spent .ea-ra-barb,
button:focus-visible .ea-redrawn-arrow .ea-ra-spent .ea-ra-barb,
a:hover .ea-redrawn-arrow .ea-ra-spent .ea-ra-barb,
a:focus-visible .ea-redrawn-arrow .ea-ra-spent .ea-ra-barb,
.workflow-card:hover .ea-redrawn-arrow .ea-ra-spent .ea-ra-barb,
.workflow-card:focus-visible .ea-redrawn-arrow .ea-ra-spent .ea-ra-barb {
  animation: ea-ra-wipe-barb 240ms cubic-bezier(0.64, 0, 0.78, 0) forwards;
}

button:hover .ea-redrawn-arrow .ea-ra-fresh .ea-ra-shaft,
button:focus-visible .ea-redrawn-arrow .ea-ra-fresh .ea-ra-shaft,
a:hover .ea-redrawn-arrow .ea-ra-fresh .ea-ra-shaft,
a:focus-visible .ea-redrawn-arrow .ea-ra-fresh .ea-ra-shaft,
.workflow-card:hover .ea-redrawn-arrow .ea-ra-fresh .ea-ra-shaft,
.workflow-card:focus-visible .ea-redrawn-arrow .ea-ra-fresh .ea-ra-shaft {
  animation: ea-ra-draw 340ms cubic-bezier(0.22, 1, 0.36, 1) 180ms forwards;
}

button:hover .ea-redrawn-arrow .ea-ra-fresh .ea-ra-barb,
button:focus-visible .ea-redrawn-arrow .ea-ra-fresh .ea-ra-barb,
a:hover .ea-redrawn-arrow .ea-ra-fresh .ea-ra-barb,
a:focus-visible .ea-redrawn-arrow .ea-ra-fresh .ea-ra-barb,
.workflow-card:hover .ea-redrawn-arrow .ea-ra-fresh .ea-ra-barb,
.workflow-card:focus-visible .ea-redrawn-arrow .ea-ra-fresh .ea-ra-barb {
  animation: ea-ra-draw 260ms cubic-bezier(0.22, 1, 0.36, 1) 310ms forwards;
}

@keyframes ea-ra-push {
  to {
    transform: translateX(6px);
  }
}

@keyframes ea-ra-wipe-shaft {
  to {
    stroke-dashoffset: -1;
  }
}

@keyframes ea-ra-wipe-barb {
  to {
    stroke-dashoffset: 1;
  }
}

@keyframes ea-ra-draw {
  to {
    stroke-dashoffset: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .ea-redrawn-arrow .ea-ra-fresh {
    display: none;
  }
  button:hover .ea-redrawn-arrow .ea-ra-spent,
  button:focus-visible .ea-redrawn-arrow .ea-ra-spent,
  button:hover .ea-redrawn-arrow .ea-ra-spent .ea-ra-shaft,
  button:focus-visible .ea-redrawn-arrow .ea-ra-spent .ea-ra-shaft,
  button:hover .ea-redrawn-arrow .ea-ra-spent .ea-ra-barb,
  button:focus-visible .ea-redrawn-arrow .ea-ra-spent .ea-ra-barb {
    animation: none;
    transform: none;
    stroke-dashoffset: 0;
  }
}
</style>
