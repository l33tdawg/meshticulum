"""Manage local routed-mesh addresses and static routes."""

import argparse
import json
from pathlib import Path

from .config import OverlayConfig, load, write


def _next_hop(value):
    try:
        node_id = bytes.fromhex(value)
    except (TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError("next hop must be a 64-digit hex node ID") from error
    if len(node_id) != 32 or node_id == bytes(32):
        raise argparse.ArgumentTypeError("next hop must be a nonzero 64-digit hex node ID")
    return node_id


def _node_id(value):
    return _next_hop(value)


def parser():
    value = argparse.ArgumentParser(description=__doc__)
    commands = value.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init", help="create a node address/route config")
    init.add_argument("--config", type=Path, required=True)
    init.add_argument("--node-id", type=_node_id, required=True)

    address = commands.add_parser("address", help="manage local routed-mesh addresses")
    address_commands = address.add_subparsers(dest="address_command", required=True)
    add_address = address_commands.add_parser("add")
    add_address.add_argument("--config", type=Path, required=True)
    add_address.add_argument("address")
    remove_address = address_commands.add_parser("remove")
    remove_address.add_argument("--config", type=Path, required=True)
    remove_address.add_argument("address")

    route = commands.add_parser("route", help="manage static link routes")
    route_commands = route.add_subparsers(dest="route_command", required=True)
    add_route = route_commands.add_parser("add")
    add_route.add_argument("--config", type=Path, required=True)
    add_route.add_argument("prefix")
    add_route.add_argument("--link", required=True)
    add_route.add_argument("--next-hop", type=_next_hop, required=True)
    add_route.add_argument("--metric", type=int, default=0)
    add_route.add_argument("--mtu", type=int, default=1500)
    remove_route = route_commands.add_parser("remove")
    remove_route.add_argument("--config", type=Path, required=True)
    remove_route.add_argument("prefix")
    remove_route.add_argument("--link")
    remove_route.add_argument("--next-hop", type=_next_hop)
    remove_route.add_argument("--metric", type=int)

    show = commands.add_parser("show", help="print addresses and resolved routes")
    show.add_argument("--config", type=Path, required=True)
    return value


def _replace(path, config):
    write(path, config, replace_existing=True)


def main():
    args = parser().parse_args()
    if args.command == "init":
        config = OverlayConfig(args.node_id)
        write(args.config, config)
    elif args.command == "address" and args.address_command == "add":
        _replace(args.config, load(args.config).add_address(args.address))
    elif args.command == "address" and args.address_command == "remove":
        _replace(args.config, load(args.config).remove_address(args.address))
    elif args.command == "route" and args.route_command == "add":
        _replace(
            args.config,
            load(args.config).add_route(
                args.prefix,
                args.link,
                args.next_hop,
                metric=args.metric,
                mtu=args.mtu,
            ),
        )
    elif args.command == "route" and args.route_command == "remove":
        _replace(
            args.config,
            load(args.config).remove_route(
                args.prefix,
                link_id=args.link,
                next_hop=args.next_hop,
                metric=args.metric,
            ),
        )
    elif args.command == "show":
        config = load(args.config)
        value = config.snapshot()
        value["resolved_routes"] = config.table().snapshot()
        print(json.dumps(value, sort_keys=True, indent=2))
    else:
        raise AssertionError("unhandled routing command")


if __name__ == "__main__":
    main()
