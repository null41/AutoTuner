import csv
import math
import secrets
import time
from copy import deepcopy

import pyqtgraph as pg

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QFormLayout,
    QDoubleSpinBox,
    QSpinBox,
    QComboBox,
    QLineEdit,
    QPushButton,
    QLabel,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QFileDialog,
    QMessageBox,
    QApplication,
)


FIELDS = [
    ("kp", "kP", 3.3, .01, 50),
    ("ki", "kI", 0, 0, 1),
    ("kd", "kD", 18.48, 0, 300),
    ("wind", "积分范围", 3, 0, 180),
    ("small", "小误差范围", 1, 0, 20),
    ("small_ms", "小误差保持 ms", 100, 0, 5000),
    ("large", "大误差范围", 3, 0, 30),
    ("large_ms", "大误差保持 ms", 500, 0, 5000),
    ("slew", "slew", 0, 0, 127),
    ("target", "单次目标：度 / 英寸", 90, -180, 180),
    ("timeout", "动作超时 ms", 3000, 500, 8000),
    ("power", "maxSpeed", 80, 20, 127),
    ("tol", "验收误差：度 / 英寸", 2, .1, 10),
    ("hold", "验收稳定时长 ms", 200, 100, 1000),
]

INT_FIELDS = {
    "small_ms", "large_ms",
    "timeout", "power", "hold",
}



RUN_FIELDS = (
    "kp", "ki", "kd", "wind", "small", "small_ms",
    "large", "large_ms", "slew", "target", "timeout", "power", "tol", "hold",
)


def run_command(sid, trial_id, config):
    """19 个 CSV 字段；整数不带小数，浮点使用紧凑的 ASCII 表示。"""
    if not 0 < sid <= 1000000000 or not 0 < trial_id <= 4294967295:
        raise ValueError("会话或试验编号无效")
    if config["mode"] not in ("A", "L"):
        raise ValueError("未知试验类型")
    values = []
    for key in RUN_FIELDS:
        value = float(config[key])
        if not math.isfinite(value):
            raise ValueError(f"{key} 必须是有限数值")
        if key in INT_FIELDS:
            if not value.is_integer():
                raise ValueError(f"{key} 必须是整数")
            values.append(str(int(value)))
        else:
            values.append(format(value, ".9g"))
    command = f"T3,RUN,{sid},{trial_id},{config['mode']}," + ",".join(values)
    if len(command.encode("ascii")) + 1 > 224:
        raise ValueError("命令超过 224 字节，请减少数值的有效位数")
    return command


def metrics(rows, config):
    if len(rows) < 10:
        return None

    times = [r[0] for r in rows]
    gaps = [b - a for a, b in zip(times, times[1:])]

    if (
        not gaps
        or min(gaps) <= 0
        or max(gaps) > 150
        or times[0] > 150
    ):
        return None

    duration = times[-1] - times[0]
    target = abs(config["target"])

    iae = sum(
        (abs(a[2]) + abs(b[2])) * .5 * (b[0] - a[0])
        for a, b in zip(rows, rows[1:])
    ) / duration / target

    sign = 1 if config["target"] > 0 else -1

    overshoot = max(
        0,
        max(r[1] * sign for r in rows) - target,
    )

    speed_limit = 5 if config["mode"] == "A" else .5

    suffix = len(rows)

    for i in range(len(rows) - 1, -1, -1):
        if (
            rows[i][7] > config["tol"]
            or abs(rows[i][3]) > speed_limit
        ):
            break

        suffix = i

    settled = None

    if (
        suffix < len(rows)
        and times[-1] - times[suffix] >= config["hold"]
    ):
        settled = times[suffix]

    signs = [
        1 if r[2] > 0 else -1
        for r in rows
        if abs(r[2]) > config["tol"]
    ]

    crossings = sum(
        a != b for a, b in zip(signs, signs[1:])
    )

    score = (
        iae
        + 2 * overshoot / target
        + rows[-1][7] / config["tol"]
    )

    score += (
        settled if settled is not None else config["timeout"]
    ) / config["timeout"]

    return {
        "final": rows[-1][7],
        "overshoot": overshoot,
        "settled": settled,
        "crossings": crossings,
        "score": score,
    }


