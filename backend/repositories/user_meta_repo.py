"""The ``user_meta`` table (migration 0079, docs/AUTH.md §Settings page): per-USER preferences, 1:1 with ``app_user``.

One typed column per setting, NULL = unset, a missing row = every setting unset. Settings state, not a fact: no
``tenant_id`` (keyed on the user), no bitemporal columns, plain upserts. The caller owns the transaction (commits).

The Slack webhook URL is a credential: no reader here returns it to a route; ``get`` hands the API only whether it
is set (``SlackWebhookOut``), and the one reader that returns URLs is the nightly's ``webhooks_by_workspace``.

The last Slack delivery (migration 0239): ``record_slack_delivery`` updates the newest attempt in place
(operational state, not a fact: no history is kept); ``set_slack_webhook`` clears it when the URL changes, so the
record never describes a webhook other than the one saved.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

import psycopg

# What ``user_meta.slack_last_kind`` / ``slack_last_detail`` may hold (the migration's CHECKs say the same).
SLACK_KINDS = frozenset({"armed_call", "digest", "test"})
_DETAIL_RE = re.compile(r"^(http_[0-9]{3}|timeout|connection_failed|error)$")


@dataclass(frozen=True)
class UserMeta:
    """One user's settings row."""

    slack_webhook_url: str | None
    updated_at: datetime
    # the newest delivery attempt to this webhook and the last one Slack accepted (all None = nothing sent yet)
    slack_last_attempt_at: datetime | None = None
    slack_last_kind: str | None = None
    slack_last_delivered: bool | None = None
    slack_last_detail: str | None = None
    slack_last_success_at: datetime | None = None


@dataclass(frozen=True)
class WorkspaceDestinations:
    """Where one workspace's pushes go (docs/FEED_LOOP.md step 3): every ENABLED user's webhook, deduplicated and
    sorted, and whether the workspace holds an enabled super admin (the env fallback, ``notify.notifier_for_workspace``).
    """

    urls: tuple[str, ...]
    has_super_admin: bool
    # url -> the enabled users who saved it (sorted): whose last-delivery record a post to that url updates
    users_by_url: dict[str, tuple[UUID, ...]] = field(default_factory=dict)


