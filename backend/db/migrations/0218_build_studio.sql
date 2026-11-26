-- Alpha Deck — Clean-Slate Thesis Build Studio & 10-Year Living Discovery (Slice 1).
--
-- Adds eight tables across the two tenant scopes:
--   Shared DATA scope (DATA_TENANT_ID only):
--     - security_business_profile : 10-K Item 1 / 20-F Item 4 / S-1 Business + Segment Footnote
--     - security_business_chunk   : overlapping chunks with tsvector FTS + float16 BYTEA embeddings
--     - fact_security_lifecycle   : append-only SEC/feed lifecycle events (no_update trigger)
--   Private WORKSPACE scope (per-user workspace):
--     - thesis_term               : card-wide (scope_segment IS NULL) and per-link discovery terms
--     - thesis_candidate          : durable Inbox / Voting / Silent / Excluded / Retired / Unresolved pool
--     - thesis_playbook           : lightweight many-to-many Umbrella Playbook grouping (display-only)
--     - thesis_playbook_card      : ordered sibling cards inside a Playbook
--     - draft_job                 : durable Postgres job state for discovery / blueprint / probe runs
--
-- Ends with an idempotent, lossless backfill of existing thesis.term_set, basket_member, and
-- thesis_exclusion rows into thesis_term and thesis_candidate. Additive + idempotent.

-- =================================================================================================
-- 1. Shared DATA scope tables
-- =================================================================================================

CREATE TABLE IF NOT EXISTS security_business_profile (
    id                uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         uuid        NOT NULL REFERENCES tenant (id),
    security_id       uuid        NOT NULL REFERENCES security_master (id) ON DELETE CASCADE,
    cik               text        NOT NULL,
    form              text        NOT NULL,
    filing_accession  text        NOT NULL,
    filing_date       date        NOT NULL,
    accepted_at       timestamptz,
    source_url        text        NOT NULL,
    item1_text        text        NOT NULL DEFAULT '',
    segment_text      text,
    item1_tsv         tsvector    GENERATED ALWAYS AS (to_tsvector('english', coalesce(item1_text, ''))) STORED,
    extracted_at      timestamptz NOT NULL DEFAULT now(),
    extract_status    text        NOT NULL DEFAULT 'ok',
    UNIQUE (tenant_id, security_id, filing_accession)
);

CREATE INDEX IF NOT EXISTS ix_security_business_profile_item1_tsv
    ON security_business_profile USING GIN (item1_tsv);
CREATE INDEX IF NOT EXISTS ix_security_business_profile_security_date
    ON security_business_profile (tenant_id, security_id, filing_date DESC);

CREATE TABLE IF NOT EXISTS security_business_chunk (
    id               uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid        NOT NULL REFERENCES tenant (id),
    profile_id       uuid        NOT NULL REFERENCES security_business_profile (id) ON DELETE CASCADE,
    security_id      uuid        NOT NULL REFERENCES security_master (id) ON DELETE CASCADE,
    section          text        NOT NULL CHECK (section IN ('item1', 'segment')),
    chunk_idx        int         NOT NULL,
    chunk_text       text        NOT NULL,
    chunk_tsv        tsvector    GENERATED ALWAYS AS (to_tsvector('english', chunk_text)) STORED,
    embedding        bytea,
    embedding_model  text,
    embedding_dim    int,
    created_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (profile_id, section, chunk_idx)
);

CREATE INDEX IF NOT EXISTS ix_security_business_chunk_tsv
    ON security_business_chunk USING GIN (chunk_tsv);
CREATE INDEX IF NOT EXISTS ix_security_business_chunk_security
    ON security_business_chunk (tenant_id, security_id);
CREATE INDEX IF NOT EXISTS ix_security_business_chunk_profile
    ON security_business_chunk (profile_id);

CREATE TABLE IF NOT EXISTS fact_security_lifecycle (
    id           uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid        NOT NULL REFERENCES tenant (id),
    security_id  uuid        NOT NULL REFERENCES security_master (id) ON DELETE CASCADE,
    cik          text        NOT NULL,
    event_kind   text        NOT NULL CHECK (event_kind IN (
                     'bankruptcy_8k', 'delisting_form25', 'deregistration_form15',
                     'merger_close_8k', 'feed_stopped'
                 )),
    form         text        NOT NULL,
    accession    text        NOT NULL,
    source_ref   text        NOT NULL,
    detail       text,
    valid_from   date        NOT NULL,
    accepted_at  timestamptz,
    recorded_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, security_id, event_kind, accession)
);

CREATE INDEX IF NOT EXISTS ix_fact_security_lifecycle_security
    ON fact_security_lifecycle (tenant_id, security_id, valid_from DESC, recorded_at DESC);

DROP TRIGGER IF EXISTS no_update ON fact_security_lifecycle;
CREATE TRIGGER no_update BEFORE UPDATE ON fact_security_lifecycle
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

-- =================================================================================================
-- 2. Private WORKSPACE scope tables
-- =================================================================================================

