# Gunicorn config for Tripway (Linux production)
# Run: gunicorn -c deploy/gunicorn/gunicorn.conf.py travel_booking.wsgi:application

import os

bind = os.getenv("GUNICORN_BIND", "127.0.0.1:8001")
workers = int(os.getenv("GUNICORN_WORKERS", "4"))  # tune: ~(2*cpu)+1
threads = int(os.getenv("GUNICORN_THREADS", "4"))
worker_class = os.getenv("GUNICORN_WORKER_CLASS", "sync")
timeout = int(os.getenv("GUNICORN_TIMEOUT", "60"))
graceful_timeout = 30
keepalive = 5
max_requests = 1000
max_requests_jitter = 50

# Logging
accesslog = os.getenv("GUNICORN_ACCESS_LOG", "/var/log/tripway/gunicorn_access.log")
errorlog = os.getenv("GUNICORN_ERROR_LOG", "/var/log/tripway/gunicorn_error.log")
loglevel = os.getenv("LOG_LEVEL", "info").lower()

chdir = os.getenv("GUNICORN_CHDIR", "/var/www/tripway/travel_booking")
pythonpath = chdir

# Security / ops
preload_app = True
daemon = False
pidfile = os.getenv("GUNICORN_PID", "/var/run/tripway/gunicorn.pid")
umask = 0o007
