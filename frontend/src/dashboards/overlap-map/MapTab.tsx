import { useMemo, useState } from "react";

import type { PlaybookListItemOut } from "../../api/buildHooks";
import {
  companyOverlap,
  matchesPairScope,
  pairOverlap,
  type OverlapScope,
} from "../playbookUtils";
import type { DashboardProps } from "../registry";
import {
  THRESHOLDS,
  groupsWords,
  lineWidth,
  moveFocus,
  LINE_HEIGHT,
  labelFit,
  neighborsOf,
  pairWords,
  sharedDots,
  visiblePairs,
  type ArrowKey,
  type Dot,
} from "./mapView";
import type { OverlapMapOut, OverlapCompanyOut } from "./useOverlapMap";

// The Map tab (docs/dashboards/overlap-map.md): cards as gray bubbles (area = the card's companies) at the server's
// layout, a line between two cards sharing at least N companies, optional dots for the companies on 2+ cards, and a
// panel for the clicked card. The threshold only hides lines; no bubble ever moves.

const plural = (n: number, one: string, many: string) => `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;

const linkWords = (links: readonly (string | null)[]) => links.map((l) => l ?? "no link").join(", ");

const SCOPE_OPTIONS: readonly { value: OverlapScope; label: string }[] = [
  { value: "all", label: "All" },
  { value: "cross", label: "Cross-Playbook" },
  { value: "intra", label: "Intra-Playbook" },
];

function DotDetail({
  d,
  co,
  pinned,
  hasPlaybooks,
  playbooksByCard,
  onSelect,
}: {
  d: OverlapMapOut;
  co: OverlapCompanyOut;
  pinned: boolean;
  hasPlaybooks: boolean;
  playbooksByCard: ReadonlyMap<string, readonly PlaybookListItemOut[]>;
  onSelect: DashboardProps["onSelectThesis"];
}) {
  const ov = hasPlaybooks
    ? companyOverlap(
        co.rows.map((r) => d.cards[r.card].thesis_id),
        playbooksByCard,
      )
    : null;
  return (
    <div className="om-readout om-dot-detail" data-testid="om-readout">
      <span className="om-readout-name">{co.ticker}</span>
      {co.name && <span>{co.name}</span>}
      {ov && (
        <span
          className={`pb-ov-badge ${ov.kind}`}
          title={
            ov.shared.length > 0
              ? `Shared inside ${ov.shared.map((p) => p.name).join(", ")}${ov.kind === "both" ? " and across outside cards" : ""}`
              : "Shared across cards in different Playbooks or outside any shared Playbook"
          }
        >
          {ov.kind === "intra" ? "intra-playbook" : ov.kind === "cross" ? "cross-playbook" : "cross + intra"}
        </span>
      )}
      {co.rows.map((r) =>
        pinned ? (
          <button
            key={r.card}
            type="button"
            className="om-chip"
            onClick={() => onSelect(d.cards[r.card].thesis_id, r.ticker)}
          >
            {d.cards[r.card].name} · {linkWords(r.links)}
          </button>
        ) : (
          <span key={r.card} className="om-chip static">
            {d.cards[r.card].name} · {linkWords(r.links)}
          </span>
        ),
      )}
    </div>
  );
}

function Panel({
  d,
  card,
  overlapScope,
  hasPlaybooks,
  playbooksByCard,
  onSelect,
  onOpenVenn,
}: {
  d: OverlapMapOut;
  card: number;
  overlapScope: OverlapScope;
  hasPlaybooks: boolean;
  playbooksByCard: ReadonlyMap<string, readonly PlaybookListItemOut[]>;
  onSelect: DashboardProps["onSelectThesis"];
  onOpenVenn: (a: number, b: number) => void;
}) {
  const c = d.cards[card];
  const nbs = useMemo(() => {
    const all = neighborsOf(d, card);
    if (!hasPlaybooks || overlapScope === "all") return all;
    return all.filter((nb) => {
      const ov = pairOverlap(c.thesis_id, d.cards[nb.card].thesis_id, playbooksByCard);
      return matchesPairScope(overlapScope, ov.kind);
    });
  }, [d, card, c.thesis_id, hasPlaybooks, overlapScope, playbooksByCard]);
  return (
    <aside className="om-panel" data-testid="om-panel" aria-label={`${c.name}: shared names`}>
      <div className="om-panel-head">
        <button type="button" className="om-link om-panel-name" onClick={() => onSelect(c.thesis_id)}>
          {c.name}
        </button>
        <span className="om-dim">{plural(c.companies, "company", "companies")}</span>
      </div>
      {nbs.length === 0 ? (
        <div className="om-dim">
          {hasPlaybooks && overlapScope !== "all"
            ? "No matching overlap under this Playbook filter."
            : "Shares no names with any other card in view."}
        </div>
      ) : (
        <>
          <div className="om-panel-title">Shares names with:</div>
          <ul className="om-nbs">
            {nbs.map((nb) => {
              const other = d.cards[nb.card];
              const ov = hasPlaybooks ? pairOverlap(c.thesis_id, other.thesis_id, playbooksByCard) : null;
              return (
                <li key={nb.card} className="om-nb" data-testid={`om-nb-${nb.card}`}>
                  <div className="om-nb-head">
                    <button type="button" className="om-link" onClick={() => onSelect(other.thesis_id)}>
                      {other.name}
                    </button>
                    {ov && (
                      <span
                        className={`pb-ov-badge ${ov.kind}`}
                        title={
                          ov.kind === "intra"
                            ? `Sibling cards in ${ov.shared.map((p) => p.name).join(", ")}`
                            : "Cards do not share a Playbook"
                        }
                      >
                        {ov.kind === "intra" ? "intra-playbook" : "cross-playbook"}
                      </span>
                    )}
                    <span className="om-num">{plural(nb.shared, "name", "names")}</span>
                    <button type="button" className="om-btn" onClick={() => onOpenVenn(card, nb.card)}>
                      Open in Venn
                    </button>
                  </div>
                  <div className="om-tickers">
                    {nb.companies.map((idx) => {
                      const co = d.companies[idx];
                      const row = co.rows.find((r) => r.card === nb.card);
                      return (
                        <button
                          key={co.security_id}
                          type="button"
                          className="om-ticker"
                          title={co.name ?? co.ticker}
                          onClick={() => onSelect(other.thesis_id, row?.ticker ?? co.ticker)}
                        >
                          {co.ticker}
                        </button>
                      );
                    })}
                  </div>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </aside>
  );
}

export default function MapTab({
  d,
  threshold,
  onThreshold,
  showShared,
  onShowShared,
  overlapScope = "all",
  onOverlapScope,
  hasPlaybooks = false,
  playbooksByCard = new Map(),
  playbookCardIds = null,
  onSelectThesis,
  onOpenVenn,
}: {
  d: OverlapMapOut;
  threshold: number;
  onThreshold: (n: number) => void;
  showShared: boolean;
  onShowShared: (v: boolean) => void;
  overlapScope?: OverlapScope;
  onOverlapScope?: (s: OverlapScope) => void;
  hasPlaybooks?: boolean;
  playbooksByCard?: ReadonlyMap<string, readonly PlaybookListItemOut[]>;
  playbookCardIds?: ReadonlySet<string> | null;
  onSelectThesis: DashboardProps["onSelectThesis"];
  onOpenVenn: (a: number, b: number) => void;
}) {
  const [pick, setSelected] = useState<number | null>(null);
  // a pick/focus/hover from an earlier as-of may name a card index this payload does not have
  const selected = pick != null && pick >= 0 && pick < d.cards.length ? pick : null;
  const [rawFocus, setFocus] = useState<number | null>(null);
  const focus = rawFocus != null && rawFocus >= 0 && rawFocus < d.cards.length ? rawFocus : null;
  const [rawHoverCard, setHoverCard] = useState<number | null>(null);
  const hoverCard = rawHoverCard != null && rawHoverCard >= 0 && rawHoverCard < d.cards.length ? rawHoverCard : null;
  const [hoverPair, setHoverPair] = useState<string | null>(null);
  const [hoverDot, setHoverDot] = useState<number | null>(null);
  const [pinned, setPinned] = useState<number | null>(null);
  const [query, setQuery] = useState("");

  const lines = useMemo(() => {
    const base = visiblePairs(d, threshold);
    if (!hasPlaybooks || overlapScope === "all") return base;
    return base.filter((p) => {
      const ov = pairOverlap(d.cards[p.a].thesis_id, d.cards[p.b].thesis_id, playbooksByCard);
      return matchesPairScope(overlapScope, ov.kind);
    });
  }, [d, threshold, hasPlaybooks, overlapScope, playbooksByCard]);
  const dots = useMemo<Dot[]>(() => (showShared ? sharedDots(d) : []), [d, showShared]);
  const placed = useMemo(() => d.cards.map((c, i) => ({ c, i })).filter(({ c }) => c.x != null), [d]);
  const strip = useMemo(() => d.cards.map((c, i) => ({ c, i })).filter(({ c }) => c.shares_nothing), [d]);

  const qNorm = query.trim().toLowerCase();
  const matchedCards = useMemo(() => {
    if (!qNorm && !playbookCardIds) return null;
    const set = new Set<number>();
    d.cards.forEach((c, i) => {
      const pbOk = !playbookCardIds || playbookCardIds.has(c.thesis_id);
      if (!pbOk) return;
      if (!qNorm || c.name.toLowerCase().includes(qNorm)) set.add(i);
    });
    if (qNorm) {
      for (const co of d.companies) {
        if (co.ticker.toLowerCase().includes(qNorm) || (co.name ?? "").toLowerCase().includes(qNorm)) {
          for (const r of co.rows) {
            if (!playbookCardIds || playbookCardIds.has(d.cards[r.card].thesis_id)) set.add(r.card);
          }
        }
      }
    }
    return set;
  }, [d, qNorm, playbookCardIds]);

  const focusNode = hoverCard ?? selected;
  const connected = useMemo(() => {
    if (focusNode == null) return null;
    const set = new Set<number>([focusNode]);
    for (const p of lines) {
      if (p.a === focusNode) set.add(p.b);
      if (p.b === focusNode) set.add(p.a);
    }
    return set;
  }, [focusNode, lines]);

  const dotCompany = pinned ?? hoverDot;
  const dotShown = dotCompany != null ? dots.find((x) => x.company === dotCompany) : undefined;
  const linkOn = hoverPair != null ? lines.find((p) => `${p.a}-${p.b}` === hoverPair) : undefined;
  const linkOv =
    linkOn && hasPlaybooks
      ? pairOverlap(d.cards[linkOn.a].thesis_id, d.cards[linkOn.b].thesis_id, playbooksByCard)
      : null;
  const cardOn = hoverCard ?? focus;

  const readout = dotShown ? (
    <DotDetail
      d={d}
      co={d.companies[dotShown.company]}
      pinned={pinned === dotShown.company}
      hasPlaybooks={hasPlaybooks}
      playbooksByCard={playbooksByCard}
      onSelect={onSelectThesis}
    />
  ) : (
    <div className="om-readout" data-testid="om-readout">
      {linkOn
        ? `${pairWords(d, linkOn)}${
            linkOv
              ? linkOv.kind === "intra"
                ? ` · intra-playbook (${linkOv.shared.map((p) => p.name).join(", ")})`
                : " · cross-playbook"
              : ""
          }`
        : cardOn != null
          ? `${d.cards[cardOn].name}: ${plural(d.cards[cardOn].companies, "company", "companies")}`
          : "Hover a bubble, line or dot for its numbers; click a bubble to see who it shares names with."}
    </div>
  );

  const firstFocus = () =>
    placed.reduce((best, x) => (x.c.companies > d.cards[best].companies ? x.i : best), placed[0]?.i ?? 0);
  const onKey = (e: React.KeyboardEvent) => {
    if (placed.length === 0) return;
    if (e.key.startsWith("Arrow")) {
      e.preventDefault();
      setFocus((f) => (f == null || f < 0 || f >= d.cards.length ? firstFocus() : moveFocus(d, f, e.key as ArrowKey)));
    } else if ((e.key === "Enter" || e.key === " ") && focus != null) {
      e.preventDefault();
      setSelected(focus);
    } else if (e.key === "Escape") {
      setSelected(null);
      setPinned(null);
    }
  };

  const connectors = dotShown ? dotShown.cards.map((c) => d.cards[c]) : [];

  return (
    <div className="om-map">
      <div className="om-controls">
        <div className="om-seg" role="group" aria-label="Lines at">
          <span className="om-seg-label">Lines at</span>
          {THRESHOLDS.map((n) => (
            <button
              key={n}
              type="button"
              className={`om-seg-btn${threshold === n ? " on" : ""}`}
              aria-pressed={threshold === n}
              onClick={() => onThreshold(n)}
            >
              {n === 5 ? "5+" : n}
            </button>
          ))}
          <span className="om-seg-label">shared names</span>
        </div>
        {hasPlaybooks && onOverlapScope && (
          <div className="om-seg" role="group" aria-label="Playbook overlap">
            <span className="om-seg-label">Overlap</span>
            {SCOPE_OPTIONS.map((o) => (
              <button
                key={o.value}
                type="button"
                className={`om-seg-btn${overlapScope === o.value ? " on" : ""}`}
                aria-pressed={overlapScope === o.value}
                onClick={() => onOverlapScope(o.value)}
              >
                {o.label}
              </button>
            ))}
          </div>
        )}
        <label className="om-check" title="A small dot for each company on 2+ cards, at the center of its cards">
          <input type="checkbox" checked={showShared} onChange={(e) => onShowShared(e.target.checked)} />
          Show shared companies
        </label>
        <input
          type="search"
          className="om-map-search"
          aria-label="Highlight card or ticker"
          placeholder="Find card or ticker…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>
      <div className="om-quiet" data-testid="om-groups">
        {groupsWords(d, threshold)}
      </div>
      <div className="om-body">
        <div className="om-plot-wrap">
          {readout}
          {placed.length === 0 ? (
            <div className="dash-note">No two cards in view share a name, so there is nothing to draw.</div>
          ) : (
            <svg
              className="om-plot"
              viewBox={`0 0 ${d.box_w} ${d.box_h}`}
              role="group"
              tabIndex={0}
              aria-label="Card overlap map. Arrow keys move between cards; Enter selects one."
              onKeyDown={onKey}
              onFocus={() => setFocus((f) => (f != null && f >= 0 && f < d.cards.length ? f : firstFocus()))}
              onBlur={() => setFocus(null)}
              onClick={() => {
                setPinned(null);
                setSelected(null);
              }}
            >
              <g className="om-lines">
                {lines.map((p) => {
                  const a = d.cards[p.a];
                  const b = d.cards[p.b];
                  const key = `${p.a}-${p.b}`;
                  const pairActive = hoverPair === key;
                  const touchesFocus = focusNode != null && (p.a === focusNode || p.b === focusNode);
                  const ov = hasPlaybooks ? pairOverlap(a.thesis_id, b.thesis_id, playbooksByCard) : null;
                  const lineDim =
                    (hoverPair != null && !pairActive) ||
                    (focusNode != null && !touchesFocus) ||
                    (matchedCards != null && !(matchedCards.has(p.a) && matchedCards.has(p.b)));
                  return (
                    <g
                      key={key}
                      className={`om-line-g${ov?.kind === "intra" ? " intra" : ""}${pairActive ? " hover" : ""}${touchesFocus ? " hi" : ""}${lineDim ? " dim" : ""}`}
                      data-testid={`om-line-${key}`}
                      data-overlap={ov?.kind ?? undefined}
                      onMouseEnter={() => setHoverPair(key)}
                      onMouseLeave={() => setHoverPair(null)}
                      onClick={(e) => {
                        e.stopPropagation();
                        onOpenVenn(p.a, p.b);
                      }}
                    >
                      <line className="om-line" x1={a.x!} y1={a.y!} x2={b.x!} y2={b.y!} strokeWidth={lineWidth(p.shared)} />
                      <line className="om-line-hit" x1={a.x!} y1={a.y!} x2={b.x!} y2={b.y!} />
                    </g>
                  );
                })}
              </g>
              <g className="om-connectors">
                {connectors.map((c, i) => (
                  <line key={i} className="om-connector" x1={dotShown!.x} y1={dotShown!.y} x2={c.x!} y2={c.y!} />
                ))}
              </g>
              <g className="om-bubbles">
                {placed.map(({ c, i }) => {
                  const on = i === selected;
                  const lit = i === hoverCard || i === focus;
                  const isMatch = matchedCards != null && matchedCards.has(i);
                  const isDim =
                    (connected != null && !connected.has(i)) ||
                    (matchedCards != null && !isMatch);
                  return (
                    <g
                      key={c.thesis_id}
                      className={`om-bubble${on ? " selected" : ""}${lit ? " hover" : ""}${isMatch ? " match" : ""}${isDim ? " dim" : ""}`}
                      data-testid={`om-bubble-${i}`}
                      onMouseEnter={() => setHoverCard(i)}
                      onMouseLeave={() => setHoverCard(null)}
                      onClick={(e) => {
                        e.stopPropagation();
                        setSelected(i);
                      }}
                    >
                      <circle cx={c.x!} cy={c.y!} r={c.r} />
                      {(() => {
                        const fit = labelFit(c.name, c.r);
                        if (fit) {
                          const lh = fit.fontSize * LINE_HEIGHT;
                          return (
                            <text
                              x={c.x!}
                              y={c.y! - ((fit.lines.length - 1) * lh) / 2}
                              textAnchor="middle"
                              dominantBaseline="central"
                              className="om-bubble-label"
                              style={{ fontSize: fit.fontSize }}
                              data-testid={`om-label-${i}`}
                            >
                              {fit.lines.map((ln, k) => (
                                <tspan key={k} x={c.x!} dy={k === 0 ? 0 : lh}>
                                  {ln}
                                </tspan>
                              ))}
                            </text>
                          );
                        }
                        return lit ? (
                          <text x={c.x!} y={c.y!} textAnchor="middle" dominantBaseline="central" className="om-bubble-label">
                            {c.name}
                          </text>
                        ) : null;
                      })()}
                    </g>
                  );
                })}
              </g>
              <g className="om-dots">
                {dots.map((x) => (
                  <g
                    key={x.company}
                    onMouseEnter={() => setHoverDot(x.company)}
                    onMouseLeave={() => setHoverDot(null)}
                    onClick={(e) => {
                      e.stopPropagation();
                      setPinned((p) => (p === x.company ? null : x.company));
                    }}
                  >
                    <circle className="om-dot-hit" cx={x.x} cy={x.y} r={9} />
                    <circle
                      className={`om-dot${x.company === dotCompany ? " on" : ""}`}
                      data-testid={`om-dot-${x.company}`}
                      cx={x.x}
                      cy={x.y}
                      r={x.company === dotCompany ? 4.5 : 3.2}
                    />
                  </g>
                ))}
              </g>
            </svg>
          )}
          {strip.length > 0 && (
            <div className="om-strip" data-testid="om-strip">
              <span className="om-strip-title">Shares no names</span>
              {strip.map(({ c, i }) => (
                <button
                  key={c.thesis_id}
                  type="button"
                  className={`om-strip-item${selected === i ? " selected" : ""}`}
                  onClick={() => setSelected(i)}
                  title={`${plural(c.companies, "company", "companies")}`}
                >
                  <span className="om-strip-dot" style={{ width: Math.min(18, Math.max(6, c.r)), height: Math.min(18, Math.max(6, c.r)) }} aria-hidden="true" />
                  {c.name}
                </button>
              ))}
            </div>
          )}
        </div>
        {selected != null ? (
          <Panel
            d={d}
            card={selected}
            overlapScope={overlapScope}
            hasPlaybooks={hasPlaybooks}
            playbooksByCard={playbooksByCard}
            onSelect={onSelectThesis}
            onOpenVenn={onOpenVenn}
          />
        ) : (
          <aside className="om-panel om-dim" data-testid="om-panel">
            Click a bubble to list the cards it shares names with.
          </aside>
        )}
      </div>
    </div>
  );
}
