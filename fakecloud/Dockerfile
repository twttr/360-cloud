FROM python:3.12-slim

WORKDIR /app
COPY fakecloud.py provision.py fakecloud.crt fakecloud.key le.crt le.key \
     consume_s7_*.json errorInfo_*.json ios_config_*.json modelalias.json ./
COPY pwa ./pwa

# pycryptodome is optional (fakecloud falls back to its builtin pure-python AES),
# but keep the image snappy for high-rate map uploads.
RUN pip install --no-cache-dir pycryptodome || true

EXPOSE 80 443
CMD ["python3", "-u", "fakecloud.py"]
