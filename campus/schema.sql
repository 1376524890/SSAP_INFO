CREATE TABLE IF NOT EXISTS campus_access (
    account_id bigint PRIMARY KEY REFERENCES accounts(id),
    department text NOT NULL,
    position text NOT NULL DEFAULT '',
    insights boolean NOT NULL DEFAULT false
);
INSERT INTO campus_access(account_id, department, position, insights)
SELECT id, '信息学院', CASE WHEN login = 'teacher01' THEN '辅导员' ELSE '' END, login = 'teacher01'
FROM accounts WHERE login IN ('student01', 'teacher01') ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS campus_sources (
    key text PRIMARY KEY,
    name text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('学校政策','部门新闻','官方数据','人工补充','校园墙','匿名反馈','匿名问卷')),
    owner text NOT NULL,
    homepage text NOT NULL,
    department text NOT NULL,
    cadence text NOT NULL,
    active boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS campus_documents (
    key text PRIMARY KEY,
    source text NOT NULL REFERENCES campus_sources(key)
);
CREATE TABLE IF NOT EXISTS campus_versions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document text NOT NULL REFERENCES campus_documents(key),
    version text NOT NULL,
    title text NOT NULL,
    category text NOT NULL CHECK (category IN ('政策','办事指引','活动','就业实习','工作资料','官方入口','学工数据','通用知识','新闻','学生信息','校园热点')),
    keywords text[] NOT NULL,
    publisher text NOT NULL,
    audience text NOT NULL,
    department text NOT NULL,
    audience_roles text[] NOT NULL,
    position text NOT NULL,
    original_url text NOT NULL,
    official_url text,
    body text NOT NULL,
    effective_on date NOT NULL,
    expires_on date,
    activity_at timestamptz,
    activity_end_at timestamptz,
    location text,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','published','superseded','withdrawn')),
    UNIQUE (document, version),
    CHECK (expires_on IS NULL OR expires_on >= effective_on),
    CHECK (activity_end_at IS NULL OR activity_end_at >= activity_at),
    CHECK (category <> '活动' OR (activity_at IS NOT NULL AND location IS NOT NULL))
);
-- Older databases may still have the category constraint from before the career dataset.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'campus_versions'::regclass
          AND conname = 'campus_versions_category_check'
          AND strpos(pg_get_constraintdef(oid), '通用知识') > 0
    ) THEN
        ALTER TABLE campus_versions DROP CONSTRAINT IF EXISTS campus_versions_category_check;
        ALTER TABLE campus_versions ADD CONSTRAINT campus_versions_category_check
            CHECK (category IN ('政策','办事指引','活动','就业实习','工作资料','官方入口','学工数据','通用知识','新闻','学生信息','校园热点'));
    END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS campus_one_published_version ON campus_versions(document)
WHERE state = 'published';

-- Retrieval-enrichment text written by the information Agent and approved by a human
-- reviewer. Empty on legacy rows; it participates in Hybrid Search, the body stays the
-- source of truth. Add idempotently so an existing database migrates on next start.
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS admin_tags text[] NOT NULL DEFAULT '{}';
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS search_summary text NOT NULL DEFAULT '';
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS aliases text[] NOT NULL DEFAULT '{}';
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS entities jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS extraction_confidence text NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS campus_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    action text NOT NULL,
    target text NOT NULL,
    operator text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS campus_events (
    department text NOT NULL,
    source text NOT NULL,
    external_id uuid NOT NULL,
    topic text NOT NULL,
    event_day date NOT NULL,
    unanswered boolean NOT NULL,
    PRIMARY KEY(department, source, external_id)
);
CREATE INDEX IF NOT EXISTS campus_events_window ON campus_events(department, event_day);

CREATE TABLE IF NOT EXISTS campus_attachments (
    version_id bigint PRIMARY KEY REFERENCES campus_versions(id) ON DELETE CASCADE,
    filename text NOT NULL,
    content bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 20971520)
);

