from django.core.management.base import BaseCommand
from django.db import transaction

from travel_services.models import HotelService, ServiceProvider
from travel_user.models import User


PROVIDERS = [
    {
        "email": "horizon.cars@example.com",
        "phone": "919876543215",
        "business_name": "Horizon Car Rentals",
        "type": "car_rental",
        "address": "Los Angeles, California, USA",
        "contact": "+1 213 555 0140",
    },
    {
        "email": "continental.circuits@example.com",
        "phone": "919876543216",
        "business_name": "Continental Multi-City Circuits",
        "type": "multi_city",
        "address": "Central Europe",
        "contact": "+41 44 555 0190",
    },
    {
        "email": "summit.treks@example.com",
        "phone": "919876543217",
        "business_name": "Summit Guided Treks",
        "type": "trek",
        "address": "Kathmandu, Nepal",
        "contact": "+977 1 555 0122",
    },
]

LISTINGS = {
    "car_rental": [
        ("Tesla Model Y · Electric SUV", "Los Angeles · USA", 120, "Autopilot, 330 mi range, free supercharging.", 8, 6, "Autopilot, 330 mi range, Free Supercharging, GPS, Bluetooth"),
        ("Jeep Wrangler · 4x4", "Denver · USA", 95, "Convertible 4x4 for mountain and desert routes.", 10, 7, "4x4, Convertible Roof, GPS, Roof Rack, Insurance"),
        ("Mercedes V-Class · 7 seats", "Munich · Germany", 160, "Family van with automatic transmission and GPS.", 6, 4, "7 Seats, Automatic, GPS, Child Seat, Bluetooth"),
        ("Toyota Corolla Hybrid", "Kyoto · Japan", 70, "Fuel-efficient hybrid for city and countryside.", 12, 9, "Hybrid, GPS, Bluetooth, USB Charging, Insurance"),
        ("Land Rover Defender", "Reykjavík · Iceland", 180, "All-weather 4x4 with roof tent option.", 5, 3, "4x4, Roof Tent, Heated Seats, GPS, Insurance"),
        ("Fiat 500 Cabriolet", "Rome · Italy", 65, "Compact convertible for coastal drives.", 10, 8, "Convertible, Bluetooth, GPS, USB Charging"),
        ("Ford Ranger Wildtrak", "Cape Town · South Africa", 110, "Safari-ready pickup with canopy.", 7, 5, "4x4, Canopy, GPS, Roof Rack, Insurance"),
        ("Volkswagen California Camper", "Auckland · New Zealand", 145, "Self-contained campervan for two.", 6, 4, "Campervan, Kitchen, Bed, GPS, Insurance"),
        ("BMW X5 · Premium SUV", "Dubai · UAE", 210, "Luxury SUV with desert-ready cooling.", 4, 3, "Premium SUV, Air Conditioning, GPS, Leather Seats"),
        ("Kia Sorento · 7 seats", "Sydney · Australia", 105, "Spacious SUV for family road trips.", 9, 7, "7 Seats, GPS, Child Seat, Bluetooth, Insurance"),
    ],
    "multi_city": [
        ("Grand European Rail Circuit", "Paris → Zurich → Vienna → Prague", 1490, "10-day multi-city rail journey with boutique stays.", 12, 8, "Rail Pass, Hotels, Breakfast, Guide, Transfers"),
        ("Japan Golden Route", "Tokyo → Kyoto → Osaka", 1290, "7-day culture circuit with rail pass and guided walks.", 10, 7, "Rail Pass, Hotels, Breakfast, Guide, Transfers"),
        ("Andean Highlights", "Lima → Cusco → Sacred Valley → Machu Picchu", 1680, "9-day guided circuit including the Inca Trail.", 8, 5, "Flights, Hotels, Guide, Permits, Meals"),
        ("Southeast Asia Discovery", "Bangkok → Chiang Mai → Luang Prabang", 1180, "8-day river and rail route through three countries.", 12, 9, "Hotels, Breakfast, Guide, Transfers, River Cruise"),
        ("American Southwest Loop", "Las Vegas → Zion → Bryce → Monument Valley", 980, "6-day road circuit with canyon hikes.", 10, 6, "4x4, Hotels, Guide, Park Fees, Meals"),
        ("Nordic Capitals Trail", "Copenhagen → Stockholm → Oslo", 1350, "7-day design and fjord circuit.", 9, 6, "Rail Pass, Hotels, Breakfast, Guide, Fjord Cruise"),
    ],
    "trek": [
        ("Everest Base Camp Trek", "Khumbu · Nepal", 1750, "14-day guided trek with acclimatisation days and porters.", 10, 6, "Guide, Porters, Permits, Tea Houses, Meals"),
        ("Annapurna Circuit", "Annapurna · Nepal", 1420, "12-day lodge-to-lodge circuit over Thorong La.", 12, 8, "Guide, Porters, Permits, Tea Houses, Meals"),
        ("Tour du Mont Blanc", "Chamonix · France", 1290, "10-day guided alpine traverse across three countries.", 10, 5, "Guide, Mountain Huts, Meals, Transfers, Permits"),
        ("Inca Trail to Machu Picchu", "Cusco · Peru", 890, "4-day permit-included trek with chef and porters.", 14, 9, "Guide, Chef, Porters, Permits, Camping Gear"),
        ("Kilimanjaro Machame Route", "Moshi · Tanzania", 1650, "7-day summit trek with oxygen and full crew.", 8, 4, "Guide, Porters, Oxygen, Park Fees, Meals"),
        ("Patagonia W Trek", "Torres del Paine · Chile", 1180, "5-day guided trek through the Paine massif.", 10, 6, "Guide, Refugios, Meals, Park Fees, Transfers"),
    ],
}


