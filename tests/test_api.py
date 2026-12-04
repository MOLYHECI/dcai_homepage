import concurrent.futures
import hashlib
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from itsdangerous import URLSafeTimedSerializer
from werkzeug.security import generate_password_hash

from api import create_app
from workspace_store import connect, digest, init_database, now


TEST_PASSWORD = 'a-test-password-only-42'
MINIMUM_PASSWORD = '246810'


class ApiTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.instance = Path(folder.name)
        self.db = connect(self.instance / 'workspace.sqlite3')
        self.addCleanup(self.db.close)
        init_database(self.db, journal_mode='DELETE')
        password_hash = generate_password_hash(TEST_PASSWORD)
        with self.db:
            self.db.executemany(
                'INSERT INTO accounts (id, username, password_hash, kind, name, student_rank, mentor_id, pinyin_ready, updated_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)',
                [(member_id, username, password_hash, kind, name, rank, mentor_id, now())
                 for member_id, username, kind, name, rank, mentor_id in (
                     (1, 'zhangwentao', 'admin', 'zhangwentao', 'intern', None),
                     (2, 'xiansheng', 'student', '先生成员', 'senior', 1),
                     (3, 'jiesheng', 'student', '其他成员', 'senior', 1),
                     (4, 'daoshi', 'student', '导师成员', 'minor', 2),
                 )],
            )
        self.app = create_app(self.instance, demo=True)
        self.stack = self.create_client()
        self.stack.__enter__()
        self.addCleanup(self.stack.__exit__, None, None, None)

    def create_client(self):
        return TestClient(self.app, base_url='http://localhost')

    def send(self, client, method, path, payload=None):
        csrf = client.get('/api/session').json()['csrf']
        return client.request(method, '/api' + path, json=payload or {}, headers={'X-CSRF-Token': csrf})

    def sign_in(self, username, client=None, *, password=TEST_PASSWORD):
        client = client or self.create_client()
        response = self.send(client, 'POST', '/login', {'username': username, 'password': password})
        self.assertEqual(response.status_code, 200, response.text)
        return client

    def register(self, name='一位新人', **fields):
        details = dict(name=name, requested_rank='intern', mentor_username='daoshi',
                       mentor_rank='minor', password=TEST_PASSWORD, confirm=TEST_PASSWORD)
        return self.send(self.create_client(), 'POST', '/register', dict(details, **fields))

    def test_admission_routing_profiles_and_removal(self):
        self.assertEqual(self.stack.get('/api/members').status_code, 401)
        self.assertEqual(self.register(mentor_rank='senior').status_code, 400)
        too_short = MINIMUM_PASSWORD[:-1]
        rejected = self.register(password=too_short, confirm=too_short)
        self.assertEqual(rejected.status_code, 400)
        self.assertIn('6–128', rejected.json()['detail'])
        response = self.register(password=MINIMUM_PASSWORD, confirm=MINIMUM_PASSWORD)
        self.assertEqual(response.status_code, 201, response.text)
        username = response.json()['username']
        applicant = self.create_client()
        self.assertEqual(self.send(applicant, 'POST', '/login', {'username': username, 'password': MINIMUM_PASSWORD}).status_code, 403)
        senior = self.sign_in('xiansheng')
        other = self.sign_in('jiesheng')
        admin = self.sign_in('zhangwentao')
        minor = self.sign_in('daoshi')
        self.assertEqual(minor.get('/api/approvals').status_code, 403)
        rows = senior.get('/api/approvals').json()['applications']
        self.assertEqual(rows[0]['assigned_senior']['id'], 2)
        member_id = rows[0]['id']
        approve = f'/approvals/applications/{member_id}'
        self.assertEqual(other.get('/api/approvals').json()['applications'], [])
        self.assertEqual(self.send(other, 'POST', approve, {'decision': 'approved'}).status_code, 403)
        self.assertEqual(self.send(senior, 'POST', approve, {'decision': 'approved', 'rank': 'senior', 'mentor_id': 1}).status_code, 200)
        self.assertEqual(self.send(admin, 'POST', approve, {'decision': 'approved'}).status_code, 409)
        self.sign_in(username, applicant, password=MINIMUM_PASSWORD)
        self.assertEqual(applicant.get('/api/session').json()['account']['rank'], 'intern')
        update = self.send(applicant, 'PUT', '/profile', {'school': '演示院校', 'publications': '测试论文 | https://example.org'})
        self.assertEqual(update.status_code, 200, update.text)
        card = minor.get(f'/api/members/{member_id}').json()
        self.assertEqual(card['school'], '演示院校')
        self.assertEqual(card['assigned_mentor']['name'], '导师成员')
        self.assertNotIn('password_hash', card)
        self.assertNotIn('username', card)
        self.assertEqual(self.send(other, 'POST', '/approvals/removals', {'member_id': member_id, 'reason': '测试'}).status_code, 403)
        self.assertEqual(self.send(senior, 'POST', '/approvals/removals', {'member_id': member_id, 'reason': '测试'}).status_code, 201)
        remove = '/approvals/removals/1'
        self.assertEqual(self.send(senior, 'POST', remove, {'decision': 'approved'}).status_code, 403)
        self.assertEqual(self.send(admin, 'POST', remove, {'decision': 'approved'}).status_code, 200)
        self.assertEqual(applicant.get('/api/profile').status_code, 401)
        self.assertEqual(minor.get(f'/api/members/{member_id}').status_code, 404)
        self.assertEqual(admin.get(f'/api/members/{member_id}').status_code, 200)
        self.assertEqual(self.send(admin, 'POST', f'/admin/members/{member_id}/restore').status_code, 200)
        self.assertEqual(applicant.get('/api/profile').status_code, 401)
        self.assertEqual(minor.get(f'/api/members/{member_id}').status_code, 200)

    def test_profile_email_is_private_and_reuses_notification_address(self):
        student = self.sign_in('daoshi')
        admin = self.sign_in('zhangwentao')
        self.assertEqual(self.create_client().get('/api/profile').status_code, 401)
        with self.db:
            self.db.execute('INSERT INTO funding_contacts VALUES (?, ?)', (4, 'prior@example.test'))
        self.assertEqual(student.get('/api/profile').json()['email'], 'prior@example.test')
        self.assertEqual(self.send(student, 'PUT', '/profile', {'school': '测试学院'}).status_code, 200)
        self.assertEqual(student.get('/api/profile').json()['email'], 'prior@example.test')
        self.assertEqual(self.send(student, 'PUT', '/profile', {'email': 'bad address'}).status_code, 400)
        self.assertEqual(self.send(student, 'PUT', '/profile', {'email': ' new@example.test '}).status_code, 200)
        self.assertEqual(student.get('/api/profile').json()['email'], 'new@example.test')
        self.assertNotIn('email', admin.get('/api/members/4').json())
        self.assertNotIn('new@example.test', admin.get('/api/members').text)
        self.assertEqual(self.send(admin, 'PUT', '/profile', {'email': 'admin@example.test', 'id': 4}).status_code, 200)
        self.assertEqual(admin.get('/api/profile').json(), {'email': 'admin@example.test'})
        self.assertEqual(student.get('/api/profile').json()['email'], 'new@example.test')
        self.assertEqual(self.send(student, 'PUT', '/profile', {'email': ''}).status_code, 200)
        self.assertEqual(student.get('/api/profile').json()['email'], '')

    def test_legacy_session_csrf_and_concurrent_approval(self):
        token = 'legacy-demo-session'
        with self.db:
            self.db.execute('INSERT INTO auth_sessions VALUES (?, 1, ?)', (digest(token), now() + 600))
        serializer = URLSafeTimedSerializer((self.instance / 'session.key').read_bytes(), salt='cookie-session',
                                            signer_kwargs={'key_derivation': 'hmac', 'digest_method': hashlib.sha1})
        self.stack.cookies.set('opendcai_http_test', serializer.dumps({'auth': token, 'csrf': 'old-token', '_permanent': True}))
        self.assertEqual(self.stack.get('/api/session').json()['account']['username'], 'zhangwentao')
        self.assertEqual(self.stack.post('/api/logout', json={}).status_code, 400)
        self.assertEqual(self.register('测试新生', mentor_username='xiansheng', mentor_rank='senior').status_code, 201)
        first = self.sign_in('jiesheng')
        pending = first.get('/api/approvals').json()['applications'][0]['id']
        endpoint = f'/approvals/applications/{pending}'
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers:
            statuses = list(workers.map(lambda client: self.send(client, 'POST', endpoint, {'decision': 'approved'}).status_code,
                                        (self.stack, first)))
        self.assertEqual(sorted(statuses), [200, 409])

    def test_password_rotation_and_frontend_assets(self):
        admin = self.sign_in('zhangwentao')
        other = self.sign_in('zhangwentao')
        fields = {'current': TEST_PASSWORD, 'password': MINIMUM_PASSWORD, 'confirm': MINIMUM_PASSWORD}
        too_short = MINIMUM_PASSWORD[:-1]
        self.assertEqual(self.send(admin, 'PUT', '/admin/password', dict(fields, password=too_short, confirm=too_short)).status_code, 400)
        self.assertEqual(self.send(admin, 'PUT', '/admin/password', dict(fields, confirm='246811')).status_code, 400)
        self.assertEqual(self.send(admin, 'PUT', '/admin/password', fields).status_code, 200)
        self.assertIsNone(other.get('/api/session').json()['account'])
        self.sign_in('zhangwentao', password=MINIMUM_PASSWORD)
        page = self.stack.get('/register')
        self.assertEqual(page.status_code, 200)
        self.assertIn('<div id="app"></div>', page.text)
        self.assertEqual(self.stack.get('/api/unknown').status_code, 404)


if __name__ == '__main__':
    unittest.main()
