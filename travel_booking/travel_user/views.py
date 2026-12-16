import hashlib
import hmac
import os
import secrets
from django.db import connection, models
import logging
from django.contrib.auth import logout as django_logout
from django.shortcuts import render, redirect
from django.utils import timezone
from django.views.decorators.cache import never_cache
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status, serializers
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenRefreshView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from .models import (
    LoginHistory,
    NotificationPreference,
    PaymentMethod,
    SavedTraveller,
    User,
    UserSession,
    Vendor,
    VendorDocuments,
    VendorApplications,
    WishlistItem,
)
from django.conf import settings
from google.oauth2 import id_token
from google.auth.transport import requests

from .sms import (
    SMSDeliveryError,
    check_verification,
    effective_backend,
    normalize_phone_number,
    send_otp_sms,
    send_verification,
)

from datetime import timedelta #this import is used to calculate the expiry time of the OTP
from decimal import Decimal
from .serializers import (
    BookingSerializer,
    LoginHistorySerializer,
    NotificationPreferenceSerializer,
    PaymentMethodSerializer,
    ProfileSerializer,
    SavedTravellerSerializer,
    UserSerializer,
    UserSessionSerializer,
    WishlistSerializer,
)
from travel_services.models import Booking, ServiceProvider
from travel_booking.throttling import SearchThrottle
from .visa_rules import visa_guidance
import datetime

logger = logging.getLogger(__name__)



def user_payload(user):
    """Single source of truth for the logged-in user in API responses."""
    photo = getattr(user, "profile_photo", None)
    photo_url = photo.url if photo and getattr(photo, "url", "") else ""
    return {
        "id": user.pk,
        "user_id": user.pk,
        "first_name": user.first_name or "",
        "last_name": user.last_name or "",
        "email": user.email or "",
        "phone": user.phone_number or "",
        "phone_number": user.phone_number or "",
        "role": user.role or "user",
        "profile_photo": photo_url,
        "profile_photo_url": photo_url,
        "avatar_url": photo_url,
        "two_factor_enabled": bool(getattr(user, "two_factor_enabled", False)),
    }


def find_user_by_identifier(identifier):
    """Return the user for an email address or phone number, or None."""
    identifier = (identifier or "").strip()
    if not identifier:
        return None

    if '@' in identifier:
        return User.objects.filter(email__iexact=identifier).first()

    normalized = normalize_phone_number(identifier)
    user = User.objects.filter(phone_number=normalized).first()
    if user:
        return user

    user = User.objects.filter(phone_number=identifier).first()
    if user:
        return user

    # Fall back to matching the last 10 digits, so "+91 98765 43210",
    # "09876543210" and "9876543210" all resolve to the same person.
    digits = "".join(ch for ch in identifier if ch.isdigit())
    if digits:
        for candidate in User.objects.exclude(phone_number=""):
            candidate_digits = "".join(ch for ch in candidate.phone_number if ch.isdigit())
            if candidate_digits.endswith(digits[-10:]):
                return candidate

    return None

def login_view(request):
    return render(request, 'login.html', {
        'google_client_id': getattr(settings, 'GOOGLE_CLIENT_ID', ''),
    })


def home_view(request):
    return render(request, 'home.html')


def search_results_view(request):
    """MakeMyTrip-style results page; listings are loaded from the public API."""
    return render(request, 'search_results.html')


def property_detail_view(request, pk):
    """Public property details page; data is loaded from the public API."""
    return render(request, 'property_detail.html', {'property_id': pk})


def profile_view(request):
    return render(request, 'profile.html')


def dashboard_view(request):
    return render(request, 'dashboard.html')


