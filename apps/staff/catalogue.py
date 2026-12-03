"""
Every permission a staff account can be given, grouped by dashboard section.

A permission's code is ``<section>.<action>`` (e.g. ``tickets.chat_send``).
Superusers have them all; other staff only what a superuser ticks on the
Staff accounts page. "Read" permissions (``view`` / ``chat_view``) are ticked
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
                  ('edit', 'Edit comments & call-out balances (incl. Use a call-out)'),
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
        # Staff only ever see (and restore) what they deleted themselves; only
        # superusers see and restore all of it. Nobody deletes things for good by hand.
        'key': 'trash', 'label': 'Trash',
        'perms': [('view', 'See & restore items you deleted')],
    },
    {
        'key': 'audit', 'label': 'Audit history',
        'perms': [('view_all', 'View the full audit history (everyone’s actions)')],
    },
]

LABELS = {f"{s['key']}.{action}": label for s in SECTIONS for action, label in s['perms']}
ALL_PERMS = list(LABELS)
READ_ACTIONS = ('view', 'chat_view')
# Extra explanation shown under a permission on the Staff accounts page.
HINTS = {
    'jobs.view': 'Without this, they only see jobs assigned to them or created by them.',
}
_READ_PERMS = [code for code in ALL_PERMS if code.split('.', 1)[1] in READ_ACTIONS]
# Ticked for a NEW staff account ("Read only"): new staff see only their own jobs.
DEFAULT_PERMS = [code for code in _READ_PERMS if code != 'jobs.view']
# What an account WITHOUT a StaffAccess row has (older admin accounts). Kept as it
# always was, jobs.view included, so nobody's access changes.
NO_ROW_PERMS = list(_READ_PERMS)


def clean(codes):
    """Known codes only, in catalogue order, no duplicates."""
    wanted = set(codes or [])
    return [code for code in ALL_PERMS if code in wanted]
