/*
 * Proyecto Ulceras-Sensoric — Firmware ESP32 (versión para el protocolo de la profesora)
 * --------------------------------------------------------------------------------------
 * Lee los tres sensores MQ AL MISMO TIEMPO y manda a la GUI una línea JSON por lectura,
 * por USB y por Bluetooth:
 *
 *   {"ms":12345,"warmup":0,"vc":4.700,
 *    "v_etoh":0.812,"v_ch4":0.640,"v_nh3":0.233,
 *    "rs_etoh":4789.2,"rs_ch4":6343.1,"rs_nh3":19172.0,
 *    "sat_etoh":0,"sat_ch4":0,"sat_nh3":0}
 *
 *   etoh = etanol (MQ-3)   ch4 = metano (MQ-4)   nh3 = amoniaco (MQ-135)
 *   v_*   = voltaje real en la salida AO del módulo (V)
 *   rs_*  = resistencia del sensor Rs (ohm). La GUI calcula Rs/R0 con R0 = promedio
 *           de Rs en el control (solución salina), como pidió la profesora.
 *   sat_* = 1 si la lectura llegó al límite del ADC del ESP32 (~3.0 V): esa lectura
 *           NO es confiable (la concentración real puede ser mayor).
 *
 * Ya NO se calculan ppm ni se usa el comando CAL: la profesora pidió trabajar con
 * Rs/R0 respecto al control, no con ppm.
 *
 * Las líneas que empiezan con '#' son mensajes informativos.
 *
 * ---------------------------------------------------------------------------------
 * CIRCUITO ACTUAL (el que tienen armado):
 *   - Los tres módulos se alimentan del pin 5V del ESP32.
 *   - Cada AO pasa por UNA resistencia de 10 kΩ en serie hasta su pin:
 *       MQ-3   (etanol)   AO -> 10 kΩ -> GPIO32
 *       MQ-4   (metano)   AO -> 10 kΩ -> GPIO35
 *       MQ-135 (amoniaco) AO -> 10 kΩ -> GPIO34
 *   - No hay resistencia del pin a GND, así que NO hay divisor: el pin recibe el
 *     voltaje completo de AO. La resistencia en serie limita la corriente, pero el ADC
 *     del ESP32 solo mide hasta ~3.1 V: arriba de eso la lectura se "satura".
 *
 * RECOMENDADO: agregar una segunda resistencia de 10 kΩ de cada pin a GND (divisor a la
 * mitad). Así nunca se satura y el pin queda protegido. Si lo hacen, cambien
 * R_BOT a 10000.0f y NO mezclen datos tomados antes y después del cambio.
 *
 * Vc (voltaje que alimenta los sensores): el pin 5V del ESP32 da algo menos de 5 V
 * (pasa por un diodo). Sin multímetro se usa VC_NOMINAL = 4.7 V. Para Rs/R0 el error
 * es pequeño y, sobre todo, es el mismo en todas las mediciones.
 * OPCIONAL (medirlo con el propio ESP32): 5V -> 10 kΩ -> GPIO33 -> 10 kΩ -> GND
 * y poner VC_PIN = 33.
 * ---------------------------------------------------------------------------------
 *
 * Bluetooth: el ESP32 aparece como "Ulceras-Sensoric". Solo funciona en el ESP32
 * "clásico" / DevKit. Si al compilar sale "Sketch too big": Herramientas ->
 * Partition Scheme -> "Huge APP (3MB No OTA/1MB SPIFFS)".
 * Si alimentan los sensores desde el ESP32, pueden poner USAR_BLUETOOTH = false para
 * que el ESP32 consuma menos corriente.
 *
 * Comandos (terminar con Enter):  INT <ms>  |  HELP
 */

#include <Arduino.h>
#include <BluetoothSerial.h>
#include <stdarg.h>
#include <math.h>

// ======================= CONFIGURACIÓN =======================

const bool  USAR_BLUETOOTH = true;
const char* BT_NAME = "Ulceras-Sensoric";

// Resistencias en cada salida AO (ohms)
const float R_TOP = 10000.0f;   // de AO al pin del ESP32 (la que ya tienen)
const float R_BOT = 0.0f;       // del pin a GND. 0 = no hay (circuito actual). 10000 si la agregan.

// Voltaje que alimenta los sensores
const float VC_NOMINAL = 4.7f;  // pin 5V del ESP32 después de su diodo (sin multímetro)
const int   VC_PIN     = -1;    // -1 = no se mide. 33 si arman el divisor 10k/10k para medirlo.

// Resistencia de carga RL de cada módulo (se cancela al calcular Rs/R0; no hace falta medirla)
const float RL_MODULO = 1000.0f;

