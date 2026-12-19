import { useMemo, useState } from "react";

import type { CandidateOut } from "../api/buildHooks";
import { CapText } from "../workbench/CapText";
import { capGap, capText, overhangText, shortMoney } from "../workbench/format";
import "./build.css";

export interface ExposureMatrixProps {
  candidates: CandidateOut[];
  selectedCandidateId: string | null;
  onSelectCandidate: (candidateId: string) => void;
  onOpenPuritySprint?: () => void;
  includeSilent?: boolean;
  onIncludeSilentChange?: (next: boolean) => void;
}

type XAxis = "market_cap" | "adv_20d";

const SVG_W = 680;
const SVG_H = 320;
const PAD_L = 56;
const PAD_R = 26;
const PAD_T = 22;
const PAD_B = 40;
const PLOT_W = SVG_W - PAD_L - PAD_R;
const PLOT_H = SVG_H - PAD_T - PAD_B;

interface PlottedPoint {
  candidate: CandidateOut;
  xVal: number;
  purity: number;
  confirmed: boolean;
  cx: number;
  cy: number;
}

export function ExposureMatrix({
  candidates,
  selectedCandidateId,
  onSelectCandidate,
  onOpenPuritySprint,
  includeSilent: controlledIncludeSilent,
  onIncludeSilentChange,
}: ExposureMatrixProps) {
  const [xAxis, setXAxis] = useState<XAxis>("market_cap");
  const [localIncludeSilent, setLocalIncludeSilent] = useState(false);
  const includeSilent =
    controlledIncludeSilent !== undefined ? controlledIncludeSilent : localIncludeSilent;
  const setIncludeSilent = (next: boolean) => {
    if (onIncludeSilentChange) onIncludeSilentChange(next);
    else setLocalIncludeSilent(next);
  };

  const pool = useMemo(
    () =>
      candidates.filter((c) =>
        includeSilent ? c.state === "voting" || c.state === "silent" : c.state === "voting",
      ),
    [candidates, includeSilent],
  );

  const unconfirmedVotingCount = useMemo(
    () =>
      candidates.filter(
        (c) =>
          c.state === "voting" &&
          c.instrument_kind !== "etf" &&
          c.confirmed_purity_pct == null,
      ).length,
    [candidates],
  );

  const { plotted, unplotted, logMin, logMax } = useMemo(() => {
    const raw: { c: CandidateOut; xVal: number; purity: number; confirmed: boolean }[] = [];
    const missing: CandidateOut[] = [];

    for (const c of pool) {
      const xVal = xAxis === "market_cap" ? c.market_cap_usd : c.adv_20d_usd;
      const confirmed = c.confirmed_purity_pct != null;
      const purity = confirmed ? c.confirmed_purity_pct : c.est_purity_pct;
      if (xVal != null && xVal > 0 && purity != null) {
        raw.push({ c, xVal, purity: Math.max(0, Math.min(100, purity)), confirmed });
      } else {
        missing.push(c);
      }
    }

    const xs = raw.map((r) => Math.log10(r.xVal));
    const minL = xs.length ? Math.floor(Math.min(...xs)) : 6;
    const maxL = xs.length ? Math.ceil(Math.max(...xs)) : 11;
    const span = Math.max(1, maxL - minL);

    const pts: PlottedPoint[] = raw.map((r) => {
      const lx = Math.log10(r.xVal);
      const cx = PAD_L + ((lx - minL) / span) * PLOT_W;
      const cy = PAD_T + (1 - r.purity / 100) * PLOT_H;
      return { candidate: r.c, xVal: r.xVal, purity: r.purity, confirmed: r.confirmed, cx, cy };
    });

    return { plotted: pts, unplotted: missing, logMin: minL, logMax: minL + span };
  }, [pool, xAxis]);

  const xTicks = useMemo(() => {
    const ticks: number[] = [];
    for (let e = logMin; e <= logMax; e++) ticks.push(e);
    return ticks;
  }, [logMin, logMax]);

  const yTicks = [0, 25, 50, 75, 100];

  return (
    <div className="bs-exp-wrap" data-testid="exposure-matrix">
      <div className="bs-exp-head">
        <div>
          <div style={{ fontWeight: 700, fontSize: 13 }}>
            Exposure Matrix — Purity × {xAxis === "market_cap" ? "Market Cap" : "20d ADV Liquidity"}
          </div>
          <div className="bs-tier-sub">
            Neutral display tool (no rankings or call inputs). Click any dot or row to inspect.
          </div>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
          <button
            type="button"
            className={`bs-btn sm ${xAxis === "market_cap" ? "primary" : ""}`}
            onClick={() => setXAxis("market_cap")}
          >
            Market Cap
          </button>
          <button
            type="button"
            className={`bs-btn sm ${xAxis === "adv_20d" ? "primary" : ""}`}
            onClick={() => setXAxis("adv_20d")}
          >
            20d Liquidity
          </button>
          <label style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 11, color: "var(--txt-2)", marginLeft: 4 }}>
            <input
              type="checkbox"
              checked={includeSilent}
              onChange={(e) => setIncludeSilent(e.target.checked)}
            />
            Include silent
          </label>
          {unconfirmedVotingCount > 0 && onOpenPuritySprint && (
            <button
              type="button"
              className="bs-btn warn sm"
              onClick={onOpenPuritySprint}
            >
              Purity Sprint ({unconfirmedVotingCount} unconfirmed)
            </button>
          )}
        </div>
      </div>

      {/* SVG Scatter Plot */}
      <svg
        viewBox={`0 0 ${SVG_W} ${SVG_H}`}
        className="bs-exp-svg"
        role="img"
        aria-label="Exposure Matrix Scatter Plot"
      >
        {/* Horizontal purity gridlines */}
        {yTicks.map((pct) => {
          const y = PAD_T + (1 - pct / 100) * PLOT_H;
          return (
            <g key={pct}>
              <line
                x1={PAD_L}
                y1={y}
                x2={SVG_W - PAD_R}
                y2={y}
                stroke="var(--line)"
                strokeDasharray={pct === 50 ? "4 3" : undefined}
              />
              <text
                x={PAD_L - 8}
                y={y + 3}
                textAnchor="end"
                fontSize="10"
                fontFamily="var(--mono)"
                fill="var(--txt-3)"
              >
                {pct}%
              </text>
            </g>
          );
        })}

        {/* Vertical log-scale gridlines */}
        {xTicks.map((exp) => {
          const x = PAD_L + ((exp - logMin) / Math.max(1, logMax - logMin)) * PLOT_W;
          const val = Math.pow(10, exp);
          return (
            <g key={exp}>
              <line x1={x} y1={PAD_T} x2={x} y2={SVG_H - PAD_B} stroke="var(--line)" />
              <text
                x={x}
                y={SVG_H - PAD_B + 15}
                textAnchor="middle"
                fontSize="10"
                fontFamily="var(--mono)"
                fill="var(--txt-3)"
              >
                {shortMoney(val)}
              </text>
            </g>
          );
        })}

        {/* Axis labels */}
        <text
          x={SVG_W / 2}
          y={SVG_H - 6}
          textAnchor="middle"
          fontSize="10"
          fill="var(--txt-3)"
        >
          {xAxis === "market_cap" ? "Market Cap (log scale)" : "20-Day Avg Dollar Volume (log scale)"}
        </text>

        {/* Data dots */}
        {plotted.map((pt) => {
          const c = pt.candidate;
          const selected = c.id === selectedCandidateId;
          const highDilution = (c.dilution_overhang_pct ?? 0) >= 15;
          const tightRunway = !c.cash_generative && c.runway_months != null && c.runway_months < 12;
          return (
            <g
              key={c.id}
              data-testid={`exp-dot-${c.ticker ?? c.id}`}
              style={{ cursor: "pointer" }}
              onClick={() => onSelectCandidate(c.id)}
            >
              {highDilution && (
                <circle
                  cx={pt.cx}
                  cy={pt.cy}
                  r={10}
                  fill="none"
                  stroke="var(--warm)"
                  strokeWidth={1.2}
                  strokeOpacity={0.7}
                />
              )}
              {selected && (
                <circle
                  cx={pt.cx}
                  cy={pt.cy}
                  r={12}
                  fill="none"
                  stroke="var(--leader)"
                  strokeWidth={2}
                />
              )}
              <circle
                cx={pt.cx}
                cy={pt.cy}
                r={6}
                fill={pt.confirmed ? "var(--pos)" : "var(--bg-2)"}
                stroke={
                  tightRunway
                    ? "var(--neg)"
                    : pt.confirmed
                      ? "var(--pos)"
                      : "var(--warm)"
                }
                strokeWidth={pt.confirmed ? 1.5 : 2}
                strokeDasharray={pt.confirmed ? undefined : "2 2"}
              />
              <text
                x={pt.cx + 9}
                y={pt.cy + 3}
                fontSize="10"
                fontFamily="var(--mono)"
                fontWeight={selected ? 700 : 500}
                fill={selected ? "var(--txt)" : "var(--txt-2)"}
              >
                {c.ticker ?? c.company_name.slice(0, 8)}
              </text>
              <title>
                {`${c.ticker ?? c.company_name} · Purity: ${pt.confirmed ? `${pt.purity}% confirmed` : `~est ${pt.purity}% (unconfirmed)`} · Cap: ${capText(c.market_cap_usd, capGap(c.market_cap_gap, c.market_cap_note))} · ADV: ${c.adv_20d_usd != null ? shortMoney(c.adv_20d_usd) : "—"}`}
              </title>
            </g>
          );
        })}

        {plotted.length === 0 && (
          <text
            x={SVG_W / 2}
            y={SVG_H / 2}
            textAnchor="middle"
            fontSize="12"
            fill="var(--txt-3)"
          >
            No members carry both purity (confirmed or ~est) and {xAxis === "market_cap" ? "market cap" : "20d ADV"} yet.
          </text>
        )}
      </svg>

      <div className="bs-exp-legend">
        <span>● Solid green = confirmed purity</span>
        <span>◌ Dashed amber = ~est purity (unconfirmed)</span>
        <span>◯ Outer amber ring = dilution overhang ≥ 15%</span>
        <span>Red border = runway &lt; 12 mo</span>
      </div>

      {/* Paired dense table so zero members vanish (WB#2) */}
      <div className="bs-table-wrap">
        <table className="bs-table">
          <thead>
            <tr>
              <th>Ticker</th>
              <th>Company</th>
              <th>Links</th>
              <th>Purity</th>
              <th>Market Cap</th>
              <th>20d ADV</th>
              <th>Runway</th>
              <th>Dilution</th>
            </tr>
          </thead>
          <tbody>
            {pool.length === 0 ? (
              <tr>
                <td colSpan={8} className="bs-rail-empty">
                  No voting or silent basket members yet. Accept candidates from Inbox to populate the exposure map.
                </td>
              </tr>
            ) : (
              pool.map((c) => {
                const sel = c.id === selectedCandidateId;
                return (
                  <tr
                    key={c.id}
                    className={sel ? "sel" : undefined}
                    onClick={() => onSelectCandidate(c.id)}
                  >
                    <td className="bs-tk">{c.ticker ?? "—"}</td>
                    <td>{c.company_name}</td>
                    <td>
                      <div className="bs-chips">
                        {(c.segments ?? []).map((s) => (
                          <span key={s} className="bs-chip link">
                            {s}
                          </span>
                        ))}
                      </div>
                    </td>
                    <td>
                      {c.confirmed_purity_pct != null ? (
                        <span className="bs-chip purity-ok">{c.confirmed_purity_pct}%</span>
                      ) : c.est_purity_pct != null ? (
                        <span className="bs-chip purity-est">~est {c.est_purity_pct}%</span>
                      ) : (
                        <span className="bs-tier-sub">missing</span>
                      )}
                    </td>
                    <td className="bs-num">
                      <CapText value={c.market_cap_usd} gap={capGap(c.market_cap_gap, c.market_cap_note)} />
                    </td>
                    <td className="bs-num">
                      {c.adv_20d_usd != null ? shortMoney(c.adv_20d_usd) : "—"}
                    </td>
                    <td className="bs-num">
                      {c.cash_generative
                        ? "Cash-gen"
                        : c.runway_months != null
                          ? `${Math.round(c.runway_months)} mo`
                          : "—"}
                    </td>
                    <td
                      className="bs-num"
                      title={overhangText(c.dilution_overhang_pct, c.dilution_read).title}
                    >
                      {overhangText(c.dilution_overhang_pct, c.dilution_read).text}
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      {unplotted.length > 0 && (
        <div className="bs-tier-sub">
          {unplotted.length} member{unplotted.length === 1 ? "" : "s"} listed in the table above{" "}
          {unplotted.length === 1 ? "is" : "are"} not plotted on the scatter yet (missing purity or{" "}
          {xAxis === "market_cap" ? "market cap" : "20d ADV"}).
        </div>
      )}
    </div>
  );
}
