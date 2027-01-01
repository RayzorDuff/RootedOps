#!/usr/bin/env python3
"""Verify the private production admission listener without sending a write request."""

import argparse
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import stat

PRIVATE_NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def request(host, order_id, token=None):
    conn = http.client.HTTPConnection(host, 8103, timeout=5)
    try:
        headers = {"Authorization": "Bearer " + token} if token else {}
        conn.request("GET", f"/operator/admission/{order_id}", headers=headers)
        response = conn.getresponse()
        body = response.read(65537)
        if len(body) > 65536:
            raise ValueError("Response exceeds probe limit")
        return response.status, json.loads(body)
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("listener", type=ipaddress.IPv4Address)
    parser.add_argument("order_id")
    parser.add_argument("--projection", required=True, type=Path)
    args = parser.parse_args()
    if not (args.listener.is_loopback or any(args.listener in network for network in PRIVATE_NETWORKS)):
        parser.error("Use the reviewed loopback or RFC 1918 listener")
    if not re.fullmatch(r"[1-9][0-9]{0,18}", args.order_id) or int(args.order_id) >= 2**63:
        parser.error("Use a numeric order identity")
    try:
        with args.projection.open() as stream:
            mode = os.fstat(stream.fileno()).st_mode
            if not stat.S_ISREG(mode) or mode & 0o077:
                parser.error("Use a private operator projection")
            tokens = [line.rstrip("\n").partition("=")[2] for line in stream
                      if line.startswith("COMMERCE_ORDER_OPERATOR_TOKEN=")]
        if len(tokens) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", tokens[0]):
            parser.error("Invalid operator projection")
        for token in (None, "invalid"):
            if request(str(args.listener), args.order_id, token) != (404, {"error": "not_found"}):
                parser.exit(1, "Unauthenticated request was not rejected as expected\n")
        status, body = request(str(args.listener), args.order_id, tokens[0])
        if status != 200 or not isinstance(body, dict) or not body.get("admission_stage"):
            parser.exit(1, "Authenticated status verification failed\n")
        print(json.dumps({key: body.get(key) for key in (
            "admission_stage", "next_step", "inventory", "erp_documents",
        )}, indent=2))
    except (OSError, http.client.HTTPException, ValueError):
        parser.exit(1, "Operator probe failed to connect or returned an unreadable response\n")


if __name__ == "__main__":
    main()
