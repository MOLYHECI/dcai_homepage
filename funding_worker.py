import logging
import os
import smtplib
import ssl
import sys
from contextlib import closing
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit

import funding as fund
from workspace_store import connect, now


def settle_due(connection):
    stamp = now()
    connection.execute('BEGIN IMMEDIATE')
    with connection:
        items = connection.execute(
            "SELECT * FROM funding_requests WHERE status IN ('leaders','teacher','revision') AND frozen=0 "
            "AND deadline IS NOT NULL AND deadline <= ? AND (status!='teacher' OR (deadline > ? OR NOT EXISTS ("
            "SELECT 1 FROM funding_notices WHERE request_id=funding_requests.id AND event_key='overdue:'||funding_requests.version"
            "))) ORDER BY deadline LIMIT 100", (stamp + fund.DAY, stamp),
        ).fetchall()
        for item in items:
            if item['deadline'] <= stamp:
                fund.settlement(connection, item, stamp)
                if item['status'] == 'teacher':
                    fund.notify_teacher(connection, item['id'], f'overdue:{item["version"]}', '有经费申请已到评审截止时间。')
                continue
            if item['status'] not in ('leaders', 'teacher'):
                continue
            pending = connection.execute(
                "SELECT r.reviewer_id FROM funding_reviewers r JOIN accounts a ON a.id=r.reviewer_id "
                "WHERE r.request_id=? AND r.version=? AND r.excluded_reason='' AND a.active=1 "
                "AND a.student_rank='senior' AND a.kind='student' AND a.registration_status='approved' "
                "AND NOT EXISTS(SELECT 1 FROM funding_votes WHERE request_id=r.request_id AND version=r.version AND reviewer_id=r.reviewer_id)",
                (item['id'], item['version']),
            ).fetchall()
            for reviewer in pending:
                fund.notify(connection, reviewer[0], item['id'], f'reminder:{item["version"]}', '你有一笔临近截止的经费评审。')


def claim(connection):
    stamp = now()
    connection.execute('BEGIN IMMEDIATE')
    with connection:
        connection.execute("UPDATE funding_email_jobs SET status='failed',last_error='delivery outcome unknown' "
                           "WHERE status='sending' AND available_at <= ?", (stamp - 300,))
        row = connection.execute(
            "SELECT j.id, j.attempts, n.account_id, n.request_id, n.event_key, n.body, c.email "
            "FROM funding_email_jobs j JOIN funding_notices n ON n.id=j.notice_id "
            "JOIN funding_contacts c ON c.account_id=n.account_id JOIN accounts a ON a.id=n.account_id "
            "WHERE j.status='queued' AND j.available_at<=? AND c.email!='' AND a.active=1 AND a.registration_status='approved' "
            "ORDER BY (n.event_key LIKE 'reminder:%') DESC, j.id LIMIT 1", (stamp,),
        ).fetchone()
        if row:
            connection.execute("UPDATE funding_email_jobs SET status='sending',attempts=attempts+1,available_at=? WHERE id=?",
                               (stamp, row['id']))
        return row


def deliver(connection, row, host, sender, base):
    message = EmailMessage()
    message['From'] = sender
    message['To'] = row['email']
    message['Subject'] = 'OpenDCAI 经费通知'
    message['Message-ID'] = f'<opendcai-funding-{row["id"]}@{urlsplit(base).hostname or "localhost"}>'
    body = row['body']
    if row['event_key'].startswith('approved:') and fund.rank(fund.account_row(connection, row['account_id'])) == 'admin':
        item = connection.execute('SELECT r.*, p.name AS project FROM funding_requests r JOIN funding_projects p ON p.id=r.project_id WHERE r.id=?',
                                  (row['request_id'],)).fetchone()
        if item:
            owner = fund.account_row(connection, item['owner_id'])
            ledger = fund.ledger_totals(connection, item['id'])
            _reserved, project_total = fund.aggregate(connection, item['currency'], field='project_id', field_value=item['project_id'])
            basis = connection.execute("SELECT actor_id FROM funding_audit WHERE entity='request' AND entity_id=? AND action='approved' ORDER BY id DESC LIMIT 1",
                                       (item['id'],)).fetchone()
            body += (f'\n项目：{item["project"]}\n责任人：{owner["name"]}\n本轮批准：{item["currency"]} {item["approved_amount"]} 最小单位'
                     f'\n项目累计承诺：{project_total} 最小单位\n净发放：{ledger["issued"]} 最小单位'
                     f'\n批准依据：{"老师裁决" if basis and basis[0] is not None else "系统规则"}')
    message.set_content(body + f'\n\n{base}/funding/requests/{row["request_id"]}')
    try:
        port = int(os.getenv('OPENDCAI_SMTP_PORT', '465'))
        context = ssl.create_default_context()
        if os.getenv('OPENDCAI_SMTP_MODE') == 'starttls':
            with smtplib.SMTP(host, port, timeout=8) as client:
                client.starttls(context=context)
                send(client, message)
        else:
            with smtplib.SMTP_SSL(host, port, context=context, timeout=8) as client:
                send(client, message)
    except (OSError, ValueError, smtplib.SMTPException) as error:
        attempts = row['attempts'] + 1
        with connection:
            connection.execute('UPDATE funding_email_jobs SET status=?,available_at=?,last_error=? WHERE id=?',
                               ('failed' if attempts >= 4 else 'queued', now() + 60 * 2 ** attempts, type(error).__name__, row['id']))
    else:
        with connection:
            connection.execute("UPDATE funding_email_jobs SET status='sent',last_error='' WHERE id=?", (row['id'],))


def send(client, message):
    if username := os.getenv('OPENDCAI_SMTP_USER'):
        client.login(username, os.getenv('OPENDCAI_SMTP_PASSWORD', ''))
    client.send_message(message)


def run():
    logging.basicConfig(level=logging.INFO)
    path = Path(os.environ['OPENDCAI_INSTANCE']) / 'workspace.sqlite3'
    with closing(connect(path)) as connection:
        settle_due(connection)
        host = os.getenv('OPENDCAI_SMTP_HOST')
        sender = os.getenv('OPENDCAI_SMTP_FROM')
        base = os.getenv('OPENDCAI_PUBLIC_URL', '').rstrip('/')
        if all((host, sender, base)):
            for _slot in range(10):
                row = claim(connection)
                if not row:
                    break
                deliver(connection, row, host, sender, base)


if __name__ == '__main__':
    sys.exit(run())