class PidPanel(QWidget):
    def __init__(self, link, parent=None):
        super().__init__(parent, Qt.WindowType.Window)

        self.link = link

        self.setWindowTitle(
            "PID 调试 "
        )
        self.resize(1100, 780)

        self.sid = 0
        self.claimed = False
        self.releasing = False

        self.serial_id = 0
        self.current = None
        self.jobs = []
        self.history = []
        self.search = None

        self.last_rx = 0
        self.last_beat = 0
        self.next_at = 0

        self.hello_ok = False
        self.beat_seq = 0
        self.beat_wait = {}
        self.good_beats = 0

        root = QVBoxLayout(self)

        toolbar = QHBoxLayout()
        root.addLayout(toolbar)

        for title, callback in [
            ("打开连接页", self.open_link),
            ("接管底盘", self.claim),
            ("停止测试", self.stop_test),
            ("释放底盘", self.release),
        ]:
            button = QPushButton(title)
            button.clicked.connect(callback)
            toolbar.addWidget(button)

        self.status = QLabel("未接管底盘。")
        root.addWidget(self.status)

        body = QHBoxLayout()
        root.addLayout(body, 1)

        self.form_widget = QWidget()
        form = QFormLayout(self.form_widget)
        body.addWidget(self.form_widget)

        self.mode = QComboBox()
        self.mode.addItems([
            "转向（度）",
            "直线（英寸）",
        ])
        form.addRow("测试类型", self.mode)

        self.inputs = {}

        for key, label, default, low, high in FIELDS:
            if key in INT_FIELDS:
                box = QSpinBox()
            else:
                box = QDoubleSpinBox()
                box.setDecimals(3)

            box.setRange(low, high)
            box.setValue(default)

            self.inputs[key] = box
            form.addRow(label, box)

        self.targets = QLineEdit("45,90")
        form.addRow("批量目标绝对值", self.targets)

        self.repeats = QSpinBox()
        self.repeats.setRange(1, 3)
        form.addRow("每方向重复次数", self.repeats)

        self.mode.currentIndexChanged.connect(
            self.change_mode
        )

        plots = QVBoxLayout()
        body.addLayout(plots, 1)

        self.graphs = []
        self.curves = []

        titles = [
            "目标 / 实测（灰线为所选历史实测）",
            "误差",
            "速度（度/s 或 in/s）",
        ]

        for title in titles:
            graph = pg.PlotWidget(title=title)
            graph.showGrid(x=True, y=True)
            graph.setLabel("bottom", "时间", units="s")

            plots.addWidget(graph)
            self.graphs.append(graph)

            curve = graph.plot(
                pen=pg.mkPen("#00c8ff", width=2)
            )
            self.curves.append(curve)

        self.target_curve = self.graphs[0].plot(
            pen=pg.mkPen("#ffb000", width=1)
        )

        self.reference = self.graphs[0].plot(
            pen=pg.mkPen("#aaaaaa", width=1)
        )

        actions = QHBoxLayout()
        root.addLayout(actions)

        self.run_buttons = []

        for title, kind in [
            ("单次测试", "single"),
            ("双向批量测试", "batch"),
            ("自动搜索 P / D", "search"),
        ]:
            button = QPushButton(title)

            button.clicked.connect(
                lambda checked=False, k=kind: self.start(k)
            )

            actions.addWidget(button)
            self.run_buttons.append(button)

        for title, callback in [
            ("采用所选参数", self.use_selected),
            ("复制参数代码", self.copy_code),
            ("保存全部 CSV", self.save_csv),
        ]:
            button = QPushButton(title)
            button.clicked.connect(callback)
            actions.addWidget(button)

        self.table = QTableWidget(0, 7)

        self.table.setHorizontalHeaderLabels([
            "编号",
            "类型 / 目标",
            "P / I / D",
            "结果",
            "最终误差",
            "超调",
            "稳定时间 ms",
        ])

        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )

        self.table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )

        self.table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )

        self.table.itemSelectionChanged.connect(
            self.show_history
        )

        root.addWidget(self.table)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(400)
        self.log.setMaximumHeight(120)
        root.addWidget(self.log)

        link.stream.connect(self.on_line)
        link.connection_lost.connect(self.on_disconnect)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(100)

        self.update_controls()

    def open_link(self):
        self.link.show()
        self.link.raise_()
        self.link.activateWindow()

    def worker(self):
        w = self.link.worker

        if (
            w is None
            or not w.isRunning()
            or self.link.stopping
            or not w.ready.is_set()
        ):
            raise RuntimeError(
                "请先在实时坐标页连接，并等待通道打开。"
            )

        return w
    def send(self, command):
        self.worker().send(command)
        self.log.appendPlainText(f"TX 排队 ({len(command) + 1} 字节): {command}")

    def on_disconnect(self, message):
        if self.sid or self.current or self.jobs or self.search is not None:
            self.invalidate_session("LINK_LOST", message, send_stop=False)

    def invalidate_session(self, status, message, send_stop=True):
        # 先撤销批量任务，避免 complete() 意外进入下一轮。
        self.jobs = []
        self.search = None
        if send_stop and self.sid:
            try:
                self.send(f"T3,STOP,{self.sid}")
            except Exception:
                pass
        self.complete(status)
        self.sid = 0
        self.claimed = False
        self.releasing = False
        self.hello_ok = False
        self.beat_wait.clear()
        self.good_beats = 0
        self.status.setText("测试已取消；请检查日志并重新接管底盘。")
        self.log.appendPlainText(message)
        self.update_controls()

    def claim(self):
        if self.sid:
            return

        try:
            self.worker()
            self.hello_ok = False
            self.beat_wait.clear()
            self.good_beats = 0
            self.last_beat = 0
            self.sid = secrets.randbelow(900000000) + 1
            self.last_rx = time.monotonic()

            self.send(f"T3,HELLO,{self.sid}")
            self.status.setText("等待 Brain 确认接管…")

        except Exception as error:
            self.sid = 0
            self.log.appendPlainText(str(error))

    def change_mode(self):
        linear = self.mode.currentIndex() == 1

        self.inputs["power"].setMinimum(
            60 if linear else 20
        )

        self.inputs["target"].setValue(
            24 if linear else 90
        )

        self.inputs["tol"].setValue(
            1 if linear else 2
        )

        self.inputs["slew"].setValue(
            20 if linear else 0
        )

        self.targets.setText(
            "12,24" if linear else "45,90"
        )

    def config(self):
        config = {
            key: box.value()
            for key, box in self.inputs.items()
        }

        config["mode"] = (
            "A" if self.mode.currentIndex() == 0 else "L"
        )

        return config

    def update_controls(self):
        running = (
            self.current is not None
            or bool(self.jobs)
            or self.search is not None
        )

        self.form_widget.setEnabled(not running)

        for button in self.run_buttons:
            button.setEnabled(
                self.claimed
                and not running
                and not self.releasing
            )

    def start(self, kind):
        if (
            not self.claimed
            or self.current
            or self.jobs
            or self.search is not None
            or self.releasing
        ):
            return

        config = self.config()
        limit = 180 if config["mode"] == "A" else 48

        try:
            if kind == "single":
                targets = [config["target"]]
            else:
                positive = [
                    float(value.strip())
                    for value in self.targets.text().split(",")
                ]

                if (
                    not 1 <= len(positive) <= 6
                    or any(
                        not math.isfinite(value)
                        or not 5 <= value <= limit
                        for value in positive
                    )
                ):
                    raise ValueError(
                        f"批量目标填写 1～6 个 5～{limit} 的正数。"
                    )

                targets = [
                    direction * angle
                    for angle in positive
                    for _ in range(self.repeats.value())
                    for direction in (1, -1)
                ]

            if any(
                not math.isfinite(value)
                or not 5 <= abs(value) <= limit
                for value in targets
            ):
                raise ValueError(
                    f"目标绝对值必须在 5～{limit} 之间。"
                )

            self.search = None

            if kind == "search":
                self.search = {
                    "base": deepcopy(config),
                    "targets": targets,
                    "round": 0,
                    "best": None,
                    "records": [],
                }

                self.make_round()
            else:
                self.jobs = [
                    dict(config, target=target)
                    for target in targets
                ]

            self.next_at = time.monotonic() + .3
            self.update_controls()

        except ValueError as error:
            self.log.appendPlainText(str(error))

    def make_round(self):
        search = self.search
        config = search["base"]

        spread = .4 if search["round"] == 0 else .2
        p, d = config["kp"], config["kd"]

        pairs = [
            (p, d),
            (max(.01, p * (1 - spread)), d),
            (min(50, p * (1 + spread)), d),
            (p, max(0, d * (1 - spread))),
            (
                p,
                min(300, d * (1 + spread) if d else 1),
            ),
        ]

        pairs = list(dict.fromkeys(
            (round(p, 3), round(d, 3))
            for p, d in pairs
        ))

        search["records"] = []

        self.jobs = [
            dict(config, kp=p, kd=d, target=target)
            for p, d in pairs
            for target in search["targets"]
        ]

        self.log.appendPlainText(
            f"搜索第 {search['round'] + 1}/2 轮，"
            f"共 {len(self.jobs)} 次；"
            "kI 和退出条件固定。"
        )

    def finish_round(self):
        search = self.search
        groups = {}

        for record in search["records"]:
            config = record["config"]
            key = (config["kp"], config["kd"])
            groups.setdefault(key, []).append(record)

        candidates = []

        for key, records in groups.items():
            if (
                len(records) == len(search["targets"])
                and all(r["passed"] for r in records)
            ):
                scores = [
                    r["metrics"]["score"]
                    for r in records
                ]

                candidates.append((
                    max(scores),
                    sum(scores) / len(scores),
                    key,
                ))

        if not candidates:
            self.log.appendPlainText(
                "本轮没有全部达标的参数组；不推荐失败参数。"
                "请查看曲线和超时时间。"
            )

            self.search = None
            return

        _, _, (p, d) = min(candidates)

        search["base"].update(kp=p, kd=d)
        search["best"] = (p, d)

        self.log.appendPlainText(
            f"本轮最佳 P={p}, D={d}；"
            "按最差测试优先比较。"
        )

        search["round"] += 1

        if search["round"] < 2:
            self.make_round()
        else:
            self.inputs["kp"].setValue(p)
            self.inputs["kd"].setValue(d)
            self.search = None

            self.log.appendPlainText(
                "搜索完成。结果已填入输入框；"
                "复制代码后再写入机器人项目。"
            )

    def launch_next(self):
        config = self.jobs.pop(0)
        self.serial_id += 1

        record = {
            "id": self.serial_id,
            "config": config,
            "rows": [],
            "status": "WAIT",
            "metrics": None,
            "passed": False,
        }

        self.current = record
        self.trial_started = time.monotonic()

        try:
            self.send(run_command(self.sid, record["id"], config))

            self.status.setText(
                f"试验 {record['id']}："
                f"目标 {config['target']}；"
                f"P={config['kp']}，D={config['kd']}"
            )

        except Exception as error:
            self.invalidate_session("SEND_ERROR", str(error))

    def complete(self, status):
        if self.current is None:
            return

        record = self.current
        record["status"] = status

        record["metrics"] = (
            metrics(record["rows"], record["config"])
            if status in ("SETTLED", "NOT_SETTLED", "TIMEOUT") else None
        )

        result = record["metrics"]

        record["passed"] = (
            status == "SETTLED"
            and result is not None
            and result["settled"] is not None
        )

        self.history.append(record)

        if self.search:
            self.search["records"].append(record)

        config = record["config"]

        row = self.table.rowCount()
        self.table.insertRow(row)

        entries = [
            str(record["id"]),
            f"{config['mode']} / {config['target']}",
            f"{config['kp']} / {config['ki']} / {config['kd']}",
            (
                "达标" if record["passed"]
                else status if result
                else status + " / 数据不足"
            ),
            f"{result['final']:.3f}" if result else "—",
            f"{result['overshoot']:.3f}" if result else "—",
            (
                str(result["settled"])
                if result and result["settled"] is not None
                else "未稳定"
            ),
        ]

        for column, value in enumerate(entries):
            self.table.setItem(
                row,
                column,
                QTableWidgetItem(value),
            )

        self.current = None
        self.next_at = time.monotonic() + .6

        if (
            status not in (
                "SETTLED",
                "NOT_SETTLED",
                "TIMEOUT",
            )
            or result is None
        ):
            self.jobs = []
            self.search = None

        elif not self.jobs and self.search:
            self.finish_round()

        self.update_controls()

    def on_line(self, line):
        parts = line.split(",")

        # 在会话过滤前保留握手/错误回复：否则损坏的 sid 或旧会话回复会悄悄消失。
        if len(parts) >= 2 and parts[0] == "T3" and parts[1] != "DATA":
            self.log.appendPlainText("RX: " + line)

        if len(parts) < 3 or parts[0] != "T3" or not self.sid:
            return

        try:
            if int(parts[2]) != self.sid:
                if parts[1] in ("HELLO", "ERROR"):
                    self.log.appendPlainText(
                        f"忽略不同会话回复：期望 sid={self.sid}，收到 sid={parts[2]}。"
                        "请核对发送/接收内容以及是否有其他调参程序运行。"
                    )
                return

            op = parts[1]

            if op == "HELLO" and len(parts) == 4:
                if parts[3] != "5":
                    self.send(f"T3,RELEASE,{self.sid}")
                    self.log.appendPlainText(
                        "请先上传与此页面配套的 v5 调参程序。"
                    )
                    self.sid = 0
                    self.claimed = False
                    self.status.setText(
                        "固件版本不匹配，请上传 v5 调参程序。"
                    )
                    self.update_controls()
                    return

                self.hello_ok = True
                self.last_rx = time.monotonic()
                self.status.setText(
                    "Brain 已接管，正在验证双向心跳…"
                )

            elif op == "ALIVE" and len(parts) == 4 and self.hello_ok:
                sequence = int(parts[3])
                sent = self.beat_wait.pop(sequence, None)
                now = time.monotonic()

                # 必须是对应近期请求的回复
                if sent is not None and 0 <= now - sent <= 1.2:
                    self.last_rx = now
                    self.good_beats += 1

                    if not self.claimed and self.good_beats >= 3:
                        self.claimed = True
                        self.status.setText(
                            "双向通信已验证；驾驶和机构按键暂停。"
                            "手柄 B 可停止测试。"
                        )
                        self.update_controls()

            elif op == "BYE":
                self.sid = 0
                self.claimed = False
                self.releasing = False
                self.status.setText(
                    "已释放底盘，恢复手动操作。"
                )
                self.update_controls()

            elif op == "ERROR":
                self.invalidate_session(
                    "REJECTED",
                    line + "\n本轮已取消；此错误不参与 PD 评分。",
                )

            elif (
                self.current
                and len(parts) >= 4
                and int(parts[3]) == self.current["id"]
            ):
                if op == "DATA" and len(parts) == 13:
                    values = [float(v) for v in parts[4:]]

                    if all(math.isfinite(v) for v in values):
                        self.current["rows"].append(values)

                elif op in ("BEGIN", "ACCEPT"):
                    self.current["status"] = "RUNNING"

                elif op == "END" and len(parts) == 5:
                    self.complete(parts[4])

        except (ValueError, IndexError):
            pass
    def tick(self):
        now = time.monotonic()

        if self.sid:
            try:
                self.worker()

                deadline = 2 if self.claimed else 4

                if now - self.last_rx > deadline:
                    if not self.hello_ok:
                        detail = (
                            "接管握手超时：4 秒内未收到本会话的 HELLO 回复。"
                            "此时尚未开始发送 BEAT；坐标接收正常不代表反向命令已到达。"
                        )
                    elif not self.claimed:
                        detail = (
                            "Brain 已回复 HELLO，但双向心跳验证未完成："
                            f"已收到 {self.good_beats}/3 个有效 ALIVE。"
                        )
                    else:
                        detail = "已接管后心跳中断：2 秒内未收到有效 ALIVE，已取消后续测试。"
                    raise RuntimeError(detail)

                if (
                    self.hello_ok
                    and not self.releasing
                    and now - self.last_beat >= 0.4
                ):
                    self.beat_seq += 1

                    self.beat_wait = {
                        sequence: sent
                        for sequence, sent in self.beat_wait.items()
                        if now - sent <= 1.2
                    }

                    self.beat_wait[self.beat_seq] = now

                    self.send(
                        f"T3,BEAT,{self.sid},{self.beat_seq}"
                    )
                    self.last_beat = now

            except Exception as error:
                self.invalidate_session("LINK_LOST", str(error))
                return

        if self.current:
            config = self.current["config"]

            limit = (
                config["timeout"] / 1000
                + config["hold"] / 1000
                + 4
            )

            if (
                self.current["status"] == "WAIT"
                and now - self.trial_started > 1.5
            ):
                self.stop_test()
                self.complete("NO_ACK")

            elif now - self.trial_started > limit:
                self.stop_test()
                self.complete("NO_RESULT")

            else:
                self.draw(self.current)

        elif (
            self.claimed
            and not self.releasing
            and self.jobs
            and now >= self.next_at
        ):
            self.launch_next()

    def stop_test(self):
        self.jobs = []
        self.search = None

        if self.sid:
            try:
                self.send(f"T3,STOP,{self.sid}")
            except Exception as error:
                self.log.appendPlainText(str(error))

        self.status.setText(
            "已请求停止；底盘仍由调参页接管。"
        )

        self.update_controls()

    def release(self):
        self.stop_test()

        if self.sid:
            try:
                self.send(f"T3,RELEASE,{self.sid}")
                self.releasing = True

                self.status.setText(
                    "等待 Brain 停车并释放底盘…"
                )

            except Exception as error:
                self.log.appendPlainText(str(error))

        self.update_controls()

    def draw(self, record):
        if not record["rows"]:
            return

        rows = record["rows"]
        x = [value[0] / 1000 for value in rows]

        for curve, column in zip(
            self.curves, [1, 2, 3]
        ):
            curve.setData(
                x,
                [value[column] for value in rows],
            )

        self.target_curve.setData(
            [x[0], x[-1]],
            [record["config"]["target"]] * 2,
        )

    def show_history(self):
        index = self.table.currentRow()

        if not 0 <= index < len(self.history):
            return

        record = self.history[index]

        if self.current:
            self.reference.setData(
                [v[0] / 1000 for v in record["rows"]],
                [v[1] for v in record["rows"]],
            )
        else:
            self.reference.clear()
            self.draw(record)

        self.log.appendPlainText(
            f"试验 {record['id']}："
            f"{record['status']}；"
            f"指标：{record['metrics']}"
        )

    def use_selected(self):
        if self.current or self.jobs:
            return

        index = self.table.currentRow()

        if not 0 <= index < len(self.history):
            return

        config = self.history[index]["config"]

        self.mode.setCurrentIndex(
            0 if config["mode"] == "A" else 1
        )

        for key, box in self.inputs.items():
            box.setValue(config[key])

    def copy_code(self):
        config = self.config()

        name = (
            "angular_controller"
            if config["mode"] == "A"
            else "lateral_controller"
        )

        keys = [
            "kp", "ki", "kd", "wind",
            "small", "small_ms",
            "large", "large_ms",
            "slew",
        ]

        args = ", ".join(
            f"{config[key]:g}"
            for key in keys
        )

        code = (
            f"lemlib::ControllerSettings "
            f"{name}({args});"
        )

        QApplication.clipboard().setText(code)
        self.log.appendPlainText("已复制：" + code)

    def save_csv(self):
        if not self.history:
            return

        path, _ = QFileDialog.getSaveFileName(
            self,
            "保存测试记录",
            "pid_tests.csv",
            "CSV (*.csv)",
        )

        if not path:
            return

        try:
            with open(
                path,
                "w",
                newline="",
                encoding="utf-8-sig",
            ) as file:
                writer = csv.writer(file)

                keys = ["mode"] + [
                    field[0] for field in FIELDS
                ]

                writer.writerow(
                    ["trial", "status", "passed"]
                    + keys
                    + [
                        "time_ms",
                        "measurement",
                        "error",
                        "speed",
                        "x",
                        "y",
                        "heading",
                        "endpoint_error",
                        "cross_track",
                    ]
                )

                for record in self.history:
                    for row in record["rows"]:
                        writer.writerow(
                            [
                                record["id"],
                                record["status"],
                                record["passed"],
                            ]
                            + [
                                record["config"][key]
                                for key in keys
                            ]
                            + row
                        )

            self.log.appendPlainText("已保存：" + path)

        except OSError as error:
            QMessageBox.warning(
                self,
                "保存失败",
                str(error),
            )

    def closeEvent(self, event):
        if self.sid:
            self.release()
            event.ignore()

            self.log.appendPlainText(
                "等待释放完成后，再关闭此页面。"
            )
        else:
            event.accept()
