import { BiliLogin, isEpisode } from "./BiliLogin";
import { TabRecorder } from "./TabRecorder";
import { useEffect, useRef, useState } from "react";
import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import {
  Trophy,
  Link2,
  LayoutGrid,
  History,
  UserRound,
  LogOut,
  FileText,
  FileAudio,
  ArrowUpFromLine,
  ArrowRight,
  ChevronRight,
  ArrowLeft,
  Info,
  FolderOpen,
  X,
  ShieldCheck,
} from "lucide-react";
import { cache, api, useFeatures, upload, type User, type Job } from "./api";
import { Reader } from "./Reader";
import { Brand } from "./Auth";
import { ProgressBar, PackageButton } from "./ui/Jade";

const stateNames = {
  queued: "排队中",
  running: "处理中",
  failed: "处理失败",
  cancelled: "已取消",
  completed: "已完成",
};
function active(j: Job) {
  return j.state === "queued" || j.state === "running";
}
function date(s: string) {
  return new Date(s).toLocaleString("zh-CN", {
    hour12: false,
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}
function tracking(j: Job) {
  return active(j) || (j.state === "completed" && ["pending","running"].includes(j.summary_state ?? ""));
}
function Status({ job }: { job: Job }) {
  const badge = job.state !== "completed" ? job.state
    : tracking(job) ? "running" : job.summary_state === "failed" ? "failed" : "completed";
  return (
    <span className={"badge " + badge}>
      {job.state === "running"
        ? job.cancel_requested_at
          ? "正在取消"
          : (job.source_type === "text" ? "处理中" : "转写中") +
            " " +
            job.progress +
            "%"
        : job.state === "completed" && job.summary_state === "pending" ? "摘要排队中"
        : job.state === "completed" && job.summary_state === "running" ? "摘要生成中"
        : job.state === "completed" && job.summary_state === "failed" ? "摘要失败"
        : job.state === "completed" && job.summary_state === "completed" ? "已整理"
        : stateNames[job.state]}
    </span>
  );
}
function invalidate() {
  cache.removeQueries({ queryKey: ["jobs"], type: "inactive" });
  for (const key of ["quota", "jobs", "job"])
    void cache.invalidateQueries({ queryKey: [key] });
}
function Redeem() {
  const [code, set] = useState("");
  const redeem = useMutation({
    mutationFn: () => api("/jobs/redeem", { code: code.trim() }),
    onSuccess: () => {
      set("");
      invalidate();
    },
  });
  return (
    <details style={{ marginBlock: 12 }}>
      <summary>兑换额度码</summary>
      <p>向管理员领取一次性额度码，新增额度当日有效。</p>
      <input
        aria-label="额度码"
        value={code}
        onChange={(e) => {
          set(e.target.value);
          redeem.reset();
        }}
        maxLength={80}
        disabled={redeem.isPending}
      />
      <button
        className="outline"
        disabled={!code.trim() || redeem.isPending}
        onClick={() => redeem.mutate()}
      >
        立即兑换
      </button>
      {redeem.isSuccess && <p role="status">兑换成功，当日额度已增加。</p>}
      {redeem.error && (
        <p role="alert">兑换失败，请检查额度码是否已使用或稍后重试。</p>
      )}
    </details>
  );
}
function Composer({ full }: { full: boolean }) {
  const f = useFeatures().data;
  const [chosen, pickEngine] = useState<"whisper" | "paraformer">();
  const engine = chosen ?? f?.asr_engine ?? "paraformer";
  const online = f?.asr_engines?.[engine] ?? f?.asr;
  const engineName =
    engine === "whisper"
      ? f?.gpu_routes?.includes("whisper")
        ? "Whisper · GPU 优先"
        : "Whisper CPU"
      : "Paraformer GPU";
  const [fresh, setFresh] = useState(false);
  const [url, changeUrl] = useState("");
  const urls = [
    ...new Set(
      (url.match(/https?:\/\/[^\s"'<>，。！？、）】]+/gi) ?? []).map((v) =>
        v.replace(/^http:\/\//i, "https://"),
      ),
    ),
  ];
  const [files, setFiles] = useState<File[]>([]);
  function isShared(sourceUrl: string) {
    return /^https:\/\/(?:[\w-]+\.)*(?:douyin\.com|iesdouyin\.com|xiaohongshu\.com|xhslink\.com|xhslink\.cn|weixin\.qq\.com|youtube\.com|youtu\.be|tiktok\.com)\//i.test(
      sourceUrl,
    );
  }
  const [importSource, setImportSource] = useState("");
  const isSubtitle = (file: File) => /\.(srt|vtt)$/i.test(file.name);
  function platformPage(url: string) {
    try {
      const u = new URL(url);
      return (
        u.protocol === "https:" &&
        !u.username &&
        !u.password &&
        !u.port &&
        /^(?:[\w-]+\.)*(?:bilibili\.com|b23\.tv|douyin\.com|iesdouyin\.com|xiaohongshu\.com|xhslink\.com|xhslink\.cn|weixin\.qq\.com|youtube\.com|youtu\.be|tiktok\.com)$/.test(
          u.hostname,
        )
      );
    } catch {
      return false;
    }
  }
  const [youtube, setYoutube] = useState<
    Record<string, { title: string; seconds: number }>
  >({});
  const [youtubeFiles, setYoutubeFiles] = useState<Record<string, File>>({});
  const [captureLink, setCaptureLink] = useState("");
  const [autoEnd, setAutoEnd] = useState(true);

  const [stage, showStage] = useState("");
  async function getMedia(
    sourceUrl: string,
    action: "audio" | "subtitles" | "track",
    signal?: AbortSignal,
  ) {
    const shared = isShared(sourceUrl);
    const send = () =>
      fetch("/api/v1/public-media", {
        method: "POST",
        signal,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: sourceUrl,
          kind: action, fresh,
        }),
      });
    let res = await send();
    for (const ms of [1200, 2500]) {
      if (res.status !== 503) break;
      showStage("下载通道忙，正在重新排队…");
      await new Promise((resolve) => setTimeout(resolve, ms));
      signal?.throwIfAborted();
      res = await send();
    }
    if (res.status === 401) {
      window.dispatchEvent(new Event("expired"));
      throw Error("请重新登录");
    }
    if (action === "track" && (res.status === 422 || res.status === 502))
      return null;
    if (res.status === 503) throw Error("下载通道繁忙，请稍后重试本项。");
    if (res.status === 403 && new URL(sourceUrl).hostname === "weixin.qq.com")
      throw Error(
        "请在本机运行 login-yuanbao.cmd，使用当前网站账户绑定腾讯元宝，再重试。",
      );
    if (res.status === 422) {
      const reason = (await res.json().catch(() => null))?.detail;
      const errors: Record<string, string> = {
        "bili login": "请先用哔哩哔哩 App 扫码授权，再开始转写。",
        "bili expired": "B 站授权已失效，请重新扫码。",
        "bili unavailable": "B 站暂时无法返回授权信息，请稍后重试。",
        "bili restricted download": "B 站未开放本集下载。能在线播放不代表允许下载，请改用有权使用的本地文件。",
        "bili restricted preview": "B 站仅返回试看版本，请核对扫码账号的本集观看权益。",
        "bili restricted drm": "本集受 DRM 保护，无法提取音频。",
        "bili episode missing": "B 站返回的分集列表中找不到这一集，请核对链接。",
        "bili no full track": "B 站没有返回时长匹配的完整音轨。",
        "bili audio failed": "已获取音轨地址，但音频下载或校验失败，请稍后重试。",
        "bili restricted": "B 站未提供获准下载的完整音轨。请检查会员权益、试看或版权限制。",
        "media too large": "媒体文件超过 2 GiB，请裁剪后上传。",
        "media too long": "视频或音频超过 120 分钟，请分段上传。",
        "media disk full": "转写电脑临时空间不足，请释放磁盘空间后重试。",
        "media timeout": "媒体下载或提取超时，请稍后重试。",
        "media incomplete": "媒体下载不完整，请重新提交。",
        "media conversion failed": "无法提取音频，请检查媒体是否含有可播放的音轨。",
      };
      if (isEpisode(sourceUrl) && [
        "bili restricted download", "bili restricted preview",
        "bili no full track", "bili audio failed",
      ].includes(reason)) {
        const caption = urls.length === 1 ? url.match(/【([^】]+)】/)?.[1] : "";
        setYoutube(prev => ({ ...prev, [sourceUrl]: {
          title: caption || "B 站番剧 " + new URL(sourceUrl).pathname.split("/").filter(Boolean).pop(),
          seconds: 0,
        }}));
      }
      if (Object.hasOwn(errors, reason)) throw Error(errors[reason]);
      if (
        reason === "youtube login required" ||
        (reason === "platform denied media" &&
          /^(?:www\.|m\.)?(?:youtube\.com|youtu\.be)$/.test(
            new URL(sourceUrl).hostname,
          ))
      ) {
        const hint = {
          title: decodeURIComponent(res.headers.get("X-Video-Title") || ""),
          seconds: Number(res.headers.get("X-Video-Seconds")) || 0,
        };
        setYoutube((prev) => ({ ...prev, [sourceUrl]: hint }));
        throw Error(
          reason === "youtube login required"
            ? "YouTube 要求本人登录验证，请使用上方浏览器接入"
            : "YouTube 拒绝直接下载，请使用上方浏览器接入",
        );
      }
      if (reason === "platform denied media")
        throw Error("平台要求验证或拒绝下载，请打开原网站并导入授权文件。");
    }
    if (res.status === 502)
      throw Error("平台连接被重置，请检查本机网络或上传本地视频。");
    if (
      action === "audio" &&
      res.status === 422 &&
      shared &&
      new URL(sourceUrl).hostname.endsWith("weixin.qq.com")
    )
      throw Error(
        "微信视频号未提供可下载的公开视频，请使用有权保存的本地视频。",
      );

    if (!res.ok)
      throw Error(
        res.status === 429
          ? "请求频繁，请稍后再试。"
          : shared
            ? "未取得可公开下载的视频。若需登录或分享已失效，请保存后从「音视频上传」导入。"
            : "链接不可用、文件超限或没有公开轨道。请改用直链或上传。",
      );
    const ext = res.headers.get("X-Media-Extension");
    if (!ext) throw Error("下载被浏览器中断，请重试。");
    return {
      ext,
      videoTitle: decodeURIComponent(res.headers.get("X-Video-Title") || ""),
      data: await res.blob(),
    };
  }
  const [auto, setAuto] = useState(true);
  const [heading, setHeading] = useState("");
  const [tab, mode] = useState("视频链接"),
    textMode = tab === "纯文本整理",
    linked = tab === "视频链接",
    [file, select] = useState<File>(),
    [body, write] = useState(""),
    [title, name] = useState("");
  const [percent, set] = useState(0),
    [over, hover] = useState(false);
  type Submission = { key: string; asset: string; title?: string };
  const abort = useRef<AbortController | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      abort.current?.abort();
    };
  }, []);
  const count = linked ? urls.length : textMode ? 1 : files.length;
  const [position, setPosition] = useState(0);
  const completed = useRef(new Map<number, Job>());
  const entries = useRef(new Map<number, Submission>());
  async function submit(i: number) {
    const sourceUrl = urls[i] || "",
      shared = isShared(sourceUrl),
      file = linked ? youtubeFiles[sourceUrl] : files[i];
    const item = entries.current.get(i) ?? {
      key: crypto.randomUUID(),
      asset: "",
    };
    entries.current.set(i, item);
    let videoTitle =
      item.title ??
      (linked && file ? youtube[sourceUrl]?.title || file.name : "");
    let media = file;
    let track:
      | { source_type: string; source_text: string; subtitle_format: string }
      | undefined;
    if (!textMode && file && isSubtitle(file)) {
      if (file.size > 400000) throw Error("字幕文件过大，最多 10 万字符");
      const text = await file.text();
      if (!text.trim() || text.length > 100000)
        throw Error("字幕为空或超过 10 万字符");
      track = {
        source_type: "text",
        source_text: text,
        subtitle_format: file.name.toLowerCase().endsWith(".srt")
          ? "srt"
          : "vtt",
      };
    }
    if (linked && !file && !item.asset) {
      abort.current = new AbortController();
      const signal = abort.current.signal;
      showStage("正在查找公开字幕…");
      const sub =
        fresh || isEpisode(sourceUrl) || (shared &&
        !/(?:youtube\.com|youtu\.be|tiktok\.com)$/i.test(
          new URL(sourceUrl).hostname,
        ))
          ? null
          : await getMedia(sourceUrl, "track", signal);
      if (sub) {
        videoTitle = sub.videoTitle;
        track = {
          source_type: "text",
          source_text: await sub.data.text(),
          subtitle_format: sub.ext,
        };
        showStage("正在导入字幕…");
      } else {
        if (!online) throw Error("没有可用字幕，转写引擎暂时离线。");
        showStage(shared ? "正在解析公开视频…" : "没有可用字幕，正在下载音频…");
        const audio = await getMedia(sourceUrl, "audio", signal);
        if (!audio) throw Error("无法下载音频");
        const mime: Record<string, string> = {
          mp4: "video/mp4",
          wav: "audio/wav",
          m4a: "audio/mp4",
          mp3: "audio/mpeg",
          flac: "audio/flac",
          ogg: "audio/ogg",
          opus: "audio/ogg",
        };
        if (!mime[audio.ext]) throw Error("此格式仅支持下载。");
        item.title = videoTitle = audio.videoTitle;
        media = new File([audio.data], (isEpisode(sourceUrl) ? "private-episode." : fresh ? "fresh-media." : "linked-media.") + audio.ext, {
          type: mime[audio.ext],
        });
      }
      signal.throwIfAborted();
    }
    if (!textMode && !track && media && !item.asset) {
      showStage("正在提交音频…");
      abort.current = new AbortController();
      item.asset = await upload(media, set, abort.current.signal, engine);
      if (abort.current.signal.aborted) throw new Error("已停止上传");
    }
    const source =
      track ??
      (textMode
        ? { source_type: "text", source_text: body }
        : {
            source_type: "upload",
            asset_id: item.asset,
            asr_engine: engine,
          });
    return api<Job>(
      "/jobs",
      {
        ...source,
        video_link: linked
          ? sourceUrl
          : (!textMode && importSource) || undefined,
        auto_local: auto && f?.summary === "local",
        summary_title: heading.trim(),
        title: (
          title.trim() ||
          videoTitle ||
          (linked
            ? (track ? "字幕 · " : "转写 · ") +
              (new URL(sourceUrl).pathname.split("/").filter(Boolean).pop() ||
                "链接")
            : textMode
              ? body.trim().split("\n")[0].slice(0, 45)
              : file?.name)
        )?.slice(0, 300),
      },
      item.key,
    );
  }
  const create = useMutation({
    mutationFn: async () => {
      const errors: string[] = [];
      for (let i = 0; i < count; i++) {
        if (!alive.current) break;
        if (completed.current.has(i)) continue;
        setPosition(i + 1);
        set(0);
        try {
          completed.current.set(i, await submit(i));
          invalidate();
        } catch (e) {
          errors.push(
            i + 1 + " · " + (e instanceof Error ? e.message : "提交失败"),
          );
          if (abort.current?.signal.aborted) break;
        }
      }
      if (errors.length)
        throw Error(
          errors.join(" / ").replace(/[。！]+$/, "") +
            (count > 1 ? "。再次提交只重试未成功项。" : "。"),
        );
      return completed.current.get(0);
    },
    onSuccess: (job) => {
      invalidate();
      if (alive.current && job)
        location.hash = count > 1 ? "jobs" : "job/" + job.id;
    },
    onError: invalidate,
  });
  const [recording, lockRecording] = useState(false);
  const busy = create.isPending || recording;
  function reset() {
    entries.current.clear();
    completed.current.clear();
    create.reset();

    showStage("");
    set(0);
  }
  function choose(f?: File, ...rest: File[]) {
    setImportSource("");
    setFiles(f ? [f, ...rest] : []);
    reset();
    select(f);
  }
  const invalid = files.some(
    (file) => !file.size || file.size > (f?.megabytes ?? 500) * 1024 ** 2,
  );
  const subtitlesOnly =
    !linked && !textMode && files.length > 0 && files.every(isSubtitle);
  const waiting = urls.filter(
    (u, i) => youtube[u] && !completed.current.has(i),
  );
  const activeLink = waiting.includes(captureLink)
    ? captureLink
    : waiting[0] || "";
  const hint = youtube[activeLink];
  const platformName = isEpisode(activeLink) ? "B 站番剧" : "YouTube";
  function pair(link: string, media: File) {
    entries.current.delete(urls.indexOf(link));
    setYoutubeFiles((prev) => ({ ...prev, [link]: media }));
    create.reset();
  }
  const blocked =
    busy ||
    full ||
    !count ||
    count > 5 ||
    (!linked && !textMode && !online && !subtitlesOnly) ||
    (linked ? !url.trim() : textMode ? !body.trim() : !file || !!invalid);
  return (
    <section className="panel composer">
      <div className="tabs">
        {["视频链接", "音视频上传", "纯文本整理"].map((t) => (
          <button
            key={String(t)}
            disabled={busy}
            className={tab === t ? "chosen" : ""}
            onClick={() => {
              if (t === tab) return;
              mode(t);
              setAuto(t === "视频链接");
              reset();
            }}
          >
            {t === "视频链接" ? (
              <Link2 />
            ) : t === "纯文本整理" ? (
              <FileText />
            ) : (
              <FileAudio />
            )}
            {t}
          </button>
        ))}
      </div>
      {linked && (
        <div className="linkSource">
          <label className="line"><input type="checkbox" checked={fresh} disabled={busy}
            onChange={e => {setFresh(e.target.checked); reset();}} />
            重新识别人声（跳过字幕和缓存，消耗转写额度）
          </label>
          {urls.some((u) => u.startsWith("https://weixin.qq.com/sph/")) && (
            <small>
              若无公开媒体，提交后会将此视频号链接发送给已绑定的腾讯元宝和微信解析。
            </small>
          )}
          <label className="sourceField">
            视频链接
            <textarea
              rows={3}
              aria-label="公开媒体链接"
              value={url}
              placeholder="粘贴视频链接或分享文案，每次最多 5 条"
              disabled={busy}
              onChange={(e) => {
                setYoutube({});
                setYoutubeFiles({});
                setCaptureLink("");
                changeUrl(e.target.value);
                reset();
              }}
            />
          </label>
          {urls.length === 1 && isEpisode(urls[0]) && !hint && (
            <button type="button" className="outline" disabled={busy}
              onClick={() => setYoutube(prev => ({ ...prev, [urls[0]]: {
                title: url.match(/【([^】]+)】/)?.[1] || "B 站番剧 " + new URL(urls[0]).pathname.split("/").filter(Boolean).pop(),
                seconds: 0,
              }}))}>
              不下载，关联授权文件或录制标签页音频
            </button>
          )}
          {urls.some(isEpisode) && <BiliLogin download={urls.length === 1 && !busy ? async () => {
            const audio = await getMedia(urls[0], "audio");
            if (!audio) throw Error("未取得完整音轨");
            const link = document.createElement("a");
            link.href = URL.createObjectURL(audio.data);
            link.download = (audio.videoTitle || "番剧音频").replace(/[\\/:*?"<>|]/g, "_").slice(0,100) + ".m4a";
            link.click();
            window.setTimeout(()=>URL.revokeObjectURL(link.href), 60000);
          } : undefined} />}
          {hint && (
            <section className="verifySource ytConnect">
              <b>{platformName} · 浏览器接入</b>
              {waiting.length > 1 && (
                <select
                  aria-label="选择要验证的视频"
                  value={activeLink}
                  disabled={busy}
                  onChange={(e) => setCaptureLink(e.target.value)}
                >
                  {waiting.map((link) => (
                    <option key={link} value={link}>
                      第 {urls.indexOf(link) + 1} 项 ·{" "}
                      {youtube[link].title || link}
                    </option>
                  ))}
                </select>
              )}
              <strong>{hint.title || activeLink}</strong>
              <a target="_blank" rel="noopener noreferrer" href={activeLink}>
                1　打开{platformName}，登录并确认能完整播放 ↗
              </a>
              <small>
                在视频开始处暂停。回到这里，选择该标签页并勾选共享音频，再以正常速度播放。仅限有权录制的内容。播完点停止，再点「开始转写」。手机无法共享标签页音频时，请导入授权文件。
              </small>
              {hint.seconds > 0 && (
                <label>
                  <input
                    type="checkbox"
                    checked={autoEnd}
                    disabled={busy}
                    onChange={(e) => setAutoEnd(e.target.checked)}
                  />{" "}
                  从首次检测到声音起录制 {hint.seconds}{" "}
                  秒后停止（有广告或需要暂停时请取消）
                </label>
              )}
              <TabRecorder
                key={activeLink}
                disabled={create.isPending}
                active={recording}
                lock={lockRecording}
                secondsLimit={autoEnd ? hint.seconds : 0}
                youtube
                done={(audio) => pair(activeLink, audio)}
              />
              <label className="link">
                已有文件？选择该视频的音频、视频或字幕
                <input
                  type="file"
                  hidden
                  disabled={busy}
                  accept=".srt,.vtt,.mp4,.m4a,.mp3,.wav,.webm,.mov,.ogg,.flac,.mkv"
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file) pair(activeLink, file);
                    e.target.value = "";
                  }}
                />
              </label>
              {youtubeFiles[activeLink] && (
                <div>
                  <b>已关联 · {youtubeFiles[activeLink].name}</b>
                  {youtubeFiles[activeLink].type === "audio/wav" &&
                    youtubeFiles[activeLink].name.startsWith("标签页录音-") && (
                      <button
                        className="outline"
                        onClick={() => {
                          const el = document.createElement("a");
                          el.href = URL.createObjectURL(
                            youtubeFiles[activeLink],
                          );
                          el.download =
                            platformName + "-" +
                            (hint.title || Date.now().toString())
                              .replace(/[\\/:*?"<>|]/g, "_")
                              .slice(0, 65) +
                            ".wav";
                          el.click();
                          setTimeout(() => URL.revokeObjectURL(el.href), 30000);
                        }}
                      >
                        保存录音 WAV
                      </button>
                    )}
                  <small>
                    点击「开始转写」直接处理文件，保留视频链接，不再请求下载。
                  </small>
                  <button
                    className="link"
                    disabled={busy}
                    onClick={() => {
                      const copy = { ...youtubeFiles };
                      delete copy[activeLink];
                      setYoutubeFiles(copy);
                      entries.current.delete(urls.indexOf(activeLink));
                    }}
                  >
                    移除文件
                  </button>
                </div>
              )}
            </section>
          )}
          {create.error &&
            urls
              .filter((u) => !youtube[u] && platformPage(u))
              .some((link) => !completed.current.has(urls.indexOf(link))) && (
              <section className="verifySource">
                <b>平台验证与手动导入</b>
                <small>
                  在原网站完成登录或验证。本站不会读取浏览器登录信息。可导入平台允许保存的字幕、视频或音频，或选择下方录制标签页。
                </small>
                {urls.slice(0, 5).map(
                  (link, i) =>
                    !youtube[link] &&
                    platformPage(link) &&
                    !completed.current.has(i) && (
                      <div className="spread" key={link}>
                        <a
                          target="_blank"
                          rel="noopener noreferrer"
                          href={link}
                        >
                          打开第 {i + 1} 项 · {new URL(link).hostname} ↗
                        </a>
                        <label className="outline">
                          导入该项文件
                          <input
                            hidden
                            type="file"
                            disabled={busy}
                            accept=".srt,.vtt,.mp4,.m4a,.mp3,.wav,.webm,.mov,.ogg,.flac,.mkv"
                            onChange={(e) => {
                              const file = e.target.files?.[0];
                              if (file) {
                                choose(file);
                                setImportSource(link);
                                mode("音视频上传");
                              }
                            }}
                          />
                        </label>
                      </div>
                    ),
                )}
              </section>
            )}
          {!hint && (
            <TabRecorder
              disabled={create.isPending}
              active={recording}
              lock={lockRecording}
              done={(f) => {
                choose(f);
                if (urls.length === 1 && platformPage(urls[0]))
                  setImportSource(urls[0]);
                mode("音视频上传");
              }}
            />
          )}
          {create.isPending && (
            <p role="status">
              {stage} {percent > 0 ? percent + "%" : ""}
            </p>
          )}
        </div>
      )}
      <label className="sourceField">
        <span>
          任务标题 <small>选填</small>
        </span>
        <input
          className="titleinput"
          aria-label="任务标题"
          maxLength={300}
          disabled={busy}
          value={title}
          placeholder={linked ? "留空自动使用视频标题" : "为这次任务命名"}
          onChange={(e) => {
            name(e.target.value);
            reset();
          }}
        />
      </label>
      {!textMode && !subtitlesOnly && f?.asr_engines && (
        <div role="group" aria-label="转写引擎" className="engineChoice">
          <strong>转写引擎</strong>
          <div className="tabs">
            {(["whisper", "paraformer"] as const).map((k) => (
              <button
                key={k}
                aria-pressed={engine === k}
                className={engine === k ? "chosen" : ""}
                disabled={busy || !f.asr_engines?.[k]}
                onClick={() => {
                  pickEngine(k);
                  reset();
                }}
              >
                {k === "whisper"
                  ? f?.gpu_routes?.includes("whisper")
                    ? "Whisper · GPU 优先"
                    : "Whisper CPU"
                  : "Paraformer GPU"}
                {!f.asr_engines?.[k] ? " · 暂停" : ""}
              </button>
            ))}
          </div>
          {!f.asr_engines.paraformer && (
            <small>{f.asr_engines.whisper && !f.gpu_multi ? "GPU 未就绪，Whisper 使用 CPU。" : "Paraformer 暂不可用。"}</small>
          )}
        </div>
      )}
      {textMode ? (
        <div className="write">
          <textarea
            disabled={busy}
            maxLength={100000}
            value={body}
            aria-label="正文"
            onChange={(e) => {
              write(e.target.value);
              reset();
            }}
            placeholder="在这里粘贴或输入正文，保留原始段落…"
          />
          <small>{body.length.toLocaleString()} / 100,000</small>
        </div>
      ) : linked ? null : (
        <>
          <input
            type="file"
            multiple
            hidden
            ref={picker}
            accept=".srt,.vtt,.mp3,.m4a,.wav,.flac,.ogg,.mp4,.mov,.mkv,.webm"
            onChange={(e) => {
              choose(...Array.from(e.target.files ?? []));
              e.target.value = "";
            }}
          />
          <button
            disabled={busy}
            className={"drop " + (over ? "over" : "")}
            onDragOver={(e) => {
              e.preventDefault();
              hover(true);
            }}
            onDragLeave={() => hover(false)}
            onDrop={(e) => {
              e.preventDefault();
              hover(false);
              if (!busy) choose(...Array.from(e.dataTransfer.files));
            }}
            onClick={() => picker.current?.click()}
          >
            <span className="tile">
              {file ? <FileAudio /> : <ArrowUpFromLine />}
            </span>
            <strong>
              {files.length > 1
                ? files.length + " 个文件"
                : file
                  ? file.name
                  : "点击选择文件，或拖放到这里"}
            </strong>
            <small>
              {file
                ? (file.size / 1048576).toFixed(2) + " MB · 点击重新选择"
                : "SRT、VTT、MP3、WAV、MP4 等 · 单文件 ≤ " +
                  f?.megabytes +
                  " MiB · 最长 " +
                  (f?.seconds ?? 7200) / 60 +
                  " 分钟"}
            </small>
          </button>
          {invalid && (
            <p role="alert">请选择非空且不超过 {f?.megabytes} MiB 的文件。</p>
          )}
          {busy && (
            <div className="line">
              <ProgressBar value={percent} />
              {percent === 100 ? "正在校验媒体" : percent + "%"}
              <button
                aria-label="停止上传"
                onClick={() => abort.current?.abort()}
              >
                <X />
              </button>
            </div>
          )}
        </>
      )}
      {f?.summary === "local" && (
        <details>
          <summary>
            AI 整理设置{auto ? " · 自动生成（使用一次摘要额度）" : ""}
          </summary>
          <input
            placeholder="自定义总结模板标题，例如：产品周会纪要"
            maxLength={80}
            value={heading}
            disabled={busy}
            onChange={(e) => {
              setHeading(e.target.value);
              reset();
            }}
          />
          <label>
            <input
              type="checkbox"
              style={{ width: 18 }}
              checked={auto}
              disabled={busy}
              onChange={(e) => {
                setAuto(e.target.checked);
                reset();
              }}
            />
            任务完成后由后台自动调用本地 Qwen 整理正文（占用一次摘要额度）
          </label>
        </details>
      )}
      <div className="spread foot">
        <small>
          <Info size={15} />
          {full
            ? "同时进行的任务已达上限。"
            : textMode
              ? auto && f?.summary === "local"
                ? "保存原文并自动整理。"
                : "仅保存原文，不调用外部模型。"
              : subtitlesOnly
                ? "保留字幕原始时间轴，无需语音识别。"
                : online && f
                  ? engineName +
                    " · 原始媒体有效期 " +
                    f.days +
                    " 天，每日额度 " +
                    f.minutes +
                    " 分钟。"
                  : (f?.asr_reason ?? "转写服务未就绪，暂停接收媒体。")}
        </small>
        <PackageButton
          disabled={blocked}
          onPress={() => {
            if (!blocked) create.mutate();
          }}
        >
          {busy
            ? "提交中…"
            : linked
              ? "开始转写"
              : textMode
                ? "创建文本任务"
                : subtitlesOnly
                  ? "导入字幕"
                  : online
                    ? "上传并转写"
                    : "转写暂停"}
        </PackageButton>
      </div>
      {count > 1 && (
        <small role="status">
          {count > 5
            ? "每批最多 5 项，请减少选择"
            : busy
              ? "正在提交 " + position + " / " + count
              : "已选 " + count + " 项"}
        </small>
      )}
      {create.error && <p role="alert">{create.error.message}</p>}
    </section>
  );
}
function List({ recent = false }: { recent?: boolean }) {
  const limit = recent ? 5 : 20;
  const q = useInfiniteQuery({
    queryKey: ["jobs", limit],
    initialPageParam: "",
    queryFn: ({ pageParam }) =>
      api<{ items: Job[] }>(
        "/jobs?limit=" + limit + (pageParam ? pageParam : ""),
      ),
    getNextPageParam: (p) =>
      p.items.length === limit
        ? "&before=" +
          encodeURIComponent(p.items.at(-1)!.created_at) +
          "&before_id=" +
          p.items.at(-1)!.id
        : undefined,
    refetchInterval: (q) =>
      q.state.data?.pages.some((p) => p.items.some(tracking)) ? 5000 : false,
  });
  const jobs = q.data?.pages.flatMap((p) => p.items).reverse() || [];
  const [selected, select] = useState<string[]>([]);
  const [formats, chooseFormats] = useState(["srt"]);
  const format = formats.join(",");
  const remove = useMutation({
    mutationFn: async () => {
      const failed: string[] = [];
      for (const id of selected) {
        try {
          await api("/jobs/" + id, {}, undefined, "DELETE");
          cache.removeQueries({ predicate: (q) => q.queryKey.includes(id) });
        } catch {
          failed.push(id);
        }
      }
      select(failed);
      invalidate();
      if (failed.length) throw Error(failed.length + " 项删除失败，已保留选择");
    },
  });
  const batch = useMutation({
    mutationFn: async () => {
      const result = await fetch(
        "/api/v1/jobs/batch/export?fmt=" +
          format +
          "&ids=" +
          selected.join(","),
        { cache: "no-store" },
      );
      if (result.status !== 200)
        throw Error("请确认所有所选任务均已完成，且拥有对应格式的结果。");
      const link = document.createElement("a");
      const bytes = await result.arrayBuffer();
      if (new DataView(bytes).getUint32(0) !== 0x504b0304)
        throw Error("压缩包未完整接收");
      link.href = URL.createObjectURL(
        new Blob([bytes], { type: "application/zip" }),
      );
      link.download = "LocalClipScribe-" + format + ".zip";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 3000);
    },
  });
  return (
    <>
      <div className="spread">
        {recent ? <h2>最近任务</h2> : <h1>全部任务</h1>}
        {recent ? (
          <a href="#jobs">
            查看全部 <ArrowRight />
          </a>
        ) : (
          <button className="link" onClick={() => q.refetch()}>
            刷新
          </button>
        )}
      </div>
      {!recent && (
        <div className="spread tools">
          <div className="choices">
            {Object.entries({
              srt: "原始字幕",
              sentences: "矫正句子",
              article: "矫正文章",
              summary: "整理与总结",
              txt: "正文 TXT",
              md: "正文 Markdown",
            }).map(([k, label]) => (
              <label key={k}>
                <input
                  type="checkbox"
                  checked={formats.includes(k)}
                  onChange={(e) =>
                    chooseFormats(
                      e.target.checked
                        ? [...formats, k]
                        : formats.filter((x) => x !== k),
                    )
                  }
                />
                {label}
              </label>
            ))}
          </div>
          <button
            className="outline"
            disabled={!selected.length || remove.isPending || batch.isPending}
            onClick={() => {
              if (confirm("从我的列表移除选中的 " + selected.length + " 个任务？内容仍保留，只有管理员可删除。"))
                remove.mutate();
            }}
          >
            批量删除
          </button>
          {remove.error && <p role="alert">{remove.error.message}</p>}
          <button
            className="link"
            onClick={() =>
              select(
                jobs
                  .filter((j) => j.state === "completed")
                  .slice(0, 20)
                  .map((j) => j.id),
              )
            }
          >
            选中已完成（最多 20 项）
          </button>
          <button
            className="link"
            disabled={remove.isPending}
            onClick={() => select([])}
          >
            清空
          </button>
          <button
            className="primary"
            disabled={
              !format || remove.isPending || !selected.length || batch.isPending
            }
            onClick={() => batch.mutate()}
          >
            批量下载 ZIP（{selected.length}）
          </button>
          {batch.error && <p role="alert">{batch.error.message}</p>}
        </div>
      )}
      <section className="panel list">
        {!recent && q.hasNextPage && (
          <button
            className="more link"
            disabled={q.isFetching}
            onClick={() => q.fetchNextPage()}
          >
            加载更早任务
          </button>
        )}

        {q.error ? (
          <p role="alert">{q.error.message}</p>
        ) : q.isPending ? (
          <p>正在加载…</p>
        ) : !jobs.length ? (
          <div className="empty">
            <FolderOpen />
            还没有任务，创建后将在这里显示。
          </div>
        ) : (
          jobs.map((j, index) => (
            <div key={j.id} style={{ display: "flex", alignItems: "center" }}>
              {!recent && !active(j) && (
                <input
                  type="checkbox"
                  aria-label={"选择 " + j.title}
                  style={{ width: 18, marginLeft: 12 }}
                  checked={selected.includes(j.id)}
                  disabled={
                    remove.isPending ||
                    (selected.length >= 20 && !selected.includes(j.id))
                  }
                  onChange={(e) =>
                    select(
                      e.target.checked
                        ? [...selected, j.id]
                        : selected.filter((id) => id !== j.id),
                    )
                  }
                />
              )}
              <a
                style={{ flex: 1, minWidth: 0 }}
                className="row"
                href={"#job/" + j.id}
              >
                <span className="tile orderNumber">
                  {String(j.number ?? index + 1).padStart(2, "0")}
                </span>
                <div className="grow">
                  <strong>{j.title || "未命名任务"}</strong>
                  <small>
                    {j.source_type === "text" ? "纯文本" : "音视频"}　·　
                    {date(j.created_at)}
                  </small>
                </div>
                <Status job={j} />
                <ChevronRight />
              </a>
            </div>
          ))
        )}
      </section>
    </>
  );
}
function Detail({ id }: { id: string }) {
  const f = useFeatures().data;
  const q = useQuery({
    queryKey: ["job", id],
    queryFn: () => api<Job>("/jobs/" + id),
    refetchInterval: (q) =>
      q.state.data && tracking(q.state.data) ? 2500 : false,
  });
  const j = q.data;
  const jobEngine = j?.asr_engine;
  const canRun =
    jobEngine === "whisper" || jobEngine === "paraformer"
      ? (f?.asr_engines?.[jobEngine] ?? (f?.asr && jobEngine === f.asr_engine))
      : false;
  useEffect(() => {
    if (j && !active(j)) {
      cache.removeQueries({ queryKey: ["jobs"], type: "inactive" });
      void cache.invalidateQueries({ queryKey: ["quota"] });
    }
  }, [j?.state]);
  const change = useMutation({
    mutationFn: (op: string) =>
      api("/jobs/" + id + op, {}, undefined, op ? "POST" : "DELETE"),
    onSuccess: (_, op) => {
      if (!op) {
        cache.removeQueries({ queryKey: ["jobs"] });
        cache.removeQueries({ queryKey: ["raw", id] });
        void cache.invalidateQueries({ queryKey: ["quota"] });
        location.hash = "jobs";
        return;
      }
      invalidate();
    },
    onError: invalidate,
  });
  if (q.error)
    return (
      <p role="alert">
        {q.error.message} <a href="#jobs">返回任务列表</a>
      </p>
    );
  if (!j) return <p>读取中…</p>;
  return (
    <>
      <a href="#jobs">
        <ArrowLeft />
        返回任务列表
      </a>
      <section className={"panel detail " + (active(j) ? "" : "compact")}>
        <div className="spread">
          <h2>{j.title || "未命名任务"}</h2>
          <Status job={j} />
        </div>
        <p>
          创建：
          {new Date(j.created_at).toLocaleString("zh-CN", { hour12: false })} ·
          时长：
          {j.duration_ms
            ? new Date(j.duration_ms).toISOString().slice(11, 19)
            : "—"}{" "}
          · 模型：{j.asr_engine || (j.source_url ? "原视频字幕" : "文本输入")}
          {j.source_url?.startsWith("https://") && (
            <>
              {" "}
              · 链接：
              <a
                style={{ overflowWrap: "anywhere" }}
                href={j.source_url}
                target="_blank"
                rel="noreferrer"
              >
                {j.source_url}
              </a>
            </>
          )}
        </p>
        {active(j) && (
          <>
            <div className="line">
              <ProgressBar value={j.progress} />
              {j.progress}%
            </div>
            {j.source_type === "upload" && (
              <p>
                {canRun
                  ? (jobEngine === "whisper"
                      ? f?.gpu_routes?.includes("whisper")
                        ? "Whisper · GPU 优先"
                        : "Whisper CPU"
                      : "Paraformer GPU") + " 在线，进度自动更新。"
                  : "此任务的转写服务离线，可取消任务。服务恢复后可重试失败任务。"}
              </p>
            )}
          </>
        )}
        {j.error_code && (
          <p role="alert">
            {j.error_code === "ASR_OFFLINE"
              ? "转写服务已离线，请在恢复后重试。"
              : j.error_code === "QUEUE_TIMEOUT"
                ? "排队超时，请重试。"
                : j.error_code}
          </p>
        )}
        <div className="line">
          {active(j) ? (
            <button
              className="outline"
              disabled={change.isPending || !!j.cancel_requested_at}
              onClick={() => change.mutate("/cancel")}
            >
              取消任务
            </button>
          ) : (
            <>
              {j.state === "failed" && (
                <button
                  className="outline"
                  disabled={
                    change.isPending || (j.source_type === "upload" && !canRun)
                  }
                  onClick={() => change.mutate("/retry")}
                >
                  重试
                </button>
              )}
              <button
                className="danger"
                disabled={change.isPending}
                onClick={() =>
                  confirm("从我的列表移除该任务？正文和字幕仍保留，只有管理员可删除。") &&
                  change.mutate("")
                }
              >
                删除任务
              </button>
            </>
          )}
        </div>
        {change.error && <p role="alert">{change.error?.message}</p>}
      </section>

      {j.state === "completed" && <Reader id={id} />}
    </>
  );
}
export function Workspace({ user }: { user: User }) {
  const f = useFeatures().data;
  const [route, go] = useState(location.hash.slice(1));
  useEffect(() => {
    function navigate() {
      go(location.hash.slice(1));
      window.scrollTo(0, 0);
    }
    window.addEventListener("hashchange", navigate);
    return () => window.removeEventListener("hashchange", navigate);
  }, []);
  const quota = useQuery({
    queryKey: ["quota"],
    queryFn: () =>
      api<{ active: number; limit: number; remaining_ms?: number }>(
        "/jobs/quota",
      ),
    refetchInterval: 15000,
  });
  const logout = useMutation({
    mutationFn: () => api("/auth/logout", {}),
    onSuccess: () => {
      location.hash = "";
      localStorage.sessionChange = crypto.randomUUID();
      cache.clear();
      cache.setQueryData(["me"], null);
      location.reload();
    },
  });
  const detail = /^job\/[a-f0-9-]{36}$/.test(route);
  const page = detail ? "jobs" : route;
  const links = [
    ["", "工作台", LayoutGrid],
    ["jobs", "全部任务", History],
    ["top", "转写排行", Trophy],
    ["account", "我的账户", UserRound],
  ] as const;
  return (
    <div className="app">
      <aside>
        <Brand />
        <nav>
          {links.map(([key, label, Icon]) => (
            <a
              key={key}
              href={"#" + key}
              className={page === key ? "current" : ""}
            >
              <Icon />
              {label}
            </a>
          ))}
        </nav>
        <div className="profile">
          <span className="avatar">{user.email[0].toUpperCase()}</span>
          <div className="grow">
            <strong>{user.email}</strong>
            <small>{f?.production ? "内测账户" : "本地账户"}</small>
          </div>
          <button title="退出登录" onClick={() => logout.mutate()}>
            <LogOut />
          </button>
        </div>
      </aside>
      <main>
        <header>
          私人空间 <ChevronRight />{" "}
          {detail ? "任务详情" : links.find(([k]) => k === page)?.[1]}
        </header>
        <div className="content">
          {logout.error && <p role="alert">{logout.error.message}</p>}
          {detail ? (
            <Detail key={route} id={route.slice(4)} />
          ) : page === "jobs" ? (
            <List />
          ) : page === "top" ? (
            <Ranking />
          ) : page === "account" ? (
            <>
              <h1>我的账户</h1>
              <section className="panel detail">
                <h2>{user.email}</h2>
                <Redeem />
                <p className="line">
                  <ShieldCheck />
                  邮箱已验证
                </p>
                <p>个人存储上限 2 GiB，单文件最大 {f?.megabytes} MiB。</p>
                <p>
                  {f?.asr ? f.asr_label + " 在线。" : "语音识别暂停。"}
                  {f?.summary === "simulation"
                    ? "摘要仅在本机模拟。"
                    : f?.summary === "local"
                      ? "Qwen3-4B 在本机生成摘要，按可用资源分配，正文不外发。"
                      : f?.summary === "external"
                        ? "摘要仅在单次同意后向外部模型发送原文。"
                        : "真实摘要未开放。"}
                </p>
                <button className="outline" onClick={() => logout.mutate()}>
                  退出登录
                </button>
              </section>
            </>
          ) : (
            <>
              <div className="spread">
                <h1>新建任务</h1>
                <small>
                  {quota.data
                    ? "进行中　" + quota.data.active + " / " + quota.data.limit
                    : quota.error
                      ? "额度读取失败"
                      : "正在读取额度"}
                </small>
              </div>
              <div className="availability">
                <span>
                  {f?.asr
                    ? f.asr_label + " 在线"
                    : (f?.asr_label ?? "语音识别") + " · 暂停"}
                </span>
                <span>
                  {f?.summary === "simulation"
                    ? "摘要 · 本机模拟"
                    : f?.summary === "local"
                      ? (f.gpu_routes?.includes("qwen") ? "摘要 · Qwen3 GPU 优先" : "摘要 · Qwen3 CPU")
                      : f?.summary === "external"
                        ? "摘要 · 需授权外发"
                        : "摘要未开启"}
                </span>
                {quota.data?.remaining_ms != null && (
                  <span>
                    今日转写剩余 {Math.floor(quota.data.remaining_ms / 60000)}{" "}
                    分钟
                  </span>
                )}
              </div>

              <Composer
                full={!!quota.data && quota.data.active >= quota.data.limit}
              />
              <List recent />
            </>
          )}
        </div>
      </main>
    </div>
  );
}