def get(conn: psycopg.Connection, user_id: UUID) -> UserMeta | None:
    """The user's settings row, or None when they have never saved one."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT slack_webhook_url, updated_at, slack_last_attempt_at, slack_last_kind, "
            "slack_last_delivered, slack_last_detail, slack_last_success_at "
            "FROM user_meta WHERE user_id = %s",
            (user_id,),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return UserMeta(
        slack_webhook_url=row["slack_webhook_url"],
        updated_at=row["updated_at"],
        slack_last_attempt_at=row["slack_last_attempt_at"],
        slack_last_kind=row["slack_last_kind"],
        slack_last_delivered=row["slack_last_delivered"],
        slack_last_detail=row["slack_last_detail"],
        slack_last_success_at=row["slack_last_success_at"],
    )


def set_slack_webhook(conn: psycopg.Connection, user_id: UUID, url: str | None) -> None:
    """Set (or, with ``None``, clear) the user's Slack webhook: an upsert that stamps ``updated_at``. Clearing
    keeps the row. A DIFFERENT url (or none) also clears the last-delivery record: it described the old webhook.
    Saving the same url again keeps it. The caller validates the URL and commits."""
    changed = "user_meta.slack_webhook_url IS DISTINCT FROM EXCLUDED.slack_webhook_url"
    keep_or_clear = ", ".join(
        f"{c} = CASE WHEN {changed} THEN NULL ELSE user_meta.{c} END"
        for c in (
            "slack_last_attempt_at",
            "slack_last_kind",
            "slack_last_delivered",
            "slack_last_detail",
            "slack_last_success_at",
        )
    )
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO user_meta (user_id, slack_webhook_url) VALUES (%s, %s) "
            "ON CONFLICT (user_id) DO UPDATE SET "
            + keep_or_clear
            + ", slack_webhook_url = EXCLUDED.slack_webhook_url, updated_at = now()",
            (user_id, url),
        )


def record_slack_delivery(
    conn: psycopg.Connection,
    user_ids: Sequence[UUID],
    url: str,
    *,
    kind: str,
    delivered: bool,
    detail: str,
) -> int:
    """Record one delivery attempt to ``url`` as the newest for each of ``user_ids`` whose saved webhook is STILL
    ``url`` (a user who replaced or removed it mid-flight is left alone: the attempt was not to their webhook).
    An in-place UPDATE of the newest attempt (operational state, migration 0239); ``updated_at`` (when the
    webhook was saved) is untouched. ``detail`` is a machine-safe class only (``http_<status>``, ``timeout``,
    ``connection_failed``, ``error``): anything else raises ``ValueError`` before any write. Returns the rows
    updated. The caller commits, in its own short transaction AFTER the POST returned."""
    if kind not in SLACK_KINDS:
        raise ValueError(f"not a Slack delivery kind: {kind!r}")
    if not _DETAIL_RE.fullmatch(detail):  # fullmatch: ``$`` alone also accepts a trailing newline
        raise ValueError("a Slack delivery detail is a status class only")
    if not user_ids:
        return 0
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE user_meta SET slack_last_attempt_at = now(), slack_last_kind = %s, "
            "slack_last_delivered = %s, slack_last_detail = %s, "
            "slack_last_success_at = CASE WHEN %s THEN now() ELSE slack_last_success_at END "
            "WHERE user_id = ANY(%s) AND slack_webhook_url = %s",
            (kind, delivered, detail, delivered, list(user_ids), url),
        )
        return cur.rowcount


@dataclass(frozen=True)
class FailedDelivery:
    """One enabled user whose newest Slack delivery to the webhook they saved failed (the steward's read). Never
    the URL: only who, which post and the stored status class."""

    user_id: UUID
    email: str
    kind: str | None
    detail: str | None
    attempt_at: datetime | None
    success_at: datetime | None


def failed_deliveries(conn: psycopg.Connection) -> list[FailedDelivery]:
    """Every ENABLED user with a webhook saved whose newest delivery attempt failed (``slack_last_delivered`` false),
    newest attempt first, in ONE query: the Admin Issues tab's read. Returns no URL."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT u.id, u.email, m.slack_last_kind, m.slack_last_detail, m.slack_last_attempt_at, "
            "m.slack_last_success_at "
            "FROM user_meta m JOIN app_user u ON u.id = m.user_id "
            "WHERE m.slack_webhook_url IS NOT NULL AND m.slack_last_delivered IS FALSE "
            "AND u.disabled_at IS NULL "
            "ORDER BY m.slack_last_attempt_at DESC NULLS LAST, u.id"
        )
        rows = cur.fetchall()
    return [
        FailedDelivery(
            user_id=r["id"],
            email=r["email"],
            kind=r["slack_last_kind"],
            detail=r["slack_last_detail"],
            attempt_at=r["slack_last_attempt_at"],
            success_at=r["slack_last_success_at"],
        )
        for r in rows
    ]


def webhooks_by_workspace(conn: psycopg.Connection) -> dict[UUID, WorkspaceDestinations]:
    """Every ``kind='workspace'`` tenant -> its destinations, in ONE query (the nightly's pass-start read).

    A disabled user adds no URL and no super-admin flag; a user with no ``user_meta`` row adds nothing; a workspace
    with no users still appears (empty URLs, no super admin)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT t.id, "
            "array_remove(array_agg(DISTINCT m.slack_webhook_url) "
            "FILTER (WHERE u.disabled_at IS NULL), NULL) AS urls, "
            "coalesce(bool_or(u.role = 'super_admin' AND u.disabled_at IS NULL), false) "
            "AS has_super_admin, "
            "array_remove(array_agg(m.slack_webhook_url || ' ' || u.id::text) "
            "FILTER (WHERE u.disabled_at IS NULL), NULL) AS pairs "
            "FROM tenant t "
            "LEFT JOIN app_user u ON u.workspace_id = t.id "
            "LEFT JOIN user_meta m ON m.user_id = u.id "
            "WHERE t.kind = 'workspace' "
            "GROUP BY t.id"
        )
        rows = cur.fetchall()
    out: dict[UUID, WorkspaceDestinations] = {}
    for r in rows:
        users: dict[str, list[UUID]] = {}
        for pair in r["pairs"] or ():
            # the user id holds no space, so the LAST space splits the pair whatever the URL holds
            url, _, uid = pair.rpartition(" ")
            users.setdefault(url, []).append(UUID(uid))
        out[r["id"]] = WorkspaceDestinations(
            urls=tuple(sorted(r["urls"] or ())),
            has_super_admin=bool(r["has_super_admin"]),
            users_by_url={u: tuple(sorted(ids)) for u, ids in users.items()},
        )
    return out
