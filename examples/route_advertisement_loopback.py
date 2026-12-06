#!/usr/bin/env python3
"""Build A-B-C routes from advertisements, ping, then withdraw B's C route."""

import ipaddress
import json

from meshticulum.routing import (
    AdvertisedRoute,
    LocalTopology,
    RouteAdvertisement,
    RouteAdvertiser,
    RouteLearner,
)


NODE_A = bytes.fromhex("61" * 32)
NODE_B = bytes.fromhex("62" * 32)
NODE_C = bytes.fromhex("63" * 32)
A = ipaddress.ip_network("fd00::a/128")
B = ipaddress.ip_network("fd00::b/128")
C = ipaddress.ip_network("fd00::c/128")


def advert(origin, sequence, routes):
    return RouteAdvertisement(origin, sequence, 30000, tuple(
        AdvertisedRoute(route) for route in routes
    ))


def main():
    topology = LocalTopology({
        "schema": "meshticulum.routing-topology.v1",
        "nodes": [
            {
                "node_id": NODE_A.hex(),
                "addresses": ["fd00::a"],
                "routes": [],
            },
            {
                "node_id": NODE_B.hex(),
                "addresses": ["fd00::b"],
                "routes": [],
            },
            {
                "node_id": NODE_C.hex(),
                "addresses": ["fd00::c"],
                "routes": [],
            },
        ],
        "links": [
            {
                "from_node": NODE_A.hex(),
                "to_node": NODE_B.hex(),
                "from_link_id": "a-b",
                "to_link_id": "b-a",
            },
            {
                "from_node": NODE_B.hex(),
                "to_node": NODE_C.hex(),
                "from_link_id": "b-c",
                "to_link_id": "c-b",
            },
        ],
    })
    now = lambda: 1000
    b_learn = RouteLearner(topology.routers[NODE_B].routes, clock_ms=now)
    a_learn = RouteLearner(topology.routers[NODE_A].routes, clock_ms=now)
    c_learn = RouteLearner(topology.routers[NODE_C].routes, clock_ms=now)

    b_learn.accept(
        advert(NODE_A, 1, [A]),
        link_id="b-a",
        next_hop=NODE_A,
    )
    b_learn.accept(
        advert(NODE_C, 1, [C]),
        link_id="b-c",
        next_hop=NODE_C,
    )
    b_advertise = RouteAdvertiser(
        NODE_B,
        topology.routers[NODE_B].routes,
        b_learn,
    )
    a_learn.accept(
        RouteAdvertisement.decode(b_advertise.advertisement(
            link_id="b-a",
            peer=NODE_A,
            hold_ms=30000,
        ).encode()),
        link_id="a-b",
        next_hop=NODE_B,
    )
    c_learn.accept(
        RouteAdvertisement.decode(b_advertise.advertisement(
            link_id="b-c",
            peer=NODE_C,
            hold_ms=30000,
        ).encode()),
        link_id="c-b",
        next_hop=NODE_B,
    )

    reply = topology.ping("fd00::a", "fd00::c", payload=b"dynamic routes")
    learned_before_withdrawal = a_learn.snapshot()

    b_learn.withdraw(link_id="b-c", next_hop=NODE_C)
    a_learn.accept(
        RouteAdvertisement.decode(b_advertise.advertisement(
            link_id="b-a",
            peer=NODE_A,
            hold_ms=30000,
        ).encode()),
        link_id="a-b",
        next_hop=NODE_B,
    )
    try:
        topology.ping("fd00::a", "fd00::c")
    except Exception:
        withdrawn = True
    else:
        withdrawn = False

    print(json.dumps({
        "schema": "meshticulum.route-advertisement-demo.v1",
        "learned_before_withdrawal": learned_before_withdrawal,
        "ping_reply_bytes": len(reply.payload),
        "withdrawn": withdrawn,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
