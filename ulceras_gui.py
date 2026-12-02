"""
Ulceras-Sensoric — GUI de mediciones con el protocolo de la profesora
=====================================================================
Pestañas:
  1. Nueva medición -> conecta el ESP32 (o el simulador), captura los TRES sensores a la vez
                       durante la exposición (60 s) y guarda el promedio de los últimos 10 s,
                       con muestra, concentración, repetición y temperatura.
  2. Registros      -> tabla de todas las mediciones; borrar las que salieron mal.
  3. Análisis       -> R0 con el control (salina 0.9 %), Rs/R0, mu ± 3 sigma (normal/anormal),
                       gráficas por concentración y curva ROC por sensor y combinada.

Ejecutar:
    pip install matplotlib pyserial
    python ulceras_gui.py                      # usa mediciones.csv
    python ulceras_gui.py --demo               # genera y abre datos SIMULADOS de demostración
    python ulceras_gui.py --archivo otro.csv
"""
from __future__ import annotations

import argparse
import os
import queue
import statistics
import sys
import time
import tkinter as tk
from collections import deque
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

import matplotlib
matplotlib.use("TkAgg")
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure

from datos import (CLAVES, CONCENTRACIONES, FORMATO_FECHA, MIN_CONTROLES, MUESTRAS, NUM_SIGMAS,
                   SENSORES, AlmacenRegistros, analizar, exportar_resultados, formatear,
                   generar_demo, rs_desde_v)
from fuentes import (PUERTO_SIMULADOR, FuenteSerial, FuenteSimulada, dispositivo_de,
                     es_bluetooth, listar_puertos)

CARPETA = os.path.dirname(os.path.abspath(__file__))
ARCHIVO_DEFAULT = os.path.join(CARPETA, "mediciones.csv")
ARCHIVO_DEMO = os.path.join(CARPETA, "mediciones_demo.csv")

SUPERFICIE = "#fcfcfb"
TEXTO = "#0b0b0b"
TEXTO_2 = "#52514e"
REJILLA = "#e4e3df"
FUENTE = "Segoe UI" if sys.platform == "win32" else "Helvetica"
MONO = "Consolas" if sys.platform == "win32" else "Courier"
VC_POR_DEFECTO = 4.7          # si el ESP32 no manda "vc"
VENTANA_ESTABLE_S = 20        # segundos para decidir si la línea base está estable
TOLERANCIA_ESTABLE = 0.02     # deriva máxima (2 % del valor) para considerarla estable...
TOLERANCIA_ABS_V = 0.015      # ...o 15 mV, lo que sea mayor (el ruido del ADC es de ~10 mV)

matplotlib.rcParams.update({
    "figure.facecolor": SUPERFICIE, "axes.facecolor": SUPERFICIE,
    "axes.edgecolor": REJILLA, "axes.labelcolor": TEXTO_2, "axes.titlecolor": TEXTO,
    "axes.titlesize": 10, "axes.titleweight": "bold", "axes.titlelocation": "left",
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": REJILLA, "grid.linewidth": 0.8,
    "xtick.color": TEXTO_2, "ytick.color": TEXTO_2, "font.size": 9,
    "legend.frameon": False,
})

NOMBRE_A_MUESTRA = {v["nombre"]: k for k, v in MUESTRAS.items()}
OPCIONES_ROC = {"Todas las sustancias": "todas", "Etanol": "etanol", "Amoníaco": "amoniaco",
                "Otra (MQ-4)": "otra"}


class Grafica:
    """Figura de matplotlib metida en un frame de Tk."""

    def __init__(self, padre, alto=5.0, toolbar=True):
        self.figura = Figure(figsize=(8, alto), dpi=100, layout="constrained")
        self.canvas = FigureCanvasTkAgg(self.figura, master=padre)
        if toolbar:
            barra = NavigationToolbar2Tk(self.canvas, padre, pack_toolbar=False)
            barra.update()
            barra.pack(side=tk.BOTTOM, fill=tk.X)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)


