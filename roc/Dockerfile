FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir paho-mqtt flask
COPY roc.py .
CMD ["python", "-u", "roc.py"]
