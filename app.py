import json
import sqlite3
import urllib.request
from datetime import datetime, timedelta
from flask import Flask, jsonify, render_template, request

app = Flask(__name__)
DB_NAME = "bank.db"


def get_db():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn


def fetch_moex_data(ticker, asset_type):
    """Тянет реальную цену и историю торгов за 15 дней с Мосбиржи (MOEX ISS API)."""
    if asset_type == "stock":
        market, board = "shares", "TQBR"
    else:
        market, board = "bonds", "TQOB"

    # 1. Текущая (или последняя) цена
    url_now = (
        f"https://iss.moex.com/iss/engines/stock/markets/{market}/boards/{board}"
        f"/securities/{ticker}.json?iss.meta=off&iss.only=securities,marketdata"
    )
    # 2. История за последние 30 дней для графика
    date_from = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
    url_hist = (
        f"https://iss.moex.com/iss/history/engines/stock/markets/{market}/boards/{board}"
        f"/securities/{ticker}.json?from={date_from}&iss.meta=off&iss.only=history"
    )

    try:
        req_now = urllib.request.Request(url_now, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req_now, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        md_cols = data["marketdata"]["columns"]
        md_row = data["marketdata"]["data"][0] if data["marketdata"]["data"] else []
        md = dict(zip(md_cols, md_row))

        sec_cols = data["securities"]["columns"]
        sec_row = data["securities"]["data"][0] if data["securities"]["data"] else []
        sec = dict(zip(sec_cols, sec_row))

        face_value = float(sec.get("FACEVALUE") or 1000.0)
        raw_price = md.get("LAST") or md.get("LCURRENTPRICE") or sec.get("PREVPRICE")
        change_pct = md.get("LASTTOPREVPRICE") or 0.0

        if raw_price is None:
            return None, None, None

        if asset_type == "bond":
            price = round((float(raw_price) / 100.0) * face_value, 2)
        else:
            price = round(float(raw_price), 2)

        # Тянем историю для графика
        history = []
        try:
            req_hist = urllib.request.Request(url_hist, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req_hist, timeout=5) as resp_h:
                h_data = json.loads(resp_h.read().decode("utf-8"))

            h_cols = h_data["history"]["columns"]
            for row in h_data["history"]["data"]:
                r = dict(zip(h_cols, row))
                val = r.get("CLOSE") or r.get("LEGALCLOSEPRICE")
                if val is not None:
                    if asset_type == "bond":
                        history.append(round((float(val) / 100.0) * face_value, 2))
                    else:
                        history.append(round(float(val), 2))
        except Exception:
            pass

        if history:
            history = history[-15:]
            # Если биржа закрыта и change_pct == 0, считаем изменение по последним двум дням
            if change_pct == 0.0 and len(history) >= 2 and history[-2] != 0:
                change_pct = ((history[-1] - history[-2]) / history[-2]) * 100
        else:
            history = None

        return price, round(float(change_pct), 2), history
    except Exception:
        return None, None, None


def init_db():
    conn = get_db()
    cur = conn.cursor()

    cur.executescript("""
        CREATE TABLE IF NOT EXISTS account (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            balance REAL NOT NULL DEFAULT 100000.0
        );

        CREATE TABLE IF NOT EXISTS assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticker TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            asset_type TEXT NOT NULL, -- 'stock' или 'bond'
            price REAL NOT NULL,
            change_pct REAL NOT NULL DEFAULT 0.0,
            coupon_yield REAL,        -- только для облигаций (%)
            maturity_date TEXT,       -- только для облигаций
            history TEXT NOT NULL     -- JSON-массив цен для графика
        );

        CREATE TABLE IF NOT EXISTS portfolio (
            asset_id INTEGER PRIMARY KEY,
            quantity INTEGER NOT NULL,
            avg_price REAL NOT NULL,
            FOREIGN KEY (asset_id) REFERENCES assets(id)
        );

        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action TEXT NOT NULL,     -- 'BUY', 'SELL', 'DEPOSIT'
            ticker TEXT,
            quantity INTEGER,
            price REAL,
            total REAL NOT NULL,
            created_at TEXT NOT NULL
        );
    """)

    cur.execute("INSERT OR IGNORE INTO account (id, balance) VALUES (1, 100000.0)")

    count = cur.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    if count == 0:
        # Все тикеры — реальные с Московской биржи (TQBR и TQOB)
        seed_assets = [
            # Акции
            ("SBER", "Сбербанк", "stock", 265.50, 0.0, None, None, [260, 262, 265.5]),
            ("YDEX", "Яндекс", "stock", 3980.0, 0.0, None, None, [3950, 3970, 3980]),
            ("LKOH", "Лукойл", "stock", 6950.0, 0.0, None, None, [6900, 6920, 6950]),
            ("T", "Т-Технологии", "stock", 2680.0, 0.0, None, None, [2640, 2660, 2680]),
            ("GAZP", "Газпром", "stock", 132.40, 0.0, None, None, [130, 131, 132.4]),
            # Реальные ОФЗ (облигации федерального займа)
            ("SU26238RMFS4", "ОФЗ 26238", "bond", 540.0, 0.0, 7.1, "2041-05-15", [538, 539, 540]),
            ("SU26243RMFS4", "ОФЗ 26243", "bond", 675.0, 0.0, 9.8, "2038-05-19", [674, 675, 675]),
            ("SU26240RMFS0", "ОФЗ 26240", "bond", 585.0, 0.0, 7.0, "2036-07-30", [584, 584.5, 585]),
            ("SU26241RMFS8", "ОФЗ 26241", "bond", 730.0, 0.0, 9.5, "2032-11-17", [728, 729, 730]),
        ]
        for ticker, name, a_type, price, chg, coup, mat, hist in seed_assets:
            cur.execute(
                """INSERT INTO assets (ticker, name, asset_type, price, change_pct, coupon_yield, maturity_date, history)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (ticker, name, a_type, price, chg, coup, mat, json.dumps(hist)),
            )

    conn.commit()
    conn.close()


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/state")
def get_state():
    conn = get_db()
    balance = conn.execute("SELECT balance FROM account WHERE id = 1").fetchone()["balance"]

    assets_rows = conn.execute("SELECT * FROM assets").fetchall()
    assets = []
    for row in assets_rows:
        item = dict(row)
        item["history"] = json.loads(item["history"])
        assets.append(item)

    portfolio_rows = conn.execute("""
        SELECT p.asset_id, p.quantity, p.avg_price,
               a.ticker, a.name, a.asset_type, a.price AS current_price
        FROM portfolio p
        JOIN assets a ON p.asset_id = a.id
    """).fetchall()

    portfolio = []
    portfolio_value = 0.0
    for row in portfolio_rows:
        p = dict(row)
        current_total = round(p["quantity"] * p["current_price"], 2)
        invested = round(p["quantity"] * p["avg_price"], 2)
        p["current_total"] = current_total
        p["profit"] = round(current_total - invested, 2)
        p["profit_pct"] = round(((p["current_price"] - p["avg_price"]) / p["avg_price"]) * 100, 2)
        portfolio_value += current_total
        portfolio.append(p)

    tx_rows = conn.execute(
        "SELECT * FROM transactions ORDER BY id DESC LIMIT 25"
    ).fetchall()
    transactions = [dict(r) for r in tx_rows]

    conn.close()
    return jsonify({
        "balance": round(balance, 2),
        "portfolio_value": round(portfolio_value, 2),
        "total_capital": round(balance + portfolio_value, 2),
        "assets": assets,
        "portfolio": portfolio,
        "transactions": transactions,
    })


@app.route("/api/deposit", methods=["POST"])
def deposit():
    data = request.get_json() or {}
    try:
        amount = float(data.get("amount", 0))
    except (ValueError, TypeError):
        return jsonify({"error": "Введи нормальное число"}), 400

    if amount <= 0 or amount > 10_000_000:
        return jsonify({"error": "Нормальную сумму введи, от 1 до 10 000 000 ₽"}), 400

    conn = get_db()
    conn.execute("UPDATE account SET balance = balance + ? WHERE id = 1", (amount,))
    conn.execute(
        "INSERT INTO transactions (action, ticker, quantity, price, total, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("DEPOSIT", "RUB", None, None, round(amount, 2), datetime.now().strftime("%H:%M:%S")),
    )
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})


@app.route("/api/trade", methods=["POST"])
def trade():
    data = request.get_json() or {}
    asset_id = data.get("asset_id")
    action = data.get("action")
    try:
        qty = int(data.get("quantity", 0))
    except (ValueError, TypeError):
        return jsonify({"error": "Количество должно быть целым числом"}), 400

    if qty <= 0:
        return jsonify({"error": "Количество должно быть больше нуля"}), 400

    conn = get_db()
    asset = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if not asset:
        conn.close()
        return jsonify({"error": "Бумага не найдена"}), 404

    balance = conn.execute("SELECT balance FROM account WHERE id = 1").fetchone()["balance"]
    total = round(asset["price"] * qty, 2)
    pos = conn.execute("SELECT * FROM portfolio WHERE asset_id = ?", (asset_id,)).fetchone()

    if action == "buy":
        if balance < total:
            conn.close()
            return jsonify({"error": f"Не хватает бабок. Нужно {total:.2f} ₽"}), 400

        conn.execute("UPDATE account SET balance = balance - ? WHERE id = 1", (total,))
        if pos:
            new_qty = pos["quantity"] + qty
            new_avg = ((pos["quantity"] * pos["avg_price"]) + total) / new_qty
            conn.execute(
                "UPDATE portfolio SET quantity = ?, avg_price = ? WHERE asset_id = ?",
                (new_qty, round(new_avg, 2), asset_id),
            )
        else:
            conn.execute(
                "INSERT INTO portfolio (asset_id, quantity, avg_price) VALUES (?, ?, ?)",
                (asset_id, qty, asset["price"]),
            )

        conn.execute(
            "INSERT INTO transactions (action, ticker, quantity, price, total, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("BUY", asset["ticker"], qty, asset["price"], total, datetime.now().strftime("%H:%M:%S")),
        )

    elif action == "sell":
        if not pos or pos["quantity"] < qty:
            conn.close()
            return jsonify({"error": "У тебя столько бумаг нет в портфеле"}), 400

        conn.execute("UPDATE account SET balance = balance + ? WHERE id = 1", (total,))
        new_qty = pos["quantity"] - qty
        if new_qty == 0:
            conn.execute("DELETE FROM portfolio WHERE asset_id = ?", (asset_id,))
        else:
            conn.execute("UPDATE portfolio SET quantity = ? WHERE asset_id = ?", (new_qty, asset_id))

        conn.execute(
            "INSERT INTO transactions (action, ticker, quantity, price, total, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("SELL", asset["ticker"], qty, asset["price"], total, datetime.now().strftime("%H:%M:%S")),
        )
    else:
        conn.close()
        return jsonify({"error": "Неизвестное действие"}), 400

    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})


@app.route("/api/market/tick", methods=["POST"])
def market_tick():
    """Тянет реальные котировки и графики с Мосбиржи."""
    conn = get_db()
    assets = conn.execute("SELECT * FROM assets").fetchall()
    updated = 0

    for a in assets:
        real_price, real_chg, real_hist = fetch_moex_data(a["ticker"], a["asset_type"])
        if real_price is not None:
            if real_hist:
                history = real_hist
            else:
                history = json.loads(a["history"])
                history.append(real_price)
                history = history[-15:]

            conn.execute(
                "UPDATE assets SET price = ?, change_pct = ?, history = ? WHERE id = ?",
                (real_price, real_chg, json.dumps(history), a["id"]),
            )
            updated += 1

    conn.commit()
    conn.close()
    return jsonify({"status": "ok", "updated": updated})

@app.route("/api/cheat/sber", methods=["POST"])
def cheat_sber():
    """Мод 'Владелец Сбера': выдаёт 99% всех акций Сбербанка."""
    conn = get_db()
    sber = conn.execute("SELECT * FROM assets WHERE ticker = 'SBER'").fetchone()
    if not sber:
        conn.close()
        return jsonify({"error": "Сбер не найден в базе"}), 404

    qty = 21_371_000_000  # ~99% от 21.58 млрд обыкновенных акций Сбера
    total = round(sber["price"] * qty, 2)

    pos = conn.execute("SELECT * FROM portfolio WHERE asset_id = ?", (sber["id"],)).fetchone()
    if pos:
        conn.execute(
            "UPDATE portfolio SET quantity = ?, avg_price = ? WHERE asset_id = ?",
            (qty, sber["price"], sber["id"]),
        )
    else:
        conn.execute(
            "INSERT INTO portfolio (asset_id, quantity, avg_price) VALUES (?, ?, ?)",
            (sber["id"], qty, sber["price"]),
        )

    conn.execute(
        "INSERT INTO transactions (action, ticker, quantity, price, total, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("BUY", "SBER", qty, sber["price"], total, datetime.now().strftime("%H:%M:%S")),
    )
    conn.commit()
    conn.close()
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
