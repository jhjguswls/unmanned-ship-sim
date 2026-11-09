FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir paho-mqtt flask
COPY radar.py obstacles.json ./
COPY static ./static
CMD ["python", "-u", "radar.py"]
