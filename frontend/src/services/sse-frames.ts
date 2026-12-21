/**
 * SSE 帧解析器（纯函数，可单测）。
 *
 * 为什么要自己写：现有 `sse-client.ts` 只按 `\n\n` 切帧、并且把多行 `data:` 直接拼成一行，
 * 遇到 CRLF（Windows 代理/中间件常见）或多行 data 就会丢事件。这里按 SSE 规范处理：
 *  - 行结束符 \r\n / \r / \n 统一；
 *  - 一个事件内多条 `data:` 用 \n 连接；
 *  - `:` 开头的注释（keep-alive）忽略；
 *  - 允许任意分块边界（调用方用 TextDecoder streaming 喂进来）。
 */
export interface SseFrame {
  id?: string;
  data: string;
}

export function createSseParser(onFrame: (frame: SseFrame) => void) {
  let buffer = '';
  return (chunk: string): void => {
    buffer += chunk.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    for (;;) {
      const boundary = buffer.indexOf('\n\n');
      if (boundary < 0) return;
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const dataLines: string[] = [];
      let id: string | undefined;
      for (const line of block.split('\n')) {
        if (!line || line.startsWith(':')) continue;
        const colon = line.indexOf(':');
        const field = colon < 0 ? line : line.slice(0, colon);
        let value = colon < 0 ? '' : line.slice(colon + 1);
        if (value.startsWith(' ')) value = value.slice(1);
        if (field === 'data') dataLines.push(value);
        else if (field === 'id') id = value;
      }
      if (dataLines.length) onFrame({ id, data: dataLines.join('\n') });
    }
  };
}
