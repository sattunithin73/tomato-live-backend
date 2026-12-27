"""Parse a managed PostgreSQL URL without printing credentials."""
from django.core.exceptions import ImproperlyConfigured
from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict


def database_from_url(url):
    try:
        if not url.startswith(("postgresql://", "postgres://")):
            raise ValueError
        values = conninfo_to_dict(url)
        if not all(values.get(key) for key in ("dbname", "user", "password", "host")):
            raise ValueError
    except (ProgrammingError, ValueError):
        raise ImproperlyConfigured("DATABASE_URL must be a complete PostgreSQL connection URL") from None
    database = {"ENGINE": "django.db.backends.postgresql", "NAME": values.pop("dbname"),
                "USER": values.pop("user"), "PASSWORD": values.pop("password"),
                "HOST": values.pop("host"), "PORT": values.pop("port", "5432"), "CONN_MAX_AGE": 0}
    database["OPTIONS"] = {"connect_timeout": 5, **values}
    return database
