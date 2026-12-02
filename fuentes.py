"""
Fuentes de lecturas en vivo:
  - FuenteSerial: lee las líneas JSON que manda el ESP32 por USB o por Bluetooth.
    Con Bluetooth la computadora crea un puerto COM "virtual", así que se lee
    exactamente igual que por USB.
  - FuenteSimulada: genera lecturas falsas para probar la GUI sin hardware.
Ambas corren en un hilo y meten diccionarios en una cola (queue) que la GUI revisa.
"""
from __future__ import annotations

import json
import queue
import random
import threading
import time

try:
    import serial                      # pip install pyserial
    from serial.tools import list_ports
except ImportError:                    # la GUI sigue funcionando sin pyserial (solo simulador)
    serial = None
    list_ports = None

PUERTO_SIMULADOR = "SIMULADOR (sin hardware)"
SEPARADOR = "  ·  "
NOMBRE_BT = "Ulceras-Sensoric"      # el mismo BT_NAME del firmware


def _describir(p) -> tuple[int, str]:
    """Devuelve (prioridad, descripción) para ordenar y mostrar el puerto."""
    texto = f"{p.device} {p.description or ''} {p.hwid or ''}".lower()
    es_bt = "bluetooth" in texto or "bthenum" in texto or NOMBRE_BT.lower() in texto
    if es_bt:
        # En Windows cada dispositivo Bluetooth crea 2 puertos COM. El "saliente" es el
        # que sirve; el "entrante" tiene la dirección 000000000000 en su hwid.
        if "bthenum" in texto and "000000000000" in texto:
            return 3, "Bluetooth (entrante, no usar)"
        return 0, "Bluetooth ★"
    if any(x in texto for x in ("cp210", "ch340", "ch910", "usb", "uart", "serial")):
        return 1, f"USB ({p.description})" if p.description and p.description != "n/a" else "USB"
    return 2, p.description or ""


def listar_puertos() -> list[str]:
    """Etiquetas para el menú, con los puertos Bluetooth del ESP32 primero."""
    puertos = []
    if list_ports is not None:
        for p in list_ports.comports():
            prioridad, desc = _describir(p)
            puertos.append((prioridad, f"{p.device}{SEPARADOR}{desc}" if desc else p.device))
    puertos.sort()
    return [etiqueta for _, etiqueta in puertos] + [PUERTO_SIMULADOR]


def dispositivo_de(etiqueta: str) -> str:
    """'COM5  ·  Bluetooth ★' -> 'COM5'"""
    return etiqueta.split(SEPARADOR)[0].strip()


def es_bluetooth(etiqueta: str) -> bool:
    return "Bluetooth" in etiqueta


class FuenteBase:
    simulada = False

    def __init__(self, cola: "queue.Queue"):
        self.cola = cola
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None

    def iniciar(self):
        self._hilo = threading.Thread(target=self._correr, daemon=True)
        self._hilo.start()

    def detener(self):
        self._parar.set()

    def enviar(self, comando: str):
        pass

    def _correr(self):
        raise NotImplementedError


class FuenteSerial(FuenteBase):
    """El puerto se abre dentro del hilo: con Bluetooth puede tardar varios
    segundos en conectar y así la ventana no se congela."""

    def __init__(self, cola, puerto: str, baudios: int = 115200):
        super().__init__(cola)
        if serial is None:
            raise RuntimeError("Falta pyserial. Instálalo con: pip install pyserial")
        self.nombre = puerto
        self.baudios = baudios
        self.puerto = None

    def enviar(self, comando: str):
        if self.puerto is None or not self.puerto.is_open:
            self.cola.put({"_info": "Todavía no hay conexión; espera a que conecte"})
            return
        try:
            self.puerto.write((comando.strip() + "\n").encode())
        except Exception as e:
            self.cola.put({"_error": f"No se pudo enviar el comando: {e}"})

    def _correr(self):
        try:
            puerto = serial.Serial()
            puerto.port = self.nombre
            puerto.baudrate = self.baudios
            puerto.timeout = 1
            puerto.write_timeout = 3
            # DTR/RTS apagados: así abrir el puerto USB NO reinicia el ESP32
            # (si se reinicia, vuelve a contar los 3 min de calentamiento).
            puerto.dtr = False
            puerto.rts = False
            puerto.open()
            self.puerto = puerto
        except Exception as e:
            self.cola.put({"_error": f"No se pudo abrir {self.nombre}:\n{e}"})
            return
        if self._parar.is_set():
            self.puerto.close()
            return
        self.cola.put({"_conectado": self.nombre})
        while not self._parar.is_set():
            try:
                linea = self.puerto.readline().decode(errors="ignore").strip()
            except Exception as e:      # se desconectó el USB, se apagó el ESP32 o se perdió el Bluetooth
                if not self._parar.is_set():
                    self.cola.put({"_error": f"Se perdió la conexión:\n{e}"})
                break
            if not linea:
                continue
            if linea.startswith("{"):
                try:
                    self.cola.put(json.loads(linea))
                except json.JSONDecodeError:
                    pass
            elif linea.startswith("#"):
                self.cola.put({"_info": linea[1:].strip()})
        try:
            self.puerto.close()
        except Exception:
            pass


class FuenteSimulada(FuenteBase):
    """Imita al ESP32 con el firmware nuevo: manda voltaje, Rs y saturación de los tres
    sensores. Cuando hay una muestra simulada bajo el sensor, suben según la sustancia."""
    simulada = True
    VC = 4.7

    def __init__(self, cola, intervalo_s: float = 1.0):
        super().__init__(cola)
        self.intervalo_s = intervalo_s
        self.muestra: str | None = None      # control / etanol / amoniaco / otra
        self.concentracion = 0.0
        self._ultima: tuple[str | None, float] = (None, 0.0)
        self._exposicion = 0.0               # 0..1, sube y baja suave (como un sensor real)
        self._t0 = time.time()
        self._rnd = random.Random()

    def acercar(self, muestra: str | None, concentracion: float = 0.0):
        """muestra=None significa que se retiró la muestra."""
        if muestra:
            self._ultima = (muestra, concentracion)
        self.muestra = muestra
        self.concentracion = concentracion

    def _correr(self):
        from datos import CLAVES, voltaje_simulado, rs_desde_v
        while not self._parar.is_set():
            meta = 1.0 if self.muestra else 0.0
            self._exposicion += (meta - self._exposicion) * 0.15
            muestra, conc = self._ultima
            dato = {"ms": int((time.time() - self._t0) * 1000), "warmup": 0, "vc": self.VC}
            for k in CLAVES:
                v = voltaje_simulado(k, muestra, conc, self._exposicion, self._rnd)
                dato["v_" + k] = round(v, 3)
                dato["rs_" + k] = round(rs_desde_v(v, self.VC), 1)
                dato["sat_" + k] = 0
            self.cola.put(dato)
            time.sleep(self.intervalo_s)
