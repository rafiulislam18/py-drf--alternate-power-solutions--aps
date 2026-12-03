"""manage.py import_subscription_comments: the sheet's admin Comments into the dashboard, never overwriting."""

from io import StringIO

import openpyxl
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.records.models import AuditLog

from .conftest import make_sub

pytestmark = pytest.mark.django_db

HEADERS = ['Key', 'Plan', 'Client Name', 'Subscription Length (months)', 'Call-out Balance', 'Comments']


def workbook(tmp_path, rows, tab='Website Subscriptions', headers=HEADERS):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = tab
    ws.append(headers)
    for key, comment in rows:
        ws.append([key, 'Plan', 'Name', 3, 0, comment])
    path = tmp_path / 'APS Operations.xlsx'
    wb.save(path)
    return str(path)


def run(path, *args):
    out = StringIO()
    call_command('import_subscription_comments', path, *args, stdout=out)
    return out.getvalue()


@pytest.fixture
def subs():
    empty = make_sub()
    same = make_sub(email='same@example.com')
    differs = make_sub('maintenance', email='differs@example.com')
    type(same).objects.filter(pk=same.pk).update(staff_comments='Called 1 Dec')
    type(differs).objects.filter(pk=differs.pk).update(staff_comments='Typed in the dashboard')
    return empty, same, differs


def test_dry_run_reports_and_changes_nothing(tmp_path, subs):
    empty, same, differs = subs
    path = workbook(tmp_path, [(f'monitoring:{empty.pk}', 'Wants a call-out in Jan'),
                               (f'monitoring:{same.pk}', 'Called 1 Dec'),
                               (f'maintenance:{differs.pk}', 'Typed in the sheet'),
                               ('monitoring:99999', 'Gone'), (f'monitoring:{empty.pk + 1000}', ''),
                               (None, 'No key')])
    out = run(path, '--dry-run')
    assert '1 comments would be copied.' in out
    assert '1 already the same' in out
    assert f'1 differ from the dashboard (left alone, check by hand): maintenance:{differs.pk}' in out
    assert '1 keys not found in the database: monitoring:99999' in out
    empty.refresh_from_db()
    assert empty.staff_comments == '' and not AuditLog.objects.exists()


def test_fills_empty_comments_only_and_is_safe_to_rerun(tmp_path, subs):
    empty, same, differs = subs
    updated_at = empty.updated_at
    path = workbook(tmp_path, [(f'monitoring:{empty.pk}', '  Wants a call-out in Jan '),
                               (f'maintenance:{differs.pk}', 'Typed in the sheet')])
    assert '1 comments copied.' in run(path)
    empty.refresh_from_db()
    differs.refresh_from_db()
    assert empty.staff_comments == 'Wants a call-out in Jan' and empty.updated_at == updated_at
    assert differs.staff_comments == 'Typed in the dashboard'
    entry = AuditLog.objects.get()
    assert (entry.action, entry.actor_name, entry.summary) == ('updated', '', 'Imported from the Operations sheet')
    assert entry.changes['staff_comments']['new'] == 'Wants a call-out in Jan'
    out = run(path)
    assert '0 comments copied.' in out and '1 already the same' in out
    assert AuditLog.objects.count() == 1


def test_bad_files(tmp_path):
    with pytest.raises(CommandError, match='No "Website Subscriptions" tab'):
        run(workbook(tmp_path, [], tab='Jobs'))
    with pytest.raises(CommandError, match='needs a Key and a Comments column'):
        run(workbook(tmp_path, [], headers=['Key', 'Plan']))
    with pytest.raises(CommandError, match='File not found'):
        run(str(tmp_path / 'missing.xlsx'))
