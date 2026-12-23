import { Fragment, useEffect, useMemo, useState } from "react";

import {
  useArchivePlaybook,
  useCreatePlaybook,
  usePlaybookDetail,
  usePlaybooks,
  useUpdatePlaybook,
  type PlaybookCardIn,
  type PlaybookCardSummaryOut,
  type PlaybookDetailOut,
} from "../api/buildHooks";
import { useTheses } from "../api/hooks";
import { LIMITS } from "../api/limits";
import { ErrorToast } from "../components/ErrorToast";
import { fmtDate, STATE_CLASS, STATE_LABEL, verdictLabel } from "../util/format";
import { businessTypeLabel, errText } from "../workbench/format";
import "./build.css";

export interface PlaybooksPageProps {
  playbookId?: string | null;
  asof?: string | null;
  onOpenPlaybook?: (playbookId: string | null) => void;
  onSelectThesis?: (thesisId: string, tab?: "build" | "monitor") => void;
}

interface CardOrderDraft {
  thesis_id: string;
  role_note: string;
}

function fmtRet(v: number | null | undefined): string {
  if (v == null) return "—";
  const sign = v > 0 ? "+" : "";
  return `${sign}${v.toFixed(1)}%`;
}

/** What a card tile leaves out: members matched to no company, and voting members with no price for a return. */
function cardGapText(c: PlaybookCardSummaryOut): string {
  const w = c.unpriced_1w_count ?? 0;
  const m = c.unpriced_1m_count ?? 0;
  const unmatched = c.unmatched_count ?? 0;
  const returns = [w > 0 && `1W leaves out ${w}`, m > 0 && `1M leaves out ${m}`].filter(Boolean).join(", ");
  return [
    unmatched > 0 && `${unmatched} not matched to a company`,
    returns && `${returns} of ${c.voting_count} with no price that far back`,
  ]
    .filter(Boolean)
    .join(" · ");
}

function retClass(v: number | null | undefined): string {
  if (v == null || v === 0) return "";
  return v > 0 ? "pos" : "neg";
}

