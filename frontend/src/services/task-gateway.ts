import { generationStreamApi } from '@/services/generation-stream-api';
import type { GenerationConversation, GenerationPluginJob, GenerationRecord } from '@/types/generation-stream';

export interface DirectGenerationSubmitInput {
  conversationId: string;
  model_key: string;
  prompt: string;
  params: Record<string, any>;
  references: { images: string[]; videos: string[]; audios: string[] };
  count: number;
  title?: string;
  idempotencyKey?: string;
}

function makeIdempotencyKey(prefix = 'dg'): string {
  const rand =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID().slice(0, 12)
      : Math.random().toString(36).slice(2, 10);
  return `${prefix}-${Date.now()}-${rand}`;
}

const PENDING_DIRECT_INTENT_KEY = 'jiuri.generation-stream.pending-direct-intent.v1';

interface PendingDirectIntent {
  fingerprint: string;
  idempotencyKey: string;
}

const MAX_PENDING_DIRECT_INTENTS = 24;

function stableValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(stableValue);
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>)
        .sort(([left], [right]) => left.localeCompare(right))
        .map(([key, item]) => [key, stableValue(item)]),
    );
  }
  return value;
}

function readPendingIntents(): PendingDirectIntent[] {
  try {
    const raw = sessionStorage.getItem(PENDING_DIRECT_INTENT_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item): item is PendingDirectIntent =>
      !!item && typeof item.fingerprint === 'string' && typeof item.idempotencyKey === 'string',
    );
  } catch {
    return [];
  }
}

function writePendingIntent(intent: PendingDirectIntent): void {
  try {
    const pending = readPendingIntents().filter((item) => item.fingerprint !== intent.fingerprint);
    sessionStorage.setItem(
      PENDING_DIRECT_INTENT_KEY,
      JSON.stringify([...pending, intent].slice(-MAX_PENDING_DIRECT_INTENTS)),
    );
  } catch {
    // Submission still works when browser storage is unavailable.
  }
}

function clearPendingIntent(idempotencyKey: string): void {
  try {
    const pending = readPendingIntents().filter((item) => item.idempotencyKey !== idempotencyKey);
    if (pending.length) sessionStorage.setItem(PENDING_DIRECT_INTENT_KEY, JSON.stringify(pending));
    else sessionStorage.removeItem(PENDING_DIRECT_INTENT_KEY);
  } catch {
    // Storage cleanup is best effort.
  }
}

/**
 * 统一任务提交网关（TaskGateway）：
 * 收拢对话式直接生成等异步/计费任务提交入口，统一幂等键生成与状态对账，
 * 由架构守卫单测禁止业务视图私自绕过网关直发裸 fetch。
 */
export const taskGateway = {
  submitDirectGeneration(
    input: DirectGenerationSubmitInput,
  ): Promise<{ conversation: GenerationConversation; record: GenerationRecord; idempotent_replay: boolean }> {
    const conversationId = input.conversationId || 'new';
    const fingerprint = JSON.stringify(stableValue({
      conversationId,
      model_key: input.model_key,
      prompt: input.prompt,
      params: input.params,
      references: input.references,
      count: input.count,
      title: input.title,
    }));
    const pending = readPendingIntents().find((item) => item.fingerprint === fingerprint);
    const key = input.idempotencyKey || (
      pending?.idempotencyKey || makeIdempotencyKey('dg')
    );
    writePendingIntent({ fingerprint, idempotencyKey: key });
    return generationStreamApi.createRecord(
      conversationId,
      {
        model_key: input.model_key,
        prompt: input.prompt,
        params: input.params,
        references: input.references,
        count: input.count,
        title: input.title,
      },
      key,
    ).then((result) => {
      clearPendingIntent(key);
      return result;
    }).catch((error: unknown) => {
      const errorMessage = String((error as { message?: unknown } | null)?.message || '');
      const status = Number((error as { status?: unknown } | null)?.status)
        || Number(errorMessage.match(/HTTP\s+(\d{3})/i)?.[1]);
      if (status >= 400 && status < 500 && ![408, 425, 429].includes(status)) {
        clearPendingIntent(key);
      }
      throw error;
    });
  },

  retryDirectJob(jobId: string): Promise<{ conversation: GenerationConversation; record: GenerationRecord }> {
    return generationStreamApi.retryJob(jobId);
  },

  cancelDirectJob(jobId: string): Promise<{ cancelled: boolean; job: GenerationPluginJob }> {
    return generationStreamApi.cancelJob(jobId);
  },
};
