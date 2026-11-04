FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir pynmea2 pymodbus paho-mqtt
COPY controller.py .
CMD ["python", "-u", "controller.py"]
