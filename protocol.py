import logging
import re
from datetime import datetime
from pathlib import Path

from config import TARGETS


LOGGER = logging.getLogger(__name__)
LOG_PATTERN = re.compile(
    r"^\[([^]]+)\].*?485Port (send|recv) portId\[(0x[0-9a-fA-F]+)\].*?msg:\s*(.*)$"
)
RS485_PATTERN = re.compile(r"\[rs485_port_inv\.cpp:\d+\].*?\b485Port\b")
HEX_BYTE = re.compile(r"^[0-9a-fA-F]{2}$")


def crc16(data):
    value = 0xFFFF
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
    return value


def read_logs(paths):
    records = []
    line_counts = {}
    for path in paths:
        path = Path(path)
        if path.name in line_counts:
            raise ValueError(f"存在同名日志文件：{path.name}；请先重命名以保留可追溯来源")
        count = 0
        with path.open("r", encoding="utf-8", errors="replace") as source:
            for count, line in enumerate(source, 1):
                if not RS485_PATTERN.search(line):
                    continue
                match = LOG_PATTERN.match(line.rstrip("\r\n"))
                record = {
                    "File": path.name, "Line": count, "Log_Line": line.rstrip("\r\n"),
                    "Timestamp": None, "Port_ID": None, "Device_Address": None,
                    "Direction": None, "Raw_HEX": None, "Bytes": None,
                    "Parse_Status": "待解析", "Error": None,
                }
                if match is None:
                    record.update(Parse_Status="日志格式错误", Error="无法提取 485Port 字段")
                    records.append(record)
                    continue
                timestamp, direction, port, message = match.groups()
                record.update(Direction=direction, Port_ID=int(port, 16), Raw_HEX=message)
                try:
                    record["Timestamp"] = datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S.%f")
                except ValueError:
                    record.update(Parse_Status="时间戳错误", Error=f"无效时间戳: {timestamp}")
                tokens = message.split()
                if not tokens or any(HEX_BYTE.fullmatch(token) is None for token in tokens):
                    if record["Parse_Status"] == "待解析":
                        record.update(Parse_Status="HEX错误", Error="报文包含非双位 HEX 字节")
                else:
                    record["Bytes"] = bytes.fromhex(message)
                    data = record["Bytes"]
                    if len(data) >= 3 and data[1] == 0x41 and data[2] in (7, 8):
                        record.update(Device_Address=data[0], Function_Code=data[1], Sub_Function_Code=data[2])
                records.append(record)
        line_counts[path.name] = count
    records.sort(key=lambda item: (item["Timestamp"] is None, item["Timestamp"] or datetime.max, item["File"], item["Line"]))
    LOGGER.info("读取 %d 条 RS485 记录", len(records))
    return records, line_counts


def parse_frame(record, config):
    data = record["Bytes"]
    if record["Parse_Status"] != "待解析" or data is None or record["Timestamp"] is None:
        return record
    if len(data) < 3:
        record.update(Parse_Status="长度错误", Error="不足 3 字节，无法识别功能码")
        return record
    if data[1] != 0x41 or data[2] not in (0x07, 0x08):
        status = "其他协议" if record["Direction"] == "send" else "解析失败"
        record.update(Parse_Status=status, Function_Code=data[1], Sub_Function_Code=data[2],
                      Error=None if status == "其他协议" else "Receive 功能码/子功能码无法识别")
        return record
    record.update(
        Device_Address=data[0], Function_Code=data[1], Sub_Function_Code=data[2],
        Frame_Number=int.from_bytes(data[3:5], config.frame_number_byte_order) if len(data) >= 5 else None,
        Frame_Flag=None, Segment_Count=None, Segments=[], Matched_Request=None,
        Has_Active_Power=False, Has_Reactive_Power=False,
        Active_Power_Raw=None, Reactive_Power_Raw=None,
        Active_Power_Raw_Hex=None, Reactive_Power_Raw_Hex=None,
        Active_Power_kW=None, Reactive_Power_kVar=None,
        Suspected_Target=False,
    )
    encoded_targets = [
        (address - config.register_address_offset).to_bytes(2, config.address_byte_order)
        for address in TARGETS if 0 <= address - config.register_address_offset <= 0xFFFF
    ]
    record["Suspected_Target"] = any(encoded in data[7:-2] for encoded in encoded_targets) if record["Direction"] == "recv" else False
    minimum = 7 if record["Direction"] == "send" else 9
    if len(data) < minimum or (record["Direction"] == "send" and len(data) != 7):
        record.update(Parse_Status="长度错误", Error=f"报文长度 {len(data)}，要求至少/恰好 {minimum} 字节")
        return record
    expected_crc = crc16(data[:-2]).to_bytes(2, "little")
    if data[-2:] != expected_crc:
        record.update(Parse_Status="CRC错误", Error=f"CRC 应为 {expected_crc.hex(' ')}，实际 {data[-2:].hex(' ')}")
        return record
    if record["Direction"] == "send":
        record["Parse_Status"] = "有效请求"
        return record
    record["Frame_Flag"] = data[5]
    record["Segment_Count"] = data[6]
    if data[5] not in (0, 1):
        record.update(Parse_Status="解析失败", Error="后续帧标识不是 0 或 1")
        return record
    position = 7
    segments = []
    for segment_index in range(data[6]):
        if position + 3 > len(data) - 2:
            record.update(Parse_Status="长度错误", Error=f"第 {segment_index + 1} 段头不足 3 字节")
            return record
        address = int.from_bytes(data[position:position + 2], config.address_byte_order) + config.register_address_offset
        count = data[position + 2]
        position += 3
        if count == 0 or position + 2 * count > len(data) - 2:
            record.update(Parse_Status="长度错误", Error=f"第 {segment_index + 1} 段寄存器数 {count} 与长度不符")
            return record
        raw = data[position:position + 2 * count]
        registers = [int.from_bytes(raw[index:index + 2], config.register_byte_order) for index in range(0, len(raw), 2)]
        segments.append({"Start": address, "Count": count, "Registers": registers, "Raw_HEX": raw.hex(" ")})
        position += 2 * count
    if position != len(data) - 2:
        record.update(Parse_Status="长度错误", Error=f"分段结束后剩余 {len(data) - 2 - position} 字节")
        return record
    record["Segments"] = segments
    for address, (name, _) in TARGETS.items():
        for segment in segments:
            if segment["Start"] <= address and address + 1 < segment["Start"] + segment["Count"]:
                offset = address - segment["Start"]
                words = segment["Registers"][offset:offset + 2]
                ordered = words if config.word_order == "high_first" else words[::-1]
                unsigned = (ordered[0] << 16) | ordered[1]
                signed = unsigned - (1 << 32) if unsigned & (1 << 31) else unsigned
                raw_hex = f"{words[0]:04x}{words[1]:04x}"
                prefix = "Active" if name == "active" else "Reactive"
                record[f"Has_{prefix}_Power"] = True
                record[f"{prefix}_Power_Raw"] = signed
                record[f"{prefix}_Power_Raw_Hex"] = raw_hex
                record[f"{prefix}_Power_{'kW' if name == 'active' else 'kVar'}"] = signed * 0.001
                break
    record["Parse_Status"] = "有效响应"
    return record
