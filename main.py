import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

TWELVE_DATA_API_KEY = os.environ.get("TWELVE_DATA_API_KEY", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

STATE_FILE = "signal.json"
SYMBOL = "XAU/USD"
INTERVAL_ENTRY = "10min"  # Cambia a "5min" si prefieres 5 minutos
INTERVAL_HTF = "1h"
OUTPUTSIZE_ENTRY = 2500
OUTPUTSIZE_HTF = 2500
RR_RATIO = 2.0
ATR_MULT = 1.5
TZ_QUITO = timezone(timedelta(hours=-5))


def mercado_abierto_quito(now_quito: datetime) -> bool:
    wd = now_quito.weekday()  # 0=lun ... 4=vie, 5=sáb, 6=dom
    hora = now_quito.hour + now_quito.minute / 60.0
    if wd == 5:
        return False
    if wd == 6:
        return hora >= 17.0
    if wd == 4:
        return hora < 17.0
    return True


def obtener_velas(interval: str, outputsize: int, retries: int = 3) -> list[dict]:
    if not TWELVE_DATA_API_KEY:
        raise ValueError("Falta TWELVE_DATA_API_KEY")
    params = urllib.parse.urlencode({
        "symbol": SYMBOL,
        "interval": interval,
        "outputsize": outputsize,
        "apikey": TWELVE_DATA_API_KEY,
    })
    url = f"https://api.twelvedata.com/time_series?{params}"

    for intento in range(1, retries + 1):
        with urllib.request.urlopen(url, timeout=45) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if "values" in data and isinstance(data["values"], list):
            values = list(reversed(data["values"]))
            return [
                {
                    "datetime": v["datetime"],
                    "open": float(v["open"]),
                    "high": float(v["high"]),
                    "low": float(v["low"]),
                    "close": float(v["close"]),
                }
                for v in values
            ]
        msg = str(data.get("message", "")).lower()
        if data.get("code") == 429 or "limit" in msg:
            if intento < retries:
                time.sleep(15 * intento)
                continue
        raise RuntimeError(f"Respuesta inesperada de Twelve Data ({interval}): {data}")

    raise RuntimeError(f"No se pudieron obtener velas para {interval}")


def calcular_atr(velas: list[dict], periodo: int = 14) -> float:
    trs = []
    for i in range(1, len(velas)):
        h = velas[i]["high"]
        l = velas[i]["low"]
        pc = velas[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if not trs:
        return 0.0
    if len(trs) < periodo:
        return sum(trs) / len(trs)
    return sum(trs[-periodo:]) / periodo


def estructura_mercado(velas: list[dict]) -> str:
    swing_highs = []
    swing_lows = []
    n = len(velas)
    for i in range(2, n - 2):
        if velas[i]["high"] > velas[i - 1]["high"] and velas[i]["high"] > velas[i + 1]["high"]:
            swing_highs.append(velas[i]["high"])
        if velas[i]["low"] < velas[i - 1]["low"] and velas[i]["low"] < velas[i + 1]["low"]:
            swing_lows.append(velas[i]["low"])
    if len(swing_highs) >= 2 and len(swing_lows) >= 2:
        if swing_highs[-1] > swing_highs[-2] and swing_lows[-1] > swing_lows[-2]:
            return "ALCISTA"
        if swing_highs[-1] < swing_highs[-2] and swing_lows[-1] < swing_lows[-2]:
            return "BAJISTA"
    return "RANGO"


def zonas_1h(velas: list[dict], lookback: int = 1200) -> tuple[list[dict], list[dict]]:
    n = len(velas)
    start = max(2, n - lookback)
    atr = calcular_atr(velas, 14)
    cuerpo_impulso = max(atr * 1.25, 0.5)

    oferta = []
    demanda = []

    for i in range(start, n - 2):
        v = velas[i]
        c_prev = velas[i - 1]["close"]
        c_curr = v["close"]
        c_next = velas[i + 1]["close"]

        if c_curr > c_prev and c_curr > c_next:
            if not any(velas[j]["close"] > v["high"] for j in range(i + 1, n - 1)):
                oferta.append({"low": min(v["open"], v["close"]), "high": v["high"], "kind": "MSNR-A"})

        if c_curr < c_prev and c_curr < c_next:
            if not any(velas[j]["close"] < v["low"] for j in range(i + 1, n - 1)):
                demanda.append({"low": v["low"], "high": max(v["open"], v["close"]), "kind": "MSNR-V"})

        if (velas[i + 1]["open"] - velas[i + 1]["close"]) >= cuerpo_impulso and v["close"] >= v["open"]:
            if not any(velas[j]["high"] > v["high"] for j in range(i + 2, n - 1)):
                oferta.append({"low": min(v["open"], v["close"]), "high": v["high"], "kind": "OD-OF"})

        if (velas[i + 1]["close"] - velas[i + 1]["open"]) >= cuerpo_impulso and v["close"] <= v["open"]:
            if not any(velas[j]["low"] < v["low"] for j in range(i + 2, n - 1)):
                demanda.append({"low": v["low"], "high": max(v["open"], v["close"]), "kind": "OD-DEM"})

    return oferta[-35:], demanda[-35:]


def buscar_zona(precio_low: float, precio_high: float, zonas: list[dict], margen: float) -> dict | None:
    candidatas = [
        z for z in zonas
        if precio_high >= (z["low"] - margen) and precio_low <= (z["high"] + margen)
    ]
    if not candidatas:
        return None
    centro_vela = (precio_low + precio_high) / 2
    candidatas.sort(key=lambda z: abs(((z["low"] + z["high"]) / 2) - centro_vela))
    return candidatas[0]


def evaluar_senal(velas_1h: list[dict], velas_entry: list[dict]) -> dict | None:
    if len(velas_entry) < 60 or len(velas_1h) < 30:
        return None

    est_1h = estructura_mercado(velas_1h[:-1])
    of_1h, dem_1h = zonas_1h(velas_1h[:-1], lookback=1200)

    v = velas_entry[-2]
    atr_entry = calcular_atr(velas_entry[:-1], 14)
    atr_1h = calcular_atr(velas_1h[:-1], 14)
    if atr_entry <= 0:
        return None

    cuerpo = abs(v["close"] - v["open"])
    mecha_inf = min(v["open"], v["close"]) - v["low"]
    mecha_sup = v["high"] - max(v["open"], v["close"])
    entrada = v["close"]
    margen = max(atr_1h * 0.35, atr_entry * 0.9)

    if est_1h != "BAJISTA" and v["close"] > v["open"] and mecha_inf > cuerpo:
        zona = buscar_zona(v["low"], v["high"], dem_1h, margen)
        if zona:
            sl = min(v["low"], zona["low"]) - atr_entry * ATR_MULT
            riesgo = entrada - sl
            if riesgo > 0:
                tp = entrada + riesgo * RR_RATIO
                return {
                    "direction": "COMPRA",
                    "zone": f"1H {zona['kind']} ({zona['low']:.2f}-{zona['high']:.2f})",
                    "entry": round(entrada, 2),
                    "sl": round(sl, 2),
                    "tp": round(tp, 2),
                    "rr": RR_RATIO,
                    "atr": round(atr_entry, 2),
                    "context": f"1H:{est_1h}",
                    "candle_time": v["datetime"],
                    "entry_id": f"COMPRA|{INTERVAL_ENTRY}|{v['datetime']}|{round(zona['low'], 1)}",
                }

    if est_1h != "ALCISTA" and v["close"] < v["open"] and mecha_sup > cuerpo:
        zona = buscar_zona(v["low"], v["high"], of_1h, margen)
        if zona:
            sl = max(v["high"], zona["high"]) + atr_entry * ATR_MULT
            riesgo = sl - entrada
            if riesgo > 0:
                tp = entrada - riesgo * RR_RATIO
                return {
                    "direction": "VENTA",
                    "zone": f"1H {zona['kind']} ({zona['low']:.2f}-{zona['high']:.2f})",
                    "entry": round(entrada, 2),
                    "sl": round(sl, 2),
                    "tp": round(tp, 2),
                    "rr": RR_RATIO,
                    "atr": round(atr_entry, 2),
                    "context": f"1H:{est_1h}",
                    "candle_time": v["datetime"],
                    "entry_id": f"VENTA|{INTERVAL_ENTRY}|{v['datetime']}|{round(zona['high'], 1)}",
                }

    return None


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

    velas_1h = obtener_velas(INTERVAL_HTF, OUTPUTSIZE_HTF)
    time.sleep(10)
    velas_entry = obtener_velas(INTERVAL_ENTRY, OUTPUTSIZE_ENTRY)

    print(f"Velas cargadas -> 1H:{len(velas_1h)} {INTERVAL_ENTRY}:{len(velas_entry)}")

    senal = evaluar_senal(velas_1h, velas_entry)
    if not senal:
        print(f"Sin setup válido en {INTERVAL_ENTRY}. Última vela: {velas_entry[-2]['datetime']}")
        return

    estado = cargar_estado()
    if estado.get("entry_id") == senal["entry_id"]:
        print(f"Entrada duplicada omitida: {senal['entry_id']}")
        return

    msg = (
        f"🚨 XAUUSD — {senal['direction']} ({INTERVAL_ENTRY})\n"
        f"Entrada: {senal['entry']:.2f}\n"
        f"SL: {senal['sl']:.2f}\n"
        f"TP: {senal['tp']:.2f} (R:R 1:{senal['rr']:.1f})\n"
        f"Zona: {senal['zone']}\n"
        f"Contexto: {senal['context']}\n"
        f"ATR({INTERVAL_ENTRY}): {senal['atr']:.2f}\n"
        f"Hora Quito (UTC-5): {now_quito.strftime('%Y-%m-%d %H:%M')}"
    )
    enviar_telegram(msg)

    guardar_estado({
        "symbol": SYMBOL,
        "timeframe": f"{INTERVAL_ENTRY}_con_1h",
        "direction": senal["direction"],
        "entry": senal["entry"],
        "sl": senal["sl"],
        "tp": senal["tp"],
        "zone": senal["zone"],
        "context": senal["context"],
        "candle_time": senal["candle_time"],
        "entry_id": senal["entry_id"],
        "last_sent_quito": now_quito.isoformat(),
    })
    print(f"Alerta enviada:\n{msg}")


if __name__ == "__main__":
    main()
