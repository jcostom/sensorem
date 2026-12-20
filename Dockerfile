FROM python:3.15.3-slim-trixie

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY --chmod=755 ./sensorem.py /app/sensorem.py

VOLUME [ "/config" ]

# Healthy while readings keep being stored
# (allowed age: 2 x sleeptime from config.json + 5 minutes).
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
    CMD [ "python3", "/app/sensorem.py", "--healthcheck" ]

ENTRYPOINT [ "python3", "-u", "/app/sensorem.py" ]
