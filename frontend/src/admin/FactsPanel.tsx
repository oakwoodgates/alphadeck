import { Link, useLocation } from "react-router";

import { useCompanyValues } from "../api/hooks";
import { Drawer } from "../components/Drawer";
import { companyFactsPath } from "../nav";
import { CompanyFacts } from "./CompanyFacts";
import { usePanel } from "./panelRows";

// The company editor in a side panel beside the Facts & flags and Cash & burn lists (docs/ADMIN_FACTS.md, "The side panel"), like
// the Cockpit's name panel: the shared Drawer, non-modal, so the rows stay clickable and ↑ / ↓ keep stepping; ✕ or
// Escape closes it, ⤢ widens it. Opened by ?company=<security_id> (panelRows.ts); a company the read does not know
// shows the read's own error in the panel, never a strand (the ✕ is always there). The panel body is the company
// page without its way back, title or search; "Open full page" goes to /admin/facts/<id>, carrying this view as the
// way back. Escape in one of its fields first leaves the field (a second Escape closes), so a half-typed Fix
// survives a habitual Escape. Its writes refresh the queue like the full page's.

/** `lead`: which value's block comes first (Cash & burn leads with cash and burn; Facts & flags with the share count). */
export function FactsPanel({ asof, lead = "shares" }: { asof: string | null; lead?: "shares" | "cash_burn" }) {
  const { company, close } = usePanel();
  const loc = useLocation();
  // the same read (and cache entry) the panel body makes, for the header's ticker and name
  const q = useCompanyValues(company ?? undefined);
  if (!company) return null;
  const d = q.data;
  const title = d ? (
    <>
      <span className="cf-ticker">{d.ticker ?? "(no ticker)"}</span> <span className="cf-name">{d.name ?? ""}</span>
    </>
  ) : (
    "Company"
  );
  return (
    <Drawer
      open
      nonModal
      escapeLeavesFields
      onClose={close}
      title={title}
      actions={
        <Link
          className="adm-linkbtn fp-full"
          to={companyFactsPath(company, asof, loc.pathname + loc.search)}
          data-testid="fp-full"
        >
          Open full page
        </Link>
      }
    >
      <CompanyFacts key={company} securityId={company} asof={asof} variant="panel" lead={lead} />
    </Drawer>
  );
}
