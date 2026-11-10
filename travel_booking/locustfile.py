"""
Locust load tests for Tripway.

Progressive scenarios: 50 -> 100 -> 250 -> 500 -> 1000 concurrent users.
Uses isolated test accounts only. Never destructive.

Run (Windows dev):
    C:\360prt\traveling_booking_platform\code\travel\Scripts\locust.exe -f locustfile.py --host http://127.0.0.1:8000

Headless example (smoke, 50 users, 2 min):
    locust -f locustfile.py --host http://127.0.0.1:8000 --users 50 --spawn-rate 5 --run-time 2m --headless -L WARNING

Collect stats to CSV:
    locust -f locustfile.py --host http://127.0.0.1:8000 --headless --stats-prefix locust_results
"""
import os

from locust import HttpUser, task, between, events


BASE = os.getenv("TRIPWAY_BASE_URL", "http://127.0.0.1:8000")
TEST_EMAIL = os.getenv("LOCUST_EMAIL", "locust-test@tripway.example")
TEST_PASSWORD = os.getenv("LOCUST_PASSWORD", "Locust@123")


def _auth_header(client):
    r = client.post("/api/auth/login/", json={"identifier": TEST_EMAIL, "password": TEST_PASSWORD})
    if r.status_code != 200:
        return None
    token = r.json().get("access") or r.json().get("token") or ""
    return {"Authorization": f"Bearer {token}"} if token else None


class TravellerUser(HttpUser):
    """Simulates a normal traveller browsing + booking."""

    wait_time = between(1, 3)

    def on_start(self):
        self.headers = _auth_header(self.client) or {}

    @task(5)
    def homepage(self):
        self.client.get("/")

    @task(3)
    def search(self):
        self.client.get("/api/search/?q=stay")
        self.client.get("/api/search/?q=flight")

    @task(2)
    def profile(self):
        self.client.get("/api/profile/", headers=self.headers)

    @task(2)
    def bookings(self):
        self.client.get("/api/bookings/", headers=self.headers)

    @task(1)
    def create_booking(self):
        # Non-destructive test: creates a PENDING booking; clean up in DB after.
        payload = {
            "item_name": "Locust test stay",
            "location": "Test City",
            "destination": "Test City",
            "check_in": "2027-01-10",
            "check_out": "2027-01-12",
            "guests": 1,
            "price_per_night": "100.00",
            "service_type": "stay",
        }
        self.client.post("/api/bookings/", json=payload, headers=self.headers)


class AnonymousUser(HttpUser):
    """Search + homepage without auth (cache stress)."""

    wait_time = between(0.5, 2)

    @task(4)
    def homepage(self):
        self.client.get("/")

    @task(6)
    def search(self):
        for q in ("stay", "flight", "adventure", "trek", "car"):
            self.client.get(f"/api/search/?q={q}")


class LoginUser(HttpUser):
    """Login-heavy (throttle verification)."""

    wait_time = between(0.5, 1.5)

    @task
    def login(self):
        self.client.post("/api/auth/login/", json={"identifier": TEST_EMAIL, "password": TEST_PASSWORD})


@events.quitting.add_listener
def _(environment, **_kwargs):
    stats = environment.stats
    print(f"\nLocust results: {stats.total.num_requests} requests, "
          f"p95={stats.total.get_response_time_percentile(95):.0f}ms, "
          f"p99={stats.total.get_response_time_percentile(99):.0f}ms, "
          f"errors={stats.total.fail_ratio * 100:.2f}%")