CREATE TABLE IF NOT EXISTS campus_dify_index (
    dataset_id uuid NOT NULL,
    version_id bigint NOT NULL REFERENCES campus_versions(id),
    marker uuid NOT NULL DEFAULT gen_random_uuid() UNIQUE,
    document_id uuid,
    ready boolean NOT NULL DEFAULT false,
    requested_by text,
    next_attempt timestamptz NOT NULL DEFAULT now(),
    last_error text,
    PRIMARY KEY (dataset_id, version_id),
    UNIQUE (dataset_id, document_id),
    CHECK (NOT ready OR document_id IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS campus_dify_index_due ON campus_dify_index(dataset_id, next_attempt);

CREATE TABLE IF NOT EXISTS conversations (
    id uuid PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES accounts(id),
    role text NOT NULL CHECK(role IN ('student','teacher')),
    updated_at timestamptz NOT NULL DEFAULT now(),
    dify_conversation_id text
);
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS dify_conversation_id text;
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS title text;
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS title_requested_at timestamptz;
CREATE UNIQUE INDEX IF NOT EXISTS conversations_dify ON conversations(dify_conversation_id) WHERE dify_conversation_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS conversations_owner ON conversations(account_id,role,updated_at DESC);
CREATE TABLE IF NOT EXISTS conversation_turns (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    question text NOT NULL,
    answer jsonb NOT NULL,
    version_ids bigint[] NOT NULL,
    insights_department text NOT NULL DEFAULT ''
);
ALTER TABLE conversation_turns ADD COLUMN IF NOT EXISTS access_scope jsonb;
ALTER TABLE conversation_turns ADD COLUMN IF NOT EXISTS context_ids bigint[] NOT NULL DEFAULT '{}';
CREATE INDEX IF NOT EXISTS conversation_turns_thread ON conversation_turns(conversation_id,id);
CREATE TABLE IF NOT EXISTS dify_end_users (
    account_id bigint NOT NULL REFERENCES accounts(id),
    app text NOT NULL CHECK(length(app) BETWEEN 1 AND 135),
    alias uuid NOT NULL UNIQUE,
    PRIMARY KEY(account_id,app)
);
CREATE TABLE IF NOT EXISTS insight_reports (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    department text NOT NULL,
    period text NOT NULL,
    period_kind text NOT NULL CHECK (period_kind IN ('weekly','monthly')),
    report_md text NOT NULL,
    to_verify text[] NOT NULL DEFAULT '{}',
    suggestions text[] NOT NULL DEFAULT '{}',
    metrics_used text[] NOT NULL DEFAULT '{}',
    numbers_verified boolean NOT NULL DEFAULT true,
    unverified_numbers text[] NOT NULL DEFAULT '{}',
    run_id text NOT NULL DEFAULT '',
    reviewed_by bigint NOT NULL REFERENCES accounts(id),
    reviewed_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS insight_reports_dept ON insight_reports(department, reviewed_at DESC);
CREATE TABLE IF NOT EXISTS ingest_reviews (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id text NOT NULL,
    dify_run_id text NOT NULL DEFAULT '',
    decision text NOT NULL CHECK (decision IN ('approved','needs_edit','rejected','validation_failed')),
    reviewer_note text NOT NULL DEFAULT '',
    problems text[] NOT NULL DEFAULT '{}',
    quality_flags text[] NOT NULL DEFAULT '{}',
    source_verification text NOT NULL DEFAULT '',
    extraction_notes text NOT NULL DEFAULT '',
    category text NOT NULL DEFAULT '',
    title text NOT NULL DEFAULT '',
    summary text NOT NULL DEFAULT '',
    keywords text[] NOT NULL DEFAULT '{}',
    department text NOT NULL DEFAULT '',
    audience text NOT NULL DEFAULT '',
    effective_on text NOT NULL DEFAULT '',
    expires_on text NOT NULL DEFAULT '',
    is_synthetic boolean NOT NULL DEFAULT false,
    is_duplicate boolean NOT NULL DEFAULT false,
    has_version_change boolean NOT NULL DEFAULT false,
    reviewed_by bigint NOT NULL REFERENCES accounts(id),
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ingest_reviews_source ON ingest_reviews(source_id, recorded_at DESC);

-- Unattended scheduled-insights reports wait here until a teacher of the department
-- reviews and saves them through /api/staff/insights/reports. Only a draft: never
-- shown on the dashboard until a teacher signs off.
CREATE TABLE IF NOT EXISTS insight_drafts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    department text NOT NULL,
    period text NOT NULL,
    period_kind text NOT NULL CHECK (period_kind IN ('weekly','monthly')),
    report_md text NOT NULL,
    to_verify text[] NOT NULL DEFAULT '{}',
    suggestions text[] NOT NULL DEFAULT '{}',
    metrics_used text[] NOT NULL DEFAULT '{}',
    numbers_verified boolean NOT NULL DEFAULT true,
    unverified_numbers text[] NOT NULL DEFAULT '{}',
    run_id text NOT NULL DEFAULT '',
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','saved','dismissed')),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS insight_drafts_dept ON insight_drafts(department, created_at DESC);

-- One row per real Workflow Tool invocation (see campus/audit.py). Records which tool
-- ran for which turn, what it returned and whether the platform authorized it; it never
-- stores credentials or student question text.
CREATE TABLE IF NOT EXISTS dify_tool_invocations (
    invocation_id text PRIMARY KEY,
    request_context_hash text NOT NULL,
    account_id bigint NOT NULL,
    app text NOT NULL,
    parent_workflow_run_id text NOT NULL DEFAULT '',
    tool_workflow_run_id text NOT NULL DEFAULT '',
    tool_name text NOT NULL DEFAULT '',
    app_id text NOT NULL DEFAULT '',
    workflow_id text NOT NULL DEFAULT '',
    status text NOT NULL CHECK (status IN ('started','succeeded','failed')),
    invoked_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    result_count integer NOT NULL DEFAULT 0,
    result_version_ids bigint[] NOT NULL DEFAULT '{}',
    elapsed_ms integer,
    error_code text NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS dify_tool_invocations_context
    ON dify_tool_invocations(request_context_hash, invoked_at);
CREATE INDEX IF NOT EXISTS dify_tool_invocations_run
    ON dify_tool_invocations(parent_workflow_run_id);

CREATE TABLE IF NOT EXISTS material_review_grants (
    account_id bigint NOT NULL REFERENCES accounts(id),
    department text NOT NULL DEFAULT '',
    position text NOT NULL DEFAULT '',
    PRIMARY KEY (account_id, department, position),
    CHECK (department <> '' OR position = '')
);

CREATE TABLE IF NOT EXISTS material_review_tickets (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id text NOT NULL REFERENCES campus_sources(key),
    document text NOT NULL,
    version text NOT NULL,
    material jsonb NOT NULL,
    payload_hash text NOT NULL,
    run_id text NOT NULL,
    summary text NOT NULL,
    quality_flags text[] NOT NULL,
    version_note text NOT NULL,
    is_synthetic boolean NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','needs_edit','rejected')),
    revision integer NOT NULL DEFAULT 1,
    submitted_at timestamptz NOT NULL DEFAULT now(),
    reviewed_at timestamptz,
    reviewed_by bigint REFERENCES accounts(id),
    reviewer_note text,
    version_id bigint UNIQUE REFERENCES campus_versions(id),
    index_requested boolean NOT NULL DEFAULT false,
    UNIQUE (document, version),
    CHECK ((status = 'approved') = (version_id IS NOT NULL)),
    CHECK (NOT index_requested OR version_id IS NOT NULL)
);
ALTER TABLE material_review_tickets ADD COLUMN IF NOT EXISTS version_evidence jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE material_review_tickets ADD COLUMN IF NOT EXISTS reviewer_relation jsonb;
ALTER TABLE material_review_tickets ADD COLUMN IF NOT EXISTS runtime_metrics jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE material_review_tickets ADD COLUMN IF NOT EXISTS publication_mode text NOT NULL DEFAULT 'immediate';
-- Whether the page is what the source publishes for its readers (core), describes itself
-- (related) or does not belong (off_topic); '' when the Agent was not asked or could not tell.
ALTER TABLE material_review_tickets ADD COLUMN IF NOT EXISTS relevance text NOT NULL DEFAULT '';
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'material_review_tickets'::regclass
                   AND conname = 'material_review_tickets_relevance_check') THEN
        ALTER TABLE material_review_tickets ADD CONSTRAINT material_review_tickets_relevance_check
            CHECK (relevance IN ('', 'core', 'related', 'off_topic'));
    END IF;
END $$;
ALTER TABLE material_review_tickets ADD COLUMN IF NOT EXISTS extraction_ok boolean NOT NULL DEFAULT true;
-- Set when the platform approved the ticket itself on the information Agent's judgement that the
-- page is worth filing, and nobody reviewed it. A knowledge checkpoint undoes such approvals.
ALTER TABLE material_review_tickets ADD COLUMN IF NOT EXISTS auto_approved boolean NOT NULL DEFAULT false;
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS superseded_on date;
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS superseded_by bigint REFERENCES campus_versions(id);
ALTER TABLE campus_dify_index ADD COLUMN IF NOT EXISTS validity_tagged boolean NOT NULL DEFAULT false;

-- Restore the replacement dates that can be established from existing publish events.
WITH timeline AS (
    SELECT v.id, a.id AS audit_id,
           lead(v.id) OVER by_document AS next_version,
           lead((a.recorded_at AT TIME ZONE 'Asia/Shanghai')::date) OVER by_document AS replaced_on
    FROM campus_versions v JOIN campus_audit a ON a.target=v.document || ':' || v.version
    WHERE a.action='publish'
      AND v.document IN (SELECT document FROM campus_versions WHERE state='superseded' AND superseded_on IS NULL)
    WINDOW by_document AS (PARTITION BY v.document ORDER BY a.recorded_at, a.id)
), last_replacement AS (
    SELECT DISTINCT ON (id) id, next_version, replaced_on
    FROM timeline WHERE next_version<>id ORDER BY id, audit_id DESC
)
UPDATE campus_versions v SET superseded_on=t.replaced_on, superseded_by=t.next_version
FROM last_replacement t
WHERE v.id=t.id AND v.state='superseded' AND v.superseded_on IS NULL;
CREATE INDEX IF NOT EXISTS material_review_queue ON material_review_tickets(submitted_at DESC, id DESC);

-- An original a teacher uploaded from 工作资料库. The platform serves it back as the material's
-- 原文, so the text a student opens is the text the teacher reviewed, and the deployed information
-- Agent can read it over the same origin as the registered source.
CREATE TABLE IF NOT EXISTS material_originals (
    key text PRIMARY KEY,
    source_id text NOT NULL REFERENCES campus_sources(key),
    uploaded_by bigint NOT NULL REFERENCES accounts(id),
    filename text NOT NULL,
    content bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 20971520),
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE material_originals ADD COLUMN IF NOT EXISTS submitted_url text;
-- The whole text of the original as the platform read it. The information workflow reads only the
-- start of a long text (campus_intake.WORKFLOW_INPUT); its two callbacks take the whole text from here.
ALTER TABLE material_originals ADD COLUMN IF NOT EXISTS body_text text;

-- A recorded state of the libraries to return to. One is written before the platform approves
-- tickets by itself in bulk, and whenever a directory collection is registered. versions lists
-- every version the libraries held with its state, counts the same per source and category.
-- Restoring it undoes the automatic approvals it did not contain and leaves every other change
-- alone (campus_checkpoints.restore).
CREATE TABLE IF NOT EXISTS knowledge_checkpoints (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL,
    note text NOT NULL DEFAULT '',
    created_by bigint REFERENCES accounts(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    versions jsonb NOT NULL,
    counts jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS campus_wall_batches (
    department text NOT NULL,
    batch_id uuid NOT NULL,
    period_start date NOT NULL,
    period_end date NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    status text NOT NULL CHECK (status IN ('complete','partial','failed')),
    digest text NOT NULL,
    counts jsonb NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (department,batch_id),
    UNIQUE (department,period_start,revision),
    CHECK (period_end BETWEEN period_start AND period_start + 6)
);

CREATE TABLE IF NOT EXISTS campus_data_versions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    department text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('roster','activities','registrations','attendance','scholarships')),
    period date,
    filename text NOT NULL,
    fingerprint text NOT NULL,
    source jsonb NOT NULL,
    entries jsonb NOT NULL,
    uploaded_by bigint NOT NULL REFERENCES accounts(id),
    revoked boolean NOT NULL DEFAULT false,
    uploaded_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE campus_data_versions ALTER COLUMN period DROP NOT NULL;
ALTER TABLE campus_data_versions ADD COLUMN IF NOT EXISTS catalog_id bigint REFERENCES campus_versions(id);
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'campus_data_versions'::regclass AND conname = 'campus_data_versions_kind_check'
          AND strpos(pg_get_constraintdef(oid), 'scholarships') = 0
    ) THEN
        ALTER TABLE campus_data_versions DROP CONSTRAINT campus_data_versions_kind_check;
        ALTER TABLE campus_data_versions ADD CONSTRAINT campus_data_versions_kind_check
            CHECK (kind IN ('roster','activities','registrations','attendance','scholarships'));
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS campus_data_version_lookup ON campus_data_versions(department,kind,period,id DESC);

CREATE UNIQUE INDEX IF NOT EXISTS campus_data_catalog_link ON campus_data_versions(catalog_id)
WHERE catalog_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS campus_table_schema_runs (
    id uuid PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES accounts(id),
    department text NOT NULL,
    fingerprint text NOT NULL,
    sheet text NOT NULL,
    proposal jsonb NOT NULL,
    run_ref text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS campus_analysis_results (
    id uuid PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES accounts(id),
    department text NOT NULL,
    version_ids bigint[] NOT NULL,
    result jsonb NOT NULL,
    report text NOT NULL DEFAULT '',
    report_revision integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS campus_wall_observations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scope text NOT NULL,
    board text NOT NULL CHECK (board IN ('today','week')),
    run_id uuid NOT NULL,
    observed_at timestamptz NOT NULL,
    sample_limit integer NOT NULL CHECK (sample_limit BETWEEN 1 AND 2000),
    status text NOT NULL CHECK (status IN ('complete','partial','failed')),
    digest text NOT NULL,
    entries jsonb NOT NULL,
    info jsonb,
    result jsonb,
    attempts integer NOT NULL DEFAULT 0,
    next_attempt timestamptz NOT NULL DEFAULT now(),
    failed boolean NOT NULL DEFAULT false,
    catalog_id bigint REFERENCES campus_versions(id),
    published_at timestamptz,
    UNIQUE (scope,board,run_id)
);
ALTER TABLE campus_wall_observations ADD COLUMN IF NOT EXISTS analysis_error jsonb;
ALTER TABLE campus_wall_observations ADD COLUMN IF NOT EXISTS raw_entries jsonb;
ALTER TABLE campus_wall_observations ADD COLUMN IF NOT EXISTS semantic_state jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE campus_wall_observations ADD COLUMN IF NOT EXISTS index_wait_until timestamptz;
ALTER TABLE campus_wall_observations ADD COLUMN IF NOT EXISTS index_timed_out_at timestamptz;
ALTER TABLE campus_wall_observations ADD COLUMN IF NOT EXISTS index_admitted_at timestamptz;
CREATE TABLE IF NOT EXISTS campus_wall_post_tags (
    scope text NOT NULL,
    cache_key text NOT NULL,
    tag jsonb NOT NULL,
    expires_at timestamptz NOT NULL,
    PRIMARY KEY (scope, cache_key)
);
CREATE INDEX IF NOT EXISTS campus_wall_post_tags_expiry ON campus_wall_post_tags(expires_at);
CREATE INDEX IF NOT EXISTS campus_wall_semantic_due ON campus_wall_observations(next_attempt,id)
    WHERE raw_entries IS NOT NULL AND status='complete' AND result IS NULL AND NOT failed;
CREATE INDEX IF NOT EXISTS campus_wall_index_deadline ON campus_wall_observations(index_wait_until)
    WHERE raw_entries IS NOT NULL AND status='complete' AND result IS NULL AND NOT failed
      AND index_admitted_at IS NULL AND index_timed_out_at IS NULL;
CREATE INDEX IF NOT EXISTS campus_wall_observations_recent ON campus_wall_observations(scope,board,observed_at DESC,id DESC);
CREATE INDEX IF NOT EXISTS campus_wall_observations_due ON campus_wall_observations(next_attempt)
    WHERE status='complete' AND result IS NULL AND NOT failed;
-- The questions the 热点选题 Agent wrote for the chat pages from one published snapshot (2026-12-22):
-- one row per question, per audience; the next snapshot of the board replaces the whole set.
-- The platform keeps only what cites a real rank of a real topic and carries no digits or identity hints.
CREATE TABLE IF NOT EXISTS campus_question_suggestions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    board text NOT NULL CHECK (board IN ('today','week')),
    observation_id bigint NOT NULL REFERENCES campus_wall_observations(id) ON DELETE CASCADE,
    audience text NOT NULL CHECK (audience IN ('student','teacher')),
    topic text NOT NULL,
    rank integer NOT NULL,
    question text NOT NULL,
    run_id text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS campus_question_suggestions_current
    ON campus_question_suggestions(audience, board, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS campus_wall_catalog_id ON campus_wall_observations(catalog_id)
    WHERE catalog_id IS NOT NULL;

-- A stored file may be 100 MiB (2026-12-17, the owner's request; it was 20 MiB).
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='campus_attachments'::regclass
        AND conname='campus_attachments_content_check' AND strpos(pg_get_constraintdef(oid),'104857600')=0) THEN
        ALTER TABLE campus_attachments DROP CONSTRAINT campus_attachments_content_check;
        ALTER TABLE campus_attachments ADD CONSTRAINT campus_attachments_content_check
            CHECK (octet_length(content) BETWEEN 1 AND 104857600);
    END IF;
END $$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='material_originals'::regclass
        AND conname='material_originals_content_check' AND strpos(pg_get_constraintdef(oid),'104857600')=0) THEN
        ALTER TABLE material_originals DROP CONSTRAINT material_originals_content_check;
        ALTER TABLE material_originals ADD CONSTRAINT material_originals_content_check
            CHECK (octet_length(content) BETWEEN 1 AND 104857600);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS chat_attachments (
    id uuid PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    department text NOT NULL,
    access_scope jsonb NOT NULL,
    filename text NOT NULL,
    fingerprint text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('document','ocr')),
    body text NOT NULL,
    original bytea CHECK (original IS NULL OR octet_length(original) BETWEEN 1 AND 20971520),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '24 hours',
    revoked boolean NOT NULL DEFAULT false
);
ALTER TABLE chat_attachments ADD COLUMN IF NOT EXISTS archive_requested boolean NOT NULL DEFAULT false;
ALTER TABLE chat_attachments ADD COLUMN IF NOT EXISTS data_version_id bigint REFERENCES campus_data_versions(id);
CREATE INDEX IF NOT EXISTS chat_attachments_conversation ON chat_attachments(conversation_id, expires_at);
CREATE INDEX IF NOT EXISTS chat_attachments_expiry ON chat_attachments(expires_at);
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='chat_attachments'::regclass
        AND conname='chat_attachments_original_check' AND strpos(pg_get_constraintdef(oid),'104857600')=0) THEN
        ALTER TABLE chat_attachments DROP CONSTRAINT chat_attachments_original_check;
        ALTER TABLE chat_attachments ADD CONSTRAINT chat_attachments_original_check
            CHECK (original IS NULL OR octet_length(original) BETWEEN 1 AND 104857600);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS chat_archive_receipts (
    account_id bigint NOT NULL REFERENCES accounts(id),
    department text NOT NULL,
    fingerprint text NOT NULL,
    document text NOT NULL,
    ticket_id bigint REFERENCES material_review_tickets(id),
    PRIMARY KEY (account_id, department, fingerprint)
);

ALTER TABLE conversation_turns ADD COLUMN IF NOT EXISTS attachment_ids uuid[] NOT NULL DEFAULT '{}';

ALTER TABLE campus_analysis_results ADD COLUMN IF NOT EXISTS tool_context_hash text;
CREATE INDEX IF NOT EXISTS campus_analysis_tool_context ON campus_analysis_results(tool_context_hash)
    WHERE tool_context_hash IS NOT NULL;

-- A snapshot owns many teacher-only detail volumes, independent of the summary index.
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS wall_observation_id bigint REFERENCES campus_wall_observations(id);
CREATE INDEX IF NOT EXISTS campus_wall_detail_owner ON campus_versions(wall_observation_id)
    WHERE wall_observation_id IS NOT NULL;
ALTER TABLE campus_wall_observations ADD COLUMN IF NOT EXISTS details_created_at timestamptz;

-- Source links identify pre-migration catalogs without guessing from their titles.
UPDATE campus_versions v SET category='校园热点'
WHERE v.category='工作资料' AND (v.wall_observation_id IS NOT NULL
    OR EXISTS (SELECT 1 FROM campus_wall_observations w WHERE w.catalog_id=v.id));
UPDATE campus_versions v SET category=CASE WHEN t.kind='roster' THEN '学生信息' ELSE '学工数据' END
FROM campus_data_versions t WHERE t.catalog_id=v.id AND v.category='工作资料';

CREATE TABLE IF NOT EXISTS web_collections (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES accounts(id),
    source_id text NOT NULL REFERENCES campus_sources(key),
    root text NOT NULL,
    origin text NOT NULL,
    depth integer NOT NULL CHECK(depth >= 0),
    page_limit integer NOT NULL CHECK(page_limit >= 0),
    daily boolean NOT NULL,
    state text NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','running','paused','done','partial','failed')),
    started timestamptz NOT NULL DEFAULT now(),
    next_run timestamptz NOT NULL DEFAULT now(),
    limited boolean NOT NULL DEFAULT false,
    message text NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS web_pages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job bigint NOT NULL REFERENCES web_collections(id),
    url text NOT NULL,
    depth integer NOT NULL,
    stage text NOT NULL DEFAULT 'queued',
    title text NOT NULL DEFAULT '',
    issued date,
    checked timestamptz,
    ticket bigint REFERENCES material_review_tickets(id),
    UNIQUE(job,url)
);
ALTER TABLE web_collections
    DROP CONSTRAINT IF EXISTS web_collections_depth_check,
    DROP CONSTRAINT IF EXISTS web_collections_page_limit_check;
ALTER TABLE web_collections
    ADD CONSTRAINT web_collections_depth_check CHECK(depth >= 0),
    ADD CONSTRAINT web_collections_page_limit_check CHECK(page_limit >= 0),
    ADD COLUMN IF NOT EXISTS single_page boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS manual_review boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS login_retries integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS login_attempt_at timestamptz,
    ADD COLUMN IF NOT EXISTS login_error text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS login_at timestamptz;
-- The campus account a staff member keeps for the school unified authentication of their own
-- collection tasks. The password is stored encrypted with a key derived from SSAP_DB_SIGNING_KEY
-- and is never returned by the API.
CREATE TABLE IF NOT EXISTS campus_logins (
    account_id bigint PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    campus_account text NOT NULL DEFAULT '',
    password bytea,
    enabled boolean NOT NULL DEFAULT true,
    status text NOT NULL DEFAULT 'offline',
    last_error text NOT NULL DEFAULT '',
    last_login_at timestamptz,
    last_checked_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON campus_logins FROM PUBLIC;
-- Every school unified-authentication login attempt, automatic or manual. The platform allows at
-- most three attempts per school account in 15 minutes and never two different school accounts at once.
CREATE TABLE IF NOT EXISTS campus_login_attempts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id bigint REFERENCES accounts(id) ON DELETE SET NULL,
    campus_account text NOT NULL DEFAULT '',
    action text NOT NULL DEFAULT '',
    outcome text NOT NULL DEFAULT '',
    attempted_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS campus_login_attempts_recent
    ON campus_login_attempts(campus_account, attempted_at DESC);
REVOKE ALL ON campus_login_attempts FROM PUBLIC;
-- Each directory submission owns its traversal and schedule. Only the single-page
-- attachment queue is shared across submissions of the same page.
ALTER TABLE web_collections DROP CONSTRAINT IF EXISTS web_collections_account_id_source_id_root_key;
CREATE UNIQUE INDEX IF NOT EXISTS web_single_page_owner
    ON web_collections(account_id,source_id,root) WHERE single_page;
ALTER TABLE web_pages ADD COLUMN IF NOT EXISTS attachment_name text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS parent_url text NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS web_analysis_queue (
    page bigint PRIMARY KEY REFERENCES web_pages(id) ON DELETE CASCADE,
    job bigint NOT NULL REFERENCES web_collections(id) ON DELETE CASCADE,
    final_url text NOT NULL, body text NOT NULL, content bytea, filename text NOT NULL
);
CREATE INDEX IF NOT EXISTS web_analysis_job ON web_analysis_queue(job,page);
CREATE INDEX IF NOT EXISTS web_pages_pending ON web_pages(job,depth,id) WHERE checked IS NULL;
CREATE INDEX IF NOT EXISTS web_pages_queue ON web_pages(job,stage,depth,id);
CREATE TABLE IF NOT EXISTS web_revisions (
    document text PRIMARY KEY,
    digest text NOT NULL,
    ticket bigint NOT NULL REFERENCES material_review_tickets(id),
    checked timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE web_revisions ADD COLUMN IF NOT EXISTS content_hash text;
CREATE INDEX IF NOT EXISTS web_revision_content ON web_revisions(content_hash);
CREATE TABLE IF NOT EXISTS analysis_runs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES accounts(id),
    department text NOT NULL,
    metric text NOT NULL,
    started timestamptz NOT NULL DEFAULT now(),
    state text NOT NULL DEFAULT 'running',
    result_id uuid
);
CREATE INDEX IF NOT EXISTS analysis_owner ON analysis_runs(account_id,started DESC);
CREATE TABLE IF NOT EXISTS web_collection_history (
    job bigint NOT NULL REFERENCES web_collections(id),
    started timestamptz NOT NULL,
    state text NOT NULL,
    pages jsonb NOT NULL,
    PRIMARY KEY(job,started)
);


CREATE TABLE IF NOT EXISTS admin_ai (
    provider text PRIMARY KEY, model text NOT NULL, secret bytea NOT NULL,
    input_rate numeric NOT NULL CHECK (input_rate>=0), output_rate numeric NOT NULL CHECK(output_rate>=0),
    checked_at timestamptz, connected boolean
);
-- api_url is set only for the 自定义 provider (its OpenAI-compatible root); presets keep NULL.
-- Peak rates are optional and only meaningful together with a peak window (Beijing wall-clock HH:MM).
ALTER TABLE admin_ai ADD COLUMN IF NOT EXISTS api_url text;
ALTER TABLE admin_ai ADD COLUMN IF NOT EXISTS peak_input_rate numeric CHECK (peak_input_rate>=0);
ALTER TABLE admin_ai ADD COLUMN IF NOT EXISTS peak_output_rate numeric CHECK (peak_output_rate>=0);
ALTER TABLE admin_ai ADD COLUMN IF NOT EXISTS peak_start text;
ALTER TABLE admin_ai ADD COLUMN IF NOT EXISTS peak_end text;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='admin_ai_peak_window_check') THEN
        ALTER TABLE admin_ai ADD CONSTRAINT admin_ai_peak_window_check CHECK (NOT (
            (peak_start IS NULL) <> (peak_end IS NULL)
            OR (peak_start IS NOT NULL AND peak_start !~ '^([01][0-9]|2[0-3]):[0-5][0-9]$')
            OR (peak_end IS NOT NULL AND peak_end !~ '^([01][0-9]|2[0-3]):[0-5][0-9]$')
            OR (peak_start IS NOT NULL AND (peak_input_rate IS NULL OR peak_output_rate IS NULL))
        ));
    END IF;
END $$;
CREATE TABLE IF NOT EXISTS ai_usage (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, recorded_at timestamptz NOT NULL DEFAULT now(),
    provider text NOT NULL, model text NOT NULL, prompt bigint, completion bigint, cost numeric, currency text
);
-- Who spent it (2026-12-18): a chat turn is recorded under the signed-in account; a model test an
-- administrator runs has the kind but no account. Rows written before this have neither.
ALTER TABLE ai_usage ADD COLUMN IF NOT EXISTS account_id bigint;
ALTER TABLE ai_usage ADD COLUMN IF NOT EXISTS login text;
ALTER TABLE ai_usage ADD COLUMN IF NOT EXISTS role text;
ALTER TABLE ai_usage ADD COLUMN IF NOT EXISTS kind text;
ALTER TABLE ai_usage ADD COLUMN IF NOT EXISTS app text;
CREATE INDEX IF NOT EXISTS ai_usage_account ON ai_usage(account_id, recorded_at);
CREATE OR REPLACE FUNCTION ssap_next_daily(at_time time) RETURNS timestamptz
LANGUAGE sql STABLE AS $$
    SELECT (local_now::date + at_time + CASE WHEN local_now::time >= at_time
        THEN interval '1 day' ELSE interval '0 day' END) AT TIME ZONE 'Asia/Shanghai'
    FROM (SELECT now() AT TIME ZONE 'Asia/Shanghai' AS local_now) x
$$;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid='web_collections'::regclass
                   AND attname='daily_time' AND NOT attisdropped) THEN
        ALTER TABLE web_collections ADD COLUMN daily_time time NOT NULL DEFAULT '08:00';
        UPDATE web_collections SET next_run=ssap_next_daily(daily_time)
        WHERE daily AND state IN ('done','partial','failed') AND next_run>now();
    END IF;
END $$;

-- One review per file. Raw cells never enter material, batch prompts or the search index.
CREATE TABLE IF NOT EXISTS campus_workbooks (
    ticket_id bigint PRIMARY KEY REFERENCES material_review_tickets(id) ON DELETE CASCADE,
    department text NOT NULL CHECK (department <> ''),
    uploaded_by bigint NOT NULL REFERENCES accounts(id),
    filename text NOT NULL,
    fingerprint text NOT NULL,
    original bytea NOT NULL,
    skipped text[] NOT NULL,
    run_refs text[] NOT NULL
);
CREATE INDEX IF NOT EXISTS workbook_digest ON campus_workbooks(department,fingerprint);
CREATE TABLE IF NOT EXISTS campus_workbook_sheets (
    ticket_id bigint NOT NULL REFERENCES campus_workbooks(ticket_id) ON DELETE CASCADE,
    ordinal integer NOT NULL,
    descriptor jsonb NOT NULL,
    contents jsonb NOT NULL,
    data_version_id bigint REFERENCES campus_data_versions(id),
    PRIMARY KEY(ticket_id,ordinal)
);
CREATE OR REPLACE VIEW campus_current_sheets AS
SELECT w.department,t.document,t.version,s.* FROM campus_workbooks w
JOIN material_review_tickets t ON t.id=w.ticket_id
JOIN campus_workbook_sheets s ON s.ticket_id=t.id
JOIN campus_versions v ON v.id=t.version_id
JOIN campus_sources src ON src.key=t.source_id
WHERE t.status='approved' AND v.state='published' AND src.active
AND v.effective_on<=CURRENT_DATE AND (v.expires_on IS NULL OR v.expires_on>=CURRENT_DATE);

ALTER TABLE web_revisions ADD COLUMN IF NOT EXISTS normalized_hash text;
CREATE INDEX IF NOT EXISTS web_revision_normalized ON web_revisions(normalized_hash);
CREATE INDEX IF NOT EXISTS web_pages_ticket_issued ON web_pages(ticket,issued) WHERE ticket IS NOT NULL;

ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS event_cutoff timestamptz;
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS freshness_due date;
CREATE INDEX IF NOT EXISTS campus_event_due ON campus_versions(event_cutoff)
    WHERE state IN ('published','pending') AND event_cutoff IS NOT NULL;
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS deadline_reviewed boolean NOT NULL DEFAULT false;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='campus_versions'::regclass
               AND conname='campus_versions_state_check' AND strpos(pg_get_constraintdef(oid),'archived')=0) THEN
        ALTER TABLE campus_versions DROP CONSTRAINT campus_versions_state_check;
        ALTER TABLE campus_versions ADD CONSTRAINT campus_versions_state_check
            CHECK (state IN ('pending','published','archived','superseded','withdrawn'));
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS campus_freshness_due ON campus_versions(freshness_due)
    WHERE state IN ('published','archived','pending');

-- Compact historical directory. Only archived rows contribute index entries.
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS archive_terms text[];
CREATE INDEX IF NOT EXISTS campus_archive_terms ON campus_versions USING gin(archive_terms)
    WHERE state='archived';
CREATE OR REPLACE VIEW campus_archive AS
    SELECT id, archive_terms FROM campus_versions WHERE state='archived';
CREATE INDEX IF NOT EXISTS campus_current_by_category ON campus_versions(category,effective_on,id)
    WHERE state='published';

-- When a version was archived, so the archive library can drop it after a year. Rows archived before
-- this column existed take the day of their 'expire' audit record, else today.
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS archived_on date;
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS validity_reviewed_on date;
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS validity_basis text;
ALTER TABLE campus_versions ADD COLUMN IF NOT EXISTS validity_confidence text;
UPDATE campus_versions v SET archived_on=COALESCE((
    SELECT min((a.recorded_at AT TIME ZONE 'Asia/Shanghai')::date) FROM campus_audit a
    WHERE a.action IN ('expire','archive') AND a.target=v.id::text AND a.operator='freshness'
), current_date)
WHERE v.state='archived' AND v.archived_on IS NULL;
CREATE INDEX IF NOT EXISTS campus_archive_library ON campus_versions(archived_on)
    WHERE state='archived';

CREATE TABLE IF NOT EXISTS knowledge_schedule (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    frequency text NOT NULL CHECK(frequency IN ('off','daily','weekly')),
    weekday smallint NOT NULL CHECK(weekday BETWEEN 1 AND 7),
    at_time time NOT NULL,
    next_run timestamptz
);
INSERT INTO knowledge_schedule(frequency,weekday,at_time,next_run)
VALUES ('daily',1,'03:00',ssap_next_daily('03:00')) ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS knowledge_runs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    operation text NOT NULL CHECK(operation IN ('archive','cleanup','both')),
    trigger_kind text NOT NULL CHECK(trigger_kind IN ('manual','scheduled')),
    state text NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','running','done','failed')),
    started timestamptz NOT NULL DEFAULT now(),
    finished timestamptz,
    total integer NOT NULL DEFAULT 0,
    completed integer NOT NULL DEFAULT 0,
    archived integer NOT NULL DEFAULT 0,
    removed integer NOT NULL DEFAULT 0,
    requeued integer NOT NULL DEFAULT 0,
    run_id text NOT NULL DEFAULT '',
    message text NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_knowledge_run ON knowledge_runs ((true))
    WHERE state IN ('queued','running');

-- Canonical profile projection, including accounts created before profile import.
CREATE OR REPLACE VIEW campus_profiles AS
SELECT a.id AS person_id,a.login,a.role,a.name,a.active,c.department,
       a.info->>'grade' AS grade,a.info->>'major' AS major,
       a.info->>'class_name' AS class_name,a.info->>'committee' AS committee,a.info->>'is_committee' AS is_committee
FROM accounts a JOIN campus_access c ON c.account_id=a.id
WHERE a.role IN ('teacher','student');
CREATE INDEX IF NOT EXISTS campus_student_name ON accounts(name) WHERE role='student';
CREATE INDEX IF NOT EXISTS campus_student_class ON accounts((info->>'class_name')) WHERE role='student';
-- Administrative student roster details are stored separately from sign-in,
-- self-service contact information and the teacher's field-scoped query view.
CREATE TABLE IF NOT EXISTS campus_roster_profiles (
    person_id bigint PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    details jsonb NOT NULL CHECK (jsonb_typeof(details)='object')
);
CREATE TABLE IF NOT EXISTS campus_profile_grants (
    teacher_id bigint REFERENCES accounts ON DELETE CASCADE,
    department text NOT NULL, class_name text NOT NULL, field text NOT NULL
        CHECK(field IN ('credits','courses','grades','awards','discipline')),
    PRIMARY KEY(teacher_id,department,class_name,field)
);
CREATE TABLE IF NOT EXISTS campus_profile_batches (
    id uuid PRIMARY KEY, source text NOT NULL, operator_login text NOT NULL,
    imported_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS campus_profile_changes (
    batch uuid REFERENCES campus_profile_batches, person_id bigint REFERENCES accounts,
    fields text[] NOT NULL, PRIMARY KEY(batch,person_id)
);
CREATE TABLE IF NOT EXISTS campus_student_records (
    person_id bigint NOT NULL REFERENCES accounts, term text NOT NULL,
    field text NOT NULL CHECK(field IN ('credits','courses','grades','awards','discipline')),
    item text NOT NULL, value text NOT NULL, batch uuid NOT NULL REFERENCES campus_profile_batches,
    PRIMARY KEY(person_id,field,term,item)
) PARTITION BY LIST(field);
CREATE TABLE IF NOT EXISTS campus_student_credits PARTITION OF campus_student_records FOR VALUES IN ('credits');
CREATE TABLE IF NOT EXISTS campus_student_courses PARTITION OF campus_student_records FOR VALUES IN ('courses');
CREATE TABLE IF NOT EXISTS campus_student_grades PARTITION OF campus_student_records FOR VALUES IN ('grades');
CREATE TABLE IF NOT EXISTS campus_student_awards PARTITION OF campus_student_records FOR VALUES IN ('awards');
CREATE TABLE IF NOT EXISTS campus_student_discipline PARTITION OF campus_student_records FOR VALUES IN ('discipline');

-- Maintenance can check references without receiving any imported rows.
CREATE OR REPLACE VIEW ssap_catalog_links WITH (security_barrier=true) AS
 SELECT id,catalog_id,revoked FROM campus_data_versions;

-- Student record intake (2026-12-17). A workbook or a document that states facts about named
-- students becomes a change list (campus_record_imports / campus_record_rows) with the original row
-- as evidence; an administrator confirms it, and only then is anything written to a student's
-- record. Every write is logged with its old value (campus_record_changes). Contact details keep
-- their source and date (campus_contacts), so an older sheet never replaces a newer one.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='campus_student_records'::regclass
               AND conname='campus_student_records_field_check' AND strpos(pg_get_constraintdef(oid),'hardship')=0) THEN
        ALTER TABLE campus_student_records DROP CONSTRAINT campus_student_records_field_check;
        ALTER TABLE campus_student_records ADD CONSTRAINT campus_student_records_field_check
            CHECK (field = ANY (ARRAY['credits','courses','grades','awards','discipline','competitions','research',
                                        'student_work','practice','hardship','funding','disbursement']));
    END IF;
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='campus_profile_grants'::regclass
               AND conname='campus_profile_grants_field_check' AND strpos(pg_get_constraintdef(oid),'hardship')=0) THEN
        ALTER TABLE campus_profile_grants DROP CONSTRAINT campus_profile_grants_field_check;
        ALTER TABLE campus_profile_grants ADD CONSTRAINT campus_profile_grants_field_check
            CHECK (field = ANY (ARRAY['credits','courses','grades','awards','discipline','competitions','research',
                                        'student_work','practice','hardship','funding','disbursement']));
    END IF;
    -- 「名单查询」 is a permission of its own: one grant row with the pseudo-field 'list' and no
    -- class. It grants no record (ssap_students requires a class), only the right to list names.
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='campus_profile_grants'::regclass
               AND conname='campus_profile_grants_field_check' AND strpos(pg_get_constraintdef(oid),'''list''')=0) THEN
        ALTER TABLE campus_profile_grants DROP CONSTRAINT campus_profile_grants_field_check;
        ALTER TABLE campus_profile_grants ADD CONSTRAINT campus_profile_grants_field_check
            CHECK (field = ANY (ARRAY['credits','courses','grades','awards','discipline','competitions','research',
                                        'student_work','practice','hardship','funding','disbursement','contact','list']));
    END IF;
    -- 活动安排 (2026-12-18) is granted like a record kind: a teacher may be given a class's exam rooms and
    -- retake arrangements without any growth record.
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='campus_profile_grants'::regclass
               AND conname='campus_profile_grants_field_check' AND strpos(pg_get_constraintdef(oid),'activities')=0) THEN
        ALTER TABLE campus_profile_grants DROP CONSTRAINT campus_profile_grants_field_check;
        ALTER TABLE campus_profile_grants ADD CONSTRAINT campus_profile_grants_field_check
            CHECK (field = ANY (ARRAY['credits','courses','grades','awards','discipline','competitions','research',
                                        'student_work','practice','hardship','funding','disbursement','contact','activities','list']));
    END IF;
