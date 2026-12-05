"""
Every permission a staff account can be given, grouped by dashboard section.

A permission's code is ``<section>.<action>`` (e.g. ``tickets.chat_send``).
Superusers and Admins (``StaffAccess.role``) have them all, including any added
later; Staff only what is ticked for them on the Staff accounts page. "Read" permissions (``view`` / ``chat_view``) are ticked
by default for a new staff account, except ``jobs.view`` ("see all jobs"):
without it a staff member still opens Jobs but only sees the jobs assigned to
them or created by them (apps.jobs.visibility). Everything else starts off.

Adding a permission: add it here, use it in the view (see
``apps.staff.permissions``), and gate the matching button on the frontend.
"""

SECTIONS = [
    {
        'key': 'jobs', 'label': 'Operations — jobs',
        'perms': [('view', 'View jobs — see all jobs'), ('create', 'Create jobs'), ('edit', 'Edit jobs'),
                  ('assign', 'Assign staff to jobs'), ('comment', 'Comment on jobs'),
                  ('delete', 'Delete jobs'), ('archive', 'Archive & unarchive jobs'),
                  ('settings', 'Change job settings (colours & categories)')],
    },
    {
        'key': 'tools', 'label': 'Operations — tool bookings',
        'perms': [('view', 'View tools & bookings'), ('create', 'Add tools'), ('edit', 'Edit tools'),
                  ('book', 'Book out & return tools'), ('check', 'Can check tools (confirm book-outs & returns)'),
                  ('delete', 'Delete tools'), ('archive', 'Archive & unarchive bookings'),
                  ('settings', 'Change tool booking settings (colours, alerts, tool types & vehicles)')],
    },
    {
        'key': 'reports', 'label': 'Solar dashboard — reports',
        'perms': [('view', 'View reports'), ('create', 'Create reports'),
                  ('edit', 'Edit reports'), ('delete', 'Delete reports')],
    },
    {
        'key': 'clients', 'label': 'Solar dashboard — clients & sites',
        'perms': [('view', 'View clients & their sites'), ('create', 'Create client accounts'),
                  ('edit', 'Add & edit sites'), ('delete', 'Retire / delete sites')],
    },
    {
        'key': 'tickets', 'label': 'Client tickets',
        # No "delete": tickets are never deleted.
        'perms': [('view', 'View tickets'), ('create', 'Create tickets'),
                  ('edit', 'Change ticket status'),
                  ('assign', 'Assign technician'), ('archive', 'Archive & unarchive tickets'),
                  ('chat_view', 'Read ticket chat'), ('chat_send', 'Send chat messages')],
    },
    {
        'key': 'quotes', 'label': 'Quote requests',
        'perms': [('view', 'View quote requests'), ('archive', 'Archive & unarchive quote requests')],
    },
    {
        'key': 'estimates', 'label': 'Solar estimates',
        'perms': [('view', 'View proposals'), ('create', 'Create proposals'),
                  ('edit', 'Edit drafts & reopen proposals'), ('delete', 'Delete proposals'),
                  ('archive', 'Archive & unarchive proposals'),
                  ('confirm', 'Confirm proposals & create the PDF'),
                  ('settings', 'Edit prices & settings')],
    },
    {
        'key': 'subscriptions', 'label': 'Subscriptions (website plans)',
        # No cancel: only the customer cancels their own subscription.
        'perms': [('view', 'View subscriptions & payments'),
                  ('edit', 'Edit comments & use call-outs (and undo them)'),
                  ('archive', 'Archive & unarchive subscriptions')],
    },
    {
        'key': 'whatsapp', 'label': 'WhatsApp jobs',
        'perms': [('view', 'View messages'), ('edit', 'Mark messages as jobs / not a job'),
                  ('export', 'Turn marked messages into jobs')],
    },
    {
        'key': 'services', 'label': 'Site content — services',
        'perms': [('view', 'View services'), ('create', 'Create services'),
                  ('edit', 'Edit services'), ('delete', 'Delete services')],
    },
    {
        'key': 'projects', 'label': 'Site content — projects',
        'perms': [('view', 'View projects'), ('create', 'Create projects'),
                  ('edit', 'Edit projects'), ('delete', 'Delete projects')],
    },
    {
        'key': 'blogs', 'label': 'Site content — blog (posts & categories)',
        'perms': [('view', 'View blog posts'), ('create', 'Create blog posts'),
                  ('edit', 'Edit blog posts'), ('delete', 'Delete blog posts')],
    },
    {
        # Staff see (and restore) what they deleted themselves; with view_all (and
        # superusers) everyone's deletions. Nobody deletes things for good by hand.
        'key': 'trash', 'label': 'Trash',
        'perms': [('view', 'See & restore items you deleted'),
                  ('view_all', 'See & restore everyone’s deletions')],
    },
    {
        'key': 'audit', 'label': 'Audit history',
        'perms': [('view_all', 'View the full audit history (everyone’s actions)')],
    },
    {
        # Not a read permission: nobody sees the staff list unless it's ticked.
        'key': 'staff', 'label': 'Staff accounts',
        'perms': [('view', 'View staff accounts'),
                  ('manage', 'Manage staff accounts (create, edit details, permissions, role, on/off, passwords)')],
    },
]

