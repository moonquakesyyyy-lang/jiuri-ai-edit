/**
 * Crun 聚合站配音（TTS）插件（九日内置，契约 v1）。
 *
 * 对接 Crun 任务式语音合成接口（CreateTask + TaskInfo，x-api-key 鉴权）。
 */
module.exports = {
  meta: {
    apiVersion: 1,
    key: "crun-tts",
    name: "Crun 任务式 · 音频配音",
    version: "1.1.0",
    vendor: "crun",
    description: "Crun 及同协议中转站的语音合成任务接口（如 qwen3-tts/speech-synthesis）",
    auth: { type: "header", name: "x-api-key" },
    endpoints: {
      audio: { mode: "async", method: "POST", path: "/api/v1/client/job/CreateTask" },
    },
    channelSettings: {
      voice: {
        type: "string",
        label: "默认音色",
        description: "未单独指定音色时使用的默认音色名称（如 Cherry）。",
        default: "Cherry",
      },
    },
    poll: { firstDelay: 3, interval: 3, maxInterval: 10, jitter: 0.2 },
  },

  buildSubmitRequest: function (ctx) {
    var input = ctx.input || {};
    var defaultVoice = (ctx.channel && ctx.channel.settings && ctx.channel.settings.voice) || "Cherry";
    return {
      method: "POST",
      path: "/api/v1/client/job/CreateTask",
      json: {
        model: ctx.model.upstreamModel,
        input: {
          text: String(input.prompt || input.text || ""),
          voice: String(input.voice || defaultVoice),
        },
      },
      timeout: 45,
    };
  },

  parseSubmitResponse: function (ctx, resp) {
    var body = resp.body || {};
    var data = body.data && typeof body.data === "object" ? body.data : body;
    var taskId = data.task_id || data.taskId || data.id || body.task_id || body.id;
    if (!taskId) {
      var msg = body.message || body.msg || "Crun 配音未返回 task_id";
      return { immediate: { status: "failed", error: { class: "terminal", message: String(msg) } } };
    }
    return { providerTaskId: String(taskId) };
  },

  buildQueryRequest: function (ctx) {
    return {
      method: "POST",
      path: "/api/v1/client/job/TaskInfo",
      json: { task_id: ctx.task.providerTaskId },
      timeout: 30,
    };
  },

  parseQueryResponse: function (ctx, resp) {
    var body = resp.body || {};
    var data = body.data && typeof body.data === "object" ? body.data : body;
    var raw = String(data.status || data.state || body.status || "").toLowerCase();
    if (raw === "success" || raw === "succeeded" || raw === "completed" || raw === "done") {
      var url = data.audio_url || data.url || (data.output && (data.output.audio_url || data.output.url));
      if (!url) {
        return { status: "failed", error: { class: "terminal", message: "配音任务完成但未返回音频地址" } };
      }
      return { status: "succeeded", progress: 100, outputs: [{ type: "url", url: String(url), media_type: "audio" }] };
    }
    if (raw === "failed" || raw === "fail" || raw === "error" || raw === "canceled" || raw === "cancelled") {
      var errMsg = data.error_message || data.message || body.message || "配音生成失败";
      return { status: "failed", error: { class: "terminal", message: String(errMsg) } };
    }
    return { status: raw === "running" || raw === "processing" ? "running" : "queued" };
  },
};
