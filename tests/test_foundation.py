from django.urls import reverse


def test_health_is_public_and_reports_liveness(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_docs_are_public_and_use_exact_path(client):
    assert reverse("docs") == "/docs"
    response = client.get("/docs")
    assert response.status_code == 200
    assert b"SwaggerUIBundle" in response.content


def test_openapi_exposes_health(client):
    response = client.get("/schema", HTTP_ACCEPT="application/json")
    assert response.status_code == 200
    assert "get" in response.json()["paths"]["/health"]


def test_no_implicit_trailing_slash_redirect(client):
    assert client.get("/health/").status_code == 404
