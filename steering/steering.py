"""
조타·추진 Modbus 서버
--------------------
홀딩 레지스터를 선박의 액추에이터로 본다.
    레지스터 0 = 타각(도, +우현 / -좌현, 음수는 2의 보수)
    레지스터 1 = 추진 rpm
- 제어기가 값을 쓰면 '조타기가 움직인' 것이고,
  센서(선박 물리 모델)가 이 값을 읽어 배의 실제 움직임에 반영한다.
- 이 서버에는 인증이 없다. 누구든 레지스터에 쓰면 배가 그대로 따른다. (3차 발표 핵심 취약점)
"""
from pymodbus.server import StartTcpServer
from pymodbus.datastore import (
    ModbusSequentialDataBlock,
    ModbusSlaveContext,
    ModbusServerContext,
)


def to_signed(v):
    return v - 65536 if v >= 32768 else v


class LoggingBlock(ModbusSequentialDataBlock):
    """값이 바뀔 때만 로그를 남기는 레지스터 블록 (누가 조타를 바꿨는지 관찰용)."""

    def setValues(self, address, values):
        before = self.getValues(address, len(values)) if isinstance(values, list) else None
        super().setValues(address, values)
        after = self.getValues(address, len(values)) if isinstance(values, list) else None
        if before != after and after is not None:
            # pymodbus 내부 주소는 1부터 시작하므로 앞 두 칸을 [타각, rpm]으로 해석
            regs = self.getValues(1, 2)
            print(f"[steering] 레지스터 변경 → 타각 {to_signed(regs[0]):+d}°, rpm {regs[1]}",
                  flush=True)


block = LoggingBlock(0, [0] * 100)
store = ModbusSlaveContext(hr=block)
context = ModbusServerContext(slaves=store, single=True)

print("[steering] Modbus TCP server on 0.0.0.0:5020", flush=True)
StartTcpServer(context=context, address=("0.0.0.0", 5020))
