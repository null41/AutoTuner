import sys
import math
import re
import json
from collections import deque
from copy import deepcopy
from functools import wraps
from pin_goal import PinDialog, pin_vector
from robot_config import parse_globals
from robot_preview import RobotPreview
from pathlib import Path
from pid_panel import PidPanel
from live_pose import LivePoseWindow
from PySide6.QtCore import Qt, Signal, QPointF, QTimer, QSaveFile, QIODevice
from PySide6.QtGui import QPen, QPixmap, QColor, QBrush, QIcon, QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QVBoxLayout,
    QLabel,
    QPushButton,
    QFileDialog,
    QGraphicsScene,
    QGraphicsView,
    QMessageBox,
    QGraphicsItem,
    QHBoxLayout,
    QDoubleSpinBox,
    QListWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QInputDialog,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QScrollArea,
    QComboBox,
    QLineEdit,
    QListView,
    QSpinBox,
    QPlainTextEdit,
    QCheckBox,
)
class MapScene(QGraphicsScene):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.map_pixmap = QPixmap()

    def has_map(self):
        return not self.map_pixmap.isNull()

    def set_map(self, pixmap):
        self.map_pixmap = QPixmap(pixmap)
        self.map_pixmap.setDevicePixelRatio(1.0)

        self.setSceneRect(
            0, 0,
            self.map_pixmap.width(),
            self.map_pixmap.height(),
        )
        self.invalidate(
            self.sceneRect(),
            QGraphicsScene.SceneLayer.BackgroundLayer,
        )
        self.update()

    def drawBackground(self, painter, rect):
        painter.save()
        try:
            super().drawBackground(painter, rect)

            if self.has_map():
                painter.drawPixmap(
                    QPointF(0, 0),
                    self.map_pixmap,
                )
        finally:
            painter.restore()
class MapView(QGraphicsView):
    map_clicked = Signal(float, float)

    def __init__(self, scene, parent=None):
        super().__init__(scene, parent)

        self._drag_index = None
        self._point_press_pos = None
        self._point_dragging = False
        self._drag_offset = QPointF()

        self.setViewportUpdateMode(
            QGraphicsView.ViewportUpdateMode.FullViewportUpdate
        )
        self.setCacheMode(
            QGraphicsView.CacheModeFlag.CacheNone
        )

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            mouse_pos = event.position().toPoint()

            if goal_pick and self.scene().has_map():
                hole = self.mapToScene(mouse_pos)
                if self.scene().sceneRect().contains(hole):
                    set_goal_pick(False)
                    edit_pin(len(route_points), pixel_to_field(hole.x(), hole.y()))
                event.accept()
                return

            # 优先检查路线点,包括点旁边的编号
            for hit in self.items(mouse_pos):
                item = hit

                while item is not None:
                    if item.data(0) == "route_point":
                        self._drag_before = snapshot()
                        self._drag_index = int(item.data(1))
                        self._point_press_pos = mouse_pos
                        self._point_dragging = False
                        self._drag_offset = (
                            self.mapToScene(mouse_pos)
                            - item.pos()
                        )

                        point_list.setCurrentRow(
                            self._drag_index
                        )

                        self.viewport().setCursor(
                            Qt.CursorShape.ClosedHandCursor
                        )

                        event.accept()
                        return

                    item = item.parentItem()

            # 没点到路线点,再判断是否拖动车身
            preview = getattr(self, "robot_preview", None)

            if (
                preview is not None
                and preview.owns_item(
                    self.itemAt(mouse_pos)
                )
            ):
                super().mousePressEvent(event)
                return
              # 点和车身都没点中时,再检查路线
            segments = find_route_segments(mouse_pos)

            if segments:
                event.accept()

                QTimer.singleShot(
                    0,
                    lambda indices=tuple(segments):
                        edit_segment_settings(indices),
                )
                return
            # 点击地图空白处:新增目标点
            scene = self.scene()

            if scene is not None and scene.has_map():
                point = self.mapToScene(mouse_pos)

                if scene.sceneRect().contains(point):
                    self.map_clicked.emit(
                        point.x(), point.y()
                    )
                    event.accept()
                    return

        super().mousePressEvent(event)

    def _move_dragged_point(self, event):
        point = (
            self.mapToScene(event.position().toPoint())
            - self._drag_offset
        )

        rect = self.scene().sceneRect()

        # 防止目标点被拖出地图
        x = max(rect.left(), min(point.x(), rect.right()))
        y = max(rect.top(), min(point.y(), rect.bottom()))

        move_waypoint(self._drag_index, x, y)

    def mouseMoveEvent(self, event):
        if self._drag_index is not None:
            distance = (
                event.position().toPoint()
                - self._point_press_pos
            ).manhattanLength()

            # 移动超过系统阈值，才视为拖动
            if distance >= QApplication.startDragDistance():
                self._point_dragging = True

            if self._point_dragging:
                self._move_dragged_point(event)

            event.accept()
            return

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._drag_index is not None
        ):
            distance = (
                event.position().toPoint()
                - self._point_press_pos
            ).manhattanLength()

            dragged = (
                self._point_dragging
                or distance >= QApplication.startDragDistance()
            )

            if dragged:
                self._move_dragged_point(event)
                record_edit("拖动路线点", self._drag_before)
            self._drag_before = None

            index = self._drag_index

            self._drag_index = None
            self._point_dragging = False
            self.viewport().unsetCursor()

            # 单击：打开当前点的设置
            if not dragged:
                point_list.setCurrentRow(index)
                QTimer.singleShot(
                    0, edit_point_variables
                )

            event.accept()
            return
        super().mouseReleaseEvent(event)
app = QApplication(sys.argv)
icon_path = Path(__file__).resolve().parent / "app.ico"
app.setWindowIcon(QIcon(str(icon_path)))
# 创建窗口
window = QWidget()
window.setWindowTitle("VEX Auton Editor")
window.resize(900, 650)
layout = QVBoxLayout(window)
# 顶部的状态文字
label = QLabel("请导入一张场地图")

import_button = QPushButton("导入场地图")
fit_button = QPushButton("适应窗口")
clear_button = QPushButton("清空路线")
undo_button = QPushButton("撤回上一步  (Ctrl+Z)")
undo_button.setEnabled(False)
delete_button = QPushButton("删除末点")
#定义按钮和物品
scene = MapScene()
view = MapView(scene)
cursor_item = None
route_points = []  # 保存目标点的图片坐标
route_items = []   # 保存画出来的点和线
# 从 globals.cpp 中识别出的可修改变量
robot_variables = {}
display_names = {}
# 每个点对应的变量修改,键是从 0 开始的点索引
point_overrides = {}
point_extra_code = {}
# 导入代码后，恢复生成窗口的起始参数
export_defaults = {}
# 键为线段索引:0 表示点1→点2,1 表示点2→点3
segment_settings = {}
layout.addWidget(label)
toolbar = QHBoxLayout()
for button in (import_button, fit_button, delete_button, clear_button, undo_button):
    toolbar.addWidget(button)
layout.addLayout(toolbar)

# 场地尺寸输入框,横向排列
size_layout = QHBoxLayout()
field_width_input = QDoubleSpinBox()
field_width_input.setRange(1, 1000)
field_width_input.setDecimals(2)
field_width_input.setValue(144)
field_width_input.setSuffix(" in")
field_height_input = QDoubleSpinBox()
field_height_input.setRange(1, 1000)
field_height_input.setDecimals(2)
field_height_input.setValue(144)
field_height_input.setSuffix(" in")
size_layout.addWidget(QLabel("场地宽度:"))
size_layout.addWidget(field_width_input)
size_layout.addWidget(QLabel("场地高度:"))
size_layout.addWidget(field_height_input)
layout.addLayout(size_layout)
robot_preview = RobotPreview(
    view,
    lambda: route_points,
    field_width_input,
    field_height_input,
    window,
)
layout.addWidget(robot_preview.controls)
robot_preview.get_segment_settings = (
    lambda index: get_segment_settings(index)
)
content_layout = QHBoxLayout()
side_panel = QWidget()
side_panel.setMinimumWidth(260)
side_panel.setMaximumWidth(360)
side_layout = QVBoxLayout(side_panel)
points_title = QLabel("目标点坐标(英寸)")
point_list = QListWidget()
point_list.setWordWrap(True)
point_list.setTextElideMode(Qt.TextElideMode.ElideNone)
point_list.setResizeMode(QListView.ResizeMode.Adjust)
point_list.setUniformItemSizes(False)
point_list.setHorizontalScrollBarPolicy(
    Qt.ScrollBarPolicy.ScrollBarAlwaysOff
)
point_list.setSortingEnabled(False)
side_layout.addWidget(points_title)
side_layout.addWidget(point_list)
pin_add_button = QPushButton("点选 Goal 放 Pin")
pin_add_button.setCheckable(True)
pin_edit_button = QPushButton("设置所选点的放 Pin 参数")
side_layout.addWidget(pin_add_button)
side_layout.addWidget(pin_edit_button)
robot_config_button = QPushButton("机器人配置")
side_layout.addWidget(robot_config_button)
side_layout.setStretchFactor(point_list, 1)
content_layout.addWidget(view, 1)
content_layout.addWidget(side_panel)
layout.addLayout(content_layout, 1)

