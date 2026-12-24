import type { FundAttachOut } from "../api/hooks";

// What an add from the radar says about the company's data: the attach starts its load server-side and answers with
// the job (`ingest`) or the onboarding queue (`onboarding`, whose `not_started` means the load was due now and could
// not be started). No line when nothing was added.
export const LOADING_NOW = "Added. Its prices and filings are loading now; the price appears in a few minutes.";
export const LOADING_LATER =
  "Added. Its prices and filings load in the background outside the nightly window; until then it shows no price.";
export const LOAD_NOT_STARTED =
  "Added, but the load of its prices and filings could not be started. They load in the background or with the next nightly run; until then it shows no price.";

export function loadLine(r: Pick<FundAttachOut, "added" | "ingest" | "onboarding">): string | null {
  if (!r.added) return null;
  if (r.ingest) return LOADING_NOW;
  if (r.onboarding) return r.onboarding.not_started ? LOAD_NOT_STARTED : LOADING_LATER;
  return null;
}
