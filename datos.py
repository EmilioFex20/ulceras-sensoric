"""
Registros de medición (CSV) y análisis con el protocolo de la profesora.

Cada fila del CSV es UNA medición de UNA muestra, con los TRES sensores leídos al mismo
tiempo:
    muestra (control / etanol / amoníaco / otra), concentración, repetición,
    voltaje promedio y Rs promedio de cada sensor en la ventana final de la exposición.

Análisis (lo que pidió la profesora):
  1. R0 de cada sensor = promedio de Rs en las mediciones del CONTROL (salina 0.9 %).
  2. Para cada medición: Rs/R0 de cada sensor.
  3. Con el control (mínimo 15 mediciones): media (mu) y desviación estándar (sigma) de
     Rs/R0. Normal = dentro de mu ± 3 sigma. Anormal = fuera.
  4. Patrón combinado de los tres sensores y curva ROC para fijar el punto de corte.

Se usa CSV para que se pueda abrir directo en Excel.
"""
from __future__ import annotations

import csv
import math
import os
import random
import statistics
from dataclasses import dataclass, asdict, fields
from datetime import datetime, timedelta

FORMATO_FECHA = "%Y-%m-%d %H:%M:%S"

# Los tres sensores. "clave" = campo que manda el ESP32 en el JSON (v_<clave>, rs_<clave>).
SENSORES = {
    "etoh": {"sensor": "MQ-3",   "gas": "Etanol",   "color": "#1baf7a"},
    "ch4":  {"sensor": "MQ-4",   "gas": "Metano",   "color": "#eb6834"},
    "nh3":  {"sensor": "MQ-135", "gas": "Amoniaco", "color": "#2a78d6"},
}
CLAVES = list(SENSORES)

# Tipos de muestra. El control no lleva concentración.
MUESTRAS = {
    "control":  {"nombre": "Control (salina 0.9 %)", "producto": "Solución salina 0.9 % tibia",
                 "color": "#6b6a66"},
    "etanol":   {"nombre": "Etanol", "producto": "Alcohol etílico 96°", "color": "#1baf7a"},
    "amoniaco": {"nombre": "Amoníaco", "producto": "Ajax Amonia (limpiador con hidróxido de amonio)",
                 "color": "#2a78d6"},
    "otra":     {"nombre": "Otra (MQ-4 / por definir)", "producto": "", "color": "#eb6834"},
}
CONCENTRACIONES = [1.0, 5.0, 15.0, 30.0]   # % v/v del producto en agua destilada
MIN_CONTROLES = 15
NUM_SIGMAS = 3.0


@dataclass
class Registro:
    id: int
    fecha_hora: str            # "2026-12-01 17:30:00"
    muestra: str               # control / etanol / amoniaco / otra
    concentracion_pct: float   # 0 para el control
    repeticion: int
    producto: str              # qué se usó, p. ej. "Alcohol etílico 96°"
    volumen_ml: float          # volumen de muestra en el vaso
    distancia_cm: float        # cara del sensor -> superficie de la muestra
    temperatura_c: str         # temperatura de la muestra (vacío si no se midió)
    vc_v: float                # voltaje que alimenta los sensores (supuesto o medido)
    duracion_s: int            # duración de la exposición
    ventana_s: int             # segundos finales que se promedian
    n_lecturas: int            # lecturas usadas en el promedio
    v_etoh: float              # voltaje promedio en AO (V)
    v_ch4: float
    v_nh3: float
    rs_etoh: float             # Rs promedio (ohm)
    rs_ch4: float
    rs_nh3: float
    saturadas: int             # lecturas saturadas en la ventana (cualquier sensor)
    notas: str
    origen: str                # sensor / simulado

    @property
    def fecha(self) -> datetime:
        return datetime.strptime(self.fecha_hora, FORMATO_FECHA)

    def rs(self, clave: str) -> float:
        return getattr(self, "rs_" + clave)

    def v(self, clave: str) -> float:
        return getattr(self, "v_" + clave)

    @property
    def es_control(self) -> bool:
        return self.muestra == "control"

    @property
    def etiqueta(self) -> str:
        if self.es_control:
            return "Control"
        return f"{MUESTRAS.get(self.muestra, {}).get('nombre', self.muestra)} {self.concentracion_pct:g} %"