LABELS = {f"{s['key']}.{action}": label for s in SECTIONS for action, label in s['perms']}
ALL_PERMS = list(LABELS)
READ_ACTIONS = ('view', 'chat_view')
# Extra explanation shown under a permission on the Staff accounts page.
HINTS = {
    'jobs.view': 'Without this, they only see jobs assigned to them or created by them.',
    'trash.view_all': 'Without this, they only see the items they deleted themselves.',
    'staff.manage': 'They can only give permissions they have themselves, and only Admins can make someone an Admin.',
    'tools.check': 'They confirm each book-out and return is complete and undamaged.',
    'tools.settings': 'When bookings turn overdue.',
    'jobs.settings': 'Categories and other job options.',
    'tickets.chat_send': 'Clients see these messages.',
    'estimates.settings': 'Changes the prices on every new proposal.',
}
_READ_PERMS = [code for code in ALL_PERMS if code.split('.', 1)[1] in READ_ACTIONS and code != 'staff.view']
# Ticked for a NEW staff account ("Read only"): new staff see only their own jobs.
DEFAULT_PERMS = [code for code in _READ_PERMS if code != 'jobs.view']
# What an account WITHOUT a StaffAccess row has (older admin accounts). Kept as it
# always was, jobs.view included, so nobody's access changes.
NO_ROW_PERMS = list(_READ_PERMS)


def clean(codes):
    """Known codes only, in catalogue order, no duplicates."""
    wanted = set(codes or [])
    return [code for code in ALL_PERMS if code in wanted]


# ── Quick sets on the Staff accounts page ────────────────────────────────────
# Starting points to tick from. None of them gives these: they're ticked by
# hand, one person at a time (Admins have them anyway).
NEVER_IN_PRESETS = ('staff.view', 'staff.manage', 'trash.view_all')

_TECHNICIAN = ['jobs.comment', 'tools.view', 'tools.book', 'reports.view', 'clients.view', 'tickets.view',
               'tickets.chat_view', 'tickets.chat_send', 'trash.view']
_OFFICE = [*DEFAULT_PERMS,
           'jobs.view', 'jobs.create', 'jobs.edit', 'jobs.assign', 'jobs.comment', 'jobs.archive',
           'tools.book', 'tools.check', 'tools.archive', 'reports.create', 'reports.edit',
           'clients.create', 'clients.edit',
           'tickets.create', 'tickets.edit', 'tickets.assign', 'tickets.archive', 'tickets.chat_send',
           'quotes.archive', 'estimates.create', 'estimates.edit', 'estimates.archive',
           'subscriptions.edit', 'subscriptions.archive', 'whatsapp.edit', 'whatsapp.export']


def _preset(key, label, kind, note, codes):
    unknown = set(codes) - set(ALL_PERMS)
    assert not unknown, f'Quick set {key}: unknown permission(s) {sorted(unknown)}'
    return {'id': key, 'label': label, 'kind': kind, 'note': note,
            'perms': [c for c in clean(codes) if c not in NEVER_IN_PRESETS]}


# ``kind``: 'role' (a job's usual set) or 'basic' (Read only / Everything / Nothing).
PRESETS = [
    _preset('technician', 'Technician', 'role',
            'Their own jobs (comments), booking tools out, reports, and client tickets with chat.', _TECHNICIAN),
    _preset('office', 'Office', 'role',
            'Read only, plus running jobs, tool checks, reports, client tickets, sales and WhatsApp jobs. '
            'No deleting and no settings.', _OFFICE),
    _preset('manager', 'Manager', 'role',
            'Everything except deleting. Staff accounts and everyone’s deletions are ticked by hand.',
            [c for c in ALL_PERMS if not c.endswith('.delete')]),
    _preset('read', 'Read only', 'basic', 'Every read permission except “View jobs — see all jobs”.', DEFAULT_PERMS),
    _preset('everything', 'Everything', 'basic',
            'Every permission except staff accounts and everyone’s deletions, which are ticked by hand.', ALL_PERMS),
    _preset('nothing', 'Nothing', 'basic',
            'They can sign in and see only the jobs assigned to them or created by them.', []),
]
