from django.core.management.base import BaseCommand

from travel_notifications.services import send_trip_reminders


class Command(BaseCommand):
    help = "Send upcoming-trip reminder emails for confirmed, paid bookings."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=3,
            help="How many days before travel to send the reminder (default: 3).",
        )

    def handle(self, *args, **options):
        sent = send_trip_reminders(days_before=options["days"])
        self.stdout.write(
            self.style.SUCCESS(f"Trip reminders sent: {sent}")
        )
