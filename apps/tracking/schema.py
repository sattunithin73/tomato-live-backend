def add_tracking_endpoint(result, generator, request, public):
    """Native async Django views are not enumerated by DRF's schema generator."""
    result["paths"]["/api/orders/{id}/track"] = {"get": {
        "operationId": "orders_track",
        "tags": ["Tracking"],
        "summary": "Stream live order snapshots and ETA (SSE)",
        "description": "ASGI SSE stream for the customer owner or admin. Send the JWT in Authorization. "
                       "Events: snapshot, assignment, location, status, payment, update, heartbeat. "
                       "ETA is in seconds; reconnect for a fresh snapshot. See README for streaming clients.",
        "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string", "format": "uuid"}}],
        "security": [{"jwtAuth": []}],
        "responses": {
            "200": {"description": "Continuous SSE stream (UTF-8 event/data frames).", "content": {
                "text/event-stream": {"schema": {"type": "string"}}}},
            **{str(code): {"description": description, "content": {"application/json": {
                "schema": {"$ref": "#/components/schemas/ErrorResponse"}}}}
               for code, description in [(401, "Missing or invalid access token"), (403, "Forbidden"),
                                         (404, "Order not found"), (503, "ASGI required")]},
        },
    }}
    return result
