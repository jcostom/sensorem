# sensorem
Reading SwitchBot sensors and storing data in InfluxDB

Every `sleeptime` seconds, sensorem reads each SwitchBot Meter listed in its config file and writes the temperature (`degF`) and humidity (`rH`) to InfluxDB 2.x, one measurement per sensor, named after the sensor.

## Configuration

Settings live in a JSON file, `/config/config.json` by default (set `CONFIG` to use another path). See [config/config.json](config/config.json) for the format:

- `config`: `influx_url`, `influx_token`, `influx_org`, `influx_bucket`, `switchbot_token`, `switchbot_secret` (all required), and `sleeptime` in seconds (default 300).
- `sensors`: one entry per meter, `"measurement-name": {"devid": "SwitchBot device ID"}`.

Mount the folder holding it at `/config`; see [example-docker-compose.yaml](example-docker-compose.yaml). `DEBUG=1` gives more detail in the logs.

sensorem checks the file at startup and exits with a clear message if something is missing. If a sensor or InfluxDB can't be reached, it logs a warning and carries on with the other sensors.

SwitchBot allows 10,000 API calls a day, one per sensor per reading; sensorem warns at startup if your sensors and `sleeptime` would go over.

## Health check

The image has a Docker HEALTHCHECK: the container shows as `unhealthy` if no reading has been stored for 2 x `sleeptime` plus 5 minutes.