// Pines (solo ADC1: GPIO32-39)
const uint8_t PIN_ETOH = 32;    // MQ-3
const uint8_t PIN_CH4  = 35;    // MQ-4
const uint8_t PIN_NH3  = 34;    // MQ-135

// Calentamiento cada vez que se prende el ESP32 (además del precalentamiento de 24 h)
const uint32_t WARMUP_MS = 3UL * 60UL * 1000UL;   // 3 minutos

const uint16_t SAMPLES_PER_READ = 32;   // promedio de lecturas del ADC por cada dato
const float    V_ADC_SATURA     = 3.0f; // arriba de esto el ADC del ESP32 ya no es confiable

// ======================= SENSORES =======================

struct GasSensor {
  const char* key;
  const char* model;
  uint8_t pin;
  float lastV;     // voltaje en AO (V)
  float lastRs;    // Rs (ohm)
  bool  lastSat;   // lectura saturada
};

GasSensor sensors[] = {
  {"etoh", "MQ-3",   PIN_ETOH, 0, 0, false},
  {"ch4",  "MQ-4",   PIN_CH4,  0, 0, false},
  {"nh3",  "MQ-135", PIN_NH3,  0, 0, false},
};
const uint8_t N_SENSORS = sizeof(sensors) / sizeof(sensors[0]);

#if !defined(CONFIG_BT_ENABLED) || !defined(CONFIG_BLUEDROID_ENABLED)
#error "Bluetooth no disponible: elige la tarjeta 'ESP32 Dev Module' (ESP32 clasico)."
#endif

BluetoothSerial SerialBT;
uint32_t intervalMs = 1000;
uint32_t lastReadMs = 0;
uint32_t bootMs = 0;
float    vcActual = VC_NOMINAL;
String inputUsb;
String inputBt;

// ======================= MEDICIÓN =======================

// Factor para pasar del voltaje en el pin al voltaje real en AO
float factorDivisor() {
  if (R_BOT <= 0.0f) return 1.0f;            // sin resistencia a GND: el pin ve todo AO
  return (R_TOP + R_BOT) / R_BOT;
}

// Promedio del voltaje en el pin (mV ya corregidos con la calibración de fábrica)
float readPinVoltage(uint8_t pin) {
  uint32_t sumMv = 0;
  for (uint16_t i = 0; i < SAMPLES_PER_READ; i++) {
    sumMv += analogReadMilliVolts(pin);
    delayMicroseconds(200);
  }
  return (sumMv / (float)SAMPLES_PER_READ) / 1000.0f;
}

// RL efectiva: si hay divisor, queda en paralelo con la RL del módulo
float effectiveRL() {
  if (R_BOT <= 0.0f) return RL_MODULO;
  float rDiv = R_TOP + R_BOT;
  return (RL_MODULO * rDiv) / (RL_MODULO + rDiv);
}

// Rs = RL * (Vc - Vout) / Vout
float computeRs(float vOut) {
  if (vOut < 0.01f) vOut = 0.01f;
  if (vOut > vcActual - 0.01f) vOut = vcActual - 0.01f;
  return effectiveRL() * (vcActual - vOut) / vOut;
}

void readVc() {
  if (VC_PIN < 0) { vcActual = VC_NOMINAL; return; }
  vcActual = readPinVoltage((uint8_t)VC_PIN) * 2.0f;   // divisor 10k/10k
}

void readSensor(GasSensor& s) {
  float vPin = readPinVoltage(s.pin);
  s.lastSat = vPin >= V_ADC_SATURA;
  s.lastV   = vPin * factorDivisor();
  s.lastRs  = computeRs(s.lastV);
}

// ======================= SALIDA (USB + BLUETOOTH) =======================

void sendBoth(const char* text, size_t len) {
  Serial.write((const uint8_t*)text, len);
  if (USAR_BLUETOOTH && SerialBT.hasClient()) SerialBT.write((const uint8_t*)text, len);
}

void say(const char* fmt, ...) {
  char buf[200];
  va_list args;
  va_start(args, fmt);
  int n = vsnprintf(buf, sizeof(buf), fmt, args);
  va_end(args);
  if (n < 0) return;
  if (n >= (int)sizeof(buf)) n = sizeof(buf) - 1;
  sendBoth(buf, n);
}

int jsonNumber(char* out, size_t size, float v, uint8_t decimals) {
  if (isnan(v) || isinf(v)) return snprintf(out, size, "null");
  return snprintf(out, size, "%.*f", decimals, v);
}

