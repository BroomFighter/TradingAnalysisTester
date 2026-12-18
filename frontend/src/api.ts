export type Json = Record<string, any>;

async function request<T = Json>(path: string, options: RequestInit = {}): Promise<T> {
  const res = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = body.detail || detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  const type = res.headers.get("content-type") || "";
  if (type.includes("application/json")) return (await res.json()) as T;
  return (await res.text()) as unknown as T;
}

export const api = {
  get: <T = Json>(path: string) => request<T>(path),
  post: <T = Json>(path: string, body: Json = {}) =>
    request<T>(path, { method: "POST", body: JSON.stringify(body) }),
  put: <T = Json>(path: string, body: Json = {}) =>
    request<T>(path, { method: "PUT", body: JSON.stringify(body) }),
  del: <T = Json>(path: string) => request<T>(path, { method: "DELETE" }),
};

export function fmt(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return value.toLocaleString(undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function money(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return "$" + fmt(value, 2);
}

export function pct(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined) return "—";
  return (value > 0 ? "+" : "") + fmt(value, digits) + "%";
}

export function dubaiTime(value: string | number | Date | null | undefined): string {
  if (!value) return "—";
  return new Date(value).toLocaleString("en-GB", {
    timeZone: "Asia/Dubai",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  }) + " Dubai";
}

export function dubaiDate(value: string | number | Date | null | undefined): string {
  if (!value) return "—";
  return new Date(value).toLocaleDateString("en-GB", {
    timeZone: "Asia/Dubai",
    day: "2-digit",
    month: "short",
    year: "numeric",
  });
}

export function dubaiWeekday(value: string | number | Date | null | undefined): string {
  if (!value) return "—";
  return new Date(value).toLocaleDateString("en-GB", {
    timeZone: "Asia/Dubai",
    weekday: "short",
    day: "2-digit",
    month: "short",
  });
}

export function dubaiClock(value: string | number | Date | null | undefined): string {
  if (!value) return "—";
  return new Date(value).toLocaleTimeString("en-GB", {
    timeZone: "Asia/Dubai",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function price(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  const digits = Math.abs(value) >= 100 ? 2 : Math.abs(value) >= 1 ? 4 : 5;
  return value.toLocaleString(undefined, { maximumFractionDigits: digits });
}

export const STATUS_COLOURS: Record<string, string> = {
  ACTIONABLE: "ok",
  "WATCH ONLY": "warn",
  BLOCKED: "bad",
  EXPIRED: "muted",
  "NO TRADE": "muted",
  LIVE: "ok",
  DELAYED: "warn",
  STALE: "bad",
  CLOSED: "muted",
  "NOT CONFIGURED": "muted",
  ERROR: "bad",
  VALIDATED: "ok",
  POOLED: "muted",
  "TRADE ALLOWED": "ok",
  WAIT: "warn",
  "STOP FOR TODAY": "bad",
  "STUDY ONLY": "muted",
  OK: "ok",
  RANGING: "warn",
};

export function useCountdown(target: string | null | undefined) {
  if (!target) return "—";
  const end = new Date(target).getTime();
  const diff = Math.max(0, Math.floor((end - Date.now()) / 1000));
  const h = Math.floor(diff / 3600);
  const m = Math.floor((diff % 3600) / 60);
  const s = diff % 60;
  return h > 0 ? `${h}h ${m}m` : `${m}m ${s}s`;
}
