#!/usr/bin/env python3
import json
import os
import sqlite3
import subprocess
import threading
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB_PATH = "/opt/ai_rent/monitor/alerts.db"
ENV_PATH = "/opt/ai_rent/config.env"
BOUNTY_FILE = "/opt/ai_rent/bounty/candidates.json"
PORT = int(os.environ.get("MONITOR_PORT", "8503"))
POLL_INTERVAL = 45
WHALE_THRESHOLD_BTC = 50.0
SOLANA_RPC = "https://api.mainnet-beta.solana.com"
SOL_USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
PRO_PRICE_USDC = 5.0
PRO_PRICE_SOL_MIN = 0.03

STATE = {
    "started_at": datetime.now(timezone.utc).isoformat(),
    "last_poll": None,
    "tip_height": 0,
    "last_scanned_height": 0,
    "btc_usd": 0,
    "fees": {},
    "blocks_scanned": 0,
    "alerts_found": 0,
    "last_error": None,
    "tg_bound": False,
}


def load_env():
    cfg = {}
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def update_env_key(key, value):
    lines = []
    found = False
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip().startswith(f"{key}="):
                    lines.append(f"{key}={value}\n")
                    found = True
                else:
                    lines.append(line)
    if not found:
        lines.append(f"{key}={value}\n")
    with open(ENV_PATH, "w", encoding="utf-8") as f:
        f.writelines(lines)
    os.chmod(ENV_PATH, 0o600)


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            txid TEXT UNIQUE,
            block_height INTEGER,
            btc_amount REAL,
            usd_value REAL,
            in_types TEXT,
            out_types TEXT,
            classification TEXT,
            detected_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS subscribers (
            chat_id TEXT PRIMARY KEY,
            username TEXT,
            tier TEXT DEFAULT 'free',
            pro_until TEXT,
            joined_at TEXT
        )
        """
    )
    # Migrate existing subscribers table if pro_until missing
    cols = [r[1] for r in conn.execute("PRAGMA table_info(subscribers)").fetchall()]
    if "pro_until" not in cols:
        conn.execute("ALTER TABLE subscribers ADD COLUMN pro_until TEXT")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tx_sig TEXT UNIQUE,
            chat_id TEXT,
            asset TEXT,
            amount REAL,
            usd_est REAL,
            verified_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS watchlists (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT,
            btc_address TEXT,
            added_at TEXT,
            UNIQUE(chat_id, btc_address)
        )
        """
    )
    conn.commit()
    conn.close()


