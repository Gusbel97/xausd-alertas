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

# Entrada principal en 15min (cambia a "10min" si prefieres 10m)
INTERVAL_ENTRY = "15min"
OUTPUTSIZE_ENTRY = 2500
OUTPUTSIZE_1H = 2500
OUTPUTSIZE_4H = 1200
OUTPUTSIZE_1D = 800

RR_NORMAL = 2.0
RR_CONTINUACION = 2.5
RR_FUERTE = 3.0
ATR_MULT = 1.2
TZ_QUITO = timezone(timedelta(hours=-5))

HORA_INICIO_QUITO = 6.0
HORA_FIN_QUITO = 12.0


def mercado_abierto_quito(now_quito: datetime) -> bool:
    wd = now_quito.weekday()
    hora = now_quito.hour + now_quito.minute / 60.0
    if wd == 5:
        return False
    if wd == 6:
        return hora >= 17.0
    if wd == 4:
        return hora < 17.0
    return True


def dentro_de_ventana_quito(now_quito: datetime) -> bool:
    hora = now_quito.hour + now_quito.minute / 60.0
    return HORA_INICIO_QUITO <= hora < HORA_FIN_QUITO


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


def zonas_od_msnr(velas: list[dict], tf_label: str, lookback: int = 800) -> tuple[list[dict], list[dict]]:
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
                oferta.append({"tf": tf_label, "kind": "MSNR-A", "low": min(v["open"], v["close"]), "high": v["high"]})

        if c_curr < c_prev and c_curr < c_next:
            if not any(velas[j]["close"] < v["low"] for j in range(i + 1, n - 1)):
                demanda.append({"tf": tf_label, "kind": "MSNR-V", "low": v["low"], "high": max(v["open"], v["close"])})

        if (velas[i + 1]["open"] - velas[i + 1]["close"]) >= cuerpo_impulso and v["close"] >= v["open"]:
            if not any(velas[j]["high"] > v["high"] for j in range(i + 2, n - 1)):
                oferta.append({"tf": tf_label, "kind": "OD-OF", "low": min(v["open"], v["close"]), "high": v["high"]})

        if (velas[i + 1]["close"] - velas[i + 1]["open"]) >= cuerpo_impulso and v["close"] <= v["open"]:
            if not any(velas[j]["low"] < v["low"] for j in range(i + 2, n - 1)):
                demanda.append({"tf": tf_label, "kind": "OD-DEM", "low": v["low"], "high": max(v["open"], v["close"])})

    return oferta[-35:], demanda[-35:]


def buscar_zona(precio_low: float, precio_high: float, zonas: list[dict], margen: float, prioridad_tf: dict) -> dict | None:
    candidatas = [
        z for z in zonas
        if precio_high >= (z["low"] - margen) and precio_low <= (z["high"] + margen)
    ]
    if not candidatas:
        return None
    centro_vela = (precio_low + precio_high) / 2
    candidatas.sort(
        key=lambda z: (
            prioridad_tf.get(z["tf"], 9),
            abs(((z["low"] + z["high"]) / 2) - centro_vela),
        )
    )
    return candidatas[0]


def detectar_toma_liquidez(velas_entry: list[dict], lookback: int = 24) -> tuple[bool, bool]:
    """
    Devuelve (sweep_bajista_para_compra, sweep_alcista_para_venta)
    en la última vela cerrada v = velas_entry[-2].
    """
    if len(velas_entry) < lookback + 4:
        return False, False
    ventana = velas_entry[-(lookback + 2):-2]
    v = velas_entry[-2]
    min_prev = min(x["low"] for x in ventana)
    max_prev = max(x["high"] for x in ventana)

    sweep_compra = v["low"] < min_prev and v["close"] > min_prev and v["close"] > v["open"]
    sweep_venta = v["high"] > max_prev and v["close"] < max_prev and v["close"] < v["open"]
    return sweep_compra, sweep_venta


