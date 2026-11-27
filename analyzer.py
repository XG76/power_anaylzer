import logging
from collections import defaultdict, deque
from datetime import timedelta

from config import AnalyzerConfig
from protocol import parse_frame, read_logs


LOGGER = logging.getLogger(__name__)
FAILURES = {"请求无响应", "CRC错误", "长度错误", "解析失败", "响应不匹配", "数据不完整"}


def reference(record):
    return f"{record['File']}:{record['Line']}"


def device_key(record):
    if record.get("Port_ID") is None or record.get("Device_Address") is None:
        return None
    return record["Port_ID"], record["Device_Address"]


def request_key(record):
    if record.get("Frame_Number") is None:
        return None
    return (record["Port_ID"], record["Device_Address"], record["Function_Code"],
            record["Sub_Function_Code"], record["Frame_Number"])


def blank_state():
    return {
        "registers": {}, "active": None, "reactive": None,
        "active_time": None, "reactive_time": None, "cycle": None, "change_cycle": None,
        "initial_complete": False, "incomplete_cycles": 0, "orphan_active": False,
    }


def apply_power(record, state, events, snapshots, confirmation):
    updated = []
    for name, prefix, unit in (("active", "Active", "kW"), ("reactive", "Reactive", "kVar")):
        if record[f"Has_{prefix}_Power"]:
            state[name] = record[f"{prefix}_Power_{unit}"]
            state[f"{name}_time"] = record["Timestamp"]
            updated.append(name)
    if not updated:
        return
    event = {
        "Timestamp": record["Timestamp"], "Port_ID": record["Port_ID"],
        "Device_Address": record["Device_Address"],
        "Active_Power_kW": state["active"], "Reactive_Power_kVar": state["reactive"],
        "Active_Power_Raw": record["Active_Power_Raw"] if "active" in updated else None,
        "Reactive_Power_Raw": record["Reactive_Power_Raw"] if "reactive" in updated else None,
        "Active_Updated": "active" in updated, "Reactive_Updated": "reactive" in updated,
        "Active_Power_Update_Time": state["active_time"],
        "Reactive_Power_Update_Time": state["reactive_time"],
        "Source": f"0x{record['Sub_Function_Code']:02x}",
        "Data_Quality": "完整全量" if state["initial_complete"] else "未完成全量",
        "Source_Ref": reference(record), "Raw_HEX": record["Raw_HEX"],
        "Confirmed_At": confirmation["Timestamp"], "Confirmed_Ref": reference(confirmation),
    }
    events.append(event)
    if state["active"] is not None and state["reactive"] is not None:
        snapshot = event.copy()
        snapshot["Timestamp"] = confirmation["Timestamp"]
        snapshots.append(snapshot)


def mark_incomplete(cycle, state, timeline):
    if cycle is None:
        return
    state["incomplete_cycles"] += 1
    last = cycle["frames"][-1]
    last["Cycle_Status"] = "数据不完整"
    add_timeline(timeline, last, "数据不完整")


def process_response(record, state, events, snapshots, timeline):
    sub = record["Sub_Function_Code"]
    frame = record["Frame_Number"]
    if sub == 7:
        if frame == 1:
            if state["cycle"] is not None:
                mark_incomplete(state["cycle"], state, timeline)
            state["cycle"] = {"next": 1, "frames": []}
            state["orphan_active"] = False
            state["initial_complete"] = False
        cycle = state["cycle"]
        if cycle is None or frame != cycle["next"]:
            if cycle is not None:
                mark_incomplete(cycle, state, timeline)
            elif not state["orphan_active"]:
                state["incomplete_cycles"] += 1
            state["orphan_active"] = True
            state["cycle"] = None
            record["Cycle_Status"] = "数据不完整"
            return
        cycle["frames"].append(record)
        cycle["next"] += 1
        record["Cycle_Status"] = "接收中" if record["Frame_Flag"] else "完成"
        if record["Frame_Flag"] == 0:
            for frame_record in cycle["frames"]:
                for segment in frame_record["Segments"]:
                    state["registers"].update({segment["Start"] + index: value for index, value in enumerate(segment["Registers"])})
            state["initial_complete"] = True
            if frame == 1:
                state["active"] = state["reactive"] = None
                state["active_time"] = state["reactive_time"] = None
            for frame_record in cycle["frames"]:
                apply_power(frame_record, state, events, snapshots, record)
            state["cycle"] = None
    else:
        cycle = state["change_cycle"]
        if cycle is not None and frame != cycle["next"]:
            mark_incomplete(cycle, state, timeline)
            state["change_cycle"] = None
            record["Cycle_Status"] = "数据不完整"
            return
        if cycle is None:
            cycle = {"next": frame, "frames": []}
            state["change_cycle"] = cycle
        cycle["frames"].append(record)
        cycle["next"] += 1
        record["Cycle_Status"] = "接收中" if record["Frame_Flag"] else "完成"
        if record["Frame_Flag"] == 0:
            for frame_record in cycle["frames"]:
                for segment in frame_record["Segments"]:
                    state["registers"].update({segment["Start"] + index: value for index, value in enumerate(segment["Registers"])})
                apply_power(frame_record, state, events, snapshots, record)
            state["change_cycle"] = None