CREATE TABLE IF NOT EXISTS thesis_term (
    id                         uuid             PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id                  uuid             NOT NULL REFERENCES tenant (id),
    thesis_id                  uuid             NOT NULL REFERENCES thesis (id) ON DELETE CASCADE,
    term                       text             NOT NULL,
    tier                       text             NOT NULL CHECK (tier IN ('signal', 'broad')),
    scope_segment              text,
    authored_by                text             NOT NULL DEFAULT 'operator_set',
    source                     text             NOT NULL DEFAULT 'operator',
    last_probe_hits            int,
    last_probe_op_ratio        double precision,
    last_probe_sample_tickers  text[]           NOT NULL DEFAULT '{}',
    last_probe_at              timestamptz,
    created_at                 timestamptz      NOT NULL DEFAULT now(),
    updated_at                 timestamptz      NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_thesis_term_scope
    ON thesis_term (thesis_id, lower(term), coalesce(scope_segment, ''));
CREATE INDEX IF NOT EXISTS ix_thesis_term_thesis
    ON thesis_term (tenant_id, thesis_id);

CREATE TABLE IF NOT EXISTS thesis_candidate (
    id                     uuid             PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id              uuid             NOT NULL REFERENCES tenant (id),
    thesis_id              uuid             NOT NULL REFERENCES thesis (id) ON DELETE CASCADE,
    security_id            uuid             REFERENCES security_master (id),
    ticker                 text,
    company_name           text             NOT NULL DEFAULT '',
    state                  text             NOT NULL CHECK (state IN (
                               'inbox', 'voting', 'silent', 'excluded', 'retired', 'unresolved'
                           )),
    triage_tier            smallint         NOT NULL DEFAULT 2 CHECK (triage_tier IN (1, 2, 3)),
    proposed_segments      text[]           NOT NULL DEFAULT '{}',
    discovery_sources      text[]           NOT NULL DEFAULT '{}',
    matched_terms          text[]           NOT NULL DEFAULT '{}',
    filing_hit_count       int              NOT NULL DEFAULT 0,
    operating_hits         int              NOT NULL DEFAULT 0,
    non_operating_hits     int              NOT NULL DEFAULT 0,
    latest_filing_date     date,
    latest_form            text,
    evidence_json          jsonb            NOT NULL DEFAULT '{}'::jsonb,
    fit_summary            text             NOT NULL DEFAULT '',
    off_thesis             boolean          NOT NULL DEFAULT false,
    off_thesis_reason      text             NOT NULL DEFAULT '',
    est_purity_pct         double precision,
    est_purity_segment     text,
    est_purity_source_ref  text,
    est_purity_basis       text,
    decision_reason        text,
    retired_source_ref     text,
    lifecycle_alert_json   jsonb,
    seen_by_user           boolean          NOT NULL DEFAULT false,
    first_seen_at          timestamptz      NOT NULL DEFAULT now(),
    updated_at             timestamptz      NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_thesis_candidate_security
    ON thesis_candidate (thesis_id, security_id)
    WHERE security_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_thesis_candidate_state
    ON thesis_candidate (thesis_id, state, triage_tier);
CREATE INDEX IF NOT EXISTS ix_thesis_candidate_tenant
    ON thesis_candidate (tenant_id, thesis_id);

CREATE TABLE IF NOT EXISTS thesis_playbook (
    id           uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid        NOT NULL REFERENCES tenant (id),
    name         text        NOT NULL,
    narrative    text        NOT NULL DEFAULT '',
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    archived_at  timestamptz
);

CREATE INDEX IF NOT EXISTS ix_thesis_playbook_tenant
    ON thesis_playbook (tenant_id, archived_at);

CREATE TABLE IF NOT EXISTS thesis_playbook_card (
    playbook_id  uuid        NOT NULL REFERENCES thesis_playbook (id) ON DELETE CASCADE,
    thesis_id    uuid        NOT NULL REFERENCES thesis (id) ON DELETE CASCADE,
    tenant_id    uuid        NOT NULL REFERENCES tenant (id),
    position     int         NOT NULL DEFAULT 0,
    role_note    text,
    added_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (playbook_id, thesis_id)
);

CREATE INDEX IF NOT EXISTS ix_thesis_playbook_card_thesis
    ON thesis_playbook_card (tenant_id, thesis_id);

CREATE TABLE IF NOT EXISTS draft_job (
    job_id         text        PRIMARY KEY,
    tenant_id      uuid        NOT NULL REFERENCES tenant (id),
    thesis_id      uuid        NOT NULL REFERENCES thesis (id) ON DELETE CASCADE,
    job_kind       text        NOT NULL DEFAULT 'discovery' CHECK (job_kind IN ('discovery', 'blueprint', 'probe')),
    status         text        NOT NULL CHECK (status IN ('running', 'done', 'failed')),
    stage          text        NOT NULL DEFAULT 'queued',
    progress_json  jsonb       NOT NULL DEFAULT '{}'::jsonb,
    result_json    jsonb,
    error          text,
    error_ref      text,
    error_detail   text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    finished_at    timestamptz
);

CREATE INDEX IF NOT EXISTS ix_draft_job_thesis_status
    ON draft_job (tenant_id, thesis_id, status, created_at DESC);

-- =================================================================================================
-- 3. Idempotent lossless backfill of existing cards
-- =================================================================================================

-- 3a. Backfill thesis.term_set JSONB array entries into thesis_term (card-wide: scope_segment = NULL).
INSERT INTO thesis_term (tenant_id, thesis_id, term, tier, scope_segment, authored_by, source)
SELECT
    t.tenant_id,
    t.id,
    trim(elem->>'term') AS term,
    CASE WHEN lower(coalesce(elem->>'tier', '')) = 'broad' THEN 'broad' ELSE 'signal' END AS tier,
    NULL::text AS scope_segment,
    coalesce(nullif(trim(elem->>'authored_by'), ''), 'system_drafted') AS authored_by,
    coalesce(nullif(trim(elem->>'source'), ''), 'legacy_term_set') AS source
FROM thesis t
CROSS JOIN LATERAL jsonb_array_elements(
    CASE WHEN jsonb_typeof(t.term_set) = 'array' THEN t.term_set ELSE '[]'::jsonb END
) AS elem
WHERE nullif(trim(elem->>'term'), '') IS NOT NULL
ON CONFLICT DO NOTHING;

-- 3b. Backfill existing basket_member rows (grouped by thesis_id, security_id) into thesis_candidate.
INSERT INTO thesis_candidate (
    tenant_id,
    thesis_id,
    security_id,
    ticker,
    company_name,
    state,
    triage_tier,
    proposed_segments,
    discovery_sources,
    matched_terms,
    fit_summary,
    seen_by_user
)
SELECT
    bm.tenant_id,
    bm.thesis_id,
    bm.security_id,
    (array_agg(bm.ticker ORDER BY bm.ordinal))[1] AS ticker,
    coalesce(sm.name, '') AS company_name,
    CASE
        WHEN bool_and(coalesce(bm.segment, '') IN ('Context', 'ETFs', 'Bench')) THEN 'silent'
        ELSE 'voting'
    END AS state,
    1 AS triage_tier,
    coalesce(
        (
            SELECT array_agg(seg ORDER BY first_ord)
            FROM (
                SELECT bm2.segment AS seg, min(bm2.ordinal) AS first_ord
                FROM basket_member bm2
                WHERE bm2.thesis_id = bm.thesis_id
                  AND bm2.security_id = bm.security_id
                  AND bm2.segment IS NOT NULL
                GROUP BY bm2.segment
            ) segs
        ),
        '{}'::text[]
    ) AS proposed_segments,
    CASE
        WHEN EXISTS (
            SELECT 1
            FROM basket_member bm2
            WHERE bm2.thesis_id = bm.thesis_id
              AND bm2.security_id = bm.security_id
              AND cardinality(coalesce(bm2.surfaced_terms, '{}'::text[])) > 0
        ) THEN ARRAY['efts']::text[]
        ELSE ARRAY['manual']::text[]
    END AS discovery_sources,
    coalesce(
        (
            SELECT array_agg(DISTINCT term ORDER BY term)
            FROM basket_member bm2,
                 LATERAL unnest(coalesce(bm2.surfaced_terms, '{}'::text[])) AS term
            WHERE bm2.thesis_id = bm.thesis_id
              AND bm2.security_id = bm.security_id
              AND nullif(trim(term), '') IS NOT NULL
        ),
        '{}'::text[]
    ) AS matched_terms,
    coalesce(
        (
            array_agg(nullif(trim(bm.thesis_fit), '') ORDER BY bm.ordinal)
            FILTER (WHERE nullif(trim(bm.thesis_fit), '') IS NOT NULL)
        )[1],
        ''
    ) AS fit_summary,
    true AS seen_by_user
FROM basket_member bm
LEFT JOIN security_master sm ON sm.id = bm.security_id
WHERE bm.security_id IS NOT NULL
GROUP BY bm.tenant_id, bm.thesis_id, bm.security_id, sm.name
ON CONFLICT DO NOTHING;

-- 3c. Backfill existing thesis_exclusion rows into thesis_candidate (state = 'excluded').
INSERT INTO thesis_candidate (
    tenant_id,
    thesis_id,
    security_id,
    ticker,
    company_name,
    state,
    triage_tier,
    decision_reason,
    seen_by_user,
    first_seen_at,
    updated_at
)
SELECT
    te.tenant_id,
    te.thesis_id,
    te.security_id,
    coalesce(te.ticker, sm.ticker) AS ticker,
    coalesce(sm.name, '') AS company_name,
    'excluded' AS state,
    2 AS triage_tier,
    te.reason AS decision_reason,
    true AS seen_by_user,
    te.recorded_at AS first_seen_at,
    te.recorded_at AS updated_at
FROM thesis_exclusion te
LEFT JOIN security_master sm ON sm.id = te.security_id
ON CONFLICT DO NOTHING;
