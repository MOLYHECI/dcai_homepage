PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('student', 'admin')),
    student_rank TEXT NOT NULL DEFAULT 'intern' CHECK (student_rank IN ('senior', 'minor', 'intern')),
    mentor_id INTEGER REFERENCES accounts(id) CHECK (mentor_id <> id),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    registration_status TEXT NOT NULL DEFAULT 'approved' CHECK (registration_status IN ('pending', 'approved', 'rejected')),
    name TEXT NOT NULL,
    pinyin_ready INTEGER NOT NULL DEFAULT 0 CHECK (pinyin_ready IN (0, 1)),
    school TEXT NOT NULL DEFAULT '',
    department TEXT NOT NULL DEFAULT '',
    internship TEXT NOT NULL DEFAULT '',
    homepage TEXT NOT NULL DEFAULT '',
    publications TEXT NOT NULL DEFAULT '',
    mentor INTEGER NOT NULL DEFAULT 0 CHECK (mentor IN (0, 1)),
    operations INTEGER NOT NULL DEFAULT 0 CHECK (operations IN (0, 1)),
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    expires_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS auth_sessions_account ON auth_sessions(account_id);

CREATE TABLE IF NOT EXISTS removal_requests (
    id INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    requested_by INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    created_at INTEGER NOT NULL,
    reviewed_by INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    reviewed_at INTEGER
);

CREATE UNIQUE INDEX IF NOT EXISTS pending_removal_by_member ON removal_requests(member_id) WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS login_attempts (
    bucket TEXT PRIMARY KEY,
    starts_at INTEGER NOT NULL,
    attempts INTEGER NOT NULL
);
