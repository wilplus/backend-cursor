"""Gunicorn config for the web process.

The MVP stores a recording and does not run the old audio analysis, so
workers do not warm librosa. The hook stays because bin/railway-web.sh
loads this file.
"""


def post_worker_init(worker):
    """Workers start without an audio warm-up."""
    worker.log.info("[boot] worker ready (pid=%s)", worker.pid)
