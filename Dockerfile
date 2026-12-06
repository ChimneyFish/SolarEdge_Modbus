# SolarEdge Modbus dashboard
FROM python:3.12-slim

# tzdata: "today" totals and battery-capacity learning follow local time (set TZ at run time)
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py se_modbus.py sunspec_models.py ./
COPY static/ static/

# run unprivileged; /data holds config.json and the CSV history (mount a volume there)
RUN useradd --uid 1000 --create-home solar && mkdir /data && chown solar /data
USER solar
VOLUME /data
EXPOSE 8050

# Ctrl+C-style stop so the app closes its Modbus connection cleanly
STOPSIGNAL SIGINT
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8050/api/data', timeout=5)" || exit 1

CMD ["python", "app.py", "--listen", "0.0.0.0", "--web-port", "8050", \
     "--config", "/data/config.json", "--data-dir", "/data/history"]
