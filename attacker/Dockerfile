FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir paho-mqtt
# 빌드 컨텍스트(./attacker)의 내용을 /app/attacker 로 복사
COPY . ./attacker
# 기본 실행은 ③. 다른 공격은:
#   docker compose run --rm attacker python attacker/c_ground_ship.py
#   docker compose run --rm attacker python attacker/c_roc_api_abuse.py
CMD ["python", "attacker/c_inject_command.py"]
