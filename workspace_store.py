import hashlib
import os
import secrets
import sqlite3
from pathlib import Path
from time import time
from urllib.parse import urlsplit

ADMIN_USERNAME = 'zhangwentao'
ADMIN_PASSWORD_FILE = 'zhangwentao-initial-password.txt'
PASSWORD_MIN_LENGTH = 6
PASSWORD_MAX_LENGTH = 128
SESSION_SECONDS = 12 * 60 * 60
LOGIN_WINDOW = 15 * 60
PROFILE_LIMITS = {'school': 120, 'department': 120, 'internship': 120, 'homepage': 500, 'publications': 5000}
STUDENT_RANKS = ('senior', 'minor', 'intern')
DEFAULT_RANK = 'intern'
MENTOR_RANKS = {'senior': ('admin',), 'minor': ('admin', 'senior'), 'intern': ('senior', 'minor')}
DIRECTORY_FIELDS = ('id, name, school, department, internship, homepage, publications, mentor, operations, '
                    'updated_at, pinyin_ready, student_rank, mentor_id')


def now():
    return int(time())


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def secret_key(directory):
    key_path = directory / 'session.key'
    try:
        return key_path.read_bytes()
    except FileNotFoundError:
        temporary = directory / f'.session-{secrets.token_hex(8)}'
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as handle:
            handle.write(secrets.token_bytes(32))
        try:
            os.link(temporary, key_path)
        except FileExistsError:
            pass
        finally:
            temporary.unlink()
        return key_path.read_bytes()


def init_database(connection, journal_mode='WAL'):
    schema = Path(__file__).with_name('schema.sql').read_text()
    if journal_mode == 'DELETE':
        connection.execute('PRAGMA journal_mode = DELETE')
        schema = schema.removeprefix('PRAGMA journal_mode = WAL;')
    connection.executescript(schema)
    connection.execute('BEGIN IMMEDIATE')
    with connection:
        columns = {column['name'] for column in connection.execute('PRAGMA table_info(accounts)')}
        if 'pinyin_ready' not in columns:
            connection.execute('ALTER TABLE accounts ADD COLUMN pinyin_ready INTEGER NOT NULL DEFAULT 0 CHECK (pinyin_ready IN (0, 1))')
        if 'registration_status' not in columns:
            connection.execute(
                "ALTER TABLE accounts ADD COLUMN registration_status TEXT NOT NULL DEFAULT 'approved' "
                "CHECK (registration_status IN ('pending', 'approved', 'rejected'))"
            )
        if 'student_rank' not in columns:
            connection.execute(
                "ALTER TABLE accounts ADD COLUMN student_rank TEXT NOT NULL DEFAULT 'intern' "
                "CHECK (student_rank IN ('senior', 'minor', 'intern'))"
            )
        if 'mentor_id' not in columns:
            connection.execute('ALTER TABLE accounts ADD COLUMN mentor_id INTEGER REFERENCES accounts(id) CHECK (mentor_id <> id)')
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'invites'").fetchone():
            connection.execute('UPDATE invites SET revoked = 1 WHERE claimed_by IS NULL AND revoked = 0')


def mentor_records(connection, where='', parameters=()):
    return connection.execute(
        "SELECT id, username, name, kind, student_rank, mentor_id, pinyin_ready, active, registration_status FROM accounts "
        + where, parameters,
    )


def mentor_rank(account):
    return account['student_rank'] if account['kind'] == 'student' else 'admin'


def mentor_name(account):
    return ADMIN_USERNAME if account['kind'] == 'admin' else (account['name'] if account['pinyin_ready'] else '待补中文名')


def valid_mentor(account, rank, member_id=None):
    return (account is not None and account['id'] != member_id and account['active']
            and account['registration_status'] == 'approved'
            and (account['kind'] != 'admin' or account['username'] == ADMIN_USERNAME)
            and mentor_rank(account) in MENTOR_RANKS[rank])


def mentor_error(rank):
    return f'{rank} 的导师必须是已通过审批且启用的组员，等级须为 {" 或 ".join(MENTOR_RANKS[rank])}。请核对后重试。'


def member_mentor(connection, mentor_id):
    if mentor_id is None:
        return None
    return mentor_records(connection, 'WHERE id = ?', (mentor_id,)).fetchone()


def can_review(account):
    return bool(account and account['active'] and account['registration_status'] == 'approved'
                and mentor_rank(account) in ('admin', 'senior'))


def supervising_senior(connection, mentor):
    if not mentor or not valid_mentor(mentor, 'intern'):
        return None
    if mentor_rank(mentor) == 'senior':
        return mentor
    senior = member_mentor(connection, mentor['mentor_id'])
    return senior if valid_mentor(senior, 'minor') and mentor_rank(senior) == 'senior' else None


def application_scope(connection, rank, mentor, member_id):
    if not valid_mentor(mentor, rank, member_id):
        return False, None
    if rank == 'intern' and mentor_rank(mentor) == 'minor':
        senior = supervising_senior(connection, mentor)
        return senior is not None, senior
    return True, None


def can_manage_member(connection, reviewer, member):
    if reviewer['kind'] == 'admin':
        return True
    if member['student_rank'] not in ('minor', 'intern'):
        return False
    senior = supervising_senior(connection, member_mentor(connection, member['mentor_id']))
    return senior is not None and senior['id'] == reviewer['id']


def has_mentees(connection, member_id, new_rank=None):
    mentees = connection.execute(
        "SELECT DISTINCT student_rank FROM accounts WHERE mentor_id = ? AND registration_status = 'approved'",
        (member_id,),
    )
    return any(new_rank not in MENTOR_RANKS[mentee['student_rank']] for mentee in mentees)


def accept_password(password):
    return PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH


def change_password(connection, account_id, password_hash, *, previous=None):
    conditions = 'id = ?'
    parameters = (password_hash, account_id)
    if previous is not None:
        conditions += ' AND password_hash = ?'
        parameters += (previous,)
    updated = connection.execute(f'UPDATE accounts SET password_hash = ? WHERE {conditions}', parameters)
    if updated.rowcount:
        connection.execute('DELETE FROM auth_sessions WHERE account_id = ?', (account_id,))
    return bool(updated.rowcount)


def valid_url(value):
    if not value or any(character.isspace() or ord(character) < 32 or character == '\\' for character in value):
        return False
    try:
        parsed = urlsplit(value)
        return bool(parsed.scheme in ('http', 'https') and parsed.hostname and parsed.username is None
                    and parsed.password is None and parsed.port != 0)
    except ValueError:
        return False


def split_publications(text):
    for line in text.splitlines():
        if line.strip():
            title, separator, link = line.strip().partition(' | ')
            yield title.strip(), link.strip() if separator else ''


def validate_profile(profile):
    if any(len(profile[field]) > limit for field, limit in PROFILE_LIMITS.items()):
        return '资料超过长度限制，请缩短后再保存。'
    if profile['homepage'] and not valid_url(profile['homepage']):
        return '个人主页请输入以 http:// 或 https:// 开头的完整地址。'
    publications = list(split_publications(profile['publications']))
    if len(publications) > 25:
        return '最多填写 25 条论文或发表记录。'
    if any(not title or (link and not valid_url(link)) for title, link in publications):
        return '论文链接须以 http:// 或 https:// 开头，每行格式为「论文标题 | 链接」。'
    return None

def connect(path):
    connection = sqlite3.connect(path, timeout=8, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys = ON')
    return connection
