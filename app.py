import logging
import tempfile
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.colors import qualitative
from plotly.subplots import make_subplots

from analyzer import analyze, device_key, reference
from config import AnalyzerConfig
from exporter import csv_zip, diagnostic_report, excel_bytes


logging.basicConfig(level=logging.INFO)
st.set_page_config(page_title="RTU 功率与通信分析", layout="wide")


def device_label(key):
    return f"端口 0x{key[0]:02X} / 设备 0x{key[1]:02X}"


def frame_table(records):
    fields = ["Timestamp", "Port_ID", "Device_Address", "Direction", "Sub_Function_Code",
              "Frame_Number", "Frame_Flag", "Segment_Count", "Has_Active_Power",
              "Has_Reactive_Power", "Active_Power_Raw", "Reactive_Power_Raw",
              "Active_Power_kW", "Reactive_Power_kVar", "Parse_Status", "Error", "File", "Line"]
    return pd.DataFrame([{field: record.get(field) for field in fields} for record in records])


def show_import():
    st.header("日志导入")
    files = st.file_uploader("选择一个或多个 .log 文件", type="log", accept_multiple_files=True)
    if files:
        st.dataframe(pd.DataFrame([{"文件": item.name, "大小 (MB)": round(item.size / 1048576, 2)} for item in files]), hide_index=True)
    with st.expander("解析与诊断配置"):
        timeout = st.number_input("请求超时 (秒)", min_value=0.01, value=2.0, step=0.5)
        word_order = st.selectbox("32 位寄存器字序（待设备值核对）", ["high_first", "low_first"])
        register_byte_order = st.selectbox("单寄存器字节序", ["big", "little"])
        address_byte_order = st.selectbox("寄存器地址字节序", ["big", "little"])
        frame_byte_order = st.selectbox("帧号字节序", ["big", "little"])
        address_offset = st.number_input("寄存器地址偏移", value=0, step=1)
        stale = st.number_input("功率长期无更新阈值 (秒)", min_value=1.0, value=60.0)
        jump = st.number_input("有功短时变化阈值 (kW)", min_value=0.0, value=30.0)
        reactive_jump = st.number_input("无功短时变化阈值 (kVar)", min_value=0.0, value=30.0)
        rapid_window = st.number_input("短时变化时间窗口 (秒)", min_value=0.1, value=10.0)
        unchanged = st.number_input("功率保持不变阈值 (秒)", min_value=1.0, value=300.0)
        recovery = st.number_input("恢复后功率变化阈值 (%)", min_value=0.0, value=20.0)
        recovery_kw = st.number_input("恢复后有功绝对变化阈值 (kW)", min_value=0.0, value=30.0)
        recovery_kvar = st.number_input("恢复后无功绝对变化阈值 (kVar)", min_value=0.0, value=30.0)
        active_bounds = st.slider("有功合理范围 (kW)", -5000.0, 5000.0, (-1000.0, 1000.0))
        reactive_bounds = st.slider("无功合理范围 (kVar)", -5000.0, 5000.0, (-1000.0, 1000.0))
    if st.button("开始解析", type="primary", disabled=not files):
        config = AnalyzerConfig(timeout_seconds=timeout, word_order=word_order,
                                register_byte_order=register_byte_order,
                                address_byte_order=address_byte_order,
                                frame_number_byte_order=frame_byte_order,
                                register_address_offset=address_offset, stale_power_seconds=stale,
                                rapid_change_kw=jump, rapid_change_kvar=reactive_jump,
                                rapid_change_seconds=rapid_window, unchanged_power_seconds=unchanged,
                                recovery_change_percent=recovery, recovery_change_kw=recovery_kw,
                                recovery_change_kvar=recovery_kvar,
                                active_min_kw=active_bounds[0], active_max_kw=active_bounds[1],
                                reactive_min_kvar=reactive_bounds[0], reactive_max_kvar=reactive_bounds[1])
        progress = st.progress(0, text="正在读取和解析日志")
        try:
            with tempfile.TemporaryDirectory() as directory:
                paths = []
                for index, item in enumerate(files):
                    path = Path(directory) / Path(item.name).name
                    if path in paths:
                        raise ValueError(f"上传文件名重复：{item.name}")
                    item.seek(0)
                    with path.open("wb") as target:
                        while chunk := item.read(1024 * 1024):
                            target.write(chunk)
                    paths.append(path)
                    progress.progress(int((index + 1) / (len(files) + 1) * 100), text=f"已载入 {item.name}")
                result = analyze(paths, config)
            st.session_state["result"] = result
            progress.progress(100, text="解析完成")
        except Exception as error:
            logging.exception("解析失败")
            st.error(f"解析失败：{error}")
    result = st.session_state.get("result")
    if result:
        stats = result["stats"]
        columns = st.columns(4)
        for column, (label, value) in zip(columns, (("日志行数", stats["Log_Lines"]), ("设备", stats["Devices"]),
                                           ("有效响应", stats["Valid_Responses"]), ("异常记录", stats["Anomalies"]))):
            column.metric(label, value)
        st.info("32 位高字在前是候选解析方式；工程值仍需与设备显示或协议说明核对。")


