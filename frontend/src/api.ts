import { QueryClient, useQuery } from "@tanstack/react-query";
export type Features = {
  production: boolean;
  asr: boolean;
  gpu_multi?: boolean;
  gpu_routes?: string[];
  asr_engines?: Record<"whisper" | "paraformer", boolean>;
  asr_engine: "paraformer" | "whisper";
  asr_label: string;
  asr_reason?: string;
  summary: "off" | "local" | "external" | "simulation";
  minutes: number;
  megabytes: number;
  seconds: number;
  days: number;
};
export function useFeatures() {
  return useQuery({
    queryKey: ["features"],
    queryFn: () => api<Features>("/features"),
    refetchInterval: 15000,
    staleTime: 10000,
  });
}
export type User = { email: string; id: string };
export type Job = {
  summary_state?: string;
  number?: number;
  id: string;
  title: string;
  state: "queued" | "running" | "completed" | "failed" | "cancelled";
  source_type: "text" | "upload";
  progress: number;
  error_code?: string;
  source_url?: string;
  duration_ms?: number;
  created_at: string;
  updated_at: string;
  document_id?: string;
  cancel_requested_at?: string;
  asr_engine?: string;
};
export const cache = new QueryClient({
  defaultOptions: {
    queries: { retry: false, gcTime: 0 },
    mutations: { gcTime: 0 },
  },
});
const base = "/api/v1";
function failure(status: number, detail?: string) {
  if (status === 401) window.dispatchEvent(new Event("expired"));
  const errors: Record<string, string> = {
    "ASR offline": "转写服务未就绪，暂不接受新媒体。",
    "disk full": "存储空间不足，上传已暂停。",
    "active job limit": "排队额度或今日转写时长已用完。",
    "summary budget": "摘要次数或费用额度已用完。",
    "result unavailable": "任务尚未完成、已删除或没有可下载的结果。",
    "summary too long": "原文超过本次处理的字数或 Token 限制。",

    "consent required": "请先确认本次处理范围。",
    "version changed": "原文或摘要状态已变化，请刷新后重试。",
    "invalid result": "结果无效或缺少可用时间轴，无法导出。",
  };
  if (detail && Object.hasOwn(errors, detail)) return new Error(errors[detail]);
  const messages: Record<number, string> = {
    400: "请检查邮箱、密码或验证码，并确认邮箱已验证。",
    401: "登录已失效，请重新登录。",
    403: "邀请码有误或访问来源无效。",
    404: "记录不存在或已过期。",
    409: "任务状态已更新，请刷新后重试。",
    413: "文件超出单次限制或个人存储空间不足。",
    415: "暂不支持该文件格式。",
    422: "请检查输入，媒体文件需含有效音轨且不超过 2 小时。",
    429:
      detail === "active job limit"
        ? "任务额度已满，请先取消排队任务。"
        : "操作过于频繁，请稍后再试。",
    503: "服务暂不可用，请检查本机媒体工具或稍后重试。",
  };
  return new Error(messages[status] || "请求失败，请检查本地服务后重试。");
}
export async function api<T>(
  path: string,
  body?: unknown,
  key?: string,
  method = body === undefined ? "GET" : "POST",
): Promise<T> {
  const res = await fetch(base + path, {
    method,
    headers: {
      "Content-Type": "application/json",
      ...(key ? { "Idempotency-Key": key } : {}),
    },
    body: JSON.stringify(body),
  }).catch(() => {
    throw failure(0);
  });
  if (res.status === 401 && path === "/auth/me") return null as T;
  if (!res.ok)
    throw failure(res.status, (await res.json().catch(() => ({})))?.detail);
  return res.status === 204 ? (undefined as T) : await res.json();
}
export async function download(job: string, fmt: string) {
  const res = await fetch(base + "/jobs/" + job + "/download/" + fmt, {
    cache: "no-store",
  }).catch(() => {
    throw failure(0);
  });
  if (!res.ok)
    throw failure(res.status, (await res.json().catch(() => ({}))).detail);
  const encoded = res.headers
    .get("Content-Disposition")
    ?.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  if (!encoded) throw failure(0);
  const link = document.createElement("a");
  link.download = decodeURIComponent(encoded);
  link.href = URL.createObjectURL(await res.blob());
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1500);
}

export function upload(
  file: File,
  progress: (n: number) => void,
  signal: AbortSignal,
  engine?: string,
) {
  return new Promise<string>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open(
      "POST",
      base +
        "/assets" +
        (engine ? "?engine=" + encodeURIComponent(engine) : ""),
    );
    xhr.responseType = "json";
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) progress(Math.round((e.loaded * 100) / e.total));
    };
    xhr.onload = () =>
      xhr.status === 201
        ? resolve(xhr.response.id)
        : reject(failure(xhr.status, xhr.response?.detail));
    xhr.onerror = () => reject(failure(0));
    xhr.onabort = () => reject(new Error("已停止上传。"));
    signal.addEventListener("abort", () => xhr.abort(), { once: true });
    const data = new FormData();
    data.append("file", file);
    xhr.send(data);
  });
}