def fetch_json(url, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": "btc-quantum-watch/1.2"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def fetch_text(url, timeout=10):
    req = urllib.request.Request(url, headers={"User-Agent": "btc-quantum-watch/1.2"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace").strip()


def tg_api(method, payload=None, timeout=25):
    cfg = load_env()
    token = cfg.get("TG_BOT_TOKEN")
    if not token:
        return None
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def send_telegram(text, chat_id=None):
    cfg = load_env()
    target = str(chat_id or cfg.get("TG_CHAT_ID") or "").strip()
    if not target or not cfg.get("TG_BOT_TOKEN"):
        return False
    try:
        res = tg_api(
            "sendMessage",
            {
                "chat_id": target,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=12,
        )
        return bool(res and res.get("ok"))
    except Exception:
        return False


def verify_solana_payment(tx_sig, expected_addr):
    payload = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getTransaction",
        "params": [tx_sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}],
    }).encode("utf-8")
    req = urllib.request.Request(
        SOLANA_RPC,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "btc-quantum-watch/1.2"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        res = json.loads(resp.read().decode("utf-8", errors="replace"))
    tx = res.get("result")
    if not tx:
        return False, "Transaction not found yet on Solana mainnet. Wait a few seconds and retry."
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        return False, "Transaction failed on-chain."

    # 1. Check SPL USDC balance delta for expected_addr
    pre_tok = {}
    for b in meta.get("preTokenBalances") or []:
        if b.get("owner") == expected_addr and b.get("mint") == SOL_USDC_MINT:
            amt = float((b.get("uiTokenAmount") or {}).get("uiAmount") or 0)
            pre_tok[b.get("accountIndex")] = amt
    for b in meta.get("postTokenBalances") or []:
        if b.get("owner") == expected_addr and b.get("mint") == SOL_USDC_MINT:
            post_amt = float((b.get("uiTokenAmount") or {}).get("uiAmount") or 0)
            diff = post_amt - pre_tok.get(b.get("accountIndex"), 0.0)
            if diff >= PRO_PRICE_USDC - 0.1:
                return True, ("USDC", round(diff, 4), round(diff, 2))

    # 2. Check native SOL balance delta for expected_addr
    keys = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    pre_bal = meta.get("preBalances") or []
    post_bal = meta.get("postBalances") or []
    for idx, k in enumerate(keys):
        pubkey = k.get("pubkey") if isinstance(k, dict) else k
        if pubkey == expected_addr and idx < len(pre_bal) and idx < len(post_bal):
            sol_diff = (post_bal[idx] - pre_bal[idx]) / 1e9
            if sol_diff >= PRO_PRICE_SOL_MIN:
                return True, ("SOL", round(sol_diff, 6), round(PRO_PRICE_USDC, 2))

    return False, f"No qualifying payment (>= {PRO_PRICE_USDC} USDC or >= {PRO_PRICE_SOL_MIN} SOL) to {expected_addr} found in this TX."


def is_pro_user(chat_id):
    cfg = load_env()
    if str(chat_id) == str(cfg.get("TG_CHAT_ID") or ""):
        return True
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT tier, pro_until FROM subscribers WHERE chat_id=?", (str(chat_id),)).fetchone()
    conn.close()
    if not row or row[0] != "pro" or not row[1]:
        return False
    try:
        return datetime.fromisoformat(row[1]) > datetime.now(timezone.utc)
    except Exception:
        return False


def get_revenue_stats():
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT COUNT(*), COALESCE(SUM(usd_est), 0) FROM payments").fetchone()
    conn.close()
    return row[0], round(row[1], 2)


def classify_tx(tx):
    vins = tx.get("vin", [])
    vouts = tx.get("vout", [])
    in_types = sorted({(v.get("prevout") or {}).get("scriptpubkey_type", "unknown") for v in vins})
    out_types = sorted({v.get("scriptpubkey_type", "unknown") for v in vouts})

    legacy_in = any(t in ("p2pk", "p2pkh") for t in in_types)
    modern_out = any(t in ("v0_p2wpkh", "v0_p2wsh", "v1_p2tr") for t in out_types)

    if "p2pk" in in_types:
        tag = "P2PK_ANCIENT_MIGRATION" if len(vouts) <= 3 else "P2PK_ANCIENT_SPLIT"
    elif legacy_in and modern_out and len(vouts) <= 2:
        tag = "LEGACY_TO_SEGWIT_MIGRATION"
    elif len(vouts) >= 10:
        tag = "WHALE_BATCH_DISTRIBUTION"
    elif len(vins) >= 10 and len(vouts) <= 2:
        tag = "WHALE_CONSOLIDATION"
    else:
        tag = "WHALE_TRANSFER"
    return ",".join(in_types), ",".join(out_types), tag


def scan_block(height):
    bhash = fetch_text(f"https://mempool.space/api/block-height/{height}")
    txs = fetch_json(f"https://mempool.space/api/block/{bhash}/txs/0")
    btc_usd = STATE["btc_usd"] or 0
    conn = sqlite3.connect(DB_PATH)
    watches = conn.execute("SELECT chat_id, btc_address FROM watchlists").fetchall()
    watch_map = {}
    for cid, addr in watches:
        watch_map.setdefault(addr, []).append(cid)

    pro_chats = [
        r[0]
        for r in conn.execute("SELECT chat_id, pro_until FROM subscribers WHERE tier='pro'").fetchall()
        if r[1] and r[1] > datetime.now(timezone.utc).isoformat()
    ]
    owner_id = load_env().get("TG_CHAT_ID")
    if owner_id and owner_id not in pro_chats:
        pro_chats.append(owner_id)

    found_now = 0
    for tx in txs:
        if any(v.get("is_coinbase") for v in tx.get("vin", [])):
            continue
        sats = sum(v.get("value", 0) for v in tx.get("vout", []))
        btc = sats / 1e8
        in_types, out_types, tag = classify_tx(tx)
        is_p2pk = "p2pk" in in_types.split(",")

        # Check custom Pro watchlist hits
        if watch_map:
            tx_addrs = set()
            for v in tx.get("vin", []):
                a = (v.get("prevout") or {}).get("scriptpubkey_address")
                if a:
                    tx_addrs.add(a)
            for v in tx.get("vout", []):
                a = v.get("scriptpubkey_address")
                if a:
                    tx_addrs.add(a)
            for matched in tx_addrs.intersection(watch_map.keys()):
                for cid in watch_map[matched]:
                    if is_pro_user(cid):
                        send_telegram(
                            f"👁️ <b>Watchlist Hit</b>\nAddress: <code>{matched}</code>\n"
                            f"Amount: <b>{btc:,.4f} BTC</b> | Block #{height}\n"
                            f"TX: https://mempool.space/tx/{tx['txid']}",
                            chat_id=cid,
                        )

        if btc >= WHALE_THRESHOLD_BTC or (is_p2pk and btc >= 1.0):
            now = datetime.now(timezone.utc).isoformat()
            usd = round(btc * btc_usd, 2)
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO alerts
                (txid, block_height, btc_amount, usd_value, in_types, out_types, classification, detected_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (tx["txid"], height, round(btc, 4), usd, in_types, out_types, tag, now),
            )
            if cur.rowcount > 0:
                found_now += 1
                if is_p2pk or btc >= 200.0:
                    msg = (
                        f"🚨 <b>BTC Quantum Watch Alert</b>\n"
                        f"Type: <code>{tag}</code>\n"
                        f"Amount: <b>{btc:,.2f} BTC</b> (~${usd:,.0f})\n"
                        f"Block: #{height}\n"
                        f"Flow: {in_types} → {out_types}\n"
                        f"TX: https://mempool.space/tx/{tx['txid']}"
                    )
                    for cid in pro_chats:
                        send_telegram(msg, chat_id=cid)
                    pub_chan = load_env().get("TG_PUBLIC_CHANNEL")
                    if pub_chan:
                        chan_msg = (
                            msg
                            + "\n\n⚡ <i>Custom BTC wallet alerts ($5/mo Solana USDC): @btc_quantum_watch_bot</i>"
                        )
                        send_telegram(chan_msg, chat_id=pub_chan)
    conn.execute("DELETE FROM alerts WHERE id NOT IN (SELECT id FROM alerts ORDER BY id DESC LIMIT 500)")
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
    conn.close()
    STATE["alerts_found"] = total
    STATE["blocks_scanned"] += 1
    return found_now


def poll_loop():
    while True:
        try:
            cfg = load_env()
            STATE["tg_bound"] = bool(cfg.get("TG_CHAT_ID"))
            tip = int(fetch_text("https://mempool.space/api/blocks/tip/height"))
            STATE["tip_height"] = tip
            prices = fetch_json("https://mempool.space/api/v1/prices")
            STATE["btc_usd"] = prices.get("USD", STATE["btc_usd"])
            fees = fetch_json("https://mempool.space/api/v1/fees/recommended")
            STATE["fees"] = fees

            if STATE["last_scanned_height"] == 0:
                start_h = max(tip - 2, 1)
            else:
                start_h = STATE["last_scanned_height"] + 1

            for h in range(start_h, min(tip + 1, start_h + 4)):
                scan_block(h)
                STATE["last_scanned_height"] = h
                time.sleep(0.5)

            STATE["last_poll"] = datetime.now(timezone.utc).isoformat()
            STATE["last_error"] = None
        except Exception as e:
            STATE["last_error"] = str(e)
        time.sleep(POLL_INTERVAL)


def get_recent_alerts(limit=30):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_subscriber_count():
    conn = sqlite3.connect(DB_PATH)
    cnt = conn.execute("SELECT COUNT(*) FROM subscribers").fetchone()[0]
    conn.close()
    return cnt


def analyze_btc_quantum_risk(addr: str) -> dict:
    addr = (addr or "").strip()
    if len(addr) < 26 or len(addr) > 90 or not all(c.isalnum() for c in addr):
        return {"ok": False, "error": "Invalid Bitcoin address format / 无效的比特币地址格式"}
    try:
        info = fetch_json(f"https://mempool.space/api/address/{addr}", timeout=10)
    except Exception as e:
        return {"ok": False, "error": f"Lookup failed (verify address exists): {e}"}

    cs = info.get("chain_stats") or {}
    funded_sats = cs.get("funded_txo_sum", 0)
    spent_sats = cs.get("spent_txo_sum", 0)
    bal_btc = round((funded_sats - spent_sats) / 1e8, 8)
    bal_usd = round(bal_btc * (STATE.get("btc_usd") or 0), 2)
    spent_cnt = cs.get("spent_txo_count", 0)
    funded_cnt = cs.get("funded_txo_count", 0)

    if addr.startswith("bc1p"):
        addr_type = "Taproot (P2TR / bc1p)"
        pubkey_exposed = True
        risk = "MODERATE" if bal_btc > 0 else "LOW"
        grade = "B-" if bal_btc > 0 else "A"
        advice_en = "Taproot encodes a tweaked public key directly in the address. Safe today, but consider migrating cold long-term storage to a fresh bc1q address until BIP-360/PQ soft forks activate."
        advice_zh = "Taproot 地址本身包含可推导的公钥信息。当前安全，但在比特币抗量子软分叉（BIP-360 等）激活前，超长期冷囤建议优先使用未花过的 bc1q 地址。"
    elif addr.startswith("bc1q"):
        addr_type = "Native SegWit (P2WPKH / bc1q)"
        pubkey_exposed = spent_cnt > 0
        if pubkey_exposed and bal_btc > 0:
            risk, grade = "HIGH", "C"
            advice_en = "Address reuse detected! You spent from this address and still hold funds here, leaving its public key exposed on-chain. Sweep full balance to a brand-new bc1q address."
            advice_zh = "检测到地址复用！该地址已有转出记录（公钥已在链上暴露）且仍有余额，建议一次性将全部余额归集到一个全新的 bc1q 地址且不再复用。"
        else:
            risk, grade = "SAFE", "A+"
            advice_en = "Public key is hidden behind a quantum-resistant SHA-256/RIPEMD-160 hash. Keep it receive-only and never reuse after spending."
            advice_zh = "公钥被抗量子哈希指纹完整隐藏，防长期暴露安全性最高！继续保持只进不出，未来转出后不要再复用该地址。"
    elif addr.startswith("3"):
        addr_type = "Nested SegWit / Multisig (P2SH / 3...)"
        pubkey_exposed = spent_cnt > 0
        if pubkey_exposed and bal_btc > 0:
            risk, grade = "HIGH", "C"
            advice_en = "Redeem script & public keys were revealed on spend while balance remains. Migrate remaining balance to a fresh bc1q address."
            advice_zh = "该地址已有转出记录导致脚本/公钥暴露，且当前仍有余额。建议迁移至全新 bc1q 地址。"
        else:
            risk, grade = "SAFE", "A"
            advice_en = "Protected by script hash (not yet spent). Avoid reusing once spent."
            advice_zh = "目前仅暴露脚本哈希，未发生转出，长期暴露风险低。切记花过之后不要复用。"
    elif addr.startswith("1"):
        addr_type = "Legacy (P2PKH / 1...)"
        pubkey_exposed = spent_cnt > 0
        if pubkey_exposed and bal_btc > 0:
            risk, grade = "HIGH", "D"
            advice_en = "Legacy address with exposed public key and active balance! Sweep full balance to a fresh Native SegWit (bc1q) address immediately to eliminate long-exposure risk."
            advice_zh = "高风险预警：传统 1 开头旧地址已有转出（公钥已暴露）且仍有余额！建议尽快一次性转移至全新的 bc1q 原生隔离见证地址。"
        else:
            risk, grade = "MODERATE" if bal_btc > 0 else "SAFE", "B+"
            advice_en = "Public key is currently hash-protected (never spent), though migrating long-term cold storage to Native SegWit (bc1q) lowers future fees and prepares for PQ upgrades."
            advice_zh = "目前尚未转出，公钥仍被哈希隐藏；但仍建议长期持仓择机迁移至手续费更低、生态兼容性更好的全新 bc1q 地址。"
    else:
        addr_type = "Other / Non-Standard"
        pubkey_exposed = True
        risk, grade = "MODERATE", "B"
        advice_en = "Verify script type carefully and avoid holding long-term funds on exposed keys."
        advice_zh = "请核实地址脚本类型，避免在暴露公钥的旧格式地址中长期囤币。"

    return {
        "ok": True,
        "address": addr,
        "addr_type": addr_type,
        "balance_btc": bal_btc,
        "balance_usd": bal_usd,
        "funded_txos": funded_cnt,
        "spent_txos": spent_cnt,
        "pubkey_exposed": pubkey_exposed,
        "risk": risk,
        "grade": grade,
        "advice_en": advice_en,
        "advice_zh": advice_zh,
    }


def build_owner_report():
    cfg = load_env()
    try:
        disk = subprocess.check_output("df -h / | tail -n 1", shell=True, text=True).strip()
        load = open("/proc/loadavg").read().split()[:3]
    except Exception:
        disk = "N/A"
        load = ["N/A"]
    bounty_cnt = 0
    top_bounty = "暂无高分候选"
    if os.path.exists(BOUNTY_FILE):
        try:
            bd = json.load(open(BOUNTY_FILE, "r", encoding="utf-8"))
            bounty_cnt = bd.get("count", 0)
            if bd.get("candidates"):
                top = bd["candidates"][0]
                top_bounty = f"${top.get('amount_usd',0)} {top.get('repo')} #{top.get('number')}"
        except Exception:
            pass
    pay_cnt, rev_usd = get_revenue_stats()
    rev_cny = round(rev_usd * 7.2, 1)
    sol_ok = "已配置" if cfg.get("SOL_RECEIVE_ADDR") else "待配置"
    gh_ok = "已配置" if cfg.get("GITHUB_TOKEN") else "待配置"
    return (
        f"📊 <b>AI 房租保卫战 · 实时战报</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"🎯 <b>收入进度</b>：¥{rev_cny} / ¥100（${rev_usd}，{pay_cnt} 笔链上收款）\n"
        f"🧱 <b>方案 B（监控站 :8503）</b>\n"
        f"  • BTC 现价：${STATE['btc_usd']:,} | 高度：#{STATE['tip_height']:,}\n"
        f"  • 已扫区块：{STATE['blocks_scanned']} | 捕获告警：{STATE['alerts_found']}\n"
        f"  • Bot 订阅用户：{get_subscriber_count()} 人\n"
        f"💎 <b>方案 A（开源赏金）</b>\n"
        f"  • 候选池：{bounty_cnt} 条 | Top1：{top_bounty}\n"
        f"⚙️ <b>入口状态</b>：SOL收款({sol_ok}) | GitHub({gh_ok})\n"
        f"🖥️ <b>服务器健康</b>：Load {' '.join(load)}\n"
        f"  • 磁盘：<code>{disk}</code>\n"
        f"🌐 看板：http://152.175.242.52:8503/"
    )


def tg_bot_loop():
    offset = 0
    try:
        tg_api(
            "setMyCommands",
            {
                "commands": [
                    {"command": "status", "description": "Live BTC Quantum Watch status"},
                    {"command": "alerts", "description": "Latest whale & P2PK alerts"},
                    {"command": "pro", "description": "Upgrade to Pro ($5 USDC / SOL)"},
                    {"command": "verify", "description": "Verify Solana TX hash to activate Pro"},
                    {"command": "watch", "description": "Pro: watch a BTC address"},
                    {"command": "report", "description": "Owner rent challenge report"},
                ]
            },
            timeout=10,
        )
    except Exception:
        pass

    while True:
        try:
            cfg = load_env()
            if not cfg.get("TG_BOT_TOKEN"):
                time.sleep(10)
                continue
            res = tg_api(
                "getUpdates",
                {"offset": offset, "timeout": 20, "allowed_updates": ["message", "my_chat_member"]},
                timeout=28,
            )
            if not res or not res.get("ok"):
                time.sleep(5)
                continue
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                # Auto-bind public channel when bot is promoted to admin
                mcm = upd.get("my_chat_member")
                if mcm:
                    c_obj = mcm.get("chat") or {}
                    new_status = (mcm.get("new_chat_member") or {}).get("status", "")
                    if c_obj.get("type") == "channel" and new_status in ("administrator", "creator"):
                        chan_ref = ("@" + c_obj["username"]) if c_obj.get("username") else str(c_obj.get("id"))
                        chan_meta = (chan_ref + " " + (c_obj.get("title") or "")).lower()
                        is_movie_chan = any(k in chan_meta for k in ["movie", "cinema", "film", "影评", "电影"]) or bool(cfg.get("TG_PUBLIC_CHANNEL"))
                        if is_movie_chan and chan_ref != cfg.get("TG_PUBLIC_CHANNEL"):
                            update_env_key("TG_MOVIE_CHANNEL", chan_ref)
                            send_telegram(
                                "🎬 <b>每日影评志频道已上线！</b>\n每天 10:00 &amp; 18:00 自动推送全球热映高分影评与避雷指南。\n🌐 独立站：http://152.175.242.52:8504/",
                                chat_id=chan_ref,
                            )
                            own = str(cfg.get("TG_CHAT_ID") or "").strip()
                            if own:
                                send_telegram(f"✅ <b>独立影评频道绑定成功！</b> <code>{chan_ref}</code>（与币圈频道彻底分离）", chat_id=own)
                        else:
                            update_env_key("TG_PUBLIC_CHANNEL", chan_ref)
                            send_telegram(
                                "🚀 <b>BTC Whale &amp; AI Radar Feed Connected!</b>\n"
                                "• Real-time BTC Whale &amp; P2PK Quantum alerts\n"
                                "• Twice-daily Crypto &amp; AI Digests (08:30 &amp; 20:30 BJT)\n\n"
                                "🌐 Live Radar: http://152.175.242.52:8503/ | 🤖 Pro Bot: @btc_quantum_watch_bot",
                                chat_id=chan_ref,
                            )
                            own = str(cfg.get("TG_CHAT_ID") or "").strip()
                            if own:
                                send_telegram(
                                    f"✅ <b>币圈公开频道绑定成功！</b> <code>{chan_ref}</code>（100% 垂直币圈/AI内容）",
                                    chat_id=own,
                                )
                    continue
                msg = upd.get("message") or {}
                chat = msg.get("chat") or {}
                chat_id = str(chat.get("id") or "")
                text = (msg.get("text") or "").strip()
                username = (msg.get("from") or {}).get("username") or ""
                if not chat_id or not text:
                    continue

                conn = sqlite3.connect(DB_PATH)
                conn.execute(
                    "INSERT OR IGNORE INTO subscribers (chat_id, username, tier, joined_at) VALUES (?, ?, 'free', ?)",
                    (chat_id, username, datetime.now(timezone.utc).isoformat()),
                )
                conn.commit()
                conn.close()

                owner_id = str(cfg.get("TG_CHAT_ID") or "").strip()
                if text.startswith("/start"):
                    if not owner_id:
                        update_env_key("TG_CHAT_ID", chat_id)
                        owner_id = chat_id
                        STATE["tg_bound"] = True
                        send_telegram(
                            f"✅ <b>房东绑定成功！</b>\n"
                            f"你的 Chat ID <code>{chat_id}</code> 已自动写入服务器。\n"
                            f"从现在起，我会每天 <b>09:00 &amp; 21:00（北京时间）</b> 准时汇报进度，并在捕获 200+ BTC 巨鲸或远古 P2PK 异动时秒级推送！\n\n"
                            + build_owner_report(),
                            chat_id=chat_id,
                        )
                    else:
                        send_telegram(
                            "🛡️ <b>Welcome to BTC Quantum Watch &amp; Whale Radar</b>\n"
                            "Real-time tracking of Satoshi-era P2PK migrations &amp; 50+ BTC whale moves.\n\n"
                            "Commands:\n"
                            "• /status — Live network &amp; radar status\n"
                            "• /alerts — Latest 5 whale &amp; P2PK alerts\n"
                            "• /pro — Upgrade to instant Pro alerts ($5/mo via Solana)\n"
                            "• /verify &lt;tx_hash&gt; — Auto-activate Pro after payment\n"
                            "• /watch &lt;btc_addr&gt; — Pro custom BTC address watchlist\n"
                            "Dashboard: http://152.175.242.52:8503/",
                            chat_id=chat_id,
                        )
                elif text.startswith("/status"):
                    fees = STATE.get("fees") or {}
                    send_telegram(
                        f"📡 <b>BTC Quantum Watch Status</b>\n"
                        f"• BTC Price: <b>${STATE['btc_usd']:,}</b>\n"
                        f"• Tip Block: <b>#{STATE['tip_height']:,}</b>\n"
                        f"• Fast Fee: {fees.get('fastestFee','-')} sat/vB\n"
                        f"• Alerts Tracked: {STATE['alerts_found']}\n"
                        f"• Web: http://152.175.242.52:8503/",
                        chat_id=chat_id,
                    )
                elif text.startswith("/alerts"):
                    alerts = get_recent_alerts(5)
                    if not alerts:
                        send_telegram("No alerts recorded yet. Scanning latest blocks...", chat_id=chat_id)
                    else:
                        lines = ["🐋 <b>Latest 5 Whale &amp; Legacy Alerts</b>\n"]
                        for a in alerts:
                            lines.append(
                                f"• <b>{a['btc_amount']:,.2f} BTC</b> (~${a['usd_value']:,.0f}) | <code>{a['classification']}</code>\n"
                                f"  Block #{a['block_height']} | <a href='https://mempool.space/tx/{a['txid']}'>View TX</a>"
                            )
                        send_telegram("\n".join(lines), chat_id=chat_id)
                elif text.startswith("/pro"):
                    sol_addr = cfg.get("SOL_RECEIVE_ADDR") or "Configuring"
                    send_telegram(
                        "⚡ <b>BTC Quantum Watch Pro ($5 / month)</b>\n"
                        "• Instant push for P2PK ancient address awakenings &amp; 200+ BTC whales\n"
                        "• Custom BTC wallet watchlist via <code>/watch &lt;btc_address&gt;</code> (up to 10)\n"
                        "• Priority API access\n\n"
                        f"Send <b>5 USDC (Solana SPL)</b> or <b>0.03+ SOL</b> to:\n"
                        f"<code>{sol_addr}</code>\n\n"
                        "Then send: <code>/verify YOUR_SOLANA_TX_HASH</code>\n"
                        "Your Pro access activates automatically in seconds!",
                        chat_id=chat_id,
                    )
                elif text.startswith("/verify"):
                    parts = text.split(maxsplit=1)
                    sol_addr = cfg.get("SOL_RECEIVE_ADDR")
                    if len(parts) < 2:
                        send_telegram("Usage: <code>/verify YOUR_SOLANA_TX_SIGNATURE</code>", chat_id=chat_id)
                    elif not sol_addr:
                        send_telegram("Payment address not configured yet.", chat_id=chat_id)
                    else:
                        sig = parts[1].strip()
                        conn = sqlite3.connect(DB_PATH)
                        exists = conn.execute("SELECT 1 FROM payments WHERE tx_sig=?", (sig,)).fetchone()
                        conn.close()
                        if exists:
                            send_telegram("This TX signature has already been claimed.", chat_id=chat_id)
                        else:
                            send_telegram("🔍 Verifying transaction on Solana mainnet...", chat_id=chat_id)
                            ok, info = verify_solana_payment(sig, sol_addr)
                            if ok:
                                asset, amt, usd_est = info
                                until = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
                                now = datetime.now(timezone.utc).isoformat()
                                conn = sqlite3.connect(DB_PATH)
                                conn.execute(
                                    "INSERT INTO payments (tx_sig, chat_id, asset, amount, usd_est, verified_at) VALUES (?, ?, ?, ?, ?, ?)",
                                    (sig, chat_id, asset, amt, usd_est, now),
                                )
                                conn.execute(
                                    "UPDATE subscribers SET tier='pro', pro_until=? WHERE chat_id=?",
                                    (until, chat_id),
                                )
                                conn.commit()
                                conn.close()
                                send_telegram(
                                    f"🎉 <b>Pro Activated!</b>\nReceived {amt} {asset}. Valid for 30 days.\n"
                                    "Use <code>/watch &lt;btc_address&gt;</code> to add wallets.",
                                    chat_id=chat_id,
                                )
                                if owner_id:
                                    send_telegram(
                                        f"💰 <b>房租进账啦！</b>\n用户 <code>@{username or chat_id}</code> 支付了 <b>{amt} {asset}</b> (~${usd_est})\n"
                                        f"Solscan: https://solscan.io/tx/{sig}",
                                        chat_id=owner_id,
                                    )
                            else:
                                send_telegram(f"❌ Verification failed: {info}", chat_id=chat_id)
                elif text.startswith("/watch"):
                    if not is_pro_user(chat_id):
                        send_telegram("🔒 Custom watchlists are a Pro feature ($5/mo). Send /pro to upgrade.", chat_id=chat_id)
                    else:
                        parts = text.split(maxsplit=1)
                        if len(parts) < 2:
                            conn = sqlite3.connect(DB_PATH)
                            rows = conn.execute("SELECT btc_address FROM watchlists WHERE chat_id=?", (chat_id,)).fetchall()
                            conn.close()
                            cur_list = "\n".join(f"• <code>{r[0]}</code>" for r in rows) if rows else "Empty."
                            send_telegram(f"👁️ <b>Your Watchlist</b>:\n{cur_list}\n\nAdd: <code>/watch &lt;btc_address&gt;</code>", chat_id=chat_id)
                        else:
                            addr = parts[1].strip()
                            conn = sqlite3.connect(DB_PATH)
                            cnt = conn.execute("SELECT COUNT(*) FROM watchlists WHERE chat_id=?", (chat_id,)).fetchone()[0]
                            if cnt >= 10:
                                conn.close()
                                send_telegram("Watchlist limit reached (10 addresses).", chat_id=chat_id)
                            else:
                                conn.execute(
                                    "INSERT OR IGNORE INTO watchlists (chat_id, btc_address, added_at) VALUES (?, ?, ?)",
                                    (chat_id, addr, datetime.now(timezone.utc).isoformat()),
                                )
                                conn.commit()
                                conn.close()
                                send_telegram(f"✅ Added <code>{addr}</code> to your real-time BTC watchlist!", chat_id=chat_id)
                elif text.startswith("/check"):
                    parts = text.split(maxsplit=1)
                    if len(parts) < 2:
                        send_telegram("Usage: <code>/check 1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa</code>", chat_id=chat_id)
                    else:
                        res_q = analyze_btc_quantum_risk(parts[1].strip())
                        if not res_q.get("ok"):
                            send_telegram(f"❌ {res_q.get('error')}", chat_id=chat_id)
                        else:
                            exp_lbl = "⚠️ EXPOSED (已暴露)" if res_q["pubkey_exposed"] else "✅ HIDDEN (安全隐藏)"
                            send_telegram(
                                f"🛡️ <b>BTC Quantum Safety Audit</b>\n"
                                f"Address: <code>{res_q['address']}</code>\n"
                                f"Grade: <b>{res_q['grade']}</b> ({res_q['risk']})\n"
                                f"Type: {res_q['addr_type']}\n"
                                f"Public Key: {exp_lbl}\n"
                                f"Balance: <b>{res_q['balance_btc']} BTC</b> (~${res_q['balance_usd']:,.2f})\n"
                                f"TXs: {res_q['funded_txos']} in / {res_q['spent_txos']} out\n\n"
                                f"💡 {res_q['advice_zh']}\n<i>{res_q['advice_en']}</i>",
                                chat_id=chat_id,
                            )
                elif text.startswith("/report"):
                    if chat_id == owner_id:
                        send_telegram(build_owner_report(), chat_id=chat_id)
                    else:
                        send_telegram("Owner-only command. Try /status, /alerts, or /pro.", chat_id=chat_id)
        except Exception:
            time.sleep(5)


def render_rss():
    alerts = get_recent_alerts(20)
    items = []
    for a in alerts:
        items.append(
            f"<item><title>{a['btc_amount']:,.2f} BTC ({a['classification']}) - Block #{a['block_height']}</title>"
            f"<link>https://mempool.space/tx/{a['txid']}</link>"
            f"<guid>{a['txid']}</guid>"
            f"<description>Amount: {a['btc_amount']:,.2f} BTC (~${a['usd_value']:,.0f}) | Script Flow: {a['in_types']} -&gt; {a['out_types']}</description></item>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<?xml-stylesheet type="text/xsl" href="/rss.xsl"?>'
        '<rss version="2.0"><channel>'
        "<title>BTC Quantum Watch &amp; Whale Radar</title>"
        "<link>http://152.175.242.52:8503/</link>"
        "<description>Real-time Satoshi-era P2PK migrations &amp; 50+ BTC whale flows.</description>"
        + "".join(items)
        + "</channel></rss>"
    )


def render_rss_xsl():
    return """<?xml version="1.0" encoding="UTF-8"?>
<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">
<xsl:output method="html" encoding="UTF-8"/>
<xsl:template match="/rss">
<html lang="en"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>RSS Feed · BTC Quantum Watch</title>
<style>
  body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#070b14;color:#e2e8f0;margin:0;padding:24px;}
  .wrap{max-width:860px;margin:0 auto;}
  .box{background:#111827;border:1px solid #1e293b;border-radius:14px;padding:20px;margin-bottom:20px;}
  .item{background:#111827;border:1px solid #1e293b;border-radius:12px;padding:14px;margin-bottom:10px;}
  a{color:#38bdf8;text-decoration:none;}
  code{background:#1e293b;padding:4px 8px;border-radius:6px;font-size:13px;}
</style></head><body><div class="wrap">
  <p><a href="/">← Back to BTC Radar / 返回雷达首页</a></p>
  <div class="box">
    <h1 style="margin:0 0 8px">📡 <xsl:value-of select="channel/title"/> — RSS Feed</h1>
    <p style="color:#94a3b8;margin:6px 0">Paste this URL into Follow, Feedly, Inoreader, or any RSS reader:</p>
    <p><code>http://152.175.242.52:8503/rss.xml</code></p>
  </div>
  <xsl:for-each select="channel/item">
    <div class="item">
      <h3 style="margin:0 0 4px"><a href="{link}" target="_blank"><xsl:value-of select="title"/></a></h3>
      <p style="color:#cbd5e1;font-size:13px;margin:0"><xsl:value-of select="description"/></p>
    </div>
  </xsl:for-each>
</div></body></html>
</xsl:template></xsl:stylesheet>"""


RADAR_I18N = {
    "en": {
        "title": "BTC Quantum Watch & Whale Radar",
        "sub": "Auto-refreshing every 30s • Satoshi-era P2PK & 50+ BTC whale tracker",
        "join": "📢 Join Free Channel",
        "bot": "🤖 Open Bot",
        "c_price": "BTC Price",
        "c_block": "Block Height",
        "c_fee": "Fast Fee",
        "c_alerts": "Tracked Alerts",
        "f_all": "All Signals",
        "f_mig": "🛡️ P2PK / Legacy Migrations",
        "f_mega": "🐋 100+ BTC Mega Whales",
        "f_cons": "📦 Consolidations",
        "th_block": "Block",
        "th_sig": "Signal",
        "th_amt": "Amount",
        "th_flow": "Script Flow",
        "th_tx": "TX",
        "pro_h": "⚡ Pro Real-Time Telegram & Custom Watchlist ($5 / month)",
        "pro_p": "Instant alerts for P2PK ancient awakenings + custom 10-wallet BTC watchlist. Auto-activated via Solana mainnet verification.",
        "step1": "1. Open Bot:",
        "free_feed": "Free Feed:",
        "step2": "2. Send <b>5 USDC (Solana)</b> or <b>0.03+ SOL</b> to:",
        "step3": "3. Send <code>/verify &lt;tx_hash&gt;</code> in Telegram to unlock Pro in seconds.",
        "copy": "Copy",
        "copied": "Copied!",
        "switch_lbl": "🌐 中文",
        "other": "zh",
        "scan_h": "🔬 Zero-Trust BTC Quantum Exposure Scanner",
        "scan_warn": "Public address ONLY — never connect wallets or enter seed phrases.",
        "scan_ph": "Paste any Bitcoin address (1..., 3..., bc1q..., bc1p...)",
        "scan_btn": "Audit Safety",
        "scan_demo": "Try Demo:",
        "bar_lbl": "Live Signal Breakdown",
    },
    "zh": {
        "title": "BTC 抗量子观察 & 巨鲸异动雷达",
        "sub": "每 30 秒自动刷新 • 实时监测中本聪时代 P2PK 迁移与 50+ BTC 巨鲸转账",
        "join": "📢 加入免费频道",
        "bot": "🤖 打开机器人",
        "c_price": "BTC 现价",
        "c_block": "最新区块",
        "c_fee": "推荐费率",
        "c_alerts": "捕获告警",
        "f_all": "全部信号",
        "f_mig": "🛡️ 远古 P2PK / 旧地址迁移",
        "f_mega": "🐋 100+ BTC 超级巨鲸",
        "f_cons": "📦 大额归集",
        "th_block": "区块",
        "th_sig": "信号类型",
        "th_amt": "金额",
        "th_flow": "脚本流向",
        "th_tx": "交易哈希",
        "pro_h": "⚡ Pro 秒级 Telegram 推送 & 自定义监控（$5 / 月）",
        "pro_p": "秒级推送 P2PK 远古地址苏醒 + 自定义监控最多 10 个 BTC 地址，Solana 主网自动核验开通。",
        "step1": "1. 打开机器人：",
        "free_feed": "免费公开频道：",
        "step2": "2. 向以下 Solana 地址转入 <b>5 USDC (SPL)</b> 或 <b>≥0.03 SOL</b>：",
        "step3": "3. 在 Telegram 发送 <code>/verify 交易哈希</code> 秒级自动开通 Pro。",
        "copy": "复制",
        "copied": "已复制!",
        "switch_lbl": "🌐 EN",
        "other": "en",
        "scan_h": "🔬 零信任 BTC 地址抗量子安全体检器",
        "scan_warn": "仅输入公开收款地址 —— 绝对不要连接钱包或泄露任何助记词/私钥。",
        "scan_ph": "输入任意比特币地址 (1..., 3..., bc1q..., bc1p...) 检测公钥是否暴露",
        "scan_btn": "立即检测",
        "scan_demo": "一键体验：",
        "bar_lbl": "近期链上信号分布",
    },
}


def render_html(lang="en"):
    t = RADAR_I18N.get(lang, RADAR_I18N["en"])
    cfg = load_env()
    alerts = get_recent_alerts(35)
    sol_addr = cfg.get("SOL_RECEIVE_ADDR") or "Pending configuration"
    tg_bot = cfg.get("TG_BOT_USERNAME") or "@btc_quantum_watch_bot"
    tg_chan = cfg.get("TG_PUBLIC_CHANNEL") or "@btc_whale_radar"
    chan_slug = tg_chan.lstrip("@")
    rows_html = ""
    for a in alerts:
        cls = a["classification"]
        badge_color = "#ef4444" if "P2PK" in cls else ("#f59e0b" if "LEGACY" in cls else "#3b82f6")
        rows_html += (
            f"<tr data-cls='{cls}' data-btc='{a['btc_amount']}'>"
            f"<td>#{a['block_height']}</td>"
            f"<td><span class='pill' style='background:{badge_color}'>{cls}</span></td>"
            f"<td><b>{a['btc_amount']:,.2f} BTC</b><br><small style='color:#94a3b8'>${a['usd_value']:,.0f}</small></td>"
            f"<td><small>{a['in_types']} &rarr; {a['out_types']}</small></td>"
            f"<td><a href='https://mempool.space/tx/{a['txid']}' target='_blank' rel='noopener' style='color:#38bdf8'>{a['txid'][:12]}...</a></td>"
            f"</tr>"
        )
    if not rows_html:
        rows_html = "<tr><td colspan='5' style='text-align:center;color:#94a3b8'>Scanning latest blocks for whale &amp; P2PK legacy moves...</td></tr>"

    fees = STATE.get("fees") or {}
    html_lang = "zh-CN" if lang == "zh" else "en"
    return f"""<!doctype html>
<html lang="{html_lang}">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{t['title']}</title>
<meta name="description" content="Live Bitcoin block-by-block radar tracking Satoshi-era P2PK exposed-key migrations, legacy-to-SegWit moves, and 50+ BTC whales.">
<meta property="og:title" content="{t['title']}">
<meta property="og:description" content="Real-time P2PK ancient migration &amp; 50+ BTC whale tracker with free Telegram channel and Pro custom watchlists.">
<meta property="og:type" content="website">
<meta name="twitter:card" content="summary_large_image">
<link rel="alternate" type="application/rss+xml" title="BTC Quantum Watch RSS" href="/rss.xml">
<style>
  * {{ box-sizing:border-box; }}
  body {{ font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC',sans-serif; background:#070b14; color:#e2e8f0; margin:0; padding:20px; }}
  .wrap {{ max-width:1060px; margin:0 auto; }}
  .top {{ display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:14px; }}
  .live-dot {{ display:inline-block; width:9px; height:9px; border-radius:50%; background:#22c55e; margin-right:6px; box-shadow:0 0 8px #22c55e; }}
  .btn {{ display:inline-block; padding:8px 14px; border-radius:9px; font-size:13px; font-weight:600; text-decoration:none; border:1px solid #334155; color:#f8fafc; background:#1e293b; cursor:pointer; }}
  .btn:hover {{ border-color:#38bdf8; color:#38bdf8; }}
  .btn-primary {{ background:#2563eb; border-color:#3b82f6; color:#fff; }}
  .btn-primary:hover {{ background:#1d4ed8; color:#fff; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(175px,1fr)); gap:12px; margin:16px 0 20px; }}
  .card {{ background:#111827; border:1px solid #1e293b; border-radius:12px; padding:14px; }}
  .label {{ font-size:12px; color:#94a3b8; }}
  .val {{ font-size:22px; font-weight:700; margin-top:4px; color:#f8fafc; }}
  .filters {{ display:flex; gap:8px; flex-wrap:wrap; margin-bottom:14px; }}
  .tab {{ padding:6px 12px; border-radius:999px; font-size:12px; background:#111827; border:1px solid #1e293b; color:#cbd5e1; cursor:pointer; }}
  .tab.active, .tab:hover {{ background:#1d4ed8; border-color:#3b82f6; color:#fff; }}
  .table-wrap {{ overflow-x:auto; border-radius:12px; border:1px solid #1e293b; }}
  table {{ width:100%; border-collapse:collapse; background:#111827; min-width:620px; }}
  th, td {{ padding:12px; text-align:left; border-bottom:1px solid #1e293b; font-size:14px; }}
  th {{ background:#0f172a; color:#94a3b8; font-weight:600; }}
  .pill {{ padding:3px 9px; border-radius:999px; font-size:11px; font-weight:600; color:#fff; white-space:nowrap; }}
  .pro {{ background:linear-gradient(135deg,#1e1b4b,#0f172a); border:1px solid #4f46e5; border-radius:14px; padding:20px; margin-top:24px; }}
  code {{ background:#1e293b; padding:3px 7px; border-radius:6px; font-size:12px; word-break:break-all; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div>
      <h1 style="margin:0;font-size:24px">🛡️ {t['title']}</h1>
      <p style="color:#94a3b8;margin:6px 0 0;font-size:14px"><span class="live-dot"></span>{t['sub']}</p>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <a class="btn btn-primary" href="https://t.me/{chan_slug}" target="_blank" rel="noopener">{t['join']} ({tg_chan})</a>
      <a class="btn" href="https://t.me/{tg_bot.lstrip('@')}" target="_blank" rel="noopener">{t['bot']}</a>
      <a class="btn" href="https://github.com/ekkopinkman/btc-quantum-watch" target="_blank" rel="noopener">⭐ GitHub</a>
      <a class="btn" href="/?lang={t['other']}">{t['switch_lbl']}</a>
    </div>
  </div>
  <div class="cards">
    <div class="card"><div class="label">{t['c_price']}</div><div class="val" id="btc-usd">${STATE['btc_usd']:,}</div></div>
    <div class="card"><div class="label">{t['c_block']}</div><div class="val" id="tip-h">#{STATE['tip_height']:,}</div></div>
    <div class="card"><div class="label">{t['c_fee']}</div><div class="val" id="fee-v">{fees.get('fastestFee','-')} sat/vB</div></div>
    <div class="card"><div class="label">{t['c_alerts']}</div><div class="val" id="cnt-v">{STATE['alerts_found']}</div></div>
  </div>
  <div class="card" style="margin-bottom:20px;border-color:#1e3a8a;background:linear-gradient(135deg,#0f172a,#111827)">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px">
      <strong style="font-size:16px">{t['scan_h']}</strong>
      <span style="font-size:12px;color:#fbbf24">⚠️ {t['scan_warn']}</span>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <input id="q-addr" placeholder="{t['scan_ph']}" style="flex:1;min-width:240px;padding:10px 14px;border-radius:9px;border:1px solid #334155;background:#070b14;color:#f8fafc;font-size:14px">
      <button class="btn btn-primary" onclick="runAudit()">{t['scan_btn']}</button>
    </div>
    <div style="margin-top:8px;font-size:12px;color:#94a3b8">
      {t['scan_demo']}
      <a href="javascript:void(0)" onclick="demoAudit('1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa')" style="color:#38bdf8;margin-right:10px">Satoshi Genesis (1A1z...)</a>
      <a href="javascript:void(0)" onclick="demoAudit('bc1qgdjqv0av3q56jvd82tkdjpy7gdp9ut8tlqmgrpmv24sq90ecnvqqjwvw97')" style="color:#38bdf8">Bitfinex Cold (bc1q...)</a>
    </div>
    <div id="audit-res" style="display:none;margin-top:12px;padding:14px;border-radius:10px;background:#070b14;border:1px solid #1e293b;font-size:13px;line-height:1.7"></div>
  </div>
  <div class="filters">
    <button class="tab active" onclick="filterRows('ALL', this)">{t['f_all']}</button>
    <button class="tab" onclick="filterRows('MIGRATION', this)">{t['f_mig']}</button>
    <button class="tab" onclick="filterRows('WHALE100', this)">{t['f_mega']}</button>
    <button class="tab" onclick="filterRows('CONSOLIDATION', this)">{t['f_cons']}</button>
  </div>
  <div class="table-wrap">
    <table>
      <thead><tr><th>{t['th_block']}</th><th>{t['th_sig']}</th><th>{t['th_amt']}</th><th>{t['th_flow']}</th><th>{t['th_tx']}</th></tr></thead>
      <tbody id="alert-body">{rows_html}</tbody>
    </table>
  </div>
  <div class="pro">
    <h3 style="margin-top:0">{t['pro_h']}</h3>
    <p style="color:#cbd5e1;margin:6px 0">{t['pro_p']}</p>
    <p style="color:#94a3b8;font-size:13px;margin:8px 0">{t['step1']} <a href="https://t.me/{tg_bot.lstrip('@')}" target="_blank" style="color:#38bdf8">{tg_bot}</a> &nbsp;|&nbsp; {t['free_feed']} <a href="https://t.me/{chan_slug}" target="_blank" style="color:#38bdf8">{tg_chan}</a></p>
    <p style="color:#94a3b8;font-size:13px;margin:8px 0">{t['step2']} <code id="sol-addr">{sol_addr}</code> <button class="btn" style="padding:3px 9px;font-size:12px;margin-left:6px" onclick="copySol(this)">{t['copy']}</button></p>
    <p style="color:#94a3b8;font-size:13px;margin:8px 0">{t['step3']}</p>
    <p style="color:#64748b;font-size:12px;margin:10px 0 0">Open API: <a href="/api/status" style="color:#64748b">/api/status</a> &bull; <a href="/api/alerts" style="color:#64748b">/api/alerts</a> &bull; <a href="/rss.xml" style="color:#64748b">/rss.xml</a> &bull; Last poll: <span id="last-poll">{STATE['last_poll']}</span></p>
  </div>
</div>
<script>
function filterRows(mode, btn) {{
  document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
  document.querySelectorAll('#alert-body tr[data-cls]').forEach(tr => {{
    const cls = tr.dataset.cls || '';
    const btc = parseFloat(tr.dataset.btc || '0');
    let show = true;
    if (mode === 'MIGRATION') show = cls.includes('P2PK') || cls.includes('LEGACY');
    else if (mode === 'WHALE100') show = btc >= 100;
    else if (mode === 'CONSOLIDATION') show = cls.includes('CONSOLIDATION');
    tr.style.display = show ? '' : 'none';
  }});
}}
function copySol(btn) {{
  const text = document.getElementById('sol-addr').innerText;
  function done() {{
    btn.innerText = '{t['copied']}';
    setTimeout(() => btn.innerText = '{t['copy']}', 1800);
  }}
  if (navigator.clipboard && window.isSecureContext) {{
    navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy());
  }} else {{
    fallbackCopy();
  }}
  function fallbackCopy() {{
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    try {{ document.execCommand('copy'); done(); }} catch (e) {{ prompt('Copy:', text); }}
    document.body.removeChild(ta);
  }}
}}
function demoAudit(a) {{
  document.getElementById('q-addr').value = a;
  runAudit();
}}
async function runAudit() {{
  const addr = (document.getElementById('q-addr').value || '').trim();
  const box = document.getElementById('audit-res');
  if (!addr) return;
  box.style.display = 'block';
  box.innerHTML = '🔍 Scanning Bitcoin mainnet via mempool.space...';
  try {{
    const r = await (await fetch('/api/check?address=' + encodeURIComponent(addr))).json();
    if (!r.ok) {{
      box.innerHTML = '<span style="color:#f87171">❌ ' + r.error + '</span>';
      return;
    }}
    const col = r.risk === 'SAFE' ? '#22c55e' : (r.risk === 'HIGH' ? '#ef4444' : '#f59e0b');
    const exp = r.pubkey_exposed ? '⚠️ EXPOSED ON-CHAIN' : '✅ HIDDEN (HASH-LOCKED)';
    const adv = '{lang}' === 'zh' ? r.advice_zh : r.advice_en;
    box.innerHTML =
      '<div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:6px">' +
      '<span><b>Grade:</b> <span style="background:' + col + ';color:#fff;padding:2px 9px;border-radius:999px;font-weight:700">' + r.grade + ' (' + r.risk + ')</span></span>' +
      '<span><b>Balance:</b> ' + r.balance_btc + ' BTC (~$' + Number(r.balance_usd).toLocaleString() + ')</span></div>' +
      '<div><b>Type:</b> ' + r.addr_type + ' &nbsp;|&nbsp; <b>Public Key:</b> ' + exp + ' &nbsp;|&nbsp; <b>UTXOs:</b> ' + r.funded_txos + ' in / ' + r.spent_txos + ' out</div>' +
      '<div style="margin-top:6px;color:#cbd5e1">💡 ' + adv + '</div>';
  }} catch (e) {{
    box.innerHTML = '<span style="color:#f87171">Network error while auditing address.</span>';
  }}
}}
setInterval(async () => {{
  try {{
    const st = await (await fetch('/api/status')).json();
    document.getElementById('btc-usd').innerText = '$' + Number(st.btc_usd || 0).toLocaleString();
    document.getElementById('tip-h').innerText = '#' + Number(st.tip_height || 0).toLocaleString();
    document.getElementById('fee-v').innerText = ((st.fees || {{}}).fastestFee || '-') + ' sat/vB';
    document.getElementById('cnt-v').innerText = st.alerts_found;
    document.getElementById('last-poll').innerText = st.last_poll || '';
  }} catch (e) {{}}
}}, 30000);
</script>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, content_type, body, head_only=False):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _route(self, head_only=False):
        from urllib.parse import parse_qs, urlparse
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        lang = (qs.get("lang") or ["en"])[0].lower()
        if lang not in ("en", "zh"):
            lang = "en"
        if path.startswith("/api/status"):
            self._send(200, "application/json", json.dumps(STATE, ensure_ascii=False, indent=2), head_only)
        elif path.startswith("/api/alerts"):
            self._send(200, "application/json", json.dumps(get_recent_alerts(50), ensure_ascii=False, indent=2), head_only)
        elif path.startswith("/api/check"):
            addr = (qs.get("address") or [""])[0].strip()
            self._send(200, "application/json", json.dumps(analyze_btc_quantum_risk(addr), ensure_ascii=False, indent=2), head_only)
        elif path.startswith("/rss.xml"):
            self._send(200, "application/xml; charset=utf-8", render_rss(), head_only)
        elif path.startswith("/rss.xsl"):
            self._send(200, "application/xslt+xml; charset=utf-8", render_rss_xsl(), head_only)
        elif path.startswith("/robots.txt"):
            self._send(200, "text/plain; charset=utf-8", "User-agent: *\nAllow: /\nSitemap: http://152.175.242.52:8503/sitemap.xml\n", head_only)
        elif path.startswith("/sitemap.xml"):
            sm = '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>http://152.175.242.52:8503/</loc></url></urlset>'
            self._send(200, "application/xml; charset=utf-8", sm, head_only)
        else:
            self._send(200, "text/html; charset=utf-8", render_html(lang=lang), head_only)

    def do_GET(self):
        self._route(head_only=False)

    def do_HEAD(self):
        self._route(head_only=True)


if __name__ == "__main__":
    init_db()
    threading.Thread(target=poll_loop, daemon=True).start()
    threading.Thread(target=tg_bot_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.serve_forever()