function PlaybookEditorModal({
  mode,
  initial,
  onSaved,
  onClose,
}: {
  mode: "create" | "edit";
  initial?: PlaybookDetailOut | null;
  onSaved: (pb: PlaybookDetailOut) => void;
  onClose: () => void;
}) {
  const thesesQ = useTheses(false);
  const allTheses = thesesQ.data ?? [];

  const [name, setName] = useState(initial?.name ?? "");
  const [narrative, setNarrative] = useState(initial?.narrative ?? "");
  const [cards, setCards] = useState<CardOrderDraft[]>(() =>
    (initial?.cards ?? [])
      .slice()
      .sort((a, b) => a.position - b.position)
      .map((c) => ({ thesis_id: c.thesis_id, role_note: c.role_note ?? "" })),
  );
  const [pickId, setPickId] = useState("");

  const createMut = useCreatePlaybook();
  const updateMut = useUpdatePlaybook(initial?.id ?? "");
  const busy = createMut.isPending || updateMut.isPending;
  const err = createMut.error ?? updateMut.error;

  const pickedIds = new Set(cards.map((c) => c.thesis_id));
  const available = allTheses.filter((t) => !pickedIds.has(t.id));
  const nameById = new Map(allTheses.map((t) => [t.id, t.name]));
  for (const c of initial?.cards ?? []) {
    if (!nameById.has(c.thesis_id)) nameById.set(c.thesis_id, c.name);
  }

  const move = (idx: number, dir: -1 | 1) => {
    const j = idx + dir;
    if (j < 0 || j >= cards.length) return;
    setCards((prev) => {
      const next = [...prev];
      [next[idx], next[j]] = [next[j], next[idx]];
      return next;
    });
  };

  const handleSave = async () => {
    const payloadCards: PlaybookCardIn[] = cards.map((c, idx) => ({
      thesis_id: c.thesis_id,
      position: idx,
      role_note: c.role_note.trim() || null,
    }));

    try {
      const out =
        mode === "create"
          ? await createMut.mutateAsync({
              name: name.trim(),
              narrative: narrative.trim(),
              cards: payloadCards,
            })
          : await updateMut.mutateAsync({
              name: name.trim(),
              narrative: narrative.trim(),
              cards: payloadCards,
            });
      onSaved(out);
    } catch {
      // Mutation error is surfaced via createMut.error / updateMut.error in the modal.
    }
  };

  return (
    <div className="bs-modal-backdrop" role="dialog" aria-modal="true" aria-label="Playbook Editor">
      <div className="bs-modal" style={{ maxWidth: 680 }}>
        <div className="bs-modal-head">
          <h2>{mode === "create" ? "Create Umbrella Playbook" : "Edit Umbrella Playbook"}</h2>
          <button type="button" className="bs-btn ghost sm" onClick={onClose}>
            ✕ Close
          </button>
        </div>

        <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="bs-metric-k">Playbook name</span>
          <input
            className="bs-input"
            aria-label="Playbook title"
            maxLength={LIMITS.line}
            placeholder="e.g. AI Power & Grid Bottlenecks"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </label>

        <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="bs-metric-k">Macro narrative (optional)</span>
          <textarea
            className="bs-textarea"
            aria-label="Playbook narrative"
            maxLength={LIMITS.prose}
            rows={3}
            placeholder="How capital rotates across these sibling cards…"
            value={narrative}
            onChange={(e) => setNarrative(e.target.value)}
          />
        </label>

        <div className="bs-bp-card">
          <div className="bs-rail-h">
            <span>Ordered sibling cards (capital-rotation sequence)</span>
          </div>

          <div style={{ display: "flex", gap: 6 }}>
            <select
              className="bs-select"
              style={{ flex: 1 }}
              aria-label="Add card to playbook"
              value={pickId}
              onChange={(e) => setPickId(e.target.value)}
            >
              <option value="">Select an existing thesis card…</option>
              {available.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="bs-btn sm"
              disabled={!pickId}
              onClick={() => {
                if (!pickId) return;
                setCards((prev) => [...prev, { thesis_id: pickId, role_note: "" }]);
                setPickId("");
              }}
            >
              + Add card
            </button>
          </div>

          {cards.length === 0 ? (
            <div className="bs-tier-sub">No cards added yet. Add sibling cards in rotation order.</div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {cards.map((c, idx) => (
                <div
                  key={c.thesis_id}
                  style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}
                >
                  <span className="bs-num" style={{ width: 20, color: "var(--txt-3)" }}>
                    {idx + 1}.
                  </span>
                  <span style={{ fontWeight: 600, minWidth: 140 }}>
                    {nameById.get(c.thesis_id) ?? c.thesis_id}
                  </span>
                  <input
                    className="bs-input"
                    style={{ flex: "1 1 160px", padding: "3px 7px", fontSize: 11.5 }}
                    aria-label={`Role note for ${nameById.get(c.thesis_id) ?? idx}`}
                    maxLength={LIMITS.line}
                    placeholder='Role note (e.g. "Lead liquidity", "Bottleneck")'
                    value={c.role_note}
                    onChange={(e) =>
                      setCards((prev) =>
                        prev.map((x, j) =>
                          j === idx ? { ...x, role_note: e.target.value } : x,
                        ),
                      )
                    }
                  />
                  <button
                    type="button"
                    className="bs-btn ghost sm"
                    aria-label={`Move card ${idx + 1} up`}
                    disabled={idx === 0}
                    onClick={() => move(idx, -1)}
                  >
                    ↑
                  </button>
                  <button
                    type="button"
                    className="bs-btn ghost sm"
                    aria-label={`Move card ${idx + 1} down`}
                    disabled={idx === cards.length - 1}
                    onClick={() => move(idx, 1)}
                  >
                    ↓
                  </button>
                  <button
                    type="button"
                    className="bs-btn ghost sm"
                    aria-label={`Remove card ${idx + 1}`}
                    onClick={() => setCards((prev) => prev.filter((_, j) => j !== idx))}
                  >
                    ✕
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>

        {err != null && <ErrorToast>Couldn&apos;t save playbook — {errText(err)}.</ErrorToast>}

        <div style={{ display: "flex", gap: 8 }}>
          <button
            type="button"
            className="bs-btn primary"
            disabled={!name.trim() || busy}
            onClick={handleSave}
          >
            {busy ? "Saving…" : mode === "create" ? "Create Playbook" : "Save Playbook"}
          </button>
          <button type="button" className="bs-btn ghost" onClick={onClose}>
            Cancel
          </button>
        </div>
      </div>
    </div>
  );
}

export function PlaybooksPage({
  playbookId,
  asof,
  onOpenPlaybook,
  onSelectThesis,
}: PlaybooksPageProps) {
  const [localSelectedId, setLocalSelectedId] = useState<string | null>(null);
  const [includeArchived, setIncludeArchived] = useState(false);
  const [editorMode, setEditorMode] = useState<"create" | "edit" | null>(null);

  const activePlaybookId = playbookId !== undefined ? playbookId : localSelectedId;
  const [queryState, setQueryState] = useState<{ pbId: string | null; q: string }>({
    pbId: activePlaybookId,
    q: "",
  });
  const universeQuery = queryState.pbId === activePlaybookId ? queryState.q : "";
  const setUniverseQuery = (q: string) => setQueryState({ pbId: activePlaybookId, q });

  const openPlaybook = (id: string | null) => {
    setQueryState({ pbId: id, q: "" });
    setEditorMode(null);
    if (onOpenPlaybook) onOpenPlaybook(id);
    else setLocalSelectedId(id);
  };

  const listQ = usePlaybooks({ includeArchived, asof });
  const detailQ = usePlaybookDetail(activePlaybookId, asof);
  const archiveMut = useArchivePlaybook();

  useEffect(() => {
    setEditorMode(null);
    archiveMut.reset?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activePlaybookId]);

  const detail = detailQ.data?.id === activePlaybookId ? detailQ.data : undefined;
  const isDetailLoading =
    !detail &&
    !detailQ.isError &&
    (detailQ.isLoading || detailQ.isFetching || detailQ.isPlaceholderData);

  const filteredUniverse = useMemo(() => {
    const items = detail?.universe ?? [];
    const q = universeQuery.trim().toLowerCase();
    if (!q) return items;
    return items.filter(
      (u) =>
        u.ticker.toLowerCase().includes(q) ||
        u.name.toLowerCase().includes(q) ||
        (u.cards ?? []).some((c) => c.thesis_name.toLowerCase().includes(q)),
    );
  }, [detail?.universe, universeQuery]);

  // === PLAYBOOK ROLL-UP DETAIL VIEW ===
  if (activePlaybookId) {
    if (isDetailLoading) {
      return (
        <div className="pb-page">
          <div className="bs-tier-sub">Loading Playbook roll-up…</div>
        </div>
      );
    }

    if (detailQ.isError || !detail) {
      return (
        <div className="pb-page">
          <button type="button" className="bs-btn ghost sm" onClick={() => openPlaybook(null)}>
            ← All Playbooks
          </button>
          <ErrorToast>Couldn&apos;t load playbook — {errText(detailQ.error)}.</ErrorToast>
        </div>
      );
    }

    const leftOut = detail.left_out ?? [];
    const orderedCards = (detail.cards ?? []).slice().sort((a, b) => a.position - b.position);

    return (
      <div className="pb-page" data-testid="playbook-detail">
        <div className="pb-head">
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <button
                type="button"
                className="bs-btn ghost sm"
                onClick={() => openPlaybook(null)}
              >
                ← Playbooks
              </button>
              <h1>{detail.name}</h1>
              {detail.archived && <span className="bs-chip warn">Archived</span>}
              {detail.total_inbox_count > 0 && (
                <span className="bs-chip link">
                  Inbox ({detail.total_inbox_count}
                  {detail.total_unseen_inbox > 0 ? ` · ${detail.total_unseen_inbox} new` : ""})
                </span>
              )}
            </div>
            {detail.narrative && (
              <div className="bs-tier-sub" style={{ marginTop: 4 }}>
                {detail.narrative}
              </div>
            )}
          </div>

          <div className="bs-actions">
            <button type="button" className="bs-btn" onClick={() => setEditorMode("edit")}>
              ✎ Edit Playbook
            </button>
            <button
              type="button"
              className="bs-btn ghost"
              disabled={archiveMut.isPending}
              onClick={() =>
                archiveMut.mutate({ playbookId: detail.id, archived: !detail.archived })
              }
            >
              {detail.archived ? "Restore" : "Archive"}
            </button>
          </div>
        </div>

        {archiveMut.isError && (
          <ErrorToast>Couldn&apos;t update playbook — {errText(archiveMut.error)}.</ErrorToast>
        )}

        {/* Cross-Card Rotation Strip */}
        <section className="pb-sec" data-testid="playbook-rotation-strip">
          <h3>Cross-Card Rotation Strip ({orderedCards.length} sibling cards)</h3>
          {orderedCards.length === 0 ? (
            <div className="bs-tier-sub">
              No sibling cards attached yet. Click Edit Playbook to add cards in rotation order.
            </div>
          ) : (
            <div className="pb-rot-strip">
              {orderedCards.map((card, idx) => {
                const stClass = STATE_CLASS[card.state] ?? "incub";
                return (
                  <Fragment key={card.thesis_id}>
                    <div
                      className="pb-rot-tile"
                      data-testid={`pb-card-${card.thesis_id}`}
                      onClick={() => onSelectThesis?.(card.thesis_id, "monitor")}
                    >
                      {card.role_note && (
                        <span className="bs-chip link" style={{ alignSelf: "flex-start" }}>
                          {card.role_note}
                        </span>
                      )}
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                        <b style={{ fontSize: 13 }}>{card.name}</b>
                        <span className={`state-badge st-${stClass}`}>
                          {STATE_LABEL[card.state] ?? card.state}
                        </span>
                      </div>

                      <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center", fontSize: 11.5 }}>
                        <span>{verdictLabel(card.verdict)}</span>
                        {card.grade && (
                          <span className="bs-chip">{card.grade.toUpperCase()}</span>
                        )}
                      </div>

                      <div style={{ display: "flex", gap: 12, fontSize: 11.5 }} className="bs-num">
                        <span>
                          1W:{" "}
                          <b className={`pb-ret ${retClass(card.return_1w)}`}>
                            {fmtRet(card.return_1w)}
                          </b>
                        </span>
                        <span>
                          1M:{" "}
                          <b className={`pb-ret ${retClass(card.return_1m)}`}>
                            {fmtRet(card.return_1m)}
                          </b>
                        </span>
                      </div>

                      <div
                        style={{
                          display: "flex",
                          flexWrap: "wrap",
                          alignItems: "center",
                          gap: 6,
                          marginTop: "auto",
                          paddingTop: 4,
                        }}
                      >
                        <span className="bs-tier-sub">
                          {card.voting_count} voting
                          {card.etf_count > 0 ? ` · ${card.etf_count} ETFs` : ""}
                          {cardGapText(card) && ` · ${cardGapText(card)}`}
                        </span>
                        {card.inbox_count > 0 && (
                          <button
                            type="button"
                            className="bs-btn ghost sm"
                            style={{ marginLeft: "auto" }}
                            onClick={(e) => {
                              e.stopPropagation();
                              onSelectThesis?.(card.thesis_id, "build");
                            }}
                          >
                            Inbox ({card.inbox_count})
                          </button>
                        )}
                      </div>
                    </div>
                    {idx < orderedCards.length - 1 && (
                      <div className="pb-rot-arrow" aria-hidden="true">
                        →
                      </div>
                    )}
                  </Fragment>
                );
              })}
            </div>
          )}
        </section>

        {/* Combined Deduped Universe Table */}
        <section className="pb-sec" data-testid="playbook-universe">
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
            <h3>Combined Deduped Universe ({(detail.universe ?? []).length} unique companies)</h3>
            <input
              className="bs-input"
              style={{ width: 220 }}
              aria-label="Filter combined universe"
              placeholder="Filter ticker, name, or card…"
              value={universeQuery}
              onChange={(e) => setUniverseQuery(e.target.value)}
            />
          </div>

          {leftOut.length > 0 && (
            <div className="bs-tier-sub" data-testid="playbook-left-out">
              {leftOut.length} left out of this list and the ETF sleeves, not matched to a company in the
              company list: {leftOut.map((m) => `${m.ticker} (${m.thesis_name})`).join(", ")}
            </div>
          )}

          <div className="bs-table-wrap">
            <table className="bs-table">
              <thead>
                <tr>
                  <th>Ticker</th>
                  <th>Company</th>
                  <th>Type</th>
                  <th>Cards</th>
                  <th>Price</th>
                  <th>1W</th>
                  <th>1M</th>
                  <th>Purity</th>
                </tr>
              </thead>
              <tbody>
                {filteredUniverse.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="bs-rail-empty">
                      No companies match this filter.
                    </td>
                  </tr>
                ) : (
                  filteredUniverse.map((u) => (
                    <tr key={u.security_id}>
                      <td className="bs-tk">{u.ticker}</td>
                      <td>{u.name}</td>
                      <td>{businessTypeLabel(u.business_type)}</td>
                      <td>
                        <div className="bs-chips">
                          {(u.cards ?? []).map((b, i) => (
                            <button
                              key={`${b.thesis_id}-${i}`}
                              type="button"
                              className="bs-pb-pill"
                              onClick={() => onSelectThesis?.(b.thesis_id, "build")}
                            >
                              {b.thesis_name}
                              {b.segment ? ` · ${b.segment}` : ""}
                              {b.silent ? " (silent)" : ""}
                            </button>
                          ))}
                        </div>
                      </td>
                      <td className="bs-num">
                        {u.latest_price != null ? `$${u.latest_price.toFixed(2)}` : "—"}
                      </td>
                      <td className={`bs-num pb-ret ${retClass(u.return_1w)}`}>
                        {fmtRet(u.return_1w)}
                      </td>
                      <td className={`bs-num pb-ret ${retClass(u.return_1m)}`}>
                        {fmtRet(u.return_1m)}
                      </td>
                      <td>
                        {u.confirmed_purity_pct != null ? (
                          <span className="bs-chip purity-ok">{u.confirmed_purity_pct}%</span>
                        ) : (
                          <span className="bs-tier-sub">—</span>
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>

        {/* Combined ETF Sleeves & Catalyst Calendar side by side */}
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: 14 }}>
          <section className="pb-sec" data-testid="playbook-etfs">
            <h3>Combined ETF Sleeves ({(detail.etf_sleeves ?? []).length})</h3>
            {(detail.etf_sleeves ?? []).length === 0 ? (
              <div className="bs-tier-sub">No ETF sleeves attached to sibling cards yet.</div>
            ) : (
              <div className="bs-table-wrap">
                <table className="bs-table">
                  <thead>
                    <tr>
                      <th>ETF</th>
                      <th>Price</th>
                      <th>1W</th>
                      <th>1M</th>
                      <th>Cards</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(detail.etf_sleeves ?? []).map((etf) => (
                      <tr key={etf.security_id}>
                        <td>
                          <b className="bs-tk">{etf.ticker}</b>{" "}
                          <span className="bs-tier-sub">{etf.name}</span>
                        </td>
                        <td className="bs-num">
                          {etf.latest_price != null ? `$${etf.latest_price.toFixed(2)}` : "—"}
                        </td>
                        <td className={`bs-num pb-ret ${retClass(etf.return_1w)}`}>
                          {fmtRet(etf.return_1w)}
                        </td>
                        <td className={`bs-num pb-ret ${retClass(etf.return_1m)}`}>
                          {fmtRet(etf.return_1m)}
                        </td>
                        <td>
                          <div className="bs-chips">
                            {(etf.cards ?? []).map((c, i) => (
                              <span key={`${c.thesis_id}-${i}`} className="bs-chip link">
                                {c.thesis_name}
                              </span>
                            ))}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="pb-sec" data-testid="playbook-catalysts">
            <h3>Combined Catalyst Calendar ({(detail.catalysts ?? []).length})</h3>
            {(detail.catalysts ?? []).length === 0 ? (
              <div className="bs-tier-sub">No catalysts scheduled across sibling cards.</div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 7 }}>
                {(detail.catalysts ?? []).map((cat) => (
                  <div
                    key={cat.catalyst_id}
                    style={{
                      display: "flex",
                      flexWrap: "wrap",
                      alignItems: "center",
                      gap: 6,
                      paddingBottom: 6,
                      borderBottom: "1px solid var(--line)",
                    }}
                  >
                    <span className="bs-chip">
                      {cat.when_date ? fmtDate(cat.when_date) : cat.when_label || "TBD"}
                    </span>
                    <b style={{ fontSize: 12 }}>{cat.label}</b>
                    <button
                      type="button"
                      className="bs-pb-pill"
                      onClick={() => onSelectThesis?.(cat.thesis_id, "monitor")}
                    >
                      {cat.thesis_name}
                    </button>
                    {cat.counts && (
                      <span className="bs-chip purity-ok">
                        counts{cat.grade ? ` · ${cat.grade}` : ""}
                      </span>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>
        </div>

        {editorMode === "edit" && (
          <PlaybookEditorModal
            key={detail.id}
            mode="edit"
            initial={detail}
            onSaved={() => setEditorMode(null)}
            onClose={() => setEditorMode(null)}
          />
        )}
      </div>
    );
  }

  // === PLAYBOOKS INDEX VIEW ===
  const playbooks = listQ.data ?? [];

  return (
    <div className="pb-page" data-testid="playbooks-index">
      <div className="pb-head">
        <div>
          <h1>Umbrella Playbooks</h1>
          <div className="bs-tier-sub">
            Group focused sibling cards in value-chain rotation order — display-only, zero impact on calls.
          </div>
        </div>
        <div className="bs-actions">
          <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 11.5, color: "var(--txt-2)" }}>
            <input
              type="checkbox"
              checked={includeArchived}
              onChange={(e) => setIncludeArchived(e.target.checked)}
            />
            Show archived
          </label>
          <button
            type="button"
            className="bs-btn primary"
            onClick={() => setEditorMode("create")}
          >
            + New Playbook
          </button>
        </div>
      </div>

      {listQ.isLoading && <div className="bs-tier-sub">Loading playbooks…</div>}
      {listQ.isError && (
        <ErrorToast>Couldn&apos;t load playbooks — {errText(listQ.error)}.</ErrorToast>
      )}

      {!listQ.isLoading && playbooks.length === 0 ? (
        <div className="pb-sec">
          <div className="bs-tier-sub">
            No playbooks yet. Create a Playbook to track capital rotation across related cards, or
            split a Blueprint into a Playbook from New Thesis.
          </div>
        </div>
      ) : (
        <div className="pb-grid">
          {playbooks.map((pb) => (
            <div
              key={pb.id}
              className="pb-card"
              data-testid={`pb-tile-${pb.id}`}
              onClick={() => openPlaybook(pb.id)}
            >
              <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: 8 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  <b style={{ fontSize: 14 }}>{pb.name}</b>
                  {pb.archived && <span className="bs-chip warn">Archived</span>}
                </div>
                {pb.total_inbox_count > 0 && (
                  <span className="bs-chip link">Inbox ({pb.total_inbox_count})</span>
                )}
              </div>
              {pb.narrative && <div className="bs-tier-sub">{pb.narrative}</div>}
              <div className="bs-chips">
                {(pb.cards ?? [])
                  .slice()
                  .sort((a, b) => a.position - b.position)
                  .map((c) => (
                    <span key={c.thesis_id} className="bs-chip">
                      {c.name} · {STATE_LABEL[c.state] ?? c.state}
                    </span>
                  ))}
              </div>
            </div>
          ))}
        </div>
      )}

      {editorMode === "create" && (
        <PlaybookEditorModal
          mode="create"
          onSaved={(created) => {
            setEditorMode(null);
            openPlaybook(created.id);
          }}
          onClose={() => setEditorMode(null)}
        />
      )}
    </div>
  );
}
