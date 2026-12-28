import json
import os
import urllib.parse
import urllib.request

TWELVE_DATA_API_KEY = os.environ.get("TWELVE_DATA_API_KEY", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()


def obtener_precio_xauusd():
    if not TWELVE_DATA_API_KEY:
        raise ValueError("Falta TWELVE_DATA_API_KEY")
    url = (
        "https://api.twelvedata.com/price?symbol=XAU/USD&apikey="
        + urllib.parse.quote(TWELVE_DATA_API_KEY)
    )
    with urllib.request.urlopen(url, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "price" not in data:
        raise RuntimeError(f"Respuesta inesperada de Twelve Data: {data}")
    return float(data["price"])


def enviar_telegram(mensaje):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise ValueError("Faltan TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID")
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode(
        {"chat_id": TELEGRAM_CHAT_ID, "text": mensaje}
    ).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def cargar_senales():
    try:
        with open("signals.json", "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def guardar_senales(data):
    with open("signals.json", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def main():
    precio = obtener_precio_xauusd()
    senales = cargar_senales()
    ultimo = senales[-1]["price"] if senales else None

    if ultimo is None or abs(precio - ultimo) >= 5.0:
        senales.append({"symbol": "XAU/USD", "price": precio})
        guardar_senales(senales)
        enviar_telegram(f"XAU/USD: {precio:.2f}")
        print(f"Alerta enviada: {precio:.2f}")
    else:
        print(f"Sin cambio relevante: {precio:.2f}")


if __name__ == "__main__":
    main()