CAMPOS = [f.name for f in fields(Registro)]
_TIPOS = {"id": int, "repeticion": int, "duracion_s": int, "ventana_s": int,
          "n_lecturas": int, "saturadas": int,
          "concentracion_pct": float, "volumen_ml": float, "distancia_cm": float, "vc_v": float,
          "v_etoh": float, "v_ch4": float, "v_nh3": float,
          "rs_etoh": float, "rs_ch4": float, "rs_nh3": float}


class AlmacenRegistros:
    """Lee y escribe los registros en un CSV."""

    def __init__(self, ruta: str):
        self.ruta = ruta
        self.registros: list[Registro] = []
        self.cargar()

    @property
    def es_demo(self) -> bool:
        return "demo" in os.path.basename(self.ruta).lower() or any(
            r.origen == "simulado" for r in self.registros)

    def cargar(self) -> None:
        self.registros = []
        if not os.path.exists(self.ruta):
            return
        with open(self.ruta, newline="", encoding="utf-8-sig") as f:
            lector = csv.DictReader(f)
            if lector.fieldnames and "muestra" not in lector.fieldnames:
                raise ValueError(
                    "Este CSV es del formato anterior (un gas por fila, en ppm). "
                    "Para el protocolo nuevo usa un archivo nuevo (Archivo > Nuevo archivo).")
            for fila in lector:
                datos = {}
                for campo in CAMPOS:
                    valor = (fila.get(campo) or "").strip()
                    tipo = _TIPOS.get(campo)
                    if tipo:
                        valor = tipo(float(valor)) if valor else (0 if tipo is int else 0.0)
                    datos[campo] = valor
                self.registros.append(Registro(**datos))
        self.registros.sort(key=lambda r: (r.fecha_hora, r.id))

    def guardar(self) -> None:
        carpeta = os.path.dirname(os.path.abspath(self.ruta))
        os.makedirs(carpeta, exist_ok=True)
        temporal = self.ruta + ".tmp"
        with open(temporal, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=CAMPOS)
            w.writeheader()
            for r in self.registros:
                w.writerow(asdict(r))
        os.replace(temporal, self.ruta)

    def siguiente_id(self) -> int:
        return max((r.id for r in self.registros), default=0) + 1

    def siguiente_repeticion(self, muestra: str, concentracion: float) -> int:
        return 1 + sum(1 for r in self.registros
                       if r.muestra == muestra and
                       (muestra == "control" or abs(r.concentracion_pct - concentracion) < 1e-9))

    def agregar(self, **datos) -> Registro:
        reg = Registro(id=self.siguiente_id(), **datos)
        self.registros.append(reg)
        self.registros.sort(key=lambda r: (r.fecha_hora, r.id))
        self.guardar()
        return reg

    def eliminar(self, ids: set[int]) -> None:
        self.registros = [r for r in self.registros if r.id not in ids]
        self.guardar()


# --------------------------------------------------------------------------- utilidades
def rs_desde_v(v: float, vc: float, rl: float = 1000.0) -> float:
    """Rs = RL * (Vc - V) / V. RL se cancela en Rs/R0, por eso basta un valor fijo."""
    v = min(max(v, 0.01), vc - 0.01)
    return rl * (vc - v) / v


def estadisticas(valores: list[float]) -> dict:
    n = len(valores)
    if n == 0:
        return {"n": 0, "media": None, "desv": None, "cv": None, "min": None, "max": None}
    media = statistics.fmean(valores)
    desv = statistics.stdev(valores) if n > 1 else 0.0
    cv = (desv / media * 100) if media else None
    return {"n": n, "media": media, "desv": desv, "cv": cv, "min": min(valores), "max": max(valores)}


def formatear(v, dec: int = 3) -> str:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return "—"
    return f"{v:.{dec}f}"


