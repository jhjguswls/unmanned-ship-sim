"""
조타·추진 Modbus 서버
- 홀딩 레지스터를 선박의 액추에이터로 본다.
    레지스터 0 = 타각(rudder)
    레지스터 1 = 추진 rpm
- 제어기가 여기에 값을 쓰면 '실제 조타가 움직인' 것으로 간주한다.
- 이 서버에는 인증이 없다. 이것이 핵심 취약점이며,
  공격자가 직접 레지스터에 써서 조타를 탈취할 수 있다. (3차 발표)
"""
from pymodbus.server import StartTcpServer
from pymodbus.datastore import (
    ModbusSequentialDataBlock,
    ModbusSlaveContext,
    ModbusServerContext,
)

# 홀딩 레지스터 100개를 0으로 초기화
block = ModbusSequentialDataBlock(0, [0] * 100)
store = ModbusSlaveContext(hr=block)
context = ModbusServerContext(slaves=store, single=True)

print("[steering] Modbus TCP server on 0.0.0.0:5020", flush=True)
StartTcpServer(context=context, address=("0.0.0.0", 5020))
