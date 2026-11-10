"""Release transport seat holds whose checkout window has elapsed."""
from django.core.management.base import BaseCommand

from travel_services.seats import release_expired_holds


class Command(BaseCommand):
    help = "Return expired flight and bus seat holds to sale."

    def handle(self, *args, **options):
        released = release_expired_holds()
        self.stdout.write(self.style.SUCCESS(f"Released {released} expired seat hold(s)."))