def curva_roc(negativos: list[float], positivos: list[float]) -> dict | None:
    """ROC con puntaje 'mayor = más anormal'. Devuelve FPR, TPR, umbrales, AUC y el corte
    de Youden (máximo de sensibilidad + especificidad - 1)."""
    if len(negativos) < 2 or len(positivos) < 1:
        return None
    umbrales = sorted(set(negativos) | set(positivos), reverse=True)
    umbrales = [math.inf] + umbrales
    fpr, tpr = [], []
    for u in umbrales:
        tp = sum(1 for s in positivos if s >= u)
        fp = sum(1 for s in negativos if s >= u)
        tpr.append(tp / len(positivos))
        fpr.append(fp / len(negativos))
    auc = 0.0
    for i in range(1, len(fpr)):
        auc += (fpr[i] - fpr[i - 1]) * (tpr[i] + tpr[i - 1]) / 2
    j = [t - f for t, f in zip(tpr, fpr)]
    k = max(range(1, len(j)), key=lambda i: (j[i], -fpr[i]))
    return {"fpr": fpr, "tpr": tpr, "umbrales": umbrales, "auc": auc,
            "corte": umbrales[k], "sensibilidad": tpr[k], "especificidad": 1 - fpr[k],
            "n_neg": len(negativos), "n_pos": len(positivos)}


def sens_espec(negativos: list[float], positivos: list[float], corte: float) -> tuple:
    if not negativos or not positivos:
        return None, None
    sens = sum(1 for s in positivos if s > corte) / len(positivos)
    espec = sum(1 for s in negativos if s <= corte) / len(negativos)
    return sens, espec


