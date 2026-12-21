/**
 * 前端构建时注入的版本信息（与后端同源：backend/jiuri/version.py）。
 *
 * vite.config.ts / vitest.config.ts 通过 `define` 注入 `__JIURI_APP_VERSION__` /
 * `__JIURI_API_VERSION__`，对应 `/api/v1/health` 的 `app.version` / `app.api_version`。
 * 后端 API_VERSION 是整数，这里统一成字符串，比较时请对 health 值做 String() 归一。
 *
 * 未经 vite 处理时（极少数脚本直接 import）两个值为空串，表示「未知，跳过比较」。
 */

export const BUILD_APP_VERSION: string =
  typeof __JIURI_APP_VERSION__ === 'string' ? __JIURI_APP_VERSION__ : '';

export const BUILD_API_VERSION: string =
  typeof __JIURI_API_VERSION__ === 'string' ? __JIURI_API_VERSION__ : '';
