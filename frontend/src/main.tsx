import { useEffect, useState, type CSSProperties } from "react";
import { createRoot } from "react-dom/client";
import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { TamaguiProvider } from "@tamagui/core";
import { Moon, Sun } from "lucide-react";
import { config } from "./ui/config.web";
import { jade } from "./tokens";
import { api, cache, type User } from "./api";
import { Auth } from "./Auth";
import { Workspace } from "./Workspace";
import "./style.css";

function App() {
  const [dark, change] = useState(localStorage.theme === "dark");
  const [expired, expire] = useState(false);
  const q = useQuery({
    queryKey: ["me"],
    queryFn: async () => {
      const user = await api<User | null>("/auth/me");
      const previous = cache.getQueryData<User | null>(["me"]);
      if (previous && previous.id !== user?.id) {
        cache.removeQueries({
          predicate: (q) => !["me", "features"].includes(String(q.queryKey[0])),
        });
        expire(!user);
        location.hash = "";
      }
      return user;
    },
    refetchInterval: (q) => (q.state.data ? 60000 : false),
  });
  useEffect(() => {
    function reset() {
      void cache.cancelQueries();
      cache.getMutationCache().clear();
      cache.setQueryData(["me"], null);
      expire(true);
      location.hash = "";
    }
    function sync(event: StorageEvent) {
      if (event.key === "sessionChange") {
        cache.clear();
        Object.keys(sessionStorage)
          .filter((k) => /^(auto|heading):/.test(k))
          .forEach((k) => sessionStorage.removeItem(k));
        location.reload();
      }
    }
    function restored(e: PageTransitionEvent) {
      if (e.persisted) {
        cache.clear();
        Object.keys(sessionStorage)
          .filter((k) => /^(auto|heading):/.test(k))
          .forEach((k) => sessionStorage.removeItem(k));
        location.reload();
      }
    }
    window.addEventListener("pageshow", restored);
    window.addEventListener("expired", reset);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener("pageshow", restored);
      window.removeEventListener("expired", reset);
      window.removeEventListener("storage", sync);
    };
  }, []);
  useEffect(() => {
    if (q.data) {
      expire(false);
      return;
    }
    if (!q.isPending)
      cache.removeQueries({
        predicate: (q) => !["me", "features"].includes(String(q.queryKey[0])),
      });
  }, [q.data, q.isPending]);
  const theme = dark ? "dark" : "light";
  const colors = jade.themes[dark ? "jade-dark" : "jade-light"];
  const vars = Object.fromEntries(
    Object.entries(colors).map(([k, v]) => ["--" + k, v]),
  ) as CSSProperties;
  return (
    <TamaguiProvider config={config} defaultTheme={theme}>
      <div className="site" style={vars}>
        <button
          className="theme"
          title="切换主题"
          onClick={() => {
            localStorage.theme = dark ? "light" : "dark";
            change(!dark);
          }}
        >
          {dark ? <Sun /> : <Moon />}
        </button>
        {q.isPending ? (
          <div className="empty">正在连接工作台…</div>
        ) : q.error ? (
          <button className="empty" onClick={() => q.refetch()}>
            连接失败，点击重试
          </button>
        ) : q.data ? (
          <Workspace key={q.data.id} user={q.data} />
        ) : (
          <Auth expired={expired} />
        )}
      </div>
    </TamaguiProvider>
  );
}
createRoot(document.getElementById("root")!).render(
  <QueryClientProvider client={cache}>
    <App />
  </QueryClientProvider>,
);
