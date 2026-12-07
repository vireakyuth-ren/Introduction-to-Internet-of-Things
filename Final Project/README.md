# Smart Bin Dashboard

This Docker Compose stack connects the host application to Mosquitto over MQTT,
uses Node-RED to write readings to InfluxDB, and displays current fill levels
and history in Grafana.

## Start the services

From this directory:

1. Copy `.env.example` to `.env` and replace the example passwords and token.
2. Start the stack:

   ```sh
   docker compose up -d
   ```

3. Run the Python application from this directory so it can find the model and
   connect to the local MQTT broker:

   ```sh
   source venv/bin/activate
   python smart_bin.py
   ```

Open the Smart Bin Grafana dashboard at
<http://localhost:3001/d/smart-bin-fill/smart-bin-fill-levels>. Sign in using
the Grafana username and password from `.env`. Node-RED is at
<http://localhost:1880>; InfluxDB is at <http://localhost:8086>.

## Data flow

The ESP32 reports fill readings to `smart_bin.py`. The Python app publishes
the JSON payload to MQTT topic `smartbin/fill`. Node-RED converts the values
into an InfluxDB point named `bin_fill`, with `organic`, `recyclable`, and
`general` percentage fields. Grafana provisions a dashboard with a gauge for
each bin and a fill-history chart.

The MQTT listener is configured for local development without authentication.
Mosquitto's host port is bound to `127.0.0.1`, so it is not exposed to the
local network.

Useful commands:

```sh
docker compose ps
docker compose logs -f nodered influxdb
docker compose down
```

If the dashboard has no readings, check that the ESP32 is running `main.py`,
that `smart_bin.py` reports the MQTT connection, and that Node-RED has no
InfluxDB write errors in its Debug sidebar.
