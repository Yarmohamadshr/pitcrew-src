"""Run a PitCrew service on Fly, listening on IPv4 AND IPv6.

    python deploy/serve.py gate.app:app 8080

Why: Fly's proxy and its health checks connect over IPv4, but the private network between our apps
(pitcrew-crew-shr.internal) is IPv6 only. `uvicorn --host ::` sounds like "both", but Python's asyncio
marks an IPv6 socket IPv6-ONLY, so the health check failed (measured on the first deploy). Two sockets,
one server.
"""

import socket
import sys

import uvicorn


def listen(family: int, host: str, port: int) -> socket.socket:
    s = socket.socket(family, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET6:
        s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)   # the IPv4 socket below covers IPv4
    s.bind((host, port))
    return s


if __name__ == "__main__":
    app, port = sys.argv[1], int(sys.argv[2])
    server = uvicorn.Server(uvicorn.Config(app, proxy_headers=False, log_level="info"))
    server.run(sockets=[listen(socket.AF_INET, "0.0.0.0", port), listen(socket.AF_INET6, "::", port)])
