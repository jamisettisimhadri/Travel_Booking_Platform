"""Celery app for Tripway.

Broker/backend come from env (REDIS_URL / CELERY_BROKER_URL).
In local Windows dev without Redis, CELERY_TASK_ALWAYS_EAGER=true makes
tasks run inline so email flow still works end-to-end.
"""
import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "travel_booking.settings")

app = Celery("travel_booking")

app.config_from_object("django.conf:settings", namespace="CELERY")

# Auto-discover tasks in all installed apps.
app.autodiscover_tasks()


@app.task(bind=True, ignore_result=True)
def _debug_task(self):
    print(f"Request: {self.request!r}")