def evaluar_alertas(
    velas_1d: list[dict],
    velas_4h: list[dict],
    velas_1h: list[dict],
    velas_entry: list[dict],
) -> list[dict]:
    if len(velas_entry) < 60 or len(velas_1h) < 30:
        return []

    v = velas_entry[-2]
    atr_entry = calcular_atr(velas_entry[:-1], 14)
    atr_1h = calcular_atr(velas_1h[:-1], 14)
    if atr_entry <= 0:
        return []

    cuerpo = abs(v["close"] - v["open"])
    mecha_inf = min(v["open"], v["close"]) - v["low"]
    mecha_sup = v["high"] - max(v["open"], v["close"])
    entrada = v["close"]

    est_1h = estructura_mercado(velas_1h[:-1])
    est_4h = estructura_mercado(velas_4h[:-1]) if len(velas_4h) >= 30 else "RANGO"
    est_1d = estructura_mercado(velas_1d[:-1]) if len(velas_1d) >= 30 else "RANGO"

    of_1h, dem_1h = zonas_od_msnr(velas_1h[:-1], "1H", lookback=1000)
    of_4h, dem_4h = zonas_od_msnr(velas_4h[:-1], "4H", lookback=600) if len(velas_4h) >= 30 else ([], [])
    of_1d, dem_1d = zonas_od_msnr(velas_1d[:-1], "1D", lookback=400) if len(velas_1d) >= 30 else ([], [])

    alertas = []

    # 1) FUERTE (zonas 4H o 1D) -> R:R 1:3
    atr_4h = calcular_atr(velas_4h[:-1], 14) if len(velas_4h) >= 20 else atr_1h
    margen_htf = max(atr_4h * 0.4, atr_entry * 1.1)
    prioridad_htf = {"1D": 0, "4H": 1}

    if est_1d != "BAJISTA" and v["close"] > v["open"] and mecha_inf > cuerpo:
        zona = buscar_zona(v["low"], v["high"], dem_1d + dem_4h, margen_htf, prioridad_htf)
        if zona:
            sl = min(v["low"], zona["low"]) - atr_entry * ATR_MULT
            riesgo = entrada - sl
            if riesgo > 0:
                alertas.append({
                    "tier": "FUERTE",
                    "label": "COMPRA FUERTE",
                    "zone": f"{zona['tf']} {zona['kind']} ({zona['low']:.2f}-{zona['high']:.2f})",
                    "entry": round(entrada, 2),
                    "sl": round(sl, 2),
                    "tp": round(entrada + riesgo * RR_FUERTE, 2),
                    "rr": RR_FUERTE,
                    "atr": round(atr_entry, 2),
                    "context": f"1D:{est_1d} | 4H:{est_4h} | 1H:{est_1h}",
                    "candle_time": v["datetime"],
                    "entry_id": f"FUERTE|COMPRA|{zona['tf']}|{v['datetime']}|{round(zona['low'], 1)}",
                })
    if est_1d != "ALCISTA" and v["close"] < v["open"] and mecha_sup > cuerpo:
        zona = buscar_zona(v["low"], v["high"], of_1d + of_4h, margen_htf, prioridad_htf)
        if zona:
            sl = max(v["high"], zona["high"]) + atr_entry * ATR_MULT
            riesgo = sl - entrada
            if riesgo > 0:
                alertas.append({
                    "tier": "FUERTE",
                    "label": "VENTA FUERTE",
                    "zone": f"{zona['tf']} {zona['kind']} ({zona['low']:.2f}-{zona['high']:.2f})",
                    "entry": round(entrada, 2),
                    "sl": round(sl, 2),
                    "tp": round(entrada - riesgo * RR_FUERTE, 2),
                    "rr": RR_FUERTE,
                    "atr": round(atr_entry, 2),
                    "context": f"1D:{est_1d} | 4H:{est_4h} | 1H:{est_1h}",
                    "candle_time": v["datetime"],
                    "entry_id": f"FUERTE|VENTA|{zona['tf']}|{v['datetime']}|{round(zona['high'], 1)}",
                })

    # 2) NORMAL (zonas 1H) -> R:R 1:2
    margen_1h = max(atr_1h * 0.4, atr_entry * 0.9)
    if est_1h != "BAJISTA" and v["close"] > v["open"] and mecha_inf > cuerpo:
        zona = buscar_zona(v["low"], v["high"], dem_1h, margen_1h, {"1H": 0})
        if zona:
            sl = min(v["low"], zona["low"]) - atr_entry * ATR_MULT
            riesgo = entrada - sl
            if riesgo > 0:
                alertas.append({
                    "tier": "NORMAL",
                    "label": "COMPRA",
                    "zone": f"1H {zona['kind']} ({zona['low']:.2f}-{zona['high']:.2f})",
                    "entry": round(entrada, 2),
                    "sl": round(sl, 2),
                    "tp": round(entrada + riesgo * RR_NORMAL, 2),
                    "rr": RR_NORMAL,
                    "atr": round(atr_entry, 2),
                    "context": f"1H:{est_1h}",
                    "candle_time": v["datetime"],
                    "entry_id": f"NORMAL|COMPRA|1H|{v['datetime']}|{round(zona['low'], 1)}",
                })
    if est_1h != "ALCISTA" and v["close"] < v["open"] and mecha_sup > cuerpo:
        zona = buscar_zona(v["low"], v["high"], of_1h, margen_1h, {"1H": 0})
        if zona:
            sl = max(v["high"], zona["high"]) + atr_entry * ATR_MULT
            riesgo = sl - entrada
            if riesgo > 0:
                alertas.append({
                    "tier": "NORMAL",
                    "label": "VENTA",
                    "zone": f"1H {zona['kind']} ({zona['low']:.2f}-{zona['high']:.2f})",
                    "entry": round(entrada, 2),
                    "sl": round(sl, 2),
                    "tp": round(entrada - riesgo * RR_NORMAL, 2),
                    "rr": RR_NORMAL,
                    "atr": round(atr_entry, 2),
                    "context": f"1H:{est_1h}",
                    "candle_time": v["datetime"],
                    "entry_id": f"NORMAL|VENTA|1H|{v['datetime']}|{round(zona['high'], 1)}",
                })

    # 3) CONTINUACIÓN DE TENDENCIA + TOMA DE LIQUIDEZ (15m/10m) -> R:R 1:2.5
    sweep_compra, sweep_venta = detectar_toma_liquidez(velas_entry, lookback=24)
    if est_1h == "ALCISTA" and est_4h != "BAJISTA" and sweep_compra:
        sl = v["low"] - atr_entry * 0.6
        riesgo = entrada - sl
        if riesgo > 0:
            alertas.append({
                "tier": "CONTINUACION",
                "label": "ENTRADA COMPRA CONTINUACIÓN DE TENDENCIA",
                "zone": f"Sweep liquidez {INTERVAL_ENTRY}",
                "entry": round(entrada, 2),
                "sl": round(sl, 2),
                "tp": round(entrada + riesgo * RR_CONTINUACION, 2),
                "rr": RR_CONTINUACION,
                "atr": round(atr_entry, 2),
                "context": f"1H:{est_1h} | 4H:{est_4h}",
                "candle_time": v["datetime"],
                "entry_id": f"CONT|COMPRA|{INTERVAL_ENTRY}|{v['datetime']}",
            })
    if est_1h == "BAJISTA" and est_4h != "ALCISTA" and sweep_venta:
        sl = v["high"] + atr_entry * 0.6
        riesgo = sl - entrada
        if riesgo > 0:
            alertas.append({
                "tier": "CONTINUACION",
                "label": "ENTRADA VENTA CONTINUACIÓN DE TENDENCIA",
                "zone": f"Sweep liquidez {INTERVAL_ENTRY}",
                "entry": round(entrada, 2),
                "sl": round(sl, 2),
                "tp": round(entrada - riesgo * RR_CONTINUACION, 2),
                "rr": RR_CONTINUACION,
                "atr": round(atr_entry, 2),
                "context": f"1H:{est_1h} | 4H:{est_4h}",
                "candle_time": v["datetime"],
                "entry_id": f"CONT|VENTA|{INTERVAL_ENTRY}|{v['datetime']}",
            })

    return alertas