class Command(BaseCommand):
    help = "Seed car rental, multi-city and guided trek listings on top of the base services."

    def add_arguments(self, parser):
        parser.add_argument(
            "--clear",
            action="store_true",
            help="Remove listings and providers created by this command before reseeding.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        emails = [p["email"] for p in PROVIDERS]

        if options["clear"]:
            HotelService.objects.filter(vendor__user__email__in=emails).delete()
            ServiceProvider.objects.filter(user__email__in=emails).delete()

        providers = {}
        for spec in PROVIDERS:
            user, _ = User.objects.get_or_create(
                email=spec["email"],
                defaults={
                    "first_name": spec["business_name"].split()[0],
                    "last_name": "Vendor",
                    "phone_number": spec["phone"],
                    "role": "vendor",
                },
            )
            if not user.password:
                user.set_password("VendorPass123!")
                user.save()

            provider, _ = ServiceProvider.objects.get_or_create(
                user=user,
                defaults={
                    "business_name": spec["business_name"],
                    "address": spec["address"],
                    "type_of_business": spec["type"],
                    "contact_number": spec["contact"],
                    "verification_status": True,
                },
            )
            providers[spec["type"]] = provider

        created = 0
        category_labels = {
            "car_rental": "Car Rental",
            "multi_city": "Multi-City Circuit",
            "trek": "Guided Trek",
        }
        for category, listings in LISTINGS.items():
            provider = providers[category]
            for name, location, price, description, total, available, amenities in listings:
                _, was_created = HotelService.objects.update_or_create(
                    vendor=provider,
                    room_type=name,
                    defaults={
                        "category": category,
                        "property_type": category_labels.get(category, "Experience"),
                        "location": location,
                        "review": description,
                        "description": description,
                        "amenities": amenities,
                        "rating": "4.9",
                        "total_rooms": total,
                        "available_rooms": available,
                        "max_guests": 6,
                        "room_price": price,
                        "operational_status": "Active",
                        "approval_status": "APPROVED",
                        "publication_status": "PUBLISHED",
                        "is_active": True,
                    },
                )
                created += 1 if was_created else 0

        total = HotelService.objects.count()
        self.stdout.write(
            self.style.SUCCESS(
                f"Experience categories ready. New listings: {created}. "
                f"HotelService listings total: {total}."
            )
        )
