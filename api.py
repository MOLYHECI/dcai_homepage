import hashlib
import os
import secrets
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles
from werkzeug.security import check_password_hash, generate_password_hash

from funding import init_funding
from funding_routes import register_funding
from identity import LEGACY_ID, NAME_LIMIT, PINYIN_ID, available_id, identity_base, normalize_name
from workspace_store import (
    ADMIN_PASSWORD_FILE, ADMIN_USERNAME, DEFAULT_RANK, DIRECTORY_FIELDS, LOGIN_WINDOW, MENTOR_RANKS,
    PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH, PROFILE_LIMITS, SESSION_SECONDS, STUDENT_RANKS,
    accept_password, application_scope, can_manage_member,
    can_review, change_password, connect, digest, has_mentees, init_database, member_mentor, mentor_error,
    mentor_name, mentor_rank, mentor_records, now, secret_key, split_publications, valid_mentor, validate_profile,
)


StudentRank = Literal['intern', 'minor', 'senior']
Decision = Literal['approved', 'rejected']
AccountId = Annotated[int, Field(ge=0, le=9223372036854775807)]


class Login(BaseModel):
    username: str = Field(max_length=126)
    password: str = Field(max_length=PASSWORD_MAX_LENGTH)


class Identity(BaseModel):
    name: str = Field(max_length=NAME_LIMIT)
    preferred: str = Field(default='', max_length=120)

    def verified(self):
        name = normalize_name(self.name)
        base, error = identity_base(name, self.preferred.strip().lower())
        if error:
            fail(400, error)
        return name, base


class Registration(Identity):
    requested_rank: StudentRank = DEFAULT_RANK
    mentor_username: str = Field(max_length=126)
    mentor_rank: Literal['admin', 'minor', 'senior']
    school: str = Field(default='', max_length=120)
    department: str = Field(default='', max_length=120)
    password: str = Field(max_length=PASSWORD_MAX_LENGTH)
    confirm: str = Field(max_length=PASSWORD_MAX_LENGTH)


class Profile(BaseModel):
    email: str | None = Field(default=None, max_length=254)
    school: str = Field(default='', max_length=120)
    department: str = Field(default='', max_length=120)
    internship: str = Field(default='', max_length=120)
    homepage: str = Field(default='', max_length=500)
    publications: str = Field(default='', max_length=5000)
    mentor: bool = False
    operations: bool = False


class Review(BaseModel):
    decision: Decision
    rank: StudentRank | None = None
    mentor_id: AccountId | None = None


class MemberRank(BaseModel):
    rank: StudentRank
    mentor_id: AccountId


class Removal(BaseModel):
    member_id: AccountId
    reason: str = Field(min_length=1, max_length=500)


class RemovalReview(BaseModel):
    decision: Decision


class Password(BaseModel):
    current: str = Field(max_length=PASSWORD_MAX_LENGTH)
    password: str = Field(max_length=PASSWORD_MAX_LENGTH)
    confirm: str = Field(max_length=PASSWORD_MAX_LENGTH)


def fail(status, message='当前账号没有访问权限。'):
    raise HTTPException(status, message)


def password_pair(password, confirm):
    if not accept_password(password):
        fail(400, f'密码长度须为 {PASSWORD_MIN_LENGTH}–{PASSWORD_MAX_LENGTH} 个字符。')
    if password != confirm:
        fail(400, '两次输入的密码不一致。')


def bucket_name(address, username, scope):
    return f'{scope}:account:{address}:{username}'


