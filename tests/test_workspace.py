import re
import tempfile
import unittest
from pathlib import Path

from werkzeug.security import generate_password_hash

from app import ADMIN_PASSWORD_FILE, ADMIN_USERNAME, create_app, database, now


PASSWORD = 'a-test-password-only-42'
MINIMUM_PASSWORD = '246810'
FIRST_NAME = '组员甲'
FIRST_ID = 'zuyuanjia'
SECOND_NAME = '组员乙'


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.initial_password = Path(folder.name) / ADMIN_PASSWORD_FILE
        self.app = create_app({'TESTING': True, 'SECRET_KEY': 'only-for-tests',
                               'DATABASE': Path(folder.name) / 'test.sqlite3'})
        self.runner = self.app.test_cli_runner()
        self.assertEqual(self.runner.invoke(args=['init-db']).exit_code, 0)

    def post(self, client, path, data, form=None):
        source = client.get(form or path)
        self.assertEqual(source.status_code, 200)
        csrf = re.search(r'name="csrf" value="([\w-]+)"', source.get_data(as_text=True)).group(1)
        return client.post(path, data=dict(data, csrf=csrf))

    def provision_admin(self, with_mentor=True):
        result = self.runner.invoke(args=['provision-admin'])
        self.assertEqual(result.exit_code, 0, result.output)
        client = self.app.test_client()
        self.admin_secret = self.initial_password.read_text().strip()
        self.assertNotIn(self.admin_secret, result.output)
        self.assertEqual(self.initial_password.stat().st_mode & 0o777, 0o600)
        response = self.login(client, ADMIN_USERNAME, self.admin_secret)
        self.assertEqual(response.location, '/admin')
        if with_mentor:
            with self.app.app_context():
                connection = database()
                with connection:
                    connection.execute(
                        "INSERT INTO accounts (id, username, password_hash, kind, name, student_rank, mentor_id, pinyin_ready, updated_at) "
                        "SELECT 0, 'ceshidaoshi', password_hash, 'student', '测试导师', 'senior', id, 1, ? FROM accounts WHERE username = ?",
                        (now(), ADMIN_USERNAME),
                    )
        return client

    def register(self, name=FIRST_NAME, preferred='', **fields):
        client = self.app.test_client()
        fields.setdefault('mentor_username', 'ceshidaoshi')
        fields.setdefault('mentor_rank', 'senior')
        fields.setdefault('password', PASSWORD)
        fields.setdefault('confirm', fields['password'])
        response = self.post(client, '/register', dict(fields, preferred=preferred, name=name))
        return client, response

    def review(self, admin, member_id, decision):
        return self.post(admin, f'/admin/applications/{member_id}/review', {'decision': decision}, form='/admin')

    def removal(self, reviewer, member_id):
        return self.post(reviewer, '/approvals/removals', {'member_id': str(member_id), 'reason': '测试移出申请'}, form='/approvals')

    def review_removal(self, reviewer, request_id, decision='approved'):
        return self.post(reviewer, f'/approvals/removals/{request_id}/review', {'decision': decision}, form='/approvals')

    def approved_student(self, admin, member_id=2, name=FIRST_NAME, username=FIRST_ID, preferred=''):
        student, application = self.register(name, preferred)
        self.assertEqual(application.status_code, 303)
        self.assertEqual(self.review(admin, member_id, 'approved').location, '/admin#applications')
        self.assertEqual(self.login(student, username).location, '/')
        return student

    def login(self, client, username, password=PASSWORD):
        return self.post(client, '/login', {'username': username, 'password': password})

    def test_admin_is_preprovisioned_and_registration_waits_for_approval(self):
        anonymous = self.app.test_client()
        for private_url in ('/', '/members/2', '/admin', '/admin/password', '/profile', '/account/name'):
            self.assertEqual(anonymous.get(private_url).location, '/login')
        admin = self.provision_admin()
        self.assertEqual(self.runner.invoke(args=['provision-admin']).exit_code, 0)
        self.assertEqual(self.initial_password.read_text().strip(), self.admin_secret)
        self.assertEqual(anonymous.get('/admin/activate').status_code, 404)
        form = anonymous.get('/register').get_data(as_text=True)
        self.assertNotIn('name="code"', form)
        self.assertIn('minlength="6"', form)
        self.assertEqual(self.register(password=MINIMUM_PASSWORD[:-1])[1].status_code, 400)
        self.assertEqual(self.register('English name')[1].status_code, 400)
        self.assertEqual(self.register(FIRST_NAME, 'unrelated')[1].status_code, 400)
        self.assertEqual(self.register(school='甲' * 121)[1].status_code, 400)
        student, signup = self.register(school='测试大学', department='计算机学院', kind='admin',
                                        active='1', registration_status='approved', password=MINIMUM_PASSWORD)
        self.assertEqual(signup.status_code, 303)
        self.assertEqual(signup.location, '/login')
        self.assertIn(FIRST_ID, student.get('/login').get_data(as_text=True))
        self.assertEqual(student.get('/profile').location, '/login')
        self.assertEqual(self.login(student, FIRST_ID, 'incorrect-test-password').status_code, 401)
        waiting = self.login(student, FIRST_ID, MINIMUM_PASSWORD)
        self.assertEqual(waiting.status_code, 403)
        self.assertIn('等待审批', waiting.get_data(as_text=True))
        self.assertNotIn(FIRST_NAME, admin.get('/').get_data(as_text=True))
        self.assertEqual(admin.get('/members/2').status_code, 404)
        dashboard = admin.get('/admin').get_data(as_text=True)
        self.assertIn('计算机学院', dashboard)
        self.assertIn('待审批申请', dashboard)
        self.assertNotIn('邀请码', dashboard)
        self.assertEqual(self.post(admin, '/admin/members/2/status', {'active': '1'}, form='/admin').status_code, 404)
        self.assertEqual(admin.post('/admin/applications/2/review', data={'decision': 'approved'}).status_code, 400)
        self.assertEqual(self.review(admin, 2, 'approved').status_code, 303)
        self.assertEqual(self.login(student, FIRST_ID, MINIMUM_PASSWORD).location, '/')
        self.assertIn('测试大学', student.get('/profile').get_data(as_text=True))
        self.assertEqual(student.get('/admin').status_code, 403)
        self.assertEqual(student.get('/admin/password').status_code, 403)
        self.assertEqual(self.post(student, '/admin/applications/2/review', {'decision': 'rejected'}, form='/profile').status_code, 403)
        self.assertEqual(self.post(admin, '/admin/invites', {'note': 'removed'}, form='/admin').status_code, 404)
        self.assertEqual(self.login(self.app.test_client(), ADMIN_USERNAME, self.admin_secret).location, '/admin')

    def test_rejected_application_does_not_allow_login_or_enter_directory(self):
        admin = self.provision_admin()
        peer = self.approved_student(admin)
        rejected, _ = self.register(SECOND_NAME)
        self.assertNotIn(SECOND_NAME, peer.get('/').get_data(as_text=True))
        self.assertEqual(peer.get('/members/3').status_code, 404)
        self.assertEqual(self.review(admin, 3, 'rejected').status_code, 303)
        self.assertEqual(self.review(admin, 3, 'approved').status_code, 303)
        self.assertIn('已处理或不存在', admin.get('/admin').get_data(as_text=True))
        self.assertEqual(self.post(admin, '/admin/members/3/status', {'active': '1'}, form='/admin').status_code, 404)
        response = self.login(rejected, 'zuyuanyi')
        self.assertEqual(response.status_code, 403)
        self.assertIn('注册申请未通过', response.get_data(as_text=True))
        self.assertEqual(rejected.get('/').location, '/login')
        self.assertEqual(peer.get('/members/3').status_code, 404)

    def test_student_rank_assignment_and_filter_do_not_grant_permissions(self):
        admin = self.provision_admin()
        self.assertIn('rank-admin">admin', admin.get('/admin').get_data(as_text=True))
        first, _ = self.register(rank='admin', student_rank='senior')
        self.assertEqual(self.post(admin, '/admin/applications/2/review', {
            'decision': 'approved', 'rank': 'admin',
        }, form='/admin').status_code, 400)
        self.assertEqual(self.post(admin, '/admin/applications/2/review', {
            'decision': 'approved', 'rank': 'senior', 'mentor_id': '1',
        }, form='/admin').status_code, 303)
        self.assertEqual(self.login(first, FIRST_ID).location, '/')
        self.assertIn('rank-senior">senior', first.get('/profile').get_data(as_text=True))
        second = self.approved_student(admin, 3, SECOND_NAME, 'zuyuanyi')
        self.assertIn('rank-intern">intern', second.get('/profile').get_data(as_text=True))
        self.assertEqual(first.get('/admin').status_code, 403)
        self.assertEqual(self.post(first, '/admin/members/2/rank', {'rank': 'minor'}, form='/profile').status_code, 403)
        self.assertEqual(self.post(first, '/profile', {'school': '测试大学', 'student_rank': 'minor'}).status_code, 302)
        self.assertIn('rank-senior">senior', second.get('/members/2').get_data(as_text=True))
        self.assertEqual(self.post(admin, '/admin/members/1/rank', {'rank': 'intern'}, form='/admin').status_code, 404)
        self.assertEqual(self.post(admin, '/admin/members/2/rank', {'rank': 'admin'}, form='/admin').status_code, 400)
        self.assertEqual(self.post(admin, '/admin/members/2/rank', {'rank': 'minor'}, form='/admin').location, '/admin#accounts')
        filtered = second.get('/?rank=minor').get_data(as_text=True)
        self.assertIn(FIRST_NAME, filtered)
        self.assertIn('rank-minor">minor', filtered)
        self.assertNotIn('href="/members/3"', filtered)
        self.assertEqual(first.get('/admin').status_code, 403)

    def test_mentor_rules_apply_to_registration_approval_and_account_changes(self):
        admin = self.provision_admin(with_mentor=False)
        self.assertEqual(self.register(mentor_username='')[1].status_code, 400)
        self.assertEqual(self.register(mentor_username=ADMIN_USERNAME)[1].status_code, 400)
        self.assertEqual(self.register(requested_rank='admin', mentor_username=ADMIN_USERNAME)[1].status_code, 400)
        senior, signup = self.register(requested_rank='senior', mentor_username=ADMIN_USERNAME.upper(), mentor_rank='admin')
        self.assertEqual(signup.status_code, 303)
        self.assertEqual(self.register(SECOND_NAME, mentor_username=FIRST_ID)[1].status_code, 400)
        self.assertEqual(self.review(admin, 2, 'approved').status_code, 303)
        self.assertEqual(self.login(senior, FIRST_ID).location, '/')
        self.assertIn(f'{ADMIN_USERNAME} · admin', senior.get('/profile').get_data(as_text=True))
        self.assertEqual(self.register(SECOND_NAME, requested_rank='senior', mentor_username=FIRST_ID)[1].status_code, 400)
        minor, signup = self.register(SECOND_NAME, requested_rank='minor', mentor_username=FIRST_ID)
        self.assertEqual(signup.status_code, 303)
        self.post(admin, '/admin/applications/3/review', {'decision': 'approved', 'rank': 'minor', 'mentor_id': '3'}, form='/admin')
        self.assertEqual(self.login(minor, 'zuyuanyi').status_code, 403)
        self.assertEqual(self.review(admin, 3, 'approved').status_code, 303)
        self.assertEqual(self.login(minor, 'zuyuanyi').location, '/')
        self.assertIn(f'{FIRST_NAME} · senior', minor.get('/profile').get_data(as_text=True))
        intern, signup = self.register('组员丙', mentor_username='zuyuanyi', mentor_rank='minor')
        self.assertEqual(signup.status_code, 303)
        self.assertEqual(self.review(admin, 4, 'approved').status_code, 303)
        self.assertEqual(self.login(intern, 'zuyuanbing').location, '/')
        self.assertIn(f'{SECOND_NAME} · minor', intern.get('/profile').get_data(as_text=True))
        self.assertEqual(self.register('组员丁', mentor_username='zuyuanbing')[1].status_code, 400)

        self.post(admin, '/admin/members/3/rank', {'rank': 'intern', 'mentor_id': '2'}, form='/admin')
        self.assertIn('请先为相关学生更换导师', admin.get('/admin').get_data(as_text=True))
        self.assertEqual(self.removal(admin, 3).location, '/approvals#removals')
        self.assertEqual(self.review_removal(admin, 1).location, '/approvals#removals')
        self.assertEqual(minor.get('/profile').status_code, 200)
        self.assertIn(f'{SECOND_NAME} · minor', intern.get('/profile').get_data(as_text=True))
        self.post(admin, '/admin/members/4/rank', {'rank': 'intern', 'mentor_id': '2'}, form='/admin')
        self.assertIn(f'{FIRST_NAME} · senior', intern.get('/profile').get_data(as_text=True))
        self.assertEqual(self.review_removal(admin, 1).location, '/approvals#removals')
        self.assertEqual(minor.get('/profile').location, '/login')
        self.assertEqual(self.register('组员丁', mentor_username='zuyuanyi', mentor_rank='minor')[1].status_code, 400)
        self.post(intern, '/profile', {'mentor_id': '1'}, form='/profile')
        self.assertIn(f'{FIRST_NAME} · senior', intern.get('/profile').get_data(as_text=True))

    def test_profile_is_visible_to_members_and_updated_by_owner_only(self):
        admin = self.provision_admin()
        first = self.approved_student(admin)
        second = self.approved_student(admin, 3, SECOND_NAME, 'zuyuanyi')
        profile = {'name': '不能修改中文名', 'school': '测试大学', 'department': '计算机学院', 'internship': '测试实验室',
                   'homepage': 'https://example.com/me', 'publications': 'Paper One | https://example.com/one\nPaper Two',
                   'mentor': 'on', 'operations': 'on', 'account_id': '3', 'kind': 'admin'}
        self.assertEqual(self.post(first, '/profile', profile).location, '/members/2')
        for client in (second, admin):
            response = client.get('/members/2')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            detail = response.get_data(as_text=True)
            self.assertNotIn(FIRST_ID, detail)
            self.assertIn(FIRST_NAME, detail)
            for field in ('测试大学', '计算机学院', '测试实验室', 'https://example.com/me', 'Paper One', 'Paper Two', 'Mentor', '运维'):
                self.assertIn(field, detail)
        self.assertEqual(first.get('/admin').status_code, 403)
        self.assertNotIn('测试大学', self.app.test_client().get('/members/2').get_data(as_text=True))
        directory = second.get('/', query_string={'q': '计算机', 'role': 'mentor'}).get_data(as_text=True)
        self.assertIn(FIRST_NAME, directory)
        self.assertNotIn(FIRST_ID, directory)
        self.assertNotIn('href="/members/3"', directory)
        self.assertEqual(self.post(second, '/profile', {'school': '另一所学校', 'username': FIRST_ID}).location, '/members/3')
        self.assertIn('测试大学', second.get('/members/2').get_data(as_text=True))

    def test_disabling_approved_student_still_revokes_access(self):
        admin = self.provision_admin()
        target = self.approved_student(admin)
        peer = self.approved_student(admin, 3, SECOND_NAME, 'zuyuanyi')
        saved_cookie = target.get_cookie('opendcai_session').value
        self.assertEqual(self.removal(admin, 2).status_code, 303)
        self.assertEqual(self.review_removal(admin, 1).status_code, 303)
        self.assertEqual(peer.get('/members/2').status_code, 404)
        self.assertEqual(admin.get('/members/2').status_code, 200)
        self.assertEqual(target.get('/profile').location, '/login')
        self.assertEqual(self.login(target, FIRST_ID).status_code, 401)
        self.assertEqual(self.post(admin, '/admin/members/2/status', {'active': '1'}, form='/admin').status_code, 302)
        target.set_cookie('opendcai_session', saved_cookie)
        self.assertEqual(target.get('/profile').location, '/login')
        self.assertEqual(self.login(target, FIRST_ID).location, '/')

    def test_senior_approval_center_scopes_intern_and_removal_requests(self):
        admin = self.provision_admin(with_mentor=False)
        senior, signup = self.register(requested_rank='senior', mentor_rank='admin', mentor_username=ADMIN_USERNAME)
        self.assertEqual(signup.status_code, 303)
        self.assertEqual(self.review(admin, 2, 'approved').status_code, 303)
        self.assertEqual(self.login(senior, FIRST_ID).location, '/')
        other, signup = self.register(SECOND_NAME, requested_rank='senior', mentor_rank='admin', mentor_username=ADMIN_USERNAME)
        self.assertEqual(signup.status_code, 303)
        endpoint = '/admin/applications/3/review'
        self.assertEqual(self.post(senior, endpoint, {'decision': 'approved'}, form='/approvals').location, '/approvals#applications')
        self.assertEqual(self.login(other, 'zuyuanyi').location, '/')
        minor, signup = self.register('组员丙', requested_rank='minor', mentor_rank='senior', mentor_username=FIRST_ID)
        self.assertEqual(signup.status_code, 303)
        self.assertEqual(self.post(other, '/admin/applications/4/review', {
            'decision': 'approved', 'rank': 'senior', 'mentor_id': '1',
        }, form='/approvals').status_code, 303)
        self.assertEqual(self.login(minor, 'zuyuanbing').location, '/')
        self.assertIn('rank-minor">minor', minor.get('/profile').get_data(as_text=True))
        self.assertEqual(minor.get('/approvals').status_code, 403)
        self.assertEqual(self.register('组员丁', mentor_rank='senior', mentor_username='zuyuanbing')[1].status_code, 400)
        intern, signup = self.register('组员丁', mentor_rank='minor', mentor_username='zuyuanbing')
        self.assertEqual(signup.status_code, 303)
        self.assertIn('组员丁', senior.get('/approvals').get_data(as_text=True))
        self.assertIn('组员丁', admin.get('/approvals').get_data(as_text=True))
        self.assertNotIn('组员丁', other.get('/approvals').get_data(as_text=True))
        endpoint = '/admin/applications/5/review'
        self.assertEqual(self.post(other, endpoint, {'decision': 'approved'}, form='/approvals').status_code, 403)
        self.assertEqual(self.post(senior, endpoint, {'decision': 'approved'}, form='/approvals').status_code, 303)
        self.assertEqual(self.review(admin, 5, 'approved').status_code, 303)
        self.assertIn('已处理或不存在', admin.get('/admin').get_data(as_text=True))
        self.assertEqual(self.login(intern, 'zuyuanding').location, '/')
        self.assertEqual(self.removal(other, 5).status_code, 403)
        self.assertEqual(self.removal(senior, 5).status_code, 303)
        self.assertEqual(self.review_removal(senior, 1).status_code, 403)
        self.assertEqual(self.review_removal(other, 1).status_code, 403)
        self.assertEqual(self.review_removal(admin, 1).status_code, 303)
        self.assertEqual(intern.get('/profile').location, '/login')
        self.assertEqual(admin.get('/members/5').status_code, 200)
        self.assertIn('经费审批', senior.get('/approvals').get_data(as_text=True))

    def test_safe_form_validation_and_logout(self):
        admin = self.provision_admin()
        student = self.approved_student(admin)
        self.assertEqual(student.post('/profile', data={'name': 'invalid'}).status_code, 400)
        self.assertEqual(self.post(student, '/profile', {'name': 'invalid', 'homepage': 'javascript:void(0)'}).status_code, 400)
        self.assertEqual(self.post(student, '/profile', {'name': 'invalid', 'publications': 'Title | ftp://example.com'}).status_code, 400)
        self.assertEqual(self.post(student, '/profile', {'school': '<em>school</em>'}).status_code, 302)
        self.assertIn('&lt;em&gt;school&lt;/em&gt;', student.get('/members/2').get_data(as_text=True))
        before_logout = student.get_cookie('opendcai_session').value
        self.assertEqual(self.post(student, '/logout', {}, form='/profile').location, '/login')
        student.set_cookie('opendcai_session', before_logout)
        self.assertEqual(student.get('/profile').location, '/login')

    def test_authentication_attempts_are_rate_limited(self):
        client = self.app.test_client()
        for _ in range(8):
            self.assertEqual(self.login(client, 'does-not-exist').status_code, 401)
        self.assertEqual(self.login(client, 'does-not-exist').status_code, 429)

    def test_registration_attempts_are_rate_limited(self):
        self.provision_admin()
        for index in range(12):
            self.assertEqual(self.register()[1].status_code, 303, index)
        self.assertEqual(self.register()[1].status_code, 429)

    def test_external_preview_accepts_only_https_and_student_accounts(self):
        admin = self.provision_admin()
        self.approved_student(admin)
        preview_app = create_app(dict(self.app.config, STUDENT_PREVIEW=True, SESSION_COOKIE_SECURE=True,
                                      SESSION_COOKIE_NAME='__Host-opendcai_student_preview'))
        preview = preview_app.test_client()
        origin = 'https://localhost'
        self.assertEqual(preview.get('/register').status_code, 403)
        self.assertEqual(preview.get('/admin', base_url=origin).status_code, 404)
        response = preview.get('/login', base_url=origin)
        self.assertIn('Secure', response.headers['Set-Cookie'])
        self.assertNotIn(ADMIN_USERNAME, response.get_data(as_text=True))
        csrf = re.search(r'name="csrf" value="([\w-]+)"', response.get_data(as_text=True)).group(1)
        denied = preview.post('/login', base_url=origin,
                              data={'username': ADMIN_USERNAME, 'password': self.admin_secret, 'csrf': csrf})
        self.assertEqual(denied.status_code, 401)
        allowed = preview.post('/login', base_url=origin,
                               data={'username': FIRST_ID, 'password': PASSWORD, 'csrf': csrf})
        self.assertEqual(allowed.location, '/')
        self.assertIn(FIRST_NAME, preview.get('/', base_url=origin).get_data(as_text=True))
        private_cookie = admin.get_cookie('opendcai_session').value
        preview.set_cookie('__Host-opendcai_student_preview', private_cookie)
        self.assertEqual(preview.get('/', base_url=origin).location, '/login')

    def test_pinyin_collision_and_optional_polyphonic_reading(self):
        admin = self.provision_admin()
        self.approved_student(admin, 2, '单小明', 'shanxiaoming', 'shanxiaoming')
        duplicate = self.approved_student(admin, 3, '单小明', 'shanxiaoming2', 'shanxiaoming')
        self.assertIn('shanxiaoming2', duplicate.get('/profile').get_data(as_text=True))
        self.assertEqual(self.login(self.app.test_client(), 'SHANXIAOMING2').location, '/')
        reserved = self.approved_student(admin, 4, '张文涛', 'zhangwentao2')
        self.assertIn('zhangwentao2', reserved.get('/profile').get_data(as_text=True))
        self.assertEqual(self.login(self.app.test_client(), ADMIN_USERNAME, self.admin_secret).location, '/admin')

    def test_existing_database_and_account_upgrade_preserve_profiles(self):
        with self.app.app_context():
            connection = database()
            with connection:
                connection.execute('ALTER TABLE accounts DROP COLUMN pinyin_ready')
                connection.execute('ALTER TABLE accounts DROP COLUMN registration_status')
                connection.execute('ALTER TABLE accounts DROP COLUMN student_rank')
                connection.execute('ALTER TABLE accounts DROP COLUMN mentor_id')
                connection.execute(
                    "INSERT INTO accounts (username, password_hash, kind, name, school, updated_at) VALUES (?, ?, 'student', ?, ?, ?)",
                    ('old-account', generate_password_hash(PASSWORD), 'Old Name', '保留学校', now()),
                )
                connection.execute('CREATE TABLE invites (id INTEGER PRIMARY KEY, claimed_by INTEGER, revoked INTEGER)')
                connection.executemany('INSERT INTO invites VALUES (?, ?, 0)', ((1, None), (2, 1)))
        self.assertEqual(self.runner.invoke(args=['init-db']).exit_code, 0)
        with self.app.app_context():
            self.assertEqual([row['revoked'] for row in database().execute('SELECT revoked FROM invites ORDER BY id')], [1, 0])
        self.assertEqual(self.runner.invoke(args=['init-db']).exit_code, 0)
        admin = self.provision_admin()
        self.assertIn('待补中文名', admin.get('/admin').get_data(as_text=True))
        legacy = self.app.test_client()
        self.assertEqual(self.login(legacy, 'old-account').location, '/account/name')
        self.assertEqual(legacy.get('/profile').location, '/account/name')
        self.assertEqual(self.post(legacy, '/account/name', {'name': '李小明'}).location, '/profile')
        profile = legacy.get('/profile').get_data(as_text=True)
        self.assertIn('保留学校', profile)
        self.assertIn('lixiaoming', profile)
        self.assertIn('rank-intern">intern', profile)
        self.assertIn('待管理员补填', profile)
        self.assertIn('李小明', admin.get('/members/1').get_data(as_text=True))
        self.assertEqual(self.login(self.app.test_client(), 'old-account').status_code, 401)
        self.assertEqual(self.login(self.app.test_client(), 'lixiaoming').location, '/')

    def test_admin_can_replace_initial_password_and_revoke_sessions(self):
        admin = self.provision_admin()
        other_session = self.app.test_client()
        self.assertEqual(self.login(other_session, ADMIN_USERNAME, self.admin_secret).location, '/admin')
        self.assertIn('minlength="6"', admin.get('/admin/password').get_data(as_text=True))
        fields = {'password': MINIMUM_PASSWORD, 'confirm': MINIMUM_PASSWORD, 'current': self.admin_secret}
        too_short = MINIMUM_PASSWORD[:-1]
        self.assertEqual(self.post(admin, '/admin/password', dict(fields, password=too_short, confirm=too_short)).status_code, 400)
        self.assertEqual(self.post(admin, '/admin/password', dict(fields, current='not-the-old-password')).status_code, 400)
        self.assertTrue(self.initial_password.exists())
        self.assertEqual(self.post(admin, '/admin/password', fields).location, '/login')
        for client in (admin, other_session):
            self.assertEqual(client.get('/admin').location, '/login')
        self.assertFalse(self.initial_password.exists())
        self.assertEqual(self.runner.invoke(args=['provision-admin']).exit_code, 0)
        self.assertFalse(self.initial_password.exists())
        self.assertEqual(self.login(self.app.test_client(), ADMIN_USERNAME, self.admin_secret).status_code, 401)
        self.assertEqual(self.login(self.app.test_client(), ADMIN_USERNAME, MINIMUM_PASSWORD).location, '/admin')
        cli_password = '135790'
        reset = self.runner.invoke(args=['reset-admin-password'], input=f'{cli_password}\n{cli_password}\n')
        self.assertEqual(reset.exit_code, 0, reset.output)
        self.assertEqual(self.login(self.app.test_client(), ADMIN_USERNAME, cli_password).location, '/admin')


if __name__ == '__main__':
    unittest.main()
