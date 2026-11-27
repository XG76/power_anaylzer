import tempfile
import unittest
import zipfile
from datetime import datetime
from io import BytesIO
from pathlib import Path

from analyzer import analyze
from config import AnalyzerConfig
from exporter import csv_zip, diagnostic_report
from protocol import crc16, parse_frame


SAMPLE_08 = (
    "06 41 08 00 2e 00 05 a0 fe 02 00 01 b0 9c a1 06 02 00 00 00 03 "
    "a1 34 02 00 00 05 c6 af ca 02 00 02 73 9a c4 f0 06 00 04 5c e0 "
    "00 0c c4 5c 01 0b 8d a2 7e 22"
)


def frame(payload):
    return payload + crc16(payload).to_bytes(2, "little")


def response(device, sub, number, flag, segments):
    payload = bytearray((device, 0x41, sub))
    payload += number.to_bytes(2, "big") + bytes((flag, len(segments)))
    for start, values in segments:
        payload += start.to_bytes(2, "big") + bytes((len(values),))
        for value in values:
            payload += value.to_bytes(2, "big")
    return frame(payload)


def request(device, sub, number):
    return frame(bytes((device, 0x41, sub)) + number.to_bytes(2, "big"))


def log_line(milliseconds, direction, payload, port=0x61):
    timestamp = datetime(2026, 11, 25, 9, 32, 46, milliseconds * 1000)
    head = f"[{timestamp:%Y-%m-%d %H:%M:%S.%f}] [rs485_port_inv.cpp:251] [trace] "
    return f"{head}485Port {direction} portId[0x{port:02x}] des:0x75, msg: {payload.hex(' ')}\n"


class ProtocolTests(unittest.TestCase):
    def record(self, payload, direction="recv"):
        item = {"File": "sample.log", "Line": 1, "Timestamp": datetime(2026, 11, 25),
                "Port_ID": 0x61, "Direction": direction, "Bytes": payload,
                "Raw_HEX": payload.hex(" "), "Parse_Status": "待解析", "Error": None}
        return parse_frame(item, AnalyzerConfig())

    def test_supplied_08_sample_and_word_order(self):
        record = self.record(bytes.fromhex(SAMPLE_08))
        self.assertEqual(record["Parse_Status"], "有效响应")
        self.assertEqual(record["Frame_Number"], 46)
        self.assertEqual(record["Segment_Count"], 5)
        self.assertEqual(record["Active_Power_Raw_Hex"], "0001b09c")
        self.assertEqual(record["Active_Power_Raw"], 110748)
        self.assertAlmostEqual(record["Active_Power_kW"], 110.748)
        self.assertEqual(record["Reactive_Power_Raw"], 3)
        self.assertAlmostEqual(record["Reactive_Power_kVar"], 0.003)
        item = {**record, "Parse_Status": "待解析"}
        swapped = parse_frame(item, AnalyzerConfig(word_order="low_first"))
        self.assertNotEqual(swapped["Active_Power_Raw"], 110748)

    def test_negative_and_partial_target(self):
        negative = self.record(response(6, 7, 1, 0, [(41214, [0xffff, 0xff9c]), (41222, [0, 3])]))
        self.assertEqual(negative["Active_Power_Raw"], -100)
        self.assertAlmostEqual(negative["Active_Power_kW"], -0.1)
        partial = self.record(response(6, 8, 2, 0, [(41214, [0xffff])]))
        self.assertFalse(partial["Has_Active_Power"])
        self.assertIsNone(partial["Active_Power_kW"])

    def test_multisegment_length_and_crc(self):
        payload = response(6, 8, 2, 0, [(41208, [1, 2, 3]), (41222, [0, 7])])
        self.assertEqual(len(self.record(payload)["Segments"]), 2)
        broken = payload[:-3] + payload[-2:]
        self.assertEqual(self.record(broken)["Parse_Status"], "CRC错误")
        malformed = frame(payload[:-5])
        self.assertEqual(self.record(malformed)["Parse_Status"], "长度错误")


