from datetime import timedelta
from django.utils import timezone
from django.core.management.base import BaseCommand
from django.db import transaction
from travel_user.models import User
from travel_services.models import (
    ServiceProvider,
    HotelService,
    FlightService,
    BusService,
    TrainService,
)


class Command(BaseCommand):
    help = "Seed 50 dummy travel service records (10 each: stays/lodges, adventures, flights, trains, buses)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--clear",
            action="store_true",
            help="Delete existing service providers and all travel services before seeding.",
        )

    def handle(self, *args, **options):
        if options["clear"]:
            self.stdout.write("Clearing existing travel services and providers...")
            TrainService.objects.all().delete()
            BusService.objects.all().delete()
            FlightService.objects.all().delete()
            HotelService.objects.all().delete()
            ServiceProvider.objects.all().exclude(verification_status=True).delete()
            # Do NOT touch travel_user.User rows that real customers own.

        now = timezone.now()

        vendors = [
            {
                "email": "alpine.lodges@example.com",
                "phone": "919876543210",
                "business_name": "Alpine Lodges Co.",
                "type": "hotel",
                "address": "Zermatt, Valais, Switzerland",
                "contact": "+41 22 799 1234",
            },
            {
                "email": "skyway.air@example.com",
                "phone": "919876543211",
                "business_name": "SkyWay Airlines",
                "type": "flight",
                "address": "Delta Terminal, New York, USA",
                "contact": "+1 800 555 0199",
            },
            {
                "email": "wild.trails@example.com",
                "phone": "919876543212",
                "business_name": "Wild Trails Expeditions",
                "type": "adventure",
                "address": "Banff, Alberta, Canada",
                "contact": "+1 403 555 0123",
            },
            {
                "email": "iron.rail@example.com",
                "phone": "919876543213",
                "business_name": "Iron Rail Railways",
                "type": "train",
                "address": "Grand Central Depot, Chicago, USA",
                "contact": "+1 312 555 0188",
            },
            {
                "email": "coastline.bus@example.com",
                "phone": "919876543214",
                "business_name": "Coastline Bus Lines",
                "type": "bus",
                "address": "Pacific Station, Los Angeles, USA",
                "contact": "+1 213 555 0177",
            },
        ]

        created_providers = []
        with transaction.atomic():
            for v in vendors:
                user, _ = User.objects.get_or_create(
                    email=v["email"],
                    defaults={
                        "first_name": v["business_name"].split()[0],
                        "last_name": "Vendor",
                        "phone_number": v["phone"],
                        "role": "vendor",
                    },
                )
                if not user.password:
                    user.set_password("VendorPass123!")
                    user.save()

                provider, _ = ServiceProvider.objects.get_or_create(
                    user=user,
                    defaults={
                        "business_name": v["business_name"],
                        "address": v["address"],
                        "type_of_business": v["type"],
                        "contact_number": v["contact"],
                        "verification_status": True,
                    },
                )
                created_providers.append((v["type"], provider))

        provider_by_type = {t: p for t, p in created_providers}

        counts = {
            "hotel": 10,   # stays & lodges
            "adventure": 10,  # adventures & tours
            "flight": 10,
            "train": 10,
            "bus": 10,
        }

        with transaction.atomic():
            # --- Stays & Lodges (HotelService) ---
            stays = [
                ("Alpine Glacier Lodge & Spa", "Zermatt · Valais · Switzerland", 340, "Private cedar hot tubs with Matterhorn views.", 12, 8, "WiFi, Spa, Hot Tub, Mountain View, Breakfast, Parking"),
                ("Bamboo Sanctuary Ryokan", "Kyoto · Japan", 420, "Centuries-old onsen with kaiseki dining.", 8, 6, "WiFi, Onsen, Kaiseki Dining, Garden, Breakfast"),
                ("Arctic Rorbu Cabin Experience", "Reine · Norway", 290, "Stilted fisherman cabins over Arctic fjords.", 6, 4, "WiFi, Fjord View, Kitchen, Sauna, Parking"),
                ("Eco-Luxury Safari Camp", "Serengeti · Tanzania", 780, "Solar canvas suites along migration corridors.", 10, 7, "WiFi, Solar Power, Game Drives, Full Board, Pool"),
                ("Banff Glamping Dome", "Banff · Canada", 260, "Glass-dome glamping under Northern Lights.", 5, 3, "WiFi, Heating, Aurora View, Breakfast, Parking"),
                ("Dolomites Hut-to-Hut Trail Stay", "Dolomites · Italy", 195, "Mountain refuge on the Alta Via route.", 4, 2, "Half Board, Mountain View, Boot Room, Guide"),
                ("Costa Rica Rainforest Villa", "Costa Rica", 310, "Canopy-tree eco-villa near Monteverde.", 7, 5, "WiFi, Pool, Rainforest View, Breakfast, Tours"),
                ("Iceland Aurora Fjord Retreat", "Ísafjörður · Iceland", 440, "Fjord-front cabin with aurora viewing deck.", 6, 4, "WiFi, Aurora View, Hot Tub, Kitchen, Parking"),
                ("Scottish Highlands Estate", "Highlands · Scotland", 520, "Baronial estate with private loch access.", 9, 6, "WiFi, Private Loch, Fireplace, Breakfast, Fishing"),
                ("Patagonia Glacier Dome", "El Calafate · Argentina", 390, "Geodesic dome facing Perito Moreno glacier.", 5, 4, "WiFi, Glacier View, Heating, Breakfast, Transfers"),
                ("Hyderabad Deccan Heritage Stay", "Hyderabad · India", 150, "Restored Deccan villa near Charminar with courtyard pool.", 12, 9, "WiFi, Pool, Breakfast, Airport Shuttle, Spa, Parking"),
                ("Goa Beachfront Palm Resort", "Goa · India", 210, "Beachfront resort with private palms and sunset deck.", 18, 12, "WiFi, Private Beach, Pool, Breakfast, Water Sports, Bar"),
                ("Bangalore Garden City Boutique Stay", "Bangalore · India", 130, "Leafy boutique rooms in the heart of Indiranagar with a rooftop cafe.", 14, 10, "WiFi, Rooftop Cafe, Breakfast, Parking, Airport Transfer"),
                ("Vizag Bay View Beach Resort", "Vizag · India", 160, "Bay-facing resort steps from RK Beach with sea-view balconies.", 16, 11, "WiFi, Sea View, Pool, Breakfast, Beach Access, Parking"),
                ("Manali Pine Valley Retreat", "Manali · India", 175, "Cedar cottages overlooking the Beas valley with bonfire evenings.", 10, 7, "WiFi, Mountain View, Fireplace, Breakfast, Bonfire, Parking"),
            ]
            for name, loc, price, desc, rooms, avail, amenities in stays:
                HotelService.objects.update_or_create(
                    vendor=provider_by_type["hotel"],
                    room_type=name,
                    defaults={
                        "category": "stay",
                        "property_type": "Eco Lodge",
                        "location": loc,
                        "review": desc,
                        "description": desc,
                        "amenities": amenities,
                        "rating": "4.9",
                        "total_rooms": rooms,
                        "available_rooms": avail,
                        "max_guests": 4,
                        "room_price": price,
                        "operational_status": "Active",
                        "approval_status": "APPROVED",
                        "publication_status": "PUBLISHED",
                        "is_active": True,
                    },
                )

            # --- Adventures & Tours (HotelService used as experience listings) ---
            adventures = [
                ("Desert Safari Adventure", "Dubai · UAE", 135, "Dune bashing, camel ride and Bedouin camp dinner.", 20, 15, "4x4 Pickup, Guide, Dinner, Camel Ride, Insurance"),
                ("Great Barrier Reef Dive Tour", "Cairns · Australia", 210, "Certified scuba dive among coral gardens.", 12, 9, "Equipment, Instructor, Boat, Lunch, Insurance"),
                ("Machu Picchu Sunrise Trek", "Cusco · Peru", 180, "Guided Inca Trail sunrise ascent with porters.", 16, 11, "Guide, Porters, Permits, Breakfast, Transfers"),
                ("Serengeti Big-5 Safari", "Serengeti · Tanzania", 650, "Open-jeep safari with ranger and tracker.", 8, 6, "4x4 Jeep, Ranger, Park Fees, Lunch, Water"),
                ("Kyoto Bamboo Forest E-Bike Tour", "Kyoto · Japan", 55, "E-bike ride through Arashiyama groves.", 25, 20, "E-Bike, Guide, Helmet, Water, Insurance"),
                ("Iceland Glacier Hike", "Vík · Iceland", 175, "Crampon hike on Sólheimajökull glacier.", 10, 8, "Crampons, Guide, Helmet, Transport, Insurance"),
                ("Santorini Caldera Catamaran", "Santorini · Greece", 145, "Sunset sail with volcanic hot-spring swim.", 40, 32, "Catamaran, Crew, Dinner, Drinks, Snorkeling"),
                ("Swiss Alps Paragliding", "Interlaken · Switzerland", 220, "Tandem paraglide over Lauterbrunnen valley.", 6, 4, "Tandem Pilot, Gear, Photos, Insurance, Transport"),
                ("New Zealand Milford Track", "Fiordland · NZ", 300, "Multi-day guided hike through fiords.", 14, 10, "Guide, Lodge Stay, Meals, Boat Transfer, Permits"),
                ("Morocco Sahara Camel Trek", "Merzouga · Morocco", 95, "Overnight camel trek to desert camp.", 20, 16, "Camel, Guide, Tent, Dinner, Breakfast"),
            ]
            for name, loc, price, desc, rooms, avail, amenities in adventures:
                HotelService.objects.update_or_create(
                    vendor=provider_by_type["adventure"],
                    room_type=name,
                    defaults={
                        "category": "adventure",
                        "property_type": "Guided Tour",
                        "location": loc,
                        "review": desc,
                        "description": desc,
                        "amenities": amenities,
                        "rating": "4.8",
                        "total_rooms": rooms,
                        "available_rooms": avail,
                        "max_guests": 8,
                        "room_price": price,
                        "operational_status": "Active",
                        "approval_status": "APPROVED",
                        "publication_status": "PUBLISHED",
                        "is_active": True,
                    },
                )

            # --- Flights (FlightService) ---
            flights = [
                ("SkyWay Airlines", "SW101", "John F. Kennedy Intl (JFK)", "Heathrow (LHR)", "08:00", "20:00", 420, 180, 140),
                ("SkyWay Airlines", "SW202", "Los Angeles (LAX)", "Narita (NRT)", "11:30", "15:45+1", 890, 240, 90),
                ("SkyWay Airlines", "SW303", "Dubai (DXB)", "London Gatwick (LGW)", "03:15", "07:45", 380, 300, 110),
                ("SkyWay Airlines", "SW404", "Sydney (SYD)", "Auckland (AKL)", "10:00", "12:20", 210, 220, 75),
                ("SkyWay Airlines", "SW505", "Toronto (YYZ)", "Vancouver (YVR)", "07:10", "09:25", 160, 150, 60),
                ("SkyWay Airlines", "SW606", "Frankfurt (FRA)", "Singapore (SIN)", "22:00", "07:30+1", 720, 260, 100),
                ("SkyWay Airlines", "SW707", "Paris (CDG)", "Cape Town (CPT)", "21:40", "07:10+1", 610, 200, 85),
                ("SkyWay Airlines", "SW808", "Tokyo (HND)", "Seoul (ICN)", "09:00", "11:15", 190, 280, 130),
                ("SkyWay Airlines", "SW909", "Madrid (MAD)", "Mexico City (MEX)", "16:50", "22:30", 540, 240, 95),
                ("SkyWay Airlines", "SW1010", "Bangkok (BKK)", "Phuket (HKT)", "07:55", "09:20", 95, 180, 170),
            ]
            dep_base = now + timedelta(days=7)
            for i, (airline, fn, dep, arr, dt, at, price, seats, avail) in enumerate(flights):
                FlightService.objects.get_or_create(
                    flight_number=fn,
                    defaults={
                        "vendor": provider_by_type["flight"],
                        "airline_name": airline,
                        "departure_airport": dep,
                        "arrival_airport": arr,
                        "departure_datetime": dep_base + timedelta(hours=i, minutes=i * 13),
                        "arrival_datetime": dep_base + timedelta(hours=i + 8, minutes=i * 13 + 45),
                        "price": price,
                        "total_seats": seats,
                    },
                )

            # --- Trains (TrainService) ---
            trains = [
                ("Eurostar Express", "E9001", "London St Pancras", "Paris Gare du Nord", "07:01", "10:21", 120, 300, 200),
                ("Eurostar Express", "E9002", "Brussels Midi", "Amsterdam Centraal", "08:52", "11:04", 85, 250, 180),
                ("Iron Rail Railways", "IR205", "Chicago Union", "Denver Union", "14:00", "07:15+1", 220, 400, 250),
                ("Iron Rail Railways", "IR310", "Toronto Union", "Montreal Central", "06:30", "11:30", 95, 320, 210),
                ("Shinkansen Nozomi", "N1", "Tokyo", "Osaka", "09:00", "12:10", 160, 1000, 600),
                ("Shinkansen Nozomi", "N2", "Osaka", "Kyoto", "13:00", "13:45", 60, 1000, 700),
                ("TGV Lyria", "TGV9574", "Paris Gare de Lyon", "Geneva Cornavin", "07:23", "09:32", 110, 350, 220),
                ("TGV Lyria", "TGV9582", "Zurich HB", "Paris Gare de Lyon", "10:04", "12:15", 130, 350, 200),
                ("Rajdhani Express", "RAJ2", "New Delhi", "Mumbai Central", "16:55", "08:35+1", 75, 700, 400),
                ("VIA Rail Canadian", "VIA1", "Vancouver", "Toronto", "10:00", "20:00+2", 480, 280, 150),
            ]
            for i, (name, num, dep, arr, dt, at, price, seats, avail) in enumerate(trains):
                TrainService.objects.get_or_create(
                    train_number=num,
                    defaults={
                        "vendor": provider_by_type["train"],
                        "train_name": name,
                        "departure_station": dep,
                        "arrival_station": arr,
                        "departure_datetime": dep_base + timedelta(hours=i, minutes=i * 11),
                        "arrival_datetime": dep_base + timedelta(hours=i + 3, minutes=i * 11 + 20),
                        "total_seats": seats,
                        "price": price,
                    },
                )

            # --- Buses (BusService) ---
            buses = [
                ("Coastline Express", "CB101", "Los Angeles", "San Francisco", "07:00", "15:30", 55, 50, 40),
                ("Coastline Express", "CB202", "San Diego", "Las Vegas", "22:00", "09:00+1", 65, 50, 45),
                ("Coastline Express", "CB303", "Phoenix", "Tucson", "06:15", "09:45", 35, 45, 30),
                ("Coastline Express", "CB404", "Seattle", "Portland", "08:00", "12:30", 45, 55, 35),
                ("Coastline Express", "CB505", "Austin", "Dallas", "09:30", "14:00", 40, 50, 38),
                ("Coastline Express", "CB606", "Boston", "New York", "07:45", "10:30", 30, 55, 20),
                ("Coastline Express", "CB707", "Miami", "Orlando", "11:00", "15:45", 40, 50, 42),
                ("Coastline Express", "CB808", "Denver", "Salt Lake City", "06:30", "15:15", 70, 45, 30),
                ("Coastline Express", "CB909", "Nashville", "Memphis", "10:00", "13:30", 38, 45, 28),
                ("Coastline Express", "CB1010", "Atlanta", "Charlotte", "08:45", "12:15", 42, 50, 33),
            ]
            for i, (name, num, dep, arr, dt, at, price, seats, avail) in enumerate(buses):
                BusService.objects.get_or_create(
                    bus_number=num,
                    defaults={
                        "vendor": provider_by_type["bus"],
                        "bus_name": name,
                        "departure_location": dep,
                        "arrival_location": arr,
                        "departure_datetime": dep_base + timedelta(hours=i, minutes=i * 9),
                        "arrival_datetime": dep_base + timedelta(hours=i + 6, minutes=i * 9 + 30),
                        "bus_review": "Reliable coach with Wi-Fi and reclining seats.",
                        "price": price,
                        "total_seats": seats,
                    },
                )

        total = (
            HotelService.objects.count()
            + FlightService.objects.count()
            + TrainService.objects.count()
            + BusService.objects.count()
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded successfully: {HotelService.objects.count()} stays/adventures, "
                f"{FlightService.objects.count()} flights, {TrainService.objects.count()} trains, "
                f"{BusService.objects.count()} buses = {total} travel service records."
            )
        )
