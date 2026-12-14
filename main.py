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

def is_strict_pivot_low(lows, idx, left, right):
    val = lows.iloc[idx]
    # Tutte le candele a sinistra e a destra devono essere STRETTAMENTE maggiori (> val)
    left_ok = (lows.iloc[idx - left : idx] > val).all()
    right_ok = (lows.iloc[idx + 1 : idx + right + 1] > val).all()
    return left_ok and right_ok

def is_strict_pivot_high(highs, idx, left, right):
    val = highs.iloc[idx]
    # Tutte le candele a sinistra e a destra devono essere STRETTAMENTE minori (< val)
    left_ok = (highs.iloc[idx - left : idx] < val).all()
    right_ok = (highs.iloc[idx + 1 : idx + right + 1] < val).all()
    return left_ok and right_ok

def analyze_pair(symbol):
    try:
        ohlcv = exchange.fetch_ohlcv(symbol, timeframe=TIMEFRAME, limit=70)
        if not ohlcv or len(ohlcv) < 30:
            return
            
        df = pd.DataFrame(ohlcv[:-1], columns=['time', 'open', 'high', 'low', 'close', 'volume'])
        df['rsi'] = compute_rsi(df['close'], RSI_PERIOD)

        p_idx = len(df) - 1 - PIVOT_RIGHT
        candle_time = datetime.datetime.fromtimestamp(df['time'].iloc[p_idx] / 1000, tz=datetime.timezone.utc).strftime('%H:%M')

        # 1. DIVERGENZA REGOLARE RIALZISTA (Minimo di prezzo più basso | Minimo RSI più alto)
        if is_strict_pivot_low(df['low'], p_idx, PIVOT_LEFT, PIVOT_RIGHT):
            # Cerca il primo vero pivot low precedente (almeno PIVOT_LEFT candele prima)
            for prev in range(p_idx - PIVOT_LEFT, max(PIVOT_LEFT, p_idx - 40), -1):
                if is_strict_pivot_low(df['low'], prev, PIVOT_LEFT, PIVOT_RIGHT):
                    # Controlla che nessuna candela intermedia sia scesa sotto al nuovo pivot
                    between_lows = df['low'].iloc[prev + 1 : p_idx]
                    if not between_lows.empty and (between_lows <= df['low'].iloc[p_idx]).any():
                        break
                    
                    # Verifica divergenza regolare
                    if df['low'].iloc[p_idx] < df['low'].iloc[prev] and df['rsi'].iloc[p_idx] > df['rsi'].iloc[prev]:
                        msg = (f"🟢 *Divergenza Regolare RIALZISTA (1m - Coinbase)*\n"
                               f"Coppia: *{symbol}*\n"
                               f"Pivot alle: `{candle_time}` UTC\n"
                               f"Chiusura: `${df['close'].iloc[-1]}` | RSI: `{df['rsi'].iloc[p_idx]:.1f}`")
                        send_telegram(msg)
                    break  # Confronta sempre e solo con il pivot strutturale immediatamente precedente

        # 2. DIVERGENZA REGOLARE RIBASSISTA (Massimo di prezzo più alto | Massimo RSI più basso)
        if is_strict_pivot_high(df['high'], p_idx, PIVOT_LEFT, PIVOT_RIGHT):
            for prev in range(p_idx - PIVOT_LEFT, max(PIVOT_LEFT, p_idx - 40), -1):
                if is_strict_pivot_high(df['high'], prev, PIVOT_LEFT, PIVOT_RIGHT):
                    # Controlla che nessuna candela intermedia sia salita sopra al nuovo pivot
                    between_highs = df['high'].iloc[prev + 1 : p_idx]
                    if not between_highs.empty and (between_highs >= df['high'].iloc[p_idx]).any():
                        break

                    # Verifica divergenza regolare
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
    send_telegram("🚀 *Bot RSI 1m (Pivot rigorosi) aggiornato e avviato!*")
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
