import math
import copy
import json

from PySide6.QtCore import QObject, QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import (
    QColor, QBrush, QPen, QPolygonF, QPainter, QPainterPath, QTransform,
)
from PySide6.QtWidgets import (
    QCheckBox, QDoubleSpinBox, QGraphicsPolygonItem, QGroupBox,
    QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
    QWidget, QDialog, QDialogButtonBox, QColorDialog, QComboBox,
    QSpinBox, QMessageBox, QGraphicsView,
)
from shiboken6 import isValid


class _RouteCursor:
    """记录当前段和段内进度；只在经过端点之后才允许换到相邻段。"""
    def __init__(self):
        self.points = ()
        self.segment = 0
        self.fraction = 0.0

    def set_points(self, points):
        points = tuple(tuple(point) for point in points)
        if points == self.points:
            return
        # 在末尾添加点时保持位置；当前段被删除或改动时回到首点。
        prefix = self.segment + 2
        keep = (len(self.points) >= prefix and len(points) >= prefix
                and points[:prefix] == self.points[:prefix])
        self.points = points
        if not keep:
            self.reset()

    def _nonzero_segment(self, start, step):
        for index in range(start, len(self.points) - 1 if step > 0 else -1, step):
            if self.points[index] != self.points[index + 1]:
                return index
        return None

    def reset(self):
        self.segment = self._nonzero_segment(0, 1) or 0
        self.fraction = 0.0

    def position(self, sx, sy):
        if not self.points:
            return None
        if len(self.points) == 1:
            return (*self.points[0], 0.0, 0)
        a, b = self.points[self.segment:self.segment + 2]
        dx, dy = (b[0] - a[0]) / sx, (b[1] - a[1]) / sy
        heading = math.degrees(math.atan2(dx, -dy)) % 360 if dx or dy else 0.0
        return (a[0] + self.fraction * (b[0] - a[0]),
                a[1] + self.fraction * (b[1] - a[1]), heading, self.segment)

    def move(self, x, y, sx, sy):
        if len(self.points) < 2:
            return self.position(sx, sy)

        def project(index):
            a, b = self.points[index:index + 2]
            dx, dy = (b[0] - a[0]) / sx, (b[1] - a[1]) / sy
            px, py = (x - a[0]) / sx, (y - a[1]) / sy
            squared = dx * dx + dy * dy
            t = max(0.0, min(1.0, (px * dx + py * dy) / squared)) if squared else 0.0
            distance = (px - t * dx) ** 2 + (py - t * dy) ** 2
            return distance, t

        index = self.segment
        distance, fraction = project(index)
        # 必须在上一次移动中真正到达端点，才能在本次进入下一段。
        # 因此鼠标突然移到交叉的其他线段，也不会跳过目标点。
        if self.fraction >= 1.0 - 1e-9:
            next_index = self._nonzero_segment(self.segment + 1, 1)
            if next_index is not None:
                next_distance, next_fraction = project(next_index)
                if next_fraction > 1e-9 and next_distance <= distance + 1e-9:
                    index, fraction = next_index, next_fraction
        elif self.fraction <= 1e-9:
            previous = self._nonzero_segment(self.segment - 1, -1)
            if previous is not None:
                previous_distance, previous_fraction = project(previous)
                if previous_fraction < 1.0 - 1e-9 and previous_distance < distance - 1e-9:
                    index, fraction = previous, previous_fraction
        self.segment, self.fraction = index, fraction
        return self.position(sx, sy)


def body_geometry(length_in, width_in, heading, scale_x, scale_y):
    """在物理坐标中旋转矩形，再转换到图片坐标；返回轮廓和车头箭头。"""
    angle = math.radians(heading)
    forward = (math.sin(angle), math.cos(angle))
    right = (math.cos(angle), -math.sin(angle))

    def local(across, ahead):
        dx = across * right[0] + ahead * forward[0]
        dy = across * right[1] + ahead * forward[1]
        return (dx * scale_x, -dy * scale_y)

    body = [local(-width_in / 2, length_in / 2),
            local(width_in / 2, length_in / 2),
            local(width_in / 2, -length_in / 2),
            local(-width_in / 2, -length_in / 2)]
    arrow = [local(0, length_in * 0.45),
             local(-width_in * 0.15, length_in * 0.20),
             local(width_in * 0.15, length_in * 0.20)]
    return body, arrow


