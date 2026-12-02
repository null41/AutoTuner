import math
import time
from PySide6.QtCore import QThread, QTimer, Signal, Qt
from threading import Event
from linkhelper import CommandOutbox, WirelessFifo
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QComboBox,
    QPushButton,
    QPlainTextEdit,
    QApplication,
)

from serial.tools import list_ports
from cobs import cobs


class PoseReader(QThread):
    pose = Signal(float, float, float)
    message = Signal(str)
    line = Signal(str)

    def __init__(self, port_name, wireless, parent=None):
        super().__init__(parent)
        self.port_name = port_name
        self.wireless = wireless
        self.text_buffer = b""
        self.outgoing = CommandOutbox()
        self.ready = Event()
    def send(self, command):
        if not self.isRunning() or not self.ready.is_set():
            raise RuntimeError(
                "通信通道尚未准备好，请等待连接完成。"
            )
        self.outgoing.put(command)
    def consume(self, packet):
        """解析 PROS 数据包，提取坐标。"""
        try:
            decoded = cobs.decode(packet)
        except cobs.DecodeError:
            return

        # 只读取标准输出
        if decoded[:4] != b"sout":
            return

        self.text_buffer += decoded[4:]

        # 一行数据可能分成多个包到达
        while b"\n" in self.text_buffer:
            line, self.text_buffer = self.text_buffer.split(b"\n", 1)
            self.line.emit(
                line.decode("utf-8", errors="replace").strip()
            )
            fields = line.strip().split(b",")

            if len(fields) != 4 or fields[0] != b"@POSE":
                continue

            try:
                values = [float(value) for value in fields[1:]]

                if all(math.isfinite(value) for value in values):
                    self.pose.emit(*values)
            except ValueError:
                pass

        if len(self.text_buffer) > 4096:
            self.text_buffer = b""

    def run(self):
        port = None
        channel = None

        try:
            from pros.serial.ports import DirectPort
            from pros.serial.devices.vex.v5_device import V5Device

            port = DirectPort(self.port_name, timeout=0.2)
            port.serial.write_timeout = 0.2
            fifo = None

            if self.wireless:
                port.serial.timeout = 0.05
                device = V5Device(port)
                version = device.query_system_version()

                if (
                    version.product
                    != V5Device.SystemVersion.Product.CONTROLLER
                ):
                    raise RuntimeError(
                        "所选端口不是 V5 手柄，请检查端口或连接模式。"
                    )

                channel = device.DownloadChannel(device)
                channel.__enter__()

                fifo = WirelessFifo(device)

            self.ready.set()

            self.message.emit(
                "通信通道已打开，等待 @POSE 坐标数据。"
            )
            if fifo is not None:
                self.message.emit(
                    "无线通信：命令每块最多 15 字节，块间隔 50 ms；空轮询写入长度为 0；回复上限 0.8 s。"
                )

            buffer = b""

            while not self.isInterruptionRequested():
                outgoing = self.outgoing.take()
                data = b""

                if outgoing is not None:
                    if fifo is not None:
                        data += fifo.write(outgoing)
                    else:
                        written = port.serial.write(outgoing)

                        if written != len(outgoing):
                            raise RuntimeError(
                                "USB 命令发送不完整。"
                            )

                if fifo is not None:
                    # 写入本身也返回 stdout。每轮只发一次请求，避免连续突发。
                    if outgoing is None:
                        data += fifo.read()
                else:
                    data += port.read(1) + port.read(-1)

                buffer += data

                while b"\0" in buffer:
                    packet, buffer = buffer.split(b"\0", 1)

                    if packet:
                        self.consume(packet)

                if len(buffer) > 65536:
                    raise RuntimeError(
                        "数据格式不正确，请确认 Brain 启用了 COBS。"
                    )

                self.msleep(
                    (50 if outgoing is not None else fifo.POLL_INTERVAL_MS)
                    if fifo is not None else (5 if data else 20)
                )

        except Exception as error:
            if not self.isInterruptionRequested():
                self.message.emit(f"连接错误：{error}")

        finally:
            self.ready.clear()

            # 先恢复无线通道，再关闭 USB 串口
            if channel is not None:
                try:
                    channel.__exit__(None, None, None)
                except Exception as error:
                    self.message.emit(
                        f"恢复无线通道失败：{error}"
                    )

            if port is not None:
                port.destroy()

