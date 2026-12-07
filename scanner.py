import yfinance as yf
import pandas as pd
import pytz
import os
import json
import time
from datetime import datetime
import warnings

warnings.filterwarnings('ignore')
tz = pytz.timezone('Asia/Kolkata')

def calculate_rsi_tv(series, period=14):
    delta = series.diff()
    gain = (delta.where(delta > 0, 0)).copy()
    loss = (-delta.where(delta < 0, 0)).copy()
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))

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

def run_full_scan():
    watchlist_file = "watchlist.csv"
    data_file = "data.json"
    today_str = datetime.now(tz).strftime("%Y-%m-%d")
    today_filter_date = datetime.now(tz).date()

    history = []
    if os.path.exists(data_file):
        try:
            with open(data_file, "r") as f:
                history = json.load(f)
        except Exception:
            history = []

    stocks_list = []
    if os.path.exists(watchlist_file):
        df_w = pd.read_csv(watchlist_file)
        if 'Symbol' in df_w.columns:
            stocks_list = [str(s).strip() for s in df_w['Symbol'].dropna().tolist() if str(s).strip()]

    if not stocks_list:
        return

    chunk_size = 30
    for i in range(0, len(stocks_list), chunk_size):
        chunk = stocks_list[i:i + chunk_size]
        try:
            batch_15m = yf.download(chunk, period="5d", interval="15m", group_by="ticker", threads=False, progress=False)
            time.sleep(1.5)
            batch_1h_3mo = yf.download(chunk, period="3mo", interval="1h", group_by="ticker", threads=False, progress=False)
            time.sleep(1.5)
        except Exception:
            continue

        for symbol in chunk:
            clean_name = symbol.replace(".NS", "")
            
            # 1. 15m Wick Reversal
            try:
                df_15m = extract_symbol_df(batch_15m, symbol)
                if not df_15m.empty:
                    t_col = 'Datetime' if 'Datetime' in df_15m.columns else df_15m.columns[0]
                    df_15m[t_col] = pd.to_datetime(df_15m[t_col])
                    df_15m[t_col] = df_15m[t_col].dt.tz_localize('UTC').dt.tz_convert('Asia/Kolkata') if df_15m[t_col].dt.tz is None else df_15m[t_col].dt.tz_convert('Asia/Kolkata')
                    today_15m = df_15m[df_15m[t_col].dt.date == today_filter_date].copy()

                    if not today_15m.empty and float(today_15m['Close'].iloc[-1]) >= 100:
                        today_15m['Max_OC'] = today_15m[['Open', 'Close']].max(axis=1)
                        today_15m['Min_OC'] = today_15m[['Open', 'Close']].min(axis=1)
                        today_15m['Upper_Pct'] = ((today_15m['High'] - today_15m['Max_OC']) / today_15m['Close']) * 100
                        today_15m['Lower_Pct'] = ((today_15m['Min_OC'] - today_15m['Low']) / today_15m['Close']) * 100

                        for _, row in today_15m[today_15m['Lower_Pct'] >= 1.0].iterrows():
                            t_str = row[t_col].strftime("%Y-%m-%d %H:%M")
                            sig_id = f"15m_{clean_name}_{t_str}_BUY_WICK"
                            if not any(x.get('id') == sig_id for x in history):
                                history.insert(0, {"id": sig_id, "time": t_str, "symbol": clean_name, "price": round(float(row['Close']), 2), "signal": f"<span style='color:green;font-weight:bold;'>BUY 15m (Low Wick {round(float(row['Lower_Pct']), 2)}%)</span>", "source": "scanner_15m_wick"})

                        for _, row in today_15m[today_15m['Upper_Pct'] >= 1.0].iterrows():
                            t_str = row[t_col].strftime("%Y-%m-%d %H:%M")
                            sig_id = f"15m_{clean_name}_{t_str}_SELL_WICK"
                            if not any(x.get('id') == sig_id for x in history):
                                history.insert(0, {"id": sig_id, "time": t_str, "symbol": clean_name, "price": round(float(row['Close']), 2), "signal": f"<span style='color:red;font-weight:bold;'>SELL 15m (Up Wick {round(float(row['Upper_Pct']), 2)}%)</span>", "source": "scanner_15m_wick"})
            except Exception:
                pass

            # 2, 3, 4. 1h Scanners
            try:
                df_base = extract_symbol_df(batch_1h_3mo, symbol)
                if df_base.empty or len(df_base) < 60:
                    continue
                t_col = 'Datetime' if 'Datetime' in df_base.columns else df_base.columns[0]
                df_base[t_col] = pd.to_datetime(df_base[t_col])
                df_base[t_col] = df_base[t_col].dt.tz_localize('UTC').dt.tz_convert('Asia/Kolkata') if df_base[t_col].dt.tz is None else df_base[t_col].dt.tz_convert('Asia/Kolkata')
                df_base['Just_Date'] = df_base[t_col].dt.date
                last_5_dates = sorted(df_base['Just_Date'].unique())[-5:]
                curr_price = round(float(df_base['Close'].iloc[-1]), 2)

                # Scanner 2: 1h Wick
                today_1h = df_base[df_base['Just_Date'] == today_filter_date].copy()
                if not today_1h.empty and curr_price >= 100:
                    today_1h['Max_OC'] = today_1h[['Open', 'Close']].max(axis=1)
                    today_1h['Min_OC'] = today_1h[['Open', 'Close']].min(axis=1)
                    today_1h['Upper_Pct'] = ((today_1h['High'] - today_1h['Max_OC']) / today_1h['Close']) * 100
                    today_1h['Lower_Pct'] = ((today_1h['Min_OC'] - today_1h['Low']) / today_1h['Close']) * 100

                    for _, row in today_1h[today_1h['Lower_Pct'] >= 1.5].iterrows():
                        c_time = row[t_col].strftime("%Y-%m-%d %H:%M")
                        sig_id = f"1h_{clean_name}_{c_time}_BUY"
                        if not any(x.get('id') == sig_id for x in history):
                            history.insert(0, {"id": sig_id, "time": c_time, "symbol": clean_name, "price": round(float(row['Close']), 2), "signal": f"<span style='color:green;font-weight:bold;'>BUY (1h Lower Wick {round(float(row['Lower_Pct']), 2)}%)</span>", "source": "hourly_wick_scanner"})

                    for _, row in today_1h[today_1h['Upper_Pct'] >= 1.5].iterrows():
                        c_time = row[t_col].strftime("%Y-%m-%d %H:%M")
                        sig_id = f"1h_{clean_name}_{c_time}_SELL"
                        if not any(x.get('id') == sig_id for x in history):
                            history.insert(0, {"id": sig_id, "time": c_time, "symbol": clean_name, "price": round(float(row['Close']), 2), "signal": f"<span style='color:red;font-weight:bold;'>SELL (1h Upper Wick {round(float(row['Upper_Pct']), 2)}%)</span>", "source": "hourly_wick_scanner"})

                # Scanner 3: Hourly RSI (Last 5 Days)
                df_base['RSI'] = calculate_rsi_tv(df_base['Close'], 14)
                last_5_df = df_base[df_base['Just_Date'].isin(last_5_dates)]
                
                os_df = last_5_df[last_5_df['RSI'] <= 20.0]
                if not os_df.empty:
                    low_row = os_df.loc[os_df['RSI'].idxmin()]
                    t_str = low_row[t_col].strftime("%Y-%m-%d %H:%M")
                    sig_id = f"rsi_os_{clean_name}_{t_str}"
                    if not any(x.get('id') == sig_id for x in history):
                        history.insert(0, {"id": sig_id, "time": t_str, "symbol": clean_name, "price": curr_price, "signal": f"<span style='color:green;font-weight:bold;'>OVERSOLD (&lt;= 20) | RSI: {round(float(low_row['RSI']), 2)}</span>", "source": "rsi_hourly_scanner"})

                ob_df = last_5_df[last_5_df['RSI'] >= 80.0]
                if not ob_df.empty:
                    high_row = ob_df.loc[ob_df['RSI'].idxmax()]
                    t_str = high_row[t_col].strftime("%Y-%m-%d %H:%M")
                    sig_id = f"rsi_ob_{clean_name}_{t_str}"
                    if not any(x.get('id') == sig_id for x in history):
                        history.insert(0, {"id": sig_id, "time": t_str, "symbol": clean_name, "price": curr_price, "signal": f"<span style='color:red;font-weight:bold;'>OVERBOUGHT (&gt;= 80) | RSI: {round(float(high_row['RSI']), 2)}</span>", "source": "rsi_hourly_scanner"})

                # Scanner 4: Heikin Ashi >= 16 Red -> 1st Green (Last 5 Days)
                ha_open = [(float(df_base['Open'].iloc[0]) + float(df_base['Close'].iloc[0])) / 2]
                ha_close = [(float(df_base['Open'].iloc[0]) + float(df_base['High'].iloc[0]) + float(df_base['Low'].iloc[0]) + float(df_base['Close'].iloc[0])) / 4]
                for idx in range(1, len(df_base)):
                    hc = (float(df_base['Open'].iloc[idx]) + float(df_base['High'].iloc[idx]) + float(df_base['Low'].iloc[idx]) + float(df_base['Close'].iloc[idx])) / 4
                    ho = (ha_open[idx - 1] + ha_close[idx - 1]) / 2
                    ha_open.append(ho)
                    ha_close.append(hc)

                df_base['HA_Red'] = pd.Series(ha_close) < pd.Series(ha_open)
                df_base['HA_Green'] = pd.Series(ha_close) > pd.Series(ha_open)

                streak = 0
                prev_streaks = []
                for is_red in df_base['HA_Red']:
                    prev_streaks.append(streak)
                    streak = streak + 1 if is_red else 0

                df_base['Prev_Red'] = prev_streaks
                rev_rows = df_base[(df_base['Just_Date'].isin(last_5_dates)) & (df_base['Prev_Red'] >= 16) & (df_base['HA_Green'])]
                for _, r_row in rev_rows.iterrows():
                    t_str = r_row[t_col].strftime("%Y-%m-%d %H:%M")
                    sig_id = f"ha16_green_{clean_name}_{t_str}"
                    if not any(x.get('id') == sig_id for x in history):
                        history.insert(0, {"id": sig_id, "time": t_str, "symbol": clean_name, "price": round(float(r_row['Close']), 2), "signal": f"<span style='color:green;font-weight:bold;'>1ST GREEN HA AFTER {int(r_row['Prev_Red'])} RED HA (1h)</span>", "source": "ha_16_red_scanner"})
            except Exception:
                pass

    today_items = sorted([x for x in history if x.get('time', '').startswith(today_str)], key=lambda x: x.get('time', ''), reverse=True)
    older_items = sorted([x for x in history if not x.get('time', '').startswith(today_str)], key=lambda x: x.get('time', ''), reverse=True)
    final_history = (today_items + older_items)[:600]

    with open(data_file, "w") as f:
        json.dump(final_history, f, indent=2)

if __name__ == '__main__':
    run_full_scan()
