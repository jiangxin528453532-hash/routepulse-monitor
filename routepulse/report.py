"""Generate a self-contained offline HTML dashboard; no external resources."""
from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo
from .core import Settings, group_rows

COLUMNS = [("samples","样本"), ("ok","成功"), ("timeout","超时"), ("error","错误"),
           ("timeout_rate","超时率 %"), ("avg","平均 ms"), ("p50","P50 ms"),
           ("p95","P95 ms"), ("max","最大 ms"), ("jitter","抖动 ms"),
           ("longest_timeout_run","连续超时次数上限")]


def fmt(value):
    if value is None:
        return "—"
    return str(value) if isinstance(value, int) else f"{value:.2f}"


def sparkline(rows):
    if not rows:
        return ""
    # Display latest 240 observations; blanks are failures, not 0 ms.
    recent = rows[-240:]
    values = [r["rtt"] for r in recent if r["rtt"] is not None]
    max_rtt = max([1.0, *values])
    xs = [10+980*i/max(1,len(recent)-1) for i in range(len(recent))]
    points = []
    previous = None
    for x, r in zip(xs, recent):
        if r["rtt"] is None:
            points.append(f'<circle cx="{x:.2f}" cy="84" r="2.7" fill="#f87171"/>')
            previous = None
            continue
        y = 72-64*r["rtt"]/max_rtt
        if previous is not None:
            px,py=previous
            points.append(f'<line x1="{px:.2f}" y1="{py:.2f}" x2="{x:.2f}" y2="{y:.2f}" stroke="#42d7c7" stroke-width="1.4"/>')
        points.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="1.5" fill="#42d7c7"/>')
        previous = (x,y)
    return ('<svg viewBox="0 0 1000 96" role="img" aria-label="最近探测延迟；红点代表失败">'
            + ''.join(points)+'</svg>'
            +f'<p class="muted">最近 {len(recent)} 次 · 纵轴 0–{max_rtt:.1f} ms · 红点表示超时或错误（不计为零延迟）。</p>')


def render(records, config: Settings, output: Path):
    tz = ZoneInfo(config.timezone_name)
    stamp = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S %Z")
    if records:
        span = f'{records[0]["time"].astimezone(tz):%Y-%m-%d %H:%M} 至 {records[-1]["time"].astimezone(tz):%Y-%m-%d %H:%M}'
    else:
        span = "无有效记录"
    sections=[]
    for key, group, all_m, peak, off in group_rows(records, config):
        label, host, method, port=key
        rows_html=[]
        for name,m in [("全部",all_m),("晚高峰",peak),("非高峰",off)]:
            rows_html.append(f'<tr><th>{name}</th>'+''.join(f'<td>{fmt(m[k])}</td>' for k,_ in COLUMNS)+'</tr>')
        sections.append(f'<section><h2>{escape(label)}</h2><p class="muted">{escape(host)} · {escape(method.upper())}{":"+escape(port) if port else ""}</p>'
                        f'<div class="scroll"><table><thead><tr><th>时段</th>{"".join(f"<th>{name}</th>" for _,name in COLUMNS)}</tr></thead>'
                        f'<tbody>{"".join(rows_html)}</tbody></table></div>{sparkline(group)}</section>')
    html=f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>RoutePulse · 网络质量报告</title><style>
:root{{color-scheme:dark}}*{{box-sizing:border-box}}body{{margin:0;background:#101922;color:#e8f2fa;font:15px/1.65 system-ui,sans-serif}}main{{max-width:1180px;margin:auto;padding:24px}}h1{{font-size:clamp(27px,5vw,43px);margin:0;color:#42d7c7}}h2{{margin:0;font-size:20px}}section{{border:1px solid #2d4552;background:#162631;border-radius:13px;padding:18px;margin-top:18px}}.muted{{color:#a7bbc7}}.scroll{{overflow:auto}}table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;white-space:nowrap}}td,th{{padding:9px;border-bottom:1px solid #344852;text-align:right}}th:first-child{{text-align:left}}svg{{width:100%;display:block;margin-top:12px;background:#0d1920;border-radius:8px}}footer{{margin-top:22px;color:#a7bbc7}}a{{color:#42d7c7}}
</style><main><header><h1>ROUTEPULSE</h1><p>本地网络质量报告 · {escape(span)}</p><p class="muted">生成于 {escape(stamp)} · 高峰 {config.peak_start:02}:00–{config.peak_end:02}:00 · {escape(config.timezone_name)}</p></header>
{"".join(sections) or "<section>尚未采集记录。</section>"}
<footer>ICMP 超时率仅基于成功与已识别的超时，不含工具、DNS 或权限错误；TCP 超时率不是 ICMP 丢包率。抖动定义为相邻成功探测 RTT 差的平均绝对值，跳过长间隔。P95 仅计算成功探测。时间段样本不等同于持续在线率，测试结果仅反映此采集端到目标的路径。</footer></main></html>'''
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html, encoding="utf-8")