def show_devices(result):
    st.header("设备列表")
    devices = result["devices"]
    ports = sorted({item["Port_ID"] for item in devices})
    selected_port = st.selectbox("端口筛选", [None] + ports, format_func=lambda port: "全部" if port is None else f"0x{port:02X}")
    search = st.text_input("搜索设备地址或端口")
    rows = [item for item in devices if (selected_port is None or item["Port_ID"] == selected_port)
            and (not search or search.lower() in device_label(device_key(item)).lower())]
    display = pd.DataFrame(rows)
    if not display.empty:
        display["RS485端口"] = display["Port_ID"].map(lambda value: f"0x{value:02X}")
        display["设备地址"] = display["Device_Address"].map(lambda value: f"0x{value:02X}")
        display["有功数据"] = display["Active_Acquired"].map({True: "已获取", False: "未获取"})
        display["无功数据"] = display["Reactive_Acquired"].map({True: "已获取", False: "未获取"})
        st.dataframe(display[["RS485端口", "设备地址", "有功数据", "无功数据", "Power_Event_Count", "Data_Completeness"]],
                     hide_index=True, width="stretch")
    else:
        st.info("没有符合筛选条件的设备")
    if rows:
        selected = st.selectbox("设备详情", [device_key(item) for item in rows], format_func=device_label)
        st.json(next(item for item in rows if device_key(item) == selected))


def add_power_trace(figure, result, key, field, updated, row, color, secondary_y=False):
    events = [item for item in result["events"] if device_key(item) == key and item[updated]]
    gaps = [item for item in result["interruptions"] if device_key(item) == key]
    points = [(item["Timestamp"], item[field], item["Source_Ref"]) for item in events]
    for gap in gaps:
        points.append((gap["Start"], None, gap["Start_Ref"]))
        if gap["End"]:
            points.append((gap["End"], None, gap["Recovery_Ref"]))
    points.sort(key=lambda item: (item[0], item[1] is not None))
    if points:
        name = f"{device_label(key)} / {'有功' if 'Active' in field else '无功'}"
        figure.add_trace(go.Scatter(x=[item[0] for item in points], y=[item[1] for item in points],
                                    customdata=[item[2] for item in points], name=name,
                                    mode="lines+markers", connectgaps=False,
                                    line={"color": color, "dash": "dot" if "Reactive" in field else "solid"},
                                    marker={"color": color},
                                    hovertemplate="%{x|%Y-%m-%d %H:%M:%S.%L}<br>%{y:.3f}<br>%{customdata}<extra>%{fullData.name}</extra>"),
                         row=row, col=1, secondary_y=secondary_y)