class AnalysisTests(unittest.TestCase):
    def analyze_lines(self, lines, config=None):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.log"
            path.write_text("".join(lines), encoding="utf-8")
            return analyze([path], config)

    def test_out_of_order_matching_isolated_devices_and_timeout(self):
        lines = [
            log_line(100, "recv", response(6, 7, 1, 0, [(41214, [0, 1000]), (41222, [0, 2000])])),
            log_line(0, "send", request(6, 7, 1)),
            log_line(200, "send", request(7, 7, 1)),
            log_line(400, "recv", response(7, 7, 1, 0, [(41214, [0, 3000])]), 0x62),
            log_line(300, "send", request(7, 7, 1), 0x62),
            log_line(500, "recv", response(6, 8, 2, 0, [(41208, [123])])),
            log_line(450, "send", request(6, 8, 2)),
        ]
        result = self.analyze_lines(lines, AnalyzerConfig(timeout_seconds=0.1))
        self.assertEqual(len(result["devices"]), 3)
        self.assertEqual(result["stats"]["Timeouts"], 1)
        self.assertEqual(len(result["events"]), 2)
        self.assertEqual(result["stats"]["Valid_Responses"], 3)
        self.assertIn("无目标寄存器更新", {item["Status"] for item in result["timeline"]})
        first = next(item for item in result["events"] if item["Device_Address"] == 6)
        self.assertEqual(first["Active_Power_kW"], 1.0)
        self.assertEqual(first["Reactive_Power_kVar"], 2.0)

    def test_incomplete_full_cycle_does_not_emit_power(self):
        lines = [log_line(0, "send", request(6, 7, 1)),
                 log_line(50, "recv", response(6, 7, 1, 1, [(41214, [0, 1000]), (41222, [0, 2000])]))]
        result = self.analyze_lines(lines)
        self.assertEqual(result["events"], [])
        self.assertEqual(result["devices"][0]["Incomplete_Cycle_Count"], 1)

    def test_full_cycle_snapshot_waits_for_final_frame(self):
        lines = [log_line(0, "send", request(6, 7, 1)),
                 log_line(50, "recv", response(6, 7, 1, 1, [(41214, [0, 1000]), (41222, [0, 2000])])),
                 log_line(100, "send", request(6, 7, 2)),
                 log_line(150, "recv", response(6, 7, 2, 0, [(41208, [700])]))]
        result = self.analyze_lines(lines)
        self.assertEqual(result["events"][0]["Timestamp"].microsecond, 50000)
        self.assertEqual(result["events"][0]["Confirmed_At"].microsecond, 150000)
        self.assertEqual(result["snapshots"][0]["Timestamp"].microsecond, 150000)

    def test_08_updates_only_reported_power(self):
        lines = [log_line(0, "send", request(6, 7, 1)),
                 log_line(50, "recv", response(6, 7, 1, 0, [(41214, [0, 1000]), (41222, [0, 2000])])),
                 log_line(100, "send", request(6, 8, 2)),
                 log_line(150, "recv", response(6, 8, 2, 0, [(41214, [0, 3000])]))]
        result = self.analyze_lines(lines)
        self.assertEqual(len(result["events"]), 2)
        second = result["events"][1]
        self.assertEqual(second["Active_Power_kW"], 3.0)
        self.assertEqual(second["Reactive_Power_kVar"], 2.0)
        self.assertFalse(second["Reactive_Updated"])
        self.assertEqual(second["Reactive_Power_Update_Time"], result["events"][0]["Timestamp"])

    def test_multiframe_08_waits_for_completion(self):
        lines = [log_line(0, "send", request(6, 8, 40)),
                 log_line(50, "recv", response(6, 8, 40, 1, [(41214, [0, 1000])])),
                 log_line(100, "send", request(6, 8, 41)),
                 log_line(150, "recv", response(6, 8, 41, 0, [(41222, [0, 2000])]))]
        result = self.analyze_lines(lines)
        self.assertEqual(len(result["events"]), 2)
        self.assertEqual(result["events"][0]["Data_Quality"], "未完成全量")
        self.assertEqual(len(result["snapshots"]), 1)
        self.assertEqual(result["devices"][0]["Incomplete_Cycle_Count"], 0)
        incomplete = self.analyze_lines(lines[:2])
        self.assertEqual(incomplete["events"], [])
        self.assertEqual(incomplete["devices"][0]["Incomplete_Cycle_Count"], 1)

    def test_same_address_on_different_ports_is_isolated(self):
        lines = [log_line(0, "send", request(6, 7, 1), 0x61),
                 log_line(50, "recv", response(6, 7, 1, 0, [(41214, [0, 1000]), (41222, [0, 2000])]), 0x61),
                 log_line(100, "send", request(6, 7, 1), 0x62),
                 log_line(150, "recv", response(6, 7, 1, 0, [(41214, [0, 3000]), (41222, [0, 4000])]), 0x62)]
        result = self.analyze_lines(lines)
        self.assertEqual({(event["Port_ID"], event["Active_Power_kW"]) for event in result["events"]},
                         {(0x61, 1.0), (0x62, 3.0)})

    def test_duplicate_response_not_counted_as_success(self):
        reply = response(6, 7, 1, 0, [(41214, [0, 1000]), (41222, [0, 2000])])
        lines = [log_line(0, "send", request(6, 7, 1)), log_line(50, "recv", reply),
                 log_line(100, "recv", reply)]
        result = self.analyze_lines(lines)
        self.assertEqual(result["devices"][0]["Valid_Response_Count"], 1)
        self.assertEqual(result["devices"][0]["Duplicate_Response_Count"], 1)
        self.assertEqual(len(result["events"]), 1)

    def test_gap_preserves_source_references(self):
        lines = [log_line(0, "send", request(6, 7, 1)),
                 log_line(50, "recv", response(6, 7, 1, 0, [(41214, [0, 1000]), (41222, [0, 2000])])),
                 log_line(100, "send", request(6, 8, 2)),
                 log_line(300, "send", request(6, 8, 3)),
                 log_line(350, "recv", response(6, 8, 3, 0, [(41214, [0, 3000])]))]
        result = self.analyze_lines(lines, AnalyzerConfig(timeout_seconds=0.1))
        self.assertEqual(len(result["interruptions"]), 1)
        gap = result["interruptions"][0]
        self.assertEqual(gap["Start_Ref"], "test.log:3")
        self.assertEqual(gap["Recovery_Ref"], "test.log:5")
        self.assertEqual(gap["Before_Active_kW"], 1.0)
        self.assertEqual(gap["After_Active_kW"], 3.0)
        report = diagnostic_report(result).decode("utf-8")
        self.assertIn("test.log:3", report)
        self.assertIn(request(6, 8, 2).hex(" "), report)

    def test_csv_export_retains_raw_frame_reference(self):
        lines = [log_line(0, "send", request(6, 7, 1)),
                 log_line(50, "recv", response(6, 7, 1, 0, [(41214, [0, 1000]), (41222, [0, 2000])]))]
        result = self.analyze_lines(lines)
        with zipfile.ZipFile(BytesIO(csv_zip(result))) as archive:
            text = archive.read("功率变化事件.csv").decode("utf-8-sig")
            self.assertIn("test.log:2", text)
            self.assertIn("06 41 07", text)

    def test_real_logs(self):
        paths = sorted(Path(__file__).resolve().parents[1].glob("RunLog*.log"))
        if len(paths) != 2:
            self.skipTest("真实日志未提供")
        result = analyze(paths)
        self.assertEqual(result["stats"]["Log_Lines"], 232256)
        self.assertEqual(result["stats"]["Devices"], 16)
        self.assertEqual(result["stats"]["Active_Hits"], 49)
        self.assertEqual(result["stats"]["Reactive_Hits"], 49)
        self.assertEqual(result["stats"]["Valid_Responses"], 1970)
        self.assertEqual(result["stats"]["Anomalies"], 6)

    def test_malformed_hex_and_timestamp_preserved(self):
        lines = ["[invalid] [rs485_port_inv.cpp:251] [trace] 485Port recv portId[0x61] des:0x75, msg: 06 41 07 00 01\n",
                 "[2026-11-25 09:32:46.000] [rs485_port_inv.cpp:251] [trace] 485Port recv portId[0x61] des:0x75, msg: 06 41 GG\n"]
        result = self.analyze_lines(lines)
        self.assertEqual(len(result["anomalies"]), 2)
        self.assertEqual({item["Parse_Status"] for item in result["anomalies"]}, {"时间戳错误", "HEX错误"})
        self.assertEqual({item["Line"] for item in result["anomalies"]}, {1, 2})


if __name__ == "__main__":
    unittest.main()
