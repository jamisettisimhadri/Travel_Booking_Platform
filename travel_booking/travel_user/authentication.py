"""JWT authentication for the project's own ``User`` model.

SimpleJWT ships an authentication class that resolves ``request.user`` through
``django.contrib.auth.get_user_model()``. This project does not use Django's
auth user (it has its own ``travel_user.User`` table), so we resolve the token
claim directly against that model instead.
"""

from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.settings import api_settings

from .models import User


class TripwayJWTAuthentication(JWTAuthentication):
    """Return a ``travel_user.User`` instance for a valid access token."""

    @staticmethod
    def _cookie_or_query_token(request):
        """Read an optional token supplied outside the Authorization header.

        Returns ``None`` when no token is present. Returning the empty
        ``QueryDict`` here (as a trailing ``or`` chain would) makes DRF try to
        decode it as a JWT, which rejects every anonymous request with
        "Given token not valid for any token type".
        """
        token = (
            request.COOKIES.get("access_token")
            or request.COOKIES.get("tripway_access_token")
        )
        if token:
            return token

        for container in (
            getattr(request, "query_params", None),
            getattr(request, "GET", None),
        ):
            if not container:
                continue
            token = (
                container.get("token")
                or container.get("access_token")
                or container.get("auth")
            )
            if token:
                return token

        return None

    def authenticate(self, request):
        header = self.get_header(request)
        if header is not None:
            raw_token = self.get_raw_token(header)
            if raw_token is None:
                return None

            # An explicit Authorization header is authoritative: a bad token
            # must fail loudly so the client knows to refresh/re-authenticate.
            validated_token = self.get_validated_token(raw_token)
            return self.get_user(validated_token), validated_token

        raw_token = self._cookie_or_query_token(request)
        if not raw_token:
            return None
        if isinstance(raw_token, str):
            raw_token = raw_token.encode("utf-8")

        try:
            validated_token = self.get_validated_token(raw_token)
            return self.get_user(validated_token), validated_token
        except (InvalidToken, AuthenticationFailed):
            # Cookie/query credentials are a convenience (e.g. direct download
            # links). A stale access token kept in a 30-day cookie must not
            # block public endpoints such as sign-in; treat it as anonymous
            # and let IsAuthenticated reject protected views with a clean 401.
            return None

    def get_user(self, validated_token):
        user_id = validated_token.get(api_settings.USER_ID_CLAIM)

        if user_id is None:
            raise InvalidToken("Token contained no recognizable user identification")

        try:
            return User.objects.get(**{api_settings.USER_ID_FIELD: user_id})
        except User.DoesNotExist as exc:
            raise AuthenticationFailed(
                "User not found", code="user_not_found"
            ) from exc

        except (TypeError, ValueError) as exc:
            raise InvalidToken("Token contained no recognizable user identification") from exc
