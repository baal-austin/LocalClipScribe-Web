import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUp,
  Captions,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  FileText,
  FlaskConical,
  Minus,
  Plus,
  Sparkles,
} from "lucide-react";
import { api, download } from "./api";

type Raw = {
  body: string;
  document_id: string;
  version: string;
  revision: number;
  segments: number;
};
type Segment = {
  ordinal: number;
  start_ms: number;
  end_ms: number;
  text: string;
  speaker?: string;
};
type Summary = {
  heading?: string;
  automatic?: boolean;
  auto_error?: string;
  state:
    | "idle"
    | "running"
    | "completed"
    | "failed"
    | "uncertain"
    | "queued"
    | "cancelled";
  run: string;
  version: string;
  mode: "local" | "simulation" | "external" | "off";
  endpoint?: string;
  available?: boolean;
  policy?: string;
  model: string;
  external: boolean;
  max_cost: number;
  chars: number;
  char_limit: number;
  input: number;
  input_limit: number;
  output_limit: number;
  content?: {
    overview: string;
    idea: string;
    points: string[];
    details?: string;
    conclusion?: string;
    corrected?: string;
    preserved?: number[];
  };
};

function Actions({
  id,
  formats,
  copy,
}: {
  id: string;
  formats: string[];
  copy?: string;
}) {
  const [done, set] = useState("");
  const action = useMutation({
    mutationFn: async (fmt: string) => {
      set("");
      if (fmt === "copy") {
        try {
          await navigator.clipboard.writeText(copy!);
          set("已复制");
        } catch {
          throw new Error("复制失败，请选中内容手动复制。");
        }
      } else {
        await download(id, fmt);
        set("已请求下载");
      }
    },
  });
  return (
    <div className="actions">
      {copy && (
        <button
          disabled={action.isPending}
          onClick={() => action.mutate("copy")}
        >
          <Copy />
          {formats.includes("summary") ? "复制摘要" : "复制正文"}
        </button>
      )}
      {formats.map((fmt) => (
        <button
          disabled={action.isPending}
          key={fmt}
          onClick={() => action.mutate(fmt)}
        >
          <Download />
          {{ txt: "TXT", md: "Markdown", srt: "SRT", summary: "下载摘要" }[fmt]}
        </button>
      ))}
      {action.error ? (
        <small role="alert">{action.error.message}</small>
      ) : (
        <small role="status">{action.isPending ? "处理中…" : done}</small>
      )}
    </div>
  );
}

const pad = (v: number, n = 2) => String(v).padStart(n, "0");
function timestamp(t: number) {
  return (
    [
      Math.floor(t / 3600000),
      Math.floor(t / 60000) % 60,
      Math.floor(t / 1000) % 60,
    ]
      .map((v) => pad(v))
      .join(":") +
    "." +
    pad(t % 1000, 3)
  );
}
function Timeline({ raw, id }: { raw: Raw; id: string }) {
  const [page, go] = useState(0);
  const size = 20;
  const pages = Math.ceil(raw.segments / size);
  const [draft, setDraft] = useState<string>();
  const q = useQuery({
    queryKey: ["segments", raw.document_id, raw.version, page],
    enabled: raw.segments > 0,
    queryFn: () =>
      api<{ items: Segment[] }>(
        "/jobs/documents/" +
          raw.document_id +
          "/segments?limit=" +
          size +
          "&after=" +
          (page * size - 1),
      ),
  });
  if (!raw.segments)
    return (
      <div className="empty">
        <Captions />
        没有有效时间轴，无法显示字幕或下载 SRT。
      </div>
    );
  function move(n: number) {
    setDraft(undefined);
    go(n);
    document.querySelector(".reader")?.scrollIntoView();
  }
  const pager = (
    <div className="pager">
      <button
        aria-label="上一页"
        disabled={!page}
        onClick={() => move(page - 1)}
      >
        <ChevronLeft />
      </button>
      <form className="jumpPage" onSubmit={(event) => {
        event.preventDefault();
        const target = Number(draft ?? page + 1);
        if (Number.isInteger(target) && target >= 1 && target <= pages)
          move(target - 1);
      }}>
        <input
          aria-label="字幕页码"
          type="text"
          inputMode="numeric"
          enterKeyHint="go"
          required
          pattern="[0-9]+"
          maxLength={String(pages).length}
          value={draft ?? String(page + 1)}
          onFocus={(e) => e.currentTarget.select()}
          onKeyDown={(e) => { if (e.key === "Escape") setDraft(undefined); }}
          onChange={(e) => setDraft(e.target.value.replace(/[^0-9]/g, ""))}
        />
        <span>/ {pages}</span>
        <button type="submit" disabled={draft !== undefined && (!Number(draft) || Number(draft) > pages)}>跳转</button>
      </form>
      <button
        aria-label="下一页"
        disabled={(page + 1) * size >= raw.segments}
        onClick={() => move(page + 1)}
      >
        <ChevronRight />
      </button>
    </div>
  );
  return (
    <>
      <div className="spread tools">
        <Actions id={id} formats={["srt"]} />
        {pager}
      </div>
      {q.error ? (
        <p role="alert">
          {q.error.message}
          <button className="link" onClick={() => q.refetch()}>
            重新加载
          </button>
        </p>
      ) : q.isPending ? (
        <p>正在载入字幕…</p>
      ) : !q.data.items.length ? (
        <p>本页暂无字幕。</p>
      ) : (
        <div className="cues">
          {q.data.items.map((item) => (
            <div className="cue" key={item.ordinal}>
              <time>
                [{timestamp(item.start_ms)}–{timestamp(item.end_ms)}]
              </time>
              <div>
                {item.speaker && <strong className="voiceTag">{item.speaker}</strong>}
                {item.text}
              </div>
            </div>
          ))}
        </div>
      )}
      {pager}
    </>
  );
}

