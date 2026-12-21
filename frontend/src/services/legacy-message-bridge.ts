import { desktopBridge } from './desktop-bridge';

/** 只接受当前 iframe、精确 origin、非空有界 reqId；同一请求不得重放。 */
export function createLegacyMessageHandler(getFrame: () => HTMLIFrameElement | null, getUrl: () => string) {
  const seen = new Set<string>();
  let disposed = false;
  const handler = async (event: MessageEvent) => {
    const frame = getFrame();
    let origin: string;
    try { origin = new URL(getUrl()).origin; } catch { return; }
    if (disposed || !frame?.contentWindow || event.source !== frame.contentWindow || event.origin !== origin) return;
    const data = event.data;
    if (!data || typeof data !== 'object' || typeof data.reqId !== 'string' || !/^[\w.:-]{1,128}$/.test(data.reqId)) return;
    const allowed = ['JIURI_LEGACY_PICK_FILES', 'JIURI_LEGACY_PICK_DIR', 'JIURI_LEGACY_OPEN_PATH'];
    if (!allowed.includes(data.type) || seen.has(data.reqId) || seen.size >= 1000) return;
    seen.add(data.reqId);
    const source = frame.contentWindow;
    const reply = (payload: object) => {
      if (!disposed && getFrame()?.contentWindow === source && new URL(getUrl()).origin === origin) {
        source.postMessage({ type: `${data.type}_RES`, reqId: data.reqId, ...payload }, origin);
      }
    };
    try {
      if (!desktopBridge.isAvailable()) throw new Error('桌面原生桥未就绪');
      if (data.type === 'JIURI_LEGACY_PICK_FILES') reply({ files: await desktopBridge.pickFiles() });
      else if (data.type === 'JIURI_LEGACY_PICK_DIR') reply({ dir: await desktopBridge.pickDirectory() });
      else {
        if (typeof data.path !== 'string' || !data.path.trim() || data.path.length > 32768) throw new Error('无效路径');
        await desktopBridge.openPath(data.path);
        reply({ ok: true });
      }
    } catch (err) { reply({ error: (err as Error).message }); }
  };
  return { handler, dispose: () => { disposed = true; seen.clear(); } };
}
