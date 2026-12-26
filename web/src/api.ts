export interface ComponentHealth {
  status: "ok" | "error";
  latency_ms: number;
  detail: string;
  migration_revision?: string | null;
  migration_expected_head?: string | null;
  migration_current?: boolean;
  workers?: string[];
}

export interface WorkerPingRecord {
  id: string;
  celery_task_id: string | null;
  status: "queued" | "succeeded" | "failed" | string;
  requested_at: string;
  completed_at: string | null;
  worker_hostname: string | null;
  duration_ms: number | null;
  error_message: string | null;
}

export interface HealthResponse {
  status: "ok" | "degraded";
  checked_at: string;
  components: {
    api: ComponentHealth;
    database: ComponentHealth;
    redis: ComponentHealth;
    worker: ComponentHealth;
  };
  latest_worker_ping: WorkerPingRecord | null;
}

// Public base URL only (never put API_ACCESS_TOKEN in any VITE_* variable).
const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/+$/, "");

function authHeaders(opsToken: string): Record<string, string> {
  const trimmed = opsToken.trim();
  return trimmed ? { "X-API-Token": trimmed } : {};
}

export async function fetchHealth(): Promise<{ statusCode: number; data: HealthResponse }> {
  const response = await fetch(`${API_BASE}/api/v1/health`);
  const data = (await response.json()) as HealthResponse;
  return { statusCode: response.status, data };
}

export async function triggerWorkerPing(opsToken: string): Promise<WorkerPingRecord> {
  const response = await fetch(`${API_BASE}/api/v1/ops/ping-worker`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...authHeaders(opsToken),
    },
  });
  if (!response.ok) {
    throw new Error(`HTTP ${response.status}: could not trigger Celery test job`);
  }
  return (await response.json()) as WorkerPingRecord;
}

export async function fetchWorkerPing(
  pingId: string,
  opsToken: string,
): Promise<WorkerPingRecord> {
  const response = await fetch(`${API_BASE}/api/v1/ops/ping-worker/${pingId}`, {
    headers: authHeaders(opsToken),
  });
  if (!response.ok) {
    throw new Error(`HTTP ${response.status}: could not read worker ping status`);
  }
  return (await response.json()) as WorkerPingRecord;
}

export async function listWorkerPings(opsToken: string): Promise<WorkerPingRecord[]> {
  const response = await fetch(`${API_BASE}/api/v1/ops/ping-worker`, {
    headers: authHeaders(opsToken),
  });
  if (!response.ok) {
    throw new Error(`HTTP ${response.status}: could not load recent worker pings`);
  }
  return (await response.json()) as WorkerPingRecord[];
}
