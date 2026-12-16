import { createContext, useContext, useEffect, useRef, useState } from "react";
import { api, streamUrl } from "./api.js";

// The user the visitor is "acting as" (no login in this project).
export const UserContext = createContext({ userId: null, user: null, setUserId: () => {} });
export const useActingUser = () => useContext(UserContext);

// GET a path and keep the result; call reload() to fetch again.
export function useApi(path, deps = []) {
  const [state, setState] = useState({ loading: true, data: null, error: null });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    api.get(path).then((r) => {
      if (!alive) return;
      setState({ loading: false, data: r.ok ? r.data : null, error: r.ok ? null : r.data });
    });
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, tick, ...deps]);
  return { ...state, reload: () => setTick((t) => t + 1) };
}

// Subscribe to a Server-Sent Events stream. `handlers` maps event name -> function(data).
// The browser's EventSource reconnects by itself if the connection drops.
export function useEventSource(path, handlers) {
  const ref = useRef(handlers);
  ref.current = handlers;
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    if (!path) return;
    const es = new EventSource(streamUrl(path));
    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false);
    const names = Object.keys(ref.current);
    const listeners = names.map((name) => {
      const fn = (e) => ref.current[name]?.(JSON.parse(e.data));
      es.addEventListener(name, fn);
      return [name, fn];
    });
    return () => {
      listeners.forEach(([n, fn]) => es.removeEventListener(n, fn));
      es.close();
    };
  }, [path]);
  return connected;
}

// Re-render every `ms` milliseconds (for countdowns).
export function useNow(ms = 250) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(id);
  }, [ms]);
  return now;
}

export function useInterval(fn, ms, active = true) {
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => ref.current(), ms);
    return () => clearInterval(id);
  }, [ms, active]);
}

// ---- formatting ----------------------------------------------------------------
const moneyFmt = new Intl.NumberFormat(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 2 });
export const money = (v) => (v === null || v === undefined ? "–" : moneyFmt.format(Number(v)));

export function timeLeft(ms) {
  if (ms <= 0) return "ended";
  const s = Math.floor(ms / 1000);
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${String(sec).padStart(2, "0")}s`;
  return `${sec}s`;
}

export const when = (iso) => (iso ? new Date(iso).toLocaleString() : "–");
export const clock = (iso) => (iso ? new Date(iso).toLocaleTimeString() : "–");
