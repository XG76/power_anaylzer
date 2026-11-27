import csv
import io
import json
import zipfile
from datetime import datetime


def tables(result):
    hits = [row for row in result["records"] if row.get("Has_Active_Power") or row.get("Has_Reactive_Power")]
    return {
        "设备列表": result["devices"],
        "功率状态快照": result["snapshots"],
        "功率变化事件": result["events"],
        "目标寄存器命中": hits,
        "解析异常": result["anomalies"],
        "解析统计": [{"Metric": key, "Value": value} for key, value in result["stats"].items()],
        "通信时间轴": result["timeline"],
        "通信中断": result["interruptions"],
        "诊断候选": result["findings"],
    }


def clean_value(value):
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="milliseconds")
    if isinstance(value, bytes):
        return value.hex(" ")
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return value


def columns(rows):
    return list(dict.fromkeys(key for row in rows for key in row))


def csv_zip(result):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, rows in tables(result).items():
            buffer = io.StringIO()
            fields = columns(rows)
            if fields:
                writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                for row in rows:
                    writer.writerow({key: clean_value(value) for key, value in row.items()})
            archive.writestr(f"{name}.csv", "\ufeff" + buffer.getvalue())
    return output.getvalue()


def excel_bytes(result):
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, rows in tables(result).items():
        sheet = workbook.create_sheet(name)
        fields = columns(rows)
        if fields:
            sheet.append(fields)
            for row in rows:
                sheet.append([clean_value(row.get(field)) for field in fields])
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def diagnostic_report(result):
    lines = ["# RTU 通信与功率诊断报告", "", "32 位字序尚需与设备实际显示值或明确协议说明核对。", ""]
    raw_by_reference = {f"{record['File']}:{record['Line']}": record["Raw_HEX"] for record in result["records"]}
    for device in result["devices"]:
        port = device["Port_ID"]
        address = device["Device_Address"]
        lines.extend([
            f"## 端口 0x{port:02X} / 设备 0x{address:02X}", "",
            f"请求 {device['Request_Count']}，有效响应 {device['Valid_Response_Count']}，"
            f"超时 {device['Timeout_Count']}，成功率 " +
            (f"{device['Success_Rate_Percent']:.2f}%" if device["Success_Rate_Percent"] is not None else "未知") + "。", "",
            f"数据完整性：{device['Data_Completeness']}。", "",
        ])
        gaps = [item for item in result["interruptions"] if item["Port_ID"] == port and item["Device_Address"] == address]
        for gap in gaps:
            lines.extend([
                f"- {gap['Start']} 至 {gap['End'] or '未观察到恢复'}：{gap['Status']}。",
                f"  持续秒数：{gap['Duration_s'] if gap['Duration_s'] is not None else '未知'}；"
                f"中断前有功/无功：{gap['Before_Active_kW']} kW / {gap['Before_Reactive_kVar']} kVar；"
                f"恢复后首组：{gap['After_Active_kW']} kW / {gap['After_Reactive_kVar']} kVar。",
                f"  日志来源：{gap['Start_Ref']}；恢复：{gap['Recovery_Ref'] or '未知'}。",
                f"  原始请求/报文：`{raw_by_reference.get(gap['Start_Ref']) or '未知'}`。",
            ])
            if gap["Recovery_Ref"]:
                lines.append(f"  恢复报文：`{raw_by_reference.get(gap['Recovery_Ref']) or '未知'}`。")
        findings = [item for item in result["findings"] if item["Port_ID"] == port and item["Device_Address"] == address]
        for finding in findings:
            lines.append(f"- {finding['Timestamp']} {finding['Category']}：{finding['Detail']}。来源：{finding['Source_Ref']}。")
            lines.append(f"  原始报文：`{finding['Raw_HEX'] or '未知'}`。")
        if not gaps and not findings:
            lines.append("未发现符合当前阈值的诊断候选事件。")
        lines.extend(["", "诊断仅提示候选关联，不能据此认定设备故障。", ""])
    return "\n".join(lines).encode("utf-8")