class App(tk.Tk):
    def __init__(self, archivo: str):
        super().__init__()
        self.title("Ulceras-Sensoric · Mediciones con control (Rs/R0, μ ± 3σ, ROC)")
        self.geometry("1320x860")
        self.minsize(1100, 720)
        self.configure(bg=SUPERFICIE)
        self._estilos()

        self.almacen = self._abrir_almacen(archivo)
        self.cola: queue.Queue = queue.Queue()
        self.fuente = None
        self._t_conexion = self._t_ultimo_dato = None
        self._aviso_sin_datos = False
        self.vivo_t: deque = deque(maxlen=240)
        self.vivo_v = {k: deque(maxlen=240) for k in CLAVES}
        self.vc_actual = VC_POR_DEFECTO
        self.vc_medido = False
        self.captura = None
        self.resultado = None
        self.res = {"listo": False, "sensores": {}}

        self._menu()
        self._encabezado()
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))
        self._tab_medicion()
        self._tab_registros()
        self._tab_analisis()

        self.refrescar_todo()
        self._after_id = self.after(200, self._revisar_cola)
        self.protocol("WM_DELETE_WINDOW", self._cerrar)

    # ------------------------------------------------------------------ base
    def _abrir_almacen(self, ruta: str) -> AlmacenRegistros:
        try:
            return AlmacenRegistros(ruta)
        except ValueError as e:
            nueva = os.path.join(os.path.dirname(os.path.abspath(ruta)), "mediciones.csv")
            messagebox.showwarning("Formato anterior", f"{e}\n\nSe abrirá {os.path.basename(nueva)}.")
            return AlmacenRegistros(nueva)

    def _estilos(self):
        s = ttk.Style(self)
        if "clam" in s.theme_names():
            s.theme_use("clam")
        s.configure(".", background=SUPERFICIE, foreground=TEXTO, font=(FUENTE, 10))
        s.configure("TNotebook", background=SUPERFICIE, borderwidth=0)
        s.configure("TNotebook.Tab", padding=(14, 6))
        s.configure("TLabelframe", background=SUPERFICIE)
        s.configure("TLabelframe.Label", background=SUPERFICIE, foreground=TEXTO,
                    font=(FUENTE, 10, "bold"))
        s.configure("Titulo.TLabel", font=(FUENTE, 15, "bold"))
        s.configure("Sub.TLabel", foreground=TEXTO_2)
        s.configure("Valor.TLabel", font=(FUENTE, 18, "bold"))
        s.configure("Aviso.TLabel", background="#fff4d6", foreground="#6b4b00",
                    font=(FUENTE, 10, "bold"), padding=(10, 4))
        s.configure("Bien.TLabel", foreground="#1a7f4b", font=(FUENTE, 10, "bold"))
        s.configure("Mal.TLabel", foreground="#b3261e", font=(FUENTE, 10, "bold"))
        s.configure("Accion.TButton", font=(FUENTE, 10, "bold"))
        s.configure("Treeview", rowheight=24, font=(FUENTE, 9))
        s.configure("Treeview.Heading", font=(FUENTE, 9, "bold"))

    def _menu(self):
        barra = tk.Menu(self)
        archivo = tk.Menu(barra, tearoff=False)
        archivo.add_command(label="Abrir archivo de mediciones…", command=self.abrir_archivo)
        archivo.add_command(label="Nuevo archivo de mediciones…", command=self.nuevo_archivo)
        archivo.add_separator()
        archivo.add_command(label="Generar datos de demostración (simulados)", command=self.cargar_demo)
        archivo.add_separator()
        archivo.add_command(label="Salir", command=self._cerrar)
        barra.add_cascade(label="Archivo", menu=archivo)
        self.config(menu=barra)

    def _encabezado(self):
        f = ttk.Frame(self, padding=(12, 10, 12, 6))
        f.pack(fill=tk.X)
        ttk.Label(f, text="Ulceras-Sensoric", style="Titulo.TLabel").pack(side=tk.LEFT)
        self.lbl_archivo = ttk.Label(f, style="Sub.TLabel")
        self.lbl_archivo.pack(side=tk.LEFT, padx=14)
        self.lbl_demo = ttk.Label(f, style="Aviso.TLabel",
                                  text="DATOS SIMULADOS · solo para demostrar la interfaz")

    def _actualizar_encabezado(self):
        regs = self.almacen.registros
        n_ctrl = sum(1 for r in regs if r.es_control)
        self.lbl_archivo.config(text=f"{os.path.basename(self.almacen.ruta)} · {len(regs)} mediciones · "
                                     f"controles: {n_ctrl}/{MIN_CONTROLES}")
        if self.almacen.es_demo:
            self.lbl_demo.pack(side=tk.RIGHT)
        else:
            self.lbl_demo.pack_forget()

    def refrescar_todo(self):
        self.res = analizar(self.almacen.registros, OPCIONES_ROC.get(self.a_comparar.get(), "todas"))
        self._actualizar_encabezado()
        self.llenar_tabla_registros()
        self.dibujar_analisis()
        self._actualizar_repeticion()
        self._actualizar_progreso()

    def _tabla(self, padre, cols, encabezados, anchos, alto=8):
        marco = ttk.Frame(padre)
        marco.pack(fill=tk.BOTH, expand=True)
        t = ttk.Treeview(marco, columns=cols, show="headings", height=alto)
        for c, e, a in zip(cols, encabezados, anchos):
            t.heading(c, text=e)
            t.column(c, width=a, anchor="w" if a > 110 else "center", stretch=a > 110)
        sb = ttk.Scrollbar(marco, orient=tk.VERTICAL, command=t.yview)
        t.configure(yscrollcommand=sb.set)
        t.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        return t

    # -------------------------------------------------------------- archivos
    def abrir_archivo(self):
        ruta = filedialog.askopenfilename(initialdir=CARPETA, filetypes=[("CSV", "*.csv")])
        if ruta:
            self.almacen = self._abrir_almacen(ruta)
            self.refrescar_todo()

    def nuevo_archivo(self):
        ruta = filedialog.asksaveasfilename(initialdir=CARPETA, defaultextension=".csv",
                                            filetypes=[("CSV", "*.csv")])
        if ruta:
            if os.path.exists(ruta):
                os.remove(ruta)
            self.almacen = AlmacenRegistros(ruta)
            self.almacen.guardar()
            self.refrescar_todo()

    def cargar_demo(self):
        if not messagebox.askyesno(
                "Datos de demostración",
                f"Se va a crear {os.path.basename(ARCHIVO_DEMO)} con datos SIMULADOS "
                "(no son mediciones reales) y se abrirá. Tus mediciones reales no se tocan.\n\n¿Continuar?"):
            return
        self.almacen = generar_demo(ARCHIVO_DEMO)
        self.refrescar_todo()

    # ------------------------------------------------------- 1. Nueva medición
    def _tab_medicion(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="  Nueva medición  ")
        der = ttk.LabelFrame(tab, text="Datos de la medición", padding=10)
        der.pack(side=tk.RIGHT, fill=tk.Y, padx=(10, 0))
        izq = ttk.Frame(tab)
        izq.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        con = ttk.LabelFrame(izq, text="Conexión con el ESP32", padding=8)
        con.pack(fill=tk.X)
        ttk.Label(con, text="Puerto").pack(side=tk.LEFT)
        self.m_puerto = ttk.Combobox(con, width=34, state="readonly")
        self.m_puerto.pack(side=tk.LEFT, padx=4)
        ttk.Button(con, text="Actualizar", command=self._actualizar_puertos).pack(side=tk.LEFT)
        self.b_conectar = ttk.Button(con, text="Conectar", style="Accion.TButton", command=self.conectar)
        self.b_conectar.pack(side=tk.LEFT, padx=6)
        self.lbl_estado = ttk.Label(izq, text="Desconectado", style="Sub.TLabel")
        self.lbl_estado.pack(anchor="w", pady=(4, 0))
        self._actualizar_puertos()

        pasos = ("Pasos: 1) Espera a que los 3 sensores digan «Estable».  2) Coloca el vaso con la muestra "
                 "a la distancia fija.  3) Iniciar captura.  4) Al terminar, retira la muestra, guarda y "
                 "espera a que vuelvan a «Estable».")
        ttk.Label(izq, text=pasos, style="Sub.TLabel", wraplength=760, justify=tk.LEFT).pack(
            anchor="w", pady=(6, 0))

        vivo = ttk.Frame(izq)
        vivo.pack(fill=tk.X, pady=8)
        self.lbl_vivo = {}
        for k in CLAVES:
            info = SENSORES[k]
            caja = ttk.LabelFrame(vivo, text=f"{info['sensor']} · {info['gas']}", padding=8)
            caja.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
            tk.Frame(caja, bg=info["color"], height=4).pack(fill=tk.X, pady=(0, 4))
            ratio = ttk.Label(caja, text="Rs/R0: —", style="Valor.TLabel")
            ratio.pack(anchor="w")
            detalle = ttk.Label(caja, text="AO: — V · Rs: — kΩ", style="Sub.TLabel")
            detalle.pack(anchor="w")
            estable = ttk.Label(caja, text="Sin datos", style="Sub.TLabel")
            estable.pack(anchor="w")
            self.lbl_vivo[k] = (ratio, detalle, estable)
        self.lbl_progreso = ttk.Label(izq, style="Sub.TLabel")
        self.lbl_progreso.pack(anchor="w")

        marco = ttk.Frame(izq)
        marco.pack(fill=tk.BOTH, expand=True)
        self.g_vivo = Grafica(marco, alto=3.4, toolbar=False)
        self.ax_vivo = self.g_vivo.figura.subplots(3, 1, sharex=True)
        self._dibujar_vivo()

        # --- formulario
        self.v_muestra = tk.StringVar(value=MUESTRAS["control"]["nombre"])
        self.v_conc = tk.StringVar(value="0")
        self.v_rep = tk.StringVar(value="1")
        self.v_producto = tk.StringVar(value=MUESTRAS["control"]["producto"])
        self.v_vol = tk.StringVar(value="2")
        self.v_dist = tk.StringVar(value="2.5")
        self.v_temp = tk.StringVar()
        self.v_dur = tk.StringVar(value="60")
        self.v_ventana = tk.StringVar(value="10")
        fila = 0

        def campo(etiqueta, widget, ayuda=None):
            nonlocal fila
            ttk.Label(der, text=etiqueta).grid(row=fila, column=0, sticky="w", pady=3)
            widget.grid(row=fila, column=1, sticky="we", pady=3)
            fila += 1
            if ayuda:
                ttk.Label(der, text=ayuda, style="Sub.TLabel", font=(FUENTE, 8)).grid(
                    row=fila, column=1, sticky="w")
                fila += 1

        self.c_muestra = ttk.Combobox(der, textvariable=self.v_muestra, state="readonly", width=30,
                                      values=[m["nombre"] for m in MUESTRAS.values()])
        self.c_muestra.bind("<<ComboboxSelected>>", lambda e: self._cambio_muestra())
        campo("Muestra", self.c_muestra)
        self.c_conc = ttk.Combobox(der, textvariable=self.v_conc, width=10, state="disabled",
                                   values=[f"{c:g}" for c in CONCENTRACIONES])
        self.c_conc.bind("<<ComboboxSelected>>", lambda e: self._actualizar_repeticion())
        campo("Concentración (% v/v)", self.c_conc, "Del producto (en agua o en aire). Puedes escribir 100")
        campo("Repetición n.º", ttk.Entry(der, textvariable=self.v_rep, width=10),
              "Se sugiere sola; se puede cambiar")
        campo("Producto usado", ttk.Entry(der, textvariable=self.v_producto, width=32))
        campo("Volumen en el vaso (mL)", ttk.Entry(der, textvariable=self.v_vol, width=10))
        campo("Distancia sensor–muestra (cm)", ttk.Entry(der, textvariable=self.v_dist, width=10))
        campo("Temperatura de la muestra (°C)", ttk.Entry(der, textvariable=self.v_temp, width=10),
              "Obligatoria: la profe pidió temperatura controlada")
        self.lbl_vc = ttk.Label(der, text=f"{VC_POR_DEFECTO:.2f} V (supuesto)", style="Sub.TLabel")
        campo("Vc de los sensores", self.lbl_vc, "Lo manda el ESP32")
        ttk.Label(der, text="Notas").grid(row=fila, column=0, sticky="nw", pady=3)
        self.t_notas = tk.Text(der, width=32, height=3, font=(FUENTE, 9), relief=tk.SOLID, bd=1)
        self.t_notas.grid(row=fila, column=1, sticky="we", pady=3)
        fila += 1

        ttk.Separator(der).grid(row=fila, column=0, columnspan=2, sticky="we", pady=8)
        fila += 1
        campo("Duración de la exposición (s)", ttk.Entry(der, textvariable=self.v_dur, width=10))
        campo("Promediar los últimos (s)", ttk.Entry(der, textvariable=self.v_ventana, width=10))
        self.b_capturar = ttk.Button(der, text="Iniciar captura (muestra ya colocada)",
                                     style="Accion.TButton", command=self.iniciar_captura,
                                     state=tk.DISABLED)
        self.b_capturar.grid(row=fila, column=0, columnspan=2, sticky="we", pady=(4, 2))
        fila += 1
        self.progreso = ttk.Progressbar(der, mode="determinate")
        self.progreso.grid(row=fila, column=0, columnspan=2, sticky="we")
        fila += 1
        self.lbl_resultado = ttk.Label(der, text="Sin captura todavía", style="Sub.TLabel",
                                       justify=tk.LEFT, font=(MONO, 9))
        self.lbl_resultado.grid(row=fila, column=0, columnspan=2, sticky="w", pady=4)
        fila += 1
        botones = ttk.Frame(der)
        botones.grid(row=fila, column=0, columnspan=2, sticky="we", pady=(8, 0))
        ttk.Button(botones, text="Guardar medición", style="Accion.TButton",
                   command=self.guardar_medicion).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(botones, text="Descartar", command=self.descartar).pack(side=tk.LEFT, padx=(6, 0))
        der.columnconfigure(1, weight=1)

    def _cambio_muestra(self):
        m = NOMBRE_A_MUESTRA[self.v_muestra.get()]
        self.v_producto.set(MUESTRAS[m]["producto"])
        if m == "control":
            self.v_conc.set("0")
            self.c_conc.config(state="disabled")
        else:
            self.c_conc.config(state="normal")   # se puede escribir otro valor, p. ej. 100 (producto puro)
            if self.v_conc.get() in ("", "0"):
                self.v_conc.set(f"{CONCENTRACIONES[0]:g}")
        self._actualizar_repeticion()

    def _muestra_y_conc(self) -> tuple[str, float]:
        m = NOMBRE_A_MUESTRA[self.v_muestra.get()]
        if m == "control":
            return m, 0.0
        return m, float(self.v_conc.get())

    def _actualizar_repeticion(self):
        try:
            m, c = self._muestra_y_conc()
        except (ValueError, KeyError):
            return
        self.v_rep.set(str(self.almacen.siguiente_repeticion(m, c)))

    def _actualizar_progreso(self):
        regs = self.almacen.registros
        n_ctrl = sum(1 for r in regs if r.es_control)
        partes = [f"Controles: {n_ctrl}/{MIN_CONTROLES}"]
        for m in ("etanol", "amoniaco", "otra"):
            cuenta = [sum(1 for r in regs if r.muestra == m and abs(r.concentracion_pct - c) < 1e-9)
                      for c in CONCENTRACIONES]
            if any(cuenta):
                partes.append(f"{MUESTRAS[m]['nombre'].split(' (')[0]}: " +
                              ", ".join(f"{c:g}%×{n}" for c, n in zip(CONCENTRACIONES, cuenta)))
        if not self.res.get("listo"):
            partes.append("Rs/R0 en vivo aparece al tener al menos 2 controles guardados")
        self.lbl_progreso.config(text="   ·   ".join(partes))

    def _actualizar_puertos(self):
        puertos = listar_puertos()
        self.m_puerto["values"] = puertos
        if not self.m_puerto.get() or self.m_puerto.get() not in puertos:
            self.m_puerto.set(puertos[0])

    def conectar(self):
        if self.fuente:
            self.desconectar()
            return
        etiqueta = self.m_puerto.get()
        puerto = dispositivo_de(etiqueta)
        self.cola = queue.Queue()
        try:
            if etiqueta == PUERTO_SIMULADOR:
                self.fuente = FuenteSimulada(self.cola)
            else:
                self.fuente = FuenteSerial(self.cola, puerto)
        except Exception as e:
            self.fuente = None
            messagebox.showerror("Conexión", f"No se pudo abrir {puerto}:\n{e}")
            return
        self.fuente.iniciar()
        self._t_conexion = time.time()
        self._t_ultimo_dato = None
        self._aviso_sin_datos = False
        self.vivo_t.clear()
        for d in self.vivo_v.values():
            d.clear()
        self.b_conectar.config(text="Desconectar")
        self.b_capturar.config(state=tk.NORMAL)
        if self.fuente.simulada:
            self.lbl_estado.config(text="Conectado al simulador · las lecturas son SIMULADAS")
        elif es_bluetooth(etiqueta):
            self.lbl_estado.config(text=f"Conectando por Bluetooth a {puerto}… (puede tardar hasta 20 s)")
        else:
            self.lbl_estado.config(text=f"Conectando a {puerto}…")

    def desconectar(self):
        if self.fuente:
            self.fuente.detener()
        self.fuente = None
        if self.captura:
            self.captura = None
            self.lbl_resultado.config(text="Captura cancelada (se desconectó)")
        self._t_ultimo_dato = None
        self.b_conectar.config(text="Conectar")
        self.b_capturar.config(state=tk.DISABLED)
        self.lbl_estado.config(text="Desconectado")

    def _revisar_cola(self):
        hubo_dato = False
        try:
            while True:
                dato = self.cola.get_nowait()
                if "_error" in dato:
                    self.desconectar()
                    messagebox.showerror("Conexión", dato["_error"] + self._ayuda_conexion())
                    continue
                if "_conectado" in dato:
                    self.lbl_estado.config(text=f"Conectado a {dato['_conectado']} · esperando lecturas…")
                    continue
                if "_info" in dato:
                    self.lbl_estado.config(text=dato["_info"][:90])
                    continue
                hubo_dato = True
                self._procesar_lectura(dato)
        except queue.Empty:
            pass
        if hubo_dato:
            if self._t_ultimo_dato is None or self._aviso_sin_datos:
                self._aviso_sin_datos = False
                if self.fuente and not self.fuente.simulada:
                    self.lbl_estado.config(text="Conectado · recibiendo lecturas")
            self._t_ultimo_dato = time.time()
            self._dibujar_vivo()
        self._vigilar_conexion()
        self._after_id = self.after(200, self._revisar_cola)

    def _vigilar_conexion(self):
        if not self.fuente or self.fuente.simulada or self._aviso_sin_datos:
            return
        referencia = self._t_ultimo_dato or self._t_conexion
        espera = 25 if self._t_ultimo_dato is None else 8
        if time.time() - referencia > espera:
            self._aviso_sin_datos = True
            self.lbl_estado.config(text="Sin lecturas: ¿ESP32 encendido? ¿Puerto correcto? ¿Firmware nuevo cargado?")

    def _ayuda_conexion(self) -> str:
        if es_bluetooth(self.m_puerto.get()):
            return ("\n\nRevisa:\n• Que el ESP32 esté encendido y cerca.\n"
                    "• Que esté emparejado con la laptop (Ulceras-Sensoric).\n"
                    "• En Windows usa el puerto marcado con ★ (el 'saliente').\n"
                    "• Que ningún otro programa tenga el puerto abierto.")
        return ("\n\nRevisa:\n• Que el cable USB esté conectado.\n"
                "• Que el Monitor Serie de Arduino esté CERRADO.")

    def _leer_dato(self, dato) -> dict | None:
        """Convierte una línea del ESP32 en voltaje y Rs de los 3 sensores."""
        vc = dato.get("vc")
        if isinstance(vc, (int, float)) and vc > 0:
            self.vc_actual = float(vc)
        v, rs, sat = {}, {}, {}
        for k in CLAVES:
            vk = dato.get("v_" + k)
            if vk is None:
                return None
            v[k] = float(vk)
            rk = dato.get("rs_" + k)
            rs[k] = float(rk) if rk is not None else rs_desde_v(v[k], self.vc_actual)
            sat[k] = bool(dato.get("sat_" + k, 0))
        return {"v": v, "rs": rs, "sat": sat, "vc": self.vc_actual,
                "warmup": bool(dato.get("warmup", 0))}

    def _procesar_lectura(self, dato):
        lectura = self._leer_dato(dato)
        if lectura is None:
            self.lbl_estado.config(text="Llegan datos sin v_etoh/v_ch4/v_nh3: carga el firmware nuevo al ESP32")
            return
        ahora = time.time()
        self.vivo_t.append(ahora)
        self.lbl_vc.config(text=f"{lectura['vc']:.2f} V")
        sens = self.res.get("sensores", {}) if self.res.get("listo") else {}
        for k in CLAVES:
            self.vivo_v[k].append(lectura["v"][k])
            l_ratio, l_det, l_est = self.lbl_vivo[k]
            if k in sens:
                ratio = lectura["rs"][k] / sens[k]["r0"]
                normal = sens[k]["lim_inf"] <= ratio <= sens[k]["lim_sup"]
                l_ratio.config(text=f"Rs/R0: {ratio:.3f}" + ("" if normal else "  ⚠"))
            else:
                l_ratio.config(text="Rs/R0: —")
            l_det.config(text=f"AO: {lectura['v'][k]:.3f} V · Rs: {lectura['rs'][k] / 1000:.2f} kΩ"
                              + ("  ⚠ SATURADO" if lectura["sat"][k] else ""))
            estable = self._es_estable(k)
            deriva = self._deriva(k)
            detalle = f" (deriva {deriva[1] * 1000:.0f} mV en {VENTANA_ESTABLE_S} s)" if deriva else ""
            if estable is None:
                l_est.config(text="Midiendo estabilidad…", style="Sub.TLabel")
            elif estable:
                l_est.config(text="Estable ✔" + detalle, style="Bien.TLabel")
            else:
                l_est.config(text="Estabilizando…" + detalle, style="Mal.TLabel")
        if lectura["warmup"]:
            self.lbl_estado.config(text="Calentando sensores (3 min tras encender el ESP32)… espera antes de medir")
        if self.captura:
            c = self.captura
            c["lecturas"].append((ahora, lectura))
            transcurrido = ahora - c["inicio"]
            self.progreso["value"] = min(100, transcurrido / c["duracion"] * 100)
            if transcurrido >= c["duracion"]:
                self._terminar_captura()

    def _deriva(self, k) -> tuple[float, float] | None:
        """Cuánto se movió la línea base en la ventana: compara el promedio de los primeros
        5 s con el de los últimos 5 s. Así se mide la tendencia y no el ruido del ADC
        (que pesa mucho en un sensor con voltaje bajo, como suele estar el MQ-3).
        Devuelve (media, deriva absoluta en V)."""
        if len(self.vivo_t) < 5 or self.vivo_t[-1] - self.vivo_t[0] < VENTANA_ESTABLE_S:
            return None
        fin = self.vivo_t[-1]
        puntos = [(t, v) for t, v in zip(self.vivo_t, self.vivo_v[k]) if t >= fin - VENTANA_ESTABLE_S]
        inicio = [v for t, v in puntos if t <= fin - VENTANA_ESTABLE_S + 5]
        final = [v for t, v in puntos if t >= fin - 5]
        if not inicio or not final:
            return None
        media = statistics.fmean(v for _, v in puntos)
        return media, abs(statistics.fmean(final) - statistics.fmean(inicio))

    def _es_estable(self, k) -> bool | None:
        d = self._deriva(k)
        if d is None:
            return None
        media, deriva = d
        return deriva <= max(TOLERANCIA_ESTABLE * media, TOLERANCIA_ABS_V)

    def _dibujar_vivo(self):
        t0 = self.vivo_t[0] if self.vivo_t else time.time()
        xs = [t - t0 for t in self.vivo_t]
        for ax, k in zip(self.ax_vivo, CLAVES):
            ax.clear()
            if xs:
                ax.plot(xs, list(self.vivo_v[k]), color=SENSORES[k]["color"], linewidth=2)
            if self.captura and xs:
                ini = self.captura["inicio"] - t0
                ax.axvspan(ini, ini + self.captura["duracion"], color="#f2e6c9", alpha=0.6, zorder=0)
            ax.set_ylabel("AO (V)")
            ax.set_title(f"{SENSORES[k]['sensor']} · {SENSORES[k]['gas']}", fontsize=9)
        self.ax_vivo[-1].set_xlabel("segundos")
        self.g_vivo.canvas.draw_idle()

    def iniciar_captura(self):
        if not self.fuente:
            messagebox.showinfo("Captura", "Primero conecta el ESP32 o el simulador.")
            return
        try:
            dur = int(float(self.v_dur.get()))
            ventana = int(float(self.v_ventana.get()))
            m, conc = self._muestra_y_conc()
            if dur < 5 or ventana < 2 or ventana > dur:
                raise ValueError
        except (ValueError, KeyError):
            messagebox.showerror("Captura", "Revisa la duración (≥ 5 s), la ventana (2 s hasta la duración) "
                                            "y la concentración.")
            return
        if any(self._es_estable(k) is False for k in CLAVES):
            if not messagebox.askyesno("Captura", "Algún sensor todavía no está estable.\n"
                                                  "¿Iniciar la captura de todos modos?"):
                return
        self.captura = {"inicio": time.time(), "duracion": dur, "ventana": ventana,
                        "muestra": m, "conc": conc, "lecturas": []}
        if self.fuente.simulada:
            self.fuente.acercar(m, conc)
        self.resultado = None
        self.progreso["value"] = 0
        self.b_capturar.config(state=tk.DISABLED)
        self.lbl_resultado.config(text=f"Capturando {dur} s… no muevas la muestra")

    def _terminar_captura(self):
        c = self.captura
        self.captura = None
        self.progreso["value"] = 100
        if self.fuente and self.fuente.simulada:
            self.fuente.acercar(None)
        self.b_capturar.config(state=tk.NORMAL if self.fuente else tk.DISABLED)
        fin = c["inicio"] + c["duracion"]
        ventana = [lec for t, lec in c["lecturas"] if t >= fin - c["ventana"]]
        if not ventana:
            self.lbl_resultado.config(text="No llegaron lecturas en la ventana final. Repite la captura.")
            return
        calentando = sum(1 for lec in ventana if lec["warmup"])
        saturadas = sum(1 for lec in ventana if any(lec["sat"].values()))
        prom_v = {k: statistics.fmean(lec["v"][k] for lec in ventana) for k in CLAVES}
        prom_rs = {k: statistics.fmean(lec["rs"][k] for lec in ventana) for k in CLAVES}
        self.resultado = {"muestra": c["muestra"], "conc": c["conc"], "v": prom_v, "rs": prom_rs,
                          "n": len(ventana), "duracion": c["duracion"], "ventana": c["ventana"],
                          "saturadas": saturadas, "vc": statistics.fmean(lec["vc"] for lec in ventana),
                          "origen": "simulado" if self.fuente and self.fuente.simulada else "sensor"}
        lineas = [f"Promedio de los últimos {c['ventana']} s ({len(ventana)} lecturas):"]
        sens = self.res.get("sensores", {}) if self.res.get("listo") else {}
        for k in CLAVES:
            linea = f"{SENSORES[k]['sensor']:<7} AO {prom_v[k]:.3f} V  Rs {prom_rs[k] / 1000:7.2f} kΩ"
            if k in sens:
                ratio = prom_rs[k] / sens[k]["r0"]
                estado = "normal" if sens[k]["lim_inf"] <= ratio <= sens[k]["lim_sup"] else "ANORMAL"
                linea += f"  Rs/R0 {ratio:.3f} ({estado})"
            lineas.append(linea)
        if saturadas:
            lineas.append(f"⚠ {saturadas} lecturas SATURADAS: esta medición no se usará en el análisis")
        if calentando:
            lineas.append(f"⚠ {calentando} lecturas durante el calentamiento: mejor repítela")
        lineas.append("Retira la muestra y guarda (o descarta).")
        self.lbl_resultado.config(text="\n".join(lineas))

    def descartar(self):
        self.resultado = None
        self.lbl_resultado.config(text="Captura descartada")

    def guardar_medicion(self):
        r = self.resultado
        if not r:
            messagebox.showinfo("Guardar", "Primero haz una captura.")
            return
        try:
            m, conc = self._muestra_y_conc()
            rep = int(self.v_rep.get())
            vol = float(self.v_vol.get())
            dist = float(self.v_dist.get())
        except (ValueError, KeyError):
            messagebox.showerror("Guardar", "Revisa repetición, volumen y distancia (deben ser números).")
            return
        if (m, conc) != (r["muestra"], r["conc"]):
            messagebox.showerror("Guardar", "Cambiaste la muestra o la concentración después de capturar.\n"
                                            "Regrésalas a como estaban o repite la captura.")
            return
        temp = self.v_temp.get().strip()
        try:
            float(temp)
        except ValueError:
            messagebox.showerror("Guardar", "Escribe la temperatura de la muestra en °C "
                                            "(la profe pidió temperatura controlada).")
            return
        if r["origen"] == "simulado" and not self.almacen.es_demo:
            if not messagebox.askyesno("Dato simulado",
                                       "Esta lectura viene del SIMULADOR, no de los sensores.\n"
                                       "Se guardará marcada como 'simulado'. ¿Guardar de todos modos?"):
                return
        self.almacen.agregar(
            fecha_hora=datetime.now().strftime(FORMATO_FECHA), muestra=m, concentracion_pct=conc,
            repeticion=rep, producto=self.v_producto.get().strip(), volumen_ml=vol, distancia_cm=dist,
            temperatura_c=temp, vc_v=round(r["vc"], 3), duracion_s=r["duracion"], ventana_s=r["ventana"],
            n_lecturas=r["n"], v_etoh=round(r["v"]["etoh"], 4), v_ch4=round(r["v"]["ch4"], 4),
            v_nh3=round(r["v"]["nh3"], 4), rs_etoh=round(r["rs"]["etoh"], 1),
            rs_ch4=round(r["rs"]["ch4"], 1), rs_nh3=round(r["rs"]["nh3"], 1),
            saturadas=r["saturadas"], notas=self.t_notas.get("1.0", tk.END).strip(), origen=r["origen"])
        self.resultado = None
        self.lbl_resultado.config(text="Medición guardada ✔  Espera a que vuelva a «Estable».")
        self.refrescar_todo()

    # ------------------------------------------------------------ 2. Registros
    def _tab_registros(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="  Registros  ")
        top = ttk.Frame(tab)
        top.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(top, text="Eliminar seleccionados", command=self.eliminar_registros).pack(side=tk.LEFT)
        ttk.Label(top, text="Las mediciones se guardan en un CSV que se puede abrir en Excel.",
                  style="Sub.TLabel").pack(side=tk.LEFT, padx=12)
        cols = ("id", "fecha", "muestra", "conc", "rep", "temp", "dist", "rs_etoh", "rs_ch4", "rs_nh3",
                "sat", "origen")
        enc = ("#", "Fecha", "Muestra", "Conc. %", "Rep.", "°C", "Dist.", "Rs MQ-3 (kΩ)",
               "Rs MQ-4 (kΩ)", "Rs MQ-135 (kΩ)", "Saturadas", "Origen")
        anchos = (40, 130, 170, 60, 45, 45, 45, 95, 95, 105, 70, 70)
        self.t_regs = self._tabla(tab, cols, enc, anchos, alto=22)
        self.t_regs.configure(selectmode="extended")

    def llenar_tabla_registros(self):
        t = self.t_regs
        t.delete(*t.get_children())
        for r in reversed(self.almacen.registros):
            t.insert("", tk.END, iid=str(r.id), values=(
                r.id, r.fecha_hora[:16], MUESTRAS.get(r.muestra, {}).get("nombre", r.muestra),
                "—" if r.es_control else f"{r.concentracion_pct:g}", r.repeticion, r.temperatura_c,
                f"{r.distancia_cm:g}", f"{r.rs_etoh / 1000:.2f}", f"{r.rs_ch4 / 1000:.2f}",
                f"{r.rs_nh3 / 1000:.2f}", r.saturadas, r.origen))

    def eliminar_registros(self):
        sel = self.t_regs.selection()
        if not sel:
            return
        if messagebox.askyesno("Eliminar", f"¿Eliminar {len(sel)} medición(es)? No se puede deshacer."):
            self.almacen.eliminar({int(i) for i in sel})
            self.refrescar_todo()

    # ------------------------------------------------------------- 3. Análisis
    def _tab_analisis(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="  Análisis (Rs/R0, μ ± 3σ, ROC)  ")
        top = ttk.Frame(tab)
        top.pack(fill=tk.X)
        ttk.Label(top, text="Curva ROC: control contra").pack(side=tk.LEFT)
        self.a_comparar = ttk.Combobox(top, state="readonly", width=22, values=list(OPCIONES_ROC))
        self.a_comparar.current(0)
        self.a_comparar.bind("<<ComboboxSelected>>", lambda e: self.refrescar_todo())
        self.a_comparar.pack(side=tk.LEFT, padx=(4, 12))
        ttk.Button(top, text="Recalcular", command=self.refrescar_todo).pack(side=tk.LEFT)
        ttk.Button(top, text="Exportar resultados (CSV + gráficas)…", style="Accion.TButton",
                   command=self.exportar).pack(side=tk.LEFT, padx=8)

        cuerpo = ttk.PanedWindow(tab, orient=tk.HORIZONTAL)
        cuerpo.pack(fill=tk.BOTH, expand=True, pady=(8, 0))
        izq = ttk.Frame(cuerpo)
        der = ttk.Frame(cuerpo)
        cuerpo.add(izq, weight=2)
        cuerpo.add(der, weight=3)

        resumen = ttk.LabelFrame(izq, text="Control y punto de corte", padding=6)
        resumen.pack(fill=tk.X)
        self.lbl_resumen = ttk.Label(resumen, justify=tk.LEFT, font=(MONO, 9))
        self.lbl_resumen.pack(anchor="w")
        grupos = ttk.LabelFrame(izq, text="Rs/R0 promedio por muestra", padding=4)
        grupos.pack(fill=tk.BOTH, expand=True, pady=(8, 0))
        cols = ("muestra", "n", "etoh", "ch4", "nh3", "anormal")
        enc = ("Muestra", "n", "MQ-3", "MQ-4", "MQ-135", "% anormal")
        self.t_grupos = self._tabla(grupos, cols, enc, (130, 35, 70, 70, 70, 75), alto=10)
        ttk.Label(izq, text="Normal = Rs/R0 dentro de μ ± 3σ del control (en cada sensor).\n"
                            "% anormal combinado = al menos un sensor fuera de su rango.",
                  style="Sub.TLabel", justify=tk.LEFT).pack(anchor="w", pady=(4, 0))
        self.g_analisis = Grafica(der, alto=6.6)

    def dibujar_analisis(self):
        res = self.res
        g = self.g_analisis
        g.figura.clear()
        self.t_grupos.delete(*self.t_grupos.get_children())
        if not res.get("listo"):
            self.lbl_resumen.config(text=res.get("mensaje", "Sin datos todavía."))
            ax = g.figura.subplots()
            ax.axis("off")
            ax.text(0.5, 0.5, "Guarda al menos 2 mediciones del control\n(la profe pidió 15) para ver el análisis.",
                    ha="center", va="center", color=TEXTO_2, transform=ax.transAxes)
            g.canvas.draw_idle()
            return

        lineas = []
        if not res["suficientes"]:
            lineas.append(f"⚠ Solo {res['n_controles']} controles; la profe pidió al menos {MIN_CONTROLES}.")
        if res["excluidos"]:
            lineas.append(f"⚠ {len(res['excluidos'])} mediciones excluidas por lecturas saturadas.")
        lineas.append(f"{'Sensor':<8}{'R0 (kΩ)':>9}{'μ':>8}{'σ':>8}{'Normal entre':>21}")
        for k in CLAVES:
            s = res["sensores"][k]
            lineas.append(f"{SENSORES[k]['sensor']:<8}{s['r0'] / 1000:>9.2f}{s['mu']:>8.3f}{s['sigma']:>8.3f}"
                          f"   {s['lim_inf']:.3f} – {s['lim_sup']:.3f}")
        lineas.append("")
        lineas.append(f"ROC ({res['n_controles']} controles vs {res['n_positivos']} muestras):")
        lineas.append(f"{'':<11}{'AUC':>6}{'Corte':>8}{'Sens.':>7}{'Espec.':>8}   con 3σ (sens/espec)")
        for k in CLAVES + ["combinado"]:
            nombre = "Combinado" if k == "combinado" else SENSORES[k]["sensor"]
            roc = res["roc"].get(k)
            if roc:
                lineas.append(f"{nombre:<11}{roc['auc']:>6.2f}{roc['corte']:>7.2f}σ{roc['sensibilidad']:>7.2f}"
                              f"{roc['especificidad']:>8.2f}   {formatear(roc['sens_3s'], 2)}/"
                              f"{formatear(roc['espec_3s'], 2)}")
            else:
                lineas.append(f"{nombre:<11}  faltan mediciones de muestras")
        lineas.append("Corte = distancia al control en σ que mejor separa (índice de Youden).")
        self.lbl_resumen.config(text="\n".join(lineas))

        for gr in res["grupos"]:
            self.t_grupos.insert("", tk.END, values=(
                gr["etiqueta"], gr["n"],
                *[formatear(gr["sensores"][k]["media"]) for k in CLAVES],
                f"{gr['pct_anormal_comb']:.0f} %"))

        gs = g.figura.add_gridspec(2, 3, height_ratios=[1, 1.1])
        concs = sorted(set(CONCENTRACIONES) | {f["registro"].concentracion_pct for f in res["filas"]
                                               if not f["registro"].es_control})
        categorias = ["Control"] + [f"{c:g} %" for c in concs]
        posicion = {0.0: 0, **{c: i + 1 for i, c in enumerate(concs)}}
        desplaz = {"control": 0.0, "etanol": -0.15, "amoniaco": 0.15, "otra": 0.0}
        for j, k in enumerate(CLAVES):
            ax = g.figura.add_subplot(gs[0, j])
            s = res["sensores"][k]
            ax.axhspan(s["lim_inf"], s["lim_sup"], color="#e8e6df", zorder=0, label="Normal (μ ± 3σ)")
            ax.axhline(s["mu"], color=TEXTO_2, linewidth=0.8, zorder=1)
            usados = set()
            for f in res["filas"]:
                r = f["registro"]
                c = 0.0 if r.es_control else r.concentracion_pct
                if c not in posicion:
                    continue
                etiqueta = MUESTRAS[r.muestra]["nombre"].split(" (")[0] if r.muestra not in usados else None
                usados.add(r.muestra)
                ax.plot(posicion[c] + desplaz.get(r.muestra, 0), f["ratio"][k], "o", markersize=4,
                        color=MUESTRAS[r.muestra]["color"], alpha=0.8, label=etiqueta, zorder=2)
            ax.set_xticks(range(len(categorias)))
            ax.set_xticklabels(categorias, fontsize=8)
            ax.set_title(f"{SENSORES[k]['sensor']} · Rs/R0")
            if j == 0:
                ax.set_ylabel("Rs / R0")
                ax.legend(fontsize=7, loc="lower left")
        ax = g.figura.add_subplot(gs[1, :])
        ax.plot([0, 1], [0, 1], color=REJILLA, linestyle="--", linewidth=1)
        for k in CLAVES + ["combinado"]:
            roc = res["roc"].get(k)
            if not roc:
                continue
            color = TEXTO if k == "combinado" else SENSORES[k]["color"]
            nombre = "Combinado (3 sensores)" if k == "combinado" else SENSORES[k]["sensor"]
            ax.plot(roc["fpr"], roc["tpr"], color=color, linewidth=2.4 if k == "combinado" else 1.8,
                    label=f"{nombre} · AUC {roc['auc']:.2f}")
            ax.plot(1 - roc["especificidad"], roc["sensibilidad"], "o", color=color, markersize=6)
        ax.set_xlim(-0.02, 1.02)
        ax.set_ylim(-0.02, 1.02)
        ax.set_xlabel("1 − especificidad (controles marcados como anormales)")
        ax.set_ylabel("Sensibilidad")
        ax.set_title("Curva ROC: control contra muestras (punto = corte elegido)")
        if any(res["roc"].get(k) for k in CLAVES + ["combinado"]):
            ax.legend(fontsize=8, loc="lower right")
        else:
            ax.text(0.5, 0.5, "Faltan mediciones de muestras para la curva ROC", ha="center",
                    va="center", color=TEXTO_2, transform=ax.transAxes)
        g.canvas.draw_idle()

    def exportar(self):
        if not self.res.get("listo"):
            messagebox.showinfo("Exportar", "Todavía no hay análisis (faltan mediciones del control).")
            return
        ruta = filedialog.asksaveasfilename(
            initialdir=CARPETA, defaultextension=".csv", filetypes=[("CSV", "*.csv")],
            initialfile=f"resultados_{datetime.now():%Y%m%d_%H%M}.csv")
        if not ruta:
            return
        exportar_resultados(self.res, ruta)
        png = os.path.splitext(ruta)[0] + ".png"
        self.g_analisis.figura.savefig(png, dpi=200)
        messagebox.showinfo("Exportar", f"Se guardaron:\n{os.path.basename(ruta)}\n{os.path.basename(png)}")

    def _cerrar(self):
        self.after_cancel(self._after_id)
        self.desconectar()
        self.destroy()


def main():
    p = argparse.ArgumentParser(description="GUI de mediciones Ulceras-Sensoric")
    p.add_argument("--archivo", default=ARCHIVO_DEFAULT, help="CSV de mediciones")
    p.add_argument("--demo", action="store_true", help="Generar y abrir datos simulados")
    a = p.parse_args()
    if a.demo:
        generar_demo(ARCHIVO_DEMO)
        a.archivo = ARCHIVO_DEMO
    App(a.archivo).mainloop()


if __name__ == "__main__":
    main()
