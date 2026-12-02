"""Geometry and controls for a Clawscade placement. Distances are in inches."""
import math

from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QVBoxLayout,
)


def pin_vector(heading, forward, right):
    a = math.radians(heading)
    return (forward * math.sin(a) + right * math.cos(a),
            forward * math.cos(a) - right * math.sin(a))


def chassis_target(gx, gy, heading, forward, right):
    dx, dy = pin_vector(heading, forward, right)
    return gx - dx, gy - dy


class PinDialog(QDialog):
    def __init__(self, goal, heading, forward, right, width, height, parent):
        super().__init__(parent)
        self.setWindowTitle("放 Pin 目标")
        self.resize(390, 280)
        form = QFormLayout()
        def field(label, value, low, high, suffix=" in"):
            box = QDoubleSpinBox()
            box.setDecimals(4)
            box.setRange(low, high)
            box.setSingleStep(1 if suffix == "°" else 0.1)
            box.setSuffix(suffix)
            box.setValue(value)
            form.addRow(label, box)
            return box
        self.gx = field("Goal 孔心 X", goal[0], -width / 2, width / 2)
        self.gy = field("Goal 孔心 Y", goal[1], -height / 2, height / 2)
        # Appendix A, Field Element Locations in mm; map origin at the field center.
        preset = QComboBox()
        preset.addItem("地图点 / 自定义")
        near, far = 598.1 / 25.4, 1196.1 / 25.4
        for name, x, y in (("红方 · 下", -near, -far), ("红方 · 左", -far, -near),
                           ("蓝方 · 上", near, far), ("蓝方 · 右", far, near),
                           ("中立 · 左上", -far, near), ("中立 · 上左", -near, far),
                           ("中立 · 右下", far, -near), ("中立 · 下右", near, -far),
                           ("中央", 0.0, 0.0)):
            if abs(x) <= width / 2 and abs(y) <= height / 2:
                preset.addItem(f"{name}  ({x:.2f}, {y:.2f})", (x, y))
        preset.setToolTip("Override 附录 A 标称孔心；场地中心为原点，观众视角上方为 +Y。")
        form.insertRow(0, "Override 标称孔心", preset)
        def pick_preset(index):
            selected = preset.itemData(index)
            if selected is not None:
                self.gx.setValue(selected[0])
                self.gy.setValue(selected[1])
                preset.setCurrentIndex(index)
        preset.activated.connect(pick_preset)
        self.gx.valueChanged.connect(lambda: preset.setCurrentIndex(0))
        self.gy.valueChanged.connect(lambda: preset.setCurrentIndex(0))
        self.angle = field("放置朝向（0° 朝上，顺时针）", heading, 0, 360, "°")
        self.forward = field("跟踪中心到 Pin（前正、后负）", forward, -1000, 1000)
        self.right = field("跟踪中心到 Pin（右正、左负）", right, -1000, 1000)
        self.result_label = QLabel()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.result_label)
        layout.addWidget(buttons)
        def update():
            x, y = self.target()
            inside = abs(x) <= width / 2 and abs(y) <= height / 2
            message = f"底盘停车点  ({x:.3f}, {y:.3f}) in"
            self.result_label.setText(message if inside else message + "  · 超出场地")
            buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(inside)
        for box in (self.gx, self.gy, self.angle, self.forward, self.right):
            box.valueChanged.connect(update)
        update()

    def settings(self):
        return dict(heading=self.angle.value() % 360, forward=self.forward.value(),
                    right=self.right.value())

    def target(self):
        return chassis_target(self.gx.value(), self.gy.value(), **self.settings())
