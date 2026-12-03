"""
Copy the admin Comments from the Operations sheet's "Website Subscriptions"
tab into the dashboard (Sales → Subscriptions), so nothing typed there is lost.

    python manage.py import_subscription_comments "APS Operations.xlsx" --dry-run   # only report
    python manage.py import_subscription_comments "APS Operations.xlsx"

Rows are matched on the sheet's Key ("monitoring:157" / "maintenance:29").
A comment only fills an EMPTY dashboard comment; one that's already the same
is skipped, and one that differs is reported as a conflict and left alone (fix
it by hand on the page). Each filled comment gets an "Edited" history entry,
"Imported from the Operations sheet". Safe to run again: re-runs before the
cutover only pick up comments added in the sheet since.
"""

from dataclasses import dataclass, field

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.records import audit
from apps.subscription_admin.views import PLANS

TAB = 'Website Subscriptions'
SUMMARY = 'Imported from the Operations sheet'


@dataclass
class Result:
    filled: list = field(default_factory=list)
    same: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    unknown: list = field(default_factory=list)


def read_comments(path):
    """[(key, comment)] for every row with a comment."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    except FileNotFoundError:
        raise CommandError(f'File not found: {path}')
    except Exception as exc:
        raise CommandError(f"Can't open {path}: {exc}")
    if TAB not in wb.sheetnames:
        raise CommandError(f'No "{TAB}" tab in {path}.')
    rows = wb[TAB].iter_rows(values_only=True)
    header = [str(h or '').strip() for h in next(rows, [])]
    if 'Key' not in header or 'Comments' not in header:
        raise CommandError(f'The "{TAB}" tab needs a Key and a Comments column.')
    k, c = header.index('Key'), header.index('Comments')
    out = []
    for r in rows:
        key = str(r[k] or '').strip() if len(r) > k else ''
        comment = str(r[c] or '').strip() if len(r) > c else ''
        if key and comment:
            out.append((key, comment))
    wb.close()
    return out


def find(key):
    plan, _, pk = key.partition(':')
    model = PLANS.get(plan.strip().lower())
    if model is None or not pk.strip().isdigit():
        return None
    return model.objects.select_for_update().filter(pk=int(pk)).first()


@transaction.atomic
def import_comments(path, dry_run=False):
    result = Result()
    for key, comment in read_comments(path):
        sub = find(key)
        if sub is None:
            result.unknown.append(key)
        elif sub.staff_comments.strip() == comment:
            result.same.append(key)
        elif sub.staff_comments.strip():
            result.conflicts.append(key)
        else:
            result.filled.append(key)
            if not dry_run:
                before = audit.snapshot(sub)
                sub.staff_comments = comment
                sub.save(update_fields=['staff_comments'])
                audit.log_update(None, sub, before, summary=SUMMARY)
    return result


class Command(BaseCommand):
    help = 'Copy the Comments of the sheet\'s "Website Subscriptions" tab into the dashboard (empty comments only).'

    def add_arguments(self, parser):
        parser.add_argument('path', help='The downloaded APS Operations .xlsx')
        parser.add_argument('--dry-run', action='store_true', help='Only report what would be copied.')

    def handle(self, *args, path, dry_run=False, **options):
        r = import_comments(path, dry_run)
        verb = 'would be copied' if dry_run else 'copied'
        self.stdout.write(self.style.SUCCESS(f'{len(r.filled)} comments {verb}.'))
        if r.same:
            self.stdout.write(f'{len(r.same)} already the same in the dashboard.')
        if r.conflicts:
            self.stdout.write(self.style.WARNING(
                f'{len(r.conflicts)} differ from the dashboard (left alone, check by hand): {", ".join(r.conflicts)}'))
        if r.unknown:
            self.stdout.write(self.style.WARNING(
                f'{len(r.unknown)} keys not found in the database: {", ".join(r.unknown)}'))
