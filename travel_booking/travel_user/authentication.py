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
