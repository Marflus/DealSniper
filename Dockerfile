# Deal Sniper sur un serveur à la maison : l'interface, ses recherches en boucle et son passage automatique.
# Mode d'emploi : README, « Sur un serveur avec Docker ».
FROM python:3.13-slim

# Tout ce qui vous appartient (base, configuration, clés, sauvegardes) est dans /data, gardé d'une version à l'autre.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PLAYWRIGHT_BROWSERS_PATH=/opt/navigateur TZ=Europe/Paris \
    DEALSNIPER_DATA_DIR=/data DEALSNIPER_CONFIG=/data/config.yaml DEALSNIPER_ENV=/data/.env \
    DEALSNIPER_ADDRESS="<adresse-du-serveur>"

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home app \
    && install --directory --owner=app --mode=700 /data
COPY config.example.yaml .
COPY dealsniper dealsniper

USER app
VOLUME /data
EXPOSE 5000
HEALTHCHECK --interval=1m --timeout=10s --start-period=30s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/api/progress', timeout=8)"]
CMD ["python", "-m", "dealsniper", "ui", "--host", "0.0.0.0"]
