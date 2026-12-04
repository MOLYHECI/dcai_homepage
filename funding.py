import json
import os
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator

from workspace_store import now

MAX_MONEY = 1_000_000_000_000
Money = Annotated[int, Field(strict=True, ge=1, le=MAX_MONEY)]
Id = Annotated[int, Field(ge=0, le=9223372036854775807)]
ProjectStatus = Literal['draft', 'active', 'paused', 'closed', 'archived']
OPEN = ('leaders', 'teacher', 'revision')
DAY = 86400
DEFAULT_CURRENCY = 'CNY'
PROJECT_DAYS = 30
REVIEW_DAYS = 7
REVISION_DAYS = 14
FREQUENCY_DAYS = 7
MINIMUM_REVIEWERS = 3
PROJECT_INFLIGHT = 1
SUBMISSION_LIMITS = {
    'minor': {'inflight': 2, 'submissions': 2},
    'intern': {'inflight': 2, 'submissions': 2},
    'senior': {'inflight': None, 'submissions': None},
}


class Rules(BaseModel):
    small: Money
    medium: Money
    budget: Money

    @model_validator(mode='after')
    def validate_edges(self):
        if self.small >= self.medium:
            raise ValueError('小额上限须小于中额上限。')
        return self


class Project(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=2000)
    status: ProjectStatus | None = None
    participant_ids: list[Id] | None = Field(default=None, max_length=100)


class Proposal(BaseModel):
    amount: Money
    start_date: date
    end_date: date
    note: str = Field(default='', max_length=2000)
    participant_ids: list[Id] = Field(default_factory=list, max_length=30)

    @model_validator(mode='after')
    def validate_dates(self):
        if self.end_date < self.start_date:
            raise ValueError('结束日期不能早于开始日期。')
        return self


class Activity(BaseModel):
    kind: Literal['progress', 'comment']
    body: str = Field(min_length=1, max_length=2500)
    parent_id: Id | None = None


class Transfer(BaseModel):
    owner_id: Id
    reason: str = Field(default='项目交接', max_length=500)


class Leader(BaseModel):
    leader_id: Id | None
    reason: str = Field(default='调整所属 leader', max_length=500)
    reroute: bool = False


class Vote(BaseModel):
    decision: Literal['approve', 'adjust', 'reject']
    reason: str = Field(min_length=1, max_length=1500)
    amount: Money | None = None


class Judgment(BaseModel):
    decision: Literal['approve', 'reject', 'revision', 'pause', 'freeze', 'unfreeze']
    reason: str = Field(default='', max_length=1500)
    public_note: str = Field(default='', max_length=1500)
    amount: Money | None = None


class Ledger(BaseModel):
    kind: Literal['issued', 'reversed', 'released', 'consumption']
    amount: Annotated[int, Field(strict=True, ge=0, le=MAX_MONEY)] | None = None
    platform: str = Field(default='', max_length=100)
    reference: str = Field(default='', max_length=150)
    reason: str = Field(default='', max_length=1000)
    reverses_id: Id | None = None


def fail(status, message):
    raise HTTPException(status, message)


def clean(value):
    value = value.strip()
    if not value:
        fail(400, '请填写必填内容。')
    return value


