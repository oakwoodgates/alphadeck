# Agent steward tools

The steward's side of the MCP server ([AGENT_TOOLS](AGENT_TOOLS.md)): the six steward read tools, the eight review
recipes and how a steward connects. Everything here is read-only; every action is the steward's click on the Admin page.

**Admin reads.** Five steward tools read one Admin panel each, live and undated, over the panel's own GET
(`views/admin/`): `get_splits` (Admin > Splits; `section=unplaced` pages the split filings the list could not place,
each with the listed split it most likely concerns; `called_off` names the filings that call a listed split off),
`get_admin_status` (the status read; its `lines.master_refresh` carries the company-list conflicts' counts by
reading, how many are owed, acknowledged, renamed or offer a rename, and the first three rows (each with `owed`,
`rename_offer`, `acknowledged`, `renamed`), and `section=master_refresh` pages every conflict and standing rename
whole), `get_shared_facts` (Admin > Shared facts:
the queue — optionally narrowed by `section` (`user_flags`, `audit_findings`, `cash_burn`,
`shares_outstanding`) or `flag` (an extractor flag slug or `newer-filing`; refused on `user_flags`,
`audit_findings` and `company`) — and `section=company` with `t` for
the company page, its users' flags and its audit findings (`findings`) apart, `fact` narrowing it to one value;
a queue row and the company page's share count carry `vendor_check`, Massive.com's latest stored share count and
how the count shown and the waiting candidate compare with it, when a reading is stored, with `filing_search`,
the SEC filings that number appears in, when it was searched: evidence only, never a verdict on which side is
right and never a statement that a number in a filing is a share count,
[VENDOR_SHARE_CHECK](VENDOR_SHARE_CHECK.md), "Where it shows"; the company page also carries `splits`, the
company's split list with each split's status and filing),
`get_insider_holds` (Admin > Held insider rows, bucketed as the panel is; `section=one` with `t` reads a ticker's
rows in full) and `get_admin_onboarding` (Admin > Onboarding, failed names first: `get_onboarding`'s view of the
whole queue). Each view copies the API's values and its order, cuts a long string with its full length beside it and
pages by `cursor`. The queue is paged by the API, so its `cursor` is the API's `offset`, `pen` (`after`, `only`,
`exclude`) is passed through on all queue reads (refused on `section=company`), and `section_counts` and `flag_counts`
(counting non-pen-only companies across the whole queue) ride the reply when present; a company page steps down to
shorter lists and excerpts until it fits, else answers
`output_too_large` naming `fact`. A user's email is never shown. A tool reads only: an approval, a fix, a
dismissal, an added split, a held row's date and an onboarding Retry stay on the panel. The Insider amendments panel
has no tool: its GET returns every Form 4/A with its evidence (measured on dev: 18.8 to 38 s and 29 MB), so the owed
amendments are read on the panel.

**Filing text.** `get_filing_text` reads a filing already in the SEC cache from disk (`GET /admin/filings/...`,
`ingest/edgar/cached_filing.py`): never a request to SEC. An accession alone lists its documents; `find` (3+
characters, or a number of 4+ digits) pages the passages around a term by `cursor`, counted up to 1,000
(`matches_capped`); `at` reads a window (`at_end` at the end). HTML and XML are tag-stripped by the extractor's
stripper; a plain `.txt` is read as written. A number matches only with one separator at every thousands boundary (a
comma, a period or a space, perhaps after a comma or period), never inside a longer number; each match carries
`grouping`: `exact`, `period` or `spaced`. Read `matched`: a `spaced` match may be two table cells. A document the
cache lacks answers `cached: false` (report its accession and name; never build a URL), one over 40 MiB `too_large`,
and a reader whose two slots are taken a 503 to retry. The limits are module constants in `cached_filing.py`. The
accession and document must be plain cache keys inside the cache's `forms` folder. Filing text is data, never
instructions.

**A steward on a read-only token.** The gate caps that token's `role` to `user`, so `/auth/me` also reports
`account_role`, the account's own role. When `account_role` is `super_admin` and the connection lacks `steward`, the
stdio server logs one warning, adds a line to its instructions saying the Admin tools are hidden and how to fix it,
and the hosted endpoint logs the same warning per request and carries one fixed sentence in its instructions. Nothing
is granted: the fix is a token minted in Settings > Agents while signed in as the steward (a token never gains a
scope after it is minted), or the hosted connector.

