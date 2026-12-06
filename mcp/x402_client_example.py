#!/usr/bin/env python3
"""
Example x402 v2 Client for BTC Quantum Watch Solana USDC Pay-Per-Call APIs.
"""
import base64, json, sys, urllib.error, urllib.parse, urllib.request

BASE = "https://radar.152-175-242-52.sslip.io"

def inspect_402(addr):
    url = f"{BASE}/api/x402/quantum-audit?address={urllib.parse.quote(addr)}"
    try:
        urllib.request.urlopen(url, timeout=15)
    except urllib.error.HTTPError as e:
        if e.code == 402:
            hdr = e.headers.get("PAYMENT-REQUIRED", "")
            print("HTTP 402 Payment Required!")
            print(json.dumps(json.loads(base64.b64decode(hdr)), indent=2))
        else:
            raise

def call_with_tx(addr, solana_usdc_tx_sig):
    url = f"{BASE}/api/x402/quantum-audit?address={urllib.parse.quote(addr)}"
    proof = base64.b64encode(json.dumps({"txSignature": solana_usdc_tx_sig}).encode()).decode()
    req = urllib.request.Request(url, headers={"PAYMENT-SIGNATURE": proof})
    with urllib.request.urlopen(req, timeout=20) as r:
        print("HTTP", r.status)
        print(r.read().decode("utf-8"))

if __name__ == "__main__":
    addr = sys.argv[1] if len(sys.argv) > 1 else "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"
    if len(sys.argv) > 2:
        call_with_tx(addr, sys.argv[2])
    else:
        inspect_402(addr)
