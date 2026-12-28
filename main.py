import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

TWELVE_DATA_API_KEY = os.environ.get("TWELVE_DATA_API_KEY", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

STATE_FILE = "signal.json"
SYMBOL = "XAU/USD"
INTERVAL = "15min"
OUTPUTSIZE = 120
RR_RATIO = 2.0
ATR_MULT = 1.5
EMA_PERIOD = 50
ZONE_TOL_ATR = 0.5  # tolerancia al nivel A/V expresada en ATR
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


def obtener_velas() -> list[dict]:
    if not TWELVE_DATA_API_KEY:
        raise ValueError("Falta TWELVE_DATA_API_KEY")
    params = urllib.parse.urlencode({
        "symbol": SYMBOL,
        "interval": INTERVAL,
        "outputsize": OUTPUTSIZE,
        "apikey": TWELVE_DATA_API_KEY,
    })
    url = f"https://api.twelvedata.com/time_series?{params}"
    with urllib.request.urlopen(url, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "values" not in data or not isinstance(data["values"], list):
        raise RuntimeError(f"Respuesta inesperada de Twelve Data: {data}")
    # Orden cronológico: más antigua -> más reciente
    values = list(reversed(data["values"]))
    velas = []
    for v in values:
        velas.append({
            "datetime": v["datetime"],
            "open": float(v["open"]),
            "high": float(v["high"]),
            "low": float(v["low"]),
            "close": float(v["close"]),
        })
    return velas


def calcular_ema(cierres: list[float], periodo: int) -> float:
    if len(cierres) < periodo:
        return sum(cierres) / len(cierres)
    k = 2 / (periodo + 1)
    ema = sum(cierres[:periodo]) / periodo
    for c in cierres[periodo:]:
        ema = c * k + ema * (1 - k)
    return ema


def calcular_atr(velas: list[dict], periodo: int = 14) -> float:
    trs = []
    for i in range(1, len(velas)):
        h = velas[i]["high"]
        l = velas[i]["low"]
        pc = velas[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) < periodo:
        return sum(trs) / max(len(trs), 1)
    return sum(trs[-periodo:]) / periodo


def niveles_msnr_frescos(velas: list[dict]) -> tuple[list[float], list[float]]:
    # Excluye la última vela en formación/reciente para evaluar frescura
    a_levels = []  # resistencias (oferta)
    v_levels = []  # soportes (demanda)
    n = len(velas)
    for i in range(2, n - 2):
        c_prev = velas[i - 1]["close"]
        c_curr = velas[i]["close"]
        c_next = velas[i + 1]["close"]
        # Nivel A (giro bajista por cierre)
        if c_curr > c_prev and c_curr > c_next:
            roto = any(velas[j]["close"] > c_curr for j in range(i + 1, n - 1))
            if not roto:
                a_levels.append(c_curr)
        # Nivel V (giro alcista por cierre)
        if c_curr < c_prev and c_curr < c_next:
            roto = any(velas[j]["close"] < c_curr for j in range(i + 1, n - 1))
            if not roto:
                v_levels.append(c_curr)
    return a_levels, v_levels


def evaluar_senal(velas: list[dict]) -> dict | None:
    if len(velas) < EMA_PERIOD + 5:
        return None
    # Usamos la penúltima vela (ya cerrada) para evitar falsas señales en vela abierta
    v = velas[-2]
    cierres = [x["close"] for x in velas[:-1]]
    ema50 = calcular_ema(cierres, EMA_PERIOD)
    atr = calcular_atr(velas[:-1], 14)
    a_levels, v_levels = niveles_msnr_frescos(velas)

    cuerpo = abs(v["close"] - v["open"])
    mecha_inf = min(v["open"], v["close"]) - v["low"]
    mecha_sup = v["high"] - max(v["open"], v["close"])
    tol = atr * ZONE_TOL_ATR
    entrada = v["close"]

    # COMPRA: tendencia alcista + cerca de nivel V fresco + rechazo inferior + cierre alcista
    if entrada > ema50 and v["close"] > v["open"] and mecha_inf > cuerpo:
        cercanos_v = [lvl for lvl in v_levels if abs(v["low"] - lvl) <= tol or (v["low"] <= lvl <= v["close"])]
        if cercanos_v:
            nivel = max(cercanos_v)
            sl = v["low"] - atr * ATR_MULT
            riesgo = entrada - sl
            if riesgo > 0:
                tp = entrada + riesgo * RR_RATIO
                return {
                    "direction": "COMPRA",
                    "reason": f"Nivel V fresco ({nivel:.2f}) + rechazo mecha + sobre EMA50",
                    "entry": round(entrada, 2),
                    "sl": round(sl, 2),
                    "tp": round(tp, 2),
                    "rr": RR_RATIO,
                    "atr": round(atr, 2),
                    "ema50": round(ema50, 2),
                    "candle_time": v["datetime"],
                }

    # VENTA: tendencia bajista + cerca de nivel A fresco + rechazo superior + cierre bajista
    if entrada < ema50 and v["close"] < v["open"] and mecha_sup > cuerpo:
        cercanos_a = [lvl for lvl in a_levels if abs(v["high"] - lvl) <= tol or (v["close"] <= lvl <= v["high"])]
        if cercanos_a:
            nivel = min(cercanos_a)
            sl = v["high"] + atr * ATR_MULT
            riesgo = sl - entrada
            if riesgo > 0:
                tp = entrada - riesgo * RR_RATIO
                return {
                    "direction": "VENTA",
                    "reason": f"Nivel A fresco ({nivel:.2f}) + rechazo mecha + bajo EMA50",
                    "entry": round(entrada, 2),
                    "sl": round(sl, 2),
                    "tp": round(tp, 2),
                    "rr": RR_RATIO,
                    "atr": round(atr, 2),
                    "ema50": round(ema50, 2),
                    "candle_time": v["datetime"],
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

    velas = obtener_velas()
    senal = evaluar_senal(velas)
    if not senal:
        print(f"Sin setup válido en {SYMBOL} ({INTERVAL}). Vela: {velas[-2]['datetime']}")
        return

    estado = cargar_estado()
    if (
        estado.get("candle_time") == senal["candle_time"]
        and estado.get("direction") == senal["direction"]
    ):
        print(f"Señal duplicada omitida: {senal['direction']} {senal['candle_time']}")
        return

    msg = (
        f"🚨 XAUUSD — {senal['direction']} ({INTERVAL})\n"
        f"Entrada: {senal['entry']:.2f}\n"
        f"SL: {senal['sl']:.2f}\n"
        f"TP: {senal['tp']:.2f} (R:R 1:{senal['rr']:.1f})\n"
        f"Motivo: {senal['reason']}\n"
        f"ATR(14): {senal['atr']:.2f} | EMA50: {senal['ema50']:.2f}\n"
        f"Hora Quito (UTC-5): {now_quito.strftime('%Y-%m-%d %H:%M')}"
    )
    enviar_telegram(msg)

    guardar_estado({
        "symbol": SYMBOL,
        "interval": INTERVAL,
        "direction": senal["direction"],
        "entry": senal["entry"],
        "sl": senal["sl"],
        "tp": senal["tp"],
        "candle_time": senal["candle_time"],
        "last_sent_quito": now_quito.isoformat(),
    })
    print(f"Alerta enviada:\n{msg}")


if __name__ == "__main__":
    main()
