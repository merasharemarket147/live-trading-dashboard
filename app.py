from flask import Flask, render_template, jsonify
from datetime import datetime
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


@app.route('/')
def home():
    return render_template('index.html')


@app.route('/api/data')
def get_data():
    return jsonify(daily_data_history)


@app.route('/trigger-scanner')
def run_scanner():
    global daily_data_history
    watchlist_file = "watchlist.csv"

    today_str = datetime.now(tz).strftime("%Y-%m-%d")
    new_signals_count = 0

    stocks_list = []
    if os.path.exists(watchlist_file):
        try:
            watchlist_df = pd.read_csv(watchlist_file)
            if 'Symbol' in watchlist_df.columns:
                stocks_list = watchlist_df['Symbol'].dropna().tolist()
        except Exception:
            pass

    # -------------------------------------------------------------------------
    # SCANNER 1: MTF time (15 Minute) 1% Wick Reversal
    # -------------------------------------------------------------------------
    if stocks_list:
        for symbol in stocks_list:
            clean_name = symbol.replace(".NS", "")
            try:
                df_15m = yf.download(symbol, period="5d", interval="15m", progress=False, session=session)
                if not df_15m.empty:
                    if isinstance(df_15m.columns, pd.MultiIndex):
                        df_15m.columns = df_15m.columns.get_level_values(0)
                    df_15m.dropna(inplace=True)
                    df_15m.reset_index(inplace=True)

                    time_col_15 = 'Datetime' if 'Datetime' in df_15m.columns else 'index'
                    if df_15m[time_col_15].dt.tz is None:
                        df_15m[time_col_15] = df_15m[time_col_15].dt.tz_localize('UTC').dt.tz_convert('Asia/Kolkata')
                    else:
                        df_15m[time_col_15] = df_15m[time_col_15].dt.tz_convert('Asia/Kolkata')

                    today_filter_date = datetime.now(tz).date()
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
                                new_signals_count += 1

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
                                new_signals_count += 1
            except Exception:
                continue

    # -------------------------------------------------------------------------
    # SCANNER 2: Hourly (1h) 1.5% Wick Reversal
    # -------------------------------------------------------------------------
    if stocks_list:
        wick_threshold = 1.5
        for symbol in stocks_list:
            clean_name = symbol.replace(".NS", "")
            try:
                df_1h = yf.download(symbol, period="5d", interval="1h", progress=False, session=session)
                if df_1h.empty:
                    continue

                if isinstance(df_1h.columns, pd.MultiIndex):
                    df_1h.columns = df_1h.columns.get_level_values(0)

                df_1h.dropna(inplace=True)
                df_1h.reset_index(inplace=True)

                time_col_1h = 'Datetime' if 'Datetime' in df_1h.columns else 'index'
                if df_1h[time_col_1h].dt.tz is None:
                    df_1h[time_col_1h] = df_1h[time_col_1h].dt.tz_localize('UTC').dt.tz_convert('Asia/Kolkata')
                else:
                    df_1h[time_col_1h] = df_1h[time_col_1h].dt.tz_convert('Asia/Kolkata')

                today_filter_date = datetime.now(tz).date()
                df_1h['Just_Date'] = df_1h[time_col_1h].dt.date
                today_1h = df_1h[df_1h['Just_Date'] == today_filter_date].copy()

                if today_1h.empty or float(today_1h['Close'].iloc[-1]) < 100:
                    continue

                today_1h['Max_OC'] = today_1h[['Open', 'Close']].max(axis=1)
                today_1h['Min_OC'] = today_1h[['Open', 'Close']].min(axis=1)
                today_1h['Upper_Wick'] = today_1h['High'] - today_1h['Max_OC']
                today_1h['Lower_Wick'] = today_1h['Min_OC'] - today_1h['Low']
                today_1h['Upper_Wick_Pct'] = (today_1h['Upper_Wick'] / today_1h['Close']) * 100
                today_1h['Lower_Wick_Pct'] = (today_1h['Lower_Wick'] / today_1h['Close']) * 100

                buy_signals_1h = today_1h[today_1h['Lower_Wick_Pct'] >= wick_threshold]
                sell_signals_1h = today_1h[today_1h['Upper_Wick_Pct'] >= wick_threshold]

                if not buy_signals_1h.empty or not sell_signals_1h.empty:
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
                            new_signals_count += 1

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
                            new_signals_count += 1
            except Exception:
                continue

    # -------------------------------------------------------------------------
    # SCANNER 3: Hourly RSI (<= 20 Oversold / >= 80 Overbought)
    # -------------------------------------------------------------------------
    if stocks_list:
        rsi_lower = 20.0
        rsi_upper = 80.0
        lookback_candles = 14

        for symbol in stocks_list:
            clean_name = symbol.replace(".NS", "")
            try:
                df_rsi = yf.download(symbol, period="3mo", interval="1h", progress=False, session=session)
                if df_rsi.empty or len(df_rsi) < lookback_candles + 50:
                    continue

                if isinstance(df_rsi.columns, pd.MultiIndex):
                    df_rsi.columns = df_rsi.columns.get_level_values(0)

                df_rsi.dropna(inplace=True)
                df_rsi.reset_index(inplace=True)

                time_col_rsi = 'Datetime' if 'Datetime' in df_rsi.columns else 'index'
                if df_rsi[time_col_rsi].dt.tz is None:
                    df_rsi[time_col_rsi] = df_rsi[time_col_rsi].dt.tz_localize('UTC').dt.tz_convert('Asia/Kolkata')
                else:
                    df_rsi[time_col_rsi] = df_rsi[time_col_rsi].dt.tz_convert('Asia/Kolkata')

                df_rsi['RSI'] = calculate_rsi_tv(df_rsi['Close'], 14)
                last_n_candles = df_rsi.tail(lookback_candles)

                oversold_candles = last_n_candles[last_n_candles['RSI'] <= rsi_lower]
                overbought_candles = last_n_candles[last_n_candles['RSI'] >= rsi_upper]

                current_price = round(float(df_rsi['Close'].iloc[-1]), 2)

                if not oversold_candles.empty:
                    lowest_rsi_row = oversold_candles.loc[oversold_candles['RSI'].idxmin()]
                    lowest_rsi_val = round(float(lowest_rsi_row['RSI']), 2)
                    touch_time_str = lowest_rsi_row[time_col_rsi].strftime("%Y-%m-%d %H:%M")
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
                        new_signals_count += 1

                if not overbought_candles.empty:
                    highest_rsi_row = overbought_candles.loc[overbought_candles['RSI'].idxmax()]
                    highest_rsi_val = round(float(highest_rsi_row['RSI']), 2)
                    touch_time_str = highest_rsi_row[time_col_rsi].strftime("%Y-%m-%d %H:%M")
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
                        new_signals_count += 1
            except Exception:
                continue

    # -------------------------------------------------------------------------
    # SCANNER 4: Heikin Ashi >= 16 Red Candles Followed by First Green Candle
    # -------------------------------------------------------------------------
    if stocks_list:
        min_red_candles = 16
        for symbol in stocks_list:
            clean_name = symbol.replace(".NS", "")
            try:
                df_ha = yf.download(symbol, period="1mo", interval="1h", progress=False, session=session)
                if df_ha.empty or len(df_ha) < (min_red_candles + 2):
                    continue

                if isinstance(df_ha.columns, pd.MultiIndex):
                    df_ha.columns = df_ha.columns.get_level_values(0)

                df_ha.dropna(inplace=True)
                df_ha.reset_index(inplace=True)

                time_col_ha = 'Datetime' if 'Datetime' in df_ha.columns else 'index'
                if df_ha[time_col_ha].dt.tz is None:
                    df_ha[time_col_ha] = df_ha[time_col_ha].dt.tz_localize('UTC').dt.tz_convert('Asia/Kolkata')
                else:
                    df_ha[time_col_ha] = df_ha[time_col_ha].dt.tz_convert('Asia/Kolkata')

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
                df_ha['HA_Green'] = df_ha['HA_Close'] > df_ha['HA_Open']

                red_streak = 0
                prev_red_streaks = []
                for is_red in df_ha['HA_Red']:
                    prev_red_streaks.append(red_streak)
                    if is_red:
                        red_streak += 1
                    else:
                        red_streak = 0

                df_ha['Prev_Red_Streak'] = prev_red_streaks
                df_ha['Just_Date'] = df_ha[time_col_ha].dt.date
                last_5_dates = sorted(df_ha['Just_Date'].unique())[-5:]

                reversal_rows = df_ha[
                    (df_ha['Just_Date'].isin(last_5_dates))
                    & (df_ha['Prev_Red_Streak'] >= min_red_candles)
                    & (df_ha['HA_Green'])
                ]

                if not reversal_rows.empty:
                    for _, rev_row in reversal_rows.iterrows():
                        trigger_time = rev_row[time_col_ha]
                        trigger_time_str = trigger_time.strftime("%Y-%m-%d %H:%M")
                        streak_count = int(rev_row['Prev_Red_Streak'])
                        rev_close_price = round(float(rev_row['Close']), 2)
                        sig_id = f"ha16_green_{clean_name}_{trigger_time_str}"

                        if not any(item.get('id') == sig_id for item in daily_data_history):
                            daily_data_history.insert(0, {
                                "id": sig_id,
                                "time": trigger_time_str,
                                "symbol": clean_name,
                                "price": rev_close_price,
                                "signal": f"<span style='color:green;font-weight:bold;'>1ST GREEN HA AFTER {streak_count} RED HA (1h)</span>",
                                "source": "ha_16_red_scanner"
                            })
                            new_signals_count += 1
            except Exception:
                continue

    # -------------------------------------------------------------------------
    # SORTING LOGIC: Today's items first, then older ones
    # -------------------------------------------------------------------------
    today_items = [item for item in daily_data_history if item.get('time', '').startswith(today_str)]
    older_items = [item for item in daily_data_history if not item.get('time', '').startswith(today_str)]

    today_items.sort(key=lambda x: x.get('time', ''), reverse=True)
    older_items.sort(key=lambda x: x.get('time', ''), reverse=True)

    daily_data_history = today_items + older_items

    while len(daily_data_history) > 600:
        daily_data_history.pop()

    return jsonify({"status": "Scan Complete", "signals_added": new_signals_count})


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=10000)
