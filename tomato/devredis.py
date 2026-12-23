"""In-memory Redis-protocol server for machines without Redis (local development and tests only)."""
import sys

from fakeredis import TcpFakeServer

TcpFakeServer.allow_reuse_address = True
TcpFakeServer(("127.0.0.1", int(sys.argv[1])), server_type="redis").serve_forever()