# --------------------------------------------------------------------------- análisis
def analizar(registros: list[Registro], comparar_con: str = "todas") -> dict:
    """Aplica el protocolo de la profesora.

    comparar_con: "todas" o una clave de MUESTRAS (etanol, amoniaco, otra) para la ROC.
    Se excluyen del análisis las mediciones con lecturas saturadas.
    """
    validos = [r for r in registros if r.saturadas == 0]
    excluidos = [r for r in registros if r.saturadas > 0]
    controles = [r for r in validos if r.es_control]
    res = {"n_controles": len(controles), "n_total": len(registros), "excluidos": excluidos,
           "suficientes": len(controles) >= MIN_CONTROLES, "sensores": {}, "filas": [],
           "grupos": [], "roc": {}, "listo": False, "comparar_con": comparar_con}
    if len(controles) < 2:
        res["mensaje"] = (f"Hay {len(controles)} mediciones de control válidas. "
                          f"Se necesitan al menos 2 para calcular (la profe pidió {MIN_CONTROLES}).")
        return res

    # 1) R0 y 3) mu, sigma de Rs/R0 en el control
    for k in CLAVES:
        rs_ctrl = [r.rs(k) for r in controles]
        r0 = statistics.fmean(rs_ctrl)
        ratios = [x / r0 for x in rs_ctrl]
        mu = statistics.fmean(ratios)
        sigma = statistics.stdev(ratios)
        res["sensores"][k] = {"r0": r0, "mu": mu, "sigma": sigma,
                              "lim_inf": mu - NUM_SIGMAS * sigma,
                              "lim_sup": mu + NUM_SIGMAS * sigma,
                              "cv_control": sigma / mu * 100 if mu else None}

    # 2) Rs/R0, z y estado de cada medición
    for r in validos:
        fila = {"registro": r, "ratio": {}, "z": {}, "estado": {}}
        z2 = 0.0
        for k in CLAVES:
            s = res["sensores"][k]
            ratio = r.rs(k) / s["r0"]
            z = (ratio - s["mu"]) / s["sigma"] if s["sigma"] > 0 else 0.0
            fila["ratio"][k] = ratio
            fila["z"][k] = z
            fila["estado"][k] = "normal" if s["lim_inf"] <= ratio <= s["lim_sup"] else "anormal"
            z2 += z * z
        fila["distancia"] = math.sqrt(z2)   # patrón combinado: distancia al control en sigmas
        fila["estado_comb"] = "anormal" if any(e == "anormal" for e in fila["estado"].values()) else "normal"
        res["filas"].append(fila)

    # Resumen por grupo (muestra + concentración)
    grupos: dict[tuple, list] = {}
    for f in res["filas"]:
        r = f["registro"]
        clave = (r.muestra, 0.0 if r.es_control else r.concentracion_pct)
        grupos.setdefault(clave, []).append(f)
    orden = list(MUESTRAS)
    for (m, c), fs in sorted(grupos.items(), key=lambda kv: (orden.index(kv[0][0]) if kv[0][0] in orden else 99, kv[0][1])):
        g = {"muestra": m, "concentracion": c, "n": len(fs),
             "etiqueta": fs[0]["registro"].etiqueta, "sensores": {}}
        for k in CLAVES:
            ratios = [f["ratio"][k] for f in fs]
            e = estadisticas(ratios)
            g["sensores"][k] = {"media": e["media"], "desv": e["desv"], "cv": e["cv"],
                                "pct_anormal": 100 * sum(1 for f in fs if f["estado"][k] == "anormal") / len(fs)}
        g["pct_anormal_comb"] = 100 * sum(1 for f in fs if f["estado_comb"] == "anormal") / len(fs)
        res["grupos"].append(g)

    # 4) ROC: control (negativos) contra muestras (positivos)
    neg = [f for f in res["filas"] if f["registro"].es_control]
    pos = [f for f in res["filas"] if not f["registro"].es_control and
           (comparar_con == "todas" or f["registro"].muestra == comparar_con)]
    for k in CLAVES:
        roc = curva_roc([abs(f["z"][k]) for f in neg], [abs(f["z"][k]) for f in pos])
        if roc:
            roc["sens_3s"], roc["espec_3s"] = sens_espec(
                [abs(f["z"][k]) for f in neg], [abs(f["z"][k]) for f in pos], NUM_SIGMAS)
        res["roc"][k] = roc
    roc = curva_roc([f["distancia"] for f in neg], [f["distancia"] for f in pos])
    if roc and pos:
        # regla de la profe aplicada a los 3 sensores: anormal si al menos uno sale de mu ± 3 sigma
        roc["sens_3s"] = sum(1 for f in pos if f["estado_comb"] == "anormal") / len(pos)
        roc["espec_3s"] = sum(1 for f in neg if f["estado_comb"] == "normal") / len(neg)
    res["roc"]["combinado"] = roc
    res["n_positivos"] = len(pos)
    res["listo"] = True
    return res


def exportar_resultados(res: dict, ruta_csv: str) -> None:
    """CSV con Rs/R0, z y normal/anormal de cada medición, más un resumen del control."""
    with open(ruta_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["RESUMEN DEL CONTROL (R0 = promedio de Rs en el control; normal = mu ± 3 sigma)"])
        w.writerow(["Sensor", "Gas", "n control", "R0 (ohm)", "mu Rs/R0", "sigma", "Límite inferior",
                    "Límite superior", "AUC (ROC)", "Corte ROC (|z|)", "Sensibilidad", "Especificidad"])
        for k in CLAVES:
            s = res["sensores"][k]
            roc = res["roc"].get(k) or {}
            w.writerow([SENSORES[k]["sensor"], SENSORES[k]["gas"], res["n_controles"],
                        f"{s['r0']:.1f}", f"{s['mu']:.4f}", f"{s['sigma']:.4f}",
                        f"{s['lim_inf']:.4f}", f"{s['lim_sup']:.4f}",
                        formatear(roc.get("auc")), formatear(roc.get("corte")),
                        formatear(roc.get("sensibilidad")), formatear(roc.get("especificidad"))])
        rc = res["roc"].get("combinado") or {}
        w.writerow(["Combinado (3 sensores)", "", res["n_controles"], "", "", "", "", "",
                    formatear(rc.get("auc")), formatear(rc.get("corte")),
                    formatear(rc.get("sensibilidad")), formatear(rc.get("especificidad"))])
        w.writerow([])
        w.writerow(["MEDICIONES"])
        enc = ["id", "fecha_hora", "muestra", "concentracion_pct", "repeticion", "temperatura_c"]
        for k in CLAVES:
            enc += [f"RsR0_{SENSORES[k]['sensor']}", f"z_{SENSORES[k]['sensor']}",
                    f"estado_{SENSORES[k]['sensor']}"]
        enc += ["distancia_combinada", "estado_combinado", "origen"]
        w.writerow(enc)
        for fila in res["filas"]:
            r = fila["registro"]
            datos = [r.id, r.fecha_hora, r.muestra, r.concentracion_pct, r.repeticion, r.temperatura_c]
            for k in CLAVES:
                datos += [f"{fila['ratio'][k]:.4f}", f"{fila['z'][k]:.2f}", fila["estado"][k]]
            datos += [f"{fila['distancia']:.2f}", fila["estado_comb"], r.origen]
            w.writerow(datos)
        if res["excluidos"]:
            w.writerow([])
            w.writerow(["EXCLUIDAS POR LECTURAS SATURADAS (ids)"] + [r.id for r in res["excluidos"]])