class RegisterAPI(APIView):
    # Public endpoint: never let a stale token/cookie block registration.
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["AuthThrottle"]).AuthThrottle]
    throttle_scope = "auth"

    def post(self, request):
        first_name = request.data.get('first_name')
        last_name  = request.data.get('last_name')
        phone      = request.data.get('phone')
        email      = request.data.get('email')
        password   = request.data.get('password')

        if not first_name or not last_name or not phone or not email or not password:
            return Response(
                {"message": "All fields are required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        if User.objects.filter(email=email).exists():
            return Response(
                {"message": "Email already exists"},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            user = User(
                first_name=first_name,
                last_name=last_name,
                phone_number=phone,
                email=email,
            )
            user.set_password(password)
            user.save()
        except Exception as e:
            return Response(
                {"message": "Registration failed", "detail": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        # Create the Razorpay customer up front so saved cards are tied to this
        # account. Best-effort only: a gateway outage must never block signup;
        # the payment flow retries lazily when needed.
        try:
            from travel_notifications import razorpay_gateway

            customer = razorpay_gateway.create_customer(
                name=(
                    f"{first_name} {last_name}".strip()
                    if len(f"{first_name} {last_name}".strip()) >= 3
                    else email.split("@")[0]
                ),
                email=email,
                contact=phone or None,
                notes={"user_id": str(user.pk)},
            )
            customer_id = str((customer or {}).get("id") or "").strip()
            if customer_id:
                user.razorpay_customer_id = customer_id
                user.save(update_fields=["razorpay_customer_id", "updated_at"])
        except Exception:
            logger.info("Razorpay customer not created at registration for %s", email)

        return Response(
            {
                "message": "Account created successfully",
                "user": {
                    "id": user.pk,             # was user.id → caused AttributeError
                    "first_name": user.first_name,
                    "last_name": user.last_name,
                    "phone": user.phone_number,
                    "email": user.email,
                }
            },
            status=status.HTTP_201_CREATED
        )


def ensure_vendor_tables():
    """Ensure vendor tables exist (migrations own the schema on MySQL).
    Legacy SQLite DDL removed — on MySQL Django migrations create the tables;
    this hook is a no-op besides demo seeding, silencing MySQL 1064 warnings.
    """
    pass


def _vendor_location(vendor):
    parts = [vendor.city, vendor.state, vendor.country]
    location = ", ".join([part for part in parts if part])
    return location or vendor.business_address or "N/A"


def _vendor_public_payload(vendor):
    """Single source of truth for a vendor's public profile.

    Mirrors the existing ``Vendor`` / ``VendorApplications`` tables — no new
    model, no duplicated data. Only business-safe fields are returned; bank
    details, password hashes and account credentials never leave the server.
    """
    user = vendor.user
    photo = getattr(user, "profile_photo", None) if user else None
    logo_url = photo.url if photo and getattr(photo, "url", "") else ""
    application = vendor.applications.first()
    business_type = (vendor.business_type or "").strip()
    return {
        "vendor_id": vendor.id,
        "application_id": application.application_number if application else "",
        "business_name": vendor.business_name or "N/A",
        "owner_name": vendor.owner_name or "N/A",
        "business_type": business_type or "N/A",
        "description": vendor.business_description or "",
        "location": _vendor_location(vendor),
        "city": vendor.city or "",
        "state": vendor.state or "",
        "country": vendor.country or "",
        "address": vendor.business_address or "",
        "website": vendor.website or "",
        "business_email": vendor.business_email or vendor.email or "",
        "business_phone": vendor.business_phone or vendor.phone or "",
        "logo_url": logo_url,
        "services": [business_type] if business_type else [],
        "approved_at": application.reviewed_at.isoformat() if application and application.reviewed_at else "",
    }


class PublicVendorListAPI(APIView):
    """Public, read-only list of approved + active Tripway partners.

    This is the API the Home Page vendor directory consumes. Only vendors
    whose application is APPROVED, account is ACTIVE and verification flag is
    true are eligible — i.e. exactly what the Admin Portal approval action
    writes to MySQL.
    """
    permission_classes = [AllowAny]
    throttle_classes = [SearchThrottle]
    throttle_scope = "search"

    def get(self, request):
        query = (request.query_params.get("q") or "").strip()
        business_type = (request.query_params.get("business_type") or "").strip()

        vendors_qs = (
            Vendor.objects.filter(
                models.Q(user__isnull=True) | models.Q(user__active=True),
                application_status="APPROVED",
                account_status="ACTIVE",
                vendor_verified=True,
            )
            .select_related("user")
            .prefetch_related("applications")
            .order_by("-created_at")
        )
        if query:
            vendors_qs = vendors_qs.filter(
                models.Q(business_name__icontains=query)
                | models.Q(owner_name__icontains=query)
                | models.Q(business_type__icontains=query)
                | models.Q(city__icontains=query)
                | models.Q(state__icontains=query)
                | models.Q(country__icontains=query)
            )
        if business_type:
            vendors_qs = vendors_qs.filter(business_type__icontains=business_type)

        vendors = [_vendor_public_payload(vendor) for vendor in vendors_qs]
        return Response({"count": len(vendors), "vendors": vendors}, status=status.HTTP_200_OK)


class VendorMeAPI(APIView):
    """Authenticated vendor profile used by the Partner Dashboard.

    Resolves the linked ``Vendor`` row from the JWT user (never from client
    submitted ids) and refuses to return dashboard data until the application
    is approved and the account active.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return Response({"message": "Vendor sign-in required."}, status=status.HTTP_401_UNAUTHORIZED)

        vendor = (
            Vendor.objects.filter(models.Q(user=user) | models.Q(email__iexact=user.email or ""))
            .select_related("user")
            .prefetch_related("applications")
            .first()
        )
        if not vendor:
            return Response({"message": "No vendor profile is linked to this account."}, status=status.HTTP_404_NOT_FOUND)

        payload = _vendor_public_payload(vendor)
        payload.update({
            "application_status": vendor.application_status,
            "account_status": vendor.account_status,
            "vendor_verified": vendor.vendor_verified,
            # Own-account banking details for the Partner Settings form.
            "bank_holder_name": vendor.bank_holder_name or "",
            "bank_name": vendor.bank_name or "",
            "account_number": vendor.account_number or "",
            "ifsc_code": vendor.ifsc_code or "",
            "upi_id": vendor.upi_id or "",
            "can_access_dashboard": (
                vendor.application_status == "APPROVED"
                and vendor.account_status == "ACTIVE"
                and vendor.vendor_verified
            ),
        })

        if not payload["can_access_dashboard"]:
            payload["message"] = (
                f"Your vendor application is in '{vendor.application_status}' status. "
                "Dashboard access is available after administrator approval."
            )
            return Response(payload, status=status.HTTP_403_FORBIDDEN)

        return Response(payload, status=status.HTTP_200_OK)

def _ensure_vendor_tables_legacy_sqlite():
    # Kept for reference (SQLite syntax) — not executed on MySQL.
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS vendors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_name VARCHAR(150) NOT NULL,
                email VARCHAR(254) NOT NULL UNIQUE,
                phone VARCHAR(20) NOT NULL,
                password_hash VARCHAR(255) NOT NULL,
                business_name VARCHAR(200) NOT NULL,
                business_type VARCHAR(100) NOT NULL,
                business_description TEXT DEFAULT '',
                business_email VARCHAR(254) DEFAULT '',
                business_phone VARCHAR(20) DEFAULT '',
                website VARCHAR(255) DEFAULT '',
                country VARCHAR(100) DEFAULT 'India',
                state VARCHAR(100) DEFAULT '',
                city VARCHAR(100) DEFAULT '',
                business_address TEXT NOT NULL,
                pin_code VARCHAR(20) DEFAULT '',
                bank_holder_name VARCHAR(150) DEFAULT '',
                bank_name VARCHAR(150) DEFAULT '',
                account_number VARCHAR(50) DEFAULT '',
                ifsc_code VARCHAR(30) DEFAULT '',
                upi_id VARCHAR(100) DEFAULT '',
                application_status VARCHAR(50) DEFAULT 'PENDING',
                account_status VARCHAR(50) DEFAULT 'INACTIVE',
                vendor_verified BOOL DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                user_id INTEGER REFERENCES users(id) ON DELETE CASCADE
            );
            """)
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS vendor_documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                document_type VARCHAR(100) NOT NULL,
                file_path VARCHAR(255) DEFAULT '',
                file_name VARCHAR(255) DEFAULT '',
                verification_status VARCHAR(50) DEFAULT 'PENDING',
                uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE
            );
            """)
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS vendor_applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                application_number VARCHAR(50) NOT NULL UNIQUE,
                application_status VARCHAR(50) DEFAULT 'PENDING',
                admin_comments TEXT DEFAULT '',
                rejection_reason TEXT DEFAULT '',
                submitted_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                reviewed_at DATETIME,
                approved_by VARCHAR(100) DEFAULT '',
                vendor_id INTEGER NOT NULL REFERENCES vendors(id) ON DELETE CASCADE
            );
            """)
    except Exception as e:
        logger.warning("ensure_vendor_tables check: %s", e)

    # Seed initial demo partners if table is completely empty
    try:
        if VendorApplications.objects.count() == 0:
            demo_vendors = [
                {
                    "owner": "Marcus Vance",
                    "email": "marcus@patagoniaexp.com",
                    "phone": "+56 9 7812 4490",
                    "biz_name": "Patagonia Glacial Outfitters",
                    "biz_type": "Guided Treks & Expeditions",
                    "city": "Puerto Natales",
                    "state": "Magallanes",
                    "country": "Chile",
                    "address": "Av. Costanera 1420, Puerto Natales",
                    "pin": "6160000",
                    "bank_name": "Banco Santander Chile",
                    "acct": "9482103948",
                    "ifsc": "BSCHCLRM",
                    "app_num": "APP-2026-1042",
                    "status": "APPROVED",
                    "acct_status": "ACTIVE",
                    "verified": True,
                    "approved_by": "Chief Admin Marcus",
                    "comments": "Audited high-altitude rescue insurance & mountain guide certification. Approved."
                },
                {
                    "owner": "Giulia Morricone",
                    "email": "giulia@cortinaalpine.it",
                    "phone": "+39 0436 8612",
                    "biz_name": "Cortina Alpine Sanctuary Lodge",
                    "biz_type": "Lodges & Eco-Stays",
                    "city": "Cortina d'Ampezzo",
                    "state": "Belluno",
                    "country": "Italy",
                    "address": "Località Col Drusciè, Cortina",
                    "pin": "32043",
                    "bank_name": "Intesa Sanpaolo",
                    "acct": "1829401928",
                    "ifsc": "BCITITMM",
                    "app_num": "APP-2026-1088",
                    "status": "APPROVED",
                    "acct_status": "ACTIVE",
                    "verified": True,
                    "approved_by": "Super Admin Vance",
                    "comments": "Zero-emission geothermal heating certificate verified. Bio-dome safety passed."
                },
                {
                    "owner": "Rajeshwar Sharma",
                    "email": "rajesh@himalayanroots.in",
                    "phone": "+91 98160 55421",
                    "biz_name": "Himalayan Ridge Treks & Camps",
                    "biz_type": "Guided Treks & Expeditions",
                    "city": "Manali",
                    "state": "Himachal Pradesh",
                    "country": "India",
                    "address": "Old Manali Road, Near Club House, Manali",
                    "pin": "175131",
                    "bank_name": "HDFC Bank Ltd",
                    "acct": "50100492817263",
                    "ifsc": "HDFC0001824",
                    "upi": "himalayanroots@okhdfcbank",
                    "app_num": "APP-2026-2104",
                    "status": "PENDING",
                    "acct_status": "INACTIVE",
                    "verified": False,
                    "approved_by": "",
                    "comments": "Application submitted. IMF mountain guide logbook and GST verification pending."
                },
                {
                    "owner": "Tenzing Norbu",
                    "email": "tenzing@everestsolu.np",
                    "phone": "+977 9841 293847",
                    "biz_name": "Solu Khumbu Wilderness Safaris",
                    "biz_type": "Guided Treks & Expeditions",
                    "city": "Namche Bazaar",
                    "state": "Sagarmatha",
                    "country": "Nepal",
                    "address": "Main Bazaar St, Ward 4, Namche",
                    "pin": "56000",
                    "bank_name": "Nepal Investment Mega Bank",
                    "acct": "0192837465019",
                    "ifsc": "NIBLNPKT",
                    "app_num": "APP-2026-3021",
                    "status": "PENDING",
                    "acct_status": "INACTIVE",
                    "verified": False,
                    "approved_by": "",
                    "comments": "Newly received registration request. High altitude medical kit review in progress."
                },
                {
                    "owner": "Elin Lindqvist",
                    "email": "elin@tromsoaurora.no",
                    "phone": "+47 776 54321",
                    "biz_name": "Arctic Aurora Glass Domes",
                    "biz_type": "Lodges & Eco-Stays",
                    "city": "Tromso",
                    "state": "Troms",
                    "country": "Norway",
                    "address": "Fjellvegen 28, Kvaløya, Tromsø",
                    "pin": "9100",
                    "bank_name": "DNB Bank ASA",
                    "acct": "12053928174",
                    "ifsc": "DNBNNO22",
                    "app_num": "APP-2026-4190",
                    "status": "ACTION_REQUIRED",
                    "acct_status": "INACTIVE",
                    "verified": False,
                    "approved_by": "",
                    "comments": "Action Required: Please upload renewed Nordic Eco-Tourism certification and winter safety license."
                },
                {
                    "owner": "Damian Croft",
                    "email": "damian@fjordkayaks.co.nz",
                    "phone": "+64 3 249 7000",
                    "biz_name": "Fiordland Sea Kayaks & Lodges",
                    "biz_type": "Combined Outfitter",
                    "city": "Te Anau",
                    "state": "Southland",
                    "country": "New Zealand",
                    "address": "Lakefront Drive 88, Te Anau",
                    "pin": "9600",
                    "bank_name": "ANZ Bank New Zealand",
                    "acct": "06090102938475",
                    "ifsc": "ANZBNZ22",
                    "app_num": "APP-2026-5820",
                    "status": "REJECTED",
                    "acct_status": "INACTIVE",
                    "verified": False,
                    "approved_by": "Compliance Lead Patel",
                    "comments": "Application rejected due to expired maritime public liability insurance. Partner invited to update and re-submit."
                },
                {
                    "owner": "Klaus Brandt",
                    "email": "klaus@bavariaalpine.de",
                    "phone": "+49 8821 7890",
                    "biz_name": "Bavarian High Ridge Huts",
                    "biz_type": "Lodges & Eco-Stays",
                    "city": "Garmisch-Partenkirchen",
                    "state": "Bavaria",
                    "country": "Germany",
                    "address": "Zugspitzstraße 110, Garmisch",
                    "pin": "82467",
                    "bank_name": "Deutsche Bank AG",
                    "acct": "DE89370400440532013000",
                    "ifsc": "DEUTDEDD",
                    "app_num": "APP-2026-6102",
                    "status": "SUSPENDED",
                    "acct_status": "SUSPENDED",
                    "verified": False,
                    "approved_by": "Operations Lead Holloway",
                    "comments": "Account suspended: Seasonal trail safety inspection overdue. Payouts temporarily frozen."
                }
            ]

            for d in demo_vendors:
                u, _ = User.objects.get_or_create(
                    email=d["email"],
                    defaults={
                        "first_name": d["owner"].split(" ")[0],
                        "last_name": d["owner"].split(" ", 1)[1] if " " in d["owner"] else "",
                        "phone_number": d["phone"],
                        "role": "vendor",
                        "active": (d["acct_status"] == "ACTIVE")
                    }
                )
                if not u.check_password("vendor123"):
                    u.set_password("vendor123")
                    u.save()

                v, _ = Vendor.objects.get_or_create(
                    email=d["email"],
                    defaults={
                        "user": u,
                        "owner_name": d["owner"],
                        "phone": d["phone"],
                        "business_name": d["biz_name"],
                        "business_type": d["biz_type"],
                        "business_description": f"Curated wilderness experience in {d['city']}, {d['country']}.",
                        "business_email": d["email"],
                        "business_phone": d["phone"],
                        "website": f"https://www.{d['biz_name'].lower().replace(' ', '')}.com",
                        "country": d["country"],
                        "state": d["state"],
                        "city": d["city"],
                        "business_address": d["address"],
                        "pin_code": d["pin"],
                        "bank_holder_name": d["owner"],
                        "bank_name": d["bank_name"],
                        "account_number": d["acct"],
                        "ifsc_code": d["ifsc"],
                        "upi_id": d.get("upi", ""),
                        "application_status": d["status"],
                        "account_status": d["acct_status"],
                        "vendor_verified": d["verified"]
                    }
                )
                v.set_password("vendor123")
                v.save()

                app, _ = VendorApplications.objects.get_or_create(
                    application_number=d["app_num"],
                    defaults={
                        "vendor": v,
                        "application_status": d["status"],
                        "admin_comments": d["comments"],
                        "rejection_reason": d["comments"] if d["status"] == "REJECTED" else "",
                        "approved_by": d["approved_by"],
                        "reviewed_at": timezone.now() if d["status"] != "PENDING" else None
                    }
                )

                # Seed sample documents
                docs_sample = [
                    ("PAN Card", f"{d['biz_name'].replace(' ', '_')}_PAN.pdf", "VERIFIED" if d["verified"] else "PENDING"),
                    ("GST Certificate", f"{d['biz_name'].replace(' ', '_')}_GST.pdf", "VERIFIED" if d["verified"] else "PENDING"),
                    ("Business Registration Certificate", f"{d['biz_name'].replace(' ', '_')}_RegCert.pdf", "VERIFIED" if d["verified"] else "PENDING"),
                    ("Identity Proof", f"{d['owner'].replace(' ', '_')}_Aadhaar_Passport.pdf", "VERIFIED" if d["verified"] else "PENDING")
                ]
                for doc_type, fn, st in docs_sample:
                    VendorDocuments.objects.get_or_create(
                        vendor=v,
                        document_type=doc_type,
                        defaults={
                            "file_name": fn,
                            "file_path": f"/media/vendor_docs/{d['app_num']}/{fn}",
                            "verification_status": st
                        }
                    )
    except Exception as e:
        logger.warning("Demo vendor seeding note: %s", e)


class VendorRegisterAPI(APIView):
    """
    Multi-Step Vendor Registration API (login required).
    The authenticated user's name/email/phone are authoritative — clients
    cannot submit an application for another account. The application is
    linked to the authenticated user (Vendor.user) in PENDING/INACTIVE
    state until an admin approves it.
    """
    permission_classes = [AllowAny]
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["AuthThrottle"]).AuthThrottle]
    throttle_scope = "auth"

    def post(self, request):
        # Enforce authentication (existing JWT auth, not only frontend route guard).
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return Response({"message": "Please log in to continue with vendor registration."}, status=status.HTTP_401_UNAUTHORIZED)
        # An already-approved vendor cannot re-apply as a new vendor.
        if (getattr(user, "role", "") or "").lower() == "vendor" and Vendor.objects.filter(user=user, application_status="APPROVED", vendor_verified=True).exists():
            return Response({"message": "Your vendor account is already approved. Partner Portal access is enabled."}, status=status.HTTP_400_BAD_REQUEST)
        # Prevent duplicate pending applications from the same user.
        pending = VendorApplications.objects.filter(vendor__user=user, application_status__in=["PENDING", "UNDER_REVIEW", "ACTION_REQUIRED"]).first()
        if pending:
            return Response({"message": f"You already have a pending vendor application ({pending.application_number}). Check its status instead of submitting again.", "application_id": pending.application_number}, status=status.HTTP_400_BAD_REQUEST)

        ensure_vendor_tables()

        # Step 1: Personal Information — authoritative from the authenticated user.
        owner_name = (f"{user.first_name or ''} {user.last_name or ''}".strip() or (request.data.get('owner_name') or '').strip())
        first_name = (user.first_name or (owner_name.split(' ')[0] if owner_name else '')).strip()
        last_name = (user.last_name or (owner_name.split(' ', 1)[1] if ' ' in owner_name else '')).strip()
        email = (user.email or '').strip().lower()
        mobile = (user.phone_number or '').strip()
        # Password fields are legacy (guest registration created the account).
        # For a logged-in user the password already exists — ignore it if sent.
        password = (request.data.get('password') or '').strip()
        confirm_password = (request.data.get('confirm_password') or password).strip()

        # Step 2: Business Information
        business_name = (request.data.get('business_name') or '').strip()
        business_type = (request.data.get('business_type') or request.data.get('type_of_business') or 'Lodges & Eco-Stays').strip()
        business_description = (request.data.get('business_description') or '').strip()
        business_email = (request.data.get('business_email') or email).strip().lower()
        business_phone = (request.data.get('business_phone') or mobile).strip()
        website = (request.data.get('website') or '').strip()

        # Step 3: Business Address
        country = (request.data.get('country') or 'India').strip()
        state = (request.data.get('state') or '').strip()
        city = (request.data.get('city') or '').strip()
        business_address = (request.data.get('business_address') or request.data.get('full_address') or request.data.get('address') or '').strip()
        pin_code = (request.data.get('pin_code') or request.data.get('pincode') or '').strip()

        # Step 5: Bank Details
        bank_holder_name = (request.data.get('bank_holder_name') or request.data.get('account_holder_name') or owner_name).strip()
        bank_name = (request.data.get('bank_name') or '').strip()
        account_number = (request.data.get('account_number') or '').strip()
        ifsc_code = (request.data.get('ifsc_code') or '').strip().upper()
        upi_id = (request.data.get('upi_id') or '').strip()

        # Mandatory Validations
        if not owner_name:
            return Response({"message": "Owner Full Name is required."}, status=status.HTTP_400_BAD_REQUEST)
        if not email or '@' not in email:
            return Response({"message": "A valid Email Address is required."}, status=status.HTTP_400_BAD_REQUEST)
        if not mobile:
            return Response({"message": "Mobile Number is required for identity verification."}, status=status.HTTP_400_BAD_REQUEST)
        # If the client still sends a password, validate it; never create a new
        # account here — the authenticated user's password is already set.
        if password:
            if len(password) < 6:
                return Response({"message": "Password must be at least 6 characters in length."}, status=status.HTTP_400_BAD_REQUEST)
            if password != confirm_password:
                return Response({"message": "Passwords do not match. Please verify your password entry."}, status=status.HTTP_400_BAD_REQUEST)

        if not business_name:
            return Response({"message": "Business Name is required."}, status=status.HTTP_400_BAD_REQUEST)
        if not business_type:
            return Response({"message": "Business Type selection is required."}, status=status.HTTP_400_BAD_REQUEST)
        if not business_address:
            return Response({"message": "Complete Business Operating Address is required."}, status=status.HTTP_400_BAD_REQUEST)

        # Rule: one vendor record per authenticated user (duplicate guard).
        if Vendor.objects.filter(user=user).exists():
            existing_v = Vendor.objects.filter(user=user).first()
            existing_app = existing_v.applications.first() if existing_v else None
            app_ref = f" (Application #{existing_app.application_number})" if existing_app else ""
            return Response({
                "message": f"You already have a vendor record{app_ref}. Check your application status instead of submitting again.",
                "application_id": existing_app.application_number if existing_app else None
            }, status=status.HTTP_400_BAD_REQUEST)

        try:
            # 1. The authenticated user already exists — do not create a new
            # account. Promote to vendor role only after admin approval; keep
            # them as a normal traveller until then.

            # 2. Create Vendor record linked to the authenticated user,
            # PENDING / INACTIVE / UNVERIFIED until admin approval.
            vendor = Vendor(
                user=user,
                owner_name=owner_name,
                email=email,
                phone=mobile,
                business_name=business_name,
                business_type=business_type,
                business_description=business_description,
                business_email=business_email,
                business_phone=business_phone,
                website=website,
                country=country,
                state=state,
                city=city,
                business_address=business_address,
                pin_code=pin_code,
                bank_holder_name=bank_holder_name,
                bank_name=bank_name,
                account_number=account_number,
                ifsc_code=ifsc_code,
                upi_id=upi_id,
                application_status="PENDING",
                account_status="INACTIVE",
                vendor_verified=False
            )
            # Vendor.password_hash mirrors the linked account (single login system preserved).
            vendor.password_hash = getattr(user, "password", "") or ""
            vendor.save()

            # 3. Create legacy ServiceProvider with verification_status=False
            ServiceProvider.objects.create(
                user=user,
                business_name=business_name,
                type_of_business=business_type,
                address=business_address,
                contact_number=business_phone or mobile,
                alternative_contact=mobile,
                verification_status=False
            )

            # 4. Generate unique application ID (e.g., APP-2026-8192)
            year = timezone.now().year
            while True:
                code = secrets.randbelow(9000) + 1000
                app_num = f"APP-{year}-{code}"
                if not VendorApplications.objects.filter(application_number=app_num).exists():
                    break

            app_dossier = VendorApplications.objects.create(
                vendor=vendor,
                application_number=app_num,
                application_status="PENDING",
                admin_comments="Application received and queued for administrative compliance review.",
                rejection_reason=""
            )

            # 5. Handle document uploads
            doc_fields = [
                ("PAN Card", "pan_card"),
                ("GST Certificate", "gst_certificate"),
                ("Business Registration Certificate", "business_reg_certificate"),
                ("Identity Proof", "identity_proof")
            ]

            docs_dir = os.path.join(settings.MEDIA_ROOT, 'vendor_docs', app_num)
            os.makedirs(docs_dir, exist_ok=True)

            for label, field_key in doc_fields:
                uploaded_file = request.FILES.get(field_key)
                if uploaded_file:
                    file_name = uploaded_file.name
                    rel_path = os.path.join('vendor_docs', app_num, file_name)
                    full_path = os.path.join(settings.MEDIA_ROOT, rel_path)
                    with open(full_path, 'wb+') as dest:
                        for chunk in uploaded_file.chunks():
                            dest.write(chunk)
                    file_url = os.path.join(settings.MEDIA_URL, rel_path).replace('\\', '/').replace('//', '/')
                    VendorDocuments.objects.create(
                        vendor=vendor,
                        document_type=label,
                        file_path=file_url,
                        file_name=file_name,
                        verification_status="PENDING"
                    )
                else:
                    text_name = request.data.get(f"{field_key}_name") or request.data.get(field_key)
                    if text_name and isinstance(text_name, str) and len(text_name) > 2:
                        VendorDocuments.objects.create(
                            vendor=vendor,
                            document_type=label,
                            file_path="",
                            file_name=text_name,
                            verification_status="PENDING"
                        )

            # Return success response WITHOUT issuing auth tokens (Dashboard access blocked)
            return Response({
                "success": True,
                "application_id": app_num,
                "business_name": business_name,
                "owner_name": owner_name,
                "application_status": "PENDING",
                "account_status": "INACTIVE",
                "vendor_verified": False,
                "message": f"Vendor application {app_num} submitted successfully! Your application is under administrative review. Partner Dashboard access will be activated upon approval.",
                "redirect_url": f"/vendor-application-status/?app_id={app_num}"
            }, status=status.HTTP_201_CREATED)

        except Exception as e:
            logger.exception("Vendor application creation error")
            return Response({
                "message": "Vendor registration encountered a system error. Please retry.",
                "detail": str(e)
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)



def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "") or None


