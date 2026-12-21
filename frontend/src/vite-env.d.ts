/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_BASE_URL?: string;
  readonly VITE_SESSION_TOKEN?: string;
}

/** 构建期由 vite.config.ts `define` 注入（来源 backend/jiuri/version.py），见 src/build-info.ts */
declare const __JIURI_APP_VERSION__: string;
declare const __JIURI_API_VERSION__: string;

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