# --------------------------------------------------------------------------- simulación
# Modelo sencillo para probar la GUI sin hardware. NO son mediciones reales.
V_BASE = {"etoh": 0.55, "ch4": 0.90, "nh3": 0.75}
# Cuánto sube el voltaje de cada sensor por cada sustancia (sensibilidad cruzada)
RESPUESTA = {
    "control":  {"etoh": 0.02, "ch4": 0.01, "nh3": 0.02},   # solo humedad
    "etanol":   {"etoh": 1.30, "ch4": 0.15, "nh3": 0.45},
    "amoniaco": {"etoh": 0.10, "ch4": 0.08, "nh3": 0.90},
    "otra":     {"etoh": 0.10, "ch4": 0.60, "nh3": 0.15},
}


def voltaje_simulado(clave: str, muestra: str | None, conc: float, exposicion: float,
                     rnd: random.Random) -> float:
    v = V_BASE[clave]
    if muestra:
        factor = 1.0 if muestra == "control" else math.log10(1 + conc) / math.log10(31)
        v += RESPUESTA[muestra][clave] * factor * exposicion
    return max(0.05, v * rnd.gauss(1.0, 0.015))


def generar_demo(ruta: str, semilla: int = 7, vc: float = 4.7) -> AlmacenRegistros:
    """15 controles + etanol y amoníaco a 1, 5, 15 y 30 % (5 repeticiones). Todo SIMULADO."""
    rnd = random.Random(semilla)
    if os.path.exists(ruta):
        os.remove(ruta)
    alm = AlmacenRegistros(ruta)
    t = datetime.now().replace(hour=15, minute=0, second=0, microsecond=0) - timedelta(days=1)
    plan = [("control", 0.0, 15)]
    for m in ("etanol", "amoniaco"):
        plan += [(m, c, 5) for c in CONCENTRACIONES]
    for muestra, conc, reps in plan:
        for rep in range(1, reps + 1):
            v = {k: voltaje_simulado(k, muestra, conc, 1.0, rnd) for k in CLAVES}
            alm.registros.append(Registro(
                id=len(alm.registros) + 1, fecha_hora=t.strftime(FORMATO_FECHA),
                muestra=muestra, concentracion_pct=conc, repeticion=rep,
                producto=MUESTRAS[muestra]["producto"], volumen_ml=2.0, distancia_cm=2.5,
                temperatura_c="35", vc_v=vc, duracion_s=60, ventana_s=10, n_lecturas=10,
                v_etoh=round(v["etoh"], 4), v_ch4=round(v["ch4"], 4), v_nh3=round(v["nh3"], 4),
                rs_etoh=round(rs_desde_v(v["etoh"], vc), 1), rs_ch4=round(rs_desde_v(v["ch4"], vc), 1),
                rs_nh3=round(rs_desde_v(v["nh3"], vc), 1), saturadas=0,
                notas="DATO SIMULADO", origen="simulado"))
            t += timedelta(minutes=4)
    alm.guardar()
    return alm