def rate_limit(connection, request, scope='login', username=None):
    address = request.client.host if request.client else ''
    timestamp = now()
    buckets = [(f'{scope}:ip:{address}', 12 if scope == 'register' else 50)]
    if username is not None:
        buckets.append((bucket_name(address, username, scope), 8))
    with connection:
        connection.execute('DELETE FROM login_attempts WHERE starts_at <= ?', (timestamp - LOGIN_WINDOW,))
        for key, limit in buckets:
            entry = connection.execute('SELECT attempts FROM login_attempts WHERE bucket = ?', (key,)).fetchone()
            if entry and entry['attempts'] >= limit:
                fail(429, '尝试过多，请稍后再试。')
        connection.executemany(
            'INSERT INTO login_attempts VALUES (?, ?, 1) ON CONFLICT(bucket) DO UPDATE SET attempts = attempts + 1',
            ((key, timestamp) for key, _limit in buckets),
        )


def assigned_mentor(connection, mentor_id):
    mentor = member_mentor(connection, mentor_id)
    return dict(id=mentor['id'], name=mentor_name(mentor), rank=mentor_rank(mentor)) if mentor else None


def member_json(connection, row):
    public = dict(row)
    public['assigned_mentor'] = assigned_mentor(connection, public.pop('mentor_id'))
    public['name'] = mentor_name(dict(public, kind='student'))
    public['papers'] = list(split_publications(public.pop('publications')))
    return public


def session_account(connection, state):
    token = state.get('auth')
    if not isinstance(token, str):
        return None
    return connection.execute(
        'SELECT accounts.* FROM auth_sessions JOIN accounts ON accounts.id = auth_sessions.account_id '
        'WHERE token_hash = ? AND expires_at > ? AND active = 1 AND registration_status = ?',
        (digest(token), now(), 'approved'),
    ).fetchone()


def account_json(account):
    if account is None:
        return None
    return dict(id=account['id'], username=account['username'], name=mentor_name(account),
                kind=account['kind'], rank=mentor_rank(account), pinyin_ready=bool(account['pinyin_ready']),
                can_review=can_review(account))


def candidate_json(row, include_username=False):
    item = dict(id=row['id'], name=mentor_name(row), rank=mentor_rank(row))
    if include_username:
        item['username'] = row['username']
    return item


