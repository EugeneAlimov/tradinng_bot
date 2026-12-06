// web/src/components/Logs.tsx
import React, { useEffect, useRef, useState } from "react";

/** Режим подключения к логам */
type Mode = "sse" | "poll" | "hybrid";

/** Vite-переменная (если задана) */
const VITE_API_BASE =
  (typeof import.meta !== "undefined" &&
    (import.meta as any)?.env?.VITE_API_BASE) ||
  "";

/** Глобальный хук для CRA/любой сборки: можно поставить в index.html -> window.__API_BASE="http://localhost:8000" */
declare global {
  interface Window {
    __API_BASE?: string;
  }
}

/** Базовый URL API: VITE_API_BASE -> window.__API_BASE -> текущий origin */
function pickApiBase(): string {
  const fromEnv = String(VITE_API_BASE || "").trim();
  if (fromEnv) return fromEnv.replace(/\/+$/, "");
  if (window.__API_BASE) return String(window.__API_BASE).replace(/\/+$/, "");
  return window.location.origin.replace(/\/+$/, "");
}

const API_BASE_PRIMARY = pickApiBase();
const API_BASE_SECONDARY = `${window.location.protocol}//${window.location.hostname}:8000`;

function apiUrl(base: string, path: string) {
  return `${base}${path}`;
}

export default function Logs() {
  const [text, setText] = useState("");
  const [cursor, setCursor] = useState(0);
  const [mode, setMode] = useState<Mode>("hybrid");
  const [paused, setPaused] = useState(false);
  const boxRef = useRef<HTMLTextAreaElement>(null);

  // автоскролл
  useEffect(() => {
    const el = boxRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [text]);

  useEffect(() => {
    if (paused) return;

    let stop = false;
    let lastEventTs = Date.now();
    let usedBase = API_BASE_PRIMARY;

    // --- Поллинг (plain)
    const startPolling = (base: string) => {
      setMode("poll");
      let timer: any;
      const tick = async () => {
        if (stop) return;
        try {
          const res = await fetch(
            apiUrl(base, `/api/logs/plain?since=${cursor}`),
            { cache: "no-store" }
          );
          if (res.ok) {
            const chunk = await res.text();
            if (chunk) {
              setText((prev) => (prev ? prev + "\n" + chunk : chunk));
              setCursor((c) => c + chunk.split("\n").length);
            }
          }
        } catch {
          /* ignore network errors */
        }
        timer = setTimeout(tick, 700);
      };
      tick();
      return () => clearTimeout(timer);
    };

    // --- SSE подписка
    const trySSE = (base: string) => {
      try {
        const es = new EventSource(apiUrl(base, "/api/logs/stream"));
        setMode("sse");
        es.onmessage = (ev) => {
          if (stop) return;
          lastEventTs = Date.now();
          if (ev.data) {
            setText((prev) => (prev ? prev + "\n" + ev.data : ev.data));
            setCursor((c) => c + ev.data.split("\n").length);
          }
        };
        es.onerror = () => {
          es.close();
          // пробуем второй базовый URL (:8000), если не помогло — уходим на поллинг
          if (base !== API_BASE_SECONDARY) {
            usedBase = API_BASE_SECONDARY;
            startHybrid(); // перезапуск
          } else {
            startPolling(base);
          }
        };
        return () => es.close();
      } catch {
        // если EventSource не доступен
        return startPolling(base);
      }
    };

    // --- Гибрид: SSE + подстраховочный поллинг
    const startHybrid = () => {
      setMode("hybrid");
      const cleanupSSE = trySSE(usedBase);
      let timer: any;

      const tick = async () => {
        if (stop) return;
        // если SSE молчит >1.5s — добираем хвост plain-запросом
        if (Date.now() - lastEventTs > 1500) {
          try {
            const res = await fetch(
              apiUrl(usedBase, `/api/logs/plain?since=${cursor}`),
              { cache: "no-store" }
            );
            if (res.ok) {
              const chunk = await res.text();
              if (chunk) {
                setText((prev) => (prev ? prev + "\n" + chunk : chunk));
                setCursor((c) => c + chunk.split("\n").length);
                lastEventTs = Date.now();
              }
            }
          } catch {
            /* ignore */
          }
        }
        timer = setTimeout(tick, 800);
      };
      tick();

      return () => {
        cleanupSSE && cleanupSSE();
        clearTimeout(timer);
      };
    };

    const cleanup = startHybrid();
    return () => {
      stop = true;
      cleanup && cleanup();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [paused]);

  const onClear = async () => {
    setText("");
    setCursor(0);
    try {
      await fetch(apiUrl(API_BASE_PRIMARY, "/api/logs/plain?reset=1"), {
        cache: "no-store",
      });
    } catch {
      /* ignore */
    }
  };

  return (
    <div style={{ display: "grid", gap: 8 }}>
      <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <button onClick={() => setPaused((p) => !p)}>
          {paused ? "Resume" : "Pause"}
        </button>
        <button onClick={onClear}>Clear</button>
        <span style={{ opacity: 0.7 }}>
          Mode: <b>{mode}</b> | cursor: {cursor}
        </span>
      </div>
      <textarea
        ref={boxRef}
        value={text}
        readOnly
        spellCheck={false}
        style={{
          width: "100%",
          height: 380,
          background: "#0f172a",
          color: "#e2e8f0",
          fontFamily:
            "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace",
          fontSize: 12,
          padding: 12,
          borderRadius: 8,
          whiteSpace: "pre",
        }}
      />
    </div>
  );
}
