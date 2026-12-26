import { useState } from "react";
import {
  ArrowRight,
  AudioLines,
  Eye,
  EyeOff,
  LockKeyhole,
  Mail,
  Ticket,
  KeyRound,
} from "lucide-react";
import { useMutation } from "@tanstack/react-query";
import { api, cache, useFeatures } from "./api";

export function Brand() {
  return (
    <div className="brand">
      <span>
        <AudioLines size={23} />
      </span>
      LocalClipScribe
    </div>
  );
}
function Landscape() {
  return (
    <svg
      className="landscape"
      viewBox="0 0 760 440"
      preserveAspectRatio="none"
      aria-hidden
    >
      {Array.from({ length: 50 }, (_, i) => (
        <path
          key={i}
          d={`M-20 ${190 + 3 * i} C130 ${-60 + 7 * i} 215 ${435 - 2 * i} 375 ${207 + 2 * i} S580 ${-46 + 10 * i} 800 ${182 + i * 3}`}
          fill="none"
          stroke="#87edc1"
          strokeWidth=".95"
          opacity={0.8 - i * 0.013}
        />
      ))}
      {Array.from({ length: 101 }, (_, i) => (
        <path
          key={i + 60}
          d={`M${i * 7.6} 381 v${i % 10 ? 6 : 15}`}
          stroke="#91b6aa"
          opacity=".55"
        />
      ))}
      <path d="M456 30 V405" stroke="#baedaa" strokeDasharray="3 5" />
      <circle cx="456" cy="381" r="5" fill="#d6f6af" />
    </svg>
  );
}
const modes = {
  login: "欢迎回来",
  register: "受邀注册",
  "verify-email": "验证邮箱",
  "forgot-password": "找回密码",
  "reset-password": "重置密码",
};
type Mode = keyof typeof modes;
export function Auth({ expired }: { expired: boolean }) {
  const [mode, set] = useState<Mode>("login"),
    [email, save] = useState(""),
    [visible, toggle] = useState(false);
  const [hint, say] = useState(expired ? "会话已过期，请重新登录。" : "");
  const features = useFeatures();
  const production = features.data?.production;
  const token = mode === "verify-email" || mode === "reset-password";
  const password =
    mode !== "forgot-password" &&
    mode !== (production ? "register" : "verify-email");
  const login = mode === "login";
  function switchTo(m: Mode, note = "") {
    set(m);
    toggle(false);
    say(note);
    request.reset();
  }
  const request = useMutation({
    mutationFn: async ({ path, body }: { path: string; body: object }) => {
      await api("/auth/" + path, body);
      if (path === "login" || path === "reset-password")
        localStorage.sessionChange = crypto.randomUUID();
      if (path === "login") {
        await cache.invalidateQueries({ queryKey: ["me"] });
        return;
      }
      if (path === "register" || path === "resend-verification")
        switchTo(
          "verify-email",
          production
            ? "请从邮箱复制令牌，并在此设置密码。令牌 30 分钟内有效。"
            : "请在本机 mailbox.txt 查看最新验证令牌，30 分钟内有效。",
        );
      else if (path === "forgot-password")
        switchTo(
          "reset-password",
          production
            ? "若账户有效，请查收密码重置邮件。"
            : "若账户有效，请在本机 mailbox.txt 查看重置令牌。",
        );
      else
        switchTo(
          "login",
          path === "verify-email"
            ? "验证成功，请登录。"
            : "密码已更新，请重新登录。",
        );
    },
  });
  if (!features.data)
    return (
      <button className="empty" onClick={() => features.refetch()}>
        {features.error ? "连接失败，点击重试" : "正在连接…"}
      </button>
    );
  return (
    <div className="auth">
      <section className="art">
        <Brand />
        <div className="intro">
          <span className="kicker">
            {production ? "PRIVATE BETA" : "LOCAL WORKSPACE"}
          </span>
          <h1>
            从一段声音，
            <br />
            到一篇<span>文字。</span>
          </h1>
          <p>集中管理音视频和原文，随时回到你的记录。</p>
        </div>
        <Landscape />
        <small>
          LocalClipScribe　/　{production ? "邀请内测" : "本地工作空间"}
        </small>
      </section>
      <div className="gate">
        <div className="formbox">
          <Brand />
          <h1>{modes[mode]}</h1>
          <p>
            {
              {
                login: "登录你的私人转写工作台",
                register: "使用管理员提供的邀请口令创建账户",
                "verify-email": "输入验证令牌以激活账户",
                "forgot-password": "输入注册邮箱，申请密码重置令牌",
                "reset-password": "使用一次性令牌设置新密码",
              }[mode]
            }
          </p>
          <form
            key={mode}
            onSubmit={(e) => {
              e.preventDefault();
              say("");
              request.mutate({
                path: mode,
                body: Object.fromEntries(new FormData(e.currentTarget)),
              });
            }}
          >
            <fieldset disabled={request.isPending}>
              {!token && (
                <label>
                  邮箱地址
                  <div className="field">
                    <Mail />
                    <input
                      autoComplete="email"
                      type="email"
                      name="email"
                      required
                      value={email}
                      onChange={(e) => save(e.target.value)}
                      placeholder="name@example.com"
                    />
                  </div>
                </label>
              )}
              {mode === "register" && (
                <label>
                  邀请码
                  <div className="field">
                    <Ticket />
                    <input
                      name="invite"
                      type="password"
                      required
                      placeholder="输入邀请口令"
                      autoComplete="off"
                    />
                  </div>
                </label>
              )}
              {mode === "verify-email" && (
                <label>
                  邮箱地址（重新发送时填写）
                  <div className="field">
                    <Mail />
                    <input
                      type="email"
                      value={email}
                      onChange={(e) => save(e.target.value)}
                    />
                  </div>
                </label>
              )}
              {token && (
                <label>
                  一次性令牌
                  <div className="field">
                    <KeyRound />
                    <input
                      name="token"
                      required
                      placeholder="粘贴完整令牌"
                      autoComplete="one-time-code"
                    />
                  </div>
                </label>
              )}
              {password && (
                <label>
                  <div className="spread">
                    {mode === "reset-password" ? "新密码" : "密码"}
                    {login && (
                      <button
                        type="button"
                        className="link"
                        onClick={() => switchTo("forgot-password")}
                      >
                        忘记密码？
                      </button>
                    )}
                  </div>
                  <div className="field">
                    <LockKeyhole />
                    <input
                      type={visible ? "text" : "password"}
                      autoComplete={login ? "current-password" : "new-password"}
                      name="password"
                      minLength={12}
                      maxLength={1024}
                      required
                      placeholder={login ? "输入密码" : "至少 12 个字符"}
                    />
                    <button
                      type="button"
                      aria-label="显示或隐藏密码"
                      onClick={() => toggle(!visible)}
                    >
                      {visible ? <EyeOff /> : <Eye />}
                    </button>
                  </div>
                </label>
              )}
              {hint && <small role="status">{hint}</small>}
              {request.error && (
                <small role="alert">{request.error.message}</small>
              )}
              <button className="primary">
                {request.isPending
                  ? "处理中…"
                  : login
                    ? "登录"
                    : mode === "forgot-password"
                      ? "申请重置"
                      : modes[mode]}
                <ArrowRight size={17} />
              </button>
            </fieldset>
          </form>
          <div className="below">
            {login ? "已有邀请码？ " : "已有账户？ "}
            <button
              disabled={request.isPending}
              className="link"
              onClick={() => switchTo(login ? "register" : "login")}
            >
              {login ? "注册账户" : "返回登录"}
            </button>
            {login && (
              <>
                　·　
                <button
                  className="link"
                  onClick={() => switchTo("verify-email")}
                >
                  验证邮箱
                </button>
              </>
            )}
            {mode === "verify-email" && (
              <button
                disabled={!email || request.isPending}
                className="link"
                onClick={() =>
                  request.mutate({
                    path: "resend-verification",
                    body: { email },
                  })
                }
              >
                　重新发送
              </button>
            )}
          </div>
          {!login && !production && (
            <p className="local">
              本地预览使用本机信箱，不向外发送邮件。邀请码和信箱位于
              %LOCALAPPDATA%\LocalClipScribeWeb。
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