def create_app(instance_path=None, *, demo=None, frontend_path=None):
    instance = Path(instance_path or os.environ.get('OPENDCAI_INSTANCE', Path(__file__).with_name('instance'))).resolve()
    database_path = instance / 'workspace.sqlite3'
    frontend = Path(frontend_path or Path(__file__).parent / 'frontend' / 'dist')
    demo = os.environ.get('OPENDCAI_DEMO') == '1' if demo is None else demo
    cookie = 'opendcai_http_test' if demo else 'opendcai_session'
    secure = os.environ.get('OPENDCAI_HTTPS') == '1'
    hosts = os.environ.get('OPENDCAI_HOSTS', '127.0.0.1,localhost').split(',')

    @asynccontextmanager
    async def lifecycle(app):
        instance.mkdir(mode=0o700, parents=True, exist_ok=True)
        app.state.signer = URLSafeTimedSerializer(secret_key(instance), salt='cookie-session',
                                                  signer_kwargs={'key_derivation': 'hmac', 'digest_method': hashlib.sha1})
        app.state.dummy_hash = generate_password_hash(secrets.token_hex(24))
        with closing(connect(database_path)) as database:
            init_database(database, journal_mode=os.environ.get('OPENDCAI_SQLITE_JOURNAL', 'DELETE'))
            init_funding(database)
        yield

    app = FastAPI(title='OpenDCAI', lifespan=lifecycle, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[host.strip() for host in hosts if host.strip()])

    @app.middleware('http')
    async def response_policy(request, next_handler):
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            size = request.headers.get('content-length', '')
            if not size.isascii() or not size.isdecimal() or len(size) > 7:
                response = JSONResponse({'detail': '请求缺少有效的长度。'}, status_code=411)
            elif int(size) > (1_400_000 if request.url.path.startswith('/api/funding/requests/') and
                              request.url.path.endswith('/attachments') else 32 * 1024):
                response = JSONResponse({'detail': '提交内容过大。'}, status_code=413)
            else:
                response = await next_handler(request)
        else:
            response = await next_handler(request)
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Robots-Tag'] = 'noindex, nofollow'
        if not request.url.path.startswith('/assets/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, _error):
        return JSONResponse({'detail': '请核对表单内容和长度限制后再试。'}, status_code=400)

    def db():
        with closing(connect(database_path)) as connection:
            yield connection

    def cookie_state(request):
        try:
            state = app.state.signer.loads(request.cookies.get(cookie, ''), max_age=SESSION_SECONDS)
            return state if isinstance(state, dict) else {}
        except BadSignature:
            return {}

    def check_csrf(request):
        state = cookie_state(request)
        expected = state.get('csrf')
        supplied = request.headers.get('x-csrf-token', '')
        if not isinstance(expected, str) or not supplied or not secrets.compare_digest(expected.encode(), supplied.encode()):
            fail(400, '页面可能已过期，请刷新后再试。')
        return state

    def issue_cookie(response, account=None, auth=None, csrf=None):
        state = {'csrf': csrf or secrets.token_urlsafe(32), '_permanent': True}
        if auth:
            state['auth'] = auth
        response.set_cookie(cookie, app.state.signer.dumps(state), max_age=SESSION_SECONDS,
                            httponly=True, secure=secure, samesite='lax')
        return dict(account=account_json(account), csrf=state['csrf'], demo=demo)

    def account_for(request, connection, *, kind=None, approval=False, identity=False, fresh=False):
        state = check_csrf(request) if request.method != 'GET' else cookie_state(request)
        if fresh:
            connection.execute('BEGIN IMMEDIATE')
        account = session_account(connection, state)
        if not account:
            fail(401, '请先登录。')
        if (kind and account['kind'] != kind) or (approval and not can_review(account)):
            fail(403)
        if account['kind'] == 'student' and not account['pinyin_ready'] and not identity:
            fail(403, '请先补充中文姓名。')
        return account

    @app.get('/api/session')
    def session_info(request: Request, response: Response, connection=Depends(db)):
        state = cookie_state(request)
        account = session_account(connection, state)
        return issue_cookie(response, account, state.get('auth') if account else None, state.get('csrf'))

    @app.post('/api/login')
    def login(data: Login, request: Request, response: Response, connection=Depends(db)):
        state = check_csrf(request)
        username = data.username.strip().lower()
        valid = PINYIN_ID.fullmatch(username) or LEGACY_ID.fullmatch(username)
        rate_limit(connection, request, username=username if valid else '')
        account = connection.execute('SELECT * FROM accounts WHERE username = ?', (username,)).fetchone() if valid else None
        existing_hash = account['password_hash'] if account else app.state.dummy_hash
        if not accept_password(data.password) or not check_password_hash(existing_hash, data.password) or not account:
            fail(401, '登录 ID 或密码不正确，或账号已停用。')
        if account['registration_status'] == 'pending':
            fail(403, '你的注册申请正在等待审批，通过后即可登录。')
        if account['registration_status'] == 'rejected':
            fail(403, '你的注册申请未通过。如有疑问，请联系课题组管理员。')
        token = secrets.token_urlsafe(32)
        with connection:
            result = connection.execute(
                'INSERT INTO auth_sessions SELECT ?, id, ? FROM accounts '
                "WHERE id = ? AND active = 1 AND registration_status = 'approved' AND password_hash = ?",
                (digest(token), now() + SESSION_SECONDS, account['id'], existing_hash),
            )
            if not result.rowcount:
                fail(401, '登录 ID 或密码不正确，或账号已停用。')
            connection.execute('DELETE FROM auth_sessions WHERE expires_at <= ? OR token_hash = ?',
                               (now(), digest(state.get('auth', ''))))
            address = request.client.host if request.client else ''
            connection.execute('DELETE FROM login_attempts WHERE bucket = ?', (bucket_name(address, username, 'login'),))
        return issue_cookie(response, account, token)

    @app.post('/api/logout')
    def logout(request: Request, response: Response, connection=Depends(db)):
        state = check_csrf(request)
        if state.get('auth'):
            with connection:
                connection.execute('DELETE FROM auth_sessions WHERE token_hash = ?', (digest(state['auth']),))
        return issue_cookie(response)

    @app.post('/api/register', status_code=201)
    def register(data: Registration, request: Request, connection=Depends(db)):
        check_csrf(request)
        if session_account(connection, cookie_state(request)):
            fail(409, '请先退出当前账号。')
        name, base = data.verified()
        password_pair(data.password, data.confirm)
        username = data.mentor_username.strip().lower()
        if not (PINYIN_ID.fullmatch(username) or LEGACY_ID.fullmatch(username)):
            fail(400, '请填写导师的登录 ID。')
        rate_limit(connection, request, scope='register')
        password_hash = generate_password_hash(data.password)
        connection.execute('BEGIN IMMEDIATE')
        with connection:
            mentor = mentor_records(connection, 'WHERE username = ?', (username,)).fetchone()
            if not valid_mentor(mentor, data.requested_rank) or mentor_rank(mentor) != data.mentor_rank:
                fail(400, '导师账号或职级不匹配，请向导师核对。')
            login_id = available_id(connection, base, ADMIN_USERNAME)
            connection.execute(
                'INSERT INTO accounts (username, password_hash, kind, active, registration_status, name, student_rank, mentor_id, '
                "pinyin_ready, school, department, updated_at) VALUES (?, ?, 'student', 0, 'pending', ?, ?, ?, 1, ?, ?, ?)",
                (login_id, password_hash, name, data.requested_rank, mentor['id'], data.school.strip(), data.department.strip(), now()),
            )
        return dict(username=login_id, message='申请已提交，等待审批。')

    @app.put('/api/account/name')
    def set_identity(data: Identity, request: Request, connection=Depends(db)):
        name, base = data.verified()
        account = account_for(request, connection, kind='student', identity=True, fresh=True)
        with connection:
            if account['pinyin_ready']:
                fail(409, '姓名已设置。')
            username = base if account['username'] == base else available_id(connection, base, ADMIN_USERNAME)
            connection.execute('UPDATE accounts SET username = ?, name = ?, pinyin_ready = 1, updated_at = ? WHERE id = ?',
                               (username, name, now(), account['id']))
        return dict(username=username, message=f'姓名已保存。下次请使用 {username} 登录。')

    @app.get('/api/members')
    def directory(request: Request, q: str = '', rank: str = '', role: str = '', connection=Depends(db)):
        account_for(request, connection)
        rows = connection.execute(
            f"SELECT {DIRECTORY_FIELDS} FROM accounts WHERE kind = 'student' AND registration_status = 'approved' "
            "AND active = 1 AND pinyin_ready = 1 ORDER BY name, id"
        ).fetchall()
        query = q[:120].strip().casefold()
        visible = [row for row in rows if (rank not in STUDENT_RANKS or row['student_rank'] == rank)
                   and (role not in ('mentor', 'operations') or row[role])
                   and (not query or any(query in row[field].casefold() for field in ('name', 'school', 'department', 'internship')))]
        cards = [dict(id=row['id'], name=row['name'], school=row['school'], department=row['department'],
                      student_rank=row['student_rank'], mentor=row['mentor'], operations=row['operations'],
                      publication_count=sum(1 for _paper in split_publications(row['publications']))) for row in visible]
        return dict(members=cards, counts=dict(total=len(rows), mentor=sum(row['mentor'] for row in rows),
                                               operations=sum(row['operations'] for row in rows)))

    @app.get('/api/members/{member_id}')
    def detail(member_id: AccountId, request: Request, connection=Depends(db)):
        account = account_for(request, connection)
        member = connection.execute(
            f"SELECT {DIRECTORY_FIELDS} FROM accounts WHERE id = ? AND kind = 'student' AND registration_status = 'approved' "
            'AND ((active = 1 AND pinyin_ready = 1) OR ?)', (member_id, account['kind'] == 'admin'),
        ).fetchone()
        if not member:
            fail(404, '未找到此成员。')
        return member_json(connection, member)

    @app.get('/api/profile')
    def profile(request: Request, connection=Depends(db)):
        account = account_for(request, connection)
        contact = connection.execute('SELECT email FROM funding_contacts WHERE account_id=?', (account['id'],)).fetchone()
        email = contact['email'] if contact else ''
        if account['kind'] == 'admin':
            return dict(email=email)
        return dict(**{field: account[field] for field in PROFILE_LIMITS}, email=email, mentor=bool(account['mentor']),
                    operations=bool(account['operations']), assigned_mentor=assigned_mentor(connection, account['mentor_id']))

    @app.put('/api/profile')
    def update_profile(data: Profile, request: Request, connection=Depends(db)):
        account = account_for(request, connection, fresh=True)
        edit_fields = account['kind'] == 'student' and data.model_fields_set != {'email'}
        values = data.model_dump(exclude={'email'})
        if edit_fields:
            values.update({field: values[field].strip() for field in PROFILE_LIMITS})
            if error := validate_profile(values):
                fail(400, error)
        email = data.email.strip() if data.email is not None else None
        if email and (email.count('@') != 1 or not all(email.split('@'))
                      or any(char.isspace() or ord(char) < 33 or char in '<>,;' for char in email)):
            fail(400, '请输入有效的邮箱地址。')
        with connection:
            if edit_fields:
                connection.execute(
                    'UPDATE accounts SET school=:school, department=:department, internship=:internship, '
                    'homepage=:homepage, publications=:publications, mentor=:mentor, operations=:operations, '
                    'updated_at=:timestamp WHERE id=:account_id',
                    dict(values, timestamp=now(), account_id=account['id']),
                )
            if email is not None:
                connection.execute(
                    'INSERT INTO funding_contacts (account_id,email) VALUES (?,?) '
                    'ON CONFLICT(account_id) DO UPDATE SET email=excluded.email',
                    (account['id'], email),
                )
        return dict(message='资料已保存。', member_id=account['id'])

    @app.get('/api/approvals')
    def approvals(request: Request, connection=Depends(db)):
        reviewer = account_for(request, connection, approval=True)
        admin = reviewer['kind'] == 'admin'
        roster = mentor_records(connection, "WHERE registration_status = 'approved' AND active = 1 ORDER BY name, id").fetchall()
        lookup = {member['id']: member for member in roster}
        applications = []
        pending = connection.execute(
            "SELECT id, username, name, school, department, updated_at, student_rank, mentor_id FROM accounts "
            "WHERE kind = 'student' AND registration_status = 'pending' ORDER BY updated_at, id"
        )
        for row in pending:
            mentor = lookup.get(row['mentor_id'])
            valid, senior = application_scope(connection, row['student_rank'], mentor, row['id'])
            if admin or (valid and (senior is None or senior['id'] == reviewer['id'])):
                applications.append(dict(row, assigned_mentor=candidate_json(mentor) if mentor else None,
                                         assigned_senior=candidate_json(senior) if senior else None, routing_valid=valid))
        candidates = {member['id']: member for member in roster if member['kind'] == 'student'
                      and can_manage_member(connection, reviewer, member)}
        removals = []
        pending_removals = connection.execute(
            "SELECT removal_requests.*, requester.name AS requester_name, requester.kind AS requester_kind "
            "FROM removal_requests LEFT JOIN accounts AS requester ON requester.id = removal_requests.requested_by "
            "WHERE removal_requests.status = 'pending' ORDER BY removal_requests.created_at, removal_requests.id"
        )
        for item in pending_removals:
            member = candidates.get(item['member_id'])
            if member:
                removals.append(dict(id=item['id'], member=candidate_json(member), reason=item['reason'],
                                     requester=ADMIN_USERNAME if item['requester_kind'] == 'admin' else item['requester_name'],
                                     can_decide=admin or item['requested_by'] != reviewer['id']))
        awaiting = {item['member']['id'] for item in removals}
        mentors = [candidate_json(member, include_username=True) for member in roster
                   if valid_mentor(member, 'intern') or valid_mentor(member, 'senior')] if admin else []
        return dict(applications=applications, removals=removals, mentors=mentors,
                    removal_candidates=[candidate_json(member) for member_id, member in candidates.items() if member_id not in awaiting])

    @app.post('/api/approvals/applications/{member_id}')
    def review_application(member_id: AccountId, data: Review, request: Request, connection=Depends(db)):
        reviewer = account_for(request, connection, approval=True, fresh=True)
        admin = reviewer['kind'] == 'admin'
        with connection:
            if not admin and data.decision != 'approved':
                fail(403)
            application = member_mentor(connection, member_id)
            if not application or application['kind'] != 'student' or application['registration_status'] != 'pending':
                fail(409, '此申请已处理或不存在。')
            rank, mentor_id = application['student_rank'], application['mentor_id']
            approved = data.decision == 'approved'
            if approved:
                if admin:
                    rank = data.rank or rank
                    mentor_id = data.mentor_id if data.mentor_id is not None else mentor_id
                mentor = member_mentor(connection, mentor_id)
                valid, senior = application_scope(connection, rank, mentor, member_id)
                if not admin and (not valid or (senior and senior['id'] != reviewer['id'])):
                    fail(403)
                if not valid:
                    fail(400, '该 minor 导师须先关联一位已启用的 senior 上级。'
                         if valid_mentor(mentor, rank, member_id) else mentor_error(rank))
            connection.execute(
                'UPDATE accounts SET registration_status = ?, active = ?, student_rank = ?, mentor_id = ?, updated_at = ? WHERE id = ?',
                (data.decision, int(approved), rank, mentor_id, now(), member_id),
            )
        return dict(message='入组审批通过。' if approved else '申请已拒绝。')

    @app.post('/api/approvals/removals', status_code=201)
    def request_removal(data: Removal, request: Request, connection=Depends(db)):
        reason = data.reason.strip()
        if not reason:
            fail(400, '请填写移出原因。')
        reviewer = account_for(request, connection, approval=True, fresh=True)
        with connection:
            member = member_mentor(connection, data.member_id)
            if not member or member['kind'] != 'student' or not member['active'] or member['registration_status'] != 'approved':
                fail(404, '未找到可移出的成员。')
            if not can_manage_member(connection, reviewer, member):
                fail(403)
            result = connection.execute(
                'INSERT INTO removal_requests (member_id, requested_by, reason, created_at) VALUES (?, ?, ?, ?) '
                "ON CONFLICT(member_id) WHERE status = 'pending' DO NOTHING",
                (member['id'], reviewer['id'], reason, now()),
            )
            if not result.rowcount:
                fail(409, '该成员已有待审批的移出申请。')
        return dict(message='已提交成员移出申请。')

    @app.post('/api/approvals/removals/{request_id}')
    def review_removal(request_id: AccountId, data: RemovalReview, request: Request, connection=Depends(db)):
        reviewer = account_for(request, connection, approval=True, fresh=True)
        with connection:
            item = connection.execute(
                "SELECT member_id, requested_by FROM removal_requests WHERE id = ? AND status = 'pending'", (request_id,),
            ).fetchone()
            if not item:
                fail(409, '此申请已处理或不存在。')
            member = member_mentor(connection, item['member_id'])
            if not member or (reviewer['kind'] != 'admin' and reviewer['id'] == item['requested_by']) or not can_manage_member(connection, reviewer, member):
                fail(403)
            if data.decision == 'approved':
                if has_mentees(connection, member['id']):
                    fail(409, '该成员仍指导学生，请先更换相关学生的导师。')
                connection.execute('UPDATE accounts SET active = 0 WHERE id = ?', (member['id'],))
                connection.execute('DELETE FROM auth_sessions WHERE account_id = ?', (member['id'],))
            connection.execute('UPDATE removal_requests SET status = ?, reviewed_by = ?, reviewed_at = ? WHERE id = ?',
                               (data.decision, reviewer['id'], now(), request_id))
        return dict(message='移出审批通过，账号已停用。' if data.decision == 'approved' else '移出申请已拒绝。')

    @app.get('/api/admin/members')
    def admin_members(request: Request, connection=Depends(db)):
        account_for(request, connection, kind='admin')
        members = connection.execute(
            "SELECT id, username, name, school, active, pinyin_ready, student_rank, mentor_id FROM accounts "
            "WHERE kind = 'student' AND registration_status = 'approved' ORDER BY active DESC, name, id"
        )
        return dict(members=[dict(row, name=mentor_name(dict(row, kind='student'))) for row in members])

    @app.put('/api/admin/members/{member_id}/rank')
    def member_rank(member_id: AccountId, data: MemberRank, request: Request, connection=Depends(db)):
        account_for(request, connection, kind='admin', fresh=True)
        with connection:
            member = member_mentor(connection, member_id)
            if not member or member['kind'] != 'student' or member['registration_status'] != 'approved':
                fail(404, '未找到学生账号。')
            mentor = member_mentor(connection, data.mentor_id)
            valid, _senior = application_scope(connection, data.rank, mentor, member_id)
            if not valid:
                fail(400, '该 minor 导师须先关联一位已启用的 senior 上级。'
                     if valid_mentor(mentor, data.rank, member_id) else mentor_error(data.rank))
            new_rank = 'intern' if data.rank == 'minor' and mentor_rank(mentor) != 'senior' else data.rank
            if has_mentees(connection, member_id, new_rank):
                fail(409, '请先为相关学生更换导师。')
            connection.execute('UPDATE accounts SET student_rank = ?, mentor_id = ? WHERE id = ?',
                               (data.rank, mentor['id'], member_id))
        return dict(message='成员等级和导师已保存。')

    @app.post('/api/admin/members/{member_id}/restore')
    def restore(member_id: AccountId, request: Request, connection=Depends(db)):
        account_for(request, connection, kind='admin', fresh=True)
        with connection:
            result = connection.execute(
                "UPDATE accounts SET active = 1 WHERE id = ? AND kind = 'student' AND registration_status = 'approved'",
                (member_id,),
            )
            if not result.rowcount:
                fail(404, '未找到学生账号。')
        return dict(message='成员账号已恢复。')

    @app.put('/api/admin/password')
    def admin_password(data: Password, request: Request, response: Response, connection=Depends(db)):
        account = account_for(request, connection, kind='admin')
        password_pair(data.password, data.confirm)
        if data.password == data.current:
            fail(400, '新密码不能与当前密码相同。')
        rate_limit(connection, request, scope='password', username=ADMIN_USERNAME)
        old_hash = account['password_hash']
        if not check_password_hash(old_hash, data.current):
            fail(400, '当前密码不正确。')
        new_hash = generate_password_hash(data.password)
        account_for(request, connection, kind='admin', fresh=True)
        with connection:
            if not change_password(connection, account['id'], new_hash, previous=old_hash):
                fail(409, '密码已更新，请重新登录。')
        (instance / ADMIN_PASSWORD_FILE).unlink(missing_ok=True)
        return issue_cookie(response)

    register_funding(app, db, account_for)
    app.mount('/assets', StaticFiles(directory=frontend / 'assets', check_dir=False), name='assets')

    @app.get('/')
    @app.get('/login')
    @app.get('/register')
    @app.get('/profile')
    @app.get('/account/name')
    @app.get('/members/{member_id}')
    @app.get('/approvals')
    @app.get('/admin')
    @app.get('/admin/password')
    @app.get('/funding')
    @app.get('/funding/{section}')
    @app.get('/funding/{section}/{object_id}')
    def web():
        return FileResponse(frontend / 'index.html')

    return app
