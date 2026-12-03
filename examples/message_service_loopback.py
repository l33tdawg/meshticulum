#!/usr/bin/env python3
"""Exercise the beta.1 MTP1 request/reply API without a carrier or device."""

import json
from meshticulum.transport import MessageClient, MessageServer


clock = [100.0]
server = MessageServer(clock=lambda: clock[0])


def exchange(request, response_limit, deadline):
    clock[0] += 0.1
    return server.handle(
        request,
        lambda message: (
            "application/json",
            json.dumps(
                {
                    "schema": "ehn.basestation.status.v1",
                    "station_id": "EHN-DEMO-01",
                    "state": "operational",
                    "received_request_bytes": len(message.body),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode(),
        ),
        deadline=deadline,
        response_limit=response_limit,
    )


response = MessageClient(exchange, clock=lambda: clock[0]).request(
    json.dumps(
        {
            "schema": "ehn.basestation.query.v1",
            "station_id": "EHN-DEMO-01",
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode(),
    content_type="application/json",
    deadline=clock[0] + 1,
)

print(json.dumps({
    "content_type": response.content_type,
    "body": json.loads(response.body),
    "correlation_id": response.correlation_id.hex(),
}))
