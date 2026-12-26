import React, { useState, useEffect } from "react";
import { createRoot } from "react-dom/client";
import {
  AudioLines,
  Cpu,
  UsersRound,
  Ticket,
  Layers,
  RefreshCw,
  LogOut,
  Search,
} from "lucide-react";
import "./style.css";
import Compute from "./Compute";

type Data = {
  users: [string, string, string, number, number, number, number][];
  tasks: [string, string, string, number, string, string, string, string | null, boolean, boolean][];
  codes: [string, number, number, string | null, string | null][];
};
const tabs = ["用户管理", "任务管理", "额度码", "模型与算力"];
const status: Record<string, string> = {
  active: "正常",
  disabled: "已禁用",
  queued: "排队中",
  running: "进行中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  pending: "待验证",
  skipped: "跳过",
  unverified: "未验证",
};
type Detail = {
  title: string | null;
  url: string | null;
  documents: [string,string,string][];
  segments: [number,number,string][];
};
function renderBody(kind:string, text:string) {
  if(kind !== "summary") return text;
  try {
    const c = JSON.parse(text);
    return [c.overview,c.details,c.idea,...(c.points || []),c.conclusion,c.corrected].filter(Boolean).join("\n\n") || text;
  } catch {return text}
}
function stamp(ms:number) {
  return [Math.floor(ms/3600000),Math.floor(ms/60000)%60,Math.floor(ms/1000)%60].map(n=>String(n).padStart(2,"0")).join(":")
}
let token = "";
function App() {
  const [data, set] = useState<Data>(),
    [query, search] = useState(""),
    [tab, go] = useState(0),
    [busy, lock] = useState(false),
    [error, fail] = useState(""),
    [code, show] = useState(""),
    [edit, select] = useState<Data["users"][number]>();
  const [detail, view] = useState<Detail>();
  async function inspect(id:string) {
    lock(true);
    fail("");
    const session = token;
    try {
      const result = await request("content/"+id);
      if (session && session === token) view(result);
    } catch (e) {fail((e as Error).message)}
    finally {lock(false)}
  }
  function clear() {
    view(undefined);
    token = "";
    set(undefined);
    show("");
    select(undefined);
    search("");
    go(0);
  }
  useEffect(() => {
    if (!data) return;
    const timer = setTimeout(clear, Math.max(0, expires - Date.now()));
    return () => clearTimeout(timer);
  }, [data]);
  async function request(path: string, body?: object) {
    const r = await fetch("/api/" + path, {
      method: body ? "POST" : "GET",
      credentials: "omit",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer " + token,
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (r.status === 401) {
      clear();
      throw Error("管理密钥不正确或会话已过期");
    }
    if (!r.ok)
      throw Error(
        r.status === 409 && path === "compute" ? "该模型还有等待处理的任务，请待队列清空后再切换。" : r.status === 429
          ? "请求过于频繁，请稍后登录"
          : "操作未完成，请核对状态、额度和数据库连接",
      );
    return r.json();
  }
  async function run(action = "", payload: object = {}, prompt = "") {
    if (busy || (prompt && !confirm(prompt))) return;
    lock(true);
    fail("");
    try {
      if (action === "login") {
        token = (await request("login", {})).token;
        expires = Date.now() + 1800000;
      } else if (action) {
        const result = await request("change", { action, ...payload });
        if (action === "signout") {
          clear();
          return;
        }
        show(result.code || "");
        select(undefined);
      }
      const fresh = await request("data");
      if (token) set(fresh);
    } catch (e) {
      fail((e as Error).message);
    } finally {
      lock(false);
    }
  }
  const alert = error && <p role="alert">{error}</p>;
  const brand = (
    <b className="brand">
      <AudioLines />
      LocalClipScribe
    </b>
  );
  if (!data)
    return (
      <main className="login">
        {brand}
        <h1>管理中心</h1>
        <p>仅限本机管理员 · 登录有效期 30 分钟</p>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            token = String(new FormData(e.currentTarget).get("key")).trim();
            e.currentTarget.reset();
            void run("login");
          }}
        >
          <label>
            管理密钥
            <input
              autoComplete="off"
              type="password"
              name="key"
              required
              placeholder="粘贴本机管理密钥"
            />
          </label>
          <small>
            在资源管理器打开 %LOCALAPPDATA%\LocalClipScribeWeb，读取
            admin-key.txt。
          </small>
          <button className="primary" disabled={busy}>
            登录管理中心
          </button>
          {alert}
        </form>
      </main>
    );
  const match = (...s: unknown[]) =>
    s.join(" ").toLowerCase().includes(query.trim().toLowerCase());
  const metrics = [
    data.users.filter((u) => u[2] === "active").length,
    data.tasks.filter((t) => ["queued", "running"].includes(t[2])).length,
    data.codes.filter((c) => !c[3]).length,
  ];
  const rows = [
    data.users.filter((u) => match(u[1], u[0], status[u[2]])),
    data.tasks.filter((t) => match(t[1], t[0], t[4], status[t[2]], t[7] || "")),
    data.codes.filter((c) => match(c[0].slice(0, 12), c[3] ?? "未兑换")),
  ] as const;
  function fields(m: number, s: number, storage?: number) {
    return (
      <>
        <label>
          转写分钟
          <input
            name="minutes"
            type="number"
            required
            min="0"
            max="1440"
            defaultValue={m}
          />
        </label>
        <label>
          摘要次数
          <input
            name="summaries"
            required
            type="number"
            min="0"
            max="500"
            defaultValue={s}
          />
        </label>
        {storage != null && (
          <label>
            存储 MiB
            <input
              name="storage"
              required
              type="number"
              min="0"
              max="102400"
              defaultValue={storage}
            />
          </label>
        )}
      </>
    );
  }
  function values(el: HTMLFormElement) {
    const f = new FormData(el);
    return {
      minutes: Number(f.get("minutes")),
      summaries: Number(f.get("summaries")),
      storage: Number(f.get("storage")),
    };
  }
  return (
    <>
      <header>
        {brand}
        <span>本机管理</span>
        <button disabled={busy} onClick={() => run("signout")}>
          <LogOut />
          退出
        </button>
      </header>
      <main>
        <div className="line">
          <h1>管理中心</h1>
          <button disabled={busy} onClick={() => run()}>
            <RefreshCw />
            刷新
          </button>
        </div>
        <nav>
          {[UsersRound, Layers, Ticket, Cpu].map((Icon, i) => (
            <button
              key={i}
              aria-pressed={tab === i}
              onClick={() => {
                go(i);
                search("");
                select(undefined);
                show("");
                fail("");
              }}
            >
              <Icon />
              <b>{tabs[i]}</b>
              <strong>{i === 3 ? "GPU / CPU" : metrics[i]}</strong>
              <small>{["正常用户", "近期进行中", "未兑换", "调度与运行状态"][i]}</small>
            </button>
          ))}
        </nav>
        {alert}
        {edit && (
          <form
            key={edit[0]}
            onSubmit={(e) => {
              e.preventDefault();
              run(
                "limits",
                { id: edit[0], ...values(e.currentTarget) },
                "确认更新 " + edit[1] + " 的每日额度和存储上限？",
              );
            }}
          >
            <b>{edit[1]}</b>
            {fields(edit[3], edit[4], edit[5])}
            <button disabled={busy} className="primary">
              保存额度
            </button>
            <button type="button" onClick={() => select(undefined)}>
              取消
            </button>
          </form>
        )}
        {tab === 2 && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              run("issue", values(e.currentTarget));
            }}
          >
            <b>生成当日加额码</b>
            {fields(60, 5)}
            <button disabled={busy} className="primary">
              生成额度码
            </button>
            {code && (
              <label>
                仅显示一次，请立即复制
                <input
                  readOnly
                  onFocus={(e) => e.target.select()}
                  value={code}
                />
              </label>
            )}
          </form>
        )}
        {tab === 3 ? <Compute request={request} /> : <section>
          <div className="line">
            <h2>
              {tabs[tab]} · {rows[tab].length}
              {tab === 1 ? "（含用户已移除任务）" : ""}
            </h2>
            <label className="search">
              <Search />
              <input
                placeholder="搜索邮箱、编号或状态"
                value={query}
                onChange={(e) => search(e.target.value)}
              />
            </label>
          </div>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  {[
                    [
                      "邮箱",
                      "状态",
                      "分钟 / 日",
                      "摘要 / 日",
                      "存储 MiB",
                      "操作",
                    ],
                    ["邮箱", "创建时间", "模型", "进度", "状态", "操作"],
                    ["额度码指纹", "分钟", "次数", "兑换邮箱", "日期", "操作"],
                  ][tab].map((v) => (
                    <th key={v}>{v}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {tab === 0
                  ? rows[0].map((u) => (
                      <tr key={u[0]}>
                        <td>{u[1]}</td>
                        <td>{status[u[2]] || u[2]}</td>
                        <td>{u[3]}</td>
                        <td>{u[4]}</td>
                        <td>
                          {Number(u[6]).toFixed(1)} / {u[5]}
                        </td>
                        <td>
                          <button onClick={() => select(u)}>调整额度</button>
                          {["active", "disabled"].includes(u[2]) && (
                            <button
                              disabled={busy}
                              onClick={() =>
                                run(
                                  u[2] === "active" ? "disable" : "enable",
                                  { id: u[0] },
                                  (u[2] === "active"
                                    ? "禁用并注销全部会话"
                                    : "重新启用") +
                                    " · " +
                                    u[1] +
                                    "？",
                                )
                              }
                            >
                              {u[2] === "active" ? "禁用" : "启用"}
                            </button>
                          )}
                        </td>
                      </tr>
                    ))
                  : tab === 1
                    ? rows[1].map(
                        ([id, email, state, progress, model, , date, title, hidden, hasContent]) => (
                          <tr key={id}>
                            <td>
                              {title || "未命名任务"}
                              <small>{email} · {id.slice(0, 8)}</small>
                              {hidden && <small>用户列表已移除</small>}
                            </td>
                            <td>{date}</td>
                            <td>{model || "文本"}</td>
                            <td>{progress}%</td>
                            <td>{status[state] || state}</td>
                            <td>
                              {hasContent && <button disabled={busy} onClick={()=>inspect(id)}>查看内容</button>}
                              {hasContent && !["queued","running"].includes(state) && <button className="purge" disabled={busy}
                                onClick={()=>run("purge",{id},"永久删除 "+email+" 的「"+(title || id)+"」的正文、字幕、校正、摘要及分片？无法撤销。保留任务记录和额度账本，媒体按原期限回收。")}>永久删除内容</button>}
                              {["queued", "running"].includes(state) && (
                                <button
                                  disabled={busy}
                                  onClick={() =>
                                    run(
                                      "cancel",
                                      { id },
                                      "确认取消 " +
                                        email +
                                        " 的任务 " +
                                        id.slice(0, 8) +
                                        "？",
                                    )
                                  }
                                >
                                  取消任务
                                </button>
                              )}
                            </td>
                          </tr>
                        ),
                      )
                    : rows[2].map(([id, m, s, email, date]) => (
                        <tr key={id}>
                          <td>{id.slice(0, 12)}</td>
                          <td>{m}</td>
                          <td>{s}</td>
                          <td>{email || "未兑换"}</td>
                          <td>{date || "—"}</td>
                          <td>
                            {!email && (
                              <button
                                disabled={busy}
                                onClick={() =>
                                  run(
                                    "revoke",
                                    { id },
                                    "作废该未兑换的额度码？",
                                  )
                                }
                              >
                                作废
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
              </tbody>
            </table>
          </div>
          {!rows[tab].length && <p>没有匹配的记录</p>}
        </section>}
        {detail && <dialog className="contentDialog" ref={node=>{if(node && !node.open) node.showModal()}} onClose={()=>view(undefined)}>
          <button onClick={()=>view(undefined)}>关闭</button>
          <h2>{detail.title || "任务内容"}</h2>
          {detail.url && <p>{detail.url}</p>}
          {detail.documents.map(([id,kind,body])=><details key={id} open>
            <summary>{kind==="raw"?"原始正文":kind==="summary"?"整理与总结":"文稿 · "+kind}</summary>
            <pre>{renderBody(kind,body)}</pre>
          </details>)}
          {!!detail.segments.length && <details><summary>字幕 · {detail.segments.length} 条</summary>
            <pre>{detail.segments.map(([a,b,t])=>"["+stamp(a)+"–"+stamp(b)+"] "+t).join("\n")}</pre></details>}
        </dialog>}
      </main>
    </>
  );
}
let expires = 0;
createRoot(document.getElementById("root")!).render(<App />);
