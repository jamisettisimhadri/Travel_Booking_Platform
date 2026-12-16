"""Populate the structured attributes used by the category filter sidebar.

The listing tables already exist, so this migration only backfills the fields
added in 0010 and seeds a small bike-rental inventory (the platform previously
had no bike category at all). It is idempotent and safe to re-run.
"""

from django.contrib.auth.hashers import make_password
from django.db import migrations


CAR_ATTRIBUTES = {
    "Tesla Model Y · Electric SUV": ("SUV", "Electric", "Automatic", "5", "AC"),
    "Jeep Wrangler · 4x4": ("SUV", "Petrol", "Automatic", "5", "AC"),
    "Mercedes V-Class · 7 seats": ("MUV", "Diesel", "Automatic", "7", "AC"),
    "Toyota Corolla Hybrid": ("Sedan", "Petrol", "Automatic", "5", "AC"),
    "Land Rover Defender": ("SUV", "Diesel", "Automatic", "5", "AC"),
    "Fiat 500 Cabriolet": ("Hatchback", "Petrol", "Manual", "4", "AC"),
    "Ford Ranger Wildtrak": ("SUV", "Diesel", "Automatic", "5", "AC"),
    "Volkswagen California Camper": ("MUV", "Diesel", "Automatic", "4", "AC"),
    "BMW X5 · Premium SUV": ("SUV", "Petrol", "Automatic", "5", "AC"),
    "Kia Sorento · 7 seats": ("SUV", "Diesel", "Automatic", "7", "AC"),
}

FLIGHT_STOPS = (0, 0, 1, 0, 1, 2, 0, 1, 0, 2)
FLIGHT_BAGGAGE = ("15 kg", "20 kg", "25 kg", "20 kg", "30 kg", "25 kg", "20 kg", "15 kg", "30 kg", "20 kg")
FLIGHT_CLASSES = (
    "Economy",
    "Economy,Premium Economy",
    "Economy,Business",
    "Economy",
    "Economy,Premium Economy,Business",
    "Economy,Premium Economy,Business,First",
    "Economy,Business",
    "Economy",
    "Economy,Premium Economy,Business",
    "Economy",
)
FLIGHT_RATINGS = ("4.5", "4.7", "4.3", "4.6", "4.8", "4.4", "4.7", "4.2", "4.9", "4.5")

BUS_SEATING = ("semi_sleeper", "seater", "sleeper", "semi_sleeper", "seater", "sleeper", "semi_sleeper", "seater", "sleeper", "semi_sleeper")
BUS_AC = (True, True, False, True, False, True, True, False, True, True)
BUS_CATEGORY = ("Luxury", "Standard", "Luxury", "Standard", "Standard", "Luxury", "Standard", "Luxury", "Standard", "Standard")
BUS_VOLVO = (True, False, False, False, False, True, False, False, True, False)
BUS_RATINGS = ("4.6", "4.4", "4.8", "4.3", "4.5", "4.7", "4.2", "4.6", "4.8", "4.5")

BIKE_PROVIDER = {
    "email": "velocity.bikes@example.com",
    "phone": "919876543218",
    "business_name": "Velocity Bike Rentals",
    "address": "Manali, Himachal Pradesh, India",
    "contact": "+91 1902 555 0144",
}

BIKES = (
    ("Royal Enfield Classic 350", "Manali · India", 28, "Cruiser", "350cc+", "Petrol", "Manual", 35, 4.7, 8, 6,
     "Helmet, Saddle Bags, Roadside Assistance, GPS Mount", "Timeless cruiser for Himalayan highway days."),
    ("Yamaha YZF-R15", "Goa · India", 32, "Sports", "150cc", "Petrol", "Manual", 45, 4.6, 6, 4,
     "Helmet, Riding Gloves, Roadside Assistance, Phone Mount", "Track-bred sports bike for coastal runs."),
    ("Honda Activa 6G", "Udaipur · India", 18, "Scooter", "100cc", "Petrol", "Automatic", 50, 4.4, 12, 9,
     "Helmet, Phone Mount, Roadside Assistance", "Easy automatic scooter for old-city lanes."),
    ("TVS Apache RTR 200 4V", "Bengaluru · India", 26, "Sports", "200cc", "Petrol", "Manual", 40, 4.5, 8, 6,
     "Helmet, Riding Gloves, Roadside Assistance", "Quick naked street bike for weekend rides."),
    ("Royal Enfield Himalayan 450", "Leh · India", 38, "Cruiser", "350cc+", "Petrol", "Manual", 32, 4.8, 5, 3,
     "Helmet, Luggage Rack, Roadside Assistance, Spare Fuel", "Built for high-altitude gravel and passes."),
    ("Ola S1 Pro", "Mumbai · India", 22, "Scooter", "100cc", "Electric", "Automatic", 195, 4.3, 10, 8,
     "Helmet, Charger, Phone Mount, Roadside Assistance", "Zero-emission electric scooter for city trips."),
    ("Bajaj Pulsar NS200", "Pune · India", 24, "Sports", "200cc", "Petrol", "Manual", 38, 4.4, 9, 7,
     "Helmet, Riding Gloves, Roadside Assistance", "Agile street bike with strong mid-range."),
    ("Harley-Davidson Street 750", "Jaipur · India", 55, "Cruiser", "350cc+", "Petrol", "Manual", 30, 4.9, 4, 2,
     "Helmet, Leather Saddle Bags, Roadside Assistance", "Premium cruiser for desert highway escapes."),
    ("Honda CB Shine", "Hyderabad · India", 15, "Standard", "125cc", "Petrol", "Manual", 55, 4.2, 14, 11,
     "Helmet, Phone Mount, Roadside Assistance", "Reliable commuter for everyday city travel."),
    ("Ather 450X", "Chennai · India", 20, "Scooter", "100cc", "Electric", "Automatic", 150, 4.5, 10, 8,
     "Helmet, Charger, Phone Mount, Roadside Assistance", "Fast-charging electric scooter with connected dash."),
)