def add_timeline(timeline, record, status, related=None, timestamp=None):
    key = device_key(record)
    if key is None:
        return
    timeline[key].append({
        "Timestamp": timestamp or record["Timestamp"], "Port_ID": key[0], "Device_Address": key[1],
        "Status": status, "Reference": reference(record),
        "Related_Request": reference(related) if related else None,
        "Raw_HEX": record["Raw_HEX"], "Error": record.get("Error"),
    })


def collect_interruptions(timeline, snapshots):
    interruptions = []
    for key, entries in timeline.items():
        entries.sort(key=lambda row: row["Timestamp"])
        start = None
        timeout_start = None
        for row in entries:
            if row["Status"] in FAILURES:
                if start is None:
                    start = row
                if row["Status"] == "请求无响应" and start["Status"] != "请求无响应" and timeout_start is None:
                    timeout_start = row
            elif row["Status"] in ("通信正常", "无目标寄存器更新") and start is not None:
                interruptions.append(interruption_row(key, start, row, snapshots))
                if timeout_start is not None:
                    interruptions.append(interruption_row(key, timeout_start, row, snapshots))
                start = None
                timeout_start = None
        if start is not None:
            interruptions.append(interruption_row(key, start, None, snapshots))
            if timeout_start is not None:
                interruptions.append(interruption_row(key, timeout_start, None, snapshots))
    return interruptions


def interruption_row(key, start, recovery, snapshots):
    before = [item for item in snapshots if device_key(item) == key and item["Timestamp"] < start["Timestamp"]]
    after = [item for item in snapshots if recovery and device_key(item) == key and item["Timestamp"] >= recovery["Timestamp"]]
    return {
        "Port_ID": key[0], "Device_Address": key[1], "Start": start["Timestamp"],
        "End": recovery["Timestamp"] if recovery else None,
        "Duration_s": (recovery["Timestamp"] - start["Timestamp"]).total_seconds() if recovery else None,
        "Status": start["Status"], "Start_Ref": start["Reference"],
        "Recovery_Ref": recovery["Reference"] if recovery else None,
        "Before_Active_kW": before[-1]["Active_Power_kW"] if before else None,
        "Before_Reactive_kVar": before[-1]["Reactive_Power_kVar"] if before else None,
        "After_Active_kW": after[0]["Active_Power_kW"] if after else None,
        "After_Reactive_kVar": after[0]["Reactive_Power_kVar"] if after else None,
    }


