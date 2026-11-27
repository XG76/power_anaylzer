import argparse
import logging
from pathlib import Path

from analyzer import analyze
from config import AnalyzerConfig
from exporter import csv_zip, excel_bytes


def main():
    parser = argparse.ArgumentParser(description="RTU 功率与通信日志分析")
    parser.add_argument("logs", nargs="+", type=Path, help="一个或多个 .log 文件")
    parser.add_argument("--timeout", type=float, default=2.0, help="请求超时秒数")
    parser.add_argument("--word-order", choices=("high_first", "low_first"), default="high_first")
    parser.add_argument("--output", type=Path, help="CSV/Excel 导出目录")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    result = analyze(args.logs, AnalyzerConfig(timeout_seconds=args.timeout, word_order=args.word_order))
    print("解析统计:", result["stats"])
    print("32 位字序仍需与设备实际显示值核对。")
    for record in result["records"]:
        if record["Parse_Status"] != "有效响应" or not (record.get("Has_Active_Power") or record.get("Has_Reactive_Power")):
            continue
        segments = [segment for segment in record["Segments"] if
                    segment["Start"] <= 41215 < segment["Start"] + segment["Count"] or
                    segment["Start"] <= 41223 < segment["Start"] + segment["Count"]]
        print(f"\nTimestamp: {record['Timestamp']}\nPort_ID: 0x{record['Port_ID']:02X}"
              f"\nDevice_Address: 0x{record['Device_Address']:02X}"
              f"\nFunction_Code: 0x{record['Function_Code']:02X}"
              f"\nSub_Function_Code: 0x{record['Sub_Function_Code']:02X}"
              f"\nFrame_Number: {record['Frame_Number']}\nSource: {record['File']}:{record['Line']}"
              f"\nRegister_Start_Address: {[item['Start'] for item in segments]}"
              f"\nRegister_Count: {[item['Count'] for item in segments]}")
        for name, unit in (("Active", "kW"), ("Reactive", "kVar")):
            if record[f"Has_{name}_Power"]:
                print(f"{name}_Power_Raw_Hex: {record[f'{name}_Power_Raw_Hex']}"
                      f"\n{name}_Power_Int32: {record[f'{name}_Power_Raw']}"
                      f"\n{name}_Power_{unit}: {record[f'{name}_Power_{unit}']}")
            else:
                print(f"{name} Power: Not Updated")
        print("Raw_HEX:", record["Raw_HEX"])
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "analysis_csv.zip").write_bytes(csv_zip(result))
        (args.output / "analysis.xlsx").write_bytes(excel_bytes(result))
        print("导出目录:", args.output)


if __name__ == "__main__":
    main()
