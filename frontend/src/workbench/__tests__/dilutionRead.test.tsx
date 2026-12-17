import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

// A company with no convertible-note data on file: the scored read gives its dilution no pips and a `dilution:no_data`
// entry with the sentence; every meter says "no data" in words, never a "—" that reads as no overhang.
vi.mock("../../api/hooks", () => ({
  useExtract: () => ({ data: undefined, error: null, isFetching: false, refetch: vi.fn() }),
  useIngestPrices: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
  useAutoConfirmShares: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
}));

import { ScoredRow } from "../ScoredRow";
import { DILUTION_READ_WORDS, dilutionRead, meterValueLabel, overhangText } from "../format";
import { overhangCell } from "../../dashboards/peer-table/tableView";

const NOTE = "No dilution data: the backend's sentence.";
const fig = (pips: number | null, value: number | null) => ({ pips, value, provenance: [] });
const read = (status: string, note?: string) => ({
  pips: null,
  value: null,
  provenance: [{ source: "computed", ref: `dilution:${status}`, detail: note ? { note } : {} }],
});
const member = (dil: unknown) => ({
  security_id: "s-1",
  ticker: "ACME",
  name: "Acme",
  instrument_kind: "equity",
  segment: null,
  purity: fig(null, null),
  runway: fig(null, null),
  catalysts: fig(0, 0),
  dilution: dil,
  market_cap: fig(null, null),
  fit: "unrated",
});

describe("no dilution data", () => {
  it("the scored row's meter says no data with the sentence on hover", () => {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    render(<ScoredRow member={member(read("no_data", NOTE)) as any} selected={false} onSelect={() => {}} />);
    const meter = screen.getByTestId("wb-meter-dilution");
    expect(meter).toHaveTextContent("no data");
    expect(meter).not.toHaveTextContent("—");
    expect(meter).toHaveAttribute("title", NOTE);
  });

  it("each reason has its own words; a measured overhang keeps its pips", () => {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const f = (s: string) => read(s) as any;
    expect(meterValueLabel("dilution", f("no_data"))).toBe("no dilution data");
    expect(meterValueLabel("dilution", f("none_live"))).toBe("no live convertible notes");
    expect(meterValueLabel("dilution", f("unmeasured"))).toBe("overhang not measured");
    expect(dilutionRead(f("none_live"))).toEqual({ status: "none_live", words: DILUTION_READ_WORDS.none_live });
    expect(dilutionRead({ pips: 1, value: 6, provenance: [] })).toBeNull();
    expect(meterValueLabel("dilution", { pips: 1, value: 6, provenance: [] })).toBe("6% overhang");
  });

  it("Build Studio and the Peer Table say it in the cell", () => {
    expect(overhangText(null, "no_data")).toEqual({ text: "no data", title: DILUTION_READ_WORDS.no_data });
    expect(overhangText(null, "no_data", true).text).toBe("no dilution data");
    expect(overhangText(6.04, null).text).toBe("6.0%");
    expect(overhangText(null, null).text).toBe("—");
    expect(overhangCell({ value: null, gap: "no_dilution_data", note: null }).text).toBe("no dilution data");
    expect(overhangCell({ value: null, gap: "overhang_unmeasured", note: null }).text).toBe("overhang not measured");
    expect(overhangCell({ value: null, gap: "no_convert", note: null }).text).toBe("—");
    expect(overhangCell({ value: 6, gap: null, note: null }).text).toBe("6.0%");
  });
});