def _record_login(request, user, refresh_token=None, method="password"):
    """Audit a successful sign-in and create a revocable device session."""
    try:
        from django.utils import timezone as _tz

        ua = (request.META.get("HTTP_USER_AGENT") or "")[:500]
        ip = _client_ip(request)
        LoginHistory.objects.create(
            user=user,
            ip_address=ip if ip else None,
            user_agent=ua,
            method=method,
            success=True,
        )
        refresh_value = str(refresh_token) if refresh_token is not None else ""
        if refresh_value:
            token_hash = hashlib.sha256(refresh_value.encode()).hexdigest()
            UserSession.objects.create(
                user=user,
                refresh_token_hash=token_hash,
                user_agent=ua,
                ip_address=ip if ip else None,
            )
    except Exception:
        logger.exception("Login audit failed for %s", getattr(user, "email", ""))


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def logout_view(request):
    """Sign out the calling browser only.

    JWT access tokens are stateless, so the only server-side handle is the
    refresh token recorded in ``UserSession`` at sign-in. Revoking that one
    row prevents this browser from minting fresh access tokens while leaving
    every other device/session for the same user untouched.
    """
    refresh_value = (request.data.get("refresh") or "").strip()
    revoked = False

    if refresh_value:
        try:
            token = RefreshToken(refresh_value)
            user_id = token.payload.get("user_id")
            token_hash = hashlib.sha256(refresh_value.encode()).hexdigest()
            sessions = UserSession.objects.filter(refresh_token_hash=token_hash)
            if user_id is not None:
                sessions = sessions.filter(user_id=user_id)
            revoked = bool(sessions.update(is_revoked=True))
        except TokenError:
            # Expired or malformed token: there is no live session to revoke.
            pass

    # Also clear any Django session bound to this browser (no-op for pure JWT).
    try:
        django_logout(request)
    except Exception:
        logger.exception("Django session logout failed")

    return Response(
        {"message": "Signed out successfully.", "revoked": revoked},
        status=status.HTTP_200_OK,
    )


