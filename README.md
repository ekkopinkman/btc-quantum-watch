# BTC Quantum Watch & Whale Radar

Lightweight, zero-dependency Python real-time monitor for **Satoshi-era P2PK exposed-public-key migrations**, legacy-to-SegWit moves, and **50+ BTC whale transactions**, with built-in **Telegram Channel: [@btc_whale_radar](https://t.me/btc_whale_radar) | Bot: [@btc_quantum_watch_bot](https://t.me/btc_quantum_watch_bot)

- **Live Web Dashboard**: https://radar.152-175-242-52.sslip.io/
- **Telegram Channel: [@btc_whale_radar](https://t.me/btc_whale_radar) | Bot: [@btc_quantum_watch_bot](https://t.me/btc_quantum_watch_bot)
- **JSON API**: `/api/status` | `/api/alerts`

## Why This Exists
Following late-2026 post-quantum security advisories, early Bitcoin holders started migrating coins out of exposed-public-key legacy scripts (`P2PK` / `P2PKH`) into modern SegWit/Taproot addresses (`bc1q` / `bc1p`). Markets often mistake defensive self-custody migrations for exchange dumps.

**BTC Quantum Watch** scans every new Bitcoin block in real time (using `mempool.space` API), classifies input/output script types, and distinguishes:
- `P2PK_ANCIENT_MIGRATION` / `P2PK_ANCIENT_SPLIT`
- `LEGACY_TO_SEGWIT_MIGRATION`
- `WHALE_CONSOLIDATION` / `WHALE_BATCH_DISTRIBUTION` / `WHALE_TRANSFER`

## Features
- **Ultra-lightweight**: Pure Python 3 standard library (~23 MB RAM, SQLite storage, zero pip dependencies).
- **Telegram Channel: [@btc_whale_radar](https://t.me/btc_whale_radar) | Bot: [@btc_quantum_watch_bot](https://t.me/btc_quantum_watch_bot)
- **Non-custodial Crypto Subscriptions**: Automated on-chain Solana RPC verification for USDC (SPL) or SOL payments.

## Quick Start
```bash
cp config.env.example config.env
# Edit config.env with your TG_BOT_TOKEN and SOL_RECEIVE_ADDR
python3 app.py
```

## Pro Real-Time Alerts ($5 / month)
Want instant Telegram alerts for P2PK ancient awakenings + custom 10-wallet BTC watchlists?
1. Open [@btc_quantum_watch_bot](https://t.me/btc_quantum_watch_bot)
2. Send `/pro` for Solana USDC/SOL activation instructions.

