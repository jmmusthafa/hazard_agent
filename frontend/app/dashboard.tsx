"use client";

import { useEffect, useState } from "react";
import {
  API_URL,
  checkNow,
  formatTime,
  getStatus,
  label,
  type Alert,
  type Check,
  type Severity,
  type Status,
  type WatchedLocation,
} from "@/lib/api";

const REFRESH_MS = 30_000;

const SEVERITY_COLOR: Record<Severity, string> = {
  extreme: "text-warning",
  warning: "text-warning",
  watch: "text-watch",
  advisory: "text-advisory",
  info: "text-muted",
};

export function Dashboard() {
  const [status, setStatus] = useState<Status | null>(null);
  const [failed, setFailed] = useState(false);
  const [checking, setChecking] = useState(false);
  const [now, setNow] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const refresh = () =>
      getStatus(controller.signal)
        .then((next) => {
          setStatus(next);
          setFailed(false);
        })
        .catch(() => {
          if (!controller.signal.aborted) setFailed(true);
        })
        .finally(() => setNow(Date.now()));
    refresh();
    const timer = setInterval(refresh, REFRESH_MS);
    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, []);

  async function onCheck() {
    setChecking(true);
    try {
      setStatus(await checkNow());
      setFailed(false);
    } catch {
      setFailed(true);
    } finally {
      setNow(Date.now());
      setChecking(false);
    }
  }

  return (
    <div className="min-w-0">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Hazard Watch</h1>
          <p className="mt-1 text-muted">{scheduleText(status)}</p>
        </div>
        <button
          type="button"
          onClick={onCheck}
          disabled={checking}
          className="min-h-11 rounded-md bg-accent px-4 font-medium text-accent-ink disabled:opacity-60"
        >
          {checking ? "Checking…" : "Check now"}
        </button>
      </header>

      <div role="status">
        {failed && (
          <Notice>
            Can’t reach the backend at {API_URL}.
            {status ? " The results below may be out of date." : " Start it, then reload."}
          </Notice>
        )}
        {status?.clock_warning && <Notice>{status.clock_warning}</Notice>}
      </div>

      {!status && !failed && <p className="mt-8 text-muted">Loading…</p>}
      {status?.locations.map((location) => (
        <LocationSection
          key={location.name}
          location={location}
          staleBefore={now - status.poll_interval_minutes * 2 * 60_000}
        />
      ))}
    </div>
  );
}

function scheduleText(status: Status | null): string {
  if (!status) return "Public alerts for the places you watch";
  return status.watching
    ? `Checks every ${status.poll_interval_minutes} minutes`
    : "Automatic checks are off";
}

function Notice({ children }: { children: React.ReactNode }) {
  return (
    <p className="mt-4 rounded-md border border-watch bg-card px-4 py-3 text-watch">{children}</p>
  );
}

function LocationSection({
  location,
  staleBefore,
}: {
  location: WatchedLocation;
  staleBefore: number;
}) {
  const alerts = location.checks
    .flatMap((check) => check.alerts)
    // NWS can return one alert for two hazards, such as a Red Flag Warning.
    .filter((alert, i, all) => all.findIndex((other) => other.id === alert.id) === i);

  return (
    <section className="mt-8">
      <h2 className="text-lg font-semibold">{location.name}</h2>
      <p className="text-sm text-muted">
        {location.lat.toFixed(2)}, {location.lon.toFixed(2)}
        {location.state && `, ${location.state}`}. Within {location.radius_km} km.
      </p>

      <ul className="mt-3 divide-y divide-line rounded-lg border border-line bg-card">
        {location.hazards.map((hazard) => (
          <HazardRow
            key={hazard}
            hazard={hazard}
            check={location.checks.find((check) => check.hazard === hazard)}
            staleBefore={staleBefore}
          />
        ))}
      </ul>

      {alerts.length > 0 && (
        <>
          <h3 className="mt-6 font-semibold">Active alerts</h3>
          <ul className="mt-3 space-y-3">
            {alerts.map((alert) => (
              <AlertCard key={alert.id} alert={alert} />
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function outcome(check: Check | undefined, stale: boolean): { text: string; color: string } {
  if (!check) return { text: "Not checked yet", color: "text-muted" };
  if (check.status === "error") return { text: "Could not check", color: "text-watch" };
  if (check.status === "no_data") return { text: "No data here", color: "text-watch" };
  if (check.alerts.length > 0) {
    const worst = check.alerts[0].severity; // the API sorts by severity
    return { text: `${check.alerts.length} active`, color: SEVERITY_COLOR[worst] };
  }
  if (check.status === "partial") return { text: "Partly checked", color: "text-watch" };
  if (stale) return { text: "Out of date", color: "text-watch" };
  return { text: "No alerts", color: "text-clear" };
}

function HazardRow({
  hazard,
  check,
  staleBefore,
}: {
  hazard: string;
  check: Check | undefined;
  staleBefore: number;
}) {
  const stale = !!check && Date.parse(check.checked_at) < staleBefore;
  const { text, color } = outcome(check, stale);
  return (
    <li className="px-4 py-3">
      <div className="flex items-baseline justify-between gap-4">
        <span className="font-medium">{label(hazard)}</span>
        <span className={`shrink-0 font-medium ${color}`}>{text}</span>
      </div>
      {check && (
        <div className="mt-1 text-sm text-muted">
          {check.errors.length > 0 && <p>Could not check {check.errors.join("; ")}</p>}
          {check.note && <p>{check.note}</p>}
          <p>
            {check.sources.length > 0 && `${check.sources.join(", ")}. `}
            {stale ? "Last checked" : "Checked"} {formatTime(check.checked_at)}
          </p>
        </div>
      )}
    </li>
  );
}

function AlertCard({ alert }: { alert: Alert }) {
  const safeUrl = alert.url?.startsWith("https://") ? alert.url : null;
  return (
    <li className="rounded-lg border border-line bg-card p-4">
      <p className={`text-sm font-semibold ${SEVERITY_COLOR[alert.severity]}`}>
        {label(alert.severity)}
      </p>
      <p className="mt-1 font-medium">{alert.headline}</p>
      <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-sm">
        <dt className="text-muted">Area</dt>
        <dd>{alert.area || "not stated"}</dd>
        <dt className="text-muted">Issued</dt>
        <dd>{formatTime(alert.issued_at)}</dd>
        <dt className="text-muted">Expires</dt>
        <dd>{formatTime(alert.expires_at)}</dd>
        <dt className="text-muted">Source</dt>
        <dd>
          {safeUrl ? (
            <a
              href={safeUrl}
              target="_blank"
              rel="noreferrer"
              className="text-accent underline underline-offset-2"
            >
              {alert.source}
            </a>
          ) : (
            alert.source
          )}
        </dd>
      </dl>
      {(alert.description || alert.instruction) && (
        <details className="mt-3 text-sm">
          <summary className="cursor-pointer text-accent">Full text</summary>
          <p className="mt-2 whitespace-pre-line">
            {[alert.description, alert.instruction].filter(Boolean).join("\n\n")}
          </p>
        </details>
      )}
    </li>
  );
}
