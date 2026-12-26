import { useEffect, useRef, useState } from "react";

function wav(parts: BlobPart[], samples: number) {
  const header = new ArrayBuffer(44),
    v = new DataView(header);
  const write = (at: number, s: string) =>
    [...s].forEach((c, i) => v.setUint8(at + i, c.charCodeAt(0)));
  write(0, "RIFF");
  v.setUint32(4, 36 + samples * 2, true);
  write(8, "WAVEfmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);
  v.setUint16(22, 1, true);
  v.setUint32(24, 16000, true);
  v.setUint32(28, 32000, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  write(36, "data");
  v.setUint32(40, samples * 2, true);
  return new File([header, ...parts], "标签页录音-" + Date.now() + ".wav", {
    type: "audio/wav",
  });
}

export function TabRecorder({
  disabled,
  active,
  lock,
  done,
  youtube = false,
  secondsLimit = 0,
}: {
  youtube?: boolean;
  secondsLimit?: number;
  disabled: boolean;
  active: boolean;
  lock: (b: boolean) => void;
  done: (f: File) => void;
}) {
  const stop = useRef<((save: boolean) => void) | null>(null);
  const [seconds, time] = useState(0),
    [error, fail] = useState("");
  useEffect(
    () => () => {
      stop.current?.(false);
    },
    [],
  );
  async function start() {
    if (stop.current) return;
    fail("");
    time(0);
    lock(true);
    let stream: MediaStream | undefined,
      ctx: AudioContext | undefined,
      node: AudioWorkletNode | undefined;
    let closed = false,
      count = 0,
      sound = false;
    const parts: BlobPart[] = [];
    const max =
      16000 * (secondsLimit > 0 ? Math.min(7200, secondsLimit) : 7200);
    let waited = 0;
    const finish = (save: boolean) => {
      if (closed) return;
      closed = true;
      stop.current = null;
      stream?.getTracks().forEach((t) => t.stop());
      node?.disconnect();
      void ctx?.close();
      lock(false);
      if (save) {
        if (!sound || count < 16000)
          fail("没有录到有效声音，请检查标签页音频共享并播放视频。");
        else done(wav(parts, count));
      }
    };
    stop.current = finish;
    try {
      ctx = new AudioContext({ sampleRate: 16000 });
      stream = await navigator.mediaDevices.getDisplayMedia({
        audio: true,
        video: true,
      });
      if (closed) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      const video = stream.getVideoTracks()[0],
        audio = stream.getAudioTracks()[0];
      if (video?.getSettings().displaySurface !== "browser" || !audio) {
        finish(false);
        fail("请选择浏览器标签页并勾选共享标签页音频。");
        return;
      }
      video.enabled = false;
      video.onended = audio.onended = () => finish(true);
      await ctx.audioWorklet.addModule("/tab-pcm.js");
      if (closed) return;
      node = new AudioWorkletNode(ctx, "tab-pcm", {
        channelCount: 1,
        channelCountMode: "explicit",
      });
      node.port.onmessage = ({ data }: { data: Int16Array<ArrayBuffer> }) => {
        if (closed) return;
        sound ||= data.some((v) => Math.abs(v) > 8);
        if (youtube && !sound) {
          waited += data.length;
          if (waited >= 16000 * 120) {
            finish(false);
            fail(
              "两分钟内没有检测到声音，请确认已登录、视频可播放且没有静音。",
            );
          }
          return;
        }
        const chunk =
          data.length > max - count ? data.slice(0, max - count) : data;
        parts.push(chunk.buffer);
        count += chunk.length;
        if (count >= max) {
          finish(true);
          return;
        }
        time(Math.floor(count / 16000));
      };
      ctx
        .createMediaStreamSource(new MediaStream([audio]))
        .connect(node)
        .connect(ctx.destination);
      await ctx.resume();
    } catch {
      if (!closed) {
        finish(false);
        fail("未开始录音。请在桌面 Chrome 或 Edge 中打开本站并允许共享。");
      }
    }
  }
  if (typeof navigator.mediaDevices?.getDisplayMedia !== "function") return null;
  return (
    <div>
      {active ? (
        <>
          <strong role="status">
            {youtube && !seconds ? "等待视频声音" : "标签页录音"} ·{" "}
            {Math.floor(seconds / 60)} 分 {seconds % 60} 秒{" "}
          </strong>
          <button className="outline" onClick={() => stop.current?.(true)}>
            停止并导入
          </button>
          <button className="link" onClick={() => stop.current?.(false)}>
            放弃录音
          </button>
        </>
      ) : (
        <button disabled={disabled} className="link" onClick={start}>
          {youtube
            ? "2　选择已验证的标签页并录音"
            : "链接下载失败？录制标签页音频"}
        </button>
      )}
      {!youtube && (
        <small style={{ display: "block" }}>
          在 Chrome 或 Edge
          选择有权录制的标签页，勾选共享音频后播放。仅保存声音，最长 120
          分钟。停止后再提交转写。
        </small>
      )}
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