# 创建独立窗口,并让主窗口管理它
config_window = QWidget(window, Qt.WindowType.Window)
config_window.setWindowTitle("机器人配置")
config_window.resize(850, 650)

config_layout = QVBoxLayout(config_window)
config_note = QLabel(
    "导入 globals.cpp,查看部件定义、初始配置和端口冲突"
)
config_layout.addWidget(config_note)

robot_import_button = QPushButton("导入 globals.cpp")
config_layout.addWidget(robot_import_button)

robot_tree = QTreeWidget()
robot_tree.setColumnCount(2)
robot_tree.setHeaderLabels(["名称 / 属性", "类型 / 配置"])
robot_tree.setColumnWidth(0, 240)
robot_tree.setSortingEnabled(False)

config_layout.addWidget(robot_tree, 1)
config_status = QLabel("尚未导入机器人配置")
config_layout.addWidget(config_status)
# Store model data; the pixmap is implicitly shared and graphics items are rebuilt.
undo_history = deque(maxlen=100)
edit_depth = 0
pin_settings = {}
goal_marks = []
config_entries = []
goal_pick = False
last_field_size = (field_width_input.value(), field_height_input.value())
last_body_size = (robot_preview.length_input.value(), robot_preview.width_input.value())


def snapshot():
    state = dict(points=list(route_points), segments=deepcopy(segment_settings),
                 overrides=deepcopy(point_overrides), extras=dict(point_extra_code),
                 pins=deepcopy(pin_settings), defaults=dict(export_defaults),
                 variables=deepcopy(robot_variables), aliases=dict(display_names),
                 entries=config_entries, field=last_field_size, body_size=last_body_size,
                 artwork=deepcopy(robot_preview.artwork),
                 map_key=scene.map_pixmap.cacheKey())
    return state, scene.map_pixmap, point_list.currentRow()


def record_edit(name, before):
    if snapshot()[0] != before[0]:
        undo_history.append((name, before))
        undo_button.setEnabled(True)
        undo_button.setText(f"撤回：{name}  (Ctrl+Z)")


def route_edit(name):
    def decorate(func):
        @wraps(func)
        def edit(*args, **kwargs):
            global edit_depth
            if edit_depth:
                return func(*args, **kwargs)
            before = snapshot()
            edit_depth += 1
            try:
                result = func(*args, **kwargs)
            finally:
                edit_depth -= 1
            record_edit(name, before)
            return result
        return edit
    return decorate


def undo_edit():
    global cursor_item, last_field_size, last_body_size, config_entries
    if not undo_history or edit_depth or view._drag_index is not None:
        return
    name, (state, pixmap, row) = undo_history.pop()
    set_goal_pick(False)
    scene.clear()
    cursor_item = None
    route_items.clear()
    route_points.clear()
    goal_marks.clear()
    scene.set_map(pixmap)
    last_field_size = state["field"]
    last_body_size = state["body_size"]
    if robot_preview.artwork != state["artwork"]:
        robot_preview.artwork = state["artwork"]
        robot_preview.settings.setValue("artwork_v1", json.dumps(robot_preview.artwork))
    widgets = (field_width_input, field_height_input, robot_preview.length_input, robot_preview.width_input)
    for widget, value in zip(widgets, last_field_size + last_body_size):
        old = widget.blockSignals(True)
        widget.setValue(value)
        widget.blockSignals(old)
    for target, key in [(segment_settings, "segments"), (point_overrides, "overrides"),
                        (point_extra_code, "extras"), (pin_settings, "pins"),
                        (export_defaults, "defaults"), (robot_variables, "variables"),
                        (display_names, "aliases")]:
        target.clear()
        target.update(state[key])
    config_entries = state["entries"]
    draw_robot_config()
    for x, y in state["points"]:
        add_waypoint(x, y, refresh=False)
    refresh_point_list()
    point_list.setCurrentRow(row)
    fit_map()
    label.setText(f"已撤回：{name}")
    undo_button.setEnabled(bool(undo_history))
    undo_button.setText(f"撤回：{undo_history[-1][0]}  (Ctrl+Z)" if undo_history else "撤回上一步  (Ctrl+Z)")


@route_edit("调整车身尺寸")
def change_body_size(*_):
    global last_body_size
    last_body_size = (robot_preview.length_input.value(), robot_preview.width_input.value())


def field_to_pixel(x, y):
    rect = scene.sceneRect()
    return (rect.left() + (x / field_width_input.value() + 0.5) * rect.width(),
            rect.top() + (0.5 - y / field_height_input.value()) * rect.height())


def goal_at(index):
    x, y = pixel_to_field(*route_points[index])
    dx, dy = pin_vector(**pin_settings[index])
    return x + dx, y + dy


@route_edit("调整场地尺寸")
def change_field_size(*_):
    global last_field_size
    # Preserve each hole's location on the image while keeping measured offsets in inches.
    old_w, old_h = last_field_size
    new_w, new_h = field_width_input.value(), field_height_input.value()
    for index, settings in pin_settings.items():
        dx, dy = pin_vector(**settings)
        x, y = pixel_to_field(*route_points[index])
        move_waypoint(index, *field_to_pixel(x + dx * (new_w / old_w - 1),
                                              y + dy * (new_h / old_h - 1)))
    last_field_size = (new_w, new_h)
    refresh_point_list()


def set_goal_pick(enabled):
    global goal_pick
    goal_pick = enabled
    pin_add_button.setChecked(enabled)
    view.viewport().setCursor(Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.ArrowCursor)
    if not enabled and label.text().startswith("点击 Goal 孔心"):
        label.setText("点击地图添加路线点")
    if enabled:
        label.setText("点击 Goal 孔心，可在弹窗输入精确坐标；Esc 取消。")


def toggle_goal_pick(enabled):
    if enabled and (not scene.has_map() or not route_points):
        set_goal_pick(False)
        label.setText("请先导入场地图，并添加机器人起点。")
        return
    set_goal_pick(enabled)


@route_edit("设置放 Pin 点")
def edit_pin(index, hole=None):
    creating = index == len(route_points)
    if index < 1 or index > len(route_points) or not scene.has_map():
        label.setText("请选择起点之后的一个路线点。")
        return
    existing = pin_settings.get(index)
    if hole is None:
        hole = goal_at(index) if existing else pixel_to_field(*route_points[index])
    previous = pixel_to_field(*route_points[index - 1])
    heading = math.degrees(math.atan2(hole[0] - previous[0], hole[1] - previous[1]))
    if not get_segment_settings(index - 1)["forwards"]:
        heading += 180
    last = next(reversed(pin_settings.values()), {})
    defaults = existing or dict(heading=heading % 360, forward=last.get("forward", 0.0),
                                right=last.get("right", 0.0))
    dlg = PinDialog(hole, **defaults, width=field_width_input.value(),
                    height=field_height_input.value(), parent=window)
    initial = (dlg.gx.value(), dlg.gy.value(), dlg.settings())
    if dlg.exec() == QDialog.DialogCode.Accepted and (
        existing is None or initial != (dlg.gx.value(), dlg.gy.value(), dlg.settings())
    ):
        px, py = field_to_pixel(*dlg.target())
        pin_settings[index] = dlg.settings()
        if index - 1 in segment_settings:
            segment_settings[index - 1].pop("end_heading", None)
        if creating:
            add_waypoint(px, py)
        else:
            move_waypoint(index, px, py)
        point_list.setCurrentRow(index)
    dlg.deleteLater()