def formatear_mensaje(alerta: dict, now_quito: datetime) -> str:
    encabezado = (
        f"🔥⚡ ALERTA MAYOR — {alerta['label']} ({INTERVAL_ENTRY})"
        if alerta["tier"] == "FUERTE"
        else f"📈 CONTINUACIÓN — {alerta['label']} ({INTERVAL_ENTRY})"
        if alerta["tier"] == "CONTINUACION"
        else f"🚨 XAUUSD — {alerta['label']} ({INTERVAL_ENTRY})"
    )
    return (
        f"{encabezado}\n"
        f"Zona/Setup: {alerta['zone']}\n"
        f"Entrada: {alerta['entry']:.2f}\n"
        f"SL: {alerta['sl']:.2f}\n"
        f"TP: {alerta['tp']:.2f} (R:R 1:{alerta['rr']:.1f})\n"
        f"Contexto: {alerta['context']}\n"
        f"ATR({INTERVAL_ENTRY}): {alerta['atr']:.2f}\n"
        f"Hora Quito (UTC-5): {now_quito.strftime('%Y-%m-%d %H:%M')}"
    )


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

    if not dentro_de_ventana_quito(now_quito):
        print(
            f"Fuera de ventana horaria (06:00-12:00 Quito). "
            f"Hora actual: {now_quito.strftime('%H:%M')}. Sin envío."
        )
        return

    velas_entry = obtener_velas(INTERVAL_ENTRY, OUTPUTSIZE_ENTRY)
    time.sleep(10)
    velas_1h = obtener_velas("1h", OUTPUTSIZE_1H)
    time.sleep(10)
    velas_4h = obtener_velas("4h", OUTPUTSIZE_4H)
    time.sleep(10)
    velas_1d = obtener_velas("1day", OUTPUTSIZE_1D)

    print(
        f"Velas cargadas -> {INTERVAL_ENTRY}:{len(velas_entry)} "
        f"1H:{len(velas_1h)} 4H:{len(velas_4h)} 1D:{len(velas_1d)}"
    )

    alertas = evaluar_alertas(velas_1d, velas_4h, velas_1h, velas_entry)
    if not alertas:
        print(f"Sin setups válidos. Última vela {INTERVAL_ENTRY}: {velas_entry[-2]['datetime']}")
        return

    estado = cargar_estado()
    enviadas = 0

    for alerta in alertas:
        clave_estado = f"{alerta['tier'].lower()}_entry_id"
        if estado.get(clave_estado) == alerta["entry_id"]:
            print(f"Duplicada omitida ({alerta['tier']}): {alerta['entry_id']}")
            continue

        msg = formatear_mensaje(alerta, now_quito)
        enviar_telegram(msg)
        estado[clave_estado] = alerta["entry_id"]
        estado[f"last_{alerta['tier'].lower()}"] = {
            "label": alerta["label"],
            "zone": alerta["zone"],
            "entry": alerta["entry"],
            "sl": alerta["sl"],
            "tp": alerta["tp"],
            "candle_time": alerta["candle_time"],
            "sent_quito": now_quito.isoformat(),
        }
        enviadas += 1
        print(f"Enviada ({alerta['tier']}): {alerta['label']} {alerta['candle_time']}")

    if enviadas > 0:
        estado["symbol"] = SYMBOL
        estado["last_sent_quito"] = now_quito.isoformat()
        guardar_estado(estado)


if __name__ == "__main__":
    main()