function sentenceLines(text: string) {
  return text
    .trim()
    .replace(/([a-zA-Z])\s*\n\s*(?=[a-zA-Z])/g, "$1 ")
    .replace(/\s*\n\s*/g, "")
    .replace(/([。！？!?]+[”’」』]?|\.(?=\s|$))\s*/g, "$1\n")
    .trim();
}
function SummaryPane({ id, raw, tab }: { id: string; raw: Raw; tab: string }) {
  const client = useQueryClient();
  const [draft, setHeading] = useState<string>();
  const [accepted, agree] = useState<string>();
  const [cancelled, mark] = useState(false);
  const path = "/jobs/" + id + "/summary";
  const q = useQuery({
    queryKey: ["summary", id, raw.version],
    queryFn: () => api<Summary>(path),
    refetchInterval: (q) =>
      q.state.data?.automatic ||
      ["running", "queued"].includes(q.state.data?.state ?? "")
        ? 1250
        : false,
  });
  const data = q.data;
  const external = data?.mode === "external";
  const local = data?.mode === "local";
  const real = external || local;
  const scope = real ? data?.policy : "simulation";
  const ok = !!scope && accepted === scope;
  const action = useMutation({
    mutationFn: async (cancel: boolean) => {
      await api(
        path + (cancel ? "/cancel" : ""),
        cancel
          ? { run: data?.run }
          : {
              version: raw.version,
              consent: ok,
              ...(real
                ? {
                    external_consent: external && ok,
                    policy: accepted,
                  }
                : {}),
            },
      );
      void client.invalidateQueries({ queryKey: ["job", id] });
      void client.invalidateQueries({ queryKey: ["jobs"] });
      mark(cancel);
      agree(undefined);
    },
    onSettled: async () => {
      await q.refetch();
    },
  });
  const heading = draft ?? data?.heading ?? "";
  const save = useMutation({
    mutationFn: () => api("/jobs/" + id + "/heading", { title: heading }),
    onSuccess: async () => {
      await q.refetch();
      setHeading(undefined);
    },
  });
  if (q.error)
    return (
      <p role="alert">
        {q.error.message}
        <button className="link" onClick={() => q.refetch()}>
          重新读取摘要
        </button>
      </p>
    );
  if (!data) return <p>正在读取摘要状态…</p>;
  if (data.version !== raw.version)
    return <p role="alert">原文已更新，请重新打开任务。</p>;
  const processing = data.state === "running" || data.state === "queued";
  if (
    !processing &&
    !data.content &&
    (data.mode === "off" || (real && !data.available))
  )
    return <p>摘要模型未启用或暂不可用。原文仍可阅读与下载。</p>;
  const long = data.chars > data.char_limit || data.input > data.input_limit;
  const c = data.content;
  if (tab !== "summary" && c) {
    if (!c.corrected) return <p>此任务没有生成矫正副本，请查看原始字幕。</p>;
    const lines = sentenceLines(c.corrected);
    const output =
      tab === "sentences"
        ? lines
        : lines
            .split("\n")
            .map((v, i) => (i % 5 === 0 ? "\n\n　　" : "") + v)
            .join("")
            .slice(2);
    return (
      <>
        <button
          className="link"
          onClick={() => navigator.clipboard.writeText(output)}
        >
          复制{tab === "sentences" ? "矫正句子" : "矫正文章"}
        </button>
        <p>由 {data.model} 校正，请对照原文核实。</p>
        {!!c.preserved?.length && (
          <p>第 {c.preserved.join("、")} 段保留原文。</p>
        )}
        <article>{output}</article>
      </>
    );
  }
  return (
    <>
      <div className="simulation">
        <FlaskConical />
        <div>
          {local ? (
            <>
              <strong>本地模型 · {data.model}</strong>
              <p>
                {data.endpoint === "local://gpu" ? "GPU · " : ""}
                本机生成，正文不外发，API 费用为零。
              </p>
            </>
          ) : external ? (
            <>
              <strong>外部模型 · {data.model}</strong>
              <p>{data.endpoint}</p>
              {!c && !processing && (
                <p>
                  提交后会向该服务发送完整正文和摘要指令。单次最多预留{" "}
                  {data.max_cost} 美元。已发出的请求无法撤回，取消后仍可能计费。
                </p>
              )}
            </>
          ) : (
            <>
              <strong>本机模拟 · 未调用真实模型</strong>
              <p>按原文摘录演示摘要流程。数据不外发，费用为 0 元。</p>
            </>
          )}
        </div>
      </div>
      {data.auto_error && !c && (
        <p role="alert">自动整理未完成，请检查额度、模型设置及正文长度。</p>
      )}
      {data.automatic && data.state === "idle" && (
        <p>已提交后台自动整理，可关闭页面。</p>
      )}
      {action.error && <p role="alert">{action.error.message}</p>}
      {c ? (
        <>
          <input
            aria-label="总结模板标题"
            placeholder="自定义总结模板标题"
            maxLength={80}
            value={heading}
            onChange={(e) => {
              setHeading(e.target.value);
            }}
          />
          <button
            className="link"
            disabled={save.isPending || draft === undefined}
            onClick={() => save.mutate()}
          >
            保存标题
          </button>
          {save.error && <p role="alert">{save.error.message}</p>}
          <Actions
            id={id}
            formats={["summary"]}
            copy={[
              real
                ? "【" + data.model + " · " + data.endpoint + "】"
                : "【本机模拟 · 原文摘录，未经真实模型生成】",
              heading,
              "摘要\n" + c.overview,
              c.details ? "详细内容\n" + c.details : "",
              c.conclusion ? "总结\n" + c.conclusion : "",
              "核心观点\n" + c.idea,
              "关键要点\n" + c.points.map((p) => "• " + p).join("\n"),
            ].join("\n\n")}
          />
          <div className="output">
            {heading && <h2>{heading}</h2>}
            <h3>内容摘要</h3>
            <p>{c.overview}</p>
            {c.details && (
              <>
                <h3>详细内容</h3>
                <p style={{ whiteSpace: "pre-wrap" }}>{c.details}</p>
              </>
            )}
            {c.idea.trim() !== c.overview.trim() && (
              <><h3>核心观点</h3><p>{c.idea}</p></>
            )}
            <h3>关键要点</h3>
            <ul>
              {c.points.map((p, i) => (
                <li key={i}>{p}</li>
              ))}
            </ul>
            {c.conclusion && ![c.overview.trim(), c.idea.trim()].includes(c.conclusion.trim()) && (
              <>
                <h3>总结</h3>
                <p>{c.conclusion}</p>
              </>
            )}
          </div>
          <small>
            原文版本 {raw.revision}　·　{data.model}
          </small>
        </>
      ) : processing ? (
        <div className="spread">
          <p role="status">
            {data.state === "queued"
              ? "摘要已排队，可离开此页。"
              : real
                ? "正在后台生成摘要，可返回任务列表查看进度。"
                : "正在生成模拟摘要…"}
          </p>
          <button
            className="outline"
            disabled={action.isPending}
            onClick={() => action.mutate(true)}
          >
            取消摘要
          </button>
        </div>
      ) : (
        <>
          {data.state === "uncertain" && (
            <p role="alert">
              {local ? "上次后台运行中断，未取得完整结果。原文已保留，可以重试。" : "上次请求的费用未确认，已保留预算。重新申请可能再次计费。"}
            </p>
          )}
          {(cancelled || data.state === "cancelled") && (
            <p role="status">摘要已取消，原文保留。</p>
          )}
          {data.state === "failed" && (
            <p role="alert">生成失败或响应无效，原文未受影响。请稍后重试。</p>
          )}
          <p>
            输入 {data.chars.toLocaleString()} /{" "}
            {data.char_limit.toLocaleString()} 字符　·　
            {real ? "估算" : "模拟"} Token {data.input.toLocaleString()} /{" "}
            {data.input_limit.toLocaleString()}
            　·　输出上限 {data.output_limit.toLocaleString()}
          </p>
          {long ? (
            <p role="alert">正文超过输入上限。请另建较短的文本任务。</p>
          ) : (
            <>
              <label className="line">
                <input
                  type="checkbox"
                  checked={ok}
                  onChange={(e) => agree(e.target.checked ? scope : undefined)}
                />
                {local
                  ? "我同意在本机处理当前版本的正文。"
                  : external
                    ? "我同意本次向上述服务发送当前版本的完整正文，仅用于本次摘要。"
                    : "我同意本次在本机模拟处理当前版本的正文。"}
              </label>
              <button
                className="primary"
                disabled={!ok || action.isPending}
                onClick={() => action.mutate(false)}
              >
                <Sparkles />
                {data.state === "failed"
                  ? "重试摘要"
                  : real
                    ? "生成摘要"
                    : "生成模拟摘要"}
              </button>
            </>
          )}
        </>
      )}
    </>
  );
}

