import { useEffect, useState } from "react";

export function isEpisode(url: string) {
  return /^https:\/\/(?:(?:www|m)\.)?bilibili\.com\/bangumi\/play\/ep[1-9]\d{0,14}\/?(?:[?#]|$)/i.test(
    url,
  );
}

type Result = { state: string; matrix?: string[] };

async function auth(action: string): Promise<Result> {
  const r = await fetch("/api/v1/public-media", {
    method: "POST",
    cache: "no-store",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind: "bili-login", action }),
  });
  if (r.status === 401) window.dispatchEvent(new Event("expired"));
  if (!r.ok)
    throw Error(
      r.status === 429
        ? "操作太频繁，请稍后再试。"
        : "暂时无法连接 B 站，请稍后重试。",
    );
  return r.json();
}

export function BiliLogin({ download }: { download?: () => Promise<void> }) {
  const [saving, save] = useState(false);
  const [qr, setQr] = useState<string[]>([]);
  const [state, set] = useState("loading");
  const [error, fail] = useState("");
  async function change(action: string) {
    set("loading");
    fail("");
    setQr([]);
    try {
      const result = await auth(action);
      setQr(result.matrix || []);
      set(result.state);
    } catch (e) {
      fail((e as Error).message);
      set("off");
    }
  }
  useEffect(() => {
    void change("status");
  }, []);
  useEffect(() => {
    if (!qr.length) return;
    let stopped = false;
    let timer: number;
    async function poll() {
      try {
        const result = await auth("poll");
        if (stopped) return;
        set(result.state);
        if (["waiting", "confirm"].includes(result.state))
          timer = window.setTimeout(poll, 3000);
        else setQr([]);
      } catch (e) {
        if (!stopped) {
          setQr([]);
          set("off");
          fail((e as Error).message);
        }
      }
    }
    timer = window.setTimeout(poll, 3000);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [qr]);
  return (
    <section className="verifySource">
      <strong>哔哩哔哩 · 番剧授权</strong>
      <p>
        仅下载你有权保存的完整音轨。扫码将登录 B
        站网页版，登录会话暂存在转写电脑内存，仅当前网站会话可用，最长 30
        分钟。仅在信任该电脑时扫码。
      </p>
      {qr.length > 0 && (
        <div style={{ textAlign: "center" }}>
          <svg
            role="img"
            aria-label="B 站登录二维码"
            width="216"
            style={{ maxWidth: "100%" }}
            viewBox={"0 0 " + qr.length + " " + qr.length}
            shapeRendering="crispEdges"
          >
            <rect width="100%" height="100%" fill="white" />
            <path
              fill="black"
              d={qr
                .map((row, y) =>
                  row
                    .split("")
                    .map((cell, x) =>
                      cell === "1" ? "M" + x + " " + y + "h1v1h-1z" : "",
                    )
                    .join(""),
                )
                .join("")}
            />
          </svg>
          <p>
            {state === "confirm"
              ? "已扫码，请在手机确认登录"
              : "请用哔哩哔哩 App 扫码，仅扫描本人发起的二维码"}
          </p>
        </div>
      )}
      {state === "ready" && (
        <p>已授权，可点击「开始转写」。会员播放权限不保证可下载。</p>
      )}
      {state === "expired" && <p>二维码已过期，请重新扫码。</p>}
      {error && <p role="alert">{error}</p>}
      {state === "ready" && download && (
        <button
          className="outline"
          disabled={saving}
          onClick={async () => {
            save(true);
            fail("");
            try {
              await download();
            } catch (e) {
              fail((e as Error).message);
            } finally {
              save(false);
            }
          }}
        >
          {saving ? "正在提取音频…" : "下载本集音频"}
        </button>
      )}
      <button
        className="outline"
        disabled={state === "loading"}
        onClick={() =>
          change(state === "ready" || qr.length ? "unlink" : "start")
        }
      >
        {state === "ready"
          ? "解除本次授权"
          : qr.length
            ? "取消扫码"
            : "扫码登录 B 站"}
      </button>
    </section>
  );
}
