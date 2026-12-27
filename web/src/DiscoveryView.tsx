import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  type BlockCategory,
  type BlockedDomain,
  type Competitor,
  type DiscoveryRun,
  type DiscoveryRunDetail,
  type SearchRegion,
  addBlocklistEntry,
  deleteBlocklistEntry,
  fetchDiscoveryRun,
  listBlocklist,
  listDiscoveryRuns,
  listSelectedCompetitors,
  runDiscoverySearch,
  setCompetitorSelection,
} from "./api";

const BLOCK_CATEGORIES: BlockCategory[] = ["review", "listicle", "social", "video", "other"];

function safeHref(url: string): string | null {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.toString() : null;
  } catch {
    return null;
  }
}

export function DiscoveryView({ opsToken }: { opsToken: string }) {
  const [category, setCategory] = useState("");
  const [region, setRegion] = useState<SearchRegion>("india");
  const [appendSaas, setAppendSaas] = useState(true);

  const [searching, setSearching] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [activeDetail, setActiveDetail] = useState<DiscoveryRunDetail | null>(null);
  const [runs, setRuns] = useState<DiscoveryRun[]>([]);
  const [selected, setSelected] = useState<Competitor[]>([]);
  const [blocklist, setBlocklist] = useState<BlockedDomain[]>([]);

  const [quickBlockCategory, setQuickBlockCategory] = useState<Record<string, BlockCategory>>({});
  const [newBlockDomain, setNewBlockDomain] = useState("");
  const [newBlockCategory, setNewBlockCategory] = useState<BlockCategory>("review");
  const [newBlockReason, setNewBlockReason] = useState("");

  const autoLoadedTokenRef = useRef<string | null>(null);

  const loadAll = useCallback(async () => {
    try {
      const [recentRuns, selectedRows, blockRows] = await Promise.all([
        listDiscoveryRuns(opsToken),
        listSelectedCompetitors(opsToken),
        listBlocklist(opsToken),
      ]);
      setRuns(recentRuns);
      setSelected(selectedRows);
      setBlocklist(blockRows);
      setError(null);

      if (recentRuns.length > 0 && autoLoadedTokenRef.current !== opsToken) {
        autoLoadedTokenRef.current = opsToken;
        const latestSucceeded = recentRuns.find((r) => r.status === "succeeded");
        if (latestSucceeded) {
          const detail = await fetchDiscoveryRun(latestSucceeded.id, opsToken);
          setActiveDetail(detail);
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load discovery data");
    }
  }, [opsToken]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  async function handleSearch(e: FormEvent) {
    e.preventDefault();
    const trimmed = category.trim();
    if (!trimmed) {
      setError("Enter a product category first.");
      return;
    }
    setSearching(true);
    setError(null);
    setNotice(null);
    try {
      const detail = await runDiscoverySearch(
        { category: trimmed, region, append_saas: appendSaas },
        opsToken,
      );
      setActiveDetail(detail);
      const [recentRuns, selectedRows] = await Promise.all([
        listDiscoveryRuns(opsToken),
        listSelectedCompetitors(opsToken),
      ]);
      setRuns(recentRuns);
      setSelected(selectedRows);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Discovery search failed");
      try {
        setRuns(await listDiscoveryRuns(opsToken));
      } catch {
        // Keep original search error visible.
      }
    } finally {
      setSearching(false);
    }
  }

  async function handleOpenRun(runId: string) {
    setError(null);
    setNotice(null);
    try {
      setActiveDetail(await fetchDiscoveryRun(runId, opsToken));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load saved search");
    }
  }

  async function handleToggleSelect(competitorId: string, nextValue: boolean) {
    setError(null);
    setNotice(null);
    try {
      const updated = await setCompetitorSelection(competitorId, nextValue, opsToken);
      setActiveDetail((prev) =>
        prev
          ? {
              ...prev,
              candidates: prev.candidates.map((c) =>
                c.id === competitorId
                  ? { ...c, is_selected: updated.is_selected, selected_at: updated.selected_at }
                  : c,
              ),
            }
          : prev,
      );
      setSelected(await listSelectedCompetitors(opsToken));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save selection");
    }
  }

  async function handleQuickBlock(domain: string) {
    const chosenCat = quickBlockCategory[domain] ?? "review";
    setError(null);
    setNotice(null);
    try {
      await addBlocklistEntry(
        { domain, category: chosenCat, reason: "Blocked from discovery screen" },
        opsToken,
      );
      setBlocklist(await listBlocklist(opsToken));
      setNotice(
        `Added ${domain} to blocklist (${chosenCat}). It will be filtered out on future searches.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not block domain");
    }
  }

  async function handleAddBlocklist(e: FormEvent) {
    e.preventDefault();
    if (!newBlockDomain.trim()) {
      setError("Enter a domain or URL to block.");
      return;
    }
    setError(null);
    setNotice(null);
    try {
      const added = await addBlocklistEntry(
        {
          domain: newBlockDomain.trim(),
          category: newBlockCategory,
          reason: newBlockReason.trim() || undefined,
        },
        opsToken,
      );
      setNewBlockDomain("");
      setNewBlockReason("");
      setBlocklist(await listBlocklist(opsToken));
      setNotice(`Added ${added.domain} (${added.category}) to blocklist.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not add blocklist entry");
    }
  }

  async function handleRemoveBlocklist(entry: BlockedDomain) {
    setError(null);
    setNotice(null);
    try {
      await deleteBlocklistEntry(entry.id, opsToken);
      setBlocklist(await listBlocklist(opsToken));
      setNotice(`Removed ${entry.domain} from blocklist.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not remove blocklist entry");
    }
  }

  const run = activeDetail?.run;
  const emptySlots = run && run.status === "succeeded" ? Math.max(0, 10 - run.candidate_count) : 0;

  return (
    <div className="stack">
      <section className="panel">
        <h2>Discover Competitor Domains</h2>
        <p className="subtitle">
          Searches Tavily (basic depth, max 20 results, no exclude_domains sent — blocklist runs
          locally so you can inspect every filtered hit). ~1 credit per search.
        </p>
        <form className="search-form" onSubmit={(e) => void handleSearch(e)}>
          <input
            type="text"
            className="category-input"
            value={category}
            onChange={(e) => setCategory(e.target.value)}
            placeholder="Product category (e.g. GST billing software, B2B CRM software)"
            maxLength={120}
          />
          <select
            value={region}
            onChange={(e) => setRegion(e.target.value as SearchRegion)}
            aria-label="Target region"
          >
            <option value="india">India</option>
            <option value="global">Global</option>
          </select>
          <label className="checkbox-label">
            <input
              type="checkbox"
              checked={appendSaas}
              onChange={(e) => setAppendSaas(e.target.checked)}
            />
            <span>Append "SaaS"</span>
          </label>
          <button type="submit" disabled={searching}>
            {searching ? "Searching..." : "Search"}
          </button>
        </form>
      </section>

      {error && <div className="alert">{error}</div>}
      {notice && <div className="notice">{notice}</div>}

      {runs.length > 0 && (
        <section className="panel">
          <h3>Recent Searches (click to reload — 0 credits)</h3>
          <div className="run-chips">
            {runs.map((r) => (
              <button
                key={r.id}
                type="button"
                className={`chip ${run?.id === r.id ? "chip-active" : ""}`}
                onClick={() => void handleOpenRun(r.id)}
              >
                {r.category} · {r.region} ·{" "}
                {r.status === "succeeded"
                  ? `${r.candidate_count}/10 (${r.blocked_count} blocked)`
                  : "failed"}
              </button>
            ))}
          </div>
        </section>
      )}

      {activeDetail && run && (
        <>
          <section className="panel">
            <div className="panel-header">
              <h2>Candidate Domains</h2>
              <span className="meta">
                Query: <strong>{run.query}</strong>
              </span>
            </div>
            <p className="subtitle">
              Raw: {run.raw_result_count} · Blocked locally: {run.blocked_count} · Duplicates
              merged: {run.duplicate_count} · Shown: {run.candidate_count}/10
              {emptySlots > 0 ? ` (${emptySlots} empty slot${emptySlots === 1 ? "" : "s"})` : ""}
            </p>
            {run.status === "failed" ? (
              <div className="alert">{run.error_message ?? "Search failed."}</div>
            ) : activeDetail.candidates.length === 0 ? (
              <p className="subtitle">No unblocked competitor domains returned for this search.</p>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Select</th>
                      <th>#</th>
                      <th>Domain & Summary</th>
                      <th>Score</th>
                      <th>Block</th>
                    </tr>
                  </thead>
                  <tbody>
                    {activeDetail.candidates.map((c) => {
                      const href = safeHref(`https://${c.domain}`);
                      const blockCat = quickBlockCategory[c.domain] ?? "review";
                      return (
                        <tr key={c.id}>
                          <td>
                            <input
                              type="checkbox"
                              checked={c.is_selected}
                              onChange={(e) => void handleToggleSelect(c.id, e.target.checked)}
                              aria-label={`Select ${c.domain}`}
                            />
                          </td>
                          <td>{c.rank}</td>
                          <td>
                            <div className="domain-line">
                              {href ? (
                                <a href={href} target="_blank" rel="noopener noreferrer">
                                  <strong>{c.domain}</strong>
                                </a>
                              ) : (
                                <strong>{c.domain}</strong>
                              )}
                              <span className="badge badge-region">{c.discovered_region}</span>
                              {c.is_multi_product_domain && (
                                <span
                                  className="badge badge-warn"
                                  title={c.multi_product_reason ?? "Multiple products detected"}
                                >
                                  Multi-product domain
                                </span>
                              )}
                            </div>
                            {c.source_title && <div className="detail">{c.source_title}</div>}
                            {c.source_snippet && <div className="meta">{c.source_snippet}</div>}
                            {c.is_multi_product_domain && c.multi_product_reason && (
                              <div className="warn-text">{c.multi_product_reason}</div>
                            )}
                            <details className="merged-details">
                              <summary>
                                Merged URLs ({c.merged_urls.length})
                                {c.duplicate_count > 0
                                  ? ` · ${c.duplicate_count} duplicate(s) collapsed`
                                  : ""}
                              </summary>
                              <ul className="url-list">
                                {c.merged_urls.map((u) => {
                                  const uHref = safeHref(u);
                                  return (
                                    <li key={u}>
                                      {uHref ? (
                                        <a href={uHref} target="_blank" rel="noopener noreferrer">
                                          {u}
                                        </a>
                                      ) : (
                                        u
                                      )}
                                    </li>
                                  );
                                })}
                              </ul>
                            </details>
                          </td>
                          <td>
                            {c.relevance_score !== null ? c.relevance_score.toFixed(2) : "—"}
                          </td>
                          <td>
                            <div className="inline-block-action">
                              <select
                                value={blockCat}
                                onChange={(e) =>
                                  setQuickBlockCategory((prev) => ({
                                    ...prev,
                                    [c.domain]: e.target.value as BlockCategory,
                                  }))
                                }
                                aria-label={`Block category for ${c.domain}`}
                              >
                                {BLOCK_CATEGORIES.map((cat) => (
                                  <option key={cat} value={cat}>
                                    {cat}
                                  </option>
                                ))}
                              </select>
                              <button
                                type="button"
                                onClick={() => void handleQuickBlock(c.domain)}
                              >
                                Block
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="panel">
            <details open={activeDetail.blocked_hits.length > 0}>
              <summary className="panel-summary">
                Blocked Locally in This Search ({activeDetail.blocked_hits.length})
              </summary>
              {activeDetail.blocked_hits.length === 0 ? (
                <p className="subtitle">No results matched the blocklist in this search.</p>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Domain</th>
                        <th>Matching Rule</th>
                        <th>Category</th>
                        <th>Blocked URL & Title</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeDetail.blocked_hits.map((hit, idx) => {
                        const hitHref = safeHref(hit.url);
                        return (
                          <tr key={`${hit.url}-${idx}`}>
                            <td>{hit.domain}</td>
                            <td>
                              <code>{hit.matched_rule}</code>
                            </td>
                            <td>
                              <span className="badge badge-region">{hit.category}</span>
                            </td>
                            <td>
                              <div className="detail">{hit.title || "—"}</div>
                              <div className="meta">
                                {hitHref ? (
                                  <a href={hitHref} target="_blank" rel="noopener noreferrer">
                                    {hit.url}
                                  </a>
                                ) : (
                                  hit.url
                                )}
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </details>
          </section>
        </>
      )}

      <section className="panel">
        <div className="panel-header">
          <h2>Selected Competitors ({selected.length})</h2>
          <span className="meta">Stored in PostgreSQL (survives backend restart)</span>
        </div>
        {selected.length === 0 ? (
          <p className="subtitle">No competitors selected yet. Check rows above to save them.</p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Domain</th>
                  <th>Region</th>
                  <th>Category</th>
                  <th>Flags</th>
                  <th>Selected At</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {selected.map((c) => {
                  const href = safeHref(`https://${c.domain}`);
                  return (
                    <tr key={c.id}>
                      <td>
                        {href ? (
                          <a href={href} target="_blank" rel="noopener noreferrer">
                            <strong>{c.domain}</strong>
                          </a>
                        ) : (
                          <strong>{c.domain}</strong>
                        )}
                      </td>
                      <td>{c.discovered_region}</td>
                      <td>{c.category}</td>
                      <td>
                        {c.is_multi_product_domain ? (
                          <span className="badge badge-warn" title={c.multi_product_reason ?? ""}>
                            Multi-product domain
                          </span>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td>
                        {c.selected_at ? new Date(c.selected_at).toLocaleString() : "—"}
                      </td>
                      <td>
                        <button
                          type="button"
                          onClick={() => void handleToggleSelect(c.id, false)}
                        >
                          Unselect
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="panel">
        <details>
          <summary className="panel-summary">
            Editable Blocklist ({blocklist.length} domains)
          </summary>
          <form className="search-form blocklist-form" onSubmit={(e) => void handleAddBlocklist(e)}>
            <input
              type="text"
              value={newBlockDomain}
              onChange={(e) => setNewBlockDomain(e.target.value)}
              placeholder="Domain or URL (e.g. capterra.in)"
            />
            <select
              value={newBlockCategory}
              onChange={(e) => setNewBlockCategory(e.target.value as BlockCategory)}
              aria-label="New blocklist category"
            >
              {BLOCK_CATEGORIES.map((cat) => (
                <option key={cat} value={cat}>
                  {cat}
                </option>
              ))}
            </select>
            <input
              type="text"
              value={newBlockReason}
              onChange={(e) => setNewBlockReason(e.target.value)}
              placeholder="Reason (optional)"
              maxLength={255}
            />
            <button type="submit">Add</button>
          </form>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Domain</th>
                  <th>Category</th>
                  <th>Reason</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {blocklist.map((entry) => (
                  <tr key={entry.id}>
                    <td>
                      <code>{entry.domain}</code>
                    </td>
                    <td>
                      <span className="badge badge-region">{entry.category}</span>
                    </td>
                    <td>{entry.reason ?? "—"}</td>
                    <td>
                      <button
                        type="button"
                        onClick={() => void handleRemoveBlocklist(entry)}
                      >
                        Remove
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      </section>
    </div>
  );
}