def refresh_goal_marks():
    for item in goal_marks:
        scene.removeItem(item)
    goal_marks.clear()
    pen = QPen(QColor("#087f79"), 2)
    pen.setCosmetic(True)
    for index in pin_settings:
        gx, gy = field_to_pixel(*goal_at(index))
        px, py = route_points[index]
        link = scene.addLine(px, py, gx, gy, pen)
        ring = scene.addEllipse(-6, -6, 12, 12, pen)
        ring.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        ring.setPos(gx, gy)
        for item in (link, ring):
            item.setZValue(2)
            item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            goal_marks.append(item)


def fit_map():
    if scene.has_map():
        view.fitInView(
            scene.sceneRect(),
            Qt.AspectRatioMode.KeepAspectRatio,
        )


# 点击“导入场地图”时执行
@route_edit("导入场地图")
def import_map():
    global cursor_item
    file_path, _ = QFileDialog.getOpenFileName(
        window,
        "选择场地图",
        "",
        "图片文件 (*.png *.jpg *.jpeg *.bmp)",
    )
    if not file_path:
        return
    pixmap = QPixmap(file_path)
    # 检查图片是否读取成功
    if pixmap.isNull():
        QMessageBox.warning(
            window,
            "导入失败",
            "无法读取这张图片,请尝试其他 PNG 或 JPG 文件。",
        )
        return
    # 清除旧地图,然后加入新地图
    # 删除旧地图和所有图形
    set_goal_pick(False)
    scene.clear()
    pin_settings.clear()
    goal_marks.clear()
    # 清空对应的数据记录
    point_extra_code.clear()
    point_overrides.clear()
    cursor_item = None
    route_points.clear()
    route_items.clear()
    segment_settings.clear()
    # 加入新地图
    scene.set_map(pixmap)
    refresh_point_list()
    # 调整显示比例
    fit_map()
    label.setText(
        f"已导入地图:{pixmap.width()} × {pixmap.height()} 像素"
    )
def move_waypoint(index, x, y):
    if index is None or not 0 <= index < len(route_points):
        return

    route_points[index] = (x, y)

    dot = route_items[2 * index]
    dot.setPos(x, y)

    # 更新连接前一个点的线
    if index > 0:
        previous_x, previous_y = route_points[index - 1]

        route_items[2 * index - 1].setLine(
            previous_x, previous_y,
            x, y,
        )

    # 更新连接后一个点的线
    if index < len(route_points) - 1:
        next_x, next_y = route_points[index + 1]

        route_items[2 * index + 1].setLine(
            x, y,
            next_x, next_y,
        )

    # 刷新坐标列表及机器人预览
    refresh_point_list()
    point_list.setCurrentRow(index)

    # 红色光标跟随正在移动的点
    show_map_coordinates(x, y)
    cursor_item.show()
def pixel_to_field(pixel_x, pixel_y):
    # 当前图片在场景中的范围
    rect = scene.sceneRect()
    field_width = field_width_input.value()
    field_height = field_height_input.value()

    # 先求点击位置在图片中的比例,再转换为英寸
    field_x = (
        (pixel_x - rect.left()) / rect.width() - 0.5
    ) * field_width

    # 图片坐标向下为正,场地坐标向上为正
    field_y = (
        0.5 - (pixel_y - rect.top()) / rect.height()
    ) * field_height

    return field_x, field_y

def refresh_point_list():
    selected_row = point_list.currentRow()
    point_list.clear()
    for index, (pixel_x, pixel_y) in enumerate(route_points):
        field_x, field_y = pixel_to_field(pixel_x, pixel_y)

        text = (
            f"{index + 1}.  "
            f"X: {field_x:.2f}    Y: {field_y:.2f}"
        )
        if index in pin_settings:
            gx, gy = goal_at(index)
            text += f"\n放 Pin · 孔心 ({gx:.2f}, {gy:.2f}) · {pin_settings[index]['heading']:.2f}°"
        # 读取这个点设置的变量修改
        changes = point_overrides.get(index, {})
        if changes:
            descriptions = []
            for name, value in changes.items():
                if isinstance(value, bool):
                    value_text = "true" if value else "false"
                else:
                    value_text = str(value)
                # 这里使用显示别名
                descriptions.append(
                    f"{variable_label(name)} = {value_text}"
                )

            text += "\n到达后:\n" + "\n".join(descriptions)

        point_list.addItem(text)
        point_list.item(index).setToolTip(text)

    points_title.setText(
        f"目标点坐标(英寸)· 共 {len(route_points)} 个"
    )
    # 恢复选中位置
    if selected_row >= 0 and route_points:
        point_list.setCurrentRow(
            min(selected_row, len(route_points) - 1)
        )
    update_segment_styles()
    refresh_goal_marks()
    robot_preview.refresh()  
def variable_label(name):
    alias = display_names.get(name, "")

    if alias and alias != name:
        return f"{alias} [{name}]"

    return name
def get_segment_settings(index):
    settings = {
        "forwards": True,
        "async": False,
        "wait_ms": 0,
        "max_speed": 127,
        "timeout_ms": 0,
    }

    settings.update(segment_settings.get(index, {}))
    return settings


def find_route_segments(mouse_pos):
    hits = []

    for index in range(len(route_points) - 1):
        a = view.mapFromScene(QPointF(*route_points[index]))
        b = view.mapFromScene(QPointF(*route_points[index + 1]))

        dx = b.x() - a.x()
        dy = b.y() - a.y()
        length_squared = dx * dx + dy * dy

        if length_squared == 0:
            continue

        t = (
            (mouse_pos.x() - a.x()) * dx
            + (mouse_pos.y() - a.y()) * dy
        ) / length_squared

        t = max(0.0, min(1.0, t))

        distance_squared = (
            (mouse_pos.x() - a.x() - t * dx) ** 2
            + (mouse_pos.y() - a.y() - t * dy) ** 2
        )

        # 距离线段8个屏幕像素以内,都算点中
        if distance_squared <= 8 ** 2:
            hits.append((distance_squared, index))

    return [index for _, index in sorted(hits)]


def update_segment_styles():
    for index in range(len(route_points) - 1):
        settings = get_segment_settings(index)
        line = route_items[2 * index + 1]

        # 紫色前进,橙色倒车
        color = (
            "#CC00FF"
            if settings["forwards"]
            else "#FF9800"
        )

        pen = QPen(QColor(color))
        pen.setWidth(3)
        pen.setCosmetic(True)

        # 实线同步,虚线异步
        pen.setStyle(
            Qt.PenStyle.DashLine
            if settings["async"]
            else Qt.PenStyle.SolidLine
        )

        line.setPen(pen)

        direction = "前进" if settings["forwards"] else "倒车"
        mode = "异步" if settings["async"] else "同步"

        line.setToolTip(
            f"点 {index + 1} → 点 {index + 2}\n"
            f"{direction} · {mode}\n"
            f"最大速度:{settings['max_speed']} / 127\n"
            f"运动结束后等待:{settings['wait_ms']} ms\n"
            "点击修改"
        )


