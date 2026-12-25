"""Post one local protocol toast in a separate process from the monitoring server."""

import sys
import winreg
from pathlib import Path
from xml.sax.saxutils import escape

from winrt.runtime import ApartmentType, init_apartment, uninit_apartment
from winrt.windows.data.xml.dom import XmlDocument
from winrt.windows.ui.notifications import NotificationSetting, ToastNotification, ToastNotificationManager


APP_ID = "StockInsight.Desktop"


def _register():
    icon = Path(__file__).with_name("stock-insight.png").resolve(strict=True)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Software\\Classes\\AppUserModelId\\" + APP_ID) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "Stock Insight")
        winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(icon))
        # Protocol activation only. A stable stub CLSID lets the shell retain unpackaged toasts.
        winreg.SetValueEx(key, "CustomActivator", 0, winreg.REG_SZ, "{3732BF94-7E63-4431-A780-829515D20B4C}")


def send(port, tag, title, body):
    _register()
    notifier = ToastNotificationManager.create_toast_notifier_with_id(APP_ID)
    try:
        enabled = notifier.setting == NotificationSetting.ENABLED
    except OSError as exc:
        # Before the first Show Windows may not have a settings row for this sender.
        if exc.winerror != -2147023728:  # HRESULT_FROM_WIN32(ERROR_NOT_FOUND)
            raise
        enabled = True
    if not enabled:
        raise OSError("Stock Insight notifications are disabled")
    doc = XmlDocument()
    doc.load_xml(f'<toast activationType="protocol" launch="http://127.0.0.1:{int(port)}/status">'
                 f'<visual><binding template="ToastGeneric"><text>{escape(title)}</text>'
                 f'<text>{escape(body)}</text></binding></visual></toast>')
    notice = ToastNotification(doc)
    notice.group = str(port)
    notice.tag = tag
    notifier.show(notice)


if __name__ == "__main__":
    init_apartment(ApartmentType.MULTI_THREADED)
    try:
        send(*sys.argv[1:])
    finally:
        uninit_apartment()
