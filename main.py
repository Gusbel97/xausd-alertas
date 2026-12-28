import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

TWELVE_DATA_API_KEY = os.environ.get("TWELVE_DATA_API_KEY", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
STATE_FILE = "signal.json"
TZ_QUITO = timezone(timedelta(hours=-5))


def mercado_abierto_quito(now_quito: datetime) -> bool:
    wd = now_quito.weekday()  # 0=lun ... 4=vie, 5=sáb, 6=dom
    hora = now_quito.hour + now_quito.minute / 60.0
    if wd == 5:  # Sábado cerrado todo el día
        return False
    if wd == 6:  # Domingo abre a las 17:00 UTC-5
        return hora >= 17.0
    if wd == 4:  # Viernes cierra a las 17:00 UTC-5
        return hora < 17.0
    return True


def obtener_precio_xauusd() -> float:
    if not TWELVE_DATA_API_KEY:
        raise ValueError("Falta TWELVE_DATA_API_KEY")
    symbol = urllib.parse.quote("XAU/USD")
    key = urllib.parse.quote(TWELVE_DATA_API_KEY)
    url = f"https://api.twelvedata.com/price?symbol={symbol}&apikey={key}"
    with urllib.request.urlopen(url, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "price" not in data:
        raise RuntimeError(f"Respuesta inesperada de Twelve Data: {data}")
    return float(data["price"])


def enviar_telegram(mensaje: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise ValueError("Faltan TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID")
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": mensaje,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(req, timeout=20) as resp:
        resp.read()


def cargar_estado() -> dict:
    if not os.path.exists(STATE_FILE):
        return {}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
        if isinstance(data, list) and data and isinstance(data[-1], dict):
            return data[-1]
        return {}
    except Exception:
        return {}


def guardar_estado(estado: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(estado, f, indent=2)


def main() -> None:
    now_quito = datetime.now(TZ_QUITO)
    if not mercado_abierto_quito(now_quito):
        print("Mercado cerrado (horario UTC-5). Sin envío.")
        return

    precio = obtener_precio_xauusd()
    estado = cargar_estado()
    ultimo_precio = estado.get("last_price")
    ultimo_envio = estado.get("last_sent_quito")

    # Evita repetir si el precio varió menos de 1.0 USD respecto al último envío
    if ultimo_precio is not None and abs(precio - float(ultimo_precio)) < 1.0:
        print(f"Sin cambio relevante ({precio}). Último envío: {ultimo_envio}")
        return

    direccion = "SUBIDA" if (ultimo_precio is None or precio >= float(ultimo_precio)) else "BAJADA"
    msg = (
        f"XAUUSD ({direccion})\n"
        f"Precio: {precio:.2f}\n"
        f"Hora Quito (UTC-5): {now_quito.strftime('%Y-%m-%d %H:%M')}"
    )
    enviar_telegram(msg)

    guardar_estado({
        "symbol": "XAU/USD",
        "direction": direccion,
        "last_price": precio,
        "last_sent_quito": now_quito.isoformat(),
    })
    print(f"Alerta enviada: {msg}")


if __name__ == "__main__":
    main()
