/**
 * Crun 聚合站异步视频插件（九日内置，契约 v1）。
 *
 * 对接 Crun 任务式接口（CreateTask + TaskInfo 轮询，x-api-key 鉴权）：
 *   - 提交：POST /api/v1/client/job/CreateTask
 *   - 轮询：POST /api/v1/client/job/TaskInfo
 */
module.exports = {
  meta: {
    apiVersion: 1,
    key: "crun-video",
    name: "Crun 任务式 · 视频",
    version: "1.1.0",
    vendor: "crun",
    description: "Crun 及兼容 CreateTask / TaskInfo 任务协议的中转站（文生 / 图生 / 参考生视频）",
    auth: { type: "header", name: "x-api-key" },
    endpoints: {
      video: { mode: "async", method: "POST", path: "/api/v1/client/job/CreateTask" },
    },
    channelSettings: {
      as: {
        type: "enum",
        label: "参考图传输格式",
        description: "Crun 默认接收公网图片 URL，部分中转站支持 dataUrl。",
        options: ["url", "dataUrl"],
        default: "url",
      },
    },
    poll: { firstDelay: 10, interval: 6, maxInterval: 20, jitter: 0.2 },
  },

  buildSubmitRequest: function (ctx) {
    var input = ctx.input || {};
    var refFormat = (ctx.channel && ctx.channel.settings && ctx.channel.settings.as) || "url";
    var taskInput = {};
    if (input.prompt !== undefined && String(input.prompt) !== "") {
      taskInput.prompt = String(input.prompt);
    }
    if (input.duration !== undefined && input.duration !== null && input.duration !== "") {
      var sec = Number(input.duration);
      if (!isNaN(sec)) taskInput.duration = sec;
    }
    if (typeof input.resolution === "string" && input.resolution) {
      taskInput.resolution = input.resolution;
    }
    if (typeof input.aspect_ratio === "string" && input.aspect_ratio && input.aspect_ratio !== "Auto") {
      taskInput.aspect_ratio = input.aspect_ratio;
    }
    if (typeof input.generate_audio === "boolean") {
      taskInput.generate_audio = input.generate_audio;
    }
    var images = Array.isArray(input.images) ? input.images : [];
    if (images.length > 0) {
      var refs = [];
      for (var i = 0; i < images.length; i++) {
        refs.push({ __fileRef: images[i], as: refFormat });
      }
      if (input.op === "omni" || images.length > 2) {
        taskInput.reference_images = refs;
      } else {
        taskInput.img_urls = refs;
      }
    }
    return {
      method: "POST",
      path: "/api/v1/client/job/CreateTask",
      json: {
        model: ctx.model.upstreamModel,
        input: taskInput,
      },
      timeout: 60,
    };
  },

  parseSubmitResponse: function (ctx, resp) {
    var body = resp.body || {};
    var data = body.data && typeof body.data === "object" ? body.data : body;
    var taskId = data.task_id || data.taskId || data.id || body.task_id || body.id;
    if (!taskId) {
      var msg = body.message || body.msg || (body.error && body.error.message) || "Crun 未返回 task_id";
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
    var progress = Number(data.progress);
    if (raw === "success" || raw === "succeeded" || raw === "completed" || raw === "done") {
      var url = data.video_url || data.url || (data.output && (data.output.video_url || data.output.url));
      if (!url && Array.isArray(data.outputs) && data.outputs.length > 0) {
        var first = data.outputs[0];
        url = typeof first === "string" ? first : (first && first.url);
      }
      if (!url) {
        return { status: "failed", error: { class: "terminal", message: "任务已完成但未返回视频地址" } };
      }
      return { status: "succeeded", progress: 100, outputs: [{ type: "url", url: String(url), media_type: "video" }] };
    }
    if (raw === "failed" || raw === "fail" || raw === "error" || raw === "canceled" || raw === "cancelled") {
      var errMsg = data.error_message || data.message || body.message || "视频生成失败";
      return { status: "failed", error: { class: "terminal", message: String(errMsg) } };
    }
    var out = { status: raw === "running" || raw === "processing" ? "running" : "queued" };
    if (!isNaN(progress) && progress >= 0 && progress <= 100) {
      out.progress = Math.min(99, Math.round(progress));
    }
    return out;
  },

  classifyError: function (ctx, resp) {
    var body = resp.body || {};
    var msg = String(body.message || body.msg || (body.error && body.error.message) || resp.text || "").slice(0, 300);
    var lower = msg.toLowerCase();
    if (/balance|insufficient|credit|quota|余额|积分/.test(lower)) {
      return { class: "provider_balance", message: msg || "上游余额不足" };
    }
    if (/moderation|policy|safety|违规|敏感|审核/.test(lower)) {
      return { class: "moderation", message: msg || "内容未通过审核" };
    }
    if (resp.status === 429 || resp.status >= 500) {
      return { class: "retryable", message: msg || ("HTTP " + resp.status) };
    }
    return { class: "terminal", message: msg || ("HTTP " + resp.status) };
  },
};