def diagnose(events, interruptions, devices, timeline, anomalies, config):
    findings = []
    by_device = defaultdict(list)
    for event in events:
        by_device[device_key(event)].append(event)
    for key, device_events in by_device.items():
        previous = {"active": None, "reactive": None}
        for event in sorted(device_events, key=lambda row: row["Timestamp"]):
            for name, prefix, unit, minimum, maximum, jump in (
                ("active", "Active", "kW", config.active_min_kw, config.active_max_kw, config.rapid_change_kw),
                ("reactive", "Reactive", "kVar", config.reactive_min_kvar, config.reactive_max_kvar, config.rapid_change_kvar),
            ):
                if not event[f"{prefix}_Updated"]:
                    continue
                value = event[f"{prefix}_Power_{unit}"]
                old = previous[name]
                reasons = []
                if not minimum <= value <= maximum:
                    reasons.append("超出配置范围")
                if old is not None:
                    difference = value - old[f"{prefix}_Power_{unit}"]
                    seconds = (event["Timestamp"] - old["Timestamp"]).total_seconds()
                    if old[f"{prefix}_Power_{unit}"] != 0 and value == 0:
                        reasons.append("突然变为零")
                    if old[f"{prefix}_Power_{unit}"] * value < 0:
                        reasons.append("正负号变化")
                    if seconds <= config.rapid_change_seconds and abs(difference) >= jump:
                        reasons.append("短时间大幅变化")
                    if seconds >= config.unchanged_power_seconds and difference == 0:
                        reasons.append("长时间保持不变")
                for reason in reasons:
                    findings.append({"Port_ID": key[0], "Device_Address": key[1], "Timestamp": event["Timestamp"],
                                     "Category": "功率异常候选", "Detail": f"{name}: {reason}", "Source_Ref": event["Source_Ref"]})
                previous[name] = event
    seen_recovery = set()
    for gap in interruptions:
        key = gap["Port_ID"], gap["Device_Address"]
        category = "通信中断" if gap["Status"] == "请求无响应" else "通信异常"
        gap_finding = {"Port_ID": key[0], "Device_Address": key[1], "Timestamp": gap["Start"],
                       "Category": category, "Detail": f"{gap['Status']}，恢复时间: {gap['End'] or '未知'}",
                       "Source_Ref": gap["Start_Ref"]}
        if not any(item["Port_ID"] == key[0] and item["Device_Address"] == key[1] and
                   item["Timestamp"] == gap["Start"] and item["Category"] == category for item in findings):
            findings.append(gap_finding)
        for name, unit in (("Active", "kW"), ("Reactive", "kVar")):
            before = gap[f"Before_{name}_{unit}"]
            after = gap[f"After_{name}_{unit}"]
            if before is None or after is None:
                continue
            delta = after - before
            percent = abs(delta / before * 100) if before != 0 else None
            recovery_key = (key, gap["End"], name)
            absolute_limit = config.recovery_change_kw if name == "Active" else config.recovery_change_kvar
            significant = (percent is not None and percent >= config.recovery_change_percent) or abs(delta) >= absolute_limit
            if significant and recovery_key not in seen_recovery:
                seen_recovery.add(recovery_key)
                findings.append({"Port_ID": key[0], "Device_Address": key[1], "Timestamp": gap["End"],
                                 "Category": "恢复后功率变化候选",
                                 "Detail": f"{name}: {before:g} → {after:g} {unit}，变化 {delta:+g}，"
                                           + (f"{percent:.1f}%" if percent is not None else "百分比无法计算（基值为零）"),
                                 "Source_Ref": gap["Recovery_Ref"]})
    for device in devices:
        key = device["Port_ID"], device["Device_Address"]
        device_events = by_device[key]
        communication = sorted((row for row in timeline if device_key(row) == key), key=lambda row: row["Timestamp"])
        for name, prefix in (("active", "Active"), ("reactive", "Reactive")):
            updates = sorted((row for row in device_events if row[f"{prefix}_Updated"]), key=lambda row: row["Timestamp"])
            last_update = None
            reported = False
            for entry in sorted(communication + updates, key=lambda row: row["Timestamp"]):
                if f"{prefix}_Updated" in entry:
                    last_update = entry["Timestamp"]
                    reported = False
                elif entry["Status"] in ("通信正常", "无目标寄存器更新") and last_update is not None:
                    if not reported and (entry["Timestamp"] - last_update).total_seconds() >= config.stale_power_seconds:
                        findings.append({"Port_ID": key[0], "Device_Address": key[1], "Timestamp": entry["Timestamp"],
                                         "Category": "功率长期无更新", "Detail": f"{name} 最后更新于 {last_update}；通信有效，不代表设备故障",
                                         "Source_Ref": entry["Reference"]})
                        reported = True
    for record in anomalies:
        if record.get("Suspected_Target"):
            findings.append({"Port_ID": record["Port_ID"], "Device_Address": record["Device_Address"],
                             "Timestamp": record["Timestamp"], "Category": "疑似目标报文解析失败",
                             "Detail": record["Error"], "Source_Ref": reference(record)})
    return sorted(findings, key=lambda row: (row["Timestamp"] is None, row["Timestamp"] or row["Port_ID"] or 0))