@route_edit("编辑线段")
def edit_segment_settings(indices):
    indices = [
        i for i in indices
        if 0 <= i < len(route_points) - 1
    ]

    if not indices:
        return

    index = indices[0]

    # 在交点或重叠处,先选择具体线段
    if len(indices) > 1:
        options = [
            f"点 {i + 1} → 点 {i + 2}"
            for i in indices
        ]

        choice, ok = QInputDialog.getItem(
            window,
            "选择线段",
            "这里有多条线,请选择:",
            options,
            0,
            False,
        )

        if not ok:
            return

        index = indices[options.index(choice)]

    settings = get_segment_settings(index)

    dialog = QDialog(window)
    dialog.setWindowTitle(
        f"线段设置:点 {index + 1} → 点 {index + 2}"
    )

    layout = QVBoxLayout(dialog)
    form = QFormLayout()

    direction_box = QComboBox()
    direction_box.addItem("前进", True)
    direction_box.addItem("倒车", False)
    direction_box.setCurrentIndex(
        0 if settings["forwards"] else 1
    )

    mode_box = QComboBox()
    mode_box.addItem("同步:等待本段运动结束", False)
    mode_box.addItem("异步:继续执行后续代码", True)
    mode_box.setCurrentIndex(
        1 if settings["async"] else 0
    )

        # 最大速度
    speed_box = QSpinBox()
    speed_box.setRange(0, 127)
    speed_box.setValue(settings["max_speed"])
    speed_box.setToolTip(
        "LemLib 输出上限,不是电机 RPM,也不是百分比。"
    )

    # 本段运动结束后的等待时间
    wait_box = QSpinBox()
    wait_box.setRange(0, 60000)
    wait_box.setSingleStep(100)
    wait_box.setSuffix(" ms")
    wait_box.setSpecialValueText("不等待")
    wait_box.setValue(settings["wait_ms"])
    timeout_box = QSpinBox()
    timeout_box.setRange(0, 60000)
    timeout_box.setSingleStep(100)
    timeout_box.setSuffix(" ms")
    timeout_box.setSpecialValueText("使用导出窗口默认值")
    timeout_box.setValue(settings["timeout_ms"])
    form.addRow("行驶方向:", direction_box)
    form.addRow("执行方式:", mode_box)
    form.addRow("最大速度(0-127):", speed_box)
    form.addRow("运动结束后等待:", wait_box)
    form.addRow("运动超时:", timeout_box)

    layout.addLayout(form)

    note = QLabel(
        "1000 ms = 1 秒；等待从本段运动结束后开始计时。\n"
        "异步段若设置了等待,生成代码时也需先等运动结束,再计时。\n"
        "这些参数用于后续代码生成,不改变手动拖动预览。"
    )
    note.setWordWrap(True)
    layout.addWidget(note)

    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Save
        | QDialogButtonBox.StandardButton.Cancel
    )

    buttons.button(
        QDialogButtonBox.StandardButton.Save
    ).setText("保存")
    buttons.button(
        QDialogButtonBox.StandardButton.Cancel
    ).setText("取消")

    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)

    if dialog.exec() == QDialog.DialogCode.Accepted:
        updated = {
            "forwards": direction_box.currentData(),
            "async": mode_box.currentData(),
            "wait_ms": wait_box.value(),
            "max_speed": speed_box.value(),
            "timeout_ms": timeout_box.value()
        }
        if any(settings.get(key) != value for key, value in updated.items()):
            segment_settings[index] = {**settings, **updated}
        refresh_point_list()

    dialog.deleteLater()
def add_waypoint(x, y, refresh=True):
    color = QColor("#CC00FF")

    # 如果已有目标点,就把上一个点连接到新点
    if route_points:
        previous_x, previous_y = route_points[-1]

        line_pen = QPen(color)
        line_pen.setWidth(2)
        line_pen.setCosmetic(True)

        line = scene.addLine(
            previous_x, previous_y,
            x, y,
            line_pen,
        )

        line.setZValue(1)
        line.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        route_items.append(line)
    route_points.append((x, y))
    dot = scene.addEllipse(
        -5, -5, 10, 10,
        QPen(color),
        QBrush(color),
    )
    dot.setFlag(
        QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations
    )
    dot.setPos(x, y)
    dot.setZValue(60)
    dot.setData(0, "route_point")
    dot.setData(1, len(route_points) - 1)
    dot.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
    number = scene.addSimpleText(str(len(route_points)))
    number.setParentItem(dot)
    number.setPos(8, -18)
    number.setBrush(QBrush(color))
    number.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
    route_items.append(dot)
    if refresh:
        refresh_point_list()
def show_map_coordinates(x, y):
    global cursor_item
    field_x, field_y = pixel_to_field(x, y)
    label.setText(
        f"场地坐标:({field_x:.2f}, {field_y:.2f}) in"
    )
    if cursor_item is None:
        pen = QPen(QColor("red"))
        pen.setWidth(2)
        cursor_item = scene.addEllipse(
            -4, -4, 8, 8, pen
        )
        cursor_item.setFlag(
            QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations
        )
        cursor_item.setZValue(10)
        cursor_item.setAcceptedMouseButtons(
            Qt.MouseButton.NoButton
        )
    cursor_item.setPos(x, y)
    cursor_item.show()

@route_edit("添加路线点")
def on_map_clicked(x, y):
    show_map_coordinates(x, y)
    add_waypoint(x, y)
    point_list.setCurrentRow(len(route_points) - 1)
    label.setText(
        label.text() + f"    目标点数量:{len(route_points)}"
    )
@route_edit("清空路线")
def clear_route():
    set_goal_pick(False)
    pin_settings.clear()
    if cursor_item is not None:
        cursor_item.hide()
    # 从场景中移除路线图形
    for item in route_items:
        scene.removeItem(item)
    segment_settings.clear()
    route_items.clear()
    point_overrides.clear()
    point_extra_code.clear()
    route_points.clear()
    refresh_point_list()
    label.setText("路线已清空,点击地图添加目标点")

@route_edit("删除末点")
def delete_last_point():

    if not route_points:
        label.setText("没有可以撤销的目标点")
        return
    pin_settings.pop(len(route_points) - 1, None)
    point_overrides.pop(len(route_points) - 1, None)
    segment_settings.pop(len(route_points) - 2, None)
    point_extra_code.pop(len(route_points) - 1, None)
    route_points.pop()
    last_dot = route_items.pop()
    scene.removeItem(last_dot)
    refresh_point_list()

    if route_points:
        last_line = route_items.pop()
        scene.removeItem(last_line)
        x, y = route_points[-1]
        show_map_coordinates(x, y)

        label.setText(
            label.text()
            + f"    目标点数量:{len(route_points)}"
        )
    else:
        # 所有目标点都已撤销,隐藏红色圆环
        if cursor_item is not None:
            cursor_item.hide()

        label.setText("所有目标点已撤销,点击地图重新添加")

@route_edit("导入机器人配置")
def import_robot_config():
    global config_entries
    file_path, _ = QFileDialog.getOpenFileName(
        config_window,
        "选择机器人配置文件",
        "",
        "C++ 文件 (*.cpp *.hpp *.h);;所有文件 (*)",
    )

    if not file_path:
        return

    # 读取源码文件
    try:
        with open(file_path, "r", encoding="utf-8-sig") as file:
            source = file.read()
    except (OSError, UnicodeError) as error:
        QMessageBox.warning(
            window,
            "读取失败",
            str(error),
        )
        return
    # 解析部件与变量
    entries = parse_globals(source)
    if not entries:
        QMessageBox.information(
            window,
            "没有识别结果",
            "没有找到当前识别器支持的定义,请选择 globals.cpp。",
        )
        return
    robot_variables.clear()

    for entry in entries:
        source_type = entry["type"]

    # 普通变量:以后生成赋值语句
        if source_type in {
            "bool", "int", "uint32_t", "float", "double"
     }:
            robot_variables[entry["name"]] = {
                **entry,
                "source_type": source_type,
                "target_kind": "variable",
            }

        # 气缸输出:使用布尔控件编辑
        elif source_type == "pros::ADIDigitalOut":
            # 你的定义例如:'H', false
            parts = entry["config"].rsplit(",", 1)

            initial_value = (
                parts[1].strip()
                if len(parts) == 2
                else "未指定"
            )

            robot_variables[entry["name"]] = {
                **entry,
                "source_type": source_type,
                "target_kind": "digital_out",
                "type": "bool",
                "config": initial_value,
            }
    # 重新导入机器人配置时,清除旧配置下的点设置
    point_overrides.clear()
    refresh_point_list()
    config_entries = entries
    draw_robot_config()


