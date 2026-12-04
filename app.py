import hashlib
import os
import secrets
import sqlite3
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from time import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import click
from flask import (
    Flask, abort, current_app, flash, g, redirect, render_template, request, session, url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from identity import LEGACY_ID, NAME_LIMIT, PINYIN_ID, available_id, identity_base, normalize_name
from workspace_store import PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH, accept_password


ADMIN_USERNAME = 'zhangwentao'
ADMIN_PASSWORD_FILE = 'zhangwentao-initial-password.txt'
SESSION_SECONDS = 12 * 60 * 60
LOGIN_WINDOW = 15 * 60
PROFILE_LIMITS = {'school': 120, 'department': 120, 'internship': 120, 'homepage': 500, 'publications': 5000}
STUDENT_RANKS = ('senior', 'minor', 'intern')
DEFAULT_RANK = 'intern'
MENTOR_RANKS = {'senior': ('admin',), 'minor': ('admin', 'senior'), 'intern': ('senior', 'minor')}
DIRECTORY_FIELDS = ('id, name, school, department, internship, homepage, publications, mentor, operations, '
                    'updated_at, pinyin_ready, student_rank, mentor_id')
LOCAL_ZONE = ZoneInfo('Asia/Shanghai')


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


def database():
    if 'db' not in g:
        g.db = sqlite3.connect(current_app.config['DATABASE'], timeout=8)
        g.db.row_factory = sqlite3.Row
        g.db.execute('PRAGMA foreign_keys = ON')
    return g.db


def init_database():
    connection = database()
    with current_app.open_resource('schema.sql') as handle:
        connection.executescript(handle.read().decode())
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


def require_account(kind=None, *, allow_identity_setup=False):
    def decorate(view):
        @wraps(view)
        def protected(*args, **kwargs):
            if g.account is None:
                return redirect(url_for('login'))
            if kind is not None and g.account['kind'] != kind:
                abort(403)
            if g.account['kind'] == 'student' and not g.account['pinyin_ready'] and not allow_identity_setup:
                return redirect(url_for('set_identity'))
            return view(*args, **kwargs)
        return protected
    return decorate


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


def require_reviewer(connection):
    reviewer = member_mentor(connection, g.account['id'])
    if not can_review(reviewer):
        abort(403)
    return reviewer


def selected_mentor(connection, fallback):
    value = request.form.get('mentor_id')
    if value is None:
        return member_mentor(connection, fallback)
    if not value.isascii() or not value.isdecimal() or len(value) > 18:
        return None
    return member_mentor(connection, int(value))


def has_mentees(connection, member_id, new_rank=None):
    mentees = connection.execute(
        "SELECT DISTINCT student_rank FROM accounts WHERE mentor_id = ? AND registration_status = 'approved'",
        (member_id,),
    )
    return any(new_rank not in MENTOR_RANKS[mentee['student_rank']] for mentee in mentees)


def start_session(account_id, password_hash):
    token = secrets.token_urlsafe(32)
    connection = database()
    with connection:
        connection.execute('DELETE FROM auth_sessions WHERE expires_at <= ?', (now(),))
        result = connection.execute(
            "INSERT INTO auth_sessions SELECT ?, id, ? FROM accounts WHERE id = ? AND active = 1 "
            "AND registration_status = 'approved' AND password_hash = ?",
            (digest(token), now() + SESSION_SECONDS, account_id, password_hash),
        )
    if not result.rowcount:
        return False
    session.clear()
    session.permanent = True
    session['auth'] = token
    return True


def allow_attempt(username=None, scope='login'):
    timestamp = now()
    connection = database()
    buckets = [(f'{scope}:ip:{request.remote_addr}', 12 if scope == 'register' else 50)]
    if username is not None:
        buckets.append((login_account_bucket(username, scope), 8))
    with connection:
        connection.execute('DELETE FROM login_attempts WHERE starts_at <= ?', (timestamp - LOGIN_WINDOW,))
        for bucket, limit in buckets:
            record = connection.execute('SELECT attempts FROM login_attempts WHERE bucket = ?', (bucket,)).fetchone()
            if record and record['attempts'] >= limit:
                return False
        connection.executemany(
            'INSERT INTO login_attempts VALUES (?, ?, 1) ON CONFLICT(bucket) DO UPDATE SET attempts = attempts + 1',
            ((bucket, timestamp) for bucket, _limit in buckets),
        )
    return True


def login_account_bucket(username, scope='login'):
    return f'{scope}:account:{request.remote_addr}:{username}'


def admin_password_path():
    return Path(current_app.config['DATABASE']).parent / ADMIN_PASSWORD_FILE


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


def profile_from_form():
    profile = {field: request.form.get(field, '').strip() for field in PROFILE_LIMITS}
    profile['mentor'] = int('mentor' in request.form)
    profile['operations'] = int('operations' in request.form)
    return profile


def identity_from_form():
    name = normalize_name(request.form.get('name', ''))
    preferred = request.form.get('preferred', '').strip().lower()
    values = dict(name=name[:NAME_LIMIT], preferred=preferred[:120])
    base, error = identity_base(name, preferred)
    return values, base, error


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


def create_app(test_config=None):
    instance = Path(os.environ.get('OPENDCAI_INSTANCE', Path(__file__).resolve().parent / 'instance')).resolve()
    student_preview = os.environ.get('OPENDCAI_STUDENT_PREVIEW') == '1'
    app = Flask(__name__, instance_path=str(instance))
    app.jinja_env.globals.update(password_min_length=PASSWORD_MIN_LENGTH, password_max_length=PASSWORD_MAX_LENGTH)
    app.config.from_mapping(
        DATABASE=instance / 'workspace.sqlite3',
        MAX_CONTENT_LENGTH=32 * 1024,
        PERMANENT_SESSION_LIFETIME=timedelta(seconds=SESSION_SECONDS),
        SESSION_COOKIE_NAME='__Host-opendcai_student_preview' if student_preview else 'opendcai_session',
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=student_preview or os.environ.get('OPENDCAI_HTTPS') == '1',
        SESSION_REFRESH_EACH_REQUEST=False,
        TRUSTED_HOSTS=[host.strip() for host in os.environ.get('OPENDCAI_HOSTS', '127.0.0.1,localhost,[::1]').split(',') if host.strip()],
        STUDENT_PREVIEW=student_preview,
    )
    if test_config:
        app.config.update(test_config)
    if os.environ.get('OPENDCAI_TRUST_PROXY') == '1':
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    if not app.secret_key:
        instance.mkdir(mode=0o700, parents=True, exist_ok=True)
        app.secret_key = secret_key(instance)
    dummy_hash = generate_password_hash(secrets.token_hex(24))

    @app.teardown_appcontext
    def close_database(_error):
        connection = g.pop('db', None)
        if connection is not None:
            connection.close()

    @app.before_request
    def load_account():
        g.account = None
        if app.config['STUDENT_PREVIEW']:
            if request.endpoint not in ('static', 'login', 'register', 'set_identity', 'logout',
                                        'directory', 'member_detail', 'edit_profile'):
                abort(404)
            if not request.is_secure:
                abort(403)
        if request.endpoint == 'static':
            return
        if request.method == 'POST':
            expected = session.get('csrf', '')
            actual = request.form.get('csrf', '')
            if not expected or not secrets.compare_digest(expected.encode(), actual.encode()):
                abort(400)
        token = session.get('auth')
        if token:
            g.account = database().execute(
                'SELECT accounts.* FROM auth_sessions JOIN accounts ON accounts.id = auth_sessions.account_id '
                'WHERE auth_sessions.token_hash = ? AND auth_sessions.expires_at > ? AND accounts.active = 1 '
                "AND accounts.registration_status = 'approved' AND (accounts.kind = 'student' OR ?)",
                (digest(token), now(), not app.config['STUDENT_PREVIEW']),
            ).fetchone()
            if g.account is None:
                session.clear()

    @app.after_request
    def secure_response(response):
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Robots-Tag'] = 'noindex, nofollow'
        if request.endpoint != 'static':
            response.headers['Cache-Control'] = 'no-store'
        return response

    def csrf():
        if 'csrf' not in session:
            session['csrf'] = secrets.token_urlsafe(32)
        return session['csrf']

    app.jinja_env.globals.update(csrf=csrf, admin_username=ADMIN_USERNAME, name_limit=NAME_LIMIT,
                                 student_ranks=STUDENT_RANKS, default_rank=DEFAULT_RANK,
                                 mentor_rank=mentor_rank, mentor_name=mentor_name, mentor_ranks=MENTOR_RANKS,
                                 can_review=can_review)
    app.jinja_env.filters['papers'] = lambda text: list(split_publications(text))
    app.jinja_env.filters['local_date'] = lambda stamp: datetime.fromtimestamp(stamp, LOCAL_ZONE).strftime('%Y-%m-%d')
    app.jinja_env.filters['local_time'] = lambda stamp: datetime.fromtimestamp(stamp, LOCAL_ZONE).strftime('%Y-%m-%d %H:%M')

    @app.cli.command('init-db')
    def init_command():
        init_database()
        click.echo('Database ready.')

    @app.cli.command('provision-admin')
    def provision_admin():
        connection = database()
        password_path = admin_password_path()
        password_written = False
        try:
            connection.execute('BEGIN IMMEDIATE')
            with connection:
                account = connection.execute('SELECT kind, active FROM accounts WHERE username = ?', (ADMIN_USERNAME,)).fetchone()
                if account:
                    if account['kind'] != 'admin' or not account['active']:
                        raise click.ClickException('The reserved administrator ID is unavailable.')
                    click.echo('Administrator already exists; password unchanged.')
                    return
                password = secrets.token_urlsafe(27)
                connection.execute(
                    "INSERT INTO accounts (username, password_hash, kind, name, pinyin_ready, updated_at) VALUES (?, ?, 'admin', ?, 1, ?)",
                    (ADMIN_USERNAME, generate_password_hash(password), ADMIN_USERNAME, now()),
                )
                descriptor = os.open(password_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                password_written = True
                with os.fdopen(descriptor, 'w') as handle:
                    handle.write(password + '\n')
        except FileExistsError:
            raise click.ClickException(f'Private password file already exists: {password_path}') from None
        except Exception:
            if password_written:
                password_path.unlink(missing_ok=True)
            raise
        click.echo(f'Administrator ready. Initial password stored at {password_path}.')

    @app.cli.command('reset-admin-password')
    def reset_admin_password():
        password = click.prompt('New administrator password', hide_input=True, confirmation_prompt=True)
        if not accept_password(password):
            raise click.ClickException(f'Password must contain {PASSWORD_MIN_LENGTH}–{PASSWORD_MAX_LENGTH} characters.')
        connection = database()
        with connection:
            account = connection.execute("SELECT id FROM accounts WHERE username = ? AND kind = 'admin'", (ADMIN_USERNAME,)).fetchone()
            if account is None:
                raise click.ClickException('Administrator has not been provisioned.')
            change_password(connection, account['id'], generate_password_hash(password))
        admin_password_path().unlink(missing_ok=True)
        click.echo('Password reset; previous sessions revoked.')

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        if g.account:
            return redirect(url_for('admin' if g.account['kind'] == 'admin' else 'directory'))
        username = ''
        if request.method == 'POST':
            raw_username = request.form.get('username', '').strip().lower()
            username = raw_username[:126]
            password = request.form.get('password', '')
            valid_username = PINYIN_ID.fullmatch(raw_username) or LEGACY_ID.fullmatch(raw_username)
            if not allow_attempt(username if valid_username else ''):
                return render_template('auth.html', mode='login', username=username, error='登录尝试过多，请稍后再试。'), 429
            connection = database()
            account = connection.execute(
                "SELECT * FROM accounts WHERE username = ? AND (kind = 'student' OR ?)",
                (username, not app.config['STUDENT_PREVIEW']),
            ).fetchone() if valid_username else None
            password_hash = account['password_hash'] if account else dummy_hash
            if accept_password(password) and check_password_hash(password_hash, password) and account:
                with connection:
                    connection.execute('DELETE FROM login_attempts WHERE bucket = ?', (login_account_bucket(username),))
                if account['registration_status'] == 'pending':
                    return render_template('auth.html', mode='login', username=username, error='你的注册申请正在等待审批，通过后即可登录。'), 403
                if account['registration_status'] == 'rejected':
                    return render_template('auth.html', mode='login', username=username, error='你的注册申请未通过。如有疑问，请联系课题组管理员。'), 403
                if account['active'] and start_session(account['id'], password_hash):
                    destination = 'admin' if account['kind'] == 'admin' else ('directory' if account['pinyin_ready'] else 'set_identity')
                    return redirect(url_for(destination))
            return render_template('auth.html', mode='login', username=username, error='登录 ID 或密码不正确，或账号已停用。'), 401
        return render_template('auth.html', mode='login', username=username)

    @app.route('/register', methods=['GET', 'POST'])
    def register():
        if g.account:
            return redirect(url_for('directory'))
        if request.method == 'GET':
            return render_template('auth.html', mode='register', requested_rank=DEFAULT_RANK)
        values, base, error = identity_from_form()
        values['mode'] = 'register'
        rank = request.form.get('requested_rank', DEFAULT_RANK)
        mentor_username = request.form.get('mentor_username', '').strip().lower()
        declared_mentor_rank = request.form.get('mentor_rank', '')
        values.update(requested_rank=rank, mentor_username=mentor_username[:126], declared_mentor_rank=declared_mentor_rank)
        values.update(school=request.form.get('school', '').strip(), department=request.form.get('department', '').strip())
        password = request.form.get('password', '')
        if any(len(values[field]) > PROFILE_LIMITS[field] for field in ('school', 'department')):
            error = error or '学校和学院各不能超过 120 个字符。'
        elif not accept_password(password):
            error = error or f'密码长度须为 {PASSWORD_MIN_LENGTH}–{PASSWORD_MAX_LENGTH} 个字符。'
        elif request.form.get('confirm') != password:
            error = error or '两次输入的密码不一致。'
        elif rank not in STUDENT_RANKS:
            error = error or '请选择有效的申请等级。'
        elif declared_mentor_rank not in MENTOR_RANKS[rank]:
            error = error or f'{rank} 的导师职级须为 {" 或 ".join(MENTOR_RANKS[rank])}。'
        elif not (PINYIN_ID.fullmatch(mentor_username) or LEGACY_ID.fullmatch(mentor_username)):
            error = error or '请填写导师的登录 ID。'
        if error:
            return render_template('auth.html', error=error, **values), 400
        if not allow_attempt(scope='register'):
            return render_template('auth.html', error='提交申请过多，请稍后再试。', **values), 429
        password_hash = generate_password_hash(password)
        connection = database()
        connection.execute('BEGIN IMMEDIATE')
        with connection:
            mentor = mentor_records(connection, 'WHERE username = ?', (mentor_username,)).fetchone()
            if not valid_mentor(mentor, rank) or mentor_rank(mentor) != declared_mentor_rank:
                return render_template('auth.html', error='导师账号或职级不匹配，请向导师核对。', **values), 400
            username = available_id(connection, base, ADMIN_USERNAME)
            connection.execute(
                'INSERT INTO accounts (username, password_hash, kind, active, registration_status, name, student_rank, mentor_id, '
                "pinyin_ready, school, department, updated_at) VALUES (?, ?, 'student', 0, 'pending', ?, ?, ?, 1, ?, ?, ?)",
                (username, password_hash, values['name'], rank, mentor['id'], values['school'], values['department'], now()),
            )
        flash(f'申请已提交，等待审批。请记下你的登录 ID：{username}。通过后用此 ID 和注册时设置的密码登录。')
        return redirect(url_for('login'), code=303)

    @app.route('/account/name', methods=['GET', 'POST'])
    @require_account('student', allow_identity_setup=True)
    def set_identity():
        if g.account['pinyin_ready']:
            return redirect(url_for('edit_profile'))
        if request.method == 'GET':
            name = normalize_name(g.account['name'])
            base, _error = identity_base(name, '')
            return render_template('auth.html', mode='identity', name=name if base else '')
        values, base, error = identity_from_form()
        if error:
            return render_template('auth.html', mode='identity', error=error, **values), 400
        connection = database()
        connection.execute('BEGIN IMMEDIATE')
        with connection:
            account = connection.execute('SELECT username, pinyin_ready FROM accounts WHERE id = ? AND active = 1',
                                         (g.account['id'],)).fetchone()
            if not account:
                return redirect(url_for('login'))
            if account['pinyin_ready']:
                return redirect(url_for('edit_profile'))
            username = base if account['username'] == base else available_id(connection, base, ADMIN_USERNAME)
            connection.execute('UPDATE accounts SET username = ?, name = ?, pinyin_ready = 1, updated_at = ? WHERE id = ?',
                               (username, values['name'], now(), g.account['id']))
        flash(f'中文姓名已保存。下次请用 {username} 登录，密码不变。')
        return redirect(url_for('edit_profile'))

    @app.post('/logout')
    def logout():
        if session.get('auth'):
            connection = database()
            with connection:
                connection.execute('DELETE FROM auth_sessions WHERE token_hash = ?', (digest(session['auth']),))
        session.clear()
        return redirect(url_for('login'))

    @app.get('/')
    @require_account()
    def directory():
        members = database().execute(
            f"SELECT {DIRECTORY_FIELDS} FROM accounts WHERE kind = 'student' AND registration_status = 'approved' "
            "AND active = 1 AND pinyin_ready = 1 ORDER BY name, id",
        ).fetchall()
        query = request.args.get('q', '').strip()[:120]
        role = request.args.get('role', '')
        if role not in ('mentor', 'operations'):
            role = ''
        rank = request.args.get('rank', '')
        if rank not in STUDENT_RANKS:
            rank = ''
        visible = [member for member in members if (not rank or member['student_rank'] == rank) and (not role or member[role]) and (
            not query or any(query.casefold() in member[field].casefold() for field in (
                'name', 'school', 'department', 'internship',
            ))
        )]
        counts = dict(total=len(members), mentor=sum(member['mentor'] for member in members),
                      operations=sum(member['operations'] for member in members))
        return render_template('directory.html', members=visible, counts=counts, query=query, role=role, rank=rank)

    @app.get('/members/<int:member_id>')
    @require_account()
    def member_detail(member_id):
        member = database().execute(
            f"SELECT {DIRECTORY_FIELDS} FROM accounts WHERE id = ? AND kind = 'student' "
            "AND registration_status = 'approved' AND ((active = 1 AND pinyin_ready = 1) OR ?)",
            (member_id, g.account['kind'] == 'admin'),
        ).fetchone()
        if member is None:
            abort(404)
        return render_template('member.html', member=member, assigned_mentor=member_mentor(database(), member['mentor_id']))

    @app.route('/profile', methods=['GET', 'POST'])
    @require_account('student')
    def edit_profile():
        profile = g.account
        assigned_mentor = member_mentor(database(), g.account['mentor_id'])
        if request.method == 'POST':
            profile = profile_from_form()
            error = validate_profile(profile)
            if error:
                return render_template('profile.html', profile=profile, error=error, assigned_mentor=assigned_mentor), 400
            connection = database()
            with connection:
                connection.execute(
                    'UPDATE accounts SET school = :school, department = :department, internship = :internship, '
                    'homepage = :homepage, publications = :publications, mentor = :mentor, operations = :operations, '
                    'updated_at = :timestamp WHERE id = :account_id',
                    dict(profile, timestamp=now(), account_id=g.account['id']),
                )
            flash('资料已保存，组内成员可以看到你的更新。')
            return redirect(url_for('member_detail', member_id=g.account['id']))
        return render_template('profile.html', profile=profile, assigned_mentor=assigned_mentor)

    def approvals_data(connection, reviewer):
        roster = mentor_records(connection, "WHERE registration_status = 'approved' AND active = 1 ORDER BY name, id").fetchall()
        lookup = {member['id']: member for member in roster}
        applications = connection.execute(
            "SELECT id, username, name, school, department, updated_at, student_rank, mentor_id FROM accounts "
            "WHERE kind = 'student' AND registration_status = 'pending' ORDER BY updated_at, id",
        ).fetchall()
        visible = []
        for row in applications:
            mentor = lookup.get(row['mentor_id'])
            valid, senior = application_scope(connection, row['student_rank'], mentor, row['id'])
            if reviewer['kind'] == 'admin' or (valid and (senior is None or senior['id'] == reviewer['id'])):
                visible.append(dict(row, assigned_mentor=mentor, assigned_senior=senior, routing_valid=valid))
        candidates = [member for member in roster if member['kind'] == 'student'
                      and can_manage_member(connection, reviewer, member)]
        removals = connection.execute(
            "SELECT removal_requests.*, requester.name AS requester_name, requester.kind AS requester_kind "
            "FROM removal_requests LEFT JOIN accounts AS requester ON requester.id = removal_requests.requested_by "
            "WHERE removal_requests.status = 'pending' ORDER BY removal_requests.created_at, removal_requests.id"
        ).fetchall()
        candidate_ids = {member['id'] for member in candidates}
        pending_ids = {item['member_id'] for item in removals}
        return dict(
            applications=visible,
            mentors=[member for member in roster if valid_mentor(member, 'intern') or valid_mentor(member, 'senior')],
            removal_candidates=[member for member in candidates if member['id'] not in pending_ids],
            removals=[dict(item, member=lookup[item['member_id']]) for item in removals if item['member_id'] in candidate_ids],
        )

    @app.get('/approvals')
    @require_account()
    def approvals():
        connection = database()
        reviewer = require_reviewer(connection)
        return render_template('approvals.html', **approvals_data(connection, reviewer))

    @app.get('/admin')
    @require_account('admin')
    def admin():
        connection = database()
        members = connection.execute(
            "SELECT id, username, name, school, active, pinyin_ready, student_rank, mentor_id FROM accounts "
            "WHERE kind = 'student' AND registration_status = 'approved' ORDER BY active DESC, name, id",
        ).fetchall()
        return render_template('admin.html', members=members, **approvals_data(connection, g.account))

    @app.route('/admin/password', methods=['GET', 'POST'])
    @require_account('admin')
    def admin_password():
        if request.method == 'GET':
            return render_template('admin_password.html')
        password = request.form.get('password', '')
        current = request.form.get('current', '')
        previous_hash = g.account['password_hash']
        if not accept_password(password):
            return render_template('admin_password.html',
                                   error=f'新密码长度须为 {PASSWORD_MIN_LENGTH}–{PASSWORD_MAX_LENGTH} 个字符。'), 400
        if request.form.get('confirm') != password:
            return render_template('admin_password.html', error='两次输入的新密码不一致。'), 400
        if password == current:
            return render_template('admin_password.html', error='新密码不能与当前密码相同。'), 400
        if not allow_attempt(ADMIN_USERNAME, 'password'):
            return render_template('admin_password.html', error='尝试过多，请稍后再试。'), 429
        if not accept_password(current) or not check_password_hash(previous_hash, current):
            return render_template('admin_password.html', error='当前密码不正确。'), 400
        connection = database()
        with connection:
            changed = change_password(connection, g.account['id'], generate_password_hash(password), previous=previous_hash)
        if not changed:
            return redirect(url_for('login'))
        admin_password_path().unlink(missing_ok=True)
        session.clear()
        flash('管理员密码已更换，请用新密码登录。')
        return redirect(url_for('login'))

    @app.post('/admin/applications/<int:member_id>/review')
    @require_account()
    def review_application(member_id):
        decision = request.form.get('decision')
        if decision not in ('approved', 'rejected'):
            abort(400)
        connection = database()
        connection.execute('BEGIN IMMEDIATE')
        with connection:
            reviewer = require_reviewer(connection)
            destination = 'admin' if reviewer['kind'] == 'admin' else 'approvals'
            if reviewer['kind'] != 'admin' and decision != 'approved':
                abort(403)
            application = connection.execute(
                "SELECT student_rank, mentor_id FROM accounts WHERE id = ? AND kind = 'student' AND registration_status = 'pending'",
                (member_id,),
            ).fetchone()
            if application is None:
                flash('此申请已处理或不存在。')
                return redirect(url_for(destination, _anchor='applications'), code=303)
            rank, mentor_id = application['student_rank'], application['mentor_id']
            if decision == 'approved':
                if reviewer['kind'] == 'admin':
                    rank = request.form.get('rank', rank)
                if rank not in STUDENT_RANKS:
                    abort(400)
                mentor = selected_mentor(connection, mentor_id) if reviewer['kind'] == 'admin' else member_mentor(connection, mentor_id)
                valid, senior = application_scope(connection, rank, mentor, member_id)
                if reviewer['kind'] != 'admin' and (not valid or (senior and senior['id'] != reviewer['id'])):
                    abort(403)
                if not valid:
                    message = ('该 minor 导师须先关联一位已启用的 senior 上级。'
                               if valid_mentor(mentor, rank, member_id) else mentor_error(rank))
                    flash(message)
                    return redirect(url_for(destination, _anchor='applications'), code=303)
                mentor_id = mentor['id']
            connection.execute(
                "UPDATE accounts SET registration_status = ?, active = ?, student_rank = ?, mentor_id = ?, updated_at = ? "
                "WHERE id = ? AND kind = 'student' AND registration_status = 'pending'",
                (decision, int(decision == 'approved'), rank, mentor_id, now(), member_id),
            )
        flash(f'申请已通过，等级设为 {rank}。该学生现在可以登录。' if decision == 'approved' else '申请已拒绝。')
        return redirect(url_for(destination, _anchor='applications'), code=303)

    @app.post('/approvals/removals')
    @require_account()
    def request_removal():
        reason = request.form.get('reason', '').strip()
        target = request.form.get('member_id', '')
        if not reason or len(reason) > 500 or not target.isascii() or not target.isdecimal() or len(target) > 18:
            abort(400)
        connection = database()
        connection.execute('BEGIN IMMEDIATE')
        with connection:
            reviewer = require_reviewer(connection)
            member = member_mentor(connection, int(target))
            if not member or member['kind'] != 'student' or not member['active'] or member['registration_status'] != 'approved':
                abort(404)
            if not can_manage_member(connection, reviewer, member):
                abort(403)
            result = connection.execute(
                "INSERT INTO removal_requests (member_id, requested_by, reason, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(member_id) WHERE status = 'pending' DO NOTHING",
                (member['id'], reviewer['id'], reason, now()),
            )
        flash('已提交成员移出申请。' if result.rowcount else '该成员已有待审批的移出申请。')
        return redirect(url_for('approvals', _anchor='removals'), code=303)

    @app.post('/approvals/removals/<int:request_id>/review')
    @require_account()
    def review_removal(request_id):
        decision = request.form.get('decision')
        if decision not in ('approved', 'rejected'):
            abort(400)
        connection = database()
        connection.execute('BEGIN IMMEDIATE')
        with connection:
            reviewer = require_reviewer(connection)
            item = connection.execute(
                "SELECT member_id, requested_by FROM removal_requests WHERE id = ? AND status = 'pending'",
                (request_id,),
            ).fetchone()
            if item is None:
                flash('此申请已处理或不存在。')
                return redirect(url_for('approvals', _anchor='removals'), code=303)
            member = member_mentor(connection, item['member_id'])
            if (reviewer['kind'] != 'admin' and reviewer['id'] == item['requested_by']) or not can_manage_member(connection, reviewer, member):
                abort(403)
            if decision == 'approved':
                if has_mentees(connection, member['id']):
                    flash('该成员仍指导学生，请先更换相关学生的导师，再审批移出。')
                    return redirect(url_for('approvals', _anchor='removals'), code=303)
                connection.execute('UPDATE accounts SET active = 0 WHERE id = ?', (member['id'],))
                connection.execute('DELETE FROM auth_sessions WHERE account_id = ?', (member['id'],))
            connection.execute(
                'UPDATE removal_requests SET status = ?, reviewed_by = ?, reviewed_at = ? WHERE id = ?',
                (decision, reviewer['id'], now(), request_id),
            )
        flash('移出审批通过，账号已停用，资料仍保留。' if decision == 'approved' else '移出申请已拒绝。')
        return redirect(url_for('approvals', _anchor='removals'), code=303)

    @app.post('/admin/members/<int:member_id>/rank')
    @require_account('admin')
    def member_rank(member_id):
        rank = request.form.get('rank')
        if rank not in STUDENT_RANKS:
            abort(400)
        connection = database()
        connection.execute('BEGIN IMMEDIATE')
        with connection:
            member = connection.execute(
                "SELECT mentor_id FROM accounts WHERE id = ? AND kind = 'student' AND registration_status = 'approved'",
                (member_id,),
            ).fetchone()
            if member is None:
                abort(404)
            mentor = selected_mentor(connection, member['mentor_id'])
            valid, _senior = application_scope(connection, rank, mentor, member_id)
            if not valid:
                flash(mentor_error(rank) if not valid_mentor(mentor, rank, member_id)
                      else '该 minor 导师须先关联一位已启用的 senior 上级。')
                return redirect(url_for('admin', _anchor='accounts'), code=303)
            if has_mentees(connection, member_id, 'intern' if rank == 'minor' and mentor_rank(mentor) != 'senior' else rank):
                flash('此调级会使现有指导关系不再符合规则，请先为相关学生更换导师。')
                return redirect(url_for('admin', _anchor='accounts'), code=303)
            connection.execute('UPDATE accounts SET student_rank = ?, mentor_id = ? WHERE id = ?', (rank, mentor['id'], member_id))
        flash(f'成员等级和导师已保存，当前等级为 {rank}。')
        return redirect(url_for('admin', _anchor='accounts'), code=303)

    @app.post('/admin/members/<int:member_id>/status')
    @require_account('admin')
    def member_status(member_id):
        active = request.form.get('active')
        if active not in ('0', '1'):
            abort(400)
        if active == '0':
            flash('请到审批中心提交成员移出申请。')
            return redirect(url_for('approvals', _anchor='removals'), code=303)
        connection = database()
        connection.execute('BEGIN IMMEDIATE')
        with connection:
            result = connection.execute(
                "UPDATE accounts SET active = 1 WHERE id = ? AND kind = 'student' AND registration_status = 'approved'",
                (member_id,),
            )
            if not result.rowcount:
                abort(404)
        flash('成员账号已恢复。')
        return redirect(url_for('admin', _anchor='accounts'))

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def show_error(error):
        messages = {400: '页面可能已过期，请返回后重试。', 403: '当前账号没有访问权限。',
                    404: '没有找到此页面或成员。', 413: '提交内容过大，请缩短后重试。'}
        if error.code == 403 and request.endpoint == 'admin':
            messages[403] = '管理后台仅管理员可用，请退出学生账号后用管理账号登录。'
        return render_template('error.html', status=error.code, message=messages[error.code]), error.code

    return app
