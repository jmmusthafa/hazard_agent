export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8100";

export type Severity = "info" | "advisory" | "watch" | "warning" | "extreme";

export type Alert = {
  id: string;
  hazard: string;
  severity: Severity;
  headline: string;
  description: string;
  instruction: string;
  area: string;
  issued_at: string | null;
  expires_at: string | null;
  source: string;
  url: string | null;
};

export type Check = {
  hazard: string;
  status: "ok" | "partial" | "no_data" | "error";
  checked_at: string;
  sources: string[];
  errors: string[];
  note: string | null;
  summary: string;
  alerts: Alert[];
};

export type WatchedLocation = {
  name: string;
  lat: number;
  lon: number;
  state: string | null;
  radius_km: number;
  hazards: string[];
  fire_summary: string | null;
  checks: Check[];
};

export type Status = {
  poll_interval_minutes: number;
  watching: boolean;
  clock_warning: string | null;
  locations: WatchedLocation[];
};

export type AskEvent = {
  type: "tool" | "notice" | "answer" | "error";
  text: string;
};

export async function getStatus(signal?: AbortSignal): Promise<Status> {
  return readStatus(await fetch(`${API_URL}/api/status`, { signal, cache: "no-store" }));
}

export async function checkNow(): Promise<Status> {
  return readStatus(await fetch(`${API_URL}/api/check`, { method: "POST" }));
}

async function readStatus(response: Response): Promise<Status> {
  if (!response.ok) throw new Error(`Backend returned ${response.status}`);
  return response.json();
}

/** Stream agent events (one JSON object per line) as they arrive. */
export async function* askAgent(question: string): AsyncGenerator<AskEvent> {
  const response = await fetch(`${API_URL}/api/ask`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
  });
  if (!response.ok || !response.body) throw new Error(`Backend returned ${response.status}`);

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += value;
    const lines = buffer.split("\n");
    buffer = lines.pop() ?? "";
    for (const line of lines) if (line) yield JSON.parse(line) as AskEvent;
  }
}

export function label(value: string): string {
  const text = value.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function formatTime(value: string | null): string {
  if (!value) return "not stated";
  return new Date(value).toLocaleString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZoneName: "short",
  });
}
