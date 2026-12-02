ULCERAS-SENSORIC · GUI Y FIRMWARE CON EL PROTOCOLO DE LA PROFESORA
====================================================================

Archivos:
  ulceras_sensoric_esp32.ino  firmware para el ESP32 (cárgalo con Arduino IDE, placa "ESP32 Dev Module")
  ulceras_gui.py              la interfaz (ejecuta este)
  datos.py                    guardado en CSV y análisis (R0, Rs/R0, mu ± 3 sigma, ROC)
  fuentes.py                  conexión con el ESP32 por USB/Bluetooth y simulador

Instalar y ejecutar (en la carpeta de los archivos):
  pip install matplotlib pyserial
  python ulceras_gui.py            -> guarda en mediciones.csv
  python ulceras_gui.py --demo     -> abre datos SIMULADOS para ver cómo funciona

El CSV anterior (registros.csv, en ppm) no es compatible: el nuevo guarda los 3 sensores por
medición y no usa ppm.

ANTES DE MEDIR
1. Carga el firmware nuevo al ESP32. Cierra el Monitor Serie de Arduino antes de abrir la GUI.
2. Revisa los pines: MQ-3 -> GPIO32, MQ-4 -> GPIO35, MQ-135 -> GPIO34. Prueba: acerca
   alcohol y debe subir sobre todo la tarjeta del MQ-3. Si sube otra, los cables están cruzados.
3. Si en algún momento aparece "SATURADO", esa lectura pasó el límite del ESP32 (~3 V).
   Esas mediciones se excluyen solas del análisis. Para evitarlo, agrega una resistencia de
   10 kΩ de cada pin a GND y pon R_BOT = 10000.0f en el firmware. No mezcles datos tomados
   antes y después de ese cambio.

CÓMO MEDIR (pestaña "Nueva medición")
1. Conectar -> elige el puerto del ESP32.
2. Espera a que los 3 sensores digan "Estable ✔".
3. Elige la muestra (primero el Control), la concentración y escribe la temperatura.
4. Coloca el vaso con 2 mL bajo el sensor a 2.5 cm y presiona "Iniciar captura".
5. Al terminar (60 s), retira el vaso, revisa el resultado y presiona "Guardar medición".
   La repetición sube sola.
6. Espera a que vuelva a "Estable" antes de la siguiente.

Orden: 15 controles o más -> etanol 1, 5, 15, 30 % -> amoníaco 1, 5, 15, 30 %.

ANÁLISIS (pestaña "Análisis")
- R0 de cada sensor = promedio de Rs en los controles.
- Rs/R0 de cada medición; normal = dentro de mu ± 3 sigma del control; anormal = fuera.
- Gráficas de Rs/R0 por concentración y curva ROC por sensor y combinada (los 3 sensores),
  con el punto de corte que mejor separa (índice de Youden).
- "Exportar resultados" guarda un CSV para Excel y una imagen con las gráficas.