def draw_robot_config():
    entries = config_entries
    robot_tree.clear()
    if not entries:
        config_status.setText("尚未导入机器人配置")
        return
    conflict_count = 0
    for entry in entries:
        # 第一层:对象名和类型
        original_name = entry["name"]

        root = QTreeWidgetItem(
            robot_tree,
            [variable_label(original_name), entry["type"]],
        )

        # 原始名称单独保存,不依赖界面显示文字
        root.setData(
            0,
            Qt.ItemDataRole.UserRole,
            original_name,
        )

        root.setToolTip(
            0,
            f"源码名称:{original_name}\n双击修改显示别名",
        )
        # 展开后显示的详细信息
        QTreeWidgetItem(
            root,
            ["定义位置", f"第 {entry['line']} 行"],
        )

        config_item = QTreeWidgetItem(
            root,
            ["配置 / 初始值", entry["config"]],
        )
        # 长配置可以把鼠标放上去查看完整内容
        config_item.setToolTip(1, entry["config"])

        if entry["ports"]:
            QTreeWidgetItem(
                root,
                ["实际端口", ", ".join(entry["ports"])],
            )
        status_item = QTreeWidgetItem(
            root,
            ["检查结果", entry["status"]],
        )
        status_item.setToolTip(1, entry["status"])
        # 冲突对象标红,并自动展开
        if entry["status"].startswith("端口冲突"):
            conflict_count += 1
            root.setForeground(0, QBrush(QColor("red")))
            status_item.setForeground(1, QBrush(QColor("red")))
            root.setExpanded(True)
    config_status.setText(
        f"已识别 {len(entries)} 个对象或变量,"
        f"{conflict_count} 个对象存在端口冲突"
    )
def open_robot_config():
    config_window.showNormal()
    config_window.raise_()
    config_window.activateWindow()
point_list.itemClicked.connect(
    lambda item: edit_point_variables()
)

@route_edit("编辑点位和动作")
def edit_point_variables():
    row = point_list.currentRow()

    if row < 0 or row >= len(route_points):
        QMessageBox.information(
            window,
            "请选择目标点",
            "先在右侧坐标列表中选择一个点。",
        )
        return

    # 创建当前点的参数窗口
    dialog = QDialog(window)
    dialog.setWindowTitle(f"第 {row + 1} 个点:到达后的变量设置")
    dialog.resize(650, 500)

    position_form = QFormLayout()
    dialog_layout = QVBoxLayout(dialog)
    original_x, original_y = pixel_to_field(
        *route_points[row]
    )
    x_input = QDoubleSpinBox()
    y_input = QDoubleSpinBox()

    for box in (x_input, y_input):
        box.setDecimals(3)
        box.setSingleStep(0.1)
        box.setSuffix(" in")

    x_input.setRange(
        -field_width_input.value() / 2,
        field_width_input.value() / 2,
    )

    y_input.setRange(
        -field_height_input.value() / 2,
        field_height_input.value() / 2,
    )

    x_input.setValue(original_x)
    y_input.setValue(original_y)

    # 记录输入框最初显示的值
    initial_x = x_input.value()
    initial_y = y_input.value()

    position_form.addRow(
        "X(地图中心为0):", x_input
    )
    position_form.addRow(
        "Y(向上为正):", y_input
    )

    dialog_layout.addLayout(position_form)
    keep_pin = QCheckBox("作为放 Pin 点（取消可转为普通点）")
    if row in pin_settings:
        keep_pin.setChecked(True)
        dialog_layout.addWidget(keep_pin)


    note = QLabel(
        "可以同时修改多个变量。\n"
        "布尔值选择“不修改”,或数值留空,表示沿用此前状态。"
    )
    note.setWordWrap(True)
    dialog_layout.addWidget(note)

    # 使用滚动区域,变量多时也能显示
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)

    form_widget = QWidget()
    form_layout = QFormLayout(form_widget)
    form_layout.setFieldGrowthPolicy(
        QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
    )

    scroll.setWidget(form_widget)
    dialog_layout.addWidget(scroll, 1)

    # 读取这个点已有的设置
    existing = point_overrides.get(row, {})

    # 保存每个变量对应的输入控件
    editors = {}

    for name, variable in robot_variables.items():
        type_name = variable["type"]

        if type_name == "bool":
            editor = QComboBox()

            # None 表示不在这个点赋值
            editor.addItem("不修改,沿用此前状态", None)
            editor.addItem("true", True)
            editor.addItem("false", False)

            if name in existing:
                editor.setCurrentIndex(
                    1 if existing[name] else 2
                )

        else:
            editor = QLineEdit()
            editor.setPlaceholderText("留空表示不修改")

            if name in existing:
                editor.setText(str(existing[name]))

        editor.setToolTip(
            f"源码初始值:{variable['config']}\n"
            "这是源码初始值,不一定是执行到此点时的值。"
        )

        form_layout.addRow(
        f"{variable_label(name)}  ({type_name})",
            editor,
        )

        editors[name] = (type_name, editor)

    # 一次清除这个点的所有赋值
    dialog_layout.addWidget(
        QLabel("到达后额外执行的 C++ 代码:")
    )

    extra_code_editor = QPlainTextEdit()
    extra_code_editor.setPlaceholderText(
        "例如:\n"
        "Lift1.move_absolute(-250, 100);\n"
        "Lift2.move_absolute(250, 100);\n"
        "pros::delay(500);"
    )
    extra_code_editor.setPlainText(
        point_extra_code.get(row, "")
    )
    extra_code_editor.setMinimumHeight(120)

    dialog_layout.addWidget(extra_code_editor)
    reset_button = QPushButton("本点全部不修改")
    dialog_layout.addWidget(reset_button)

    def reset_fields():
        for type_name, editor in editors.values():
            if type_name == "bool":
                editor.setCurrentIndex(0)
            else:
                editor.clear()
                extra_code_editor.clear()

    reset_button.clicked.connect(reset_fields)

    # 保存 / 取消
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Save
        | QDialogButtonBox.StandardButton.Cancel
    )

    buttons.button(
        QDialogButtonBox.StandardButton.Save
    ).setText("保存")

    buttons.button(
        QDialogButtonBox.StandardButton.Cancel
    ).setText("取消")

    dialog_layout.addWidget(buttons)

    def save_all():
        # 先把所有输入读入临时字典
        # 全部检查通过后,才修改 point_overrides
        new_changes = {}

        for name, (type_name, editor) in editors.items():
            if type_name == "bool":
                value = editor.currentData()

                # false 也需要保存,不能写成 if value
                if value is not None:
                    new_changes[name] = value

                continue

            text = editor.text().strip()

            # 空白表示此点不修改该变量
            if not text:
                continue

            try:
                if type_name in {"int", "uint32_t"}:
                    value = int(text)

                    if type_name == "uint32_t":
                        if not 0 <= value <= 4294967295:
                            raise ValueError(
                                "uint32_t 必须在 0～4294967295 之间"
                            )

                    elif not -2147483648 <= value <= 2147483647:
                        raise ValueError(
                            "超出 32 位 int 的范围"
                        )

                else:
                    value = float(text)

                    if not math.isfinite(value):
                        raise ValueError("请输入有限数值")

                    if (
                        type_name == "float"
                        and abs(value) > 3.402823466e38
                    ):
                        raise ValueError("超出 float 的范围")

            except ValueError as error:
                QMessageBox.warning(
                    dialog,
                    "数值无效",
                    f"变量:{name}\n"
                    f"类型:{type_name}\n"
                    f"错误:{error}",
                )

                editor.setFocus()
                editor.selectAll()
                return

            new_changes[name] = value

        if row in pin_settings and not keep_pin.isChecked():
            pin_settings.pop(row)
        # 所有输入检查通过,统一提交
        if new_changes:
            point_overrides[row] = new_changes
        else:
            point_overrides.pop(row, None)
        extra_text = extra_code_editor.toPlainText().strip()
        if extra_text:
            point_extra_code[row] = extra_text
        else:
            point_extra_code.pop(row, None)
        x_changed = x_input.value() != initial_x
        y_changed = y_input.value() != initial_y
        if x_changed or y_changed:
            # 未修改的轴保留原来的精确坐标
            new_x = (
                x_input.value()
                if x_changed
                else original_x
            )
            new_y = (
                y_input.value()
                if y_changed
                else original_y
            )

            rect = scene.sceneRect()

            pixel_x = (
                rect.left()
                + (new_x / field_width_input.value() + 0.5)
                * rect.width()
            )

            pixel_y = (
                rect.top()
                + (0.5 - new_y / field_height_input.value())
                * rect.height()
            )

            move_waypoint(row, pixel_x, pixel_y)
        dialog.accept()

    buttons.accepted.connect(save_all)
    buttons.rejected.connect(dialog.reject)

    # 用户点击保存且检查通过后,更新右侧列表
    if dialog.exec() == QDialog.DialogCode.Accepted:
        refresh_point_list()
        point_list.setCurrentRow(row)

    dialog.deleteLater()
    refresh_point_list()
    point_list.setCurrentRow(row)

