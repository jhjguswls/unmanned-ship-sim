FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir paho-mqtt flask
COPY roc.py .
COPY static ./static
CMD ["python", "-u", "roc.py"]
