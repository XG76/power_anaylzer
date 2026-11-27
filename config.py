from dataclasses import dataclass


@dataclass(frozen=True)
class AnalyzerConfig:
    timeout_seconds: float = 2.0
    register_address_offset: int = 0
    address_byte_order: str = "big"
    frame_number_byte_order: str = "big"
    register_byte_order: str = "big"
    word_order: str = "high_first"
    stale_power_seconds: float = 60.0
    unchanged_power_seconds: float = 300.0
    rapid_change_seconds: float = 10.0
    rapid_change_kw: float = 30.0
    rapid_change_kvar: float = 30.0
    recovery_change_percent: float = 20.0
    recovery_change_kw: float = 30.0
    recovery_change_kvar: float = 30.0
    active_min_kw: float = -1000.0
    active_max_kw: float = 1000.0
    reactive_min_kvar: float = -1000.0
    reactive_max_kvar: float = 1000.0

    def __post_init__(self):
        if self.timeout_seconds <= 0 or self.stale_power_seconds <= 0:
            raise ValueError("超时和无更新阈值必须大于零")
        if self.address_byte_order not in ("big", "little"):
            raise ValueError("地址字节序必须为 big 或 little")
        if self.frame_number_byte_order not in ("big", "little"):
            raise ValueError("帧号字节序必须为 big 或 little")
        if self.register_byte_order not in ("big", "little"):
            raise ValueError("寄存器字节序必须为 big 或 little")
        if self.word_order not in ("high_first", "low_first"):
            raise ValueError("32 位寄存器字序必须为 high_first 或 low_first")


TARGETS = {41214: ("active", "kW"), 41222: ("reactive", "kVar")}
