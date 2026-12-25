"""Local-only watchdog notices. Windows owns the notification history and activation."""

import json
import math
import subprocess
import tempfile
from pathlib import Path


OUTAGE_SECONDS = 15 * 60
COOLDOWN = 6 * 3600
# Scheduler and lane checks already have stale thresholds. Confirm connection loss twice.
GRACE = {"scheduler": 0, "stalled": 0, "unavailable": 60, "connection": 60}

STATUS = {
    "scheduler": "监控活动中断，请检查本机服务",
    "stalled": "部分后台任务已中断，请核对运行状态",
    "overdue": "采集已逾期，部分消息可能延迟",
    "connection": "私有连接仍待核实",
    "main": "未检测到主助手订阅或近期拉取",
    "worker": "后台研判缺少唤醒或近期领取",
    "unclaimed": "研判任务未及时领取或处理",
    "unfetched": "主助手仍有未读取的报告",
    "feeds": "部分来源不可用",
    "limited": "监控运行中，部分来源覆盖受限",
    "unavailable": "无法核实运行状态",
    "urgent": "重要变化尚未被主助手读取",
}


def show(port, tag, title, body):
    # Native WinRT failures must never bring down the host, HTTP server or tunnel.
    helper = Path(__file__).resolve().with_name("toast.py")
    python = helper.parents[2] / ".venv" / "Scripts" / "python.exe"
    try:
        subprocess.run([str(python), "-I", "-B", str(helper), str(port), tag, title, body],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW, check=True, timeout=15)
    except subprocess.SubprocessError as exc:
        raise OSError("Could not post the local notification") from exc


class Watchdog:
    """One notice per incident, with a per-category cooldown even across tray restarts."""

    def __init__(self, folder, port):
        self.port = port
        self.path = folder / "tray-notifications.json"
        self.since = {}
        self.last_check = None
        self.dirty = False
        self.sent, self.open, self.urgent = {}, set(), 0
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.sent = {k: v for k, v in data["sent"].items() if k in STATUS and math.isfinite(v)}
            self.open = self.sent.keys() & set(data["open"])
            self.urgent = int(data["urgent"])
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            pass

    def _save(self):
        # Persist only generic codes, times and the last urgent sequence, never source identities.
        data = dict(sent=self.sent, open=sorted(self.open), urgent=self.urgent)
        temp = tempfile.NamedTemporaryFile("w", dir=self.path.parent, delete=False)
        try:
            with temp:
                json.dump(data, temp)
            Path(temp.name).replace(self.path)
            self.dirty = False
        finally:
            Path(temp.name).unlink(missing_ok=True)

    def update(self, check, now):
        # Never join intermittent failures of different sources into one long outage.
        codes = {k: [(k,)] for k in check["issues"] if k != "feeds"}
        for code, sources in (("feeds", check.get("outages")), ("overdue", check.get("overdue_sources"))):
            if sources:
                codes[code] = [(code, key, version) for key, version in sources.items()]
        # A stopped scheduler also makes its lanes and sources stale.
        if "scheduler" in codes:
            codes = {"scheduler": [("scheduler",)]}
        if self.last_check is not None and not 0 <= now - self.last_check <= 150:
            self.since.clear()
        self.last_check = now
        self.since = {key: self.since.get(key, now) for keys in codes.values() for key in keys}
        active = self.open.intersection(codes)
        if "unavailable" in codes:
            active.update(self.open)  # A failed inspection is not evidence of recovery.
        self.dirty |= active != self.open
        self.open = active
        urgent = check["unfetched_urgent"] or 0
        if urgent > self.urgent:
            show(self.port, "urgent", STATUS["urgent"], "点击查看运行状态和待处理报告。")
            self.urgent = urgent
            self.dirty = True
        else:
            for code, keys in codes.items():
                if code in self.open or now - self.sent.get(code, -COOLDOWN) < COOLDOWN:
                    continue
                start = min(self.since[key] for key in keys)
                delay = GRACE.get(code, OUTAGE_SECONDS)
                if now - start < delay:
                    continue
                body = "已持续至少 15 分钟，点击查看运行状态。" if delay == OUTAGE_SECONDS else "点击查看运行状态。"
                show(self.port, code, STATUS[code], body)
                self.sent[code] = now
                self.open.add(code)
                self.dirty = True
                break
        if self.dirty:
            self._save()
        if codes:
            return STATUS[next(iter(codes))]
        return STATUS["limited"] if check.get("limited_only") else "监控运行中"
