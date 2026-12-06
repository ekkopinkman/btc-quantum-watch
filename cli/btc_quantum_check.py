#!/usr/bin/env python3
"""
BTC Quantum Exposure CLI Scanner (Zero-Trust, Public Address Only)
Usage: python3 btc_quantum_check.py <bitcoin_address>
Live Web Dashboard: https://radar.152-175-242-52.sslip.io
Real-Time Telegram Alerts: https://t.me/btc_whale_radar
"""
import json, sys, urllib.parse, urllib.request

def check(addr):
    url = f"https://radar.152-175-242-52.sslip.io/api/check?address={urllib.parse.quote(addr)}"
    req = urllib.request.Request(url, headers={"User-Agent": "btc-quantum-cli/1.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python3 btc_quantum_check.py <btc_address>")
        print("Example: python3 btc_quantum_check.py 1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa")
        sys.exit(1)
    res = check(sys.argv[1].strip())
    print(json.dumps(res, indent=2, ensure_ascii=False))
