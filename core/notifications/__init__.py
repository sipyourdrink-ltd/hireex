"""Notification helpers (email digests, push, …).

This namespace owns reusable pieces that compose into the actual
sender modules in :mod:`core.maintenance` (the daily-shortlist
mailer) and :mod:`core.admin.email_client` (transactional sends).

Kept separate from :mod:`core.maintenance` so a future push / SMS
channel can drop into the same notion of "footer" / "summary line"
without tangling the email sender.
"""
