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

export type SearchRegion = "india" | "global";
export type BlockCategory = "review" | "listicle" | "social" | "video" | "other";

export interface DiscoveryRun {
  id: string;
  provider: string;
  category: string;
  region: SearchRegion | string;
  query: string;
  append_saas: boolean;
  status: "succeeded" | "failed" | string;
  raw_result_count: number;
  blocked_count: number;
  duplicate_count: number;
  candidate_count: number;
  error_message: string | null;
  created_at: string;
}

export interface Competitor {
  id: string;
  domain: string;
  display_name: string;
  discovered_region: "india" | "global" | "both" | string;
  category: string;
  source_url: string;
  source_title: string | null;
  source_snippet: string | null;
  relevance_score: number | null;
  is_selected: boolean;
  selected_at: string | null;
  is_multi_product_domain: boolean;
  multi_product_reason: string | null;
  observed_urls: string[];
  created_at: string;
  updated_at: string;
}

export interface DiscoveryCandidate extends Competitor {
  rank: number;
  merged_urls: string[];
  duplicate_count: number;
}

export interface BlockedHit {
  url: string;
  domain: string;
  title: string;
  matched_rule: string;
  category: BlockCategory | string;
  reason: string | null;
}

export interface DiscoveryRunDetail {
  run: DiscoveryRun;
  candidates: DiscoveryCandidate[];
  blocked_hits: BlockedHit[];
}

export interface BlockedDomain {
  id: string;
  domain: string;
  category: BlockCategory | string;
  reason: string | null;
  created_at: string;
}

async function readErrorDetail(response: Response, fallback: string): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: string };
    if (body?.detail) {
      return `HTTP ${response.status}: ${body.detail}`;
    }
  } catch {
    // Ignore non-JSON error body.
  }
  return `HTTP ${response.status}: ${fallback}`;
}

export async function runDiscoverySearch(
  params: { category: string; region: SearchRegion; append_saas: boolean },
  opsToken: string,
): Promise<DiscoveryRunDetail> {
  const response = await fetch(`${API_BASE}/api/v1/discovery/search`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...authHeaders(opsToken),
    },
    body: JSON.stringify(params),
  });
  if (!response.ok) {
    throw new Error(await readErrorDetail(response, "discovery search failed"));
  }
  return (await response.json()) as DiscoveryRunDetail;
}

export async function listDiscoveryRuns(opsToken: string): Promise<DiscoveryRun[]> {
  const response = await fetch(`${API_BASE}/api/v1/discovery/runs?limit=10`, {
    headers: authHeaders(opsToken),
  });
  if (!response.ok) {
    throw new Error(await readErrorDetail(response, "could not load recent searches"));
  }
  return (await response.json()) as DiscoveryRun[];
}

export async function fetchDiscoveryRun(
  runId: string,
  opsToken: string,
): Promise<DiscoveryRunDetail> {
  const response = await fetch(`${API_BASE}/api/v1/discovery/runs/${runId}`, {
    headers: authHeaders(opsToken),
  });
  if (!response.ok) {
    throw new Error(await readErrorDetail(response, "could not load search details"));
  }
  return (await response.json()) as DiscoveryRunDetail;
}

export async function listSelectedCompetitors(opsToken: string): Promise<Competitor[]> {
  const response = await fetch(`${API_BASE}/api/v1/discovery/competitors?selected_only=true`, {
    headers: authHeaders(opsToken),
  });
  if (!response.ok) {
    throw new Error(await readErrorDetail(response, "could not load selected competitors"));
  }
  return (await response.json()) as Competitor[];
}

export async function setCompetitorSelection(
  competitorId: string,
  isSelected: boolean,
  opsToken: string,
): Promise<Competitor> {
  const response = await fetch(`${API_BASE}/api/v1/discovery/competitors/${competitorId}`, {
    method: "PATCH",
    headers: {
      "Content-Type": "application/json",
      ...authHeaders(opsToken),
    },
    body: JSON.stringify({ is_selected: isSelected }),
  });
  if (!response.ok) {
    throw new Error(await readErrorDetail(response, "could not update selection"));
  }
  return (await response.json()) as Competitor;
}

export async function listBlocklist(opsToken: string): Promise<BlockedDomain[]> {
  const response = await fetch(`${API_BASE}/api/v1/discovery/blocklist`, {
    headers: authHeaders(opsToken),
  });
  if (!response.ok) {
    throw new Error(await readErrorDetail(response, "could not load blocklist"));
  }
  return (await response.json()) as BlockedDomain[];
}

export async function addBlocklistEntry(
  payload: { domain: string; category: BlockCategory; reason?: string },
  opsToken: string,
): Promise<BlockedDomain> {
  const response = await fetch(`${API_BASE}/api/v1/discovery/blocklist`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...authHeaders(opsToken),
    },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    throw new Error(await readErrorDetail(response, "could not add domain to blocklist"));
  }
  return (await response.json()) as BlockedDomain;
}

export async function deleteBlocklistEntry(entryId: string, opsToken: string): Promise<void> {
  const response = await fetch(`${API_BASE}/api/v1/discovery/blocklist/${entryId}`, {
    method: "DELETE",
    headers: authHeaders(opsToken),
  });
  if (!response.ok) {
    throw new Error(await readErrorDetail(response, "could not remove blocklist entry"));
  }
}