END $$;
CREATE TABLE IF NOT EXISTS campus_student_competitions PARTITION OF campus_student_records FOR VALUES IN ('competitions');
CREATE TABLE IF NOT EXISTS campus_student_research PARTITION OF campus_student_records FOR VALUES IN ('research');
CREATE TABLE IF NOT EXISTS campus_student_work PARTITION OF campus_student_records FOR VALUES IN ('student_work');
CREATE TABLE IF NOT EXISTS campus_student_practice PARTITION OF campus_student_records FOR VALUES IN ('practice');
CREATE TABLE IF NOT EXISTS campus_student_hardship PARTITION OF campus_student_records FOR VALUES IN ('hardship');
CREATE TABLE IF NOT EXISTS campus_student_funding PARTITION OF campus_student_records FOR VALUES IN ('funding');
CREATE TABLE IF NOT EXISTS campus_student_disbursement PARTITION OF campus_student_records FOR VALUES IN ('disbursement');
-- Structured attributes of one record (amount, level, date ...), the date of the sheet it came from,
-- and the import that wrote it: what the comparison rules and the history read.
ALTER TABLE campus_student_records ADD COLUMN IF NOT EXISTS attrs jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE campus_student_records ADD COLUMN IF NOT EXISTS data_date date;
ALTER TABLE campus_student_records ADD COLUMN IF NOT EXISTS import_id uuid;

