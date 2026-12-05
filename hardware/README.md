# ESP32 street sensor

`esp32_sensors/esp32_sensors.ino` reads a DHT11/DHT22 (temperature + humidity, GPIO 4) and an
analog water level sensor (GPIO 1) and sends them to the website every 10 seconds
(`POST /sensors/reading`). See the comments at the top of the sketch for wiring and the
Arduino IDE steps. The website shows them on the **Sensors** page. The sensor is not tied to a
street: wet, flooded or icy readings make all roads slower in the map's route planning.

Calibrate the water sensor: open the Serial Monitor, note `water_raw` when dry and when the
sensor is in water up to its line, and put those numbers in `config.py`
(`WATER_RAW_DRY`, `WATER_RAW_WET`).
