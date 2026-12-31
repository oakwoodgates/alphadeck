"""The rule log: the declared changes to the call logic, in order.

When a fingerprint change moves history, the new edition's label comes from the entries not yet
carried by the current edition; an undeclared change is marked "unexplained change". To
declare one, append one ``RuleEntry`` at the end, in the same PR: ``id`` unique, stable, kebab-case;
``date`` the merge day; ``label`` a few plain words; ``description`` one sentence. Never edit or
remove an entry.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class RuleEntry:
    """One declared change to the call logic."""

    id: str
    date: date
    label: str
    description: str


# Append-only. See the module docstring for how to declare a change.
RULE_LOG: tuple[RuleEntry, ...] = (
    RuleEntry(
        id="2026-10-silent-links",
        date=date(2026, 10, 26),
        label="Context and Bench links never count toward the call",
        description=(
            "A company the operator places in a thesis's Context or Bench link stays visible but is "
            "removed from the call's inputs, so its signals never warm, arm or veto the card."
        ),
    ),
    RuleEntry(
        id="2026-10-13d-holder-screen",
        date=date(2026, 10, 28),
        label="13Ds from control holders and insiders no longer fire",
        description=(
            "A Schedule 13D whose filer holds 50% or more of the class, or is an officer or director of "
            "the company on its own Form 4s, stays visible but no longer fires the activist-stake "
            "conviction, because a parent, founder or CEO is not an outside party committing new capital."
        ),
    ),
    RuleEntry(
        id="2026-11-market-holiday-calendar",
        date=date(2026, 10, 31),
        label="market holidays are not sessions",
        description=(
            "The session calendar now skips the NYSE's full-day closures, so the nightly no longer runs or "
            "pages on a market holiday, entry-window and split session counts no longer count one, and a "
            "price bar dated a holiday is neither stored nor read."
        ),
    ),
    RuleEntry(
        id="2026-11-entry-window-next-session",
        date=date(2026, 10, 31),
        label="a trigger counts only while the next session is inside its window",
        description=(
            "A trigger is live on a night only while the first market session after that night falls on or "
            "before its window's last day, so no card shows an arm, a warm-up or a risk on a night whose "
            "next session is already outside the window."
        ),
    ),
    RuleEntry(
        id="2026-11-filings-dated-by-acceptance",
        date=date(2026, 11, 2),
        label="8-Ks, 13D/Gs and revenue count from when they appeared on EDGAR",
        description=(
            "An 8-K, Schedule 13D/G or 10-Q/10-K revenue filing now counts from the market day SEC accepted "
            "it, not from its filing date, so a filing submitted after 5:30 pm ET (which SEC dates the next "
            "business day) counts on the night it appeared, on the live call and on every history view."
        ),
    ),
    RuleEntry(
        id="2026-11-night-ends-at-edgar-open",
        date=date(2026, 11, 2),
        label="a night's history read runs to 06:00 ET the next weekday",
        description=(
            "A night's history view now holds everything public before EDGAR's next open (06:00 ET on the "
            "next weekday, the line the late-row rule already used) instead of stopping at midnight, so a "
            "filing time stored past midnight no longer moves the filing to the next night, a Friday "
            "night's view holds what became known over the weekend, and a fact known only by its date "
            "counts from 06:00 ET that day, never on the night before."
        ),
    ),
    RuleEntry(
        id="2026-11-insider-clock-from-filing",
        date=date(2026, 11, 2),
        label="an insider cluster's window counts from its latest filing",
        description=(
            "An insider-buying cluster's liveness window and fire date now count from the night its latest "
            "Form 4 became public (its SEC acceptance) instead of its latest trade date, because the market "
            "could not act on a buy before the filing; the trade dates stay in the label and provenance."
        ),
    ),
    RuleEntry(
        id="2026-11-funds-in-etfs-link",
        date=date(2026, 11, 4),
        label="funds sit in the ETFs link and never count toward the call",
        description=(
            "Every fund on a card now sits in the fixed, silent ETFs link (migration 0073 moved the stored "
            "ones there), so a fund's own price breakout no longer warms or arms the card, leads the laggard "
            "read or takes the theme broadcast; it stays on the card, watched for price and fund flow."
        ),
    ),
    RuleEntry(
        id="2026-11-massive-split-hold-label",
        date=date(2026, 11, 5),
        label="split holds name Massive.com",
        description="Recorded split-hold messages use the market-data vendor's current name, Massive.com.",
    ),
    RuleEntry(
        id="2026-11-meta-index-card",
        date=date(2026, 11, 6),
        label="a meta index card has no voting names",
        description=(
            "A card the operator marks as a meta index card keeps its links and its ingest, but none of its "
            "names count toward the call, so it stays Incubating; every existing card's call is unchanged, "
            "because the switch defaults off."
        ),
    ),
    RuleEntry(
        id="2026-11-catalysts-dated-by-record-date",
        date=date(2026, 11, 11),
        label="a DOE award catalyst counts from the date it was recorded",
        description=(
            "A DOE award catalyst now counts from the date the award was recorded in the federal record "
            "(USAspending's first action date) instead of the day its work period starts, because the work "
            "period can start before the public could know of the award; an award with no record date "
            "still counts from the work period's start."
        ),
    ),
    RuleEntry(
        id="2026-11-insider-rows-dated-after-filing",
        date=date(2026, 11, 12),
        label="an insider trade dated after its own filing counts from the filing night",
        description=(
            "An insider trade whose date in the filing cannot be true (after the filing itself, or an "
            "impossible year) now counts from the night its filing became public when the filing was on "
            "time, and a late filing's row waits for a steward's decision instead of counting at the "
            "written date."
        ),
    ),
    RuleEntry(
        id="2026-11-amendment-linker-sees-held-rows",
        date=date(2026, 11, 12),
        label="an insider filing's correction replaces only the trade it corrects",
        description=(
            "When a filer corrects one trade of a Form 4 whose date could not be true, the correction now "
            "replaces that trade alone, so the filing's other trades stay counted; before, it could be read "
            "as a correction of the whole filing, or replace a different trade of the same size."
        ),
    ),
    RuleEntry(
        id="2026-11-held-row-reads-its-filings-acceptance",
        date=date(2026, 11, 12),
        label="a held insider trade reads its filing's acceptance time",
        description=(
            "An insider trade held because its date could not be true, written before its filing's "
            "acceptance time was known, now reads that acceptance time once the filing's stored trades carry "
            "it, so it counts from when the filing became public and the steward can date it; before, it "
            "kept counting from when we held it and could not be dated."
        ),
    ),
    RuleEntry(
        id="2026-11-v2-company-catalysts-from-the-platform-only",
        date=date(2026, 11, 14),
        label="company catalysts are read from the platform only",
        description=(
            "V2: company catalysts are read from the platform only; a catalyst stored under a workspace no "
            "longer arms. A card that a workspace's own company catalyst used to arm or strengthen now reads "
            "only the platform's catalysts for that company."
        ),
    ),
    RuleEntry(
        id="2026-11-v2-thesis-catalysts-count",
        date=date(2026, 11, 18),
        label="a catalyst on a card's list counts toward that card's call when the operator switches it on",
        description=(
            "V2: an entry on a card's catalyst list counts toward that card's call only when the operator gives "
            "it a grade and a citation and turns on 'counts toward the call', from the night it was saved and "
            "never from its typed date; an entry naming members is a catalyst conviction on each of them on this "
            "card only, and where a platform catalyst is live on the same name the stronger of the two counts (a "
            "full tie goes to the platform) and the other is shown as also live, not counted; an entry naming "
            "none is the card's theme conviction, which moves onto the list unchanged, its one existing row "
            "keeping its stated date 2026-01-15 as the single named exception to counting from the night it was "
            "saved."
        ),
    ),
    RuleEntry(
        id="2026-12-13d-exit-does-not-silence-other-activist",
        date=date(2026, 12, 1),
        label="an exited 13D no longer silences another activist's active 13D",
        description=(
            "When a newer Schedule 13D filer exits below 5% via a 13D/A, that exited filing is excluded "
            "before choosing the live activist anchor so an earlier, still-active 13D by another filer "
            "remains live through its window instead of being silenced."
        ),
    ),
    RuleEntry(
        id="2026-12-insider-non-common-and-above-high",
        date=date(2026, 12, 2),
        label="insider trades in preferred, notes or warrants, or priced above double the day's high, no "
        "longer count",
        description=(
            "An insider buy or sale whose own filing title names a non-common security of the issuer "
            "(preferred stock, notes, debentures, bonds, warrants, rights or warrant-bearing units) no longer "
            "counts toward the insider buy or sell cluster, and an insider buy priced more than double the "
            "day's own high (the insider_offmarket_above_high_frac dial, split-scaled) is set aside like a buy "
            "below the day's low; both stay stored, are named on the card and shown grayed on the chart."
        ),
    ),
    RuleEntry(
        id="2026-12-successor-issuer-predecessor-history",
        date=date(2026, 12, 2),
        label="a successor issuer's linked predecessor history reaches its insider, 8-K and filing tapes",
        description=(
            "When a company re-registers under a new CIK as a successor issuer (an 8-K12B or 8-K12G3) and the "
            "steward links its predecessor's CIK (or a standing successor-CIK adopt already names it), the "
            "nightly insider (Form 4 and 4/A), 8-K, 13D/G and filing-index legs also read the predecessor's "
            "filings and store them on the successor's security, each counted from its own SEC acceptance, and "
            "the insider reader counts a Form 4 about the predecessor as the company's own. Replays and "
            "editions shift for linked names: their history no longer starts on the succession date. An undone "
            "link takes the predecessor's filings back out of every reader."
        ),
    ),
    RuleEntry(
        id="2026-12-successor-issuer-predecessor-values",
        date=date(2026, 12, 3),
        label="a successor issuer's revenue and share history include its linked predecessor's filings",
        description=(
            "For a company with a linked predecessor CIK (or a standing successor-CIK adopt), the nightly "
            "fundamentals leg also reads the predecessor's SEC companyfacts: its quarterly revenue joins the "
            "series the revenue-acceleration trigger reads, each quarter counted from its own filing, and where "
            "both companies' filings report one quarter on one day the company's own wins. The predecessor's "
            "share counts join the series the share-creep risk reads only when one of the company's own filings "
            "restates a predecessor count at the same number (one new share for one old) and none differs; "
            "otherwise they stay out and a data flag says why. Revenue and share-creep reads can change for "
            "linked names, in replays and editions too. Share counts and cash shown as platform values read a "
            "predecessor's filing only while the company has none of its own, and then wait for the steward."
        ),
    ),
    RuleEntry(
        id="2026-12-split-confirm-guards",
        date=date(2026, 12, 8),
        label="splits: newest filing wins, call-offs and vendor withdrawals send a split back to review",
        description=(
            "The split list reads the newest company filing about a split before its first session (a later 8-K or "
            "amendment that changes the ratio or date supersedes the earlier one), and a split the system listed "
            "goes back to review, no longer applied to prices or share counts, when the company calls it off by its "
            "first session or Massive.com stops listing it for three complete pulls; the steward's own decisions "
            "stand and are marked instead. Prices and share counts on a card can change where a split moves."
        ),
    ),
    RuleEntry(
        id="2026-12-split-step-window",
        date=date(2026, 12, 8),
        label="split checks look for the price step up to three sessions either side",
        description=(
            "The nightly self audit and the steward's plain Confirm look for a split's price step on each "
            "session within three of its listed first session before calling it never stepped; a step on a "
            "nearby session is named with its date and never fails. No call input changes."
        ),
    ),
    RuleEntry(
        id="2026-12-undone-cik-adopt-leaves-insider-read",
        date=date(2026, 12, 12),
        label="an undone successor-CIK adopt no longer counts as the company's own issuer",
        description=(
            "The insider read counts a Form 4 as the company's own only when its issuer is the company's current "
            "CIK, the prior CIK of a successor-CIK adopt that still stands, or a standing predecessor link. A CIK "
            "the steward adopted and then undid used to stay in that set, so the Form 4s stored while the adopt "
            "stood kept counting; they are now screened out at read, in replays and editions too."
        ),
    ),
    RuleEntry(
        id="2026-12-edition-cut-on-substance",
        date=date(2026, 12, 16),
        label="a new edition is cut only when a call changes",
        description=(
            "The automatic cut decides on the substance the what-changed view compares (a thesis's state or "
            "card verdict, a company armed or not, a company on the watch list or not, an armed company's "
            "verdict, entry grade, conviction grade or exit-by, an arm episode appearing, moving or "
            "vanishing, and a thesis the new run lacks), so a card whose words or evidence changed and no "
            "call did records no change instead of cutting an edition."
        ),
    ),
    RuleEntry(
        id="2026-12-push-newly-armed-names",
        date=date(2026, 12, 16),
        label="a newly armed name, an Armed first call and leaving Armed reach the user",
        description=(
            "The nightly push now follows three more changes against the call of record at or before the "
            "night. A name newly armed on a card Armed on both rows is pushed with the verdict held too (loud "
            "when the armed-name count rose and nothing fell). A thesis's first call is pushed loud when it is "
            "Armed. A thesis leaving Armed (save for Managing, a taken trade) is still never pushed, nor is a name "
            "de-arming on a card that stays Armed with no push; the pass-end digest names each such name and "
            "why. A second pass on the same night still never re-announces. No call input or recorded "
            "card changes."
        ),
    ),
    RuleEntry(
        id="2026-12-dilution-no-data",
        date=date(2026, 12, 17),
        label="a company with no dilution data says so",
        description=(
            "The dilution clock now tells a company with no convertible-note data on file apart from one whose "
            "notes all matured or cannot be measured, so the dilution meter, the Peer Table and Build Studio say "
            "no dilution data instead of a blank that reads as no overhang. When the dilution veto fires, its "
            "score and every recorded card are unchanged."
        ),
    ),
    RuleEntry(
        id="2026-12-supersede-needs-a-matching-date",
        date=date(2026, 12, 25),
        label="an amended Form 4 replaces an earlier amendment on a matching date, else trade by trade",
        description=(
            "When an amended Form 4 says it supersedes or replaces an earlier amendment, that sentence now "
            "removes an earlier amendment only when it gives a date that can be read and that matches the day "
            "the earlier one was filed or accepted. With no date read it used to remove every earlier "
            "amendment. Now, when the date removes nothing, an earlier amendment's trade is replaced only if "
            "the later filing reports it again with the same owner, date, type, shares and price, and nothing "
            "else on the two rows conflicts, one for one, the newest earlier amendment first. Any other "
            "earlier trade still counts, and the steward "
            "is told. Where both amendments correct the same trade of the original, the existing number "
            "match still applies."
        ),
    ),
    RuleEntry(
        id="2026-12-split-yahoo-and-price",
        date=date(2026, 12, 28),
        label="the split list trusts a split that Yahoo's history and Massive.com's price both show",
        description=(
            "While Massive.com is asked first for prices, the nightly confirms a listed split by itself when "
            "Yahoo moved its whole history by the listed ratio, Massive.com's price stepped by about that "
            "ratio on the listed first session, and every SEC filing in the split's window was read and none "
            "states another ratio or calls it off. Prices, insider prices and the split hold then follow "
            "it as any confirmed split. It never confirms a split whose sources state different ratios, one "
            "the list itself sent back to review, one a person has decided, one under 1.8 times, or one that "
            "traded before its listed first session."
        ),
    ),
    RuleEntry(
        id="2026-12-13d-about-another-company",
        date=date(2026, 12, 29),
        label="a 13D found to be about another company stops counting",
        description=(
            "A 13D whose filer could not be read at first is stored on the company whose SEC list carried it. "
            "When a later read finds the filing is about another company, it is now taken off this company's "
            "record, so it can never fire the activist-stake conviction here or show among its stakes. It used "
            "to stay for good and could fire with an unknown filer."
        ),
    ),
    RuleEntry(
        id="2026-12-laggard-one-session",
        date=date(2026, 12, 29),
        label="the laggard check compares returns that end on the same day",
        description=(
            "The laggard check now compares only companies whose last price is for the same session: the one most "
            "of the card's companies are on, the newer on a tie. A company whose last price is for another day is "
            "left out of the median and cannot be named a laggard that night. It used to mix returns ending on "
            "different days, which could create or miss a laggard."
        ),
    ),
    RuleEntry(
        id="2026-12-laggard-not-born-expired",
        date=date(2026, 12, 29),
        label="a laggard is not named once its leader's breakout is too old",
        description=(
            "A laggard counts its window from the leader's breakout, and a 52-week breakout stays live longer than "
            "that window. Past it, the laggard check now names no one. It used to name a laggard that had already "
            "expired. No call used it, but on a night held for a possible split the card could say a laggard "
            "confirmation was withheld when that one was already over."
        ),
    ),
    RuleEntry(
        id="2026-12-same-day-amendment-wins",
        date=date(2026, 12, 29),
        label="an amendment filed the same day as its original is the one read",
        description=(
            "When a company files a report and its amendment on one filing date with different numbers, the "
            "amendment's number is now read, for revenue, share counts, cash and burn. It used to be whichever "
            "SEC listed first. Revenue that became public on two different nights keeps both numbers, each from "
            "its own night. Share counts already stored are left as they are."
        ),
    ),
    RuleEntry(
        id="2026-12-price-range-refused",
        date=date(2026, 12, 29),
        label="a day's open, high or low that cannot be right is not used",
        description=(
            "A new price bar with an open, high or low of zero or less, a high below its low, or a close outside "
            "its own range now keeps its close and volume and leaves the figures that cannot be trusted empty. "
            "Such a range could cut a breakout's grade or drop a real insider buy as priced outside the day. "
            "Bars already stored are left as they are."
        ),
    ),
    RuleEntry(
        id="2026-12-risk-withheld-members",
        date=date(2026, 12, 29),
        label="a card names the companies a risk keeps from arming",
        description=(
            "A company with both keys that a risk blocked or de-armed is now listed on the card with its reason; "
            "it used to be on no list. The missing lines name such a risk only when no company on the card can "
            "arm, and then say which company it is on. No state, verdict, grade, date, armed company or watch "
            "list changes."
        ),
    ),
    RuleEntry(
        id="2026-12-break-cancels-its-confirmation",
        date=date(2026, 12, 30),
        label="a later filing no longer outdates the break that cancelled a breakout",
        description=(
            "A breakdown that matches a company's entry grade now cancels the confirmations dated before it, "
            "whatever date a later conviction carries, so the company does not arm or stay armed on them; if a "
            "newer confirmation remains, its grade, entry window and setup strength are read from that one. The "
            "break used to be compared with the latest of all the company's triggers, so a filing made after it "
            "could arm the company on the breakout it had cancelled."
        ),
    ),
    RuleEntry(
        id="2026-12-flip-confirmation-reason",
        date=date(2026, 12, 31),
        label="a card says why a confirmation is flip grade",
        description=(
            "A flip-grade confirmation is now worded by its cause: a breakout on light volume, a breakout on "
            "volume that closed weak, or a laggard with no live breakout of its own. Every one used to read as "
            "momentum-only with volume missing. No state, verdict, grade, date, setup strength or member list "
            "changes."
        ),
    ),
)


def _log(log: tuple[RuleEntry, ...] | None) -> tuple[RuleEntry, ...]:
    return RULE_LOG if log is None else log  # read at call time, never frozen into a default


def rule_ids(log: tuple[RuleEntry, ...] | None = None) -> list[str]:
    """Every declared entry's id, in log order — what an edition stores as "cut with"."""
    return [e.id for e in _log(log)]


def declared_since(
    carried: Collection[str], log: tuple[RuleEntry, ...] | None = None
) -> list[RuleEntry]:
    """The entries in ``log`` the current edition does not carry yet (``carried`` = the ids it was cut with,
    plus the ids any ``trial_no_change`` on it recorded) — the declared changes a cut now would be labeled
    with, in log order."""
    seen = set(carried)
    return [e for e in _log(log) if e.id not in seen]


def validate(log: tuple[RuleEntry, ...] | None = None) -> None:
    """Every id unique and non-blank, every label non-blank — the shape the editions store relies on."""
    ids = [e.id for e in _log(log)]
    if len(ids) != len(set(ids)):
        raise ValueError("RULE_LOG ids must be unique")
    for e in _log(log):
        if not e.id.strip() or not e.label.strip() or not e.description.strip():
            raise ValueError(f"RULE_LOG entry {e.id!r} needs an id, a label and a description")
