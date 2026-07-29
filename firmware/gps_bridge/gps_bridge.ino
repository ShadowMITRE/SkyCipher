#include <HardwareSerial.h>

// UART1 receives NMEA from the GPS. UART0 forwards it to the Raspberry Pi.
constexpr uint32_t kPiBaud = 115200;
constexpr uint32_t kGpsBaud = 9600;
constexpr int kPiTxPin = 16;
constexpr int kGpsRxPin = 20;

HardwareSerial gps_serial(1);
HardwareSerial pi_serial(0);

void setup() {
  // Configure the Pi-facing and GPS-facing UARTs, then announce bridge readiness.
  pi_serial.begin(kPiBaud, SERIAL_8N1, -1, kPiTxPin);
  gps_serial.begin(kGpsBaud, SERIAL_8N1, kGpsRxPin, -1);
  delay(2000);
  pi_serial.println("ESP32 GPS Transmitter Initialized");
}

void loop() {
  // Forward every available GPS byte immediately to keep latency low and avoid
  // buffering a partial NMEA sentence on the bridge.
  while (gps_serial.available() > 0) {
    pi_serial.write(gps_serial.read());
  }
}