class _OldLoginAPI(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        identifier = request.data.get('identifier')
        password   = request.data.get('password')

        if not identifier or not password:
            return Response(
                {"message": "Email and password are required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            user = User.objects.get(email=identifier)
        except User.DoesNotExist:
            return Response(
                {"message": "Incorrect email or password"},
                status=status.HTTP_401_UNAUTHORIZED
            )

        if not user.check_password(password):
            return Response(
                {"message": "Incorrect email or password"},
                status=status.HTTP_401_UNAUTHORIZED
            )

        refresh = RefreshToken.for_user(user)
        _record_login(request, user, refresh, method="password")

        return Response(
            {
                "message": "Login successful",
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "user": user_payload(user),
            },
            status=status.HTTP_200_OK
        )


class LoginAPI(APIView):
    """
    Standard and Vendor Login API.
    A vendor must NOT access the Partner Dashboard until approved by an administrator.
    If application_status != 'APPROVED' or account_status != 'ACTIVE', access is denied
    with status code 403 and redirection to /vendor-application-status/.
    """
    # Public endpoint: a stale access token/cookie must not block sign-in.
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["AuthThrottle"]).AuthThrottle]
    throttle_scope = "auth"

    def post(self, request):
        identifier = (request.data.get('identifier') or '').strip().lower()
        password = request.data.get('password') or ''

        if not identifier or not password:
            return Response(
                {"message": "Email and password are required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            user = User.objects.get(email=identifier)
        except User.DoesNotExist:
            # Check Vendor record directly
            ensure_vendor_tables()
            vendor = Vendor.objects.filter(email=identifier).first()
            if vendor and vendor.check_password(password):
                app = vendor.applications.first()
                app_num = app.application_number if app else ''
                return Response({
                    "message": f"Your vendor account is currently '{vendor.application_status}' (Account: {vendor.account_status}). Dashboard access is restricted until approval.",
                    "requires_approval": True,
                    "application_id": app_num,
                    "application_status": vendor.application_status,
                    "account_status": vendor.account_status,
                    "redirect_url": f"/vendor-application-status/?app_id={app_num}"
                }, status=status.HTTP_403_FORBIDDEN)

            return Response(
                {"message": "Incorrect email or password"},
                status=status.HTTP_401_UNAUTHORIZED
            )

        if not user.check_password(password):
            return Response(
                {"message": "Incorrect email or password"},
                status=status.HTTP_401_UNAUTHORIZED
            )

        # Keep legacy approved vendor accounts in sync: if the application was
        # approved before the role was promoted, correct it at sign-in so the
        # role-based redirect lands on the Partner Portal.
        if user.role != 'vendor' and Vendor.objects.filter(
            models.Q(user=user) | models.Q(email__iexact=user.email),
            application_status='APPROVED',
            account_status='ACTIVE',
            vendor_verified=True,
        ).exists():
            user.role = 'vendor'
            user.save(update_fields=['role'])

        # Enforce Vendor Approval Check
        if user.role == 'vendor':
            ensure_vendor_tables()
            vendor = Vendor.objects.filter(models.Q(user=user) | models.Q(email__iexact=user.email)).first()
            if vendor:
                if vendor.account_status != 'ACTIVE' or vendor.application_status != 'APPROVED' or not vendor.vendor_verified:
                    app = vendor.applications.first()
                    app_num = app.application_number if app else ''
                    return Response({
                        "message": f"Your vendor application is in '{vendor.application_status}' status. Dashboard access is only available after administrator approval.",
                        "requires_approval": True,
                        "application_id": app_num,
                        "application_status": vendor.application_status,
                        "account_status": vendor.account_status,
                        "redirect_url": f"/vendor-application-status/?app_id={app_num}"
                    }, status=status.HTTP_403_FORBIDDEN)

        refresh = RefreshToken.for_user(user)
        _record_login(request, user, refresh, method="password")

        return Response(
            {
                "message": "Login successful",
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "user": user_payload(user),
            },
            status=status.HTTP_200_OK
        )


class VendorApplicationStatusAPI(APIView):
    """
    Public Status Check endpoint for vendor applications.
    Allows vendors to check dossier progress, view admin feedback, and track lifecycle timeline.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        ensure_vendor_tables()
        app_id = (request.query_params.get('app_id') or '').strip().upper()
        email = (request.query_params.get('email') or '').strip().lower()

        app = None
        if app_id:
            app = VendorApplications.objects.filter(application_number=app_id).select_related('vendor').first()
        elif email:
            vendor = Vendor.objects.filter(email__iexact=email).first()
            if vendor:
                app = vendor.applications.first()

        if not app:
            return Response({
                "message": "No vendor application found for the provided identifier. Please verify your Application ID or Email."
            }, status=status.HTTP_404_NOT_FOUND)

        vendor = app.vendor
        docs = [
            {
                "id": d.id,
                "type": d.document_type,
                "file_name": d.file_name or f"{d.document_type}.pdf",
                "file_path": d.file_path,
                "status": d.verification_status,
                "uploaded_at": d.uploaded_at.strftime("%b %d, %Y %H:%M") if d.uploaded_at else ""
            }
            for d in vendor.documents.all()
        ]

        # Construct responsive 4-step progress timeline
        timeline = [
            {
                "step": 1,
                "title": "Application Submitted",
                "desc": f"Dossier {app.application_number} received into registry",
                "date": app.submitted_at.strftime("%b %d, %Y, %I:%M %p") if app.submitted_at else "",
                "state": "completed"
            },
            {
                "step": 2,
                "title": "Compliance & KYC Verification",
                "desc": "PAN, GSTIN, Bank & Safety Document Audit",
                "date": app.reviewed_at.strftime("%b %d, %Y") if app.reviewed_at else "In Progress",
                "state": "completed" if app.application_status == "APPROVED" else ("warning" if app.application_status == "ACTION_REQUIRED" else ("failed" if app.application_status == "REJECTED" else "active"))
            },
            {
                "step": 3,
                "title": "Administrative Board Review",
                "desc": f"Decision: {app.application_status}" + (f" by {app.approved_by}" if app.approved_by else ""),
                "date": app.reviewed_at.strftime("%b %d, %Y") if app.reviewed_at else "Pending Review",
                "state": "completed" if app.application_status == "APPROVED" else ("warning" if app.application_status == "ACTION_REQUIRED" else ("failed" if app.application_status == "REJECTED" else "pending"))
            },
            {
                "step": 4,
                "title": "Partner Dashboard Activation",
                "desc": "Full access to Lodges, Guided Expeditions & Dispatch Hub",
                "date": "Active" if app.application_status == "APPROVED" else "Locked",
                "state": "completed" if app.application_status == "APPROVED" else "pending"
            }
        ]

        return Response({
            "application_id": app.application_number,
            "application_status": app.application_status,
            "account_status": vendor.account_status,
            "vendor_verified": vendor.vendor_verified,
            "business_name": vendor.business_name,
            "business_type": vendor.business_type,
            "business_description": vendor.business_description,
            "owner_name": vendor.owner_name,
            "email": vendor.email,
            "phone": vendor.phone,
            "website": vendor.website,
            "location": f"{vendor.city}, {vendor.state}, {vendor.country}",
            "full_address": vendor.business_address,
            "pin_code": vendor.pin_code,
            "bank_name": vendor.bank_name,
            "bank_holder_name": vendor.bank_holder_name,
            "account_number": f"•••• {vendor.account_number[-4:]}" if len(vendor.account_number) >= 4 else vendor.account_number,
            "ifsc_code": vendor.ifsc_code,
            "upi_id": vendor.upi_id,
            "submitted_at": app.submitted_at.strftime("%b %d, %Y, %I:%M %p") if app.submitted_at else "",
            "reviewed_at": app.reviewed_at.strftime("%b %d, %Y, %I:%M %p") if app.reviewed_at else None,
            "approved_by": app.approved_by,
            "admin_comments": app.admin_comments,
            "rejection_reason": app.rejection_reason,
            "documents": docs,
            "timeline": timeline,
            "can_resubmit": app.application_status in ['ACTION_REQUIRED', 'REJECTED'],
            "can_access_dashboard": (app.application_status == 'APPROVED' and vendor.account_status == 'ACTIVE')
        }, status=status.HTTP_200_OK)


class VendorApplicationResubmitAPI(APIView):
    """
    Allows vendors with ACTION_REQUIRED or REJECTED applications
    to update their business information and re-upload required documents.
    """
    permission_classes = [AllowAny]

    def post(self, request):
        ensure_vendor_tables()
        app_id = (request.data.get('application_id') or '').strip().upper()
        if not app_id:
            return Response({"message": "Application ID is required for resubmission."}, status=status.HTTP_400_BAD_REQUEST)

        app = VendorApplications.objects.filter(application_number=app_id).select_related('vendor').first()
        if not app:
            return Response({"message": "Application not found."}, status=status.HTTP_404_NOT_FOUND)

        vendor = app.vendor
        notes = (request.data.get('resubmit_notes') or request.data.get('comments') or '').strip()

        # Update fields if provided
        if request.data.get('business_address'):
            vendor.business_address = request.data.get('business_address').strip()
        if request.data.get('bank_name'):
            vendor.bank_name = request.data.get('bank_name').strip()
        if request.data.get('account_number'):
            vendor.account_number = request.data.get('account_number').strip()
        if request.data.get('ifsc_code'):
            vendor.ifsc_code = request.data.get('ifsc_code').strip().upper()

        # Handle uploaded document files
        doc_fields = [
            ("PAN Card", "pan_card"),
            ("GST Certificate", "gst_certificate"),
            ("Business Registration Certificate", "business_reg_certificate"),
            ("Identity Proof", "identity_proof")
        ]
        docs_dir = os.path.join(settings.MEDIA_ROOT, 'vendor_docs', app_id)
        os.makedirs(docs_dir, exist_ok=True)

        for label, field_key in doc_fields:
            uploaded_file = request.FILES.get(field_key)
            if uploaded_file:
                file_name = uploaded_file.name
                rel_path = os.path.join('vendor_docs', app_id, file_name)
                full_path = os.path.join(settings.MEDIA_ROOT, rel_path)
                with open(full_path, 'wb+') as dest:
                    for chunk in uploaded_file.chunks():
                        dest.write(chunk)
                file_url = os.path.join(settings.MEDIA_URL, rel_path).replace('\\', '/').replace('//', '/')
                # Update existing or create
                doc_obj = VendorDocuments.objects.filter(vendor=vendor, document_type=label).first()
                if doc_obj:
                    doc_obj.file_name = file_name
                    doc_obj.file_path = file_url
                    doc_obj.verification_status = "PENDING"
                    doc_obj.save()
                else:
                    VendorDocuments.objects.create(
                        vendor=vendor,
                        document_type=label,
                        file_path=file_url,
                        file_name=file_name,
                        verification_status="PENDING"
                    )

        # Reset application status to PENDING
        app.application_status = "PENDING"
        app.rejection_reason = ""
        app.admin_comments = f"Resubmitted by partner on {timezone.now().strftime('%b %d, %Y %I:%M %p')}. Note: {notes or 'Updated compliance documents'}"
        app.reviewed_at = None
        app.save()

        vendor.application_status = "PENDING"
        vendor.account_status = "INACTIVE"
        vendor.save()

        return Response({
            "success": True,
            "application_id": app_id,
            "application_status": "PENDING",
            "message": "Your application has been successfully resubmitted and is queued for administrative review."
        }, status=status.HTTP_200_OK)


class AdminCustomersAPI(APIView):
    """Admin Customer Management — real MySQL users (role=user/traveller).
    Excludes admin/vendor accounts. Search/filter/sort/paginate.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        guard = _require_admin(request)
        if guard:
            return guard
        from django.db.models import Count, Sum
        from travel_services.models import Booking

        q = (request.query_params.get('q') or request.query_params.get('search') or '').strip()
        country = (request.query_params.get('country') or '').strip()
        status_f = (request.query_params.get('status') or '').strip().lower()
        sort_param = (request.query_params.get('sort') or 'newest').strip().lower()

        qs = User.objects.filter(role__in=['user', 'traveller', 'customer']).prefetch_related('bookings')
        if not qs.exists():
            qs = User.objects.all()
        if q:
            qs = qs.filter(models.Q(first_name__icontains=q) | models.Q(last_name__icontains=q) | models.Q(email__icontains=q) | models.Q(phone_number__icontains=q))
        if country:
            qs = qs.filter(country__icontains=country)
        if status_f in ('active', 'suspended'):
            qs = qs.filter(active=(status_f == 'active'))

        # Booking aggregates in Python is N+1 for counts; use annotated query instead.
        completed_statuses = ['completed', 'confirmed']
        annotated = qs.annotate(
            completed_count=Count('bookings', filter=models.Q(bookings__status__in=completed_statuses)),
            gmv=Sum('bookings__total_amount', filter=models.Q(bookings__payment_status='PAID')),
            last_booking=models.Max('bookings__created_at'),
        )
        if sort_param == 'activity':
            annotated = annotated.order_by('-last_booking')
        elif sort_param == 'gmv':
            annotated = annotated.order_by('-gmv')
        else:
            annotated = annotated.order_by('-created_at')

        total = annotated.count()
        active = annotated.filter(active=True).count()
        suspended = annotated.filter(active=False).count()
        try:
            page = max(1, int(request.query_params.get('page', '1')))
        except ValueError:
            page = 1
        try:
            page_size = min(100, max(1, int(request.query_params.get('page_size', '20'))))
        except ValueError:
            page_size = 20
        start = (page - 1) * page_size
        rows = annotated[start:start+page_size]

        customers = []
        for u in rows:
            completed = u.completed_count or 0
            gmv = float(u.gmv or 0)
            if completed >= 5:
                tier = 'Summit Black'
            elif completed >= 3:
                tier = 'Alpine Gold'
            elif completed >= 1:
                tier = 'Trail Explorer'
            else:
                tier = 'Trail Explorer'
            customers.append({
                'customer_id': u.user_id,
                'name': f"{u.first_name or ''} {u.last_name or ''}".strip() or 'N/A',
                'email': u.email or 'N/A',
                'phone': u.phone_number or 'N/A',
                'country': u.country or 'N/A',
                'completed': completed,
                'gmv': gmv,
                'tier': tier,
                'status': 'Active' if u.active else 'Suspended',
                'created_at': u.created_at.strftime('%b %d, %Y') if u.created_at else 'N/A',
                'last_booking': u.last_booking.strftime('%b %d, %Y') if u.last_booking else 'N/A',
            })

        return Response({
            'counts': {'total': total, 'active': active, 'suspended': suspended},
            'customers': customers,
            'count': total,
            'page': page,
            'page_size': page_size,
        })

    def patch(self, request):
        guard = _require_admin(request)
        if guard:
            return guard
        cid = request.data.get('customer_id')
        status_val = (request.data.get('status') or '').strip().lower()
        if not cid or status_val not in ('active', 'suspended'):
            return Response({'message': 'customer_id and status (Active/Suspended) required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            user = User.objects.get(user_id=int(cid))
        except (User.DoesNotExist, ValueError):
            return Response({'message': 'Customer not found.'}, status=status.HTTP_404_NOT_FOUND)
        user.active = (status_val == 'active')
        user.save(update_fields=['active', 'updated_at'])
        return Response({'message': f'Customer {cid} set to {status_val.title()}.', 'customer_id': cid, 'status': status_val.title()})


def _require_admin(request):
    """Return None if admin, else a 401/403 Response. Accepts JWT (access_token
    or tripway_admin_token) with an admin role, or Django is_staff."""
    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        return Response({"message": "Admin sign-in required."}, status=status.HTTP_401_UNAUTHORIZED)
    role = (getattr(user, "role", "") or "").lower()
    is_admin_role = role in ("admin", "super_admin", "finance_admin", "operations_admin", "support_admin")
    if not is_admin_role and not getattr(user, "is_staff", False):
        return Response({"message": "Admin access required."}, status=status.HTTP_403_FORBIDDEN)
    return None


class AdminVendorApplicationsAPI(APIView):
    """
    Admin Portal Partner Management API.
    Provides categorized vendor applications for the 6 sidebar sections:
    - all: All Partners
    - new: New Registration Requests (last 48 hours or PENDING)
    - pending: Pending Verification (PENDING or UNDER_REVIEW)
    - approved: Approved Partners
    - rejected: Rejected Applications
    - suspended: Suspended Partners
    """
    permission_classes = [AllowAny]

    def get(self, request):
        guard = _require_admin(request)
        if guard:
            return guard
        # Latest first (requirement: pending list newest-first).
        ensure_vendor_tables()
        tab = (request.query_params.get('tab') or 'all').strip().lower()
        search = (request.query_params.get('search') or '').strip().lower()

        apps_qs = VendorApplications.objects.select_related('vendor').order_by('-submitted_at', '-id')

        # Search filter
        if search:
            apps_qs = apps_qs.filter(
                models.Q(application_number__icontains=search) |
                models.Q(vendor__business_name__icontains=search) |
                models.Q(vendor__owner_name__icontains=search) |
                models.Q(vendor__email__icontains=search) |
                models.Q(vendor__city__icontains=search) |
                models.Q(vendor__country__icontains=search)
            )

        # Tab filter
        if tab == 'new':
            apps_qs = apps_qs.filter(application_status='PENDING')
        elif tab == 'pending':
            apps_qs = apps_qs.filter(application_status__in=['PENDING', 'UNDER_REVIEW', 'ACTION_REQUIRED'])
        elif tab == 'approved':
            apps_qs = apps_qs.filter(application_status='APPROVED')
        elif tab == 'rejected':
            apps_qs = apps_qs.filter(application_status='REJECTED')
        elif tab == 'suspended':
            apps_qs = apps_qs.filter(application_status='SUSPENDED')

        # Overall counts for tab counters
        all_apps = VendorApplications.objects.select_related('vendor').all()
        counts = {
            "all": all_apps.count(),
            "new": all_apps.filter(application_status='PENDING').count(),
            "pending": all_apps.filter(application_status__in=['PENDING', 'UNDER_REVIEW', 'ACTION_REQUIRED']).count(),
            "approved": all_apps.filter(application_status='APPROVED').count(),
            "rejected": all_apps.filter(application_status='REJECTED').count(),
            "suspended": all_apps.filter(application_status='SUSPENDED').count()
        }

        results = []
        for app in apps_qs[:100]:
            v = app.vendor
            docs = [
                {
                    "id": d.id,
                    "type": d.document_type,
                    "name": d.file_name or f"{d.document_type}.pdf",
                    "url": d.file_path,
                    "status": d.verification_status
                }
                for d in v.documents.all()
            ]

            results.append({
                "application_id": app.application_number,
                "business_name": v.business_name,
                "owner_name": v.owner_name,
                "email": v.email,
                "phone": v.phone,
                "business_type": v.business_type,
                "location": f"{v.city}, {v.country}" if v.city else v.country,
                "city": v.city,
                "state": v.state,
                "country": v.country,
                "full_address": v.business_address,
                "pin_code": v.pin_code,
                "submitted_date": app.submitted_at.strftime("%b %d, %Y") if app.submitted_at else "",
                "submitted_at_full": app.submitted_at.strftime("%b %d, %Y, %I:%M %p") if app.submitted_at else "",
                "application_status": app.application_status,
                "account_status": v.account_status,
                "vendor_verified": v.vendor_verified,
                "approved_by": app.approved_by,
                "admin_comments": app.admin_comments,
                "rejection_reason": app.rejection_reason,
                "bank": {
                    "bank_name": v.bank_name,
                    "holder_name": v.bank_holder_name,
                    "account_number": v.account_number,
                    "ifsc_code": v.ifsc_code,
                    "upi_id": v.upi_id
                },
                "documents": docs
            })

        return Response({
            "tab": tab,
            "counts": counts,
            "applications": results
        }, status=status.HTTP_200_OK)


class AdminVendorDecisionAPI(APIView):
    """
    Executes Administrative Decisions on Partner Applications:
    - approve: Sets APPROVED, ACTIVE, vendor_verified=True, records approved_by and approval timestamp, unlocks dashboard.
    - reject: Sets REJECTED, INACTIVE, records mandatory rejection reason, allows partner to edit and resubmit.
    - request_info: Sets ACTION_REQUIRED, records required additional information comments.
    - suspend: Sets SUSPENDED, freezes partner operations.
    - activate: Reactivates suspended partner.
    """
    permission_classes = [AllowAny]

    def post(self, request):
        guard = _require_admin(request)
        if guard:
            return guard
        ensure_vendor_tables()
        app_id = (request.data.get('application_id') or '').strip().upper()
        action = (request.data.get('action') or '').strip().lower()
        reason = (request.data.get('reason') or request.data.get('comments') or '').strip()
        # Prefer the authenticated admin identity; fall back to client name.
        _u = getattr(request, "user", None)
        _derived = f"{getattr(_u, 'first_name', '')} {getattr(_u, 'last_name', '')}".strip() if _u else ""
        admin_name = (request.data.get('admin_name') or _derived or 'Tripway Super Admin').strip()

        if not app_id or not action:
            return Response({"message": "Application ID and decision action are required."}, status=status.HTTP_400_BAD_REQUEST)

        app = VendorApplications.objects.filter(application_number=app_id).select_related('vendor').first()
        if not app:
            return Response({"message": f"Application {app_id} not found."}, status=status.HTTP_404_NOT_FOUND)

        vendor = app.vendor
        user = vendor.user

        now = timezone.now()

        if action == 'approve':
            app.application_status = "APPROVED"
            app.reviewed_at = now
            app.approved_by = admin_name
            app.rejection_reason = ""
            app.admin_comments = reason or f"Approved by {admin_name} on {now.strftime('%b %d, %Y')}."
            app.save()

            vendor.application_status = "APPROVED"
            vendor.account_status = "ACTIVE"
            vendor.vendor_verified = True
            vendor.save()

            if user:
                user.active = True
                # Promote the traveller account to the vendor role so the
                # login redirect and Partner Dashboard gating recognise them.
                user.role = 'vendor'
                user.save(update_fields=['active', 'role'])

            # Update legacy ServiceProvider
            ServiceProvider.objects.filter(user=user).update(verification_status=True)

            # Mark documents verified
            vendor.documents.all().update(verification_status="VERIFIED")

            return Response({
                "success": True,
                "application_id": app_id,
                "application_status": "APPROVED",
                "account_status": "ACTIVE",
                "vendor_verified": True,
                "message": f"Partner application {app_id} ({vendor.business_name}) approved successfully! Partner Dashboard access is now enabled."
            }, status=status.HTTP_200_OK)

        elif action == 'reject':
            if not reason:
                return Response({"message": "Rejection reason is mandatory when rejecting a partner application."}, status=status.HTTP_400_BAD_REQUEST)

            app.application_status = "REJECTED"
            app.reviewed_at = now
            app.approved_by = admin_name
            app.rejection_reason = reason
            app.admin_comments = f"Rejected on {now.strftime('%b %d, %Y')}: {reason}"
            app.save()

            vendor.application_status = "REJECTED"
            vendor.account_status = "INACTIVE"
            vendor.vendor_verified = False
            vendor.save()

            if user:
                user.active = False
                user.save(update_fields=['active'])

            return Response({
                "success": True,
                "application_id": app_id,
                "application_status": "REJECTED",
                "account_status": "INACTIVE",
                "vendor_verified": False,
                "message": f"Application {app_id} rejected. Reason recorded: '{reason}'. Partner can edit and re-submit."
            }, status=status.HTTP_200_OK)

        elif action == 'request_info':
            if not reason:
                return Response({"message": "Please specify what additional information or documents are required."}, status=status.HTTP_400_BAD_REQUEST)

            app.application_status = "ACTION_REQUIRED"
            app.reviewed_at = now
            app.approved_by = admin_name
            app.admin_comments = f"Action Required ({now.strftime('%b %d, %Y')}): {reason}"
            app.save()

            vendor.application_status = "ACTION_REQUIRED"
            vendor.account_status = "INACTIVE"
            vendor.save()

            return Response({
                "success": True,
                "application_id": app_id,
                "application_status": "ACTION_REQUIRED",
                "message": f"Request for additional information dispatched to {vendor.business_name}. Partner prompted to upload details."
            }, status=status.HTTP_200_OK)

        elif action == 'suspend':
            app.application_status = "SUSPENDED"
            app.admin_comments = f"Suspended on {now.strftime('%b %d, %Y')}: {reason or 'Administrative compliance hold.'}"
            app.save()

            vendor.application_status = "SUSPENDED"
            vendor.account_status = "SUSPENDED"
            vendor.save()

            if user:
                user.active = False
                user.save(update_fields=['active'])

            return Response({
                "success": True,
                "application_id": app_id,
                "application_status": "SUSPENDED",
                "account_status": "SUSPENDED",
                "message": f"Partner {vendor.business_name} suspended. Portal access and payouts frozen."
            }, status=status.HTTP_200_OK)

        elif action == 'activate':
            app.application_status = "APPROVED"
            app.admin_comments = f"Reactivated on {now.strftime('%b %d, %Y')} by {admin_name}."
            app.save()

            vendor.application_status = "APPROVED"
            vendor.account_status = "ACTIVE"
            vendor.vendor_verified = True
            vendor.save()

            if user:
                user.active = True
                user.role = 'vendor'
                user.save(update_fields=['active', 'role'])

            return Response({
                "success": True,
                "application_id": app_id,
                "application_status": "APPROVED",
                "account_status": "ACTIVE",
                "message": f"Partner {vendor.business_name} reactivated. Portal access restored."
            }, status=status.HTTP_200_OK)

        return Response({"message": f"Unknown decision action '{action}'."}, status=status.HTTP_400_BAD_REQUEST)


class TripwayTokenRefreshSerializer(serializers.Serializer):
    """Refresh an access token against this project's custom User model.

    simplejwt's stock serializer looks the token subject up through
    ``get_user_model()`` (Django's default auth user), but this project uses
    its own ``travel_user.User`` table and no ``AUTH_USER_MODEL``, so that
    lookup raises a FieldError. This serializer validates the token and the
    matching user directly, keeping the standard 401 error shape.
    """

    refresh = serializers.CharField(write_only=True)
    access = serializers.CharField(read_only=True)

    def validate(self, attrs):
        try:
            refresh = RefreshToken(attrs["refresh"])
        except TokenError as exc:
            raise InvalidToken(
                {"detail": "Token is invalid or expired", "code": "token_not_valid"}
            ) from exc

        claims = getattr(settings, "SIMPLE_JWT", {})
        user_id = refresh.payload.get(claims.get("USER_ID_CLAIM", "user_id"))
        if not user_id or not User.objects.filter(pk=user_id).exists():
            raise InvalidToken(
                {"detail": "No active account found for the given token.", "code": "no_active_account"}
            )

        # A refresh token stays revoked after logout: never let it mint a new
        # access token. Other sessions for the same user are unaffected because
        # the lookup is scoped to this exact token hash.
        token_hash = hashlib.sha256(attrs["refresh"].encode()).hexdigest()
        session = UserSession.objects.filter(
            refresh_token_hash=token_hash, user_id=user_id
        ).first()
        if session:
            if session.is_revoked:
                raise InvalidToken(
                    {"detail": "Session has been signed out.", "code": "token_not_valid"}
                )
            session.last_seen = timezone.now()
            session.save(update_fields=["last_seen"])

        data = {"access": str(refresh.access_token), "refresh": str(refresh)}

        if claims.get("ROTATE_REFRESH_TOKENS"):
            refresh.set_jti()
            refresh.set_exp()
            refresh.set_iat()
            data["refresh"] = str(refresh)

        return data


class TripwayTokenRefreshView(TokenRefreshView):
    serializer_class = TripwayTokenRefreshSerializer


def verify_user_otp(user, otp, identifier=""):
    """Validate ``otp`` for ``user``.

    Returns ``(ok, message, status_code)``. On success the caller decides what
    to do next (issue tokens, reset a password, ...). Expired local codes are
    cleared here; a valid code is left untouched so the caller can clear it.
    """
    uses_twilio_verify = user.otp_channel == "twilio_verify"

    if not uses_twilio_verify and not user.otp:
        return (
            False,
            "No OTP found. Please request a new OTP",
            status.HTTP_400_BAD_REQUEST,
        )

    # OTP expiry: 5 minutes (Twilio Verify enforces its own 10-minute window)
    if not uses_twilio_verify and user.otp_created_at:
        expiry_time = user.otp_created_at + timedelta(minutes=5)

        if timezone.now() > expiry_time:
            user.otp = None
            user.otp_created_at = None
            user.save()

            return False, "OTP expired", status.HTTP_400_BAD_REQUEST

    if uses_twilio_verify:
        try:
            approved = check_verification(user.phone_number or identifier, otp)
        except SMSDeliveryError as exc:
            logger.error("Twilio Verify check failed for %s: %s", identifier or user.pk, exc)
            # 20404 means no active verification (expired or never sent).
            if "20404" in str(exc):
                return (
                    False,
                    "OTP expired. Please request a new OTP",
                    status.HTTP_400_BAD_REQUEST,
                )
            return (
                False,
                "Could not verify the OTP right now. Please try again.",
                status.HTTP_502_BAD_GATEWAY,
            )

        if not approved:
            return False, "Invalid OTP", status.HTTP_400_BAD_REQUEST
    elif user.otp != otp:
        return False, "Invalid OTP", status.HTTP_400_BAD_REQUEST

    return True, "OTP verified successfully", status.HTTP_200_OK


class VerifyOTPAPI(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["AuthThrottle"]).AuthThrottle]
    throttle_scope = "auth"

    def post(self, request):

        identifier = (
            request.data.get("identifier")
            or request.data.get("phone")
            or request.data.get("email")
            or ""
        ).strip()
        otp = str(request.data.get("otp") or "").strip()

        if not identifier or not otp:
            return Response(
                {"message": "Email/phone and OTP are required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        user = find_user_by_identifier(identifier)
        if user is None:
            return Response(
                {"message": "User not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        ok, message, status_code = verify_user_otp(user, otp, identifier)
        if not ok:
            return Response({"message": message}, status=status_code)

        user.otp_verified = True
        user.otp = None
        user.otp_created_at = None
        user.otp_channel = ""
        user.save()

        refresh = RefreshToken.for_user(user)

        return Response(
            {
                "message": "OTP verified successfully",
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "user": user_payload(user),
            },
            status=status.HTTP_200_OK
        )


class ResetPasswordAPI(APIView):
    """Reset a forgotten password after proving ownership with an OTP."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["AuthThrottle"]).AuthThrottle]
    throttle_scope = "auth"
    MIN_LENGTH = 8

    def post(self, request):
        identifier = (
            request.data.get("identifier")
            or request.data.get("phone")
            or request.data.get("email")
            or ""
        ).strip()
        otp = str(request.data.get("otp") or "").strip()
        new_password = request.data.get("new_password") or ""
        confirm_password = request.data.get("confirm_password")

        if not identifier:
            return Response(
                {"message": "Enter the email or mobile number linked to your account."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not otp:
            return Response(
                {"message": "Enter the 6-digit code sent to you."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not new_password:
            return Response(
                {"message": "Enter a new password."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if len(new_password) < self.MIN_LENGTH:
            return Response(
                {"message": f"Your new password must be at least {self.MIN_LENGTH} characters."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if confirm_password is not None and new_password != confirm_password:
            return Response(
                {"message": "The new passwords do not match."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = find_user_by_identifier(identifier)
        if user is None:
            return Response(
                {"message": "No account found for this email or phone number."},
                status=status.HTTP_404_NOT_FOUND,
            )

        ok, message, status_code = verify_user_otp(user, otp, identifier)
        if not ok:
            return Response({"message": message}, status=status_code)

        user.set_password(new_password)
        user.otp = None
        user.otp_created_at = None
        user.otp_channel = ""
        user.otp_verified = True
        user.save(update_fields=[
            "password",
            "otp",
            "otp_created_at",
            "otp_channel",
            "otp_verified",
            "updated_at",
        ])

        return Response(
            {"message": "Password reset successfully. You can sign in with your new password."},
            status=status.HTTP_200_OK,
        )


class SendOTPAPI(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["AuthThrottle"]).AuthThrottle]
    throttle_scope = "auth"

    def post(self, request):
        identifier = (
            request.data.get('identifier')
            or request.data.get('phone')
            or request.data.get('email')
            or ''
        ).strip()

        if not identifier:
            return Response(
                {"message": "Email or phone number is required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        user = find_user_by_identifier(identifier)
        if user is None:
            return Response(
                {"message": "No account found for this email or phone number"},
                status=status.HTTP_404_NOT_FOUND
            )

        # Send the code to the phone number on the account.
        destination = user.phone_number or identifier

        if effective_backend() == "twilio_verify":
            user.otp = None
            user.otp_channel = "twilio_verify"
            user.otp_verified = False
            user.save(update_fields=['otp', 'otp_channel', 'otp_verified'])
            try:
                channel = send_verification(destination)
            except SMSDeliveryError as exc:
                logger.error("Could not send OTP SMS to %s: %s", destination, exc)
                text = str(exc)

                if "60203" in text:
                    return Response(
                        {
                            "message": "Too many OTP requests for this number. "
                            "Please wait about 10 minutes and try again."
                        },
                        status=status.HTTP_429_TOO_MANY_REQUESTS,
                    )
                if "60200" in text:
                    return Response(
                        {"message": "That phone number is not valid. Please check it and try again."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if "60605" in text:
                    return Response(
                        {"message": "SMS delivery to this country is blocked in the Twilio "
                                    "Verify geo permissions. Enable India in the Twilio console."},
                        status=status.HTTP_502_BAD_GATEWAY,
                    )
                if "21608" in text:
                    return Response(
                        {"message": "That phone number is not verified on this Twilio trial "
                                    "account, so Twilio will not deliver to it. Add it under "
                                    "Verified Caller IDs in the Twilio console, then try again."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                return Response(
                    {"message": f"Could not send the OTP SMS: {exc}"},
                    status=status.HTTP_502_BAD_GATEWAY
                )
            return Response(
                {
                    "message": f"A one-time code was sent to {destination}.",
                    "phone": destination,
                    "channel": channel,
                },
                status=status.HTTP_200_OK
            )

        otp = str(secrets.randbelow(1000000)).zfill(6)
        user.otp = otp
        user.otp_created_at = timezone.now()
        user.otp_verified = False
        user.otp_channel = "local"
        user.save(update_fields=['otp', 'otp_created_at', 'otp_verified', 'otp_channel'])

        try:
            channel = send_otp_sms(destination, otp)
        except SMSDeliveryError as exc:
            logger.error("Could not send OTP SMS to %s: %s", destination, exc)
            if "21608" in str(exc):
                return Response(
                    {"message": "That phone number is not verified on this Twilio trial "
                                "account, so Twilio will not deliver to it. Add it under "
                                "Verified Caller IDs in the Twilio console, then try again."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return Response(
                {"message": f"Could not send the OTP SMS: {exc}"},
                status=status.HTTP_502_BAD_GATEWAY
            )

        payload = {
            "message": f"A one-time code was sent to {destination}.",
            "phone": destination,
            "channel": channel,
        }
        # Expose the code only for the console (development) backend.
        if channel == "console":
            payload["otp"] = otp

        return Response(payload, status=status.HTTP_200_OK)
class GoogleLoginView(APIView):
    # Sign-in must work for anonymous visitors (and must ignore stale
    # credentials a browser may still be holding).
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["AuthThrottle"]).AuthThrottle]
    throttle_scope = "auth"

    def post(self, request):

        token = request.data.get("token") or request.data.get("credential")

        if not token:
            return Response(
                {"message": "Google token is required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            google_user = id_token.verify_oauth2_token(
                token,
                requests.Request(),
                settings.GOOGLE_CLIENT_ID
            )
        except ValueError:
            return Response(
                {"message": "Invalid or expired Google token. Please try again."},
                status=status.HTTP_401_UNAUTHORIZED
            )
        except Exception:
            logger.exception("Google token verification failed")
            return Response(
                {"message": "Could not reach Google to verify your account. Please try again."},
                status=status.HTTP_502_BAD_GATEWAY
            )

        email = (google_user.get("email") or "").strip().lower()

        if not email:
            return Response(
                {"message": "Google did not return an email address"},
                status=status.HTTP_400_BAD_REQUEST
            )

        if google_user.get("email_verified") is False:
            return Response(
                {"message": "Your Google email is not verified."},
                status=status.HTTP_401_UNAUTHORIZED
            )

        first_name = google_user.get("given_name") or ""
        last_name = google_user.get("family_name") or ""

        # This project's User model is keyed by email, not Django's auth user.
        user = User.objects.filter(email__iexact=email).first()

        if user is None:
            user = User(
                first_name=first_name or email.split("@")[0],
                last_name=last_name,
                email=email,
                phone_number="",  # Google does not expose a phone number
            )
            # No local password: Google is the only way into this account.
            user.set_password(secrets.token_urlsafe(32))
            user.save()
        else:
            # Fill in details Google knows but the local record may be missing.
            changed = False
            if not user.first_name and first_name:
                user.first_name = first_name
                changed = True
            if not user.last_name and last_name:
                user.last_name = last_name
                changed = True
            if changed:
                user.save(update_fields=["first_name", "last_name", "updated_at"])

        refresh = RefreshToken.for_user(user)
        _record_login(request, user, refresh, method="google")

        return Response({
            "message": "Google login successful",
            "user": user_payload(user),
            "access": str(refresh.access_token),
            "refresh": str(refresh),
        })


class ProfileAPI(APIView):
    """Read and update the profile of the signed-in traveller."""

    def get_throttles(self):
        from travel_booking.throttling import ProfileReadThrottle, ProfileWriteThrottle

        if self.request.method == "GET":
            return [ProfileReadThrottle()]
        return [ProfileWriteThrottle()]

    def get(self, request):
        return Response(ProfileSerializer(request.user).data)

    def patch(self, request):
        user = request.user
        remove_photo = request.data.get("remove_photo") in (True, "true", "1") or (
            "profile_photo" in request.data and request.data.get("profile_photo") in (None, "", "null")
        )

        if remove_photo:
            old_photo = getattr(user, "profile_photo", None)
            if old_photo and getattr(old_photo, "name", ""):
                old_name = old_photo.name
                # Only delete physical file if no other user record references it
                if not User.objects.filter(profile_photo=old_name).exclude(pk=user.pk).exists():
                    try:
                        old_photo.delete(save=False)
                    except Exception as exc:
                        logger.warning("Could not delete old profile photo %s: %s", old_name, exc)
            user.profile_photo = None
            user.save(update_fields=["profile_photo", "updated_at"])

            # If request only requested photo removal, return updated profile immediately
            non_photo_keys = [
                k for k in request.data.keys() if k not in ("remove_photo", "profile_photo")
            ]
            if not non_photo_keys:
                return Response({
                    "message": "Profile picture removed successfully.",
                    "profile": ProfileSerializer(user).data,
                }, status=status.HTTP_200_OK)

        # Clean up replaced photo file when uploading a new profile photo
        if "profile_photo" in request.FILES:
            old_photo = getattr(user, "profile_photo", None)
            if old_photo and getattr(old_photo, "name", ""):
                old_name = old_photo.name
                if not User.objects.filter(profile_photo=old_name).exclude(pk=user.pk).exists():
                    try:
                        old_photo.delete(save=False)
                    except Exception:
                        pass

        clean_data = request.data.copy() if hasattr(request.data, "copy") else dict(request.data)
        clean_data.pop("remove_photo", None)
        if remove_photo:
            clean_data.pop("profile_photo", None)

        serializer = ProfileSerializer(
            user, data=clean_data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()

        msg = "Profile picture removed successfully." if remove_photo else "Profile updated successfully."
        return Response({
            "message": msg,
            "profile": serializer.data,
        })

    def delete(self, request):
        """Remove profile picture via DELETE method."""
        user = request.user
        old_photo = getattr(user, "profile_photo", None)
        if old_photo and getattr(old_photo, "name", ""):
            old_name = old_photo.name
            if not User.objects.filter(profile_photo=old_name).exclude(pk=user.pk).exists():
                try:
                    old_photo.delete(save=False)
                except Exception as exc:
                    logger.warning("Could not delete old profile photo %s: %s", old_name, exc)
        user.profile_photo = None
        user.save(update_fields=["profile_photo", "updated_at"])
        return Response({
            "message": "Profile picture removed successfully.",
            "profile": ProfileSerializer(user).data,
        }, status=status.HTTP_200_OK)

    def put(self, request):
        return self.patch(request)


class ChangePasswordAPI(APIView):
    """Change the password of the signed-in traveller."""

    MIN_LENGTH = 8

    def post(self, request):
        current = request.data.get("current_password") or ""
        new = request.data.get("new_password") or ""
        confirm = request.data.get("confirm_password")

        if not current or not new:
            return Response(
                {"message": "Enter your current password and a new password."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not request.user.check_password(current):
            return Response(
                {"message": "Your current password is incorrect."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if len(new) < self.MIN_LENGTH:
            return Response(
                {"message": f"Your new password must be at least {self.MIN_LENGTH} characters."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if confirm is not None and new != confirm:
            return Response(
                {"message": "The new passwords do not match."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if new == current:
            return Response(
                {"message": "Choose a password that is different from your current one."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        request.user.set_password(new)
        request.user.save(update_fields=["password", "updated_at"])

        return Response({"message": "Password updated successfully."})


class SavedTravellerListAPI(APIView):
    """List and add saved travellers for the signed-in user."""

    def get(self, request):
        travellers = SavedTraveller.objects.filter(user=request.user)
        return Response({"travellers": SavedTravellerSerializer(travellers, many=True).data})

    def post(self, request):
        serializer = SavedTravellerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        obj = serializer.save(user=request.user)
        return Response(
            {
                "message": "Traveller saved successfully.",
                "traveller": SavedTravellerSerializer(obj).data,
            },
            status=status.HTTP_201_CREATED,
        )


class SavedTravellerDetailAPI(APIView):
    def _owned(self, request, pk):
        return SavedTraveller.objects.filter(user=request.user, pk=pk).first()

    def get(self, request, pk):
        obj = self._owned(request, pk)
        if not obj:
            return Response({"message": "Traveller not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response({"traveller": SavedTravellerSerializer(obj).data})

    def patch(self, request, pk):
        obj = self._owned(request, pk)
        if not obj:
            return Response({"message": "Traveller not found."}, status=status.HTTP_404_NOT_FOUND)
        serializer = SavedTravellerSerializer(obj, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(
            {
                "message": "Traveller updated successfully.",
                "traveller": serializer.data,
            }
        )

    def delete(self, request, pk):
        obj = self._owned(request, pk)
        if not obj:
            return Response({"message": "Traveller not found."}, status=status.HTTP_404_NOT_FOUND)
        obj.delete()
        return Response({"message": "Traveller deleted successfully."})


class WishlistListAPI(APIView):
    """List and add wishlist items for the signed-in user."""

    def get(self, request):
        items = WishlistItem.objects.filter(user=request.user)
        return Response({"items": WishlistSerializer(items, many=True).data})

    def post(self, request):
        item_name = (request.data.get("item_name") or "").strip()
        if not item_name:
            return Response(
                {"message": "Item name is required."}, status=status.HTTP_400_BAD_REQUEST
            )
        serializer = WishlistSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        obj, created = WishlistItem.objects.get_or_create(
            user=request.user,
            service_type=serializer.validated_data.get("service_type", "stay"),
            item_name=item_name,
            defaults=dict(serializer.validated_data),
        )
        return Response(
            {
                "message": "Saved to wishlist." if created else "Already in your wishlist.",
                "item": WishlistSerializer(obj).data,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class WishlistDetailAPI(APIView):
    def _owned(self, request, pk):
        return WishlistItem.objects.filter(user=request.user, pk=pk).first()

    def get(self, request, pk):
        obj = self._owned(request, pk)
        if not obj:
            return Response({"message": "Wishlist item not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response({"item": WishlistSerializer(obj).data})

    def delete(self, request, pk):
        obj = self._owned(request, pk)
        if not obj:
            return Response({"message": "Wishlist item not found."}, status=status.HTTP_404_NOT_FOUND)
        obj.delete()
        return Response({"message": "Removed from wishlist."})


def _razorpay_gateway():
    """Import the gateway lazily so profile import never depends on keys."""
    from travel_notifications import razorpay_gateway

    return razorpay_gateway


def _token_to_method_fields(token):
    """Map a Razorpay token entity to PaymentMethod fields (never raw data)."""
    card = (token or {}).get("card") or {}
    last4 = str(card.get("last4") or "").strip()
    if not last4:
        return None
    gateway = _razorpay_gateway()
    fields = {
        "brand": gateway.brand_from_network(card.get("network")),
        "last4": last4[:4],
        "card_id": str((token or {}).get("card_id") or "")[:64],
        "provider": "razorpay",
        "token_status": str((token or {}).get("status") or "active")[:20],
    }
    for key in ("expiry_month", "expiry_year"):
        value = card.get(key)
        if value in (None, ""):
            continue
        try:
            fields[key] = int(value)
        except (TypeError, ValueError):
            pass
    return fields


def _upsert_razorpay_token(user, token, *, make_default=None):
    """Create/update a saved card from a genuine Razorpay token entity."""
    token_id = str((token or {}).get("id") or "").strip()
    gateway = _razorpay_gateway()
    if not gateway.is_provider_token(token_id):
        return None
    status = str((token or {}).get("status") or "").strip().lower()
    if status in ("deactivated", "suspended", "expired", "deleted"):
        return None
    fields = _token_to_method_fields(token)
    if not fields:
        return None
    existing = PaymentMethod.objects.filter(provider_token=token_id).first()
    if existing:
        if existing.user_id != user.pk:
            logger.warning(
                "Razorpay token %s already belongs to another Tripway user.", token_id
            )
            return None
        for key, value in fields.items():
            setattr(existing, key, value)
        existing.save(update_fields=list(fields.keys()))
        return existing
    is_first = not PaymentMethod.objects.filter(
        user=user, provider_token__startswith="token_"
    ).exists()
    return PaymentMethod.objects.create(
        user=user,
        provider_token=token_id,
        is_default=is_first if make_default is None else bool(make_default),
        **fields,
    )


def _sync_saved_cards(user):
    """Best-effort sync of genuine Razorpay tokens into the local profile list.

    Standard Checkout saves the card on Razorpay's side. Listing the customer's
    tokens keeps Profile → Payment Methods in step even when the verify
    callback never reached us. The provider call is throttled because it adds
    latency to every profile visit.
    """
    customer_id = (getattr(user, "razorpay_customer_id", "") or "").strip()
    if not customer_id:
        return
    now = timezone.now()
    last = getattr(user, "saved_cards_synced_at", None)
    if last and (now - last) < timedelta(minutes=5):
        return
    gateway = _razorpay_gateway()
    try:
        tokens = gateway.list_customer_tokens(customer_id)
    except Exception:
        logger.info("Saved-card sync skipped for user %s", user.pk)
        return
    user.saved_cards_synced_at = now
    user.save(update_fields=["saved_cards_synced_at"])
    if not tokens:
        return
    for token in tokens:
        try:
            _upsert_razorpay_token(user, token)
        except Exception:
            logger.exception("Could not sync Razorpay token %s", token.get("id"))


class PaymentMethodListAPI(APIView):
    """Saved payment methods — genuine Razorpay tokens only, never raw cards."""

    def get(self, request):
        _sync_saved_cards(request.user)
        # Only genuine Razorpay tokens are shown. Legacy locally-hashed tokens
        # (from the old profile form) cannot be used by Razorpay and must never
        # be presented as saved cards.
        methods = PaymentMethod.objects.filter(
            user=request.user, provider_token__startswith="token_"
        )
        return Response({"methods": PaymentMethodSerializer(methods, many=True).data})

    def post(self, request):
        """Register an existing genuine Razorpay token for this customer.

        Cards cannot be tokenised from the profile form: Razorpay only creates
        a token after an authenticated card payment. The checkout flow stores
        it automatically, so this endpoint only accepts a token that already
        belongs to the signed-in user's Razorpay customer.
        """
        token_id = str(request.data.get("provider_token") or "").strip()
        if not token_id:
            return Response(
                {
                    "message": (
                        "Cards are saved securely during Razorpay checkout. "
                        "Tick the save-card option on the payment screen to add one."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        gateway = _razorpay_gateway()
        if not gateway.is_provider_token(token_id):
            return Response(
                {"message": "That is not a valid Razorpay card token."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        customer_id = (getattr(request.user, "razorpay_customer_id", "") or "").strip()
        if not customer_id:
            return Response(
                {"message": "Saved cards are not set up for this account yet."},
                status=status.HTTP_409_CONFLICT,
            )
        try:
            token = gateway.fetch_token(token_id)
        except Exception:
            token = None
        if not token or str(token.get("customer_id") or "") != customer_id:
            return Response(
                {"message": "That saved card could not be verified with Razorpay."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        obj = _upsert_razorpay_token(request.user, token)
        if not obj:
            return Response(
                {"message": "That saved card is no longer available."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            {
                "message": "Payment method saved securely.",
                "method": PaymentMethodSerializer(obj).data,
            },
            status=status.HTTP_201_CREATED,
        )


class PaymentMethodDetailAPI(APIView):
    def _owned(self, request, pk):
        return PaymentMethod.objects.filter(user=request.user, pk=pk).first()

    def patch(self, request, pk):
        obj = self._owned(request, pk)
        if not obj:
            return Response({"message": "Payment method not found."}, status=status.HTTP_404_NOT_FOUND)
        if request.data.get("is_default"):
            PaymentMethod.objects.filter(user=request.user).update(is_default=False)
            obj.is_default = True
            obj.save(update_fields=["is_default"])
        else:
            serializer = PaymentMethodSerializer(obj, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
        return Response(
            {
                "message": "Payment method updated.",
                "method": PaymentMethodSerializer(obj).data,
            }
        )

    def delete(self, request, pk):
        obj = self._owned(request, pk)
        if not obj:
            return Response({"message": "Payment method not found."}, status=status.HTTP_404_NOT_FOUND)
        gateway = _razorpay_gateway()
        if gateway.is_provider_token(obj.provider_token):
            customer_id = (getattr(request.user, "razorpay_customer_id", "") or "").strip()
            try:
                gateway.delete_token(obj.provider_token, customer_id=customer_id or None)
            except Exception as exc:
                # Keep the local row so Profile and Razorpay do not drift.
                logger.warning(
                    "Could not delete Razorpay token %s for user %s: %s",
                    obj.provider_token, request.user.pk, exc,
                )
                return Response(
                    {
                        "message": (
                            "Razorpay could not remove this saved card. "
                            "Please try again in a moment."
                        )
                    },
                    status=status.HTTP_502_BAD_GATEWAY,
                )
        was_default = obj.is_default
        obj.delete()
        if was_default:
            first = PaymentMethod.objects.filter(
                user=request.user, provider_token__startswith="token_"
            ).first()
            if first:
                first.is_default = True
                first.save(update_fields=["is_default"])
        return Response({"message": "Payment method removed."})


class PaymentHistoryAPI(APIView):
    """Payment / transaction / refund history derived from the user's bookings."""

    def get(self, request):
        bookings = (
            Booking.objects.filter(user=request.user)
            .order_by("-created_at")
            .values(
                "booking_id",
                "booking_reference",
                "item_name",
                "total_amount",
                "payment_status",
                "payment_reference",
                "payment_method",
                "paid_at",
                "status",
                "created_at",
            )
        )
        rows = list(bookings)
        payments = [
            r for r in rows if r["payment_status"] in ("PAID", "PARTIALLY_REFUNDED", "REFUNDED")
        ]
        refunds = [r for r in rows if r["payment_status"] in ("REFUNDED", "PARTIALLY_REFUNDED")]
        return Response(
            {
                "transactions": rows,
                "payments": payments,
                "refunds": refunds,
            }
        )


class NotificationPreferenceAPI(APIView):
    def get(self, request):
        pref, _ = NotificationPreference.objects.get_or_create(user=request.user)
        return Response({"preferences": NotificationPreferenceSerializer(pref).data})

    def patch(self, request):
        pref, _ = NotificationPreference.objects.get_or_create(user=request.user)
        serializer = NotificationPreferenceSerializer(pref, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(
            {
                "message": "Notification preferences updated.",
                "preferences": serializer.data,
            }
        )

    def put(self, request):
        return self.patch(request)


class TwoFactorAPI(APIView):
    """Toggle 2FA. Enabling requires a fresh OTP sent to the user's phone."""

    def post(self, request):
        user = request.user
        action = (request.data.get("action") or "enable").strip().lower()

        if action == "disable":
            user.two_factor_enabled = False
            user.save(update_fields=["two_factor_enabled", "updated_at"])
            return Response({"message": "Two-factor authentication turned off."})

        # action == enable: send OTP first if no code supplied (mirrors SendOTPAPI)
        code = str(request.data.get("code") or "").strip()
        if not code:
            if not user.phone_number:
                return Response(
                    {"message": "Add a mobile number to your profile to enable 2FA."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            destination = user.phone_number
            if effective_backend() == "twilio_verify":
                user.otp = None
                user.otp_channel = "twilio_verify"
                user.otp_verified = False
                user.save(update_fields=["otp", "otp_channel", "otp_verified"])
                try:
                    send_verification(destination)
                except SMSDeliveryError as exc:
                    return Response({"message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
                return Response(
                    {"message": "Verification code sent to your mobile number.", "step": "verify"}
                )
            otp = str(secrets.randbelow(1000000)).zfill(6)
            user.otp = otp
            user.otp_created_at = timezone.now()
            user.otp_verified = False
            user.otp_channel = "local"
            user.save(update_fields=["otp", "otp_created_at", "otp_verified", "otp_channel"])
            try:
                send_otp_sms(destination, otp)
            except SMSDeliveryError as exc:
                return Response({"message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            return Response(
                {"message": "Verification code sent to your mobile number.", "step": "verify"}
            )

        ok, message, status_code = verify_user_otp(user, code)
        if not ok:
            return Response({"message": message}, status=status_code)
        user.two_factor_enabled = True
        user.otp_verified = True
        user.otp = None
        user.otp_created_at = None
        user.otp_channel = ""
        user.save(update_fields=["two_factor_enabled", "otp_verified", "otp", "otp_created_at", "otp_channel", "updated_at"])
        return Response({"message": "Two-factor authentication enabled."})


class SessionsAPI(APIView):
    def get(self, request):
        sessions = UserSession.objects.filter(user=request.user, is_revoked=False)
        return Response({"sessions": UserSessionSerializer(sessions, many=True).data})

    def delete(self, request, pk):
        obj = UserSession.objects.filter(user=request.user, pk=pk, is_revoked=False).first()
        if not obj:
            return Response({"message": "Session not found."}, status=status.HTTP_404_NOT_FOUND)
        obj.is_revoked = True
        obj.save(update_fields=["is_revoked"])
        return Response({"message": "Session signed out."})


class LogoutAllDevicesAPI(APIView):
    def post(self, request):
        UserSession.objects.filter(user=request.user, is_revoked=False).update(is_revoked=True)
        return Response({"message": "All devices signed out. Please sign in again."})


class LoginHistoryAPI(APIView):
    def get(self, request):
        history = LoginHistory.objects.filter(user=request.user)[:100]
        return Response({"history": LoginHistorySerializer(history, many=True).data})


class DownloadDataAPI(APIView):
    """Export the user's personal data as structured JSON."""

    def get(self, request):
        user = request.user
        bookings = Booking.objects.filter(user=user).values()
        travellers = SavedTraveller.objects.filter(user=user).values()
        wishlist = WishlistItem.objects.filter(user=user).values()
        methods = []
        for m in PaymentMethod.objects.filter(
            user=user, provider_token__startswith="token_"
        ):
            methods.append(
                {
                    "brand": m.brand,
                    "last4": m.last4,
                    "expiry_month": m.expiry_month,
                    "expiry_year": m.expiry_year,
                    "holder_name": m.holder_name,
                    "is_default": m.is_default,
                }
            )
        pref = NotificationPreference.objects.filter(user=user).first()
        history = LoginHistory.objects.filter(user=user)[:50].values()

        def _clean(obj):
            if hasattr(obj, "isoformat"):
                try:
                    return obj.isoformat()
                except Exception:
                    return str(obj)
            if isinstance(obj, dict):
                return {k: _clean(v) for k, v in obj.items()}
            if isinstance(obj, (list, tuple)):
                return [_clean(v) for v in obj]
            return obj

        return Response(
            _clean(
                {
                    "exported_at": timezone.now(),
                    "profile": {
                        "first_name": user.first_name,
                        "last_name": user.last_name,
                        "email": user.email,
                        "phone_number": user.phone_number,
                        "date_of_birth": user.date_of_birth,
                        "gender": user.gender,
                        "country": user.country,
                        "state": user.state,
                        "city": user.city,
                        "address": user.address,
                        "pin_code": user.pin_code,
                        "preferred_destinations": user.preferred_destinations,
                        "trip_type": user.trip_type,
                        "accommodation_preferences": user.accommodation_preferences,
                        "transport_preferences": user.transport_preferences,
                        "budget_range": user.budget_range,
                        "food_preferences": user.food_preferences,
                        "preferred_language": user.preferred_language,
                        "favourite_activities": user.favourite_activities,
                        "emergency_contact_name": user.emergency_contact_name,
                        "emergency_relationship": user.emergency_relationship,
                        "emergency_number": user.emergency_number,
                        "emergency_alt_number": user.emergency_alt_number,
                        "emergency_email": user.emergency_email,
                        "two_factor_enabled": user.two_factor_enabled,
                        "created_at": user.created_at,
                    },
                    "bookings": list(bookings),
                    "saved_travellers": list(travellers),
                    "wishlist": list(wishlist),
                    "payment_methods": methods,
                    "notification_preferences": (
                        NotificationPreferenceSerializer(pref).data if pref else {}
                    ),
                    "login_history": list(history),
                }
            )
        )


class DeleteAccountAPI(APIView):
    def post(self, request):
        user = request.user
        password = request.data.get("password") or ""
        if not user.check_password(password):
            return Response(
                {"message": "Enter your current password to delete your account."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        user.active = False
        user.save(update_fields=["active", "updated_at"])
        # Revoke every session so no device stays signed in.
        UserSession.objects.filter(user=user, is_revoked=False).update(is_revoked=True)
        return Response(
            {"message": "Your account has been deactivated. Contact support to reactivate."}
        )



class BookingListCreateAPI(APIView):
    """List the signed-in traveller's bookings or confirm a new one."""

    MAX_GUESTS = 20
    MAX_NIGHTS = 365
    TAX_RATE = Decimal("0.08")
    FEE_RATE = Decimal("0.02")
    DATE_RANGE_SERVICES = ("stay", "car_rental", "bike_rental", "multi_city")
    SERVICE_TYPES = (
        "stay",
        "trek",
        "adventure",
        "flight",
        "car_rental",
        "bike_rental",
        "multi_city",
        "train",
        "bus",
    )
    def get_throttles(self):
        # GET list is read-only (generous); POST create is strict.
        from travel_booking.throttling import BookingCreateThrottle, BookingListThrottle

        if self.request.method == "GET":
            return [BookingListThrottle()]
        return [BookingCreateThrottle()]

    def get(self, request):
        from travel_booking.pagination import StandardPagination

        # select_related avoids N+1 on partner/user; ordering uses the
        # bookings_user_created_idx index (user_id, -created_at).
        bookings = Booking.objects.filter(user=request.user).select_related(
            "partner", "partner__user", "user"
        ).order_by("-created_at")
        # Optional status filter (indexed fields).
        status_filter = (request.query_params.get("status") or "").strip().lower()
        if status_filter:
            bookings = bookings.filter(status=status_filter)
        paginator = StandardPagination()
        page = paginator.paginate_queryset(bookings, request)
        data = BookingSerializer(page, many=True).data
        # Backwards-compatible: frontend expects top-level "bookings" list.
        # DRF pagination adds count/next/previous alongside our payload.
        resp = paginator.get_paginated_response(
            {"bookings": data}
        )
        # Flatten: merge inner bookings into top level for old clients.
        if isinstance(resp.data, dict) and "results" in resp.data and isinstance(resp.data["results"], dict):
            inner = resp.data.pop("results")
            resp.data.update(inner)
        return resp



    def post(self, request):
        serializer = BookingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)

        raw_type = (
            data.get("service_type")
            or data.get("item_type")
            or request.data.get("type")
            or "stay"
        )
        service_type = str(raw_type).strip().lower()
        if service_type not in self.SERVICE_TYPES:
            service_type = "stay"

        item_name = (data.get("item_name") or "").strip()
        location = (data.get("location") or "").strip()[:150]
        destination = (data.get("destination") or location).strip()[:200]
        guests = data.get("guests") or 1
        price = data.get("price_per_night")

        if not item_name:
            return Response(
                {"message": "Choose the travel experience you want to book."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if price is None or price <= 0:
            return Response(
                {"message": "This experience does not have a price yet."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if guests < 1 or guests > self.MAX_GUESTS:
            return Response(
                {"message": f"Guests must be between 1 and {self.MAX_GUESTS}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        today = timezone.localdate()
        check_in = data.get("check_in")
        check_out = data.get("check_out")
        travel_date = data.get("travel_date") or check_in

        if travel_date is None or travel_date < today:
            return Response(
                {"message": "Choose a date from today onwards."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if service_type in self.DATE_RANGE_SERVICES:
            if check_out is None:
                return Response(
                    {"message": "Choose an end date for this booking."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            units = (check_out - travel_date).days
            if units < 1:
                return Response(
                    {"message": "The end date must be after the start date."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if units > self.MAX_NIGHTS:
                return Response(
                    {"message": f"Bookings can be at most {self.MAX_NIGHTS} nights."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:
            check_out = None
            units = guests

        partner = None
        partner_id = request.data.get("partner_id") or data.get("partner_id")
        if partner_id:
            partner = ServiceProvider.objects.filter(pk=partner_id).first()
        if partner is None:
            vendor_name = (request.data.get("vendor") or "").strip()
            if vendor_name:
                partner = ServiceProvider.objects.filter(
                    business_name__iexact=vendor_name
                ).first()

        guest_name = (data.get("guest_name") or "").strip()
        if not guest_name:
            guest_name = f"{request.user.first_name} {request.user.last_name}".strip()

        # Idempotency: if the client sends Idempotency-Key, a retry with the
        # same key for the same user within the TTL returns the original
        # booking instead of creating a duplicate.
        idem_key = (request.headers.get("Idempotency-Key") or request.data.get("idempotency_key") or "").strip()
        if idem_key:
            from django.core.cache import cache as _cache

            cached_booking_id = _cache.get(f"booking:idem:{request.user.user_id}:{idem_key}")
            if cached_booking_id:
                existing = Booking.objects.filter(pk=cached_booking_id, user=request.user).first()
                if existing:
                    return Response(
                        {
                            "message": f"Booking already created. Your Tripway reference is {existing.booking_reference}.",
                            "requires_payment": existing.payment_status != "PAID",
                            "booking": BookingSerializer(existing).data,
                            "deduplicated": True,
                        },
                        status=status.HTTP_200_OK,
                    )

        from travel_services.seats import (
            hold_seats,
            lock_selected_seats,
            normalize_seat_numbers,
            parse_service_id,
        )

        selected_seats = []
        if service_type in ("flight", "bus"):
            selected_seats = normalize_seat_numbers(
                request.data.get("selected_seats") or request.data.get("seats")
            )
            if not selected_seats:
                return Response(
                    {"message": "Select at least one seat before continuing."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if len(selected_seats) != units:
                return Response(
                    {
                        "message": (
                            f"Select exactly {units} seat"
                            f"{'' if units == 1 else 's'} for "
                            f"{units} passenger{'' if units == 1 else 's'}."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        # Atomic inventory guard: decrement available rooms where a matching
        # service row exists, and lock individual transport seats so two
        # concurrent travellers cannot reserve the same seat.
        from django.db import transaction
        from django.db.models import Q

        with transaction.atomic():
            seat_service = None
            seat_rows = []
            seat_charge = Decimal("0.00")

            if service_type in ("flight", "bus"):
                from travel_services.models import BusService, FlightService

                service_id = parse_service_id(
                    request.data.get("service_id")
                    or request.data.get("trip_id")
                    or request.data.get("id")
                )
                if service_type == "flight":
                    services = FlightService.objects.all()
                    if service_id:
                        seat_service = services.filter(pk=service_id).first()
                    else:
                        query = Q(flight_number__icontains=item_name) | Q(
                            airline_name__icontains=item_name
                        )
                        if location:
                            query |= (
                                Q(flight_number__icontains=location)
                                | Q(departure_airport__icontains=location)
                                | Q(arrival_airport__icontains=location)
                            )
                        if partner:
                            services = services.filter(vendor=partner)
                        seat_service = services.filter(query).first()
                    if seat_service is None:
                        return Response(
                            {
                                "message": (
                                    "Choose your flight from search results so we "
                                    "can load live seat availability."
                                )
                            },
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                else:
                    services = BusService.objects.all()
                    if service_id:
                        seat_service = services.filter(pk=service_id).first()
                    else:
                        query = Q(bus_name__icontains=item_name) | Q(
                            bus_number__icontains=item_name
                        )
                        if location:
                            query |= (
                                Q(bus_number__icontains=location)
                                | Q(departure_location__icontains=location)
                                | Q(arrival_location__icontains=location)
                            )
                        if partner:
                            services = services.filter(vendor=partner)
                        seat_service = services.filter(query).first()
                    if seat_service is None:
                        return Response(
                            {
                                "message": (
                                    "Choose your bus from search results so we can "
                                    "load live seat availability."
                                )
                            },
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                seat_rows, seat_error = lock_selected_seats(
                    service_type, seat_service, selected_seats
                )
                if seat_error:
                    return Response(
                        {"message": seat_error},
                        status=(
                            status.HTTP_409_CONFLICT
                            if "no longer available" in seat_error
                            else status.HTTP_400_BAD_REQUEST
                        ),
                    )
                # The operator's stored fare is authoritative; browser-supplied
                # prices are ignored so seat and base charges cannot be tampered.
                price = seat_service.price
                partner = seat_service.vendor
                seat_charge = sum(
                    (seat.surcharge for seat in seat_rows), Decimal("0.00")
                )

            subtotal = (price * units) + seat_charge
            taxes = (subtotal * self.TAX_RATE).quantize(Decimal("0.01"))
            fees = (subtotal * self.FEE_RATE).quantize(Decimal("0.01"))
            total = subtotal + taxes + fees

            if service_type == "stay":
                # HotelService has total_rooms/available_rooms.
                from travel_services.models import HotelService

                hotel = (
                    HotelService.objects.select_for_update()
                    .filter(vendor=partner, room_type__icontains=item_name)
                    .first()
                    if partner
                    else None
                )
                if hotel and hotel.available_rooms < guests:
                    return Response(
                        {"message": "Not enough rooms available for the selected dates."},
                        status=status.HTTP_409_CONFLICT,
                    )
                if hotel:
                    hotel.available_rooms -= guests
                    hotel.save(update_fields=["available_rooms", "updated_at"])

            booking = Booking.objects.create(
                user=request.user,
                item_type=service_type,
                service_type=service_type,
                item_name=item_name,
                location=location,
                destination=destination,
                check_in=travel_date,
                check_out=check_out,
                travel_date=travel_date,
                return_date=check_out,
                guests=guests,
                price_per_night=price,
                subtotal=subtotal,
                taxes=taxes,
                fees=fees,
                total_amount=total,
                guest_name=guest_name,
                guest_email=(data.get("guest_email") or request.user.email or "").strip(),
                guest_phone=(data.get("guest_phone") or request.user.phone_number or "").strip(),
                passenger_details=(data.get("passenger_details") or "").strip(),
                selected_seat_numbers=selected_seats if seat_rows else [],
                seat_charge=seat_charge,
                boarding_point=(request.data.get("boarding_point") or "").strip()[:150],
                dropping_point=(request.data.get("dropping_point") or "").strip()[:150],
                partner=partner,
                partner_name=(partner.business_name if partner else ""),
                partner_email=(
                    (partner.user.email if partner and partner.user else "")
                    or ""
                ),
                payment_status="PENDING",
                status="pending",
            )
            if seat_rows:
                hold_seats(booking, service_type, seat_rows)
            if idem_key:
                from django.core.cache import cache as _cache
                from django.conf import settings as _s

                _cache.set(
                    f"booking:idem:{request.user.user_id}:{idem_key}",
                    booking.pk,
                    timeout=getattr(_s, "BOOKING_IDEMPOTENCY_TTL", 86400),
                )

        # Email is dispatched AFTER commit via Celery (on_commit in helper).
        # Booking success never depends on email delivery.
        pending_email_status = "queued"
        try:
            from travel_notifications.services import booking_email_status, notify_new_booking_async

            notify_new_booking_async(booking)
            booking.refresh_from_db(fields=["pending_email_sent"])
            pending_email_status = booking_email_status(booking, "booking_pending")
        except Exception:
            logger.exception(
                "Booking notification dispatch failed for %s", booking.booking_reference
            )

        message = f"Booking created. Your Tripway reference is {booking.booking_reference}."
        if seat_rows:
            message = (
                f"Booking created and seats held for 15 minutes. Your Tripway "
                f"reference is {booking.booking_reference}."
            )

        return Response(
            {
                "message": message,
                "requires_payment": True,
                "pending_email_status": pending_email_status,
                "booking": BookingSerializer(booking).data,
            },
            status=status.HTTP_201_CREATED,
        )


class VisaRulesAPI(APIView):
    """Public endpoint: indicative visa guidance for a destination country."""

    permission_classes = [AllowAny]
    MAX_LEN = 60

    def get(self, request):
        import re
        country = (request.query_params.get('country') or '').strip()

        if len(country) < 2:
            return Response(
                {"message": "Choose a destination country."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if len(country) > self.MAX_LEN or re.search(r"[\d<>{}\/]", country):
            return Response(
                {"message": "Enter a valid destination country."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(visa_guidance(country))


def visa_view(request):
    return render(request, 'visa.html')


def booking_view(request):
    return render(request, 'booking.html')


def privacy_policy_view(request):
    return render(request, 'privacy_policy.html')


def terms_of_service_view(request):
    return render(request, 'terms_of_service.html')


def trust_security_view(request):
    return render(request, 'trust_security.html')


def vendor_register_view(request):
    return render(request, 'vendor_register.html')


def vendor_status_view(request):
    return render(request, 'vendor_status.html')


@never_cache
def vendor_dashboard_view(request):
    return render(request, 'vendor_dashboard.html')


@never_cache
def admin_dashboard_view(request):
    return render(request, 'admin_dashboard.html')


@never_cache
def admin_login_view(request):
    return redirect('admin_dashboard')


class AdminLoginAPI(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [__import__("travel_booking.throttling", fromlist=["AuthThrottle"]).AuthThrottle]
    throttle_scope = "auth"

    DEMO_ADMINS = {
        'admin@tripway.com': {
            'role': 'super_admin',
            'first_name': 'Marcus',
            'last_name': 'Vance',
            'title': 'Super Admin & Security Director'
        },
        'finance@tripway.com': {
            'role': 'finance_admin',
            'first_name': 'Claire',
            'last_name': 'Sinclair',
            'title': 'Chief Financial Officer'
        },
        'operations@tripway.com': {
            'role': 'operations_admin',
            'first_name': 'Devon',
            'last_name': 'Holloway',
            'title': 'Global Field Ops Lead'
        },
        'support@tripway.com': {
            'role': 'support_admin',
            'first_name': 'Aisha',
            'last_name': 'Patel',
            'title': 'Head of Customer Experience'
        }
    }

    def post(self, request):
        identifier = (request.data.get('identifier') or '').strip().lower()
        password = request.data.get('password') or ''
        role_override = request.data.get('role')

        if not identifier or not password:
            return Response(
                {"message": "Admin identifier and security key are required."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Check demo credentials
        if identifier in self.DEMO_ADMINS and (password == 'admin123' or password == 'password' or password.endswith('123')):
            demo_info = self.DEMO_ADMINS[identifier]
            role = role_override or demo_info['role']
            user = User.objects.filter(email__iexact=identifier).first()
            if not user:
                user = User(
                    email=identifier,
                    first_name=demo_info['first_name'],
                    last_name=demo_info['last_name'],
                    role=role
                )
                user.set_password(password)
                user.save()
            else:
                user.role = role
                user.save(update_fields=['role'])

            refresh = RefreshToken.for_user(user)
            _record_login(request, user, refresh, method="password")
            return Response({
                "message": f"Welcome back, {user.first_name}. Accessing Command Center as {role.replace('_', ' ').title()}.",
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "user": {
                    "id": user.pk,
                    "email": user.email,
                    "first_name": user.first_name,
                    "last_name": user.last_name,
                    "role": user.role,
                    "title": demo_info['title']
                }
            }, status=status.HTTP_200_OK)

        # Real DB lookup
        user = User.objects.filter(email__iexact=identifier).first()
        if not user or not user.check_password(password):
            return Response(
                {"message": "Invalid admin credentials. Access Denied."},
                status=status.HTTP_401_UNAUTHORIZED
            )

        allowed_roles = ['super_admin', 'finance_admin', 'operations_admin', 'support_admin', 'admin']
        if user.role not in allowed_roles:
            return Response(
                {"message": "Access Denied: Your account does not have Administrative privileges."},
                status=status.HTTP_403_FORBIDDEN
            )

        refresh = RefreshToken.for_user(user)
        _record_login(request, user, refresh, method="password")
        return Response({
            "message": f"Administrative verification passed for {user.first_name}.",
            "access": str(refresh.access_token),
            "refresh": str(refresh),
            "user": {
                "id": user.pk,
                "email": user.email,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "role": user.role
            }
        }, status=status.HTTP_200_OK)