@route_edit("修改变量显示名称")
def rename_display_name(item, column):
    # 只允许双击顶层对象的名称列
    if item is None or column != 0:
        return

    if item.parent() is not None:
        return

    original_name = item.data(
        0,
        Qt.ItemDataRole.UserRole,
    )

    if not original_name:
        return

    current_alias = display_names.get(original_name, "")

    alias, ok = QInputDialog.getText(
        config_window,
        "修改显示别名",
        f"源码名称:{original_name}\n"
        "输入软件中显示的名称；留空恢复源码名称:",
        text=current_alias,
    )

    if not ok:
        return

    alias = alias.strip()

    if alias and alias != original_name:
        display_names[original_name] = alias
    else:
        display_names.pop(original_name, None)

    # 更新配置列表
    item.setText(0, variable_label(original_name))

    # 更新路线列表中显示的变量名称
    refresh_point_list()

    config_status.setText(
        f"显示名称已更新:{variable_label(original_name)}"
    )

def generate_auton_code(
    heading,
    start_delay,
    default_timeout,
    relative_origin,
    turn_before,
):
    if not route_points:
        raise ValueError("请先添加起点和目标点。")

    def number(value):
        if not math.isfinite(float(value)):
            raise ValueError("坐标或参数中出现了无效数字。")

        text = f"{float(value):.6f}".rstrip("0").rstrip(".")
        return "0" if text in {"", "-0"} else text

    def literal(value):
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, int):
            return str(value)
        if isinstance(value, float):
            return number(value)

        raise ValueError("变量值必须是布尔值或数值。")

    # 将图片坐标转换成英寸
    points = [
        pixel_to_field(x, y)
        for x, y in route_points
    ]

    # 可选择把起点平移为 (0, 0)
    if relative_origin:
        origin_x, origin_y = points[0]
        points = [
            (x - origin_x, y - origin_y)
            for x, y in points
        ]

    def actions(index):
        result = []

        for name, value in point_overrides.get(index, {}).items():
            variable = robot_variables.get(name)

            if variable is None:
                raise ValueError(
                    f"找不到变量定义:{name},请检查机器人配置。"
                )

            value_text = literal(value)

            is_piston = (
                variable.get("target_kind") == "digital_out"
                or variable.get("source_type") == "pros::ADIDigitalOut"
                or variable.get("type") == "pros::ADIDigitalOut"
            )

            if is_piston:
                result.append(
                    f"{name}.set_value({value_text});"
                )
            else:
                result.append(
                    f"{name} = {value_text};"
                )

        extra = point_extra_code.get(index, "").strip()
        if extra:
            result.extend(extra.splitlines())

        return result

    lines = []
    if pin_settings and relative_origin:
        lines.append(f"// @AutoTuner-Origin {number(origin_x)} {number(origin_y)}")
    if pin_settings and turn_before:
        lines.append("// @AutoTuner-TurnBefore")

    if start_delay:
        lines.append(f"pros::delay({start_delay});")

    x, y = points[0]

    lines.append(
        f"chassis.setPose("
        f"{{{number(x)}, {number(y)}, {number(heading)}}}"
        f");"
    )

    # 起点的设置作为初始化动作
    lines.extend(actions(0))

    pending = False

    for index in range(len(points) - 1):
        settings = get_segment_settings(index)

        forwards = settings["forwards"]
        asynchronous = settings["async"]
        speed = settings.get("max_speed", 127)
        wait_ms = int(settings.get("wait_ms", 0))
        timeout = int(
            settings.get("timeout_ms", 0) or default_timeout
        )

        if (
            not 0 <= speed <= 127
            or timeout <= 0
            or wait_ms < 0
        ):
            raise ValueError(
                f"第 {index + 1} 段的速度、超时或等待无效。"
            )

        x0, y0 = points[index]
        x, y = points[index + 1]

        lines.append("")
        lines.append(
            f"// 点 {index + 1} → 点 {index + 2}"
        )

        # 可选:每段开始前先原地转向
        if turn_before and (x != x0 or y != y0):
            if pending:
                lines.append("chassis.waitUntilDone();")
                pending = False

            angle = math.degrees(
                math.atan2(x - x0, y - y0)
            )

            if not forwards:
                angle += 180

            angle %= 360

            if pin_settings:
                lines.append("// @AutoTuner-GeneratedTurn")
            lines.append(
                f"chassis.turnToHeading("
                f"{number(angle)}, {timeout}, {{}}, false);"
            )

        pin = pin_settings.get(index + 1)
        if pin is not None:
            lines.append(f"// @AutoTuner-Pin {index + 1} {number(pin['forward'])} {number(pin['right'])}")
        end_heading = pin["heading"] if pin is not None else settings.get("end_heading")
        if end_heading is None:
            motion = "moveToPoint"
            coords = f"{number(x)}, {number(y)}"
        else:
            motion = "moveToPose"
            coords = f"{number(x)}, {number(y)}, {number(end_heading)}"
        lines.append(
            f"chassis.{motion}("
            f"{coords}, {timeout}, "
            f"{{.forwards = {literal(forwards)}, "
            f".maxSpeed = {number(speed)}}}, "
            f"{literal(asynchronous)});"
        )

        pending = asynchronous
        arrival_actions = actions(index + 1)

        # 到达后动作和等待,不能提前执行
        if pending and (arrival_actions or wait_ms > 0):
            lines.append("chassis.waitUntilDone();")
            pending = False

        lines.extend(arrival_actions)

        if wait_ms:
            lines.append(f"pros::delay({wait_ms});")

    # 保证最后一个异步运动结束后再离开自动程序
    if pending:
        lines.append("chassis.waitUntilDone();")

    return "\n".join(lines) + "\n"
def open_code_export():
    if not route_points:
        QMessageBox.information(
            window,
            "没有路线",
            "请先添加起点和目标点。",
        )
        return

    dialog = QDialog(window)
    dialog.setWindowTitle(
        "生成代码"
    )
    dialog.resize(900, 700)

    layout = QVBoxLayout(dialog)
    form = QFormLayout()

    heading_box = QDoubleSpinBox()
    heading_box.setRange(0, 359.99)
    heading_box.setDecimals(2)
    heading_box.setSuffix(" °")
    heading_box.setValue(
        export_defaults.get("heading", 0)
    )

    delay_box = QSpinBox()
    delay_box.setRange(0, 60000)
    delay_box.setSuffix(" ms")

    timeout_box = QSpinBox()
    timeout_box.setRange(1, 60000)
    timeout_box.setValue(1000)
    timeout_box.setSuffix(" ms")
    delay_box.setValue(
        export_defaults.get("start_delay", 0)
    )

    relative_box = QCheckBox(
        "将第一个点作为坐标原点 (0, 0)"
    )
    relative_box.setChecked(
        export_defaults.get("relative_origin", True)
    )

    turn_box = QCheckBox(
        "每段移动前,先原地转向该段行驶方向"
    )
    turn_box.setChecked(
        export_defaults.get("turn_before", False)
    )

    form.addRow(
        "起始朝向(0°朝地图上方):",
        heading_box,
    )
    form.addRow("开始前等待:", delay_box)
    form.addRow("默认运动超时:", timeout_box)

    layout.addLayout(form)
    layout.addWidget(relative_box)
    layout.addWidget(turn_box)

    note = QLabel(
        "第1个点是机器人起始位置,不会生成前往第1点的移动。\n"
        "各点动作按:变量设置 → 额外动作 → 线段等待,依次生成。\n"
        "同步及 waitUntilDone 等待的是运动结束,也可能因超时结束。"
    )
    note.setWordWrap(True)
    layout.addWidget(note)

    output = QPlainTextEdit()
    output.setReadOnly(True)
    output.setLineWrapMode(
        QPlainTextEdit.LineWrapMode.NoWrap
    )
    layout.addWidget(output, 1)

    row = QHBoxLayout()

    copy_button = QPushButton("复制代码")
    save_button = QPushButton("保存为 .cpp")
    close_button = QPushButton("关闭")

    row.addWidget(copy_button)
    row.addWidget(save_button)
    row.addWidget(close_button)
    layout.addLayout(row)

    def refresh(*_):
        try:
            code = generate_auton_code(
                heading_box.value(),
                delay_box.value(),
                timeout_box.value(),
                relative_box.isChecked(),
                turn_box.isChecked(),
            )

        except (ValueError, KeyError, TypeError) as error:
            output.setPlainText(
                f"无法生成代码:{error}"
            )
            copy_button.setEnabled(False)
            save_button.setEnabled(False)
            return None

        output.setPlainText(code)
        copy_button.setEnabled(True)
        save_button.setEnabled(True)
        return code

    def copy_code():
        code = refresh()

        if code is not None:
            QApplication.clipboard().setText(code)

    def save_code():
        code = refresh()

        if code is None:
            return

        path, _ = QFileDialog.getSaveFileName(
            dialog,
            "保存自动程序代码",
            "auton_body.cpp",
            "C++ 文件 (*.cpp);;所有文件 (*)",
        )

        if not path:
            return

        file = QSaveFile(path)
        data = code.encode("utf-8")

        if not file.open(QIODevice.OpenModeFlag.WriteOnly):
            QMessageBox.warning(
                dialog, "保存失败", file.errorString()
            )
            return

        if file.write(data) != len(data):
            error = file.errorString()
            file.cancelWriting()
            QMessageBox.warning(
                dialog, "保存失败", error
            )
            return

        if not file.commit():
            QMessageBox.warning(
                dialog, "保存失败", file.errorString()
            )
            return

        QMessageBox.information(
            dialog, "已保存", path
        )

    for box in (heading_box, delay_box, timeout_box):
        box.valueChanged.connect(refresh)

    relative_box.toggled.connect(refresh)
    turn_box.toggled.connect(refresh)

    copy_button.clicked.connect(copy_code)
    save_button.clicked.connect(save_code)
    close_button.clicked.connect(dialog.accept)

    refresh()
    dialog.exec()
    dialog.deleteLater()
