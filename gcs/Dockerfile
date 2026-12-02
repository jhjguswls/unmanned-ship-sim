FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir flask paho-mqtt
COPY gcs.py ./
COPY static ./static
CMD ["python", "-u", "gcs.py"]
