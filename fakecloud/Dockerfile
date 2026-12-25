FROM python:3.12-slim

WORKDIR /app
COPY provision.py le.crt le.key \
     consume_s7_*.json errorInfo_*.json ios_config_*.json modelalias.json ./
COPY pwa ./pwa
COPY fakecloud ./fakecloud

RUN pip install --no-cache-dir pycryptodome

EXPOSE 80 443
CMD ["python3", "-u", "-m", "fakecloud"]
