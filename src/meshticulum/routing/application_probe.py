"""Bounded TCP, HTTP and message probes over an already routed IP interface."""

import argparse
import hashlib
import http.client
import http.server
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import socketserver
import subprocess
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from meshticulum.transport.errors import require

from .ping import system_ping


PROBE_SCHEMA = "meshticulum.mesh-application-probe.v1"
SERVER_SCHEMA = "meshticulum.mesh-application-server.v1"
HTTP_SCHEMA = "meshticulum.mesh-http-probe.v1"
MESSAGE_SCHEMA = "meshticulum.mesh-message-probe.v1"
MAX_LINE_BYTES = 8192
MAX_HTTP_BODY_BYTES = 4096
DEFAULT_TCP_PORT = 9471
DEFAULT_HTTP_PORT = 9472
DEFAULT_MESSAGE_PORT = 9473


def _sha256(value):
    return hashlib.sha256(value).hexdigest()


def _write_json(path, value):
    encoded = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode("ascii")
    if path is None:
        print(encoded.decode(), end="")
        return None
    output = Path(path).absolute()
    require(not output.exists() and not output.is_symlink(), "probe_output_exists")
    descriptor = os.open(
        output,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    try:
        view = memoryview(encoded)
        while view:
            count = os.write(descriptor, view)
            require(count > 0, "probe_output_write_failed")
            view = view[count:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return _sha256(encoded)


class _ThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class _IPv6ThreadingTCPServer(_ThreadingTCPServer):
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


class _ThreadingHTTPServer(http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class _IPv6ThreadingHTTPServer(_ThreadingHTTPServer):
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


class _EchoHandler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            line = self.rfile.readline(MAX_LINE_BYTES + 1)
            require(
                0 < len(line) <= MAX_LINE_BYTES
                and line.endswith(b"\n")
                and line.startswith(b"ECHO "),
                "invalid_tcp_echo_request",
            )
            nonce = line[5:].rstrip(b"\r\n")
            require(
                16 <= len(nonce) <= 128
                and all(value in b"0123456789abcdef" for value in nonce),
                "invalid_tcp_echo_nonce",
            )
            self.wfile.write(b"OK " + nonce + b"\n")
            self.wfile.flush()
            self.server.record(success=True)
        except Exception:
            self.server.record(success=False)


class _MessageHandler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            line = self.rfile.readline(MAX_LINE_BYTES + 1)
            require(0 < len(line) <= MAX_LINE_BYTES, "invalid_message_request")
            value = json.loads(line)
            require(
                type(value) is dict
                and set(value) == {"schema", "nonce", "body"}
                and value["schema"] == MESSAGE_SCHEMA
                and type(value["nonce"]) is str
                and 16 <= len(value["nonce"]) <= 128
                and type(value["body"]) is str
                and 1 <= len(value["body"]) <= 1024,
                "invalid_message_request",
            )
            reply = {
                "schema": MESSAGE_SCHEMA,
                "nonce": value["nonce"],
                "body_sha256": _sha256(value["body"].encode("utf-8")),
                "unit": self.server.unit,
            }
            self.wfile.write(json.dumps(reply, sort_keys=True).encode("ascii") + b"\n")
            self.wfile.flush()
            self.server.record(success=True)
        except Exception:
            self.server.record(success=False)


class _HTTPHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            request = urlsplit(self.path)
            query = parse_qs(request.query, strict_parsing=True)
            require(
                request.path == "/health"
                and set(query) == {"nonce"}
                and len(query["nonce"]) == 1
                and 16 <= len(query["nonce"][0]) <= 128,
                "invalid_http_probe",
            )
            nonce = query["nonce"][0]
            body = json.dumps({
                "schema": HTTP_SCHEMA,
                "nonce": nonce,
                "body": "meshticulum-http-ok",
                "unit": self.server.unit,
            }, sort_keys=True).encode("ascii")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
            self.server.record(success=True)
        except Exception:
            self.server.record(success=False)
            self.send_error(400)

    def log_message(self, format, *args):
        return


class _Counter:
    def __init__(self, unit):
        self.unit = unit
        self.successes = 0
        self.failures = 0

    def record(self, *, success):
        if success:
            self.successes += 1
        else:
            self.failures += 1


class ApplicationServers:
    """Own IPv4/IPv6 TCP echo, HTTP and message servers for one bounded run."""

    def __init__(self, addresses, *, unit, tcp_port, http_port, message_port):
        require(type(addresses) in (list, tuple) and addresses, "application_bind_required")
        require(type(unit) is str and 1 <= len(unit) <= 128, "invalid_probe_unit")
        for name, port in (
            ("tcp", tcp_port),
            ("http", http_port),
            ("message", message_port),
        ):
            require(type(port) is int and 1 <= port <= 65535, f"invalid_{name}_port")
        require(
            len({tcp_port, http_port, message_port}) == 3,
            "application_ports_must_be_distinct",
        )
        self.unit = unit
        self.servers = []
        self.threads = []
        self.bindings = []
        self.counters = []
        try:
            for value in addresses:
                address = ipaddress.ip_address(value)
                family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
                bind = (str(address), tcp_port, 0, 0) if address.version == 6 else (str(address), tcp_port)
                echo = (_IPv6ThreadingTCPServer if family == socket.AF_INET6 else _ThreadingTCPServer)(
                    bind,
                    _EchoHandler,
                )
                echo_counter = _Counter(unit)
                echo.record = echo_counter.record
                self._track(echo, "tcp_echo", address, tcp_port)
                self.counters.append(echo_counter)

                message_bind = (
                    (str(address), message_port, 0, 0)
                    if address.version == 6
                    else (str(address), message_port)
                )
                messages = (
                    _IPv6ThreadingTCPServer
                    if family == socket.AF_INET6
                    else _ThreadingTCPServer
                )(message_bind, _MessageHandler)
                message_counter = _Counter(unit)
                messages.record = message_counter.record
                self._track(messages, "message", address, message_port)
                self.counters.append(message_counter)

                http_bind = (
                    (str(address), http_port, 0, 0)
                    if address.version == 6
                    else (str(address), http_port)
                )
                httpd = (
                    _IPv6ThreadingHTTPServer
                    if family == socket.AF_INET6
                    else _ThreadingHTTPServer
                )(http_bind, _HTTPHandler)
                http_counter = _Counter(unit)
                httpd.record = http_counter.record
                self._track(httpd, "http", address, http_port)
                self.counters.append(http_counter)
        except BaseException:
            self.close()
            raise

    def _track(self, server, service, address, port):
        server.unit = self.unit
        thread = threading.Thread(
            target=server.serve_forever,
            name=f"meshticulum-{service}-{address}",
            daemon=True,
        )
        self.servers.append(server)
        self.threads.append(thread)
        self.bindings.append({
            "address": str(address),
            "family": address.version,
            "port": port,
            "service": service,
        })
        thread.start()

    def snapshot(self):
        return {
            "schema": SERVER_SCHEMA,
            "unit": self.unit,
            "bindings": self.bindings,
            "requests": {
                "successes": sum(counter.successes for counter in self.counters),
                "failures": sum(counter.failures for counter in self.counters),
            },
        }

    def close(self):
        for server in self.servers:
            try:
                server.shutdown()
            except BaseException:
                pass
            server.server_close()
        for thread in self.threads:
            thread.join(timeout=5)


def _bounded_text(value):
    return value[-4096:]


def _ping_operation(source, destination, *, timeout, ping_runner):
    args = SimpleNamespace(
        destination=destination,
        source=source,
        count=2,
        timeout_seconds=timeout,
    )
    result = system_ping(args, runner=ping_runner)
    return {
        "status": "passed" if result["returncode"] == 0 else "failed",
        "returncode": result["returncode"],
        "stdout": _bounded_text(result["stdout"]),
        "stderr": _bounded_text(result["stderr"]),
    }


def _tcp_echo(source, destination, *, port, timeout):
    nonce = secrets.token_hex(16).encode("ascii")
    with _connect(source, destination, port, timeout) as client:
        client.sendall(b"ECHO " + nonce + b"\n")
        response = _receive_line(client)
    require(response == b"OK " + nonce + b"\n", "tcp_echo_mismatch")
    return {"bytes": len(nonce), "payload_sha256": _sha256(nonce)}


def _http_health(source, destination, *, port, timeout):
    nonce = secrets.token_hex(16)
    connection = http.client.HTTPConnection(destination, port, timeout=timeout)
    connection.sock = _connect(source, destination, port, timeout)
    try:
        connection.request("GET", f"/health?nonce={nonce}")
        response = connection.getresponse()
        body = response.read(MAX_HTTP_BODY_BYTES + 1)
    finally:
        connection.close()
    require(
        response.status == 200
        and len(body) <= MAX_HTTP_BODY_BYTES,
        "http_probe_failed",
    )
    value = json.loads(body)
    require(
        type(value) is dict
        and value.get("schema") == HTTP_SCHEMA
        and value.get("nonce") == nonce
        and value.get("body") == "meshticulum-http-ok",
        "http_probe_mismatch",
    )
    return {"bytes": len(body), "body_sha256": _sha256(body)}


def _message_exchange(source, destination, *, port, timeout):
    nonce = secrets.token_hex(16)
    body = f"mesh-message-{nonce}"
    request = {
        "schema": MESSAGE_SCHEMA,
        "nonce": nonce,
        "body": body,
    }
    with _connect(source, destination, port, timeout) as client:
        client.sendall(json.dumps(request, sort_keys=True).encode("ascii") + b"\n")
        response = _receive_line(client)
    require(0 < len(response) <= MAX_LINE_BYTES, "message_probe_failed")
    value = json.loads(response)
    require(
        type(value) is dict
        and value.get("schema") == MESSAGE_SCHEMA
        and value.get("nonce") == nonce
        and value.get("body_sha256") == _sha256(body.encode("utf-8")),
        "message_probe_mismatch",
    )
    return {
        "request_bytes": len(body),
        "request_sha256": _sha256(body.encode("utf-8")),
    }


def _connect(source, destination, port, timeout):
    source_value = ipaddress.ip_address(source)
    destination_value = ipaddress.ip_address(destination)
    require(source_value.version == destination_value.version, "probe_address_family_mismatch")
    family = socket.AF_INET6 if source_value.version == 6 else socket.AF_INET
    client = socket.socket(family, socket.SOCK_STREAM)
    try:
        client.settimeout(timeout)
        local = (str(source_value), 0, 0, 0) if source_value.version == 6 else (str(source_value), 0)
        remote = (
            (str(destination_value), port, 0, 0)
            if destination_value.version == 6
            else (str(destination_value), port)
        )
        client.bind(local)
        client.connect(remote)
        return client
    except BaseException:
        client.close()
        raise


def _receive_line(client):
    value = bytearray()
    while len(value) <= MAX_LINE_BYTES:
        block = client.recv(1024)
        if not block:
            break
        value.extend(block)
        newline = value.find(b"\n")
        if newline >= 0:
            return bytes(value[: newline + 1])
    require(bool(value), "probe_response_missing")
    require(0 < len(value) <= MAX_LINE_BYTES, "probe_response_too_large")
    raise ValueError("probe_response_not_line_delimited")


def _operation(name, family, source, destination, operation):
    started = time.monotonic_ns()
    try:
        detail = operation()
        status = (
            "failed"
            if type(detail) is dict and detail.get("status") == "failed"
            else "passed"
        )
        error = None
    except Exception as exc:
        detail = {}
        status = "failed"
        error = f"{type(exc).__name__}: {exc}"
    return {
        "operation": name,
        "family": family,
        "source": source,
        "destination": destination,
        "status": status,
        "elapsed_ms": (time.monotonic_ns() - started) // 1_000_000,
        "detail": detail,
        "error": error,
    }


def run_probe(
    *,
    unit,
    peer_unit,
    source_ipv4,
    source_ipv6,
    destination_ipv4,
    destination_ipv6,
    tcp_port=DEFAULT_TCP_PORT,
    http_port=DEFAULT_HTTP_PORT,
    message_port=DEFAULT_MESSAGE_PORT,
    timeout=30,
    ping_runner=subprocess.run,
):
    require(type(unit) is str and 1 <= len(unit) <= 128, "invalid_probe_unit")
    require(type(peer_unit) is str and 1 <= len(peer_unit) <= 128, "invalid_peer_unit")
    require(type(timeout) in (int, float) and 1 <= timeout <= 300, "invalid_probe_timeout")
    pairs = {}
    for family, source, destination, version in (
        ("ipv4", source_ipv4, destination_ipv4, 4),
        ("ipv6", source_ipv6, destination_ipv6, 6),
    ):
        try:
            source_value = ipaddress.ip_address(source)
            destination_value = ipaddress.ip_address(destination)
        except ValueError as error:
            raise ValueError(f"invalid_{family}_probe_address") from error
        require(
            source_value.version == destination_value.version == version
            and not source_value.is_multicast
            and not destination_value.is_multicast
            and not source_value.is_unspecified
            and not destination_value.is_unspecified,
            f"invalid_{family}_probe_address",
        )
        pairs[family] = (str(source_value), str(destination_value))
    tests = []
    for family in ("ipv4", "ipv6"):
        source, destination = pairs[family]
        tests.append(_operation(
            "ping",
            family,
            source,
            destination,
            lambda source=source, destination=destination: _ping_operation(
                source,
                destination,
                timeout=timeout,
                ping_runner=ping_runner,
            ),
        ))
        tests.append(_operation(
            "tcp_echo",
            family,
            source,
            destination,
            lambda source=source, destination=destination: _tcp_echo(
                source,
                destination,
                port=tcp_port,
                timeout=timeout,
            ),
        ))
        tests.append(_operation(
            "http",
            family,
            source,
            destination,
            lambda source=source, destination=destination: _http_health(
                source,
                destination,
                port=http_port,
                timeout=timeout,
            ),
        ))
        tests.append(_operation(
            "messaging",
            family,
            source,
            destination,
            lambda source=source, destination=destination: _message_exchange(
                source,
                destination,
                port=message_port,
                timeout=timeout,
            ),
        ))
    passed = all(test["status"] == "passed" for test in tests)
    return {
        "schema": PROBE_SCHEMA,
        "status": "passed" if passed else "failed",
        "unit": unit,
        "peer_unit": peer_unit,
        "source": {
            "ipv4": pairs["ipv4"][0],
            "ipv6": pairs["ipv6"][0],
        },
        "destination": {
            "ipv4": pairs["ipv4"][1],
            "ipv6": pairs["ipv6"][1],
        },
        "ports": {
            "tcp": tcp_port,
            "http": http_port,
            "messaging": message_port,
        },
        "tests": tests,
        "scope": "application traffic over an already routed IP path; not radio evidence",
        "verified_at_epoch": int(time.time()),
    }


def _serve(args):
    require(
        type(args.duration_seconds) in (int, float)
        and 1 <= args.duration_seconds <= 3600,
        "invalid_server_duration",
    )
    servers = ApplicationServers(
        args.bind,
        unit=args.unit,
        tcp_port=args.tcp_port,
        http_port=args.http_port,
        message_port=args.message_port,
    )
    started = time.monotonic()
    interrupted = False
    try:
        time.sleep(args.duration_seconds)
    except KeyboardInterrupt:
        interrupted = True
    finally:
        value = {
            **servers.snapshot(),
            "status": "complete",
            "interrupted": interrupted,
            "duration_seconds": round(time.monotonic() - started, 6),
            "verified_at_epoch": int(time.time()),
        }
        servers.close()
    _write_json(args.output, value)


def _probe(args):
    value = run_probe(
        unit=args.unit,
        peer_unit=args.peer_unit,
        source_ipv4=args.source_ipv4,
        source_ipv6=args.source_ipv6,
        destination_ipv4=args.destination_ipv4,
        destination_ipv6=args.destination_ipv6,
        tcp_port=args.tcp_port,
        http_port=args.http_port,
        message_port=args.message_port,
        timeout=args.timeout_seconds,
    )
    _write_json(args.output, value)
    if value["status"] != "passed":
        raise SystemExit(1)


def parser():
    value = argparse.ArgumentParser(description=__doc__)
    commands = value.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="run bounded overlay application services")
    serve.add_argument("--unit", required=True)
    serve.add_argument("--bind", action="append", required=True)
    serve.add_argument("--tcp-port", type=int, default=DEFAULT_TCP_PORT)
    serve.add_argument("--http-port", type=int, default=DEFAULT_HTTP_PORT)
    serve.add_argument("--message-port", type=int, default=DEFAULT_MESSAGE_PORT)
    serve.add_argument("--duration-seconds", type=int, default=300)
    serve.add_argument("--output", type=Path)

    probe = commands.add_parser("probe", help="probe TCP, HTTP and message services")
    probe.add_argument("--unit", required=True)
    probe.add_argument("--peer-unit", required=True)
    probe.add_argument("--source-ipv4", required=True)
    probe.add_argument("--source-ipv6", required=True)
    probe.add_argument("--destination-ipv4", required=True)
    probe.add_argument("--destination-ipv6", required=True)
    probe.add_argument("--tcp-port", type=int, default=DEFAULT_TCP_PORT)
    probe.add_argument("--http-port", type=int, default=DEFAULT_HTTP_PORT)
    probe.add_argument("--message-port", type=int, default=DEFAULT_MESSAGE_PORT)
    probe.add_argument("--timeout-seconds", type=float, default=30)
    probe.add_argument("--output", type=Path)
    return value


def main():
    args = parser().parse_args()
    if args.command == "serve":
        _serve(args)
    else:
        _probe(args)


if __name__ == "__main__":
    main()