def analyze(paths, config=None):
    config = config or AnalyzerConfig()
    records, line_counts = read_logs(paths)
    states = defaultdict(blank_state)
    pending = defaultdict(deque)
    timeline = defaultdict(list)
    events, snapshots, response_times = [], [], defaultdict(list)
    requests = defaultdict(int)
    valid_responses = defaultdict(int)
    seen_responses = set()
    for record in records:
        parse_frame(record, config)
        key = device_key(record)
        if key is None or record.get("Function_Code") != 0x41 or record.get("Sub_Function_Code") not in (7, 8):
            continue
        if record["Direction"] == "send":
            if record["Parse_Status"] == "有效请求":
                requests[key] += 1
                pending[request_key(record)].append(record)
            else:
                add_timeline(timeline, record, record["Parse_Status"])
            continue
        if request_key(record) is None:
            record["Match_Status"] = "无法匹配"
            add_timeline(timeline, record, record["Parse_Status"])
            continue
        match_key = request_key(record)
        queue = pending[match_key]
        while queue and (record["Timestamp"] - queue[0]["Timestamp"]).total_seconds() > config.timeout_seconds:
            old = queue.popleft()
            old["Request_Status"] = "请求无响应"
            add_timeline(timeline, old, "请求无响应", timestamp=old["Timestamp"] + timedelta(seconds=config.timeout_seconds))
        request = queue.popleft() if queue else None
        if request is not None:
            record["Matched_Request"] = reference(request)
            request["Request_Status"] = record["Parse_Status"]
        else:
            fingerprint = (match_key, record["Raw_HEX"])
            match_status = "重复响应" if fingerprint in seen_responses else "响应不匹配"
            record["Match_Status"] = match_status
            if record["Parse_Status"] == "有效响应":
                record["Parse_Status"] = match_status
            record["Error"] = "; ".join(filter(None, (record.get("Error"), "未找到超时范围内的对应请求")))
            add_timeline(timeline, record, match_status)
            continue
        if record["Parse_Status"] != "有效响应":
            cycle_name = "cycle" if record["Sub_Function_Code"] == 7 else "change_cycle"
            if states[key][cycle_name] is not None:
                mark_incomplete(states[key][cycle_name], states[key], timeline)
                states[key][cycle_name] = None
            add_timeline(timeline, record, record["Parse_Status"], request)
            continue
        seen_responses.add((match_key, record["Raw_HEX"]))
        valid_responses[key] += 1
        response_times[key].append((record["Timestamp"] - request["Timestamp"]).total_seconds() * 1000)
        process_response(record, states[key], events, snapshots, timeline)
        status = "无目标寄存器更新" if not record["Has_Active_Power"] and not record["Has_Reactive_Power"] else "通信正常"
        if record.get("Cycle_Status") == "数据不完整":
            status = "数据不完整"
        add_timeline(timeline, record, status, request)
    observation_end = max((row["Timestamp"] for row in records if row["Timestamp"] is not None), default=None)
    for queue in pending.values():
        for request in queue:
            expired = observation_end and observation_end >= request["Timestamp"] + timedelta(seconds=config.timeout_seconds)
            request["Request_Status"] = "请求无响应" if expired else "状态未知"
            deadline = request["Timestamp"] + timedelta(seconds=config.timeout_seconds)
            add_timeline(timeline, request, request["Request_Status"], timestamp=deadline if expired else None)
    for key, state in states.items():
        if state["cycle"] is not None:
            mark_incomplete(state["cycle"], state, timeline)
        if state["change_cycle"] is not None:
            mark_incomplete(state["change_cycle"], state, timeline)
    events.sort(key=lambda row: row["Timestamp"])
    snapshots.sort(key=lambda row: row["Timestamp"])
    all_keys = sorted(set(states) | set(requests) | set(valid_responses) | set(timeline))
    devices = []
    for key in all_keys:
        rows = [row for row in records if device_key(row) == key and row["Timestamp"] is not None]
        statuses = [row["Status"] for row in timeline[key]]
        latest = max(rows, key=lambda row: row["Timestamp"]) if rows else None
        times = response_times[key]
        device_events = [row for row in events if device_key(row) == key]
        active_acquired = any(row["Active_Updated"] for row in device_events)
        reactive_acquired = any(row["Reactive_Updated"] for row in device_events)
        if active_acquired and reactive_acquired and states[key]["initial_complete"]:
            completeness = "完整"
        elif active_acquired or reactive_acquired:
            completeness = "部分有效"
        elif states[key]["incomplete_cycles"]:
            completeness = "召唤不完整"
        elif valid_responses[key] == 0 and requests[key]:
            completeness = "无有效响应"
        else:
            completeness = "无目标数据"
        devices.append({
            "Port_ID": key[0], "Device_Address": key[1],
            "Send_Count": sum(row["Direction"] == "send" for row in rows),
            "Receive_Count": sum(row["Direction"] == "recv" for row in rows),
            "Request_Count": requests[key], "Valid_Response_Count": valid_responses[key],
            "07_Request_Count": sum(row["Direction"] == "send" and row.get("Sub_Function_Code") == 7 and
                                    row["Parse_Status"] == "有效请求" for row in rows),
            "07_Valid_Response_Count": sum(row["Direction"] == "recv" and row.get("Sub_Function_Code") == 7 and
                                           row["Parse_Status"] == "有效响应" and row.get("Matched_Request") is not None for row in rows),
            "08_Request_Count": sum(row["Direction"] == "send" and row.get("Sub_Function_Code") == 8 and
                                    row["Parse_Status"] == "有效请求" for row in rows),
            "08_Valid_Response_Count": sum(row["Direction"] == "recv" and row.get("Sub_Function_Code") == 8 and
                                           row["Parse_Status"] == "有效响应" and row.get("Matched_Request") is not None for row in rows),
            "Timeout_Count": statuses.count("请求无响应"),
            "CRC_Error_Count": sum(row["Parse_Status"] == "CRC错误" for row in rows),
            "Length_Error_Count": sum(row["Parse_Status"] == "长度错误" for row in rows),
            "Parse_Error_Count": sum(row["Parse_Status"] == "解析失败" for row in rows),
            "Unmatched_Count": statuses.count("响应不匹配"),
            "Duplicate_Response_Count": statuses.count("重复响应"),
            "Incomplete_Cycle_Count": states[key]["incomplete_cycles"],
            "Success_Rate_Percent": 100 * valid_responses[key] / requests[key] if requests[key] else None,
            "Average_Response_ms": sum(times) / len(times) if times else None,
            "Max_Response_ms": max(times) if times else None,
            "Active_Hits": sum(row.get("Has_Active_Power", False) and row["Parse_Status"] == "有效响应" for row in rows),
            "Reactive_Hits": sum(row.get("Has_Reactive_Power", False) and row["Parse_Status"] == "有效响应" for row in rows),
            "Power_Event_Count": len(device_events), "Initial_Complete": states[key]["initial_complete"],
            "Active_Acquired": active_acquired, "Reactive_Acquired": reactive_acquired,
            "Data_Completeness": completeness,
            "First_Communication": min((row["Timestamp"] for row in rows), default=None),
            "Last_Communication": latest["Timestamp"] if latest else None,
            "Last_Ref": reference(latest) if latest else None,
        })
    interruptions = collect_interruptions(timeline, snapshots)
    for device in devices:
        relevant = [row for row in interruptions if device_key(row) == device_key(device)]
        no_response = [row for row in relevant if row["Status"] == "请求无响应"]
        device["Interruption_Count"] = len(no_response)
        device["Communication_Anomaly_Interval_Count"] = len(relevant) - len(no_response)
        device["Longest_Consecutive_No_Response_s"] = max(
            (row["Duration_s"] for row in no_response if row["Duration_s"] is not None), default=None)
    anomalies = [row for row in records if row["Parse_Status"] not in ("有效请求", "有效响应", "其他协议")]
    findings = diagnose(events, interruptions, devices, [row for entries in timeline.values() for row in entries], anomalies, config)
    raw_by_reference = {reference(record): record["Raw_HEX"] for record in records}
    for finding in findings:
        finding["Raw_HEX"] = raw_by_reference.get(finding["Source_Ref"])
    stats = {
        "Log_Lines": sum(line_counts.values()), "RS485_Messages": len(records),
        "Send_Messages": sum(row["Direction"] == "send" for row in records),
        "Receive_Messages": sum(row["Direction"] == "recv" for row in records),
        "Devices": len(devices), "Valid_Responses": sum(valid_responses.values()),
        "07_Messages": sum(row.get("Sub_Function_Code") == 7 and row.get("Function_Code") == 0x41 for row in records),
        "08_Messages": sum(row.get("Sub_Function_Code") == 8 and row.get("Function_Code") == 0x41 for row in records),
        "Active_Hits": sum(item["Active_Hits"] for item in devices),
        "Reactive_Hits": sum(item["Reactive_Hits"] for item in devices),
        "No_Target_Responses": sum(row["Parse_Status"] == "有效响应" and
                                   not row.get("Has_Active_Power") and not row.get("Has_Reactive_Power") for row in records),
        "Unmatched_Responses": sum(item["Unmatched_Count"] for item in devices),
        "Timeouts": sum(item["Timeout_Count"] for item in devices),
        "Anomalies": len(anomalies),
    }
    LOGGER.info("分析完成：%s", stats)
    return {"records": records, "devices": devices, "events": events, "snapshots": snapshots,
            "timeline": [row for entries in timeline.values() for row in entries],
            "interruptions": interruptions, "findings": findings, "anomalies": anomalies,
            "stats": stats, "line_counts": line_counts, "config": config}