class LivePoseWindow(QWidget):
    stream = Signal(str)
    connection_lost = Signal(str)
    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Window)

        self.setWindowTitle("实时坐标")
        self.resize(620, 420)

        self.worker = None
        self.last_received = None
        self.stopping = False
        self.close_pending = False

        layout = QVBoxLayout(self)

        note = QLabel(
            "电脑 USB 连接手柄，手柄无线连接 Brain:"
            "在 Brain 上运行坐标发送程序。"
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        row = QHBoxLayout()

        self.mode = QComboBox()
        self.mode.addItems([
            "手柄无线",
            "Brain USB 直连",
        ])

        self.ports = QComboBox()
        self.refresh_button = QPushButton("刷新端口")
        self.connect_button = QPushButton("连接")

        for widget in (
            self.mode,
            self.ports,
            self.refresh_button,
            self.connect_button,
        ):
            row.addWidget(widget)

        layout.addLayout(row)

        self.status = QLabel("未连接")
        layout.addWidget(self.status)

        self.values = QLabel(
            "X：— in\n"
            "Y：— in\n"
            "朝向：— °"
        )
        self.values.setStyleSheet("font-size: 26px;")
        layout.addWidget(self.values)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(150)
        layout.addWidget(self.log)

        self.refresh_button.clicked.connect(self.refresh_ports)
        self.connect_button.clicked.connect(self.toggle_connection)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_status)
        self.timer.start(250)

        QApplication.instance().aboutToQuit.connect(self.shutdown)

        self.refresh_ports()

    def refresh_ports(self):
        previous = self.ports.currentData()
        self.ports.clear()

        for port in list_ports.comports():
            self.ports.addItem(
                f"{port.device} — {port.description}",
                port.device,
            )

        index = self.ports.findData(previous)

        if index >= 0:
            self.ports.setCurrentIndex(index)

    def toggle_connection(self):
        # 已连接：请求停止后台接收
        if self.worker is not None:
            self.stopping = True
            self.connect_button.setEnabled(False)
            self.status.setText("正在断开…")
            self.worker.requestInterruption()
            return

        port = self.ports.currentData()

        if not port:
            self.log.appendPlainText(
                "没有找到串口，请检查 USB 数据线，然后刷新。"
            )
            return

        self.last_received = None
        self.values.setText("X：— in\nY：— in\n朝向：— °")
        self.stopping = False

        self.worker = PoseReader(
            port,
            self.mode.currentIndex() == 0,
            self,
        )
        self.worker.line.connect(self.stream.emit)
        self.worker.pose.connect(self.show_pose)
        self.worker.message.connect(self.log.appendPlainText)
        self.worker.finished.connect(self.reader_finished)

        for widget in (
            self.mode,
            self.ports,
            self.refresh_button,
        ):
            widget.setEnabled(False)

        self.connect_button.setText("断开")
        self.status.setText("连接中，等待坐标…")
        self.worker.start()

    def show_pose(self, x, y, heading):
        if self.stopping or self.worker is None:
            return

        self.last_received = time.monotonic()

        self.values.setText(
            f"X：{x:.2f} in\n"
            f"Y：{y:.2f} in\n"
            f"朝向：{heading:.2f} °"
        )

        self.update_status()

    def update_status(self):
        if self.worker is None or self.stopping:
            return

        if self.last_received is None:
            self.status.setText(
                "等待坐标：请确认 Brain 程序已运行。"
            )
            return

        age = time.monotonic() - self.last_received

        if age < 2:
            prefix = "正在接收"
        else:
            prefix = "数据已过期，当前显示的是最后一次坐标"

        self.status.setText(
            f"{prefix}:距上次更新 {age:.1f} 秒"
        )

    def reader_finished(self):
        self.connection_lost.emit("实时坐标通信线程已结束，请查看连接页错误日志。")
        self.worker.wait()
        self.worker.deleteLater()
        self.worker = None

        self.status.setText(
            "已断开:保留最后一次坐标。详情见下方日志。"
        )

        self.connect_button.setText("连接")
        self.connect_button.setEnabled(True)

        for widget in (
            self.mode,
            self.ports,
            self.refresh_button,
        ):
            widget.setEnabled(True)

        if self.close_pending:
            self.close_pending = False
            self.close()

    def closeEvent(self, event):
        if self.worker is not None:
            self.close_pending = True

            if not self.stopping:
                self.toggle_connection()

            event.ignore()
        else:
            event.accept()

    def shutdown(self):
        # 软件退出前，等待接收线程释放串口
        if self.worker is not None:
            self.worker.requestInterruption()
            self.worker.wait()