export function Reader({ id }: { id: string }) {
  const [tab, pick] = useState(() => {
    const saved = history.state;
    return saved?.readerId === id && ["sentences","article","summary"].includes(saved.tab)
      ? String(saved.tab) : "raw";
  });
  const [size, resize] = useState(17);
  const q = useQuery({
    queryKey: ["raw", id],
    queryFn: () => api<Raw>("/jobs/" + id + "/result"),
  });
  if (q.error)
    return (
      <section className="panel detail">
        <p role="alert">{q.error.message}</p>
        <button className="link" onClick={() => q.refetch()}>
          重试读取
        </button>
      </section>
    );
  if (!q.data) return <p>正在载入正文…</p>;
  const raw = q.data;
  if (!raw.body.trim()) return <p>暂无正文。</p>;
  const tabs = [
    ["raw", "原始字幕", Captions],
    ["sentences", "矫正句子", FileText],
    ["article", "矫正文章", FileText],
    ["summary", "整理与总结", Sparkles],
  ] as const;
  return (
    <section className="panel detail reader">
      <div className="tabs">
        {tabs.map(([key, label, Icon]) => (
          <button
            key={key}
            aria-pressed={key === tab}
            className={key === tab ? "chosen" : ""}
            onClick={() => {
              history.replaceState({ ...history.state, readerId: id, tab: key }, "");
              pick(key);
            }}
          >
            <Icon />
            {label}
            {key === "raw" && raw.segments > 0 && <small>{raw.segments}</small>}
          </button>
        ))}
      </div>
      {tab === "raw" ? (
        <>
          <Timeline raw={raw} id={id} />
          <h3>原始正文</h3>
          <div className="spread tools">
            <Actions id={id} formats={["txt", "md"]} copy={raw.body} />
            <div className="pager">
              <button
                aria-label="缩小字号"
                disabled={size <= 15}
                onClick={() => resize(size - 2)}
              >
                <Minus />
              </button>
              字号
              <button
                aria-label="放大字号"
                disabled={size >= 25}
                onClick={() => resize(size + 2)}
              >
                <Plus />
              </button>
            </div>
          </div>
          <small>
            {Array.from(raw.body).length.toLocaleString()} 字符　·　原文版本{" "}
            {raw.revision}　·　只读
          </small>
          <article style={{ fontSize: size }}>
            {sentenceLines(raw.body)}
          </article>
          {raw.body.length > 800 && (
            <button className="link top" onClick={() => window.scrollTo(0, 0)}>
              <ArrowUp />
              回到顶部
            </button>
          )}
        </>
      ) : (
        <SummaryPane tab={tab} key={raw.version} id={id} raw={raw} />
      )}
    </section>
  );
}
