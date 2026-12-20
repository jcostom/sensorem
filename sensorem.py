#!/usr/bin/env python3
"""sensorem - read SwitchBot Meters and store the readings in InfluxDB."""

import hmac
import json
import logging
import os
import secrets
import signal
import sys
import threading
import time
from base64 import b64encode
from hashlib import sha256

import requests
from influxdb_client import InfluxDBClient
from influxdb_client.client.write_api import SYNCHRONOUS

VER = '3.3.0'
USER_AGENT = f'sensorem.py/{VER}'
HEARTBEAT = '/tmp/sensorem.heartbeat'
SWITCHBOT_URL = 'https://api.switch-bot.com/v1.1/devices/{}/status'
SWITCHBOT_DAILY_LIMIT = 10_000  # API calls per day
HTTP_TIMEOUT = (5, 30)  # (connect, read) seconds for SwitchBot
INFLUX_TIMEOUT = 30_000  # milliseconds

logger = logging.getLogger('sensorem')


# --- Configuration ---

def load_config(path: str) -> dict:
    """Read and check config.json; raises ValueError with a clear message."""
    try:
        with open(path) as f:
            cfg = json.load(f)
    except OSError as e:
        raise ValueError(f'cannot read {path}: {e.strerror}')
    except json.JSONDecodeError as e:
        raise ValueError(f'{path} is not valid JSON ({e})')

    c = cfg.get('config') if isinstance(cfg, dict) else None
    sensors = cfg.get('sensors') if isinstance(cfg, dict) else None
    if not isinstance(c, dict) or not isinstance(sensors, dict):
        raise ValueError(f'{path} needs a "config" and a "sensors" section')
    keys = ('influx_url', 'influx_token', 'influx_org', 'influx_bucket',
            'switchbot_token', 'switchbot_secret')
    missing = [k for k in keys if not c.get(k)]
    if missing:
        raise ValueError(f'config section is missing {", ".join(missing)}')
    try:
        sleeptime = int(c.get('sleeptime', 300))
    except (TypeError, ValueError):
        raise ValueError('sleeptime must be a number of seconds')
    if sleeptime < 1:
        raise ValueError('sleeptime must be at least 1')
    if not sensors:
        raise ValueError('sensors section is empty')
    bad = [name for name, v in sensors.items()
           if not isinstance(v, dict) or not v.get('devid')]
    if bad:
        raise ValueError(f'sensor(s) without a devid: {", ".join(bad)}')

    calls = 86400 // sleeptime * len(sensors)
    if calls > SWITCHBOT_DAILY_LIMIT:
        logger.warning(f'{len(sensors)} sensors every {sleeptime}s make about {calls} '
                       f'SwitchBot API calls a day; SwitchBot allows '
                       f'{SWITCHBOT_DAILY_LIMIT}. Raise sleeptime.')
    return {**{k: c[k] for k in keys}, 'sleeptime': sleeptime,
            'sensors': {name: v['devid'] for name, v in sensors.items()}}


# --- SwitchBot ---

class SwitchBotError(Exception):
    """SwitchBot answered, but not with a usable reading."""


def switchbot_status(devid: str, secret: str, token: str) -> dict:
    nonce = secrets.token_urlsafe()
    t = str(int(round(time.time() * 1000)))
    sign = b64encode(hmac.new(secret.encode(), msg=f'{token}{t}{nonce}'.encode(),
                              digestmod=sha256).digest()).decode()
    r = requests.get(SWITCHBOT_URL.format(devid), timeout=HTTP_TIMEOUT,
                     headers={'Authorization': token, 't': t, 'sign': sign,
                              'nonce': nonce, 'User-Agent': USER_AGENT})
    r.raise_for_status()
    data = r.json()
    # SwitchBot reports its own errors (bad device ID, daily limit, ...)
    # with HTTP 200 and a statusCode other than 100.
    if data.get('statusCode') != 100:
        raise SwitchBotError(f'SwitchBot statusCode {data.get("statusCode")}: '
                             f'{data.get("message")}')
    return data.get('body') or {}


def c2f(celsius: float) -> float:
    return (celsius * 9 / 5) + 32


def read_meter(devid: str, secret: str, token: str) -> tuple[float, float]:
    """(degrees F, relative humidity) from a SwitchBot Meter."""
    body = switchbot_status(devid, secret, token)
    try:
        return round(c2f(float(body['temperature'])), 1), float(body['humidity'])
    except (KeyError, TypeError, ValueError):
        raise SwitchBotError(f'no temperature/humidity in the reply: {body}')


# --- Health ---

def touch_heartbeat() -> None:
    try:
        with open(HEARTBEAT, 'w') as f:
            f.write(str(time.time()))
    except OSError:
        pass


def healthcheck() -> int:
    """Exit status for Docker's HEALTHCHECK: 0 if a reading was stored recently.

    The allowed age comes from config.json's sleeptime."""
    try:
        with open(os.getenv('CONFIG') or '/config/config.json') as f:
            interval = int(json.load(f)['config'].get('sleeptime', 300))
        age = time.time() - os.path.getmtime(HEARTBEAT)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return 1
    return 0 if age < 2 * interval + 300 else 1


# --- Main loop ---

def cycle(c: dict, write_api) -> bool:
    """Read every sensor and store it. True if at least one reading was stored.
    One sensor failing doesn't stop the others."""
    stored = False
    for name, devid in c['sensors'].items():
        try:
            deg_f, rel_hum = read_meter(devid, c['switchbot_secret'], c['switchbot_token'])
        except (requests.RequestException, SwitchBotError) as e:
            logger.warning(f'Could not read sensor {name}: {e}')
            continue
        logger.debug(f'{name}: {deg_f}F, {rel_hum}% rH')
        try:
            write_api.write(bucket=c['influx_bucket'], record=[
                {'measurement': name, 'fields': {'degF': deg_f, 'rH': rel_hum}}])
            stored = True
        except Exception as e:
            logger.warning(f'Could not write {name} to InfluxDB: {e}')
    return stored


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == '--healthcheck':
        return healthcheck()

    debug = os.getenv('DEBUG', '0') not in ('', '0', 'false', 'False', 'no')
    logging.basicConfig(level=logging.DEBUG if debug else logging.INFO,
                        format='[%(levelname)s] %(asctime)s %(message)s',
                        datefmt='[%d %b %Y %H:%M:%S %Z]')
    # Request chatter at DEBUG; keep it quiet so DEBUG=1 stays readable, and
    # so InfluxDB's debug output can't show its token.
    for name in ('urllib3', 'charset_normalizer', 'influxdb_client', 'reactivex'):
        logging.getLogger(name).setLevel(logging.WARNING)

    logger.info(f'Startup: {USER_AGENT}')
    config_path = os.getenv('CONFIG') or '/config/config.json'
    try:
        c = load_config(config_path)
    except ValueError as e:
        logger.error(f'Configuration error: {e}. Exiting.')
        return 1
    logger.info(f'Reading {len(c["sensors"])} sensor(s) every {c["sleeptime"]}s.')

    stop = threading.Event()
    # docker stop sends SIGTERM; finish cleanly instead of waiting to be killed.
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    client = InfluxDBClient(url=c['influx_url'], token=c['influx_token'],
                            org=c['influx_org'], timeout=INFLUX_TIMEOUT)
    write_api = client.write_api(write_options=SYNCHRONOUS)
    while not stop.is_set():
        try:
            if cycle(c, write_api):
                touch_heartbeat()
        except Exception:  # a bug; log it and keep running
            logger.exception('Unexpected error')
        stop.wait(c['sleeptime'])
    client.close()
    logger.info('Stopped.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