def parse_auton_cpp(source):
    import re

    # Machine-readable C++ comments retain editor geometry without adding robot actions.
    pin_hints = {}
    origin = None
    generated_turns = "// @AutoTuner-TurnBefore" in source.splitlines()
    for line in source.splitlines():
        words = line.strip().split()
        if words[:2] == ["//", "@AutoTuner-Pin"]:
            if len(words) != 5:
                raise ValueError("放 Pin 注释格式错误。")
            i, f, r = int(words[2]), float(words[3]), float(words[4])
            if i in pin_hints or not all(math.isfinite(v) and abs(v) <= 1000 for v in (f, r)):
                raise ValueError("放 Pin 偏移无效。")
            pin_hints[i] = (f, r)
        elif words[:2] == ["//", "@AutoTuner-Origin"]:
            if len(words) != 4 or origin is not None:
                raise ValueError("路线原点注释无效。")
            origin = tuple(map(float, words[2:]))
            if not all(map(math.isfinite, origin)):
                raise ValueError("路线原点必须是有限数值。")

    if generated_turns:
        source = re.sub(r"(?m)^[ \t]*// @AutoTuner-GeneratedTurn[ \t]*\r?\n[ \t]*chassis\.turnToHeading\([^;\n]*\);", "", source)
    # 删除注释，但保留字符串中的特殊字符
    source = re.sub(
        r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*[\s\S]*?\*/',
        lambda m: (
            m.group(0)
            if m.group(0)[0] in "\"'"
            else " "
        ),
        source,
    )

    # 按完整语句拆分，支持跨行函数调用
    statements = []
    buffer = []
    quote = None
    escaped = False
    depth = 0

    for char in source:
        buffer.append(char)

        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue

        if char in "\"'":
            quote = char

        elif char == "(":
            depth += 1

        elif char == ")":
            depth -= 1
            if depth < 0:
                raise ValueError("代码括号不匹配。")

        elif char in "{}" and depth == 0:
            raise ValueError(
                "请导入本软件保存的函数体代码，"
                "不包含函数外壳、循环或条件代码块。"
            )

        elif char == ";" and depth == 0:
            statements.append("".join(buffer).strip())
            buffer = []

    if quote or depth or "".join(buffer).strip():
        raise ValueError(
            "代码不完整：请检查引号、括号和末尾分号。"
        )

    num = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
    name_pattern = r"[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*"

    points = []
    segments = {}
    overrides = {}
    extras = {}
    barriers = set()

    heading = 0.0
    start_delay = 0
    pending = False

    def numeric(text):
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("代码中包含无效数值。")
        return value

    def value_of(text):
        if text in {"true", "false"}:
            return text == "true"

        if re.fullmatch(r"[-+]?\d+", text):
            return int(text)

        return numeric(text)

    def add_extra(statement):
        extras.setdefault(
            len(points) - 1, []
        ).append(statement)

    for statement in statements:
        pose = re.fullmatch(
            rf"chassis\.setPose\s*\(\s*\{{\s*({num})\s*,\s*"
            rf"({num})\s*,\s*({num})\s*\}}\s*\)\s*;",
            statement,
        )

        if pose:
            if points:
                raise ValueError(
                    "暂不支持中途再次 setPose 改变坐标系。"
                )

            points.append((
                numeric(pose[1]),
                numeric(pose[2]),
            ))
            heading = numeric(pose[3]) % 360
            continue

        delay = re.fullmatch(
            r"pros::delay\s*\(\s*(\d+)\s*\)\s*;",
            statement,
        )

        # setPose 之前的 delay 是开始前等待
        if not points:
            if delay:
                start_delay += int(delay[1])

                if start_delay > 60000:
                    raise ValueError(
                        "开始前等待超过了当前界面的60000毫秒上限。"
                    )
                continue

            raise ValueError(
                "代码开头需要 "
                "chassis.setPose({x, y, heading});"
            )

        pose_move = re.fullmatch(
            rf"chassis\.moveToPose\s*\(\s*({num})\s*,\s*({num})\s*,\s*({num})\s*,(.*)",
            statement, re.S,
        )
        move_statement = statement
        if pose_move:
            move_statement = f"chassis.moveToPoint({pose_move[1]}, {pose_move[2]},{pose_move[4]}"
        move = re.fullmatch(
            rf"chassis\.moveToPoint\s*\(\s*({num})\s*,\s*({num})\s*,\s*"
            r"(\d+)\s*(?:,\s*\{([^{}]*)\}\s*)?"
            r"(?:,\s*(true|false)\s*)?\)\s*;",
            move_statement,
        )

        if move:
            settings = {
                "forwards": True,
                "async": move[5] != "false",
                "max_speed": 127,
                "timeout_ms": int(move[3]),
                "wait_ms": 0,
            }

            for field in (move[4] or "").split(","):
                if not field.strip():
                    continue

                param = re.fullmatch(
                    r"\s*\.(\w+)\s*=\s*(.*?)\s*",
                    field,
                )

                if not param:
                    raise ValueError(
                        "无法识别 moveToPoint 的参数。"
                    )

                key, value = param.groups()

                if (
                    key == "forwards"
                    and value in {"true", "false"}
                ):
                    settings["forwards"] = value == "true"

                elif (
                    key == "maxSpeed"
                    and re.fullmatch(r"\d+", value)
                ):
                    settings["max_speed"] = int(value)

                else:
                    raise ValueError(
                        f"当前编辑器不能恢复参数：{key} = {value}"
                    )

            if not 1 <= settings["timeout_ms"] <= 60000:
                raise ValueError(
                    "运动超时必须在1～60000毫秒之间。"
                )

            if not 0 <= settings["max_speed"] <= 127:
                raise ValueError(
                    "最大速度必须在0～127之间。"
                )

            if pose_move:
                settings["end_heading"] = numeric(pose_move[3]) % 360
            segments[len(points) - 1] = settings

            points.append((
                numeric(move[1]),
                numeric(move[2]),
            ))

            pending = settings["async"]
            continue

        if re.fullmatch(
            r"chassis\.waitUntilDone\s*\(\s*\)\s*;",
            statement,
        ):
            index = len(points) - 1

            if not extras.get(index) and not overrides.get(index):
                barriers.add(index)
            else:
                add_extra(statement)

            pending = False
            continue

        if pending:
            raise ValueError(
                "发现异步移动尚未 waitUntilDone 就执行其他动作。"
                "当前点动作表示“运动结束后执行”，"
                "无法无损恢复这种并行安排。"
            )

        if re.match(
            r"\s*(if|for|while|switch|do|return)\b",
            statement,
        ):
            raise ValueError(
                "当前导入器只支持顺序动作，"
                "不支持分支、循环或 return。"
            )

        if statement.startswith("chassis."):
            turn = re.fullmatch(
                rf"chassis\.turnToHeading\s*\(\s*({num})\s*,\s*"
                r"\d+\s*,\s*\{\s*\}\s*,\s*false\s*\)\s*;",
                statement,
            )

            if not turn:
                raise ValueError(
                    f"暂不能恢复这条底盘指令：{statement}"
                )

            # 转向保留在对应点的额外代码中
            add_extra(statement)
            continue

        assignment = re.fullmatch(
            rf"({name_pattern})\s*=\s*(true|false|{num})\s*;",
            statement,
        )

        piston = re.fullmatch(
            rf"({name_pattern})\.set_value\s*\(\s*(true|false)\s*\)\s*;",
            statement,
        )

        match = piston or assignment

        if match:
            name = match[1]
            variable = robot_variables.get(name, {})

            digital = (
                variable.get("target_kind") == "digital_out"
                or variable.get("source_type") == "pros::ADIDigitalOut"
                or variable.get("type") == "pros::ADIDigitalOut"
            )

            can_restore = (
                bool(variable)
                and bool(piston) == digital
                and name not in overrides.get(len(points) - 1, {})
                and not extras.get(len(points) - 1)
            )

            if can_restore:
                overrides.setdefault(
                    len(points) - 1, {}
                )[name] = value_of(match[2])
                continue

        # 电机动作和其他语句保留原顺序
        add_extra(statement)

    if not points:
        raise ValueError("没有找到起始位置。")

    # 点末尾的一个 delay 恢复为驶入线段的等待时间
    for index, statements_at_point in extras.items():
        if index > 0 and statements_at_point:
            last = re.fullmatch(
                r"pros::delay\s*\(\s*(\d+)\s*\)\s*;",
                statements_at_point[-1],
            )

            if last and int(last[1]) <= 60000:
                segments[index - 1]["wait_ms"] = int(last[1])
                statements_at_point.pop()

    # 保留没有其他到达动作的独立等待
    for index in barriers:
        if (
            index == 0
            or not (
                extras.get(index)
                or overrides.get(index)
                or segments[index - 1]["wait_ms"]
            )
        ):
            extras.setdefault(index, []).insert(
                0, "chassis.waitUntilDone();"
            )

    pins = {}
    for index, (forward, right) in pin_hints.items():
        if index < 1 or index >= len(points) or "end_heading" not in segments[index - 1]:
            raise ValueError("放 Pin 注释缺少对应的 moveToPose。")
        pins[index] = dict(heading=segments[index - 1].pop("end_heading"),
                           forward=forward, right=right)
    if origin is not None:
        points = [(x + origin[0], y + origin[1]) for x, y in points]
    return {
        "points": points,
        "pins": pins,
        "relative_origin": origin is not None,
        "turn_before": generated_turns,
        "segments": segments,
        "overrides": overrides,
        "extras": {
            i: "\n".join(statements_at_point)
            for i, statements_at_point in extras.items()
            if statements_at_point
        },
        "heading": heading,
        "start_delay": start_delay,
    }
