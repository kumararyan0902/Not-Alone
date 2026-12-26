import { useCallback, useEffect, useState } from "react";
import {
  type ComponentHealth,
  type HealthResponse,
  type WorkerPingRecord,
  fetchHealth,
  fetchWorkerPing,
  listWorkerPings,
  triggerWorkerPing,
} from "./api";

const COMPONENT_LABELS: Array<[keyof HealthResponse["components"], string]> = [
  ["api", "API"],
  ["database", "Database"],
  ["redis", "Redis"],
  ["worker", "Celery Worker"],
];

function StatusCard({ name, health }: { name: string; health: ComponentHealth | undefined }) {
  const ok = health?.status === "ok";
  return (
    <div className={`card ${ok ? "card-ok" : "card-err"}`}>
      <div className="card-header">
        <strong>{name}</strong>
        <span className={`badge ${ok ? "badge-ok" : "badge-err"}`}>
          {health ? health.status.toUpperCase() : "UNKNOWN"}
        </span>
      </div>
      <div className="detail">{health?.detail ?? "Waiting for health check..."}</div>
      <div className="meta">
        {health ? `Latency: ${health.latency_ms.toFixed(1)} ms` : "—"}
        {health?.migration_current !== undefined && (
          <span> · Migration: {health.migration_current ? "current" : "out of date"}</span>
        )}
      </div>
    </div>
  );
}

export function App() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [httpCode, setHttpCode] = useState<number | null>(null);
  const [pings, setPings] = useState<WorkerPingRecord[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [runningJob, setRunningJob] = useState(false);
  // Kept in React memory only — never read from VITE_* env vars or localStorage.
  const [opsToken, setOpsToken] = useState("");

  const refresh = useCallback(async () => {
    try {
      const result = await fetchHealth();
      setHttpCode(result.statusCode);
      setHealth(result.data);
      setError(null);
    } catch (err) {
      setHttpCode(null);
      setHealth(null);
      setError(err instanceof Error ? err.message : "Failed to reach API");
    }

    try {
      const recent = await listWorkerPings(opsToken);
      setPings(recent);
    } catch {
      // Leave health status visible even when /ops requires a token not entered yet.
    }
  }, [opsToken]);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 15000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  async function handleRunTestJob() {
    setRunningJob(true);
    setError(null);
    try {
      const queued = await triggerWorkerPing(opsToken);
      await refresh();
      for (let i = 0; i < 20; i += 1) {
        await new Promise((resolve) => window.setTimeout(resolve, 750));
        const current = await fetchWorkerPing(queued.id, opsToken);
        if (current.status === "succeeded" || current.status === "failed") {
          break;
        }
      }
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Test job failed");
    } finally {
      setRunningJob(false);
    }
  }

  return (
    <main className="page">
      <header className="header">
        <div>
          <h1>Not-Alone — System Status</h1>
          <p className="subtitle">Stage 0 Foundation Monitor (status endpoints only)</p>
        </div>
        <div className="actions">
          <span className={`badge ${health?.status === "ok" ? "badge-ok" : "badge-err"}`}>
            {health ? `${health.status.toUpperCase()} (HTTP ${httpCode})` : "UNREACHABLE"}
          </span>
          <button type="button" onClick={() => void refresh()}>
            Refresh
          </button>
          <button type="button" onClick={() => void handleRunTestJob()} disabled={runningJob}>
            {runningJob ? "Running job..." : "Run Celery Test Job"}
          </button>
        </div>
      </header>

      {error && <div className="alert">{error}</div>}

      <section className="grid">
        {COMPONENT_LABELS.map(([key, label]) => (
          <StatusCard key={key} name={label} health={health?.components[key]} />
        ))}
      </section>

      <section className="panel">
        <div className="panel-header">
          <h2>Recent Celery Test Jobs</h2>
          <label className="token-input">
            <span>Ops token (optional, memory only):</span>
            <input
              type="password"
              value={opsToken}
              onChange={(e) => setOpsToken(e.target.value)}
              placeholder="Required only if API_ACCESS_TOKEN is set"
              autoComplete="off"
            />
          </label>
        </div>
        {pings.length === 0 ? (
          <p className="subtitle">No worker ping records loaded yet.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Requested</th>
                <th>Status</th>
                <th>Worker</th>
                <th>Duration</th>
                <th>Error</th>
              </tr>
            </thead>
            <tbody>
              {pings.map((p) => (
                <tr key={p.id}>
                  <td>{new Date(p.requested_at).toLocaleString()}</td>
                  <td>{p.status}</td>
                  <td>{p.worker_hostname ?? "—"}</td>
                  <td>{p.duration_ms !== null ? `${p.duration_ms} ms` : "—"}</td>
                  <td>{p.error_message ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <footer className="footer">
        Last checked: {health ? new Date(health.checked_at).toLocaleString() : "—"}
      </footer>
    </main>
  );
}
