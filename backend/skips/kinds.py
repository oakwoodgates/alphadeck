"""The registry of skip kinds: what can be skipped, in plain words, and where each shows.

``tone``: ``loss`` (the platform lacks something it should hold; loud when new) or ``correct`` (always quiet).
``shows``: ``run_report`` (the nightly record and its Admin list), ``discovery_runs`` and ``run_files`` (Admin's
list only), ``flag_inputs`` (the company's own data flags and Admin's list), ``nightly_issues`` (one Admin line
while new ones exist), ``ops_issue`` (one event per run; ``db.ops_issue.KINDS`` derives from here). Pure.
"""

from __future__ import annotations

from dataclasses import dataclass

LOSS = "loss"
CORRECT = "correct"
TONES = (LOSS, CORRECT)

RUN_REPORT = "run_report"
DISCOVERY_RUNS = "discovery_runs"
FLAG_INPUTS = "flag_inputs"
NIGHTLY_ISSUES = "nightly_issues"
RUN_FILES = "run_files"
OPS_ISSUE = "ops_issue"
SURFACES = (RUN_REPORT, DISCOVERY_RUNS, FLAG_INPUTS, RUN_FILES, NIGHTLY_ISSUES, OPS_ISSUE)

# the ops_issue area a skip kind reports under (``db.ops_issue.AREAS``)
OPS_AREA = "jobs"

FORM4_UNPARSEABLE = "form4_unparseable"
FORM4_ROWS_UNDATED = "form4_rows_undated"
FORM4A_SUPERSEDE_UNDATED = "form4a_supersede_undated"
SCHEDULE13_IDENTITY = "schedule13_identity"
SCHEDULE13_STAKE_UNREAD = "schedule13_stake_unread"
FILING_DATE_UNREADABLE = "filing_date_unreadable"
INDEX_DATE_UNREADABLE = "index_date_unreadable"
FILING_LIST_UNREAD = "filing_list_unread"
SPAC_ITEMS_UNREAD = "spac_items_unread"
FUND_SHARES_BACKUP = "fund_shares_backup"
PRICE_CLOSE_REFUSED = "price_close_refused"
PRICE_RANGE_REFUSED = "price_range_refused"
PRICE_FILL_UNREAD = "price_fill_unread"
PRICE_SCALE_UNREAD = "price_scale_unread"
PRICE_PROTECTED_SCALE = "price_protected_scale"
PRICE_SESSION_HELD = "price_session_held"
REVENUE_Q4_REJECTED = "revenue_q4_rejected"
SHARE_ROW_UNREAD = "share_row_unread"
DISCOVERY_NO_ENTRY = "discovery_no_entry"
FORM4_OTHER_ISSUER = "form4_other_issuer"
SCHEDULE13_OUTBOUND = "schedule13_outbound"
LAGGARD_OTHER_SESSION = "laggard_other_session"
FLAG_FUNDAMENTALS_UNREAD = "flag_fundamentals_unread"
FLAG_PREDECESSOR_UNREAD = "flag_predecessor_unread"
FLAG_FEED_STOP_UNREAD = "flag_feed_stop_unread"
FLAG_SPLIT_FIX_UNREAD = "flag_split_fix_unread"
FLAG_RUN_RECORD_UNREAD = "flag_run_record_unread"
RUN_FILE_UNREAD = "run_file_unread"
GARDENER_UNFINISHED = "gardener_unfinished"
MEMBER_LOAD_NOT_STARTED = "member_load_not_started"
SHARE_COUNT_PART_UNREAD = "share_count_part_unread"
CASH_PART_UNREAD = "cash_part_unread"
SPLIT_PART_UNREAD = "split_part_unread"
PURITY_EXHIBIT_UNREAD = "purity_exhibit_unread"
BLUEPRINT_LINK_NOT_SAVED = "blueprint_link_not_saved"

# the kinds the SPAC and fund radars report: their filings belong to no thesis
RADAR_KINDS = (INDEX_DATE_UNREADABLE, SPAC_ITEMS_UNREAD)