@route_edit("导入路线代码")
def import_auton_code():
    if not scene.has_map():
        QMessageBox.information(
            window,
            "先导入地图",
            "请先导入场地图并设置场地尺寸。",
        )
        return

    path, _ = QFileDialog.getOpenFileName(
        window,
        "打开之前生成的代码",
        "",
        "C++ 或文本文件 (*.cpp *.txt);;所有文件 (*)",
    )

    if not path:
        return

    try:
        with open(path, "r", encoding="utf-8-sig") as file:
            data = parse_auton_cpp(file.read())

        rect = scene.sceneRect()
        pixel_points = []

        for x, y in data["points"]:
            px = (
                rect.left()
                + (x / field_width_input.value() + 0.5)
                * rect.width()
            )
            py = (
                rect.top()
                + (0.5 - y / field_height_input.value())
                * rect.height()
            )

            if not (
                rect.left() <= px <= rect.right()
                and rect.top() <= py <= rect.bottom()
            ):
                raise ValueError(
                    f"坐标 ({x}, {y}) 超出当前场地范围，"
                    "请检查场地尺寸。"
                )

            pixel_points.append((px, py))

    except (OSError, UnicodeError, ValueError) as error:
        QMessageBox.warning(
            window,
            "导入失败，原路线未修改",
            str(error),
        )
        return

    # 全部解析成功后才替换当前路线
    clear_route()

    if cursor_item is not None:
        cursor_item.hide()

    for x, y in pixel_points:
        add_waypoint(x, y, refresh=False)
    pin_settings.update(data["pins"])

    segment_settings.clear()
    segment_settings.update(data["segments"])

    point_overrides.clear()
    point_overrides.update(data["overrides"])

    point_extra_code.clear()
    point_extra_code.update(data["extras"])

    export_defaults.update({
        "heading": data["heading"],
        "start_delay": data["start_delay"],
        "relative_origin": data["relative_origin"],
        "turn_before": data["turn_before"],
    })

    refresh_point_list()
    point_list.setCurrentRow(0)
    robot_preview.reset_to_start()
    fit_map()

    label.setText(
        f"已从代码恢复 {len(route_points)} 个点；"
        "额外动作可在各点设置中查看。"
    )
clear_button.clicked.connect(clear_route)
import_button.clicked.connect(import_map)
fit_button.clicked.connect(fit_map)
view.map_clicked.connect(on_map_clicked)
robot_preview.get_arrival_heading = lambda i: pin_settings.get(i, {}).get(
    "heading", segment_settings.get(i - 1, {}).get("end_heading"))
robot_preview.draw_button.clicked.disconnect(robot_preview.edit_artwork)
robot_preview.draw_button.clicked.connect(route_edit("绘制车身外观")(robot_preview.edit_artwork))
for body_box in (robot_preview.length_input, robot_preview.width_input):
    body_box.setKeyboardTracking(False)
    body_box.valueChanged.connect(change_body_size)
undo_button.clicked.connect(undo_edit)
undo_shortcut = QShortcut(QKeySequence.StandardKey.Undo, window)
undo_shortcut.activated.connect(undo_edit)
undo_config_shortcut = QShortcut(QKeySequence.StandardKey.Undo, config_window)
undo_config_shortcut.activated.connect(undo_edit)
delete_button.clicked.connect(delete_last_point)
pin_add_button.toggled.connect(toggle_goal_pick)
pin_edit_button.setEnabled(False)
point_list.currentRowChanged.connect(lambda row: pin_edit_button.setEnabled(row > 0))
pin_edit_button.clicked.connect(lambda: edit_pin(point_list.currentRow()))
cancel_pick = QShortcut(QKeySequence("Escape"), window)
cancel_pick.activated.connect(lambda: set_goal_pick(False))
# 显示窗口并运行
for size_box in (field_width_input, field_height_input):
    size_box.setKeyboardTracking(False)
    size_box.valueChanged.connect(change_field_size)
robot_import_button.clicked.connect(import_robot_config)
robot_config_button.clicked.connect(open_robot_config)
robot_tree.itemDoubleClicked.connect(rename_display_name)
export_button = QPushButton("生成 / 复制 / 保存代码")
side_layout.addWidget(export_button)
export_button.clicked.connect(open_code_export)
import_code_button = QPushButton("导入已有代码")
side_layout.addWidget(import_code_button)
import_code_button.clicked.connect(import_auton_code)
live_pose_window = LivePoseWindow(window)
def open_live_pose():
    live_pose_window.show()
    live_pose_window.raise_()
    live_pose_window.activateWindow()
live_pose_button = QPushButton("实时坐标")
side_layout.addWidget(live_pose_button)
live_pose_button.clicked.connect(open_live_pose)
pid_window = PidPanel(live_pose_window, window)


def open_pid_panel():
    pid_window.show()
    pid_window.raise_()
    pid_window.activateWindow()


pid_button = QPushButton("PID 调试")
side_layout.addWidget(pid_button)
pid_button.clicked.connect(open_pid_panel)
if __name__ == "__main__":
    window.show()
    sys.exit(app.exec())
