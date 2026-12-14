import os
import time
import datetime
import threading
import ccxt
import pandas as pd
import requests
from flask import Flask
from concurrent.futures import ThreadPoolExecutor

# --- CONFIGURAZIONE ---
PAIRS = ["BTC/USD", "ETH/USD", "SOL/USD", "XRP/USD"]
TIMEFRAME = "1m"
RSI_PERIOD = 14
PIVOT_LEFT = 5
PIVOT_RIGHT = 1  # 1 = notifica esatta alla chiusura della prima candela dopo il pivot

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

exchange = ccxt.coinbase({'enableRateLimit': True})
app = Flask(__name__)

# Endpoint di controllo per il keep-alive (cron-job.org / UptimeRobot)
@app.route('/')
def health_check():
    return "Bot RSI 1m Coinbase attivo!", 200

def send_telegram(message):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("Token o Chat ID mancanti!")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "Markdown"}, timeout=5)
    except Exception as e:
        print(f"Errore invio Telegram: {e}")

def compute_rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/period, adjust=False).mean()
    rs = gain / loss
    return 100 - (100 / (1 + rs))

def analyze_pair(symbol):
    try:
        ohlcv = exchange.fetch_ohlcv(symbol, timeframe=TIMEFRAME, limit=60)
        if not ohlcv or len(ohlcv) < 20:
            return
            
        df = pd.DataFrame(ohlcv[:-1], columns=['time', 'open', 'high', 'low', 'close', 'volume'])
        df['rsi'] = compute_rsi(df['close'], RSI_PERIOD)

        p_idx = len(df) - 1 - PIVOT_RIGHT
        candle_time = datetime.datetime.fromtimestamp(df['time'].iloc[p_idx] / 1000, tz=datetime.timezone.utc).strftime('%H:%M')

        # 1. Divergenza Regolare Rialzista (Prezzo: minimo più basso | RSI: minimo più alto)
        window_lows = df['low'].iloc[p_idx - PIVOT_LEFT : p_idx + PIVOT_RIGHT + 1]
        if df['low'].iloc[p_idx] == window_lows.min():
            for prev in range(p_idx - 3, max(PIVOT_LEFT, p_idx - 35), -1):
                prev_win = df['low'].iloc[prev - PIVOT_LEFT : prev + PIVOT_RIGHT + 1]
                if df['low'].iloc[prev] == prev_win.min():
                    if df['low'].iloc[p_idx] < df['low'].iloc[prev] and df['rsi'].iloc[p_idx] > df['rsi'].iloc[prev]:
                        msg = (f"🟢 *Divergenza Regolare RIALZISTA (1m - Coinbase)*\n"
                               f"Coppia: *{symbol}*\n"
                               f"Pivot alle: `{candle_time}` UTC\n"
                               f"Chiusura: `${df['close'].iloc[-1]}` | RSI: `{df['rsi'].iloc[p_idx]:.1f}`")
                        send_telegram(msg)
                    break

        # 2. Divergenza Regolare Ribassista (Prezzo: massimo più alto | RSI: massimo più basso)
        window_highs = df['high'].iloc[p_idx - PIVOT_LEFT : p_idx + PIVOT_RIGHT + 1]
        if df['high'].iloc[p_idx] == window_highs.max():
            for prev in range(p_idx - 3, max(PIVOT_LEFT, p_idx - 35), -1):
                prev_win = df['high'].iloc[prev - PIVOT_LEFT : prev + PIVOT_RIGHT + 1]
                if df['high'].iloc[prev] == prev_win.max():
                    if df['high'].iloc[p_idx] > df['high'].iloc[prev] and df['rsi'].iloc[p_idx] < df['rsi'].iloc[prev]:
                        msg = (f"🔴 *Divergenza Regolare RIBASSISTA (1m - Coinbase)*\n"
                               f"Coppia: *{symbol}*\n"
                               f"Pivot alle: `{candle_time}` UTC\n"
                               f"Chiusura: `${df['close'].iloc[-1]}` | RSI: `{df['rsi'].iloc[p_idx]:.1f}`")
                        send_telegram(msg)
                    break

    except Exception as e:
        print(f"Errore su {symbol}: {e}")

def bot_loop():
    send_telegram("🚀 *Bot RSI 1m (Coinbase) avviato su Render!*")
    while True:
        now = datetime.datetime.now(datetime.timezone.utc)
        sleep_seconds = 60 - now.second + 1
        time.sleep(sleep_seconds)

        with ThreadPoolExecutor(max_workers=4) as executor:
            executor.map(analyze_pair, PAIRS)

if __name__ == "__main__":
    threading.Thread(target=bot_loop, daemon=True).start()
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)