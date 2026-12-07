from flask import Flask, render_template, jsonify
from datetime import datetime
import threading
import time
import yfinance as yf
import pandas as pd
import pytz
import os
import requests
import warnings

warnings.filterwarnings('ignore')

app = Flask(__name__)

daily_data_history = []
tz = pytz.timezone('Asia/Kolkata')

scan_lock = threading.Lock()
is_scanning = False
last_scan_completed_ts = 0
SCAN_COOLDOWN_SEC = 600  # 10 minutes cooldown
CHUNK_SIZE = 30          # 270 stocks ke liye safe chunk size
CHUNK_PAUSE_SEC = 2.0    # Har chunk ke beech pause

session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
})


def calculate_rsi_tv(series, period=14):
    delta = series.diff()
    gain = (delta.where(delta > 0, 0)).copy()
    loss = (-delta.where(delta < 0, 0)).copy()

    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def chunk_list(items, size):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def extract_symbol_df(batch_df, symbol):
    if batch_df is None or batch_df.empty:
        return pd.DataFrame()
    if isinstance(batch_df.columns, pd.MultiIndex):
        lvl0 = batch_df.columns.get_level_values(0)
        lvl1 = batch_df.columns.get_level_values(1)
        if symbol in lvl0:
            sub = batch_df[symbol].copy()
        elif symbol in lvl1:
            sub = batch_df.xs(symbol, axis=1, level=1).copy()
        else:
            return pd.DataFrame()
    else:
        sub = batch_df.copy()
    sub.dropna(inplace=True)
    sub.reset_index(inplace=True)
    return sub


def download_chunk_safe(symbols_chunk, period, interval):
    try:
        return yf.download(
            symbols_chunk,
            period=period,
            interval=interval,
            group_by="ticker",
            threads=False,
            progress=False,
            session=session
        )
    except Exception:
        return pd.DataFrame()


def execute_all_scanners():
    global daily_data_history, is_scanning, last_scan_completed_ts
    try:
        watchlist_file = "watchlist.csv"
        today_str = datetime.now(tz).strftime("%Y-%m-%d")
        today_filter_date = datetime.now(tz).date()

        stocks_list = []
        if os.path.exists(watchlist_file):
            try:
                watchlist_df = pd.read_csv(watchlist_file)
                if 'Symbol' in watchlist_df.columns:
                    stocks_list = [str(s).strip() for s in watchlist_df['Symbol'].dropna().tolist() if str(s).strip()]
            except Exception:
                pass

        if not stocks_list:
            return

        rsi_lower = 20.0
        rsi_upper = 80.0
        wick_threshold_1h = 1.5
        required_red_candles = 16

        for chunk in chunk_list(stocks_list, CHUNK_SIZE):
            batch_15m = download_chunk_safe(chunk, period="5d", interval="15m")
            time.sleep(CHUNK_PAUSE_SEC)

            batch_1h_5d = download_chunk_safe(chunk, period="5d", interval="1h")
            time.sleep(CHUNK_PAUSE_SEC)

            batch_1h_3mo = download_chunk_safe(chunk, period="3mo", interval="1h")
            time.sleep(CHUNK_PAUSE_SEC)

            for symbol in chunk:
                clean_name = symbol.replace(".NS", "")

                # -------------------------------------------------------------
                # SCANNER 1: MTF time (15 Minute) 1% Wick Reversal
                # -------------------------------------------------------------
                try:
                    df_15m = extract_symbol_df(batch_15m, symbol)
                    if not df_15m.empty:
                        time_col_15 = 'Datetime' if 'Datetime' in df_15m.columns else df_15m.columns[0]
                        df_15m[time_col_15] = pd.to_datetime(df_15m[time_col_15])
                        if df_15m[time_col_15].dt.tz is None:
                            df_15m[time_col_15] = df_15m[time_col_15].dt.tz_localize('UTC').dt.tz_convert('Asia/Kolkata')
                        else:
                            df_15m[time_col_15] = df_15m[time_col_15].dt.tz_convert('Asia/Kolkata')

                        df_15m['Just_Date'] = df_15m[time_col_15].dt.date
                        today_15m = df_15m[df_15m['Just_Date'] == today_filter_date].copy()

                        if not today_15m.empty and float(today_15m['Close'].iloc[-1]) >= 100:
                            today_15m['Max_OC'] = today_15m[['Open', 'Close']].max(axis=1)
                            today_15m['Min_OC'] = today_15m[['Open', 'Close']].min(axis=1)
                            today_15m['Upper_Wick'] = today_15m['High'] - today_15m['Max_OC']
                            today_15m['Lower_Wick'] = today_15m['Min_OC'] - today_15m['Low']
                            today_15m['Upper_Pct'] = (today_15m['Upper_Wick'] / today_15m['Close']) * 100
                            today_15m['Lower_Pct'] = (today_15m['Lower_Wick'] / today_15m['Close']) * 100

                            buy_wicks = today_15m[today_15m['Lower_Pct'] >= 1.0]
                            sell_wicks = today_15m[today_15m['Upper_Pct'] >= 1.0]

                            for _, row in buy_wicks.iterrows():
                                t_str = row[time_col_15].strftime("%Y-%m-%d %H:%M")
                                sig_id = f"15m_{clean_name}_{t_str}_BUY_WICK"
                                if not any(item.get('id') == sig_id for item in daily_data_history):
                                    daily_data_history.insert(0, {
                                        "id": sig_id,
                                        "time": t_str,
                                        "symbol": clean_name,
                                        "price": round(float(row['Close']), 2),
                                        "signal": f"<span style='color:green;font-weight:bold;'>BUY 15m (Low Wick {round(float(row['Lower_Pct']), 2)}%)</span>",
                                        "source": "scanner_15m_wick"
                                    })

                            for _, row in sell_wicks.iterrows():
                                t_str = row[time_col_15].strftime("%Y-%m-%d %H:%M")
                                sig_id = f"15m_{clean_name}_{t_str}_SELL_WICK"
                                if not any(item.get('id') == sig_id for item in daily_data_history):
                                    daily_data_history.insert(0, {
                                        "id": sig_id,
                                        "time": t_str,
                                        "symbol": clean_name,
                                        "price": round(float(row['Close']), 2),
                                        "signal": f"<span style='color:red;font-weight:bold;'>SELL 15m (Up Wick {round(float(row['Upper_Pct']), 2)}%)</span>",
                                        "source": "scanner_15m_wick"
                                    })
                except Exception:
                    pass

                # -------------------------------------------------------------
                # SCANNER 2: Hourly (1h) 1.5% Wick Reversal
                # -------------------------------------------------------------
                try:
                    df_1h = extract_symbol_df(batch_1h_5d, symbol)
                    if not df_1h.empty:
                        time_col_1h = 'Datetime' if 'Datetime' in df_1h.columns else df_1h.columns[0]
                        df_1h[time_col_1h] = pd.to_datetime(df_1h[time_col_1h])
                        if df_1h[time_col_1h].dt.tz is None:
                            df_1h[time_col_1h] = df_1h[time_col_1h].dt.tz_localize('UTC').dt.tz_convert('Asia/Kolkata')
                        else:
                            df_1h[time_col_1h] = df_1h[time_col_1h].dt.tz_convert('Asia/Kolkata')

                        df_1h['Just_Date'] = df_1h[time_col_1h].dt.date
                        today_1h = df_1h[df_1h['Just_Date'] == today_filter_date].copy()

                        if not today_1h.empty and float(today_1h['Close'].iloc[-1]) >= 100:
                            today_1h['Max_OC'] = today_1h[['Open', 'Close']].max(axis=1)
                            today_1h['Min_OC'] = today_1h[['Open', 'Close']].min(axis=1)
                            today_1h['Upper_Wick'] = today_1h['High'] - today_1h['Max_OC']
                            today_1h['Lower_Wick'] = today_1h['Min_OC'] - today_1h['Low']
                            today_1h['Upper_Wick_Pct'] = (today_1h['Upper_Wick'] / today_1h['Close']) * 100
                            today_1h['Lower_Wick_Pct'] = (today_1h['Lower_Wick'] / today_1h['Close']) * 100

                            buy_signals_1h = today_1h[today_1h['Lower_Wick_Pct'] >= wick_threshold_1h]
                            sell_signals_1h = today_1h[today_1h['Upper_Wick_Pct'] >= wick_threshold_1h]

                            for _, row in buy_signals_1h.iterrows():
                                candle_time = row[time_col_1h].strftime("%Y-%m-%d %H:%M")
                                wick_pct = round(float(row['Lower_Wick_Pct']), 2)
                                sig_id = f"1h_{clean_name}_{candle_time}_BUY"
                                if not any(item.get('id') == sig_id for item in daily_data_history):
                                    daily_data_history.insert(0, {
                                        "id": sig_id,
                                        "time": candle_time,
                                        "symbol": clean_name,
                                        "price": round(float(row['Close']), 2),
                                        "signal": f"<span style='color:green;font-weight:bold;'>BUY (1h Lower Wick {wick_pct}%)</span>",
                                        "source": "hourly_wick_scanner"
                                    })

                            for _, row in sell_signals_1h.iterrows():
                                candle_time = row[time_col_1h].strftime("%Y-%m-%d %H:%M")
                                wick_pct = round(float(row['Upper_Wick_Pct']), 2)
                                sig_id = f"1h_{clean_name}_{candle_time}_SELL"
                                if not any(item.get('id') == sig_id for item in daily_data_history):
                                    daily_data_history.insert(0, {
                                        "id": sig_id,
                                        "time": candle_time,
                                        "symbol": clean_name,
                                        "price": round(float(row['Close']), 2),
                                        "signal": f"<span style='color:red;font-weight:bold;'>SELL (1h Upper Wick {wick_pct}%)</span>",
                                        "source": "hourly_wick_scanner"
                                    })
                except Exception:
                    pass

                # -------------------------------------------------------------
                # SCANNER 3 & 4 (Sharing batch_1h_3mo)
                # -------------------------------------------------------------
                try:
                    df_base = extract_symbol_df(batch_1h_3mo, symbol)
                    if df_base.empty or len(df_base) < 60:
                        continue

                    time_col = 'Datetime' if 'Datetime' in df_base.columns else df_base.columns[0]
                    df_base[time_col] = pd.to_datetime(df_base[time_col])
                    if df_base[time_col].dt.tz is None:
                        df_base[time_col] = df_base[time_col].dt.tz_localize('UTC').dt.tz_convert('Asia/Kolkata')
                    else:
                        df_base[time_col] = df_base[time_col].dt.tz_convert('Asia/Kolkata')

                    df_base['Just_Date'] = df_base[time_col].dt.date
                    last_5_dates = sorted(df_base['Just_Date'].unique())[-5:]
                    current_price = round(float(df_base['Close'].iloc[-1]), 2)

                    # --- SCANNER 3: Hourly RSI (<= 20 / >= 80 - Last 5 Days) ---
                    df_rsi = df_base.copy()
                    df_rsi['RSI'] = calculate_rsi_tv(df_rsi['Close'], 14)
                    last_5_days_df = df_rsi[df_rsi['Just_Date'].isin(last_5_dates)]

                    oversold_candles = last_5_days_df[last_5_days_df['RSI'] <= rsi_lower]
                    overbought_candles = last_5_days_df[last_5_days_df['RSI'] >= rsi_upper]

                    if not oversold_candles.empty:
                        lowest_rsi_row = oversold_candles.loc[oversold_candles['RSI'].idxmin()]
                        lowest_rsi_val = round(float(lowest_rsi_row['RSI']), 2)
                        touch_time_str = lowest_rsi_row[time_col].strftime("%Y-%m-%d %H:%M")
                        sig_id = f"rsi_os_{clean_name}_{touch_time_str}"
                        if not any(item.get('id') == sig_id for item in daily_data_history):
                            daily_data_history.insert(0, {
                                "id": sig_id,
                                "time": touch_time_str,
                                "symbol": clean_name,
                                "price": current_price,
                                "signal": f"<span style='color:green;font-weight:bold;'>OVERSOLD (&lt;= 20) | RSI: {lowest_rsi_val}</span>",
                                "source": "rsi_hourly_scanner"
                            })

                    if not overbought_candles.empty:
                        highest_rsi_row = overbought_candles.loc[overbought_candles['RSI'].idxmax()]
                        highest_rsi_val = round(float(highest_rsi_row['RSI']), 2)
                        touch_time_str = highest_rsi_row[time_col].strftime("%Y-%m-%d %H:%M")
                        sig_id = f"rsi_ob_{clean_name}_{touch_time_str}"
                        if not any(item.get('id') == sig_id for item in daily_data_history):
                            daily_data_history.insert(0, {
                                "id": sig_id,
                                "time": touch_time_str,
                                "symbol": clean_name,
                                "price": current_price,
                                "signal": f"<span style='color:red;font-weight:bold;'>OVERBOUGHT (&gt;= 80) | RSI: {highest_rsi_val}</span>",
                                "source": "rsi_hourly_scanner"
                            })

                    # --- SCANNER 4: Heikin Ashi 16 Red Candles (Last 5 Days) ---
                    df_ha = df_base.copy()
                    ha_open = []
                    ha_close = []

                    ha_o = (float(df_ha['Open'].iloc[0]) + float(df_ha['Close'].iloc[0])) / 2
                    ha_c = (
                        float(df_ha['Open'].iloc[0])
                        + float(df_ha['High'].iloc[0])
                        + float(df_ha['Low'].iloc[0])
                        + float(df_ha['Close'].iloc[0])
                    ) / 4
                    ha_open.append(ha_o)
                    ha_close.append(ha_c)

                    for i in range(1, len(df_ha)):
                        ha_c = (
                            float(df_ha['Open'].iloc[i])
                            + float(df_ha['High'].iloc[i])
                            + float(df_ha['Low'].iloc[i])
                            + float(df_ha['Close'].iloc[i])
                        ) / 4
                        ha_o = (ha_open[i - 1] + ha_close[i - 1]) / 2
                        ha_open.append(ha_o)
                        ha_close.append(ha_c)

                    df_ha['HA_Open'] = ha_open
                    df_ha['HA_Close'] = ha_close
                    df_ha['HA_Red'] = df_ha['HA_Close'] < df_ha['HA_Open']
                    df_ha['Red_Streak_Count'] = df_ha['HA_Red'].rolling(window=required_red_candles).sum()

                    last_5_ha_df = df_ha[df_ha['Just_Date'].isin(last_5_dates)]
                    hit_rows = last_5_ha_df[last_5_ha_df['Red_Streak_Count'] == required_red_candles]

                    for _, hit_row in hit_rows.iterrows():
                        trigger_time_str = hit_row[time_col].strftime("%Y-%m-%d %H:%M")
                        sig_id = f"ha16_{clean_name}_{trigger_time_str}"
                        if not any(item.get('id') == sig_id for item in daily_data_history):
                            daily_data_history.insert(0, {
                                "id": sig_id,
                                "time": trigger_time_str,
                                "symbol": clean_name,
                                "price": current_price,
                                "signal": "<span style='color:red;font-weight:bold;'>16 RED HA CANDLES (1h)</span>",
                                "source": "ha_16_red_scanner"
                            })
                except Exception:
                    pass

        today_items = [item for item in daily_data_history if item.get('time', '').startswith(today_str)]
        older_items = [item for item in daily_data_history if not item.get('time', '').startswith(today_str)]

        today_items.sort(key=lambda x: x.get('time', ''), reverse=True)
        older_items.sort(key=lambda x: x.get('time', ''), reverse=True)

        daily_data_history = today_items + older_items
        while len(daily_data_history) > 600:
            daily_data_history.pop()

        last_scan_completed_ts = time.time()
    finally:
        with scan_lock:
            is_scanning = False


@app.route('/')
def home():
    return render_template('index.html')


@app.route('/api/data')
def get_data():
    return jsonify(daily_data_history)


@app.route('/trigger-scanner')
def run_scanner():
    global is_scanning
    now_ts = time.time()

    with scan_lock:
        if is_scanning:
            return jsonify({"status": "Already Scanning", "signals_added": 0}), 202
        if now_ts - last_scan_completed_ts < SCAN_COOLDOWN_SEC:
            return jsonify({
                "status": "Skipped (Cooldown Active)",
                "signals_added": 0,
                "retry_after_sec": int(SCAN_COOLDOWN_SEC - (now_ts - last_scan_completed_ts))
            }), 200
        is_scanning = True

    threading.Thread(target=execute_all_scanners, daemon=True).start()
    return jsonify({"status": "Scan Started in Background", "signals_added": 0}), 202


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=10000)
