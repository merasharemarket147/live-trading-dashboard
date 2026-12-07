from flask import Flask, render_template, jsonify
import requests

app = Flask(__name__)

GITHUB_RAW_JSON_URL = "https://raw.githubusercontent.com/merasharemarket147/live-trading-dashboard/main/data.json"


@app.route('/')
def home():
    return render_template('index.html')


@app.route('/api/data')
def get_data():
    try:
        res = requests.get(GITHUB_RAW_JSON_URL, timeout=10)
        if res.status_code == 200:
            return jsonify(res.json())
    except Exception:
        pass
    return jsonify([])


@app.route('/trigger-scanner')
def run_scanner():
    return jsonify({
        "status": "Scan runs via GitHub Actions! Refreshing table...",
        "signals_added": 0
    })


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=10000)