function Ranking() {
  const [mine, setMine] = useState(true);
  const query = useQuery({
    queryKey: ["top", mine],
    refetchInterval: 15000,
    queryFn: () =>
      api<{ site: string; url: string; count: number; title: string }[]>(
        mine ? "/top?mine=true" : "/top",
      ),
  });
  return (
    <>
      <h1>转写排行</h1>
      <div className="tabs">
        <button className={mine ? "active" : ""} onClick={() => setMine(true)}>我的排行</button>
        <button className={!mine ? "active" : ""} onClick={() => setMine(false)}>公开排行</button>
      </div>
      <p>{mine ? "我的已完成链接任务，仅本人可见" : "仅统计已验证的公开视频，不含微信和授权番剧"} · 每站前 10 名</p>
      {query.isPending ? (
        <p>正在加载…</p>
      ) : query.error ? (
        <p role="alert">{query.error.message}</p>
      ) : !query.data.length ? (
        <div className="panel empty">暂无转写记录</div>
      ) : (
        Object.entries({
          weixin: "微信视频号",
          bilibili: "哔哩哔哩",
          douyin: "抖音",
          red: "小红书",
          youtube: "YouTube",
          tiktok: "TikTok",
        }).map(([site, name]) => {
          const list = query.data.filter((r) => r.site === site);
          return list.length ? (
            <section key={site}>
              <h2>{name}</h2>
              <div className="panel list">
                {list.map((r, i) => (
                  <a
                    className="row"
                    key={r.url}
                    href={r.url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <span className="tile orderNumber">
                      {String(i + 1).padStart(2, "0")}
                    </span>
                    <div className="grow">
                      <strong>{r.title}</strong>
                      <small>{r.url}</small>
                    </div>
                    <b>{r.count} 次</b>
                  </a>
                ))}
              </div>
            </section>
          ) : null;
        })
      )}
    </>
  );
}