def _car_attributes(item):
    name = (item.room_type or "").strip()
    if name in CAR_ATTRIBUTES:
        return CAR_ATTRIBUTES[name]
    text = f"{name} {item.property_type or ''} {item.amenities or ''}".lower()
    car_type = "SUV" if ("suv" in text or "4x4" in text) else "MUV" if ("van" in text or "7 seats" in text) else "Sedan"
    fuel = "Electric" if "electric" in text else "Diesel" if "diesel" in text else "Petrol"
    transmission = "Manual" if "manual" in text and "automatic" not in text else "Automatic"
    seats = "7" if "7 seats" in text else "4" if "4 seats" in text else "5"
    ac = "Non-AC" if "non-ac" in text or "non ac" in text else "AC"
    return car_type, fuel, transmission, seats, ac


def _city_points(location, prefix):
    city = (location or "City").split(",")[0].strip()
    return [f"{city} Central Station", f"{city} Downtown", f"{city} Airport"]


def forwards(apps, schema_editor):
    HotelService = apps.get_model("travel_services", "HotelService")
    FlightService = apps.get_model("travel_services", "FlightService")
    BusService = apps.get_model("travel_services", "BusService")
    ServiceProvider = apps.get_model("travel_services", "ServiceProvider")
    User = apps.get_model("travel_user", "User")

    # --- Cars: structured attributes in the existing metadata JSON column ---
    for item in HotelService.objects.filter(category="car_rental"):
        car_type, fuel, transmission, seats, ac = _car_attributes(item)
        metadata = dict(item.metadata or {})
        metadata.update({
            "car_type": car_type,
            "fuel_type": fuel,
            "transmission": transmission,
            "seating_capacity": seats,
            "ac": ac,
        })
        item.metadata = metadata
        item.save(update_fields=["metadata"])

    # --- Flights: new structured attribute columns ---
    for index, flight in enumerate(FlightService.objects.order_by("flight_service_id")):
        position = index % len(FLIGHT_STOPS)
        flight.stops = FLIGHT_STOPS[position]
        flight.baggage_allowance = FLIGHT_BAGGAGE[position]
        flight.travel_classes = FLIGHT_CLASSES[position]
        flight.rating = FLIGHT_RATINGS[position]
        flight.save(update_fields=["stops", "baggage_allowance", "travel_classes", "rating"])

    # --- Buses: category attributes + boarding/dropping points ---
    for index, bus in enumerate(BusService.objects.order_by("bus_service_id")):
        position = index % len(BUS_SEATING)
        bus.bus_type = BUS_SEATING[position]
        bus.is_ac = BUS_AC[position]
        bus.bus_category = BUS_CATEGORY[position]
        bus.is_volvo = BUS_VOLVO[position]
        bus.rating = BUS_RATINGS[position]
        if not bus.boarding_points:
            bus.boarding_points = _city_points(bus.departure_location, "boarding")
        if not bus.dropping_points:
            bus.dropping_points = _city_points(bus.arrival_location, "dropping")
        bus.save(update_fields=[
            "bus_type", "is_ac", "bus_category", "is_volvo", "rating",
            "boarding_points", "dropping_points",
        ])

    # --- Bike rentals: seed a provider and listing inventory ---
    user, created = User.objects.get_or_create(
        email=BIKE_PROVIDER["email"],
        defaults={
            "first_name": "Velocity",
            "last_name": "Bikes",
            "phone_number": BIKE_PROVIDER["phone"],
            "role": "vendor",
            "password": make_password("VendorPass123!"),
        },
    )
    if not created and not user.password:
        user.password = make_password("VendorPass123!")
        user.save(update_fields=["password"])

    provider, _ = ServiceProvider.objects.get_or_create(
        user=user,
        defaults={
            "business_name": BIKE_PROVIDER["business_name"],
            "address": BIKE_PROVIDER["address"],
            "type_of_business": "bike_rental",
            "contact_number": BIKE_PROVIDER["contact"],
            "verification_status": True,
        },
    )
    if not provider.verification_status:
        provider.verification_status = True
        provider.save(update_fields=["verification_status"])

    for name, location, price, bike_type, engine, fuel, transmission, mileage, rating, total, available, amenities, description in BIKES:
        HotelService.objects.update_or_create(
            vendor=provider,
            room_type=name,
            defaults={
                "category": "bike_rental",
                "property_type": "Bike Rental",
                "location": location,
                "review": description,
                "description": description,
                "amenities": amenities,
                "rating": str(rating),
                "total_rooms": total,
                "available_rooms": available,
                "max_guests": 2,
                "room_price": price,
                "operational_status": "Active",
                "approval_status": "APPROVED",
                "publication_status": "PUBLISHED",
                "is_active": True,
                "metadata": {
                    "bike_type": bike_type,
                    "engine_capacity": engine,
                    "fuel_type": fuel,
                    "transmission": transmission,
                    "mileage": mileage,
                },
            },
        )


def backwards(apps, schema_editor):
    HotelService = apps.get_model("travel_services", "HotelService")
    ServiceProvider = apps.get_model("travel_services", "ServiceProvider")
    User = apps.get_model("travel_user", "User")

    HotelService.objects.filter(vendor__user__email=BIKE_PROVIDER["email"]).delete()
    ServiceProvider.objects.filter(user__email=BIKE_PROVIDER["email"]).delete()
    User.objects.filter(email=BIKE_PROVIDER["email"]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("travel_services", "0010_busservice_bus_category_busservice_is_volvo_and_more"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
