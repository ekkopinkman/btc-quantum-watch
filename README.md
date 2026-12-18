# BTC Quantum Watch & 50+ BTC Whale Radar (MCP + x402 Solana USDC)
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-ekkopinkman-btc-quantum-watch-9ed1ba03/badge.svg)](https://www.tensorblock.co/mcp/servers/github-ekkopinkman-btc-quantum-watch-9ed1ba03)


> **Live Web Scanner**: [https://radar.152-175-242-52.sslip.io](https://radar.152-175-242-52.sslip.io)
> **Remote MCP Endpoint**: `https://radar.152-175-242-52.sslip.io/mcp`
> **x402 Discovery Manifest**: `https://radar.152-175-242-52.sslip.io/.well-known/x402`
> **OpenAPI 3.1 Spec**: `https://radar.152-175-242-52.sslip.io/openapi.json`
> **Real-Time Telegram Alerts**: [@btc_whale_radar](https://t.me/btc_whale_radar)

Zero-trust Bitcoin post-quantum public-key exposure scanner (P2PK / reused P2PKH / SegWit / Taproot) and live 50+ BTC mainnet whale alert radar — engineered for both humans and **autonomous AI agents** via **MCP (Model Context Protocol)** and **x402 v2 Solana USDC pay-per-call**.

---

## Connect via MCP (Claude Desktop / Cursor / AI Agents)

### Option A: Streamable HTTP Remote MCP (Zero Install)
- **Endpoint**: `https://radar.152-175-242-52.sslip.io/mcp`
- **Manifest**: `https://radar.152-175-242-52.sslip.io/.well-known/mcp.json`

### Option B: Stdio MCP Bridge (`mcp/server.py`)
```json
{
  "mcpServers": {
    "btc-quantum-watch": {
      "command": "python3",
      "args": ["mcp/server.py"]
    }
  }
}
```
Exposed tools: `btc_quantum_check`, `btc_whale_alerts`, `btc_x402_paid_endpoints`.

---

## Pay-Per-Call x402 v2 APIs (Solana Mainnet USDC)

- **Network**: `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp` (Solana Mainnet)
- **Asset**: `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v` (USDC SPL)
- **PayTo**: `GGE6HMGY8j5accwtfLQdCwc3R5hZns4Z3WeTVaU1qXjH`
- **Discovery**: `GET https://radar.152-175-242-52.sslip.io/.well-known/x402` | `GET https://radar.152-175-242-52.sslip.io/openapi.json` | `GET https://radar.152-175-242-52.sslip.io/llms.txt`

| Endpoint | Method | Price (USDC) | Description |
|---|---:|---:|---|
| `/api/x402/quantum-audit?address=<btc>` | `GET` | **$0.01** (`10000`) | Institutional deep quantum audit + threat model + remediation |
| `/api/x402/whale-feed?limit=50` | `GET` | **$0.02** (`20000`) | Enriched 50+ BTC whale & P2PK ledger + aggregate USD/BTC volume |
| `/api/x402/batch-audit` | `POST` | **$0.05** (`50000`) | Batch quantum risk audit for up to 20 Bitcoin addresses |

---

## Free Public Resources
- Live Scanner & Dashboard: [https://radar.152-175-242-52.sslip.io](https://radar.152-175-242-52.sslip.io)
- Quantum Risk Technical Guide: [https://radar.152-175-242-52.sslip.io/quantum-risk](https://radar.152-175-242-52.sslip.io/quantum-risk)
- Live 50+ BTC Whale Ledger: [https://radar.152-175-242-52.sslip.io/whales](https://radar.152-175-242-52.sslip.io/whales)
- Daily Automated Mainnet Reports: [`reports/latest-daily-report.md`](reports/latest-daily-report.md)
- Zero-Dependency CLI: `python3 cli/btc_quantum_check.py 1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa`

## MCP Directory & Inspector

[![ekkopinkman/btc-quantum-watch MCP server](https://glama.ai/mcp/servers/ekkopinkman/btc-quantum-watch/badges/score.svg)](https://glama.ai/mcp/servers/ekkopinkman/btc-quantum-watch)

Browse tools, inspect metadata, or test this server online via [Glama MCP Servers](https://glama.ai/mcp/servers/ekkopinkman/btc-quantum-watch) or connect directly to our live Remote MCP endpoint at `https://radar.152-175-242-52.sslip.io/mcp`.
