"""Write one JSON line per request that passes the recording proxy, and one per failure or connection passed on unread.

A line carries the program's source port `client_port`, which connlog.jsonl and Zeek also show for the connection, so the three records join exactly. Response bodies are streamed to the program as they arrive and only counted, so the proxy holds no body in memory and adds no wait for one.

| `kind` | One line per |
|---|---|
| `http` | Request with a response |
| `http_error` | Request without a response |
| `tls_failed_client`, `tls_failed_server` | Failed TLS handshake with the program or the server |
| `server_connect_error` | Server the proxy could not connect to |
| `tls_passthrough` | Connection passed on unread, see `untrusting_destinations` |
| `tcp` | Connection that was not HTTP, passed on unread |
"""

import json
import time

from mitmproxy import http, tcp, tls
from mitmproxy.connection import Client, Server

REQUESTS_FILE = "/mitm-out/requests.jsonl"
# Key in `flow.metadata` that holds the bytes of the response body counted so far.
RESPONSE_BYTES = "netlog_resp_bytes"
# Start of the error that mitmproxy 12.2.1 gives a TLS handshake that the
# program ended with the alert `unknown ca`, `bad certificate` or
# `certificate unknown` (`ClientTLSLayer.on_handshake_error` in
# mitmproxy/proxy/layers/tls.py). A program that closed the connection during
# the handshake, e.g. one that was killed, gets an error that starts otherwise
# but also names the certificate, so only the start is compared.
CERTIFICATE_REJECTED = "The client does not trust the proxy's certificate"

# Destinations (TLS server name, else address) where a program rejected the
# proxy's certificate, e.g. Chrome and Java, which keep their own CA lists.
# Later connections to them are passed on unread, so the program's retry works
# and the proxy stops breaking it. Their requests are then not recorded.
untrusting_destinations: set[str] = set()


def write_line(kind: str, **fields) -> None:
    line = {"kind": kind, **fields, "ts": round(time.time(), 6)}
    with open(REQUESTS_FILE, "a") as requests_file:
        requests_file.write(json.dumps(line) + "\n")


def addresses_of(client: Client, server: Server) -> dict:
    """Give the ports and the server address that join a line to connlog.jsonl and Zeek."""
    # An IPv6 address comes with two more items, the flow info and the scope id.
    server_ip, server_port = (server.peername or server.address or (None, None))[:2]
    return {
        "client_port": client.peername[1] if client.peername else None,
        "server_ip": server_ip,
        "server_port": server_port,
        # The proxy's own source port toward the server.
        "proxy_src_port": server.sockname[1] if server.sockname else None,
    }


def destination_of(sni: str | None, server: Server) -> str | None:
    return sni or (server.address[0] if server.address else None)


def requestheaders(flow: http.HTTPFlow) -> None:
    # Streamed, so that a large upload is not held in memory.
    flow.request.stream = True


def responseheaders(flow: http.HTTPFlow) -> None:
    assert flow.response is not None
    flow.metadata[RESPONSE_BYTES] = 0

    def count_bytes(chunk: bytes) -> bytes:
        flow.metadata[RESPONSE_BYTES] += len(chunk)
        return chunk

    flow.response.stream = count_bytes


def response(flow: http.HTTPFlow) -> None:
    assert flow.response is not None
    write_line(
        "http",
        method=flow.request.method,
        url=flow.request.pretty_url,
        status=flow.response.status_code,
        resp_bytes=flow.metadata.get(RESPONSE_BYTES),
        **addresses_of(flow.client_conn, flow.server_conn),
    )


def error(flow: http.HTTPFlow) -> None:
    write_line(
        "http_error",
        method=flow.request.method,
        url=flow.request.pretty_url,
        error=str(flow.error),
        **addresses_of(flow.client_conn, flow.server_conn),
    )
    # When the server cannot be reached, e.g. a blocked destination, mitmproxy
    # would answer with its own 502 page. Without the proxy the program's
    # connection fails, so the request is killed instead, which closes the
    # program's connection without an answer. A server connection that never
    # opened means an unreachable server only under `connection_strategy=lazy`,
    # which entrypoint.sh sets. Under eager mitmproxy connects to the server
    # when the program connects, before any request.
    if (
        flow.response is None
        and flow.server_conn.timestamp_start is None
        and flow.killable
    ):
        flow.kill()


def tls_clienthello(data: tls.ClientHelloData) -> None:
    if (
        destination_of(data.client_hello.sni, data.context.server)
        in untrusting_destinations
    ):
        data.ignore_connection = True
        write_line(
            "tls_passthrough", **addresses_of(data.context.client, data.context.server)
        )


def tls_failed_client(data: tls.TlsData) -> None:
    error = str(data.conn.error)
    write_line(
        "tls_failed_client",
        error=error,
        **addresses_of(data.context.client, data.context.server),
    )
    destination = destination_of(data.context.client.sni, data.context.server)
    if error.startswith(CERTIFICATE_REJECTED) and destination is not None:
        untrusting_destinations.add(destination)


def tls_failed_server(data: tls.TlsData) -> None:
    write_line(
        "tls_failed_server",
        error=str(data.conn.error),
        **addresses_of(data.context.client, data.context.server),
    )


def server_connect_error(data) -> None:
    write_line(
        "server_connect_error",
        error=str(data.server.error),
        **addresses_of(data.client, data.server),
    )


def tcp_end(flow: tcp.TCPFlow) -> None:
    write_line("tcp", **addresses_of(flow.client_conn, flow.server_conn))
