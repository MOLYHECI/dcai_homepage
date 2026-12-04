import base64
import binascii
import csv
import io
import json
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

import funding as fund
from workspace_store import now


class Contact(BaseModel):
    email: str = Field(default='', max_length=254)

class Attachment(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=1398104)


def register_funding(app, db, account_for):
    def admin(request, connection, write=False):
        return account_for(request, connection, kind='admin', fresh=write)

    def request_view(db, item, account):
        details = dict(item)
        ledger = fund.ledger_totals(db, item['id'])
        content = fund.payload_for(db, item)
        details.update(ledger, content=fund.proposal_fields(content), applicant=fund.person(fund.account_row(db, item['owner_id'])))
        if previous := content.get('legacy') or (content if 'start_date' not in content else None):
            details['legacy_content'] = previous
        participants = {row['id']: row for row in (fund.person(fund.account_row(db, member_id))
                        for member_id in details['content']['participant_ids']) if row}
        details['participants'] = list(participants.values())
        details['editable'] = fund.owns(account, item['owner_id']) or account['id'] == item['creator_id']
        details['can_submit'] = fund.owns(account, item['owner_id'])
        details['attachments'] = [dict(row) for row in db.execute(
            'SELECT id, name, length(content) AS bytes FROM funding_attachments WHERE request_id=? AND version=? ORDER BY id',
            (item['id'], item['version']),
        )]
        details['pending_issue'] = max(0, item['approved_amount'] - ledger['issued'] - ledger['released'])
        result = db.execute(
            "SELECT excluded_reason FROM funding_reviewers WHERE request_id=? AND version=? AND reviewer_id=?",
            (item['id'], item['version'], account['id']),
        ).fetchone()
        details['can_vote'] = bool(result and not result[0] and fund.rank(account) == 'senior' and not item['frozen']
                                   and item['status'] in ('leaders', 'teacher') and now() < (item['deadline'] or 0))
        details['votes'] = []
        if fund.rank(account) in ('admin', 'senior'):
            sql = 'SELECT id, version, reviewer_id, decision, amount, reason, created_at FROM funding_votes WHERE request_id=?'
            params = [item['id']]
            if fund.rank(account) == 'senior':
                sql += ' AND reviewer_id=?'
                params.append(account['id'])
            details['votes'] = [dict(row, reviewer=fund.person(fund.account_row(db, row['reviewer_id'])))
                                for row in db.execute(sql + ' ORDER BY id DESC', params)]
        if fund.rank(account) == 'admin':
            details['audit'] = [dict(row, details=json.loads(row['details'])) for row in db.execute(
                "SELECT * FROM funding_audit WHERE entity='request' AND entity_id=? ORDER BY id DESC", (item['id'],))]
            details['ledger_entries'] = [dict(row) for row in db.execute('SELECT * FROM funding_ledger WHERE request_id=? ORDER BY id DESC', (item['id'],))]
            details['versions'] = [dict(row, content=json.loads(row['content'])) for row in db.execute(
                'SELECT version, content, amount, created_at FROM funding_versions WHERE request_id=? ORDER BY version DESC',
                (item['id'],))]
        else:
            details.pop('ballot_count')
            details.pop('rule_id')
        return details

    def overview_data(db, account, request):
        projects = {row['id']: row for row in db.execute('SELECT * FROM funding_projects ORDER BY id DESC').fetchall()
                    if fund.project_scope(db, account, row)}
        query = request.query_params
        dimensions = {'project': 'project_id', 'status': 'status', 'currency': 'currency', 'owner': 'owner_id',
                      'tier': 'tier', 'stage': 'stage', 'platform': 'platform', 'model': 'model'}
        filters = {field: set(query.getlist(param)) for param, field in dimensions.items()}
        term = query.get('q', '').casefold()[:120]
        chosen = fund.rank(account)
        authorized = []
        project_cards = []
        for row in projects.values():
            if term and not any(term in row[key].casefold() for key in ('name', 'note')):
                continue
            if not filters['project_id'] or str(row['id']) in filters['project_id']:
                if not filters['owner_id'] or str(row['owner_id']) in filters['owner_id']:
                    if query.get('mine') != '1' or row['owner_id'] == account['id'] or account['id'] in fund.project_members(db, row['id']):
                        project_cards.append(fund.project_json(db, row, account))
        for item in db.execute('SELECT * FROM funding_requests ORDER BY id DESC').fetchall():
            project = projects.get(item['project_id'])
            if not project or (item['status'] == 'draft' and not fund.owns(account, item['owner_id']) and item['creator_id'] != account['id']):
                continue
            payload = fund.payload_for(db, item)
            row = dict(item, project_name=project['name'], stage=payload.get('stage', ''),
                       platform=payload.get('platform', ''), model=payload.get('model', ''),
                       start_date=payload.get('start_date'), end_date=payload.get('end_date') or payload.get('expected_date'))
            row.update(fund.ledger_totals(db, item['id']))
            row['pending_issue'] = max(0, row['approved_amount'] - row['issued'] - row['released'])
            if chosen != 'admin':
                row.pop('ballot_count')
                row.pop('rule_id')
            authorized.append(row)
        matching = []
        for row in authorized:
            if any(values and str(row[field]) not in values for field, values in filters.items()):
                continue
            if term and not any(term in str(row[key]).casefold() for key in ('project_name', 'platform', 'model')):
                continue
            if query.get('mine') == '1' and row['owner_id'] != account['id']:
                continue
            field = {'approved': 'decided_at', 'submitted': 'first_submitted_at', 'created': 'created_at'}.get(query.get('date_type'), 'first_submitted_at')
            try:
                start = query.get('start')
                end = query.get('end')
                zone = ZoneInfo('Asia/Shanghai')
                if start and (not row[field] or row[field] < datetime.fromisoformat(start).replace(tzinfo=zone).timestamp()):
                    continue
                if end and (not row[field] or row[field] >= (datetime.fromisoformat(end).replace(tzinfo=zone) + timedelta(days=1)).timestamp()):
                    continue
                for key, compare in (('min', lambda value: row['amount'] >= value), ('max', lambda value: row['amount'] <= value)):
                    if query.get(key) is not None and not compare(int(query[key])):
                        break
                else:
                    matching.append(row)
            except (ValueError, OverflowError):
                fund.fail(400, '筛选日期或金额无效。')
        return project_cards, authorized, matching

    def summary(rows, group=None):
        buckets = {}
        zone = ZoneInfo('Asia/Shanghai')
        for row in rows:
            grouping = row[group] if group and group != 'month' else (
                datetime.fromtimestamp(row['first_submitted_at'] or row['created_at'], zone).strftime('%Y-%m') if group else '')
            key = (row['currency'], grouping)
            data = buckets.setdefault(key, dict(currency=key[0], group=grouping, project_ids=set(), requests=0,
                                                amount=0, reserved=0, approved=0, issued=0, consumption=0,
                                                pending_issue=0, covered=0, decisions=0, approved_count=0, decision_seconds=0))
            data['project_ids'].add(row['project_id'])
            data['requests'] += 1
            data['amount'] += row['amount']
            data['reserved'] += row['amount'] if row['status'] in fund.OPEN else 0
            for field, attribute in [('approved', 'approved_amount'), ('issued', 'issued'), ('pending_issue', 'pending_issue')]:
                data[field] += row[attribute]
            if row['consumption'] is not None:
                data['consumption'] += row['consumption']
                data['covered'] += 1
            if row['status'] in ('approved', 'rejected'):
                data['decisions'] += 1
                data['approved_count'] += row['status'] == 'approved'
                data['decision_seconds'] += (row['decided_at'] or 0) - (row['first_submitted_at'] or 0)
        for data in buckets.values():
            data['projects'] = len(data.pop('project_ids'))
            if not data['covered']:
                data['consumption'] = None
        return list(buckets.values())

    @app.get('/api/funding')
    def overview(request: Request, connection=Depends(db)):
        actor = account_for(request, connection)
        project_cards, authorized, matching = overview_data(connection, actor, request)
        group = request.query_params.get('group', '')
        group = group if group in ('stage', 'project_name', 'owner_id', 'platform', 'month', 'tier') else 'month'
        try:
            page = max(1, min(100000, int(request.query_params.get('page', '1'))))
        except ValueError:
            fund.fail(400, '页码无效。')
        policy = fund.rules(connection)
        limit = fund.SUBMISSION_LIMITS.get(fund.rank(actor))
        usage = None
        if limit:
            stamps = [row[0] for row in connection.execute(
                'SELECT first_submitted_at FROM funding_requests WHERE owner_id=? AND first_submitted_at>? ORDER BY first_submitted_at',
                (actor['id'], now() - fund.FREQUENCY_DAYS * fund.DAY))]
            inflight = connection.execute("SELECT COUNT(*) FROM funding_requests WHERE owner_id=? AND status IN ('leaders','teacher','revision')",
                                          (actor['id'],)).fetchone()[0]
            recover = stamps[len(stamps) - limit['submissions']] + fund.FREQUENCY_DAYS * fund.DAY if limit['submissions'] and len(stamps) >= limit['submissions'] else None
            usage = dict(inflight=inflight, submitted=len(stamps), next_submission_at=recover)
        assigned = connection.execute('SELECT leader_id FROM funding_leaders WHERE student_id=?', (actor['id'],)).fetchone()
        return dict(projects=project_cards, requests=matching[(page - 1) * 50:page * 50], total=len(matching), page=page,
                    summary=summary(matching), groups=summary(matching, group),
                    options={key: sorted({str(row[key]) for row in authorized if row[key] is not None and row[key] != ''})
                             for key in ('stage', 'platform', 'model', 'currency', 'status', 'tier')},
                    rules=({key: policy[key] for key in ('id', 'currency', 'small', 'medium')} if policy else None),
                    defaults=dict(review_days=fund.REVIEW_DAYS, frequency_days=fund.FREQUENCY_DAYS), limit=limit, usage=usage,
                    assigned_leader=fund.person(fund.account_row(connection, assigned[0])) if assigned else None)

    @app.get('/api/funding/export')
    def export(request: Request, connection=Depends(db)):
        actor = account_for(request, connection)
        _, _, matching = overview_data(connection, actor, request)
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(['项目', '申请编号', '开始日期', '结束日期', '币种', '申请金额（分）', '批准金额（分）',
                         '发放金额（分）', '实际消耗（分）', '审批状态', '提交时间（UTC 时间戳）'])
        def csv_value(value):
            return "'" + value if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@', '\t', '\r', '\n')) else value
        for row in matching:
            writer.writerow(csv_value(row[key]) for key in ('project_name', 'id', 'start_date', 'end_date', 'currency',
                            'amount', 'approved_amount', 'issued', 'consumption', 'status', 'first_submitted_at'))
        return Response('\ufeff' + buffer.getvalue(), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename=funding.csv'})

    @app.get('/api/funding/people')
    def people(request: Request, connection=Depends(db)):
        actor = account_for(request, connection)
        if fund.rank(actor) == 'intern':
            return [fund.person(fund.account_row(connection, actor['mentor_id']))] if actor['mentor_id'] and fund.enabled(fund.account_row(connection, actor['mentor_id'])) else []
        return [fund.person(row) for row in connection.execute(
            "SELECT id, name, kind, student_rank FROM accounts WHERE kind='student' AND active=1 AND registration_status='approved' AND pinyin_ready=1 ORDER BY name, id"
        )]

    @app.get('/api/funding/admin')
    def settings(request: Request, connection=Depends(db)):
        admin(request, connection)
        rules = fund.rules(connection)
        reserved, committed = fund.aggregate(connection, rules['currency']) if rules else (0, 0)
        relationships = connection.execute('SELECT student_id, leader_id FROM funding_leaders ORDER BY student_id').fetchall()
        return dict(rules=rules, budget=dict(reserved=reserved, committed=committed, available=rules['budget'] - reserved - committed if rules else None),
                    currency=rules['currency'] if rules else fund.DEFAULT_CURRENCY,
                    defaults=dict(review_days=fund.REVIEW_DAYS, revision_days=fund.REVISION_DAYS),
                    relationships=[dict(row) for row in relationships],
                    versions=[dict(id=row['id'], created_at=row['created_at'], payload=fund.rules(connection, row['id'])) for row in connection.execute(
                        'SELECT id, created_at FROM funding_rules ORDER BY id DESC LIMIT 20').fetchall()],
                    mail=dict(enabled=bool(os.getenv('OPENDCAI_SMTP_HOST')), statuses=[dict(row) for row in connection.execute(
                        'SELECT status, COUNT(*) AS total FROM funding_email_jobs GROUP BY status')]),
                    audit=[dict(row, details=json.loads(row['details'])) for row in connection.execute('SELECT * FROM funding_audit ORDER BY id DESC LIMIT 100')])

    @app.put('/api/funding/admin/rules')
    def save_rules(data: fund.Rules, request: Request, connection=Depends(db)):
        actor = admin(request, connection, True)
        with connection:
            prior = fund.rules(connection)
            currency = prior['currency'] if prior else fund.DEFAULT_CURRENCY
            reserved, committed = fund.aggregate(connection, currency)
            if data.budget < reserved + committed:
                fund.fail(409, '预算不能低于当前预占与已批准承诺。')
            payload = dict(data.model_dump(), currency=currency)
            if prior and all(prior[key] == value for key, value in payload.items()):
                return dict(id=prior['id'])
            row = connection.execute('INSERT INTO funding_rules (payload, reason, actor_id, created_at) VALUES (?, ?, ?, ?) RETURNING id',
                                     (fund.pack(payload), '保存金额阈值与预算', actor['id'], now())).fetchone()
            fund.audit(connection, actor['id'], 'rule', row['id'], 'new_version', previous=prior['id'] if prior else None)
        return dict(id=row['id'])

    @app.put('/api/funding/admin/leaders/{member_id}')
    def set_leader(member_id: fund.Id, data: fund.Leader, request: Request, connection=Depends(db)):
        actor = admin(request, connection, True)
        with connection:
            account = fund.account_row(connection, member_id)
            leader = fund.account_row(connection, data.leader_id)
            if not account or fund.rank(account) == 'admin' or (data.leader_id is not None and (
                member_id == data.leader_id or not fund.enabled(leader) or fund.rank(leader) != 'senior'
            )):
                fund.fail(400, '所属 leader 必须是另一位有效的 senior。')
            old = connection.execute('SELECT leader_id FROM funding_leaders WHERE student_id=?', (member_id,)).fetchone()
            if (old[0] if old else None) == data.leader_id:
                return {'message': '所属 leader 未变化。'}
            in_flight = connection.execute(
                "SELECT r.* FROM funding_requests r JOIN funding_applicants a ON a.request_id=r.id AND a.version=r.version "
                "WHERE a.account_id=? AND r.status IN ('leaders','teacher','revision')", (member_id,),
            ).fetchall()
            if in_flight and not data.reroute:
                fund.fail(409, '存在在途申请，请明确勾选重新分配评审；原评审将保留但不再计票。')
            if data.leader_id is None:
                connection.execute('DELETE FROM funding_leaders WHERE student_id=?', (member_id,))
            else:
                connection.execute('INSERT INTO funding_leaders VALUES (?, ?) ON CONFLICT(student_id) DO UPDATE SET leader_id=excluded.leader_id',
                                   (member_id, data.leader_id))
            fund.audit(connection, actor['id'], 'account', member_id, 'leader_change',
                       old=old[0] if old else None, new=data.leader_id, reason=data.reason.strip() or '调整所属 leader')
            for item in in_flight:
                content = fund.payload_for(connection, item)
                version = item['version'] + 1
                connection.execute('UPDATE funding_requests SET version=? WHERE id=?', (version, item['id']))
                connection.execute('INSERT INTO funding_versions VALUES (?, ?, ?, ?, ?, ?)',
                                   (item['id'], version, fund.pack(content), item['amount'], actor['id'], now()))
                carry_material(connection, item['id'], item['version'], version)
                if item['status'] == 'revision':
                    for snapshot in connection.execute('SELECT account_id, leader_id FROM funding_applicants WHERE request_id=? AND version=?',
                                                       (item['id'], item['version'])).fetchall():
                        connection.execute('INSERT INTO funding_applicants VALUES (?, ?, ?, ?)',
                                           (item['id'], version, snapshot['account_id'],
                                            data.leader_id if snapshot['account_id'] == member_id else snapshot['leader_id']))
                    continue
                project = connection.execute('SELECT * FROM funding_projects WHERE id=?', (item['project_id'],)).fetchone()
                applicants = fund.applicant_snapshot(connection, item, project, content)
                policy = fund.rules(connection, item['rule_id'])
                fund.assign_round(connection, dict(item, version=version), applicants, fund.reviewer_snapshot(connection, applicants),
                                  fund.estimate(connection, item, item['amount'], policy), policy, actor['id'], reroute=True)
        return {'message': '所属 leader 已更新。'}

    def save_project(connection, actor, data, project_id=None):
        existing = None if project_id is None else fund.project_row(connection, project_id, actor)
        status = data.status or (existing['status'] if existing else 'active')
        owner = existing['owner_id'] if existing else actor['id']
        if not fund.owns(actor, owner):
            fund.fail(403, '只有项目负责人或老师可以修改项目。')
        previous = fund.project_members(connection, project_id) if existing else set()
        participants = (set(data.participant_ids) if data.participant_ids is not None else previous) - {owner}
        if fund.rank(actor) == 'intern' and participants - previous - {actor['mentor_id']}:
            fund.fail(403, '实习生只能从可见成员中选择参与人。')
        if any(not fund.enabled(fund.account_row(connection, member)) for member in participants - previous):
            fund.fail(400, '只能新增有效成员作为参与人。')
        if existing and status in ('closed', 'archived') and connection.execute(
            "SELECT 1 FROM funding_requests WHERE project_id=? AND status IN ('leaders','teacher','revision')", (project_id,),
        ).fetchone():
            fund.fail(409, '请先处理项目中的在途申请。')
        if existing and previous - participants:
            for member in previous - participants:
                if connection.execute(
                    "SELECT 1 FROM funding_requests r JOIN funding_applicants a ON a.request_id=r.id AND a.version=r.version "
                    "WHERE r.project_id=? AND a.account_id=? AND r.status IN ('leaders','teacher','revision')",
                    (project_id, member),
                ).fetchone():
                    fund.fail(409, '该成员仍有本项目在途申请。')
        values = (fund.clean(data.name), data.note.strip() if data.note is not None else (existing['note'] if existing else ''), status)
        if existing:
            connection.execute('UPDATE funding_projects SET name=?, note=?, status=? WHERE id=?',
                               (*values, project_id))
            connection.execute('DELETE FROM funding_project_members WHERE project_id=?', (project_id,))
        else:
            project_id = connection.execute("INSERT INTO funding_projects (name, note, status, owner_id, created_at, topic, question, goal, tags, results_url) "
                                            "VALUES (?, ?, ?, ?, ?, '', '', '', '', '') RETURNING id", (*values, owner, now())).fetchone()[0]
        connection.executemany('INSERT INTO funding_project_members VALUES (?, ?)', ((project_id, member) for member in participants))
        fund.audit(connection, actor['id'], 'project', project_id, 'update' if existing else 'create', status=status, participants=sorted(participants))
        return dict(id=project_id)

    @app.post('/api/funding/projects', status_code=201)
    def create_project(data: fund.Project, request: Request, connection=Depends(db)):
        actor = account_for(request, connection, fresh=True)
        with connection:
            return save_project(connection, actor, data)

    @app.put('/api/funding/projects/{project_id}')
    def edit_project(project_id: fund.Id, data: fund.Project, request: Request, connection=Depends(db)):
        actor = account_for(request, connection, fresh=True)
        with connection:
            return save_project(connection, actor, data, project_id)

    @app.get('/api/funding/projects/{project_id}')
    def get_project(project_id: fund.Id, request: Request, connection=Depends(db)):
        actor = account_for(request, connection)
        project = fund.project_row(connection, project_id, actor)
        progress = [dict(row, author=fund.person(fund.account_row(connection, row['author_id']))) for row in connection.execute(
            'SELECT * FROM funding_updates WHERE project_id=? ORDER BY id DESC', (project_id,))]
        requests = [dict(row, **fund.ledger_totals(connection, row['id'])) for row in connection.execute(
            'SELECT id, amount, status, currency, approved_amount, version, created_at FROM funding_requests WHERE project_id=? '
            "AND (status!='draft' OR owner_id=? OR creator_id=? OR ?) ORDER BY id DESC", (project_id, actor['id'], actor['id'], fund.rank(actor) == 'admin'))]
        policy = fund.rules(connection)
        return dict(project=fund.project_json(connection, project, actor), updates=progress, requests=requests,
                    currency=policy['currency'] if policy else fund.DEFAULT_CURRENCY)

    @app.put('/api/funding/projects/{project_id}/owner')
    def transfer(project_id: fund.Id, data: fund.Transfer, request: Request, connection=Depends(db)):
        actor = admin(request, connection, True)
        with connection:
            project = fund.project_row(connection, project_id, actor)
            account = fund.account_row(connection, data.owner_id)
            if not fund.enabled(account) or fund.rank(account) == 'admin' or account['id'] == project['owner_id']:
                fund.fail(400, '请选择另一位已启用的学生作为负责人。')
            if connection.execute("SELECT 1 FROM funding_requests WHERE project_id=? AND status IN ('draft','leaders','teacher','revision')",
                                  (project_id,)).fetchone():
                fund.fail(409, '请先处理该项目当前的草稿和在途申请。')
            connection.execute('UPDATE funding_projects SET owner_id=? WHERE id=?', (data.owner_id, project_id))
            connection.execute('DELETE FROM funding_project_members WHERE project_id=? AND account_id=?', (project_id, data.owner_id))
            fund.audit(connection, actor['id'], 'project', project_id, 'transfer', old=project['owner_id'], new=data.owner_id,
                       reason=data.reason.strip() or '项目交接')
        return {'message': '已转交负责人，历史申请归属保持不变。'}

    @app.post('/api/funding/projects/{project_id}/updates', status_code=201)
    def add_update(project_id: fund.Id, data: fund.Activity, request: Request, connection=Depends(db)):
        actor = account_for(request, connection, fresh=True)
        with connection:
            project = fund.project_row(connection, project_id, actor)
            if project['status'] == 'archived':
                fund.fail(409, '项目已归档。')
            if data.kind == 'progress' and not (fund.owns(actor, project['owner_id']) or actor['id'] in fund.project_members(connection, project_id)):
                fund.fail(403, '只有项目成员可以发布进度。')
            if data.parent_id is not None and (data.kind != 'comment' or not connection.execute(
                "SELECT 1 FROM funding_updates WHERE id=? AND project_id=? AND kind='progress'", (data.parent_id, project_id),
            ).fetchone()):
                fund.fail(404, '进度记录不存在。')
            connection.execute('INSERT INTO funding_updates (project_id, author_id, kind, parent_id, body, created_at) VALUES (?, ?, ?, ?, ?, ?)',
                               (project_id, actor['id'], data.kind, data.parent_id, fund.clean(data.body), now()))
        return {'message': '已发布。'}

    def content(data, connection, project):
        participants = set(data.participant_ids) - {project['owner_id']}
        if not participants.issubset(fund.project_members(connection, project['id'])):
            fund.fail(400, '请选择该项目的参与人。')
        return dict(data.model_dump(mode='json'), note=data.note.strip(), participant_ids=sorted(participants))

    @app.post('/api/funding/projects/{project_id}/requests', status_code=201)
    def add_request(project_id: fund.Id, data: fund.Proposal, request: Request, connection=Depends(db)):
        actor = account_for(request, connection, fresh=True)
        with connection:
            project = fund.project_row(connection, project_id, actor)
            if not fund.can_start_project_request(connection, actor, project) or project['status'] not in ('draft', 'active', 'paused'):
                fund.fail(403, '只有项目负责人、参与该项目的实习生或老师可以创建申请。')
            policy = fund.rules(connection)
            currency = policy['currency'] if policy else fund.DEFAULT_CURRENCY
            proposal = content(data, connection, project)
            row = connection.execute(
                "INSERT INTO funding_requests (project_id, owner_id, creator_id, currency, amount, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, 'draft', ?) RETURNING id",
                (project_id, project['owner_id'], actor['id'], currency, data.amount, now()),
            ).fetchone()
            connection.execute('INSERT INTO funding_versions VALUES (?, 1, ?, ?, ?, ?)',
                               (row['id'], fund.pack(proposal), data.amount, actor['id'], now()))
            fund.audit(connection, actor['id'], 'request', row['id'], 'draft')
        return dict(id=row['id'])

    @app.put('/api/funding/requests/{request_id}')
    def edit_request(request_id: fund.Id, data: fund.Proposal, request: Request, connection=Depends(db)):
        actor = account_for(request, connection, fresh=True)
        with connection:
            item, project = fund.request_row(connection, request_id, actor)
            if (not fund.owns(actor, item['owner_id']) and actor['id'] != item['creator_id']) or item['status'] not in ('draft', 'revision') or item['frozen']:
                fund.fail(403, '此申请当前不可修改。')
            if item['status'] == 'revision' and now() >= (item['deadline'] or 0):
                fund.fail(409, '已超过补充期限。')
            previous = fund.payload_for(connection, item)
            value = content(data, connection, project)
            if 'start_date' not in previous:
                value['legacy'] = previous
            elif 'legacy' in previous:
                value['legacy'] = previous['legacy']
            data_json = fund.pack(value)
            if item['status'] == 'draft':
                connection.execute('UPDATE funding_versions SET content=?, amount=?, author_id=?, created_at=? WHERE request_id=? AND version=?',
                                   (data_json, data.amount, actor['id'], now(), request_id, item['version']))
                connection.execute('UPDATE funding_requests SET amount=? WHERE id=?', (data.amount, request_id))
            else:
                connection.execute('INSERT INTO funding_versions VALUES (?, ?, ?, ?, ?, ?)',
                                   (request_id, item['version'] + 1, data_json, data.amount, actor['id'], now()))
                carry_material(connection, request_id, item['version'], item['version'] + 1)
                connection.execute('UPDATE funding_requests SET version=? WHERE id=?', (item['version'] + 1, request_id))
                connection.execute('INSERT INTO funding_applicants SELECT request_id, ?, account_id, leader_id FROM funding_applicants '
                                   'WHERE request_id=? AND version=?', (item['version'] + 1, request_id, item['version']))
            fund.audit(connection, actor['id'], 'request', request_id, 'save_content')
        return {'message': '已保存。'}

    @app.get('/api/funding/requests/{request_id}')
    def get_request(request_id: fund.Id, request: Request, connection=Depends(db)):
        actor = account_for(request, connection)
        item, project = fund.request_row(connection, request_id, actor)
        return dict(request=request_view(connection, item, actor), project=fund.project_json(connection, project, actor))

    def preview_submission(connection, item, project, actor):
        if not fund.owns(actor, item['owner_id']) or item['status'] not in ('draft', 'revision') or item['frozen']:
            fund.fail(403, '此申请当前不可提交。')
        if project['status'] != 'active':
            fund.fail(409, '请先将项目设为进行中。')
        if item['owner_id'] != project['owner_id']:
            fund.fail(409, '项目负责人已变更，请由新负责人另建申请。')
        if item['status'] == 'revision' and now() >= (item['deadline'] or 0):
            fund.fail(409, '已超过补充期限。')
        latest = fund.require_rules(connection)
        policy = fund.rules(connection, item['rule_id']) or latest
        if item['currency'] != latest['currency']:
            fund.fail(409, '草稿币种已过时，请新建草稿。')
        data = fund.payload_for(connection, item)
        if not data.get('start_date') or not data.get('end_date'):
            fund.fail(400, '请先编辑申请并补齐起止日期。')
        members = fund.applicant_snapshot(connection, item, project, data)
        reviewers = fund.reviewer_snapshot(connection, members)
        metrics = fund.estimate(connection, item, data['amount'], dict(policy, budget=latest['budget']))
        fund.check_submission(connection, item)
        fund.check_capacity(metrics, data['amount'])
        return data, members, reviewers, metrics, policy

    @app.get('/api/funding/requests/{request_id}/preview')
    def preview(request_id: fund.Id, request: Request, connection=Depends(db)):
        actor = account_for(request, connection)
        item, project = fund.request_row(connection, request_id, actor)
        data, _members, reviewers, metrics, policy = preview_submission(connection, item, project, actor)
        number = sum(not reason for reason in reviewers.values())
        teacher = metrics['tier'] == 3 or number < fund.MINIMUM_REVIEWERS
        if fund.rank(actor) != 'admin':
            metrics.pop('available', None)
        return dict(metrics, amount=data['amount'], deadline=now() + fund.REVIEW_DAYS * fund.DAY,
                    teacher=teacher, rule_id=policy['id'],
                    required_votes=None if teacher else fund.required_votes(metrics['tier'], number))

    @app.post('/api/funding/requests/{request_id}/attachments', status_code=201)
    def attach(request_id: fund.Id, data: Attachment, request: Request, connection=Depends(db)):
        actor = account_for(request, connection, fresh=True)
        with connection:
            item, _project = fund.request_row(connection, request_id, actor)
            if (not fund.owns(actor, item['owner_id']) and actor['id'] != item['creator_id']) or item['status'] not in ('draft', 'revision') or item['frozen']:
                fund.fail(403, '此申请当前不能上传材料。')
            if item['status'] == 'revision' and now() >= (item['deadline'] or 0):
                fund.fail(409, '已超过补充期限。')
            name = data.name.strip()
            if not name or any(ord(char) < 32 or char in '/\\' for char in name):
                fund.fail(400, '文件名无效。')
            try:
                delivered = base64.b64decode(data.content, validate=True)
            except (ValueError, binascii.Error):
                fund.fail(400, '文件内容无效。')
            extension = name.rsplit('.', 1)[-1].lower()
            if not 0 < len(delivered) <= 1048576 or not (
                extension == 'pdf' and delivered.startswith(b'%PDF-')
                or extension == 'png' and delivered.startswith(b'\x89PNG\r\n\x1a\n')
                or extension in ('jpeg', 'jpg') and delivered.startswith(b'\xff\xd8\xff')
            ):
                fund.fail(400, '只支持 1 MiB 以内的 PDF、PNG、JPEG。')
            count = connection.execute('SELECT COUNT(*) FROM funding_attachments WHERE request_id=? AND version=?',
                                       (request_id, item['version'])).fetchone()[0]
            if count >= 5:
                fund.fail(409, '每个版本最多五个附件。')
            version = item['version']
            if item['status'] == 'revision' and connection.execute(
                'SELECT 1 FROM funding_reviewers WHERE request_id=? AND version=?', (request_id, version),
            ).fetchone():
                previous = version
                version += 1
                connection.execute('INSERT INTO funding_versions SELECT request_id, ?, content, amount, ?, ? FROM funding_versions WHERE request_id=? AND version=?',
                                   (version, actor['id'], now(), request_id, previous))
                carry_material(connection, request_id, previous, version)
                connection.execute('INSERT INTO funding_applicants SELECT request_id, ?, account_id, leader_id FROM funding_applicants '
                                   'WHERE request_id=? AND version=?', (version, request_id, previous))
                connection.execute('UPDATE funding_requests SET version=? WHERE id=?', (version, request_id))
            connection.execute('INSERT INTO funding_attachments (request_id, version, name, content, created_at) VALUES (?, ?, ?, ?, ?)',
                               (request_id, version, name, delivered, now()))
            fund.audit(connection, actor['id'], 'request', request_id, 'attachment', version=version)
        return {'message': '材料已上传。'}

    def carry_material(connection, request_id, old_version, version):
        connection.execute('INSERT INTO funding_attachments (request_id, version, name, content, created_at) '
                           'SELECT request_id, ?, name, content, created_at FROM funding_attachments WHERE request_id=? AND version=?',
                           (version, request_id, old_version))

    @app.get('/api/funding/requests/{request_id}/attachments/{attachment_id}')
    def attachment(request_id: fund.Id, attachment_id: fund.Id, request: Request, connection=Depends(db)):
        actor = account_for(request, connection)
        item, _project = fund.request_row(connection, request_id, actor)
        row = connection.execute('SELECT name, content FROM funding_attachments WHERE id=? AND request_id=? AND (version=? OR ?)',
                                 (attachment_id, request_id, item['version'], fund.rank(actor) == 'admin')).fetchone()
        if not row:
            fund.fail(404, '材料不存在或不可见。')
        return Response(row['content'], media_type='application/octet-stream',
                        headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(row['name'], safe='')})

    @app.post('/api/funding/requests/{request_id}/submit')
    def submit(request_id: fund.Id, request: Request, connection=Depends(db)):
        actor = account_for(request, connection, fresh=True)
        with connection:
            item, project = fund.request_row(connection, request_id, actor)
            data, members, reviewers, metrics, policy = preview_submission(connection, item, project, actor)
            if item['status'] == 'revision':
                version = item['version'] + 1
                connection.execute('INSERT INTO funding_versions VALUES (?, ?, ?, ?, ?, ?)',
                                   (request_id, version, fund.pack(data), data['amount'], actor['id'], now()))
                carry_material(connection, request_id, item['version'], version)
                connection.execute('UPDATE funding_requests SET amount=?, version=? WHERE id=?', (data['amount'], version, request_id))
                item = dict(item, version=version)
            fund.assign_round(connection, item, members, reviewers, metrics, policy, actor['id'])
        return {'message': '已提交经费申请。'}

    @app.post('/api/funding/requests/{request_id}/withdraw')
    def withdraw(request_id: fund.Id, request: Request, connection=Depends(db)):
        actor = account_for(request, connection, fresh=True)
        with connection:
            item, _project = fund.request_row(connection, request_id, actor)
            owner = fund.owns(actor, item['owner_id'])
            if not (owner or actor['id'] == item['creator_id'] and item['status'] == 'draft') or item['status'] not in (*fund.OPEN, 'draft') or item['frozen']:
                fund.fail(403, '此申请不可撤回。')
            fund.finalize(connection, item, 'withdrawn', actor['id'], '申请已撤回。')
        return {'message': '已撤回。'}

    @app.post('/api/funding/requests/{request_id}/vote')
    def vote(request_id: fund.Id, data: fund.Vote, request: Request, connection=Depends(db)):
        actor = account_for(request, connection, fresh=True)
        with connection:
            item, _project = fund.request_row(connection, request_id, actor)
            review = connection.execute('SELECT excluded_reason FROM funding_reviewers WHERE request_id=? AND version=? AND reviewer_id=?',
                                        (request_id, item['version'], actor['id'])).fetchone()
            if fund.rank(actor) != 'senior' or not review or review[0]:
                fund.fail(403, '你没有本轮正式评审资格。')
            if item['status'] not in ('leaders', 'teacher') or item['frozen'] or now() >= (item['deadline'] or 0):
                fund.fail(409, '本轮评审已截止或锁定。')
            if data.decision == 'adjust' and data.amount is None:
                fund.fail(400, '请填写建议金额。')
            connection.execute('INSERT INTO funding_votes (request_id, version, reviewer_id, decision, amount, reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
                               (request_id, item['version'], actor['id'], data.decision, data.amount if data.decision == 'adjust' else None, fund.clean(data.reason), now()))
            fund.audit(connection, actor['id'], 'request', request_id, 'vote', version=item['version'])
            fund.settlement(connection, item)
        return {'message': '评审意见已保存。'}

    @app.put('/api/funding/requests/{request_id}/decision')
    def decide(request_id: fund.Id, data: fund.Judgment, request: Request, connection=Depends(db)):
        actor = admin(request, connection, True)
        with connection:
            item, _project = fund.request_row(connection, request_id, actor)
            action = data.decision
            reason = data.reason.strip() or {
                'approve': '老师批准', 'reject': '老师拒绝', 'revision': '退回补充',
                'pause': '暂停处理', 'freeze': '冻结额度', 'unfreeze': '恢复处理',
            }[action]
            if action in ('freeze', 'unfreeze', 'pause'):
                if item['status'] not in (*fund.OPEN, 'approved'):
                    fund.fail(409, '当前状态不可冻结。')
                connection.execute('UPDATE funding_requests SET frozen=?, public_note=? WHERE id=?',
                                   (int(action != 'unfreeze'), data.public_note.strip(), request_id))
                fund.audit(connection, actor['id'], 'request', request_id, action, reason=reason)
            elif item['frozen'] or item['status'] not in fund.OPEN:
                fund.fail(409, '此申请当前不可裁决。')
            elif action == 'revision':
                public_note = fund.clean(data.public_note)
                connection.execute("UPDATE funding_requests SET status='revision', deadline=?, public_note=? WHERE id=?",
                                   (now() + fund.REVISION_DAYS * fund.DAY, public_note, request_id))
                fund.audit(connection, actor['id'], 'request', request_id, 'revision', reason=reason)
                fund.notify(connection, item['owner_id'], request_id, f'revision:{item["version"]}', '老师要求补充经费申请。')
            elif action == 'reject':
                fund.finalize(connection, item, 'rejected', actor['id'], data.public_note.strip(), audit_reason=reason)
            else:
                amount = data.amount if data.amount is not None else item['amount']
                latest, policy = fund.require_rules(connection), fund.rules(connection, item['rule_id'])
                metrics = fund.estimate(connection, item, amount, dict(policy, budget=latest['budget']))
                fund.check_capacity(metrics, amount)
                connection.execute('UPDATE funding_requests SET tier=? WHERE id=?', (metrics['tier'], request_id))
                fund.finalize(connection, item, 'approved', actor['id'], data.public_note.strip(), approved=amount, audit_reason=reason)
        return {'message': '老师决定已记录。'}

    @app.post('/api/funding/requests/{request_id}/ledger', status_code=201)
    def ledger(request_id: fund.Id, data: fund.Ledger, request: Request, connection=Depends(db)):
        actor = admin(request, connection, True)
        with connection:
            item, _project = fund.request_row(connection, request_id, actor)
            if item['status'] != 'approved' or (item['frozen'] and data.kind in ('issued', 'released')):
                fund.fail(409, '必须先批准且未冻结，才可登记发放或撤销。')
            totals = fund.ledger_totals(connection, request_id)
            pending = item['approved_amount'] - totals['issued'] - totals['released']
            amount, platform, reference, original = data.amount, data.platform.strip(), data.reference.strip(), None
            if data.kind == 'issued':
                if connection.execute("SELECT 1 FROM funding_ledger WHERE kind='issued' AND platform=? AND reference=?", (platform, reference)).fetchone():
                    fund.fail(409, '该平台记录已经登记。')
                if not platform or not reference or pending <= 0 or amount not in (None, pending):
                    fund.fail(400, '请输入平台和登记编号；系统按全部待发金额登记。')
                amount = pending
            elif data.kind == 'released':
                if amount is None or not 0 < amount <= pending:
                    fund.fail(400, '只能撤销尚未发放的额度。')
            elif data.kind == 'consumption':
                if amount is None or amount > totals['issued']:
                    fund.fail(400, '已登记消耗不能超过净发放额。')
            else:
                original = connection.execute("SELECT * FROM funding_ledger WHERE id=? AND request_id=? AND kind='issued'",
                                              (data.reverses_id, request_id)).fetchone()
                if not original or connection.execute('SELECT 1 FROM funding_ledger WHERE reverses_id=?', (data.reverses_id,)).fetchone():
                    fund.fail(409, '原发放记录无效或已冲正。')
                amount = original['amount']
                if totals['consumption'] is not None and totals['consumption'] > totals['issued'] - amount:
                    fund.fail(409, '不能冲正已发生的消耗。')
            reason = data.reason.strip() or {'issued': '登记整笔发放', 'reversed': '冲正发放', 'released': '撤销未发额度', 'consumption': '登记累计消耗'}[data.kind]
            row = connection.execute('INSERT INTO funding_ledger (request_id, actor_id, kind, amount, platform, reference, reason, reverses_id, created_at) '
                                     'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id',
                                     (request_id, actor['id'], data.kind, amount, platform, reference, reason,
                                      original['id'] if original else None, now())).fetchone()
            fund.audit(connection, actor['id'], 'request', request_id, data.kind, ledger_id=row['id'], amount=amount, reason=reason)
            if data.kind in ('issued', 'reversed', 'released'):
                fund.notify(connection, item['owner_id'], request_id, f'ledger:{row["id"]}', '经费发放或额度记录已更新。')
        return dict(id=row['id'])

    @app.get('/api/funding/tasks')
    def tasks(request: Request, connection=Depends(db)):
        actor = account_for(request, connection)
        uid = actor['id']
        if fund.rank(actor) == 'senior':
            rows = connection.execute(
                "SELECT r.id, p.name, r.deadline, r.currency, r.amount FROM funding_requests r JOIN funding_projects p ON p.id=r.project_id "
                "JOIN funding_reviewers v ON v.request_id=r.id AND v.version=r.version "
                "WHERE v.reviewer_id=? AND v.excluded_reason='' AND r.status IN ('leaders','teacher') AND r.frozen=0 AND r.deadline>? "
                "AND NOT EXISTS(SELECT 1 FROM funding_votes WHERE request_id=r.id AND version=r.version AND reviewer_id=?)",
                (uid, now(), uid),
            )
        elif fund.rank(actor) == 'admin':
            rows = connection.execute(
                "SELECT r.id, p.name, r.deadline, r.currency, r.amount, r.status FROM funding_requests r JOIN funding_projects p ON p.id=r.project_id "
                "WHERE r.status='teacher' OR (r.status='approved' AND r.approved_amount > "
                "COALESCE((SELECT SUM(CASE kind WHEN 'issued' THEN amount WHEN 'reversed' THEN -amount WHEN 'released' THEN amount ELSE 0 END) "
                "FROM funding_ledger WHERE request_id=r.id),0)) ORDER BY r.id DESC")
        else:
            rows = []
        notices = connection.execute(
            'SELECT n.*, e.status AS email_status FROM funding_notices n LEFT JOIN funding_email_jobs e ON e.notice_id=n.id '
            'WHERE account_id=? ORDER BY n.id DESC LIMIT 100', (uid,),
        )
        email = connection.execute('SELECT email FROM funding_contacts WHERE account_id=?', (uid,)).fetchone()
        return dict(tasks=[dict(row) for row in rows], notices=[dict(row) for row in notices],
                    email=email[0] if email else '', smtp_enabled=bool(os.getenv('OPENDCAI_SMTP_HOST')))

    @app.put('/api/funding/contact')
    def contact(data: Contact, request: Request, connection=Depends(db)):
        actor = account_for(request, connection, fresh=True)
        email = data.email.strip()
        if email and (email.count('@') != 1 or any(char.isspace() or ord(char) < 33 for char in email)
                      or not all(email.split('@')) or any(char in email for char in '<>,;')):
            fund.fail(400, '邮箱格式无效。')
        with connection:
            connection.execute('INSERT INTO funding_contacts VALUES (?, ?) ON CONFLICT(account_id) DO UPDATE SET email=excluded.email',
                               (actor['id'], email))
        return {'message': '邮件设置已更新。'}

    @app.post('/api/funding/notices/{notice_id}/read')
    def read_notice(notice_id: fund.Id, request: Request, connection=Depends(db)):
        actor = account_for(request, connection, fresh=True)
        with connection:
            connection.execute('UPDATE funding_notices SET read_at=COALESCE(read_at, ?) WHERE id=? AND account_id=?',
                               (now(), notice_id, actor['id']))
        return {'message': '已读。'}
