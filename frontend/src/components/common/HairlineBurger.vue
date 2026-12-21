<script setup lang="ts">
/*
 * Hairline Burger (adapted for Vue 3)
 * Copyright (c) 2026 PROJECT Y/O. Effect Atlas License 1.0 (effectatlas.com/license)
 * Keep this notice when you copy or adapt the code; no visible credit is needed in your project.
 */
defineProps<{
  open: boolean;
}>();
</script>

<template>
  <span class="ea-hairline-burger" :class="{ 'is-open': open }" aria-hidden="true">
    <span class="ea-hb-lines">
      <span class="ea-hb-line ea-hb-top" />
      <span class="ea-hb-line ea-hb-bot" />
    </span>
  </span>
</template>

<style>
.ea-hairline-burger {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
}

.ea-hairline-burger .ea-hb-lines {
  position: relative;
  display: block;
  width: 16px;
  height: 8px;
  transition: transform 420ms cubic-bezier(0.22, 1, 0.36, 1);
}

.ea-hairline-burger .ea-hb-line {
  position: absolute;
  left: 0;
  width: 16px;
  height: 1.5px;
  border-radius: 1px;
  background: currentColor;
  transition: transform 320ms cubic-bezier(0.22, 1, 0.36, 1);
}

.ea-hairline-burger .ea-hb-top {
  top: 0;
}

.ea-hairline-burger .ea-hb-bot {
  bottom: 0;
}

/* 仅作用于 .ea-hairline-burger 内部线条，绝不影响外层按钮本体 */
button:hover .ea-hairline-burger:not(.is-open) .ea-hb-top,
button:focus-visible .ea-hairline-burger:not(.is-open) .ea-hb-top {
  transform: translateY(1.25px);
}

button:hover .ea-hairline-burger:not(.is-open) .ea-hb-bot,
button:focus-visible .ea-hairline-burger:not(.is-open) .ea-hb-bot {
  transform: translateY(-1.25px);
}

.ea-hairline-burger.is-open .ea-hb-top {
  transform: translateY(3.25px) rotate(45deg);
}

.ea-hairline-burger.is-open .ea-hb-bot {
  transform: translateY(-3.25px) rotate(-45deg);
}

button:hover .ea-hairline-burger.is-open .ea-hb-lines,
button:focus-visible .ea-hairline-burger.is-open .ea-hb-lines {
  transform: rotate(90deg);
}

@media (prefers-reduced-motion: reduce) {
  .ea-hairline-burger .ea-hb-lines,
  .ea-hairline-burger .ea-hb-line {
    transition: none;
  }
  button:hover .ea-hairline-burger.is-open .ea-hb-lines,
  button:focus-visible .ea-hairline-burger.is-open .ea-hb-lines {
    transform: none;
  }
}
</style>
