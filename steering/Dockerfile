FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "pymodbus>=3.7,<3.9"
COPY steering.py .
CMD ["python", "-u", "steering.py"]
