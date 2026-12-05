"""
Every permission a staff account can be given, grouped by dashboard section.

A permission's code is ``<section>.<action>`` (e.g. ``tickets.chat_send``).
Superusers and Admins (``StaffAccess.role``) have them all, including any added
later; Staff only what is ticked for them on the Staff accounts page.

Read permissions (seeing, not changing anything) are marked ``READ`` (a third
item). They make the "Read only" quick set and the "read" tag on the page. A
new staff account starts with them, except ``jobs.view`` ("see all jobs":
without it a staff member still opens Jobs but only sees the jobs assigned to
them or created by them, apps.jobs.visibility), ``audit.view_all`` and
``staff.view``. Everything else starts off.

Adding a permission: add it here (with ``READ`` if it only lets them see
something), use it in the view (see ``apps.staff.permissions``), and gate the
matching button on the frontend.
"""

READ = 'read'

SECTIONS = [
    {
        'key': 'jobs', 'label': 'Operations — jobs',
        'perms': [('view', 'View jobs — see all jobs', READ), ('create', 'Create jobs'), ('edit', 'Edit jobs'),
                  ('assign', 'Assign staff to jobs'), ('comment', 'Comment on jobs'),
                  ('delete', 'Delete jobs'), ('archive', 'Archive & unarchive jobs'),
                  ('settings', 'Change job settings (colours & categories)')],
    },
    {
        'key': 'tools', 'label': 'Operations — tool bookings',
        'perms': [('view', 'View tools & bookings', READ), ('create', 'Add tools'), ('edit', 'Edit tools'),
                  ('book', 'Book out & return tools'), ('check', 'Can check tools (confirm book-outs & returns)'),
                  ('delete', 'Delete tools'), ('archive', 'Archive & unarchive bookings'),
                  ('settings', 'Change tool booking settings (colours, alerts, tool types & vehicles)')],
    },
    {
        'key': 'reports', 'label': 'Solar dashboard — reports',
        'perms': [('view', 'View reports', READ), ('create', 'Create reports'),
                  ('edit', 'Edit reports'), ('delete', 'Delete reports')],
    },
    {
        'key': 'clients', 'label': 'Solar dashboard — clients & sites',
        'perms': [('view', 'View clients & their sites', READ), ('create', 'Create client accounts'),
                  ('edit', 'Add & edit sites'), ('delete', 'Retire / delete sites')],
    },
    {
        'key': 'tickets', 'label': 'Client tickets',
        # No "delete": tickets are never deleted.
        'perms': [('view', 'View tickets', READ), ('create', 'Create tickets'),
                  ('edit', 'Change ticket status'),
                  ('assign', 'Assign technician'), ('archive', 'Archive & unarchive tickets'),
                  ('chat_view', 'Read ticket chat', READ), ('chat_send', 'Send chat messages')],
    },
    {
        'key': 'quotes', 'label': 'Quote requests',
        'perms': [('view', 'View quote requests', READ), ('archive', 'Archive & unarchive quote requests')],
    },
    {
        'key': 'estimates', 'label': 'Solar estimates',
        'perms': [('view', 'View proposals', READ), ('create', 'Create proposals'),
                  ('edit', 'Edit drafts & reopen proposals'), ('delete', 'Delete proposals'),
                  ('archive', 'Archive & unarchive proposals'),
                  ('confirm', 'Confirm proposals & create the PDF'),
                  ('settings', 'Edit prices & settings')],
    },
    {
        'key': 'subscriptions', 'label': 'Subscriptions (website plans)',
        # No cancel: only the customer cancels their own subscription.
        'perms': [('view', 'View subscriptions & payments', READ),
                  ('edit', 'Edit comments & use call-outs (and undo them)'),
                  ('archive', 'Archive & unarchive subscriptions')],
    },
    {
        'key': 'whatsapp', 'label': 'WhatsApp jobs',
        'perms': [('view', 'View messages', READ), ('edit', 'Mark messages as jobs / not a job'),
                  ('export', 'Turn marked messages into jobs')],
    },
    {
        'key': 'services', 'label': 'Site content — services',
        'perms': [('view', 'View services', READ), ('create', 'Create services'),
                  ('edit', 'Edit services'), ('delete', 'Delete services')],
    },
    {
        'key': 'projects', 'label': 'Site content — projects',
        'perms': [('view', 'View projects', READ), ('create', 'Create projects'),
                  ('edit', 'Edit projects'), ('delete', 'Delete projects')],
    },
    {
        'key': 'blogs', 'label': 'Site content — blog (posts & categories)',
        'perms': [('view', 'View blog posts', READ), ('create', 'Create blog posts'),
                  ('edit', 'Edit blog posts'), ('delete', 'Delete blog posts')],
    },
    {
        # Staff see (and restore) what they deleted themselves; with view_all (and
        # superusers) everyone's deletions. Nobody deletes things for good by hand.
        'key': 'trash', 'label': 'Trash',
        'perms': [('view', 'See & restore items you deleted', READ),
                  ('view_all', 'See & restore everyone’s deletions')],
    },
    {
        'key': 'audit', 'label': 'Audit history',
        'perms': [('view_all', 'View the full audit history (everyone’s actions)', READ)],
    },
    {
        # Not a read permission: nobody sees the staff list unless it's ticked.
        'key': 'staff', 'label': 'Staff accounts',
        'perms': [('view', 'View staff accounts', READ),
                  ('manage', 'Manage staff accounts (create, edit details, permissions, role, on/off, passwords)')],
    },
]



def section_perms(section):
    """``(action, label, is_read)`` for each permission of a SECTIONS entry."""
    for action, label, *flags in section['perms']:
        yield action, label, READ in flags


LABELS = {f"{s['key']}.{action}": label for s in SECTIONS for action, label, _ in section_perms(s)}
ALL_PERMS = list(LABELS)
# Every read permission, in catalogue order: the "Read only" quick set.
READ_PERMS = [f"{s['key']}.{action}" for s in SECTIONS for action, _, read in section_perms(s) if read]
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
# What an account WITHOUT a StaffAccess row has (older admin accounts). Kept as it
# always was, jobs.view included, so nobody's access changes.
NO_ROW_PERMS = [code for code in READ_PERMS if code not in ('audit.view_all', 'staff.view')]
# Ticked for a NEW staff account (not the same as "Read only"): new staff see
# only their own jobs, and not the audit history or the staff list.
DEFAULT_PERMS = [code for code in NO_ROW_PERMS if code != 'jobs.view']


def clean(codes):
    """Known codes only, in catalogue order, no duplicates."""
    wanted = set(codes or [])
    return [code for code in ALL_PERMS if code in wanted]


# ── Quick sets on the Staff accounts page ────────────────────────────────────
# Starting points to tick from (a manager who isn't an Admin can only tick the
# ones they hold, so for them a set may only partly apply).

def _preset(key, label, note, codes):
    return {'id': key, 'label': label, 'note': note, 'perms': clean(codes)}


PRESETS = [
    _preset('read', 'Read only', 'Every read permission: they can see everything, including all jobs, the audit history '
            'and the staff list, but change nothing.', READ_PERMS),
    _preset('everything', 'Everything', 'Every permission there is now, Staff accounts included. Still not an Admin: '
            'permissions added later aren’t ticked for them.', ALL_PERMS),
    _preset('nothing', 'Nothing', 'They can sign in and see only the jobs assigned to them or created by them.', []),
]