def draw_artwork(painter, strokes, transform):
    """图案使用车身内部的 0～1 坐标，随车身一起变换。"""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setWorldTransform(transform, True)
    painter.setClipRect(QRectF(0, 0, 1, 1), Qt.ClipOperation.IntersectClip)
    for stroke in strokes:
        points = [QPointF(*point) for point in stroke['points']]
        if not points:
            continue
        pen = QPen(QColor(stroke['color']))
        pen.setWidthF(stroke['width'])
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        kind = stroke['kind']
        if kind == 'pen':
            if len(points) == 1:
                painter.drawPoint(points[0])
            else:
                path = QPainterPath(points[0])
                for point in points[1:]:
                    path.lineTo(point)
                painter.drawPath(path)
        elif kind == 'line':
            painter.drawLine(points[0], points[-1])
        else:
            rect = QRectF(points[0], points[-1]).normalized()
            if kind == 'rect':
                painter.drawRect(rect)
            elif kind == 'ellipse':
                painter.drawEllipse(rect)
    painter.restore()


class _DrawingCanvas(QWidget):
    def __init__(self, length, width, strokes, parent=None):
        super().__init__(parent)
        self.length = length
        self.width_cm = width
        self.strokes = copy.deepcopy(strokes)
        self.active = None
        self.history = []
        self.kind = 'pen'
        self.color = '#f59e0b'
        self.pen_width = 0.008
        self.setMinimumSize(360, 360)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def body_rect(self):
        scale = min((self.width() - 64) / self.width_cm,
                    (self.height() - 80) / self.length)
        w, h = self.width_cm * scale, self.length * scale
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def normalized_point(self, point):
        rect = self.body_rect()
        return [max(0, min(1, (point.x() - rect.x()) / rect.width())),
                max(0, min(1, (point.y() - rect.y()) / rect.height()))]

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor('#111827'))
        rect = self.body_rect()
        painter.fillRect(rect, QColor('#173b49'))
        painter.setPen(QPen(QColor('#2b5362'), 1))
        for i in range(1, 10):
            x = rect.x() + i * rect.width() / 10
            y = rect.y() + i * rect.height() / 10
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        transform = QTransform(rect.width(), 0, 0, rect.height(), rect.x(), rect.y())
        strokes = self.strokes + ([self.active] if self.active else [])
        draw_artwork(painter, strokes, transform)
        painter.setPen(QPen(QColor('#22d3ee'), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)
        painter.setPen(QColor('#f87171'))
        painter.drawText(QRectF(0, rect.top() - 30, self.width(), 24),
                         Qt.AlignmentFlag.AlignCenter, '↑ 车头（图案上方）')
        painter.setPen(QColor('#e5e7eb'))
        painter.drawText(QRectF(0, rect.bottom() + 6, self.width(), 24),
                         Qt.AlignmentFlag.AlignCenter,
                         f'车宽 {self.width_cm:g} cm × 车长 {self.length:g} cm')

    def mousePressEvent(self, event):
        if (event.button() != Qt.MouseButton.LeftButton
                or not self.body_rect().contains(event.position())):
            event.ignore()
            return
        self.active = dict(kind=self.kind, color=self.color,
                           width=self.pen_width,
                           points=[self.normalized_point(event.position())])
        self.update()
        event.accept()

    def mouseMoveEvent(self, event):
        if self.active is None:
            return
        point = self.normalized_point(event.position())
        if self.active['kind'] == 'pen':
            if point != self.active['points'][-1]:
                self.active['points'].append(point)
        else:
            self.active['points'] = [self.active['points'][0], point]
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.active is not None:
            self.mouseMoveEvent(event)
            self.history.append(list(self.strokes))
            self.strokes.append(self.active)
            self.active = None
            self.update()
            event.accept()

    def undo(self):
        if self.history:
            self.strokes = self.history.pop()
            self.update()

    def clear(self):
        if self.strokes:
            self.history.append(list(self.strokes))
            self.strokes = []
            self.update()


class _DrawingDialog(QDialog):
    def __init__(self, length, width, strokes, parent=None):
        super().__init__(parent)
        self.setWindowTitle('绘制车身外观')
        self.resize(680, 650)
        layout = QVBoxLayout(self)
        note = QLabel('在轮廓内部按住左键绘画。图案会跟随车身移动、转向和缩放。\n'
                      '这是外观标记，不会改变车身尺寸或执行机构动作。')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.canvas = _DrawingCanvas(length, width, strokes)
        toolbar = QHBoxLayout()
        self.tool = QComboBox()
        for label, kind in [('画笔', 'pen'), ('直线', 'line'),
                            ('矩形', 'rect'), ('椭圆', 'ellipse')]:
            self.tool.addItem(label, kind)
        self.tool.currentIndexChanged.connect(self.change_tool)
        toolbar.addWidget(self.tool)
        self.color_button = QPushButton('颜色')
        self.color_button.clicked.connect(self.choose_color)
        toolbar.addWidget(self.color_button)
        toolbar.addWidget(QLabel('粗细'))
        thickness = QSpinBox()
        thickness.setRange(1, 30)
        thickness.setValue(8)
        thickness.valueChanged.connect(self.change_width)
        toolbar.addWidget(thickness)
        undo = QPushButton('撤销')
        undo.clicked.connect(self.canvas.undo)
        clear = QPushButton('清空图案')
        clear.clicked.connect(self.canvas.clear)
        toolbar.addWidget(undo)
        toolbar.addWidget(clear)
        layout.addLayout(toolbar)
        layout.addWidget(self.canvas, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText('保存并应用')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('取消')
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.update_color_button()

    def change_tool(self, *_):
        self.canvas.kind = self.tool.currentData()

    def change_width(self, value):
        self.canvas.pen_width = value / 1000

    def update_color_button(self):
        color = QColor(self.canvas.color)
        foreground = '#111827' if color.lightness() > 150 else '#ffffff'
        self.color_button.setStyleSheet(
            f'background-color: {color.name()}; color: {foreground}; padding: 5px;')

    def choose_color(self):
        color = QColorDialog.getColor(QColor(self.canvas.color), self, '选择画笔颜色')
        if color.isValid():
            self.canvas.color = color.name()
            self.update_color_button()


def _load_artwork(settings):
    """读取本机已保存的图案；无效数据不进入绘制函数。"""
    try:
        data = json.loads(settings.value('artwork_v1', '[]'))
        if not isinstance(data, list):
            return []
        for stroke in data:
            if stroke['kind'] not in {'pen', 'line', 'rect', 'ellipse'}:
                return []
            if not QColor(stroke['color']).isValid() or not 0 < stroke['width'] <= 0.03:
                return []
            if not stroke['points']:
                return []
            for point in stroke['points']:
                if len(point) != 2 or any(not 0 <= v <= 1 for v in point):
                    return []
        return data
    except (ValueError, TypeError, KeyError):
        return []


class _RobotItem(QGraphicsPolygonItem):
    def __init__(self, preview):
        super().__init__()
        self.preview = preview
        self.drag_offset = QPointF()
        self.arrow = QPolygonF()
        pen = QPen(QColor("#008cba"))
        pen.setWidth(2)
        pen.setCosmetic(True)
        self.setPen(pen)
        self.setBrush(QBrush(QColor(0, 180, 230, 65)))
        self.setZValue(50)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("按住拖动：机器人中心吸附路线；红色三角形是车头")

    def paint(self, painter, option, widget=None):
        painter.save()
        super().paint(painter, option, widget)
        body = self.polygon()
        if len(body) >= 4:
            origin = body[0]
            right = body[1] - origin
            back = body[3] - origin
            transform = QTransform(right.x(), right.y(), back.x(), back.y(),
                                   origin.x(), origin.y())
            draw_artwork(painter, self.preview.artwork, transform)
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#ef4444")))
        painter.drawPolygon(self.arrow)
        painter.restore()
        painter.restore()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_offset = event.scenePos() - self.pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
        else:
            event.ignore()

    def mouseMoveEvent(self, event):
        target = event.scenePos() - self.drag_offset
        self.preview.move_to(target.x(), target.y())
        event.accept()

    def mouseReleaseEvent(self, event):
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        event.accept()


class RobotPreview(QObject):
    """controls 可加入主页面或配置窗口的布局，refresh() 在路线变化后调用。"""

    def __init__(self, view, get_points, field_width_input,
                 field_height_input, parent=None):
        super().__init__(parent)
        self.view = view
        self.get_points = get_points
        self.field_width_input = field_width_input
        self.field_height_input = field_height_input
        self.item = None
        self.anchor = None
        self.heading = 0.0
        self.route_cursor = _RouteCursor()
        self.settings = QSettings('AutoTuner', 'RobotPreview')
        self.artwork = _load_artwork(self.settings)
        view.robot_preview = self
        # 移动透明图元时重绘整个视口，包括底图，避免局部更新残留。
        view.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        view.setCacheMode(QGraphicsView.CacheModeFlag.CacheNone)
        view.setOptimizationFlag(QGraphicsView.OptimizationFlag.DontSavePainterState, False)

        self.controls = QGroupBox("机器人尺寸与路线预览", parent)
        box = QVBoxLayout(self.controls)
        row = QHBoxLayout()

        self.length_input = QDoubleSpinBox()
        self.width_input = QDoubleSpinBox()
        for control, default in ((self.length_input, 35), (self.width_input, 37)):
            control.setRange(0.1, 300.0)
            control.setDecimals(1)
            control.setSuffix(" cm")
            control.setValue(default)

        self.enabled = QCheckBox("显示机器人")
        self.enabled.setChecked(True)
        self.reset_button = QPushButton("回到首点")
        row.addWidget(QLabel("车长（前后）"))
        row.addWidget(self.length_input)
        row.addWidget(QLabel("车宽（左右）"))
        row.addWidget(self.width_input)
        row.addWidget(self.enabled)
        row.addWidget(self.reset_button)
        box.addLayout(row)
        self.draw_button = QPushButton('绘制车身外观')
        self.draw_button.clicked.connect(self.edit_artwork)
        box.addWidget(self.draw_button)
        self.status = QLabel("先导入地图并添加路线点；尺寸请填写实测值。")
        self.status.setWordWrap(True)
        box.addWidget(self.status)

        for control in (self.length_input, self.width_input,
                        field_width_input, field_height_input):
            control.valueChanged.connect(self.refresh)
        self.enabled.toggled.connect(self.refresh)
        self.reset_button.clicked.connect(self.reset_to_start)

    def edit_artwork(self, *_):
        dialog = _DrawingDialog(self.length_input.value(), self.width_input.value(),
                                self.artwork, self.controls.window())
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.artwork = copy.deepcopy(dialog.canvas.strokes)
            self.settings.setValue('artwork_v1', json.dumps(self.artwork))
            self.settings.sync()
            self.refresh()
            if self.settings.status() != QSettings.Status.NoError:
                QMessageBox.warning(self.controls, '图案保存失败',
                                    '本次预览已更新，但未能保存到本机设置。')
        dialog.deleteLater()

    def owns_item(self, item):
        """供 MapView 区分拖机器人与点击地图添加路线点。"""
        while item is not None:
            if isinstance(item, _RobotItem) and item.preview is self:
                return True
            item = item.parentItem()
        return False

    def _valid_item(self):
        # scene.clear() 会删除 C++ 对象，不能继续访问旧的 Python 包装对象。
        if self.item is not None and not isValid(self.item):
            self.item = None
            self.anchor = None
            self.route_cursor.reset()
        return self.item

    def reset_to_start(self, *_):
        self.anchor = None
        self.route_cursor.reset()
        self.refresh()

    def refresh(self, *_):
        item = self._valid_item()
        points = self.get_points()
        self.route_cursor.set_points(points)
        scene = self.view.scene()
        rect = scene.sceneRect() if scene is not None else None
        if not points or rect is None or rect.width() <= 0 or rect.height() <= 0:
            if item is not None:
                item.hide()
            self.anchor = None
            self.status.setText("先导入地图并添加路线点；尺寸请填写实测值。")
            return
        if not self.enabled.isChecked():
            if item is not None:
                item.hide()
            self.status.setText("预览已隐藏，可继续点击地图添加路线点。")
            return
        # 刷新尺寸/图案不能被当作一次拖动，尤其不能在交点重新选段。
        self._update_robot()

    def move_to(self, x, y):
        self._update_robot((x, y))

    def _update_robot(self, target=None):
        self._valid_item()
        scene = self.view.scene()
        points = self.get_points()
        self.route_cursor.set_points(points)
        if scene is None or not points or not self.enabled.isChecked():
            return
        rect = scene.sceneRect()
        sx = rect.width() / self.field_width_input.value()
        sy = rect.height() / self.field_height_input.value()
        if sx <= 0 or sy <= 0:
            return
        result = (self.route_cursor.move(*target, sx, sy) if target is not None
                  else self.route_cursor.position(sx, sy))
        cx, cy, heading, segment = result
        settings_getter = getattr(
            self, "get_segment_settings", None
        )

        if (
            len(points) >= 2
            and settings_getter is not None
            and not settings_getter(segment).get(
                "forwards", True
            )
        ):
            heading = (heading + 180) % 360
        # At a placement point the drive command specifies the final chassis heading.
        get_heading = getattr(self, "get_arrival_heading", None)
        fraction = self.route_cursor.fraction
        if get_heading and len(points) > 1 and (fraction <= 1e-9 or fraction >= 1 - 1e-9):
            point_index = segment if fraction <= 1e-9 else segment + 1
            arrival = get_heading(point_index)
            if arrival is not None:
                heading = arrival
        self.anchor = (cx, cy)
        self.heading = heading

        if self.item is None:
            self.item = _RobotItem(self)
            scene.addItem(self.item)

        body, arrow = body_geometry(
            self.length_input.value() / 2.54,
            self.width_input.value() / 2.54,
            heading, sx, sy,
        )
        self.item.arrow = QPolygonF([QPointF(*p) for p in arrow])
        self.item.setPolygon(QPolygonF([QPointF(*p) for p in body]))
        self.item.setPos(cx, cy)
        self.item.show()
        self.item.update()
        self.view.viewport().update()

        field_x = (cx - rect.center().x()) / sx
        field_y = (rect.center().y() - cy) / sy
        segment_text = (f"第 {segment + 1}→{segment + 2} 点之间"
                        if len(points) > 1 else "首点（朝向暂设为 0°）")
        self.status.setText(
            f"预览：X={field_x:.2f} in，Y={field_y:.2f} in，"
            f"朝向={heading:.1f}°；{segment_text}。红色三角形表示车头。"
        )