@dataclass(frozen=True)
class SkipKind:
    """One kind: ``label`` names it on Admin, ``detail`` says in one sentence what it means and what the
    steward can do; ``tone`` and ``shows`` as in the module docstring."""

    key: str
    label: str
    detail: str
    tone: str
    shows: frozenset[str]

    @property
    def loud_when_new(self) -> bool:
        return self.tone == LOSS


def _kind(key: str, label: str, detail: str, tone: str, *shows: str) -> SkipKind:
    return SkipKind(key, label, detail, tone, frozenset(shows))


# The registry, in display order: losses first.
KINDS: dict[str, SkipKind] = {
    k.key: k
    for k in (
        _kind(
            FORM4_UNPARSEABLE,
            "Form 4s that could not be read",
            "A Form 4 or 4/A that failed to fetch or parse, so its insider trades are missing. It is "
            "retried every night and leaves this list once it reads.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            FORM4_ROWS_UNDATED,
            "Form 4s with a trade left out for having no date",
            "The filing gives a trade no transaction date, so that trade is missing; its dated trades are "
            "stored. A filing is read once, so it leaves this list after a night: open it on EDGAR to see the "
            "trade.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
            OPS_ISSUE,
        ),
        _kind(
            FORM4A_SUPERSEDE_UNDATED,
            "Amended Form 4s that replace an earlier amendment without a readable date",
            "The filing says it replaces an earlier amendment, but no date was read in that sentence, so the "
            "sentence removed nothing by itself. An earlier trade the filing reports again with the same "
            "owner, date, type, shares and price, and nothing else in conflict, is still replaced, one "
            "for one. A filing is read once, so it leaves this list after a night. While an "
            "earlier amendment's trades still count, its card under Insider amendments says so and "
            "what you can do.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
            OPS_ISSUE,
        ),
        _kind(
            SCHEDULE13_IDENTITY,
            "13D/G filings stored without their filer",
            "The filer could not be read, so the filing is stored with no filer or stake. It is retried "
            "every night and leaves this list once it reads.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            SCHEDULE13_STAKE_UNREAD,
            "13D/G filings whose stake could not be read",
            "The first percent of class on the cover is not a number, so the filing is stored with no stake or "
            "with a later filer's on the same cover. A filing is read once, so it leaves this list after a "
            "night: open it on EDGAR to see the stake.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
            OPS_ISSUE,
        ),
        _kind(
            FILING_DATE_UNREADABLE,
            "Filings whose date could not be read",
            "SEC's filing list for the company gives the filing no readable date, so whatever needs the date "
            "goes without it: the stored filing list, and the checks for delistings, name changes and company "
            "successions. It is read again every night and leaves this list once SEC's list gives a date.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            INDEX_DATE_UNREADABLE,
            "SPAC and fund filings whose date could not be read",
            "SEC's daily index gives the filing no readable date, so the SPAC or fund radar left it out. The "
            "radars read each day's index three nights running, then the filing leaves this list whether or not "
            "it was read: open it on EDGAR to see what was missed.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            SPAC_ITEMS_UNREAD,
            "SPAC 8-Ks whose item codes could not be read",
            "SEC's filing list for the company could not be read, so the SPAC radar stored the 8-K without its "
            "item codes and it moves no deal status. The radar reads each 8-K three nights running, then the "
            "filing leaves this list whether or not it was read: open it on EDGAR to see what it says.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            FILING_LIST_UNREAD,
            "Companies whose SEC filing list could not be read",
            "The nightly checks for delistings, name changes, deregistrations and company successions went "
            "without the company. It is read again every night and leaves this list once it reads.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            FUND_SHARES_BACKUP,
            "Fund share counts taken from a backup source",
            "The first source failed or its answer could not be read, so the fund's share count came from the "
            "next one, which may be rounded. The first source is asked again every night, and the fund leaves "
            "this list once it answers.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            PRICE_CLOSE_REFUSED,
            "Yahoo closing prices of zero or less",
            "No share closes at zero or below, so Yahoo's price for that day was not used and the day counts as "
            "one Yahoo sent no close for. A price already stored for it stays, and on the night itself "
            "Massive.com's close is used when it has one. Check the company's chart for that day. The row leaves "
            "this list once Yahoo sends a real close or the day is older than the history read each night.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            PRICE_RANGE_REFUSED,
            "Prices whose open, high or low could not be right",
            "The day's open, high or low was zero or less, the high was below the low, or the close was outside "
            "them, so the figures that could not be trusted are not stored; the close is. A close outside the "
            "day's range usually means one bar holds two price scales, most often a split not yet applied: check "
            "the company's splits and its chart around that day. A bar already stored keeps its figures. The row "
            "leaves this list once the feed sends a bar that agrees with itself or the day is older than the "
            "history read each night.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            PRICE_FILL_UNREAD,
            "Missing closes whose backup price could not be read",
            "The price feed gave no close for a session, and Massive.com's row for it could not be read, so "
            "the session still has no price. Near a split it is asked again on later nights while the session "
            "is recent; otherwise the next night's price pull usually brings the close. The company then leaves "
            "this list whether or not the close was found.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            PRICE_SCALE_UNREAD,
            "Prices before a split whose scale could not be checked",
            "Nothing showed whether the price feed had already adjusted these days for the split, so they were "
            "taken as served. Compare the company's chart across the split. The row can leave this list "
            "the next night without the prices having been checked.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            PRICE_PROTECTED_SCALE,
            "Massive.com prices kept without settling a split's scale",
            "A price kept from Massive.com stands beside history that may have been adjusted for a split, and it "
            "was left as it is, or Yahoo's own price for that day was not recorded. Check the company's split "
            "list and its chart. It is checked again every night. One that stays on this list needs the operator's split repair.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            PRICE_SESSION_HELD,
            "Prices waiting on a split",
            "A split leaves the stored price in question. Either Yahoo's and Massive.com's prices for the night "
            "differ by the size of a split that is not in force; or a listed split has traded and still needs "
            "review; or one traded before its listed first session; or Yahoo moved its history by the size of a "
            "split that is not listed. The stored history was kept. Check the company's split list. The row "
            "leaves this list once the split list explains the prices.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            REVENUE_Q4_REJECTED,
            "Fourth-quarter revenue that could not be worked out",
            "The fourth quarter is the year less its first nine months. SEC's figures make it zero or less, so "
            "the quarter is not stored and the company's revenue has a gap there. A year with no revenue at all "
            "is not listed. It is worked out again every night and leaves this list once a filing gives a "
            "usable figure.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            SHARE_ROW_UNREAD,
            "Share counts SEC's data gives without a date, a number or a filing",
            "SEC's data file lists the count but lacks something needed to store it, so it was left out. It is "
            "read again every night and leaves this list once SEC's file is complete.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            DISCOVERY_NO_ENTRY,
            "Listed companies discovery found that are not in the company list",
            "SEC's ticker file shows a ticker for the company, but the shared company list has no entry for "
            "it, so it never reached an Inbox. It leaves this list once it has an entry.",
            LOSS,
            DISCOVERY_RUNS,
        ),
        _kind(
            FLAG_FUNDAMENTALS_UNREAD,
            "Fundamentals checks",
            "SEC's data file or filing list kept for the company is missing or damaged, or lists a recent "
            "report with no readable date or no accession number, so nothing sure says whether its fundamentals are current. It leaves this list once a nightly run stores a good copy.",
            LOSS,
            FLAG_INPUTS,
        ),
        _kind(
            FLAG_PREDECESSOR_UNREAD,
            "Predecessor share-count checks",
            "SEC's data file kept for the company or its predecessor is missing or damaged, so nothing says "
            "whether the predecessor's share counts are left out. It leaves this list once a nightly run "
            "stores a good copy.",
            LOSS,
            FLAG_INPUTS,
        ),
        _kind(
            FLAG_FEED_STOP_UNREAD,
            "Reasons a price feed stopped",
            "A row of the nightly run's stopped-feed list is damaged. The stopped feed is still flagged from "
            "the stored prices, without saying whether the company was renamed or closed.",
            LOSS,
            FLAG_INPUTS,
        ),
        _kind(
            FLAG_SPLIT_FIX_UNREAD,
            "Split repair records",
            "A record of the price history Alpha Deck re-scaled for a split is damaged, so a split may not "
            "say its history was corrected.",
            LOSS,
            FLAG_INPUTS,
        ),
        _kind(
            FLAG_RUN_RECORD_UNREAD,
            "Nightly run records",
            "A nightly run's record, or a row of it, is damaged. The flags for a failed or missing "
            "fundamentals refresh then rest on the other runs.",
            LOSS,
            FLAG_INPUTS,
        ),
        _kind(
            RUN_FILE_UNREAD,
            "Job run records",
            "The record of a job's newest run is damaged or cannot be opened, so its line on Admin or a "
            "dashboard shows the run before it and says so. It leaves this list once a later run saves a good one.",
            LOSS,
            RUN_FILES,
        ),
        _kind(
            GARDENER_UNFINISHED,
            "A card's Gardener check did not finish",
            "A read or a save failed while someone ran a card's Gardener check, so its counts may be short. The "
            "card says what was not checked; running the check again tries it again.",
            LOSS,
            OPS_ISSUE,
        ),
        _kind(
            MEMBER_LOAD_NOT_STARTED,
            "The data load for a card's new companies did not start",
            "The companies were added, but the load of their prices and filings could not be started. They load "
            "in the background or with the next nightly run.",
            LOSS,
            OPS_ISSUE,
        ),
        _kind(
            SHARE_COUNT_PART_UNREAD,
            "Part of a filing's share count could not be read",
            "A count tagged on the filing's cover, a foreign filer's ADS ratio change or ADR program ending, or a "
            "newer 6-K was left out of the share count reading. Open the filing before approving the count.",
            LOSS,
            OPS_ISSUE,
        ),
        _kind(
            CASH_PART_UNREAD,
            "Part of a filing's cash and burn could not be read",
            "A figure the filing gives was left out of the cash and burn reading. Open the filing before "
            "approving the value.",
            LOSS,
            OPS_ISSUE,
        ),
        _kind(
            SPLIT_PART_UNREAD,
            "Part of a split filing could not be read",
            "A document of the filing has no text, or a sentence ending the ADR program has no date, so the split "
            "list was checked without it. Open the filing on EDGAR to see what it says.",
            LOSS,
            OPS_ISSUE,
        ),
        _kind(
            PURITY_EXHIBIT_UNREAD,
            "An annual report's exhibit could not be read for a purity estimate",
            "The financial statements exhibit could not be searched, so the passages came from the main document "
            "alone. Running the extract again tries it again.",
            LOSS,
            OPS_ISSUE,
        ),
        _kind(
            BLUEPRINT_LINK_NOT_SAVED,
            "A blueprint link was not saved because its name is taken by a built-in link",
            "Context, ETFs and Bench are built-in links on every card, so a drafted link with one of those names "
            "was left out with its search terms. The card's owner can add the terms on the card.",
            LOSS,
            OPS_ISSUE,
        ),
        _kind(
            FORM4_OTHER_ISSUER,
            "Form 4s about another company",
            "The company is the reporting owner, not the issuer; the filing belongs to the other company. "
            "Correct, nothing to do.",
            CORRECT,
            RUN_REPORT,
        ),
        _kind(
            SCHEDULE13_OUTBOUND,
            "13D filings about another company",
            "The company filed it about a stake it holds in another company; the filing belongs to that "
            "company. Correct, nothing to do.",
            CORRECT,
            RUN_REPORT,
        ),
        _kind(
            LAGGARD_OTHER_SESSION,
            "Companies left out of a card's laggard check",
            "The company's last price is for a different session than most of its card's, so its return was not "
            "compared with theirs and it could not be named a laggard that night. The row says both dates. "
            "Correct, nothing to do here: a price that is missing is on the missing closes list.",
            CORRECT,
            RUN_REPORT,
        ),
    )
}


def kind_of(key: str) -> SkipKind:
    """The registered kind, or ``ValueError``: an unknown kind is a programming error, never a silent drop."""
    spec = KINDS.get(key)
    if spec is None:
        raise ValueError(f"unknown skip kind {key!r}")
    return spec


def kinds_showing(surface: str) -> tuple[SkipKind, ...]:
    """The kinds that reach ``surface``, in registry order."""
    return tuple(k for k in KINDS.values() if surface in k.shows)
