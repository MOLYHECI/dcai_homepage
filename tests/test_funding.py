import base64
import concurrent.futures
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from werkzeug.security import generate_password_hash

from api import create_app
from funding import DAY, REVIEW_DAYS, REVISION_DAYS
from funding_worker import settle_due
from workspace_store import connect, now


PASSWORD = 'funding-tests-unique-password'
POLICY = dict(small=10000, medium=50000, budget=100000)
PROJECT = dict(name='=仅用于测试的项目')
PROPOSAL = dict(amount=10000, start_date='2026-12-04', end_date='2026-12-12')
VOTE = dict(decision='approve', reason='保密的单独意见')


class FundingTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.instance = Path(directory.name)
        self.app = create_app(self.instance, demo=True)
        self.with_lifecycle = TestClient(self.app, base_url='http://localhost')
        self.with_lifecycle.__enter__()
        self.addCleanup(self.with_lifecycle.__exit__, None, None, None)
        self.db = connect(self.instance / 'workspace.sqlite3')
        self.addCleanup(self.db.close)
        password_hash = generate_password_hash(PASSWORD)
        with self.db:
            self.db.executemany(
                'INSERT INTO accounts (id, username, name, password_hash, kind, student_rank, pinyin_ready, mentor_id, updated_at) '
                'VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)',
                ((key, user, name, password_hash, kind, rank, mentor, now()) for key, user, name, kind, rank, mentor in (
                    (1, 'zhangwentao', '老师', 'admin', 'intern', None),
                    (2, 'seniorone', '第一组', 'student', 'senior', 1),
                    (3, 'seniortwo', '第二组', 'student', 'senior', 1),
                    (4, 'seniorthree', '第三组', 'student', 'senior', 1),
                    (5, 'seniorfour', '第四组', 'student', 'senior', 1),
                    (6, 'minorone', '普通同学', 'student', 'minor', 2),
                    (7, 'internone', '第一实习生', 'student', 'intern', 6),
                    (8, 'interntwo', '第二实习生', 'student', 'intern', 6),
                    (9, 'seniorfive', '第五组', 'student', 'senior', 1),
                )),
            )
        self.teacher = self.login('zhangwentao')
        self.student = self.login('minorone')
        self.intern = self.login('internone')
        self.peer = self.login('interntwo')

    def client(self):
        return TestClient(self.app, base_url='http://localhost')

    def write(self, client, method, path, data=None):
        return client.request(method, '/api' + path, json=data if data is not None else {}, headers={'X-CSRF-Token': client.csrf})

    def login(self, username):
        client = self.client()
        client.csrf = client.get('/api/session').json()['csrf']
        response = self.write(client, 'POST', '/login', dict(username=username, password=PASSWORD))
        self.assertEqual(response.status_code, 200, response.text)
        client.csrf = response.json()['csrf']
        return client

    def configure(self, **extras):
        response = self.write(self.teacher, 'PUT', '/funding/admin/rules', dict(POLICY, **extras))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def leader(self, who, leader_id, reroute=False):
        return self.write(self.teacher, 'PUT', f'/funding/admin/leaders/{who}', dict(leader_id=leader_id, reason='测试指派', reroute=reroute))

    def project(self, client=None, **fields):
        response = self.write(client or self.student, 'POST', '/funding/projects', dict(PROJECT, **fields))
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()['id']

    def draft(self, project_id, client=None, **fields):
        response = self.write(client or self.student, 'POST', f'/funding/projects/{project_id}/requests', dict(PROPOSAL, **fields))
        self.assertEqual(response.status_code, 201, response.text)
        return '/funding/requests/' + str(response.json()['id'])

    def detail(self, route, client=None):
        response = (client or self.teacher).get('/api' + route)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['request']

    def test_small_round_mandatory_abstention_independent_votes_and_issuance(self):
        version = self.configure()
        self.assertEqual(self.leader(6, 2).status_code, 200)
        project_id = self.project(participant_ids=[7])
        route = self.draft(project_id)
        response = self.write(self.student, 'POST', route + '/attachments', {
            'name': '测试说明.pdf', 'content': base64.b64encode(b'%PDF-1.4\nsynthetic\n%%EOF').decode(),
        })
        self.assertEqual(response.status_code, 201, response.text)
        attachment = self.detail(route)['attachments'][0]['id']
        self.assertEqual(self.peer.get('/api' + route + f'/attachments/{attachment}').status_code, 404)
        self.assertEqual(self.intern.get('/api' + route + f'/attachments/{attachment}').status_code, 404)
        preview = self.student.get('/api' + route + '/preview').json()
        self.assertEqual(preview['required_votes'], 3)
        self.assertNotIn('available', preview)
        self.assertNotIn('personal_total', preview)
        self.assertEqual(self.write(self.student, 'POST', route + '/submit').status_code, 200)
        submitted = self.detail(route)
        self.assertEqual(submitted['deadline'] - submitted['first_submitted_at'], REVIEW_DAYS * DAY)
        self.assertEqual(self.intern.get('/api' + route + f'/attachments/{attachment}').status_code, 200)
        self.configure(small=9000)
        excluded = self.login('seniorone')
        self.assertEqual(excluded.get('/api/funding/tasks').json()['tasks'], [])
        self.assertEqual(self.write(excluded, 'POST', route + '/vote', VOTE).status_code, 403)
        voters = [self.login(username) for username in ('seniortwo', 'seniorthree', 'seniorfour', 'seniorfive')]
        for voter in voters[:2]:
            self.assertEqual(self.write(voter, 'POST', route + '/vote', VOTE).status_code, 200)
        self.assertEqual(len(self.detail(route, voters[1])['votes']), 1)
        self.assertEqual(self.detail(route, self.student)['votes'], [])
        self.assertNotIn('ballot_count', self.detail(route, self.student))
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda voter: self.write(voter, 'POST', route + '/vote', VOTE).status_code, voters[2:]))
        self.assertEqual(results, [200, 200])
        outcome = self.detail(route)
        self.assertEqual((outcome['status'], outcome['rule_id'], outcome['issued'], outcome['consumption']), ('approved', version, 0, None))
        self.assertEqual(sum(row['action'] == 'approved' for row in outcome['audit']), 1)
        record = dict(kind='issued', platform='测试平台', reference='test-001')
        self.assertEqual(self.write(self.teacher, 'POST', route + '/ledger', dict(record, amount=9999)).status_code, 400)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.write(self.teacher, 'POST', route + '/ledger', record).status_code, range(2)))
        self.assertEqual(sorted(results), [201, 409])
        self.assertEqual(self.detail(route)['issued'], 10000)
        listing = self.student.get('/api/funding').json()
        self.assertEqual(listing['summary'][0]['approved'], 10000)
        self.assertIsNone(listing['summary'][0]['consumption'])
        self.assertNotIn('仅用于测试的项目', self.peer.get('/api/funding/export').text)
        self.assertIn("'=仅用于测试的项目", self.student.get('/api/funding/export').text)
        self.assertEqual(self.peer.get('/api/funding').json()['total'], 0)
        self.assertEqual(self.peer.get('/api/funding').json()['options']['platform'], [])

    def test_medium_reassignment_teacher_revision_and_unknown_consumption(self):
        self.configure()
        self.assertEqual(self.leader(6, 2).status_code, 200)
        route = self.draft(self.project(), amount=10001)
        self.assertEqual(self.write(self.student, 'POST', route + '/submit').status_code, 200)
        voter = self.login('seniortwo')
        self.assertEqual(self.write(voter, 'POST', route + '/vote', dict(VOTE, decision='adjust', amount=8800)).status_code, 200)
        initial = self.detail(route)
        self.assertEqual(initial['status'], 'teacher')
        self.assertEqual(self.leader(6, 3).status_code, 409)
        self.assertEqual(self.leader(6, 3, reroute=True).status_code, 200)
        self.assertEqual(self.write(voter, 'POST', route + '/vote', VOTE).status_code, 403)
        self.assertEqual(len(self.detail(route)['votes']), 1)
        before_revision = now()
        self.assertEqual(self.write(self.teacher, 'PUT', route + '/decision',
                                    dict(decision='revision', public_note='请补充评估')).status_code, 200)
        self.assertIn(self.detail(route)['deadline'] - REVISION_DAYS * DAY, range(before_revision, now() + 1))
        self.assertEqual(self.write(self.student, 'PUT', route, dict(PROPOSAL, amount=13000)).status_code, 200)
        self.assertEqual(self.detail(route)['amount'], 10001)
        self.assertEqual(self.write(self.student, 'POST', route + '/submit').status_code, 200)
        self.assertEqual(self.detail(route)['amount'], 13000)
        self.assertEqual(self.write(self.teacher, 'PUT', route + '/decision',
                                    dict(decision='approve', reason='完成补充', amount=12000)).status_code, 200)
        self.assertIsNone(self.detail(route)['consumption'])

    def test_union_scope_limits_timeout_and_budget(self):
        self.configure(budget=80000)
        self.assertEqual(self.leader(6, 2).status_code, 200)
        self.assertEqual(self.leader(7, 3).status_code, 200)
        project_id = self.project(participant_ids=[7])
        route = self.draft(project_id, participant_ids=[7], amount=50001)
        self.assertEqual(self.write(self.student, 'POST', route + '/submit').status_code, 200)
        data = self.detail(route)
        self.assertEqual((data['tier'], data['status'], data['ballot_count']), (3, 'teacher', 3))
        self.assertEqual(self.write(self.login('seniortwo'), 'POST', route + '/vote', VOTE).status_code, 403)
        route_two = self.draft(self.project(name='第二项目'), amount=30000)
        self.assertEqual(self.write(self.student, 'POST', route_two + '/submit').status_code, 409)
        self.assertEqual(self.write(self.student, 'POST', route + '/withdraw').status_code, 200)
        self.assertEqual(self.write(self.student, 'POST', route_two + '/submit').status_code, 200)
        route_three = self.draft(self.project(name='第三项目'))
        self.assertEqual(self.write(self.student, 'POST', route_three + '/submit').status_code, 409)
        deadline = self.draft(self.project(self.intern, name='实习生项目'), self.intern)
        self.assertEqual(self.write(self.intern, 'POST', deadline + '/submit').status_code, 200)
        target = self.detail(deadline)['id']
        with self.db:
            self.db.execute('UPDATE funding_requests SET deadline=? WHERE id=?', (now() - DAY, target))
        settle_due(self.db)
        self.assertEqual(self.detail(deadline)['status'], 'teacher')
        self.assertEqual(self.peer.get('/api' + deadline).status_code, 404)

    def test_intern_project_draft_and_insufficient_reviewers(self):
        self.configure()
        with self.db:
            self.db.execute('UPDATE accounts SET active=0 WHERE id=9')
        self.assertEqual(self.leader(6, 2).status_code, 200)
        self.assertEqual(self.leader(7, 3).status_code, 200)
        project_id = self.project(participant_ids=[7])
        route = self.draft(project_id, self.intern)
        self.assertEqual(self.write(self.intern, 'POST', route + '/submit').status_code, 403)
        self.assertEqual(self.write(self.student, 'POST', route + '/submit').status_code, 200)
        data = self.detail(route)
        self.assertEqual((data['status'], data['ballot_count']), ('teacher', 2))
        self.assertEqual(data['applicant']['id'], 6)
        self.assertEqual(self.write(self.login('seniortwo'), 'POST', route + '/vote', VOTE).status_code, 403)
        self.assertEqual(self.peer.get('/api' + route).status_code, 404)

    def test_minimal_project_and_owner_transfer_do_not_reassign_history(self):
        self.configure()
        self.assertEqual(self.leader(6, 2).status_code, 200)
        first = self.project(participant_ids=[7])
        second = self.project(name='无参与人的项目')
        self.assertEqual(self.student.get(f'/api/funding/projects/{second}').json()['project']['status'], 'active')
        route = self.draft(first)
        self.assertEqual(self.write(self.student, 'POST', route + '/submit').status_code, 200)
        self.assertEqual(self.write(self.student, 'POST', route + '/withdraw').status_code, 200)
        self.assertEqual(self.write(self.teacher, 'PUT', f'/funding/projects/{first}/owner', {
            'owner_id': 3, 'reason': '交接记录',
        }).status_code, 200)
        self.assertEqual(self.detail(route)['owner_id'], 6)
        self.assertEqual(self.teacher.get(f'/api/funding/projects/{first}').json()['project']['owner_id'], 3)

    def test_minimal_application_validates_dates_and_preserves_legacy_material(self):
        self.configure(person_small=1, review_days=1)
        self.assertEqual(set(self.teacher.get('/api/funding/admin').json()['rules']), {'id', 'currency', 'small', 'medium', 'budget'})
        project_id = self.project(participant_ids=[7], note='项目备注')
        create = f'/funding/projects/{project_id}/requests'
        self.assertEqual(self.write(self.student, 'POST', create, dict(PROPOSAL, end_date='2026-12-01')).status_code, 400)
        self.assertEqual(self.write(self.student, 'POST', create, dict(PROPOSAL, participant_ids=[8])).status_code, 400)
        route = self.draft(project_id, participant_ids=[7], note='本轮用途')
        details = self.detail(route)
        self.assertEqual(details['content']['note'], '本轮用途')
        self.assertEqual([person['id'] for person in details['participants']], [7])
        with self.db:
            self.db.execute('UPDATE funding_versions SET content=? WHERE request_id=?', (
                '{"amount":10000,"experiment":"已有方案","expected_date":"2026-12-12","coapplicants":[7]}', details['id'],
            ))
        self.assertEqual(self.detail(route)['content']['end_date'], '2026-12-12')
        self.assertEqual(self.write(self.student, 'PUT', route, PROPOSAL).status_code, 200)
        self.assertEqual(self.detail(route)['legacy_content']['experiment'], '已有方案')


if __name__ == '__main__':
    unittest.main()