def pack(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


def init_funding(connection):
    connection.executescript(Path(__file__).with_name('funding.sql').read_text())
    with connection:
        if 'note' not in {row[1] for row in connection.execute('PRAGMA table_info(funding_projects)')}:
            connection.execute("ALTER TABLE funding_projects ADD COLUMN note TEXT NOT NULL DEFAULT ''")


def rank(account):
    return 'admin' if account['kind'] == 'admin' else account['student_rank']


def account_row(db, account_id):
    return db.execute(
        'SELECT id, name, username, kind, student_rank, active, registration_status, pinyin_ready, mentor_id FROM accounts WHERE id = ?',
        (account_id,),
    ).fetchone()


def enabled(account):
    return account and account['active'] and account['registration_status'] == 'approved'


def person(account):
    if not account:
        return None
    return dict(id=account['id'], name=account['name'], rank=rank(account))


def rules(db, rule_id=None):
    row = (db.execute('SELECT * FROM funding_rules WHERE id = ?', (rule_id,)).fetchone() if rule_id
           else db.execute('SELECT * FROM funding_rules ORDER BY id DESC LIMIT 1').fetchone())
    if not row:
        return None
    saved = json.loads(row['payload'])
    return dict(id=row['id'], currency=saved.get('currency', DEFAULT_CURRENCY), small=saved['small'],
                medium=saved['medium'], budget=saved['budget'])


def require_rules(db):
    policy = rules(db)
    if not policy:
        fail(409, '老师尚未配置金额边界和预算。可以先保存草稿。')
    return policy


def audit(db, actor, entity, entity_id, action, **details):
    db.execute('INSERT INTO funding_audit (actor_id, entity, entity_id, action, details, created_at) VALUES (?, ?, ?, ?, ?, ?)',
               (actor, entity, entity_id, action, pack(details), now()))


def notify(db, user_id, request_id, event, message):
    row = db.execute(
        'INSERT INTO funding_notices (account_id, request_id, event_key, body, created_at) VALUES (?, ?, ?, ?, ?) '
        'ON CONFLICT DO NOTHING RETURNING id', (user_id, request_id, event, message, now()),
    ).fetchone()
    if row:
        contact = db.execute('SELECT email FROM funding_contacts WHERE account_id = ?', (user_id,)).fetchone()
        status = 'queued' if os.getenv('OPENDCAI_SMTP_HOST') and contact and contact['email'] else 'disabled'
        db.execute('INSERT INTO funding_email_jobs (notice_id, status, available_at) VALUES (?, ?, ?)', (row['id'], status, now()))


def project_members(db, project_id):
    return {row['account_id'] for row in db.execute('SELECT account_id FROM funding_project_members WHERE project_id = ?', (project_id,))}


def project_scope(db, account, project):
    if rank(account) == 'admin' or project['owner_id'] == account['id'] or account['id'] in project_members(db, project['id']):
        return True
    return rank(account) != 'intern' and project['status'] != 'draft'


def can_start_project_request(db, account, project):
    return owns(account, project['owner_id']) or (
        rank(account) == 'intern' and account['id'] in project_members(db, project['id'])
    )

def project_row(db, project_id, account):
    project = db.execute('SELECT * FROM funding_projects WHERE id = ?', (project_id,)).fetchone()
    if not project or not project_scope(db, account, project):
        fail(404, '项目不存在或不可见。')
    return project


def owns(account, owner_id):
    return rank(account) == 'admin' or account['id'] == owner_id


def project_json(db, project, account):
    result = dict(project)
    result['owner'] = person(account_row(db, project['owner_id']))
    result['participants'] = [person(account_row(db, member_id)) for member_id in sorted(project_members(db, project['id']))]
    owner = account_row(db, project['owner_id'])
    result['mentor'] = person(account_row(db, owner['mentor_id'])) if rank(owner) == 'intern' and owner['mentor_id'] else None
    result['editable'] = owns(account, project['owner_id'])
    result['can_start_request'] = can_start_project_request(db, account, project)
    return result



def request_row(db, request_id, account):
    item = db.execute('SELECT * FROM funding_requests WHERE id = ?', (request_id,)).fetchone()
    if not item:
        fail(404, '申请不存在或不可见。')
    project = project_row(db, item['project_id'], account)
    if item['status'] == 'draft' and not owns(account, item['owner_id']) and account['id'] != item['creator_id']:
        fail(404, '申请不存在或不可见。')
    return item, project


def payload_for(db, item):
    return json.loads(db.execute('SELECT content FROM funding_versions WHERE request_id = ? AND version = ?',
                                 (item['id'], item['version'])).fetchone()[0])


def proposal_fields(content):
    return dict(amount=content['amount'], start_date=content.get('start_date'), end_date=content.get('end_date') or content.get('expected_date'),
                note=content.get('note', content.get('problem', '')),
                participant_ids=content.get('participant_ids', content.get('coapplicants', [])))


def ledger_totals(db, request_id):
    rows = db.execute('SELECT kind, amount, created_at FROM funding_ledger WHERE request_id = ? ORDER BY id', (request_id,))
    state = dict(issued=0, released=0, consumption=None, consumed_at=None)
    for row in rows:
        if row['kind'] == 'consumption':
            state.update(consumption=row['amount'], consumed_at=row['created_at'])
        elif row['kind'] == 'reversed':
            state['issued'] -= row['amount']
        else:
            state[row['kind']] += row['amount']
    return state


def aggregate(db, currency, request_id=0, *, field=None, field_value=None, days=None):
    sql = ('SELECT COALESCE(SUM(CASE WHEN r.status IN (\'leaders\',\'teacher\',\'revision\') THEN r.amount ELSE 0 END),0), '
           "COALESCE(SUM(CASE WHEN r.status = 'approved' AND (? IS NULL OR r.decided_at >= ?) THEN r.approved_amount - "
           "COALESCE((SELECT SUM(amount) FROM funding_ledger WHERE request_id = r.id AND kind = 'released'),0) ELSE 0 END),0) "
           'FROM funding_requests r WHERE r.currency = ? AND r.id != ?')
    start = now() - days * DAY if days else None
    values = [start, start, currency, request_id]
    if field:
        sql += ' AND r.' + ('project_id' if field == 'project_id' else 'owner_id') + ' = ?'
        values.append(field_value)
    return tuple(db.execute(sql, values).fetchone())


def band(amount, small, medium):
    return 1 if amount <= small else 2 if amount <= medium else 3


def estimate(db, item, amount, policy):
    project_pending, project_approved = aggregate(db, item['currency'], item['id'], field='project_id', field_value=item['project_id'], days=PROJECT_DAYS)
    pending, committed = aggregate(db, item['currency'], item['id'])
    project_total = project_pending + project_approved + amount
    tier = max(item['tier'] or 1, band(project_total, policy['small'], policy['medium']))
    return dict(tier=tier, project_pending=project_pending, project_approved=project_approved, project_total=project_total,
                available=policy['budget'] - pending - committed)


def known_reviewers(db):
    return db.execute(
        "SELECT id FROM accounts WHERE kind = 'student' AND student_rank = 'senior' AND active = 1 "
        "AND registration_status = 'approved' AND pinyin_ready = 1 ORDER BY id",
    )


def applicant_snapshot(db, item, project, content):
    participants = project_members(db, project['id']) | {project['owner_id']}
    applicants = {item['owner_id'], *proposal_fields(content)['participant_ids']}
    if rank(account_row(db, item['creator_id'])) != 'admin':
        applicants.add(item['creator_id'])
    if not applicants.issubset(participants):
        fail(400, '共同申请人必须是此项目的成员。')
    result = {}
    for account_id in sorted(applicants):
        applicant = account_row(db, account_id)
        if not enabled(applicant) or rank(applicant) == 'admin':
            fail(400, '申请人必须是启用的学生账号。')
        if rank(applicant) == 'intern' and not enabled(account_row(db, applicant['mentor_id'])):
            fail(409, '实习生须先绑定有效导师。')
        link = db.execute('SELECT leader_id FROM funding_leaders WHERE student_id = ?', (account_id,)).fetchone()
        leader_id = link['leader_id'] if link else None
        leader = account_row(db, leader_id) if leader_id is not None else None
        if rank(applicant) != 'senior' and (not enabled(leader) or rank(leader) != 'senior'):
            fail(409, f'请先由老师为 {applicant["name"]} 设置有效的所属 leader。')
        result[account_id] = leader_id
    return result


def reviewer_snapshot(db, applicants):
    excluded = {account_id: '申请人本人' for account_id in applicants}
    for leader_id in applicants.values():
        if leader_id is not None and leader_id not in excluded:
            excluded[leader_id] = '申请人的所属 leader'
    return {**{row['id']: '' for row in known_reviewers(db)}, **excluded}


def required_votes(tier, number):
    return number if tier == 2 else 2 * number // 3 + 1


def check_capacity(result, amount):
    if result['available'] < amount:
        fail(409, '可用组内预算不足。')


def check_submission(db, item):
    owner = account_row(db, item['owner_id'])
    limit = SUBMISSION_LIMITS[rank(owner)]
    for field, key, maximum in [('owner_id', item['owner_id'], limit['inflight']), ('project_id', item['project_id'], PROJECT_INFLIGHT)]:
        if maximum is None:
            continue
        count = db.execute(f"SELECT COUNT(*) FROM funding_requests WHERE {field} = ? AND id != ? AND status IN ('leaders','teacher','revision')",
                           (key, item['id'])).fetchone()[0]
        if count >= maximum:
            fail(409, '已达到个人或项目的在途申请上限。')
    if limit['submissions'] is not None and not item['first_submitted_at']:
        submitted = db.execute('SELECT first_submitted_at FROM funding_requests WHERE owner_id = ? AND first_submitted_at > ? ORDER BY first_submitted_at',
                               (item['owner_id'], now() - FREQUENCY_DAYS * DAY)).fetchall()
        if len(submitted) >= limit['submissions']:
            fail(409, '已达到滚动提交频率上限，请稍后重试。')


def assign_round(db, item, applicants, reviewers, metrics, policy, actor, *, reroute=False):
    stamp = now()
    count = sum(not reason for reason in reviewers.values())
    status = 'teacher' if metrics['tier'] == 3 or count < MINIMUM_REVIEWERS else 'leaders'
    version = item['version']
    db.executemany('INSERT INTO funding_applicants VALUES (?, ?, ?, ?)',
                   ((item['id'], version, account_id, leader_id) for account_id, leader_id in applicants.items()))
    db.executemany('INSERT INTO funding_reviewers VALUES (?, ?, ?, ?)',
                   ((item['id'], version, reviewer_id, reason) for reviewer_id, reason in reviewers.items()))
    db.execute('UPDATE funding_requests SET status=?, tier=?, rule_id=?, ballot_count=?, deadline=?, '
               'first_submitted_at=COALESCE(first_submitted_at, ?), submitted_at=?, public_note=? WHERE id=?',
               (status, metrics['tier'], policy['id'], count, stamp + REVIEW_DAYS * DAY, stamp, stamp, '', item['id']))
    audit(db, actor, 'request', item['id'], 'reroute' if reroute else 'submit', version=version, tier=metrics['tier'],
          applicants=applicants, reviewers=reviewers, rule_id=policy['id'])
    notify(db, item['owner_id'], item['id'], f'submitted:{version}', '经费申请已提交。')
    for reviewer_id, reason in reviewers.items():
        if not reason:
            notify(db, reviewer_id, item['id'], f'review:{version}', '你有一笔待评审的经费申请。')
    if status == 'teacher':
        notify_teacher(db, item['id'], f'teacher:{version}', '有经费申请待老师处理。')


def notify_teacher(db, request_id, event, message):
    for row in db.execute("SELECT id FROM accounts WHERE kind = 'admin' AND active = 1").fetchall():
        notify(db, row['id'], request_id, event, message)


def decisions(db, item):
    return db.execute(
        "SELECT v.* FROM funding_votes v JOIN funding_reviewers r USING(request_id, version, reviewer_id) "
        "JOIN accounts a ON a.id = v.reviewer_id WHERE v.request_id = ? AND v.version = ? AND r.excluded_reason = '' "
        "AND a.active = 1 AND a.registration_status = 'approved' AND a.kind = 'student' AND a.student_rank = 'senior' "
        "AND v.id = (SELECT MAX(id) FROM funding_votes WHERE request_id=v.request_id AND version=v.version AND reviewer_id=v.reviewer_id)",
        (item['id'], item['version']),
    ).fetchall()


def move_teacher(db, item, reason):
    db.execute("UPDATE funding_requests SET status='teacher' WHERE id=? AND status='leaders'", (item['id'],))
    audit(db, None, 'request', item['id'], 'escalate', reason=reason)
    notify_teacher(db, item['id'], f'teacher:{item["version"]}', '有经费申请待老师处理。')


def finalize(db, item, status, actor, public_note, *, approved=0, audit_reason=''):
    db.execute('UPDATE funding_requests SET status=?, approved_amount=?, public_note=?, decided_at=?, deadline=NULL WHERE id=?',
               (status, approved, public_note, now(), item['id']))
    audit(db, actor, 'request', item['id'], status, reason=audit_reason, amount=approved, version=item['version'])
    messages = {'approved': '申请已批准，等待人工发放。', 'rejected': '申请未通过。', 'withdrawn': '申请已撤回。', 'expired': '申请已超期关闭。'}
    notify(db, item['owner_id'], item['id'], f'{status}:{item["version"]}', messages[status])
    if approved:
        notify_teacher(db, item['id'], f'approved:{item["version"]}', '有已批准的经费申请等待人工发放。')


def settlement(db, item, timestamp=None):
    timestamp = timestamp or now()
    if item['frozen'] or item['status'] not in OPEN:
        return
    if item['status'] == 'revision':
        if item['deadline'] and timestamp >= item['deadline']:
            finalize(db, item, 'expired', None, '补充期限已过。', audit_reason='revision deadline')
        return
    if item['status'] != 'leaders':
        return
    policy = rules(db, item['rule_id'])
    votes = decisions(db, item)
    yes = sum(vote['decision'] == 'approve' for vote in votes)
    number = item['ballot_count']
    active_count = db.execute(
        "SELECT COUNT(*) FROM funding_reviewers r JOIN accounts a ON a.id=r.reviewer_id WHERE r.request_id=? AND r.version=? "
        "AND r.excluded_reason='' AND a.active=1 AND a.kind='student' AND a.student_rank='senior' AND a.registration_status='approved'",
        (item['id'], item['version']),
    ).fetchone()[0]
    if number < MINIMUM_REVIEWERS or active_count != number:
        return move_teacher(db, item, '评审人不足或资格变化')
    if item['tier'] == 2 and any(vote['decision'] != 'approve' for vote in votes):
        return move_teacher(db, item, '中额申请未获全票')
    if len(votes) < number and timestamp < item['deadline']:
        return
    target = required_votes(item['tier'], number)
    if yes >= target:
        current = require_rules(db)
        metrics = estimate(db, item, item['amount'], dict(policy, budget=current['budget']))
        if metrics['tier'] > item['tier'] or metrics['available'] < item['amount']:
            db.execute('UPDATE funding_requests SET tier=? WHERE id=?', (metrics['tier'], item['id']))
            return move_teacher(db, item, '批准前预算或累计档位发生变化')
        finalize(db, item, 'approved', None, '已按经费审批规则批准，等待人工发放。', approved=item['amount'],
                 audit_reason='规则自动结算')
    elif item['tier'] == 1 and yes + number - len(votes) < target:
        db.execute("UPDATE funding_requests SET status='revision', deadline=?, public_note=? WHERE id=?",
                   (timestamp + REVISION_DAYS * DAY, '本轮未达到通过条件，请补充后重新提交。', item['id']))
        audit(db, None, 'request', item['id'], 'revision', reason='小额申请未达到通过门槛')
        notify(db, item['owner_id'], item['id'], f'revision:{item["version"]}', '经费申请需要补充说明。')
    else:
        move_teacher(db, item, '截止时不满足自动通过条件')
