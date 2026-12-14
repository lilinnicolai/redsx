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

def is_strict_pivot_low(series, idx, left, right):
    val = series.iloc[idx]
    left_ok = (series.iloc[idx - left : idx] > val).all()
    right_ok = (series.iloc[idx + 1 : idx + right + 1] > val).all()
    return left_ok and right_ok

def is_strict_pivot_high(series, idx, left, right):
    val = series.iloc[idx]
    left_ok = (series.iloc[idx - left : idx] < val).all()
    right_ok = (series.iloc[idx + 1 : idx + right + 1] < val).all()
    return left_ok and right_ok

def get_local_rsi_min(rsi_series, idx):
    # Prende il minimo RSI intorno al pivot (idx-1, idx, idx+1) per allineare shadow e chiusure
    start = max(0, idx - 1)
    end = min(len(rsi_series), idx + 2)
    return rsi_series.iloc[start:end].min()

def get_local_rsi_max(rsi_series, idx):
    start = max(0, idx - 1)
    end = min(len(rsi_series), idx + 2)
    return rsi_series.iloc[start:end].max()

def analyze_pair(symbol):
    try:
        # Scarica 100 candele per avere uno storico RSI identico a TradingView
        ohlcv = exchange.fetch_ohlcv(symbol, timeframe=TIMEFRAME, limit=100)
        if not ohlcv or len(ohlcv) < 50:
            return
            
        df = pd.DataFrame(ohlcv[:-1], columns=['time', 'open', 'high', 'low', 'close', 'volume'])
        df['rsi'] = compute_rsi(df['close'], RSI_PERIOD)

        p_idx = len(df) - 1 - PIVOT_RIGHT
        candle_time = datetime.datetime.fromtimestamp(df['time'].iloc[p_idx] / 1000, tz=datetime.timezone.utc).strftime('%H:%M')

        # 1. DIVERGENZA REGOLARE RIALZISTA
        if is_strict_pivot_low(df['low'], p_idx, PIVOT_LEFT, PIVOT_RIGHT):
            curr_low = df['low'].iloc[p_idx]
            curr_rsi = get_local_rsi_min(df['rsi'], p_idx)

            # Cerca il pivot precedente negli ultimi 35 minuti
            for prev in range(p_idx - PIVOT_LEFT, max(PIVOT_LEFT + 1, p_idx - 35), -1):
                if is_strict_pivot_low(df['low'], prev, PIVOT_LEFT, PIVOT_RIGHT):
                    prev_low = df['low'].iloc[prev]
                    prev_rsi = get_local_rsi_min(df['rsi'], prev)

                    # Nessuna candela intermedia deve aver bucato né il vecchio minimo né il nuovo minimo
                    between_lows = df['low'].iloc[prev + 1 : p_idx]
                    if not between_lows.empty and (between_lows <= min(prev_low, curr_low)).any():
                        break

                    # Verifica che l'RSI attuale sia effettivamente un minimo locale rispetto alle candele vicine
                    rsi_window = df['rsi'].iloc[p_idx - PIVOT_LEFT : p_idx + PIVOT_RIGHT + 1]
                    if curr_rsi > rsi_window.min() + 0.5:
                        break

                    # Condizione Divergenza Regolare Rialzista: Prezzo LL (Lower Low) e RSI HL (Higher Low)
                    if curr_low < prev_low and curr_rsi > prev_rsi + 1.0:
                        msg = (f"🟢 *Divergenza Regolare RIALZISTA (1m - Coinbase)*\n"
                               f"Coppia: *{symbol}*\n"
                               f"Pivot alle: `{candle_time}` UTC\n"
                               f"Chiusura: `${df['close'].iloc[-1]}` | RSI: `{curr_rsi:.1f}` (prev: `{prev_rsi:.1f}`)")
                        send_telegram(msg)
                    break

        # 2. DIVERGENZA REGOLARE RIBASSISTA
        if is_strict_pivot_high(df['high'], p_idx, PIVOT_LEFT, PIVOT_RIGHT):
            curr_high = df['high'].iloc[p_idx]
            curr_rsi = get_local_rsi_max(df['rsi'], p_idx)

            for prev in range(p_idx - PIVOT_LEFT, max(PIVOT_LEFT + 1, p_idx - 35), -1):
                if is_strict_pivot_high(df['high'], prev, PIVOT_LEFT, PIVOT_RIGHT):
                    prev_high = df['high'].iloc[prev]
                    prev_rsi = get_local_rsi_max(df['rsi'], prev)

                    between_highs = df['high'].iloc[prev + 1 : p_idx]
                    if not between_highs.empty and (between_highs >= max(prev_high, curr_high)).any():
                        break

                    rsi_window = df['rsi'].iloc[p_idx - PIVOT_LEFT : p_idx + PIVOT_RIGHT + 1]
                    if curr_rsi < rsi_window.max() - 0.5:
                        break

                    # Condizione Divergenza Regolare Ribassista: Prezzo HH (Higher High) e RSI LH (Lower High)
                    if curr_high > prev_high and curr_rsi < prev_rsi - 1.0:
                        msg = (f"🔴 *Divergenza Regolare RIBASSISTA (1m - Coinbase)*\n"
                               f"Coppia: *{symbol}*\n"
                               f"Pivot alle: `{candle_time}` UTC\n"
                               f"Chiusura: `${df['close'].iloc[-1]}` | RSI: `{curr_rsi:.1f}` (prev: `{prev_rsi:.1f}`)")
                        send_telegram(msg)
                    break

    except Exception as e:
        print(f"Errore su {symbol}: {e}")

def bot_loop():
    send_telegram("🚀 *Bot RSI 1m (Filtro Doppio Pivot Prezzo+RSI) avviato!*")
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
