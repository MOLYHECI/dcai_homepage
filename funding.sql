CREATE TABLE IF NOT EXISTS funding_rules (
    id INTEGER PRIMARY KEY,
    payload TEXT NOT NULL,
    reason TEXT NOT NULL,
    actor_id INTEGER NOT NULL REFERENCES accounts(id),
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS funding_leaders (
    student_id INTEGER PRIMARY KEY REFERENCES accounts(id),
    leader_id INTEGER NOT NULL REFERENCES accounts(id),
    CHECK (student_id <> leader_id)
);

CREATE TABLE IF NOT EXISTS funding_projects (
    id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES accounts(id),
    name TEXT NOT NULL,
    topic TEXT NOT NULL,
    question TEXT NOT NULL,
    goal TEXT NOT NULL,
    tags TEXT NOT NULL,
    results_url TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('draft','active','paused','closed','archived')),
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS funding_project_members (
    project_id INTEGER NOT NULL REFERENCES funding_projects(id),
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    PRIMARY KEY (project_id, account_id)
);

CREATE TABLE IF NOT EXISTS funding_updates (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES funding_projects(id),
    author_id INTEGER NOT NULL REFERENCES accounts(id),
    kind TEXT NOT NULL CHECK (kind IN ('progress','comment')),
    parent_id INTEGER REFERENCES funding_updates(id),
    body TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS funding_requests (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES funding_projects(id),
    owner_id INTEGER NOT NULL REFERENCES accounts(id),
    creator_id INTEGER NOT NULL REFERENCES accounts(id),
    currency TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    tier INTEGER CHECK (tier BETWEEN 1 AND 3),
    status TEXT NOT NULL CHECK (status IN ('draft','leaders','teacher','revision','approved','rejected','withdrawn','expired')),
    version INTEGER NOT NULL DEFAULT 1,
    rule_id INTEGER REFERENCES funding_rules(id),
    ballot_count INTEGER NOT NULL DEFAULT 0,
    deadline INTEGER,
    first_submitted_at INTEGER,
    submitted_at INTEGER,
    decided_at INTEGER,
    approved_amount INTEGER NOT NULL DEFAULT 0 CHECK (approved_amount >= 0),
    frozen INTEGER NOT NULL DEFAULT 0 CHECK (frozen IN (0,1)),
    public_note TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS funding_requests_project ON funding_requests(project_id);
CREATE INDEX IF NOT EXISTS funding_requests_owner ON funding_requests(owner_id);
CREATE INDEX IF NOT EXISTS funding_requests_deadline ON funding_requests(status, deadline);

CREATE TABLE IF NOT EXISTS funding_versions (
    request_id INTEGER NOT NULL REFERENCES funding_requests(id),
    version INTEGER NOT NULL,
    content TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    author_id INTEGER NOT NULL REFERENCES accounts(id),
    created_at INTEGER NOT NULL,
    PRIMARY KEY (request_id, version)
);

CREATE TABLE IF NOT EXISTS funding_applicants (
    request_id INTEGER NOT NULL REFERENCES funding_requests(id),
    version INTEGER NOT NULL,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    leader_id INTEGER REFERENCES accounts(id),
    PRIMARY KEY (request_id, version, account_id),
    FOREIGN KEY (request_id, version) REFERENCES funding_versions(request_id, version)
);

CREATE TABLE IF NOT EXISTS funding_attachments (
    id INTEGER PRIMARY KEY,
    request_id INTEGER NOT NULL REFERENCES funding_requests(id),
    version INTEGER NOT NULL,
    name TEXT NOT NULL,
    content BLOB NOT NULL,
    created_at INTEGER NOT NULL,
    FOREIGN KEY (request_id, version) REFERENCES funding_versions(request_id, version)
);

CREATE TABLE IF NOT EXISTS funding_reviewers (
    request_id INTEGER NOT NULL REFERENCES funding_requests(id),
    version INTEGER NOT NULL,
    reviewer_id INTEGER NOT NULL REFERENCES accounts(id),
    excluded_reason TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (request_id, version, reviewer_id),
    FOREIGN KEY (request_id, version) REFERENCES funding_versions(request_id, version)
);

CREATE TABLE IF NOT EXISTS funding_votes (
    id INTEGER PRIMARY KEY,
    request_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    reviewer_id INTEGER NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('approve','adjust','reject')),
    amount INTEGER,
    reason TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    FOREIGN KEY (request_id, version, reviewer_id) REFERENCES funding_reviewers(request_id, version, reviewer_id)
);

CREATE TABLE IF NOT EXISTS funding_ledger (
    id INTEGER PRIMARY KEY,
    request_id INTEGER NOT NULL REFERENCES funding_requests(id),
    actor_id INTEGER NOT NULL REFERENCES accounts(id),
    kind TEXT NOT NULL CHECK (kind IN ('issued','reversed','released','consumption')),
    amount INTEGER NOT NULL CHECK (amount >= 0),
    platform TEXT NOT NULL DEFAULT '',
    reference TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL,
    reverses_id INTEGER UNIQUE REFERENCES funding_ledger(id),
    created_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS funding_unique_issuance ON funding_ledger(platform, reference) WHERE kind = 'issued';

CREATE TABLE IF NOT EXISTS funding_audit (
    id INTEGER PRIMARY KEY,
    actor_id INTEGER REFERENCES accounts(id),
    entity TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    details TEXT NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS funding_notices (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    request_id INTEGER NOT NULL REFERENCES funding_requests(id),
    event_key TEXT NOT NULL,
    body TEXT NOT NULL,
    read_at INTEGER,
    created_at INTEGER NOT NULL,
    UNIQUE (account_id, request_id, event_key)
);

CREATE TABLE IF NOT EXISTS funding_email_jobs (
    id INTEGER PRIMARY KEY,
    notice_id INTEGER NOT NULL UNIQUE REFERENCES funding_notices(id),
    status TEXT NOT NULL CHECK (status IN ('disabled','queued','sending','sent','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    available_at INTEGER NOT NULL,
    last_error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS funding_contacts (
    account_id INTEGER PRIMARY KEY REFERENCES accounts(id),
    email TEXT NOT NULL DEFAULT ''
);