void sendReading() {
  bool warm = (millis() - bootMs) < WARMUP_MS;
  char line[320];
  size_t n = 0;
  n += snprintf(line + n, sizeof(line) - n, "{\"ms\":%lu,\"warmup\":%d,\"vc\":%.3f",
                (unsigned long)millis(), warm ? 1 : 0, vcActual);
  for (uint8_t i = 0; i < N_SENSORS && n < sizeof(line); i++) {
    n += snprintf(line + n, sizeof(line) - n, ",\"v_%s\":", sensors[i].key);
    if (n < sizeof(line)) n += jsonNumber(line + n, sizeof(line) - n, sensors[i].lastV, 3);
  }
  for (uint8_t i = 0; i < N_SENSORS && n < sizeof(line); i++) {
    n += snprintf(line + n, sizeof(line) - n, ",\"rs_%s\":", sensors[i].key);
    if (n < sizeof(line)) n += jsonNumber(line + n, sizeof(line) - n, sensors[i].lastRs, 1);
  }
  for (uint8_t i = 0; i < N_SENSORS && n < sizeof(line); i++) {
    n += snprintf(line + n, sizeof(line) - n, ",\"sat_%s\":%d", sensors[i].key,
                  sensors[i].lastSat ? 1 : 0);
  }
  if (n < sizeof(line)) n += snprintf(line + n, sizeof(line) - n, "}\n");
  if (n >= sizeof(line)) n = sizeof(line) - 1;
  sendBoth(line, n);
}

// ======================= COMANDOS =======================

void printHelp() {
  say("# Comandos: INT <ms> | HELP\n");
}

void handleCommand(String cmd) {
  cmd.trim();
  cmd.toUpperCase();
  if (cmd.startsWith("INT")) {
    long v = cmd.substring(3).toInt();
    if (v >= 200 && v <= 60000) {
      intervalMs = (uint32_t)v;
      say("# Intervalo = %lu ms\n", (unsigned long)intervalMs);
    } else {
      say("# Uso: INT <200-60000>\n");
    }
  } else if (cmd == "CAL" || cmd == "R0") {
    say("# Este firmware ya no usa CAL/R0: el R0 lo calcula la GUI con el control.\n");
  } else if (cmd == "HELP" || cmd.length() == 0) {
    printHelp();
  } else {
    say("# Comando no reconocido. Escribe HELP\n");
  }
}

void readCommands(Stream& port, String& buffer) {
  while (port.available()) {
    char c = (char)port.read();
    if (c == '\n' || c == '\r') {
      if (buffer.length() > 0) handleCommand(buffer);
      buffer = "";
    } else if (buffer.length() < 64) {
      buffer += c;
    }
  }
}

void printWelcome() {
  say("# Ulceras-Sensoric ESP32 listo%s\n", USAR_BLUETOOTH ? " (USB + Bluetooth)" : " (USB)");
  for (uint8_t i = 0; i < N_SENSORS; i++) {
    say("# %s -> %s en GPIO%d\n", sensors[i].key, sensors[i].model, sensors[i].pin);
  }
  say("# Divisor: %s | Vc %s %.2f V\n", R_BOT <= 0.0f ? "sin resistencia a GND" : "si",
      VC_PIN < 0 ? "supuesto" : "medido", vcActual);
  uint32_t elapsed = millis() - bootMs;
  if (elapsed < WARMUP_MS) {
    say("# Calentando sensores, faltan %lu s...\n", (unsigned long)((WARMUP_MS - elapsed) / 1000));
  }
  printHelp();
}

// ======================= SETUP / LOOP =======================

bool btClientBefore = false;

void setup() {
  Serial.begin(115200);
  delay(300);
  analogReadResolution(12);
  analogSetAttenuation(ADC_11db);   // rango de entrada ~0-3.1 V
  bootMs = millis();

  if (USAR_BLUETOOTH) {
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
    SerialBT.enableSSP(false, false);
#else
    SerialBT.enableSSP();
#endif
    if (!SerialBT.begin(BT_NAME)) {
      Serial.println("# ERROR: no se pudo iniciar el Bluetooth");
    }
  }
  readVc();
  printWelcome();
}

void loop() {
  readCommands(Serial, inputUsb);
  if (USAR_BLUETOOTH) {
    readCommands(SerialBT, inputBt);
    bool btClient = SerialBT.hasClient();
    if (btClient && !btClientBefore) {
      delay(200);
      printWelcome();
    }
    btClientBefore = btClient;
  }

  if (millis() - lastReadMs >= intervalMs) {
    lastReadMs = millis();
    readVc();
    for (uint8_t i = 0; i < N_SENSORS; i++) readSensor(sensors[i]);
    sendReading();
  }
}