def show_curves(result):
    st.header("功率曲线与通信状态")
    keys = [device_key(item) for item in result["devices"]]
    selected = st.multiselect("选择设备", keys, default=keys[:1], format_func=device_label)
    if not selected:
        return
    show_timeline = st.checkbox("显示通信状态时间轴", value=True)
    all_times = [item["Timestamp"] for item in result["timeline"] if device_key(item) in selected]
    if not all_times:
        st.warning("所选设备没有可用时间记录")
        return
    lower, upper = min(all_times), max(all_times)
    start_date = st.date_input("开始日期", value=lower.date(), min_value=lower.date(), max_value=upper.date())
    end_date = st.date_input("结束日期", value=upper.date(), min_value=lower.date(), max_value=upper.date())
    start = lower if start_date <= lower.date() else pd.Timestamp(start_date).to_pydatetime()
    end = upper if end_date >= upper.date() else pd.Timestamp(end_date).to_pydatetime().replace(hour=23, minute=59, second=59, microsecond=999999)
    if start > end:
        st.warning("开始日期不能晚于结束日期")
        return
    figure = make_subplots(rows=4 if show_timeline else 3, cols=1, shared_xaxes=True,
                           specs=[[{"secondary_y": False}], [{"secondary_y": False}], [{"secondary_y": True}]] +
                                 ([[{"secondary_y": False}]] if show_timeline else []),
                           subplot_titles=["有功功率 (kW)", "无功功率 (kVar)", "有功/无功综合曲线"] +
                                          (["通信状态时间轴"] if show_timeline else []), vertical_spacing=0.06)
    for index, key in enumerate(selected):
        color = qualitative.Alphabet[index % len(qualitative.Alphabet)]
        add_power_trace(figure, result, key, "Active_Power_kW", "Active_Updated", 1, color)
        add_power_trace(figure, result, key, "Reactive_Power_kVar", "Reactive_Updated", 2, color)
        add_power_trace(figure, result, key, "Active_Power_kW", "Active_Updated", 3, color)
        add_power_trace(figure, result, key, "Reactive_Power_kVar", "Reactive_Updated", 3, color, True)
    if show_timeline:
        colors = {"通信正常": "green", "无目标寄存器更新": "gold", "请求无响应": "red",
                  "CRC错误": "red", "长度错误": "orangered", "解析失败": "darkorange",
                  "数据不完整": "darkorange", "响应不匹配": "red", "状态未知": "gray"}
        entries = [item for item in result["timeline"] if device_key(item) in selected and start <= item["Timestamp"] <= end]
        for status in sorted({item["Status"] for item in entries}):
            subset = [item for item in entries if item["Status"] == status]
            figure.add_trace(go.Scatter(x=[item["Timestamp"] for item in subset],
                                        y=[device_label(device_key(item)) for item in subset],
                                        mode="markers", name=status, marker={"color": colors.get(status, "gray"), "size": 7},
                                        customdata=[[item["Reference"], item["Error"] or "", item["Raw_HEX"]] for item in subset],
                                        hovertemplate="%{x|%Y-%m-%d %H:%M:%S.%L}<br>%{y}<br>" + status +
                                                      "<br>%{customdata[0]}<br>%{customdata[1]}<br>%{customdata[2]}<extra></extra>"),
                             row=4, col=1)
    figure.update_xaxes(range=[start, end])
    figure.update_yaxes(title_text="kW", row=1, col=1)
    figure.update_yaxes(title_text="kVar", row=2, col=1)
    figure.update_yaxes(title_text="kW", row=3, col=1, secondary_y=False)
    figure.update_yaxes(title_text="kVar", row=3, col=1, secondary_y=True)
    figure.update_layout(height=1000 if show_timeline else 800, hovermode="x unified")
    st.plotly_chart(figure, width="stretch")
    st.caption("曲线仅使用真实功率更新点；通信中断处插入缺口。黄色表示有效通信但没有目标寄存器更新。")


def show_messages(result):
    st.header("报文分析明细")
    records = result["records"]
    available_statuses = sorted({item["Parse_Status"] for item in records})
    default_statuses = [status for status in ("有效请求", "有效响应", "CRC错误", "长度错误", "解析失败", "响应不匹配")
                        if status in available_statuses]
    statuses = st.multiselect("解析状态", available_statuses, default=default_statuses)
    keys = [device_key(item) for item in result["devices"]]
    selected_device = st.selectbox("设备筛选", [None] + keys, format_func=lambda key: "全部设备" if key is None else device_label(key))
    hits_only = st.checkbox("仅显示功率命中")
    filtered = [item for item in records if item["Parse_Status"] in statuses and
                (selected_device is None or device_key(item) == selected_device) and
                (not hits_only or item.get("Has_Active_Power") or item.get("Has_Reactive_Power"))]
    st.caption(f"符合条件 {len(filtered)} 条；表格显示前 5000 条，导出包含全部记录。")
    st.dataframe(frame_table(filtered[:5000]), hide_index=True, width="stretch")
    if filtered:
        options = {reference(item): item for item in filtered}
        selected = st.selectbox("查看原始报文与分段", list(options))
        record = options[selected]
        st.code(record["Log_Line"])
        st.json({key: value for key, value in record.items() if key not in ("Bytes", "Log_Line")})


