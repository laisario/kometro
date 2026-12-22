from rest_framework_simplejwt.authentication import JWTAuthentication


class LoggingJWTAuthentication(JWTAuthentication):
    """Keep the deployed authentication class without duplicate auth logs."""
