# Value flags

A value flag is a plain user's report that a shared share count or cash/burn looks wrong or is missing. It tells
the steward and never changes the value; only the flagging user and the steward ever see it. A user raises,
lists and withdraws their own flags; the steward closes them as fixed or kept and can reopen a closed one. Read
this before you change the flag table, its routes, the Slack message or anything that reads `value_flag`. The
values themselves are [PLATFORM_VALUES](PLATFORM_VALUES.md). Naming guard: a value flag is not the extractor's
FLAG tier, not a candidate's `outcome='flag'` and not an audit finding: the share-count audit's findings share the
table (`origin = 'audit'`) and nothing else ([Audit findings](#audit-findings)).

## Code

| Piece | Module |
|---|---|
| Raise, withdraw, list; the steward's close, reopen and reads; the audit's raise (`raise_audit_finding`) | `platform_values/flags.py` |
| The audit's apply (one finding per loud value, the skips and their reasons) | `platform_values/audit.py`, `pipeline/verify_values.py` |
| The scheduled audit and its stored run; "Raise as findings" | `pipeline/share_audit.py`, `platform_values/audit_artifact.py`, `app/routers/admin_share_audit.py` |
| Every query of the table | `repositories/value_flag_repo.py` (and the user's read in `platform_values/user_view.py`) |
| The user's routes | `app/routers/value_flags.py` |
| The steward's routes | `app/routers/admin_platform_values.py` |
| The Slack message | `notify/flags.py` |
| Refusal sentences | `app/errors.py` (`VALUE_FLAG_SENTENCES`, `VALUE_FLAG_STEWARD`, `VALUE_FLAG_NOT_FOUND`) |
| Screens | user: `frontend/src/workbench/SharedValues.tsx`; steward: `frontend/src/admin/CompanyFacts.tsx`, `SharedFacts.tsx`, `AuditRun.tsx`, `FlagsFromUsers.tsx` (both origins, each in its own words: `factWords.ts` `ORIGIN_WORDS`) |

## How it works

**What may be flagged:** a company's share count or cash/burn in any state: a value shown, a value awaiting the
steward, or no value yet (a request to look at it). The request carries only the company, the value type and an
optional note. The server records the user and what was current when the flag was raised, from
`platform_values.state.read_state`: the shown fact (`seen_fact_id`), the candidate awaiting the steward
(`seen_candidate_id`), or neither. A share count the steward withheld ([STALE_COMPANIES](STALE_COMPANIES.md)) is
still recorded as `seen_fact_id`, with `seen_withheld` (0233): the record reads `withheld`, since the user saw no
count. When a value is shown and a newer candidate is pending, the flag targets the value shown. Screens say
"current when flagged".

**The table** (`value_flag`; migrations 0202, 0210, 0211, 0228, 0233, 0241; user-keyed, in `UNSCOPED_TABLES`):

- `origin` is `user` (a plain user's flag) or `audit` (an audit finding); no default, so every writer names it (a
  check admits only the two);
- one open flag per user and value (a partial unique index, `ux_value_flag_one_open_user`); an audit finding is
  about one fact, so a steward holds one open finding per value AND `seen_fact_id` (`ux_value_flag_one_open_audit`,
  0241; a finding that saw no fact counts as the all-zero uuid, so there is at most one such). Since 0241 a
  steward's own user flag and audit finding on one value no longer exclude each other at the index (before, they
  did, by accident of the shared key);
- closed once, as `fixed` or `kept` by the steward or `withdrawn` by the user; a trigger refuses any edit of a
  closed row, so a reopen appends a new row;
- a flag sees a value or a candidate, never both (a check);
- `fixed_decision_id` is allowed only on a `fixed` row; the check uses `IS NOT DISTINCT FROM`, because a plain
  `outcome = 'fixed'` is unknown on an open row and would pass;
- `reopens` links a reopen row to the flag it reopens: at most one per flag (a unique index), and a trigger refuses
  a reopen of an open or withdrawn flag or one that changes the user, company, value or origin;
- `reopened_by` holds the steward's email on a reopen row only (a check).

**Raising** (`flags.raise_flag`) runs in the route's one transaction: a per-user-and-value advisory transaction lock
(`lock_value`, namespace `FLAG_LOCK_NAMESPACE`), the duplicate check, the allowance charge (`app.allowance.take`),
the state read, the insert. The route commits the row and its allowance unit together; a refusal rolls both back.
Two simultaneous identical requests give one row, one unit and one Slack message, and the loser answers 409
having spent nothing (`tests/app/test_value_flag_api.py`, two real threads). The partial unique index still guards
the row.

**Withdrawing** closes the user's own open flag as `withdrawn` and never refunds the unit; flagging the value again
spends one.

## Contracts

**The user's routes** (`/value-flags`, no as-of: a flag is about the value now):

| Route | Answers |
|---|---|
| `POST /value-flags` | 201 and the new flag |
| `GET /value-flags` | the caller's own flags, open first (newest opened), then closed (newest closed), paged |
| `POST /value-flags/{flag_id}/withdraw` | the withdrawn flag |

Refusals on a raise, in order: 401 not signed in; 403 the steward; 422 a request that does not parse (another value
type, an over-long note); 404 a company unknown or not on any of the caller's own cards, one body for both, read in
the caller's workspace before any flag or allowance read, so it never says whether the company is on anyone else's
card; 409 an open flag by this user on this value; 429 the day's flag allowance spent. A withdraw refuses the
steward (403), an id that is not the caller's or does not exist with the same 404, and a closed flag (409). Each
refusal's sentence is fixed in `app/errors.py`; screens show it as sent. A flag's answer never names who closed it
or another user. Notes are plain text as stored; screens render them as text.

**The allowance:** the action `flag`, `ALPHADECK_ALLOWANCE_FLAG_PER_DAY` per user per market day
([AUTH](AUTH.md)). It is not a fetch; it bounds the Slack messages one user can cause.

**The Slack message** (`notify/flags.py`): one per raised flag, none on a withdrawal, close or reopen. It is built
from what the raise transaction read and sent by a FastAPI background task after the commit and after the answer,
so Slack never holds or decides a click. Destination: `ALPHADECK_STEWARD_SLACK_WEBHOOK_URL`, else
`SLACK_WEBHOOK_URL`, else one log line, with a short timeout (`FLAG_TIMEOUT_S`); a failure is logged without the URL
and never changes the answer or the row. It names the company and the value, what was current when flagged (a
share count's figure and who set it; a withheld count says so, with its figure; no figure for cash, nor for a value
awaiting the steward), the note if any, and
a link to the steward's company page (`/admin/facts/<security_id>` under `ALPHADECK_PUBLIC_ORIGIN`, else a path in
words). It says "a user": never an email, a user id, a workspace, a card count or a queue rank. Each interpolated
value is flattened with `notify.escape.one_line` and escaped at `notify.post_text`, so a note cannot ping a
channel, link or forge a line. The channel carries users' notes, so every reader of it must be a steward.

## The steward's side

Steward-only routes in `app/routers/admin_platform_values.py`, under the steward gate; each answers the company's
new state (`CompanyValuesOut`), and a plain user gets 403 with nothing written:

| Route | Does |
|---|---|
| `POST /admin/platform-values/flags/{flag_id}/close` | close as `fixed` (naming the decision that fixed it) or `kept` (with a note for the user) |
| `POST /admin/platform-values/flags/{flag_id}/reopen` | the inverse of a close: a new open row |
| `GET /admin/platform-values/{security_id}` | the company read, with its users' flags |

**Closing.** `fixed` needs a standing approve or correct of the same company and value type made for this flag:
recorded at or after the flag was opened, and not the decision of the value the flag saw (`seen_fact_id`: the value
the reporter saw cannot be its own fix). Any other decision is refused (`wrong_decision`); the honest close is then
`kept`. The Admin page offers "Close as fixed" only when such a decision exists for that flag, else "Close as kept"
alone (`fixingDecision` in `frontend/src/admin/factWords.ts`). `kept` needs a note that is not blank after trimming
and names no decision. Refusal sentences: `app.errors.VALUE_FLAG_SENTENCES`. Nothing
closes or reopens a flag by itself: an approve or correct never closes one.

**Close as fixed is ordered by the company write lock.** `flags.steward_close` takes the company write lock (the one
every steward decision takes), then in one transaction locks the flag row, checks the decision still stands, closes
the flag and commits. An undo of that decision therefore runs wholly before the close (refused, nothing written) or
wholly after it (the close stands). `tests/app/test_admin_platform_values_flags_api.py` proves it with two real
threads; without the lock, a close could commit a fix linked to a decision undone a moment earlier.

**A linked decision undone later.** The closed row is never rewritten, so a `fixed` flag keeps its
`fixed_decision_id`. The company read marks the decision undone (`fixed_decision_undone`) and the flag can be
reopened. The user still reads `fixed` until the steward reopens it.

**Reopen** (`flags.reopen`) appends a new open row linked by `reopens`, copying the user, company, value, origin,
note and what was current from the closed row, and stamps `reopened_by`. The closed row stays in the history, so a reopen
and a second close keep both closes. It sends no Slack message and spends none of the user's allowance. It refuses
an open flag, one already reopened, one the user withdrew, and a value the user has flagged again since.

**The company read's flags** (`PlatformUserFlagsOut`): every open flag, oldest first, and one page of closed ones,
newest closed first, so an old closed flag stays reachable. Each carries the user's email, what it saw, the
outcome, the linked decision and whether it can be reopened (`can_reopen`, `reopen_refusal`). The queue lists a
company with an open flag even when no candidate waits, with the count of open flags only
([PLATFORM_VALUES](PLATFORM_VALUES.md)).

## Audit findings

An audit finding is what the share-count audit raised, on the Admin's "Raise as findings" or by hand
(`python -m pipeline.verify_values audit --apply --as <steward>`,
[PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md#verifying-an-extractor-change)): one row per value,
`origin = 'audit'`, filed under the steward who raised it, its note opening `Audit: [key <hex>]` and listing what the
audit found. It is never a user's flag, and nothing user-side reads it.

- **The scheduled run.** The cron step `share_audit` ([CRON_SIDECAR](CRON_SIDECAR.md)) runs the audit each session
  night after the pass and its late steps (`python -m pipeline.share_audit`): cache only (its client cannot fetch: a
  cache miss is listed as could not be checked), report only (no flag, no value changed), refused while a pass holds the call-of-record lock. It stores what
  it found in `data/share_audit/latest.json` (`audit_artifact`, written atomically; a failed run keeps the last): when
  it ran, the code sha, the counts, and three lists (must see, needs a reader, could not be checked), each row with the
  company, the value and date shown, the reason, the evidence, and the fact id and note a finding needs. Platform data
  only: who set a value is a kind (`machine`, `steward`, `carried`), never an email.
- **On Admin** (`GET /admin/share-audit`, the Audit findings card; [ADMIN_FACTS](ADMIN_FACTS.md)): the line saying
  when it last ran (or plainly that it has not, past 4 days, `audit_artifact.STALE_AFTER`; or that an earlier version
  of the audit made it), "May show a wrong number (N)" and two quiet folds read only when opened
  (`GET /admin/share-audit/rows?list=`, paged). A must-see value with an open finding on the value shown has left the
  list. A value stays listed but is NOT owed when it changed since the audit, when a finding on that fact with the
  same key (`audit.note_key`) was closed kept since, when a user's flag is open on it (owed under User flags), or
  when its company is on no card or only in a Discovered pen (the queue's own rule). The queue's
  `section_counts.audit_must_see` counts the owed ones (`audit_must_see_listed` all listed), and `facts` counts each
  such company once. **Raise as findings** (`POST /admin/share-audit/raise`) raises one finding per raisable value
  (unchanged, not kept since, on a card) under the signed-in steward from the stored rows (`audit.raise_targets`; the
  audit never runs in a request). It skips a user's flag, an open finding and a changed value and counts each; it
  refuses (409) in the nightly window, during a pass, and on a run that is stale or made by other code than the
  server runs. A second click raises nothing. `--apply --must-see-only` is its hand twin.

- **Raising** (`flags.raise_audit_finding`) takes a lock on the company and value with no user
  (`flags.lock_audit_value`, so two stewards raise one after the other; `audit.raise_targets` reads what blocks a
  finding again under it), then the duplicate check and state read of a user's raise; it spends no allowance and
  sends no Slack message. The audit skips a share count with an open flag from a user (on
  any value: a user's report is never buried or duplicated) or an open finding on the value shown today, and the
  CLI prints each skipped company and why before its summary. A finding on a value since replaced does not block a
  new one, the running steward's own included: the raise's duplicate check is per fact (0241), so the new finding
  opens beside the old one, which stays open.
- **A finding on a value since replaced** (superseded; `flags.audit_findings_by_company`). A share-count finding
  is superseded when the fact it saw (`seen_fact_id`) is not the fact the as-of read (`state.read_states`) picks
  today and some fact is shown: a newer filing or a steward's correction replaced it. With no value shown now
  (dismissed, nothing found), or when the finding saw no fact, it stays current and owed. An undo that sets the
  newer version aside brings the old fact back as the one shown, and the finding is current again (and one raised
  on the newer fact superseded). A finding stops being owed, with no steward action, the moment a newer value
  replaces the one it was about; it stays listed in the fold, and the new value carries no finding until the next
  audit run raises one.
  It is read-side only: no outcome, the row stays open, and nothing closes or deletes it. The steward closes it with
  the same buttons as any finding, each row by its id; `fixed` still needs a decision made for it, so a value the
  machine replaced is closed `kept` with a note.
- **The user's reads** (`GET /value-flags`, `my_flag`, a withdraw) name `origin = 'user'`, so a finding never shows
  as anyone's own flag.
- **The steward's side.** The queue counts findings apart (`open_findings`, section `audit_findings`); a company
  with only a finding counts in the owed number. A superseded finding is not counted there and is never owed: the
  queue lists it under section `superseded_findings` and each row's `superseded_findings` (the value it was about
  and the value shown now); in the whole queue its wait counts only when nothing else of the company waits. Two
  reads still count every open finding, including those on a replaced value: Fact Coverage's `open_findings`, and
  the vendor check's queue reason (`pipeline/vendor_share_check.py`). The company page marks such a finding "on a
  value since replaced" (`superseded`), in quiet words. Shared facts shows an Audit findings card after User flags (URL prefix `af`), with the
  superseded ones in a quiet fold at its foot, "On a value since replaced (N)", collapsed by default and never a
  badge (URL `afs.open=1`; WB#2, WB#3); the company page has its own block per value, in its own words: "Raised by
  the share-count audit, run by <steward>", "Note for the record", "Steward's note" ([ADMIN_FACTS](ADMIN_FACTS.md)). The company read
  carries `findings` beside `flags`, each paged on its own (`findings_offset`, `findings_limit`). The weekly
  decisions count closed findings on their own row ([ADMIN](ADMIN.md)).
- **Close and reopen** use the flag routes. A finding's close, `kept` or `fixed`, needs the steward's note of at
  least `DECISION_NOTE_MIN` (20) characters: the filing, its deciding sentence, the second source
  (`finding_blank_note`). It is the close's `outcome_note`; the finding's own keyed note, which `audit.kept_match`
  reads, is unchanged. The next audit shows a kept note and raises that value again only when the value or a finding
  changes. A reopen keeps the origin and
  refuses when a finding of the same steward on the same fact is open (`newer_finding_open`); one on another fact
  of the value does not stand in the way, so closing a superseded finding keeps its inverse. A closed finding stays
  in the block's History, gray (WB#2).
- **Must see.** The audit's report marks which loud values may show a wrong number (MUST SEE) and which are quiet;
  the hand apply raises one finding per loud value (`--must-see-only`: the MUST SEE ones, as the button does). The key is unchanged, except that a row carrying `vendor-gap`
  has a key that includes the two compared numbers (the count as compared and Massive.com's), so its keep holds
  until either changes ([PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md#verifying-an-extractor-change)).
- **A stale-company decision** closes, as `kept`, an open finding on the same count whose only check is
  `stale-18m`, keeping its key ([STALE_COMPANIES](STALE_COMPANIES.md)).

**Deploying 0228.** The migration stamps an existing row `audit` only when its note starts with `Audit:` and its
raiser is a steward; a row where only one holds RAISEs, and a RAISE at boot keeps the backend down. Before the
deploy, run the read-only pre-check in the migration's header on prod and see 0 rows; decide any row it lists first.

## Privacy

A plain user's answers (`GET /value-flags`, `GET /platform-values/...`'s `my_flag`) carry only the caller's own
flags, with the outcome and the steward's note, never `closed_by`, `reopened_by`, another user's flag or any count.
Only the steward's routes read `user_email`, `closed_by` and `reopened_by`; the user-side reads select a column list
without them and name the caller's id in their SQL. `tests/app/test_value_flag_guard.py` fails when a product file
other than the repository and the user's read queries `value_flag`. Proven with real sign-ins (two plain users in
two workspaces and the steward) in `tests/app/test_admin_platform_values_flags_api.py`.

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| `POST /value-flags`, `POST /value-flags/{flag_id}/withdraw` | plain user | `require_user` (`_USER`); the routes refuse the steward (`VALUE_FLAG_STEWARD`) |
| `GET /value-flags` | anyone signed in (their own flags) | `require_user` |
| The Flag control on the Shared values block | plain user | the steward sees a link to the company page instead |
| Close, reopen, the company read's flags and findings | steward | `require_super_admin` (`_STEWARD`) |
| `pipeline.verify_values audit --apply --as <steward>` (raises findings) | operator, after a backup | the CLI refuses in the nightly window and during a pass |
| Raise as findings (`POST /admin/share-audit/raise`), under the signed-in steward | steward | `require_super_admin`; refused in the nightly window and during a pass |
| The scheduled audit (`pipeline.share_audit`; report only) | the cron sidecar, prod only | the sidecar runs on prod alone |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `ALPHADECK_ALLOWANCE_FLAG_PER_DAY` | `domain/settings.py` | yes, backend |
| `ALPHADECK_STEWARD_SLACK_WEBHOOK_URL` | `domain/settings.py` | yes, backend |
| `SLACK_WEBHOOK_URL` (the fallback) | `domain/settings.py` | yes |
| `ALPHADECK_PUBLIC_ORIGIN` (the message's link) | `domain/settings.py` | see [AUTH](AUTH.md) |
| `SHARE_AUDIT` (0 = the scheduled audit off), `SHARE_AUDIT_TIMEOUT_S` | `backend/scripts/daily_cron.sh` | yes, cron (`ALPHADECK_SHARE_AUDIT`, `ALPHADECK_SHARE_AUDIT_TIMEOUT_S`) |

## Known limits

- Flags cover the share count and cash/burn only; the table's `value_type` also admits `catalyst`, which no route
  accepts.
- A `fixed` flag whose decision is undone later still reads `fixed` to its user until the steward reopens it.
- The company page does not mark a superseded finding as such; it shows what the finding saw and the value shown,
  and the queue's fold says it is superseded.

## Related

[PLATFORM_VALUES](PLATFORM_VALUES.md), [AUTH](AUTH.md) (allowances), [ADMIN](ADMIN.md) (the steward's pages),
[TENANT_SCOPES](TENANT_SCOPES.md).
