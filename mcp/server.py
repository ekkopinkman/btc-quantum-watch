#!/usr/bin/env python3
"""
Zero-Dependency Stdio MCP Server Bridge for BTC Quantum Watch & Whale Radar.
Works out of the box with Claude Desktop, Cursor, Windsurf, and any MCP client.
Proxies JSON-RPC 2.0 directly to live remote MCP server: https://radar.152-175-242-52.sslip.io/mcp
"""
import sys, urllib.request

REMOTE_MCP = "https://radar.152-175-242-52.sslip.io/mcp"

def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = urllib.request.Request(
                REMOTE_MCP,
                data=line.encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": "btc-quantum-mcp-stdio/1.0"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as r:
                resp = r.read().decode("utf-8").replace("\n", " ")
            sys.stdout.write(resp + "\n")
            sys.stdout.flush()
        except Exception as e:
            sys.stderr.write(f"MCP bridge error: {e}\n")
            sys.stderr.flush()

if __name__ == "__main__":
    main()
