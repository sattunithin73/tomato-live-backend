import os
import subprocess
import sys
from uuid import uuid4

import pytest
from django.core.exceptions import ImproperlyConfigured

from apps.dispatch.heartbeat import heartbeat_key, publish_heartbeat
from apps.riders.location_service import get_location_service
from config.settings.database import database_from_url


def test_database_url_decodes_credentials_and_options():
    url = "postgresql://" + "sample_user:pass%40word@db.example.invalid:5432/sample_db?sslmode=require"
    result = database_from_url(url)
    assert result["NAME"] == "sample_db"
    assert result["USER"] == "sample_user"
    assert result["PASSWORD"] == "pass@word"
    assert result["HOST"] == "db.example.invalid"
    assert result["OPTIONS"]["sslmode"] == "require"
    assert result["CONN_MAX_AGE"] == 0


@pytest.mark.parametrize("url", ["sqlite:///db.sqlite3", "postgresql://host", "postgresql://invalid%"])
def test_database_url_rejects_invalid_without_leaking_url(url):
    with pytest.raises(ImproperlyConfigured) as exc:
        database_from_url(url)
    assert url not in str(exc.value)


def test_production_settings_accept_render_environment():
    env = dict(os.environ, DJANGO_SETTINGS_MODULE="config.settings.production", DEBUG="true",
               DJANGO_SECRET_KEY="test-only-" + "a" * 60, JWT_SIGNING_KEY="test-only-" + "b" * 60,
               ALLOWED_HOSTS="example.invalid", RENDER_EXTERNAL_HOSTNAME="render.example.invalid",
               DATABASE_URL="postgresql://" + "sample_user:sample_password@db.example.invalid/sample_db",
               DJANGO_TRUST_PROXY="true")
    result = subprocess.run([sys.executable, "-c", "from django.conf import settings; "
                            "assert not settings.DEBUG; assert 'render.example.invalid' in settings.ALLOWED_HOSTS; "
                            "assert settings.SIMPLE_JWT['SIGNING_KEY'] != settings.SECRET_KEY; "
                            "assert settings.DATABASES['default']['NAME'] == 'sample_db'; "
                            "assert settings.SECURE_PROXY_SSL_HEADER == ('HTTP_X_FORWARDED_PROTO', 'https')"],
                            env=env, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr.decode(errors="replace")


@pytest.mark.django_db
def test_readiness_requires_real_database_redis_and_worker(client, settings):
    settings.REDIS_LOCATION_PREFIX = "tomato:test:readiness:" + uuid4().hex
    redis = get_location_service().client
    try:
        result = client.get("/ready")
        assert result.status_code == 503
        assert result.json() == {"status": "unavailable", "database": True, "redis": True, "worker": False}
        publish_heartbeat()
        assert 0 < redis.ttl(heartbeat_key()) <= 30
        result = client.get("/ready")
        assert result.status_code == 200
        assert result.json() == {"status": "ready", "database": True, "redis": True, "worker": True}
        redis.delete(heartbeat_key())
        assert client.get("/ready").status_code == 503
        assert client.get("/health").json() == {"status": "ok"}
    finally:
        redis.delete(heartbeat_key())
