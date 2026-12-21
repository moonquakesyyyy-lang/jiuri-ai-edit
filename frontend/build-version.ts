import { readFileSync } from 'node:fs';

const versionSource = readFileSync(new URL('../backend/jiuri/version.py', import.meta.url), 'utf8');
const appVersionMatch = /^APP_VERSION\s*=\s*"([^"]+)"/m.exec(versionSource);
const apiVersionMatch = /^API_VERSION\s*=\s*(\d+)\s*$/m.exec(versionSource);

if (!appVersionMatch || !apiVersionMatch) {
  throw new Error('backend/jiuri/version.py must define APP_VERSION and API_VERSION');
}

export const appVersion = appVersionMatch[1];
export const apiVersion = Number(apiVersionMatch[1]);
export const versionDefines = {
  __JIURI_APP_VERSION__: JSON.stringify(appVersion),
  __JIURI_API_VERSION__: JSON.stringify(String(apiVersion)),
};
