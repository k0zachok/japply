"""Concierge beta runner: one isolated workspace per user under users/<user_id>/,
run with `beta-run --user ID`.

Offline from the user's side: it fetches, filters, scores and writes documents. It never fills forms, submits
applications, drives a browser, reads a mailbox or starts the dashboard.
"""