CREATE TABLE IF NOT EXISTS campus_record_imports (
    id uuid PRIMARY KEY,
    department text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('workbook','document','roster')),
    filename text NOT NULL,
    fingerprint text NOT NULL DEFAULT '',
    source jsonb NOT NULL DEFAULT '{}'::jsonb,
    data_date date NOT NULL,
    automatic boolean NOT NULL DEFAULT false,
    created_by bigint NOT NULL REFERENCES accounts(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    batch uuid REFERENCES campus_profile_batches,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','applied','dismissed')),
    note text NOT NULL DEFAULT '',
    counts jsonb NOT NULL DEFAULT '{}'::jsonb,
    decided_by bigint REFERENCES accounts(id),
    decided_at timestamptz
);
CREATE INDEX IF NOT EXISTS campus_record_imports_queue ON campus_record_imports(created_at DESC);
CREATE TABLE IF NOT EXISTS campus_record_rows (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    import_id uuid NOT NULL REFERENCES campus_record_imports ON DELETE CASCADE,
    row_no integer NOT NULL,
    locator text NOT NULL,
    evidence text NOT NULL,
    person_id bigint REFERENCES accounts(id),
    login text NOT NULL,
    name_in_source text NOT NULL DEFAULT '',
    field text NOT NULL CHECK (field = ANY (ARRAY['credits','courses','grades','awards','discipline','competitions','research',
                                             'student_work','practice','hardship','funding','disbursement','contact','activities','roster'])),
    term text NOT NULL DEFAULT '',
    item text NOT NULL,
    value text NOT NULL,
    attrs jsonb NOT NULL DEFAULT '{}'::jsonb,
    state text NOT NULL CHECK (state IN ('new','same','update','stale','conflict','unmatched','invalid','applied','skipped')),
    old_value text,
    old_attrs jsonb,
    message text NOT NULL DEFAULT '',
    UNIQUE (import_id, row_no)
);
CREATE TABLE IF NOT EXISTS campus_record_evidence (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_id bigint NOT NULL REFERENCES accounts(id),
    field text NOT NULL,
    term text NOT NULL,
    item text NOT NULL,
    import_id uuid NOT NULL REFERENCES campus_record_imports,
    row_id bigint NOT NULL UNIQUE REFERENCES campus_record_rows,
    locator text NOT NULL,
    evidence text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS campus_record_evidence_record ON campus_record_evidence(person_id, field, term, item);
CREATE TABLE IF NOT EXISTS campus_record_changes (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_id bigint NOT NULL REFERENCES accounts(id),
    field text NOT NULL,
    term text NOT NULL DEFAULT '',
    item text NOT NULL,
    action text NOT NULL CHECK (action IN ('insert','update','delete')),
    old_value text,
    new_value text,
    old_attrs jsonb,
    new_attrs jsonb,
    import_id uuid REFERENCES campus_record_imports,
    old_field text,
    old_term text,
    old_item text,
    data_date date NOT NULL,
    changed_by bigint NOT NULL REFERENCES accounts(id),
    changed_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS campus_record_changes_record ON campus_record_changes(person_id, field, term, item, id);
-- Header words the information Agent matched to a record kind and the platform then confirmed by
-- writing rows with them: the next sheet with those words is read by the program, without the Agent.
-- What no entry knew what to do with (2026-12-18): a column nobody recognises, a sheet that reads as no
-- record table, a collected file that could not be read. Nothing is dropped: it is registered here with
-- its own text, the information Agent says what it most likely is, and an administrator places it.
CREATE TABLE IF NOT EXISTS intake_unplaced (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    origin text NOT NULL CHECK (origin IN ('record_column','record_sheet','collection_failure','upload')),
    department text NOT NULL DEFAULT '',
    filename text NOT NULL DEFAULT '',
    ticket_id bigint,
    job_id bigint,
    locator text NOT NULL DEFAULT '',
    evidence text NOT NULL DEFAULT '',
    seen jsonb NOT NULL DEFAULT '{}'::jsonb,
    reason text NOT NULL DEFAULT '',
    suggestion jsonb NOT NULL DEFAULT '{}'::jsonb,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','accepted','dismissed')),
    decided_by bigint, decided_at timestamptz, note text NOT NULL DEFAULT '',
    fingerprint text NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS intake_unplaced_state ON intake_unplaced(state, origin, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS intake_unplaced_fingerprint ON intake_unplaced(fingerprint);
CREATE TABLE IF NOT EXISTS campus_record_headers (
    kind text NOT NULL,
    role text NOT NULL,
    header text NOT NULL,
    learned_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, role, header)
);
-- Header words the information Agent matched to a record kind and the platform then confirmed by
-- writing rows with them: the next sheet with those words is read by the program, without the Agent.
-- Time-sensitive facts about a student or a whole class (考场安排, 重修安排, 讲座…), apart from the
-- term-based growth records: they are recalled while they matter and archived a week after the event.
CREATE TABLE IF NOT EXISTS campus_student_activities (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    person_id bigint REFERENCES accounts(id) ON DELETE CASCADE,
    scope jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(scope)='object'),
    kind text NOT NULL,
    title text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(detail)='object'),
    event_at timestamptz,
    event_end timestamptz,
    source jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(source)='object'),
    state text NOT NULL DEFAULT 'published' CHECK (state IN ('published','archived')),
    archived_on date,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (person_id IS NOT NULL OR scope<>'{}'::jsonb)
);
CREATE UNIQUE INDEX IF NOT EXISTS campus_student_activities_one ON campus_student_activities
    (person_id, kind, title, event_at) NULLS NOT DISTINCT;
