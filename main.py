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

# Temporalidades unificadas (sin EMAs)
INTERVAL_ENTRY = "10min"
OUTPUTSIZE_ENTRY = 2500
OUTPUTSIZE_1H = 2500
OUTPUTSIZE_4H = 1200
OUTPUTSIZE_1D = 800

# Ratios base (ajustables si en el gráfico extiendes TP, haces parciales o breakeven)
RR_NORMAL = 2.0
RR_CONTINUACION = 2.5
RR_FUERTE = 3.0
ATR_MULT = 1.2
PAUSA_ENTRE_LLAMADAS_SEG = 10

# Horario Quito (UTC-5): lunes a viernes, 06:00 a 13:00 (exclusivo: hasta 12:59)
TZ_QUITO = timezone(timedelta(hours=-5))
HORA_INICIO_QUITO = 6.0
HORA_FIN_QUITO = 13.0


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


def dentro_de_ventana_quito(now_quito: datetime) -> bool:
    if now_quito.weekday() >= 5:
        return False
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

        # MSNR nivel A fresco (oferta)
        if c_curr > c_prev and c_curr > c_next:
            if not any(velas[j]["close"] > v["high"] for j in range(i + 1, n - 1)):
                oferta.append({
                    "tf": tf_label,
                    "kind": "MSNR-A",
                    "low": min(v["open"], v["close"]),
                    "high": v["high"],
                })

        # MSNR nivel V fresco (demanda)
        if c_curr < c_prev and c_curr < c_next:
            if not any(velas[j]["close"] < v["low"] for j in range(i + 1, n - 1)):
                demanda.append({
                    "tf": tf_label,
                    "kind": "MSNR-V",
                    "low": v["low"],
                    "high": max(v["open"], v["close"]),
                })

        # Zona de oferta impulsiva no mitigada
        if (velas[i + 1]["open"] - velas[i + 1]["close"]) >= cuerpo_impulso and v["close"] >= v["open"]:
            if not any(velas[j]["high"] > v["high"] for j in range(i + 2, n - 1)):
                oferta.append({
                    "tf": tf_label,
                    "kind": "OD-OF",
                    "low": min(v["open"], v["close"]),
                    "high": v["high"],
                })

        # Zona de demanda impulsiva no mitigada
        if (velas[i + 1]["close"] - velas[i + 1]["open"]) >= cuerpo_impulso and v["close"] <= v["open"]:
            if not any(velas[j]["low"] < v["low"] for j in range(i + 2, n - 1)):
                demanda.append({
                    "tf": tf_label,
                    "kind": "OD-DEM",
                    "low": v["low"],
                    "high": max(v["open"], v["close"]),
                })

    return oferta[-35:], demanda[-35:]


def buscar_zona(
    precio_low: float,
    precio_high: float,
    zonas: list[dict],
    margen: float,
    prioridad_tf: dict,
) -> dict | None:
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

    of_4h, dem_4h = zonas_od_msnr(velas_4h[:-1], "4H", lookback=600) if len(velas_4h) >= 30 else ([], [])
    of_1d, dem_1d = zonas_od_msnr(velas_1d[:-1], "1D", lookback=400) if len(velas_1d) >= 30 else ([], [])