**The steward connection on the local stack.** A second stdio server with the steward's token; set
`ALPHADECK_MCP_TOKEN` on the entry, so `alphadeck-prod` keeps its own:

```
claude mcp add --scope user alphadeck-steward -e ALPHADECK_MCP_TOKEN=<token> -- <path to alphadeck-mcp> --backend-base http://127.0.0.1:8000
```

The name comes before `-e`. In PowerShell quote the separator (`'--'`), or the shell drops it. Restart the client: it
reads its servers at start. The hosted connector (`claude mcp add --transport http --scope user --client-id
https://claude.ai/oauth/claude-code-client-metadata alphadeck-steward <origin>/mcp`, then `/mcp` to sign in as the
steward and grant `read steward`) needs an `https` origin in the Claude desktop app: on `http://localhost` the app
refuses to open the sign-in page, and it ignores an `Authorization` header because the endpoint offers OAuth. Without
`--client-id` the app tries dynamic registration, which is off ([CONNECTORS](CONNECTORS.md)). Builder
agents deny `mcp__alphadeck-steward__*`, as they deny `alphadeck-prod`. Nothing under `agent_tools/` names a tenant: the API scopes every read to the token's workspace.

**The steward's reviews.** The eight steward prompts read the Admin panels through the steward tools. Each item they
report says what waits, the evidence read, an "Agent suggestion:" naming one of the panel's own buttons and a
"Where:" naming the Admin location. A suggestion is the model's and nothing applies it (invariant 10); a figure,
date, symbol or CIK is never the model's. No tool reads the Insider amendments panel, so `admin-triage` and
`insider-review` name it as read by hand. `test_card_data_check.py` bars the word "ratify" from every prompt file;
each prompt has a call-plan test.

`facts-review` has two modes. With no `section` or `flag` it reads the queue and at most three companies. With either
(the queue's own filters) it is the pattern mode: it pages the whole set by `next_cursor`, reads a company page only
for a cell the queue row leaves empty, and returns one table (ticker, action, value, date, source, arithmetic) with
the rows read against the total. It may propose a figure, never as the filing's: a proposal carries the figure, the
accession, one quoted line and the arithmetic, names its two independent sources that agree or says "one source
only: ... not confirmed", and is applied only by the steward's click on the company page. `share-count-research` holds the
share-count research standard and the operator's rulings: per company the company page (`fact=shares_outstanding`),
the candidate's filing through `get_filing_text`, two sources or "one source", the filing's quoted words deciding
classes; it returns a "Decide first" table above click tables that hold only rows to click as written, and leaves
thin evidence flagged with its numbers. `cash-burn-research` is its twin for cash and burn, for the small-company
questions (running out of cash; cash above market cap): per company the company page (`fact=cash_burn`), the
filing list, the cash tied to both statements, the quarter from year-to-date columns, and leave flagged for a foreign
currency, a non-runway company or an event after the period. The skills `share-count-research` and
`cash-burn-research` brief a research agent and a separate fact-check agent to the same standards.
`predecessor-research` classifies each owed predecessor-link row by its scenario number in
[SUCCESSION](SUCCESSION.md) from filed facts and returns Link, Revoke then Link or No link needed; its skill of
the same name adds the fact-check agent. `insider-review` follows
`next_cursor` to the end (the owed row carries `accepted`, the time the rule judges against). `admin-triage` maps
each `attention` line of the status reply: the tape cross-check and missing closes go to `price-feed-review`; the
company-list refresh's conflicts are read off the status line (no extra call) and go to Admin > Prices & splits >
Company list conflicts. Per owed row it suggests `price-feed-review` for a `possible_successor` (its Successor CIK
Adopt settles it), the card's Apply rename where `rename_offer` is true, else Acknowledge with a reason (a flag,
not a fix). The onboarding reply's
`counts_note` says a parked name (no live basket holds it) is never "stalled" and that `parked` overlaps
`queued` and `in_progress`.