DO $$
BEGIN
    -- A change list may now hold activity rows beside growth records and contact details.
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='campus_record_rows'::regclass
               AND conname='campus_record_rows_field_check' AND strpos(pg_get_constraintdef(oid),'activities')=0) THEN
        ALTER TABLE campus_record_rows DROP CONSTRAINT campus_record_rows_field_check;
        ALTER TABLE campus_record_rows ADD CONSTRAINT campus_record_rows_field_check
            CHECK (field = ANY (ARRAY['credits','courses','grades','awards','discipline','competitions','research',
                                        'student_work','practice','hardship','funding','disbursement','contact','activities']));
    END IF;
END $$;
CREATE TABLE IF NOT EXISTS campus_contacts (
    person_id bigint NOT NULL REFERENCES accounts(id),
    channel text NOT NULL,
    value text NOT NULL,
    source text NOT NULL CHECK (source IN ('student','roster','staff')),
    source_date date NOT NULL,
    import_id uuid REFERENCES campus_record_imports,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (person_id, channel)
);

-- Lookup paths shared by inventory, dashboard, review and collection progress.
CREATE INDEX IF NOT EXISTS campus_submit_target ON campus_audit(target,id) INCLUDE (operator)
    WHERE action='material-submit';
CREATE INDEX IF NOT EXISTS campus_publish_target ON campus_audit(target,recorded_at)
    WHERE action='publish';
CREATE INDEX IF NOT EXISTS campus_publish_time ON campus_audit(recorded_at) WHERE action='publish';
CREATE INDEX IF NOT EXISTS campus_index_version ON campus_dify_index(version_id);
CREATE INDEX IF NOT EXISTS review_version ON material_review_tickets(version_id);
CREATE INDEX IF NOT EXISTS review_document_source ON material_review_tickets(document,source_id,id DESC);
CREATE INDEX IF NOT EXISTS review_status_order ON material_review_tickets
    (status,(CASE relevance WHEN 'core' THEN 2 WHEN 'related' THEN 0 ELSE 1 END) DESC,submitted_at DESC,id DESC);
CREATE INDEX IF NOT EXISTS web_revision_ticket ON web_revisions(ticket) WHERE ticket IS NOT NULL;
CREATE INDEX IF NOT EXISTS web_history_recent ON web_collection_history(job,started DESC);
CREATE INDEX IF NOT EXISTS web_page_progress ON web_pages
    (job,(CASE WHEN checked IS NOT NULL THEN 2 WHEN stage IN ('queued','等待分析') THEN 1 ELSE 0 END),id);