def show_communication(result):
    st.header("通信质量分析")
    st.dataframe(pd.DataFrame(result["devices"]), hide_index=True, width="stretch")
    keys = [device_key(item) for item in result["devices"]]
    if not keys:
        return
    selected = st.selectbox("选择设备查看诊断", keys, format_func=device_label)
    device = next(item for item in result["devices"] if device_key(item) == selected)
    st.markdown(f"**{device_label(selected)}**")
    st.write(f"请求 {device['Request_Count']}；有效响应 {device['Valid_Response_Count']}；"
             f"成功率 {device['Success_Rate_Percent']:.2f}%" if device["Success_Rate_Percent"] is not None else "没有有效请求")
    st.write(f"请求超时 {device['Timeout_Count']} 次，CRC 错误 {device['CRC_Error_Count']} 次，"
             f"长度错误 {device['Length_Error_Count']} 次，未完成召唤 {device['Incomplete_Cycle_Count']} 次。")
    gaps = [item for item in result["interruptions"] if device_key(item) == selected]
    for gap in gaps:
        st.write(f"{gap['Start']} 至 {gap['End'] or '未观察到恢复'}：{gap['Status']}；"
                 f"中断前有功/无功 {gap['Before_Active_kW']} kW / {gap['Before_Reactive_kVar']} kVar；"
                 f"恢复后首组有功/无功 {gap['After_Active_kW']} kW / {gap['After_Reactive_kVar']} kVar。"
                 f"来源 {gap['Start_Ref']}，恢复 {gap['Recovery_Ref'] or '未知'}。")
    st.subheader("通信中断")
    st.dataframe(pd.DataFrame(gaps), hide_index=True)
    st.subheader("通信时间轴")
    st.dataframe(pd.DataFrame([item for item in result["timeline"] if device_key(item) == selected]), hide_index=True)
    st.subheader("请求与响应时间差")
    pairs = [item for item in result["records"] if device_key(item) == selected and
             item.get("Matched_Request") and item["Parse_Status"] == "有效响应"]
    request_times = {reference(item): item["Timestamp"] for item in result["records"] if item["Direction"] == "send"}
    st.dataframe(pd.DataFrame([{"响应时间": item["Timestamp"], "响应耗时_ms":
                               (item["Timestamp"] - request_times[item["Matched_Request"]]).total_seconds() * 1000,
                               "请求日志": item["Matched_Request"], "响应日志": reference(item)} for item in pairs[:5000]]),
                 hide_index=True)
    st.subheader("异常报文")
    st.dataframe(frame_table([item for item in result["anomalies"] if device_key(item) == selected]), hide_index=True)
    st.subheader("自动诊断候选")
    st.dataframe(pd.DataFrame([item for item in result["findings"] if device_key(item) == selected]), hide_index=True)
    st.caption("诊断是候选提示，需结合设备实际运行情况核对；每项保留日志行引用。")


def show_stats(result):
    st.header("解析统计与导出")
    st.dataframe(pd.DataFrame([{"指标": key, "数量": value} for key, value in result["stats"].items()]), hide_index=True)
    st.subheader("异常记录")
    st.dataframe(frame_table(result["anomalies"][:5000]), hide_index=True, width="stretch")
    st.subheader("目标寄存器命中明细")
    hits = [item for item in result["records"] if item.get("Has_Active_Power") or item.get("Has_Reactive_Power")]
    st.dataframe(frame_table(hits), hide_index=True, width="stretch")
    st.download_button("下载 CSV 数据包", csv_zip(result), file_name="rtu_power_analysis_csv.zip", mime="application/zip")
    st.download_button("下载 Excel 工作簿", excel_bytes(result), file_name="rtu_power_analysis.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    st.download_button("下载自动诊断报告", diagnostic_report(result), file_name="diagnostic_report.md", mime="text/markdown")


page = st.sidebar.radio("页面", ["日志导入", "设备列表", "功率曲线", "报文分析明细", "解析统计与导出", "通信质量分析"])
if page == "日志导入":
    show_import()
else:
    result = st.session_state.get("result")
    if result is None:
        st.info("请先在“日志导入”页面选择文件并开始解析。")
    elif page == "设备列表":
        show_devices(result)
    elif page == "功率曲线":
        show_curves(result)
    elif page == "报文分析明细":
        show_messages(result)
    elif page == "通信质量分析":
        show_communication(result)
    else:
        show_stats(result)
