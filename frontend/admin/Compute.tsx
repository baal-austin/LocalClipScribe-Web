import { useEffect, useState } from "react";
import { Cpu, Power, Save } from "lucide-react";

type Mode = "auto" | "gpu" | "cpu" | "off";
type Policy = {
  gpu: boolean;
  priority: "auto" | "prefer";
  paraformer: Mode;
  whisper: Mode;
  qwen: Mode;
};
type Status = {
  policy: Policy;
  device: { name: string; total: number; free: number } | null;
  worker: boolean;
  standby: boolean;
  cpu: boolean;
  running: [number, number];
  routes: string[];
};
const names = {
  paraformer: "Paraformer D2-A",
  whisper: "Whisper",
  qwen: "Qwen3-4B",
};
const options = { auto: "自动", gpu: "仅 GPU", cpu: "仅 CPU", off: "禁用" };
const gib = (n: number) => (n / 1024).toFixed(1);
export default function Compute({
  request,
}: {
  request: (path: string, body?: object) => Promise<any>;
}) {
  const [state, set] = useState<Status>();
  const [draft, edit] = useState<Policy>();
  const [saving, lock] = useState(false);
  const [error, fail] = useState("");
  const [notice, say] = useState("");
  useEffect(() => {
    let closed = false;
    let timer: number;
    async function poll() {
      try {
        const result = await request("compute");
        if (!closed) {
          set(result);
          fail("");
        }
      } catch (e) {
        if (!closed) fail((e as Error).message);
      } finally {
        if (!closed) timer = window.setTimeout(poll, 5000);
      }
    }
    poll();
    return () => {
      closed = true;
      window.clearTimeout(timer);
    };
  }, [saving]);
  if (!state)
    return <section role="status">{error || "读取本机运行状态…"}</section>;
  const cfg = draft ?? state.policy;
  const d = state.device;
  function change(p: Partial<Policy>) {
    edit({ ...cfg, ...p });
    say("");
  }
  async function apply() {
    lock(true);
    try {
      const policy = await request("compute", cfg);
      set((prev) => prev && { ...prev, policy });
      edit(undefined);
      say("设置已保存。正在执行的任务会正常结束，后续任务按新设置分配。");
    } catch (e) {
      say((e as Error).message);
    } finally {
      lock(false);
    }
  }
  return (
    <section className="compute">
      <div className="line">
        <h2>模型与算力</h2>
        <small>本机 · 每 5 秒更新</small>
      </div>
      {error && <p role="alert">{error}</p>}
      <div className="telemetry">
        <div>
          <Cpu /> {d?.name ?? "暂时无法读取显卡信息"}
          {d && (
            <>
              <progress
                value={d.total - d.free}
                max={d.total}
                aria-label="显存占用"
              />
              <small>
                已用 {gib(d.total - d.free)} / {gib(d.total)} GiB　可用{" "}
                {gib(d.free)} GiB
              </small>
            </>
          )}
        </div>
        <div>
          GPU 调度服务 ·{" "}
          {state.worker ? "在线" : state.standby ? "待机" : "未就绪"}
          <small>Whisper CPU 服务 · {state.cpu ? "在线" : "离线"}</small>
          <small>
            执行中　转写 {state.running[0]}　摘要 {state.running[1]}
          </small>
        </div>
      </div>
      <fieldset disabled={saving}>
        <div className="line">
          <div>
            <b>允许使用 GPU</b>
            <small>
              关闭后保留调度服务，暂停 Paraformer。其他未禁用模型改用 CPU。
            </small>
          </div>
          <button
            className="power"
            role="switch"
            aria-label="允许使用 GPU"
            aria-checked={cfg.gpu}
            onClick={() => change({ gpu: !cfg.gpu })}
          >
            <Power />
            {cfg.gpu ? "开启" : "关闭"}
          </button>
        </div>
        {cfg.gpu && (
          <div className="line">
            <div>
              <b>自动模式策略</b>
              <small>
                {cfg.priority === "auto"
                  ? "显卡忙时可由 CPU 接手。"
                  : "显存足够时等待显卡，显存不足或离线时使用 CPU。"}
              </small>
            </div>
            <select
              aria-label="自动模式策略"
              value={cfg.priority}
              onChange={(e) =>
                change({ priority: e.target.value as Policy["priority"] })
              }
            >
              <option value="auto">智能分流</option>
              <option value="prefer">GPU 优先</option>
            </select>
          </div>
        )}
        {(Object.keys(names) as (keyof typeof names)[]).map((k) => {
          const selected = cfg[k];
          const effective =
            selected === "off"
              ? "禁用"
              : !cfg.gpu
                ? k === "paraformer"
                  ? "暂停"
                  : "CPU"
                : selected === "cpu"
                  ? "CPU"
                  : state.routes.includes(k)
                    ? "GPU 可用"
                    : selected === "gpu"
                      ? "等待 GPU"
                      : "自动分配";
          return (
            <div className="line" key={k}>
              <div>
                <b>{names[k]}</b>
                <small>
                  {k === "qwen" ? "摘要与校正" : "音视频转写"} · {effective}
                </small>
              </div>
              <select
                aria-label={names[k]}
                value={selected}
                onChange={(e) => change({ [k]: e.target.value })}
              >
                {(Object.keys(options) as Mode[])
                  .filter(
                    (m) => k !== "paraformer" || m === "gpu" || m === "off",
                  )
                  .map((m) => (
                    <option key={m} value={m}>
                      {options[m]}
                    </option>
                  ))}
              </select>
            </div>
          );
        })}
        <small>
          总开关优先于单个模型的设置。仅 GPU
          模式不会自动回退，显卡不可用时将暂停接收相应任务。切换不会解除设备隔离。
        </small>
        <div className="computeActions">
          <button
            disabled={!draft}
            onClick={() => {
              edit(undefined);
              say("");
            }}
          >
            撤销修改
          </button>
          <button
            className="primary"
            disabled={!draft || !!error}
            onClick={apply}
          >
            <Save />
            {saving ? "保存中…" : "保存设置"}
          </button>
        </div>
      </fieldset>
      {notice && <p role="status">{notice}</p>}
    </section>
  );
}
