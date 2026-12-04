"""Native infinite text canvas using ThinkDraw's members and directed links."""
import math
import re
from pathlib import Path

from PyQt5.QtCore import Qt, QEvent, QPointF, QRectF, pyqtSignal
from PyQt5.QtGui import (QColor, QFont, QFontMetricsF, QPainter, QPainterPath,
                         QPen, QPixmap, QPolygonF, QTextCursor)
from PyQt5.QtWidgets import (QAbstractScrollArea, QApplication, QInputDialog,
                             QMenu, QPlainTextEdit, QMessageBox)


class CanvasView(QAbstractScrollArea):
    keyboardStatusChanged = pyqtSignal(str)

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.outline = window.outline
        self.selection = set()
        self.composing = False
        self.scale = 1.0
        self.offset = QPointF(80, 80)
        self._views = {}
        self._draft = None
        self._loading = False
        self._gesture = None
        self._moving_pos = {}
        self._rects = {}
        self._items = {}
        self._pixmaps = {}
        self._keyboard_current = None
        self._keyboard_multi = False
        self._keyboard_link_source = None
        self._keyboard_move_group = None
        self._last_keyboard_status = None
        self._font = QFont(QApplication.font())
        self._font.setPointSize(window.font_size)
        self.setFrameShape(self.NoFrame)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.viewport().setMouseTracking(True)
        self.editor = QPlainTextEdit(self.viewport())
        self.editor.setFrameShape(self.NoFrame)
        self.editor.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.editor.setTabChangesFocus(False)
        self.editor.setUndoRedoEnabled(False)
        self.editor.installEventFilter(self)
        self.editor.textChanged.connect(self._edited)
        self.editor.hide()
        self.setAccessibleName("ThinkDraw キャンバス")
        self.apply_theme()
        self.rebuild()

    def viewport_point(self, point):
        return point * self.scale + self.offset

    def world_point(self, point):
        return (QPointF(point) - self.offset) / self.scale

    def _node(self, node_id):
        if hasattr(self.outline, "display_node"):
            return self.outline.display_node(node_id) or self.outline.nodes.get(node_id, {})
        return self.outline.nodes.get(node_id, {})

    def _item_text(self, node_id):
        node = self._node(node_id)
        title = node.get("title", "") or ("グループ" if node.get("type") == "group" else "")
        kind = node.get("type", "text")
        if kind not in ("text", "group", "note"):
            title = title or {"file": "添付ファイル", "image": "画像", "card": "カード", "alias": "参照"}.get(kind, kind)
        return title

    def _measure(self, item):
        node_id = item["id"]
        node = self._node(node_id)
        title = self._item_text(node_id)
        metrics = QFontMetricsF(self._font)
        maximum = max([metrics.horizontalAdvance(line) for line in title.split("\n")] or [0])
        requested_width = item.get("w", maximum + 28)
        if type(requested_width) not in (int, float) or not math.isfinite(requested_width):
            requested_width = maximum + 28
        width = max(120.0, min(440.0, requested_width))
        text_rect = metrics.boundingRect(QRectF(0, 0, width - 24, 100000), Qt.TextWordWrap, title or " ")
        height = max(metrics.height() + 24, text_rect.height() + 24)
        if node.get("type") == "group":
            height += 22
        elif node.get("body"):
            height += min(100, metrics.height() * min(4, len(node["body"].splitlines()) or 1)) + 12
        if self._image_for(node_id) is not None:
            height += 120
        frame_size = node.get("size")
        if node.get("type") == "frame" and isinstance(frame_size, dict):
            for name, value in frame_size.items():
                if type(value) not in (int, float) or not math.isfinite(value):
                    continue
                if name == "w":
                    width = max(40, value)
                elif name == "h":
                    height = max(40, value)
        position = self._moving_pos.get(node_id, (item.get("x", 0), item.get("y", 0)))
        return QRectF(float(position[0]), float(position[1]), width, height)

    def _image_for(self, node_id):
        node = self._node(node_id)
        filename = node.get("file")
        if not isinstance(filename, str) or Path(filename).suffix.lower() not in (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"):
            return None
        if filename in self._pixmaps:
            return self._pixmaps[filename]
        store = getattr(self.window, "store", None)
        if hasattr(store, "safe_asset"):
            candidate = store.safe_asset(filename)
            if candidate is None:
                return None
            candidate = Path(candidate)
        else:
            candidate = None
        root = getattr(store, "directory", None) or getattr(store, "asset_root", None)
        if root is None:
            return None
        root = Path(root).resolve()
        candidate = candidate or (root / filename).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            return None
        pixmap = QPixmap(str(candidate))
        self._pixmaps[filename] = None if pixmap.isNull() else pixmap
        return self._pixmaps[filename]

    def rebuild(self, *_args, **_kwargs):
        self._items = {item["id"]: item for item in self.outline.visible_items()}
        self.selection.intersection_update(self._items)
        if self._keyboard_current not in self._items:
            selected = self.outline.selected_id
            self._keyboard_current = selected if selected in self._items else next(
                (node_id for node_id in self._items if node_id in self.selection), None)
        if self._keyboard_link_source not in self._items:
            self._keyboard_link_source = None
        self._rects = {node_id: self._measure(item) for node_id, item in self._items.items()}
        self._position_editor()
        self.viewport().update()
        self.window.update_status()
        self._update_keyboard_status()

    def keyboard_status(self):
        if self._draft:
            return "文字編集 · Escで配置へ · Enter 次へ · Tab 接続"
        if self._keyboard_link_source:
            title = self._item_text(self._keyboard_link_source).replace("\n", " ")[:24]
            return "接続元「" + title + "」 · 矢印/Tab 相手選択 · Enter 接続 · Esc 取消"
        if self._keyboard_multi:
            return f"複数選択 {len(self.selection)}件 · Space 切替 · 矢印 選択 · Ctrl/⌘+G グループ · Esc 解除"
        return "配置 · 矢印/Tab 選択 · Shift+矢印 移動 · Enter 編集 · N 追加 · C 接続"

    def _update_keyboard_status(self):
        status = self.keyboard_status()
        self.setAccessibleDescription(status)
        if status != self._last_keyboard_status:
            self._last_keyboard_status = status
            self.keyboardStatusChanged.emit(status)

    def _current_item(self):
        if not self._keyboard_multi and len(self.selection) == 1:
            selected = next(iter(self.selection))
            if selected in self._items:
                return selected
        if self._keyboard_current in self._items:
            return self._keyboard_current
        return next(iter(self._items), None)

    def _select_keyboard(self, node_id):
        if node_id not in self._items:
            return
        self.outline.boundary()
        self._keyboard_current = node_id
        self.outline.selected_id = node_id
        if not self._keyboard_multi:
            self.selection = {node_id}
        self._ensure_item_visible(node_id)
        self._update_keyboard_status()
        self.viewport().update()

    def _ensure_item_visible(self, node_id):
        rect = self._rects.get(node_id)
        if rect is None:
            return
        shown = QRectF(self.viewport_point(rect.topLeft()), self.viewport_point(rect.bottomRight()))
        margin = 28
        width, height = self.viewport().width(), self.viewport().height()
        if shown.left() < margin or shown.width() > width - margin * 2:
            self.offset.setX(self.offset.x() + margin - shown.left())
        elif shown.right() > width - margin:
            self.offset.setX(self.offset.x() + width - margin - shown.right())
        if shown.top() < margin or shown.height() > height - margin * 2:
            self.offset.setY(self.offset.y() + margin - shown.top())
        elif shown.bottom() > height - margin:
            self.offset.setY(self.offset.y() + height - margin - shown.bottom())
        self._position_editor()

    def _navigate_keyboard(self, key):
        current = self._current_item()
        if current is None:
            return
        if self._keyboard_current is None and not self.selection:
            self._select_keyboard(current)
            return
        origin = self._rects[current].center()
        dx, dy = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0),
                  Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}[key]
        candidates = []
        for order, (node_id, rect) in enumerate(self._rects.items()):
            delta = rect.center() - origin
            forward = delta.x() * dx + delta.y() * dy
            if node_id == current or forward <= 0:
                continue
            distance = math.hypot(delta.x(), delta.y())
            candidates.append((distance, order, node_id))
        if candidates:
            self._select_keyboard(min(candidates)[2])
        else:
            self._select_keyboard(current)

    def _cycle_keyboard(self, direction):
        ids = list(self._items)
        if not ids:
            return
        current = self._current_item()
        index = ids.index(current) if current in ids and (self.selection or self._keyboard_current) else (-1 if direction > 0 else 0)
        self._select_keyboard(ids[(index + direction) % len(ids)])

    def _mark_keyboard(self):
        current = self._current_item()
        if current is None:
            return
        if not self._keyboard_multi:
            self.selection.clear()
            self._keyboard_multi = True
        self._keyboard_current = current
        self.selection.symmetric_difference_update({current})
        self._update_keyboard_status()
        self.viewport().update()

    def _move_keyboard(self, key):
        current = self._current_item()
        selected = self.selection or ({current} if current else set())
        if not selected or self._keyboard_link_source:
            return
        if self._keyboard_move_group is None:
            self.outline.boundary()
            self._keyboard_move_group = self.outline.focus_id
            self._moving_pos = {node_id: (self._items[node_id]["x"], self._items[node_id]["y"])
                                for node_id in selected if node_id in self._items}
        dx, dy = {Qt.Key_Left: (-20, 0), Qt.Key_Right: (20, 0),
                  Qt.Key_Up: (0, -20), Qt.Key_Down: (0, 20)}[key]
        self._moving_pos = {node_id: (x + dx, y + dy) for node_id, (x, y) in self._moving_pos.items()}
        self.rebuild()
        self._ensure_item_visible(current)

    def _commit_keyboard_move(self):
        if self._keyboard_move_group is None:
            return
        group, self._keyboard_move_group = self._keyboard_move_group, None
        positions, self._moving_pos = self._moving_pos, {}
        if self.outline.move(group, positions):
            self._changed()

    def _new_keyboard_item(self):
        current = self._current_item()
        rect = self._rects.get(current)
        if rect is None:
            point = self.world_point(self.viewport().rect().center()) - QPointF(100, 20)
        else:
            point = QPointF(rect.left(), rect.bottom() + 32)
        # Walking rectangles in top order finds a free slot in one pass.
        for other in sorted(self._rects.values(), key=lambda value: value.top()):
            candidate = QRectF(point.x(), point.y(), 260, 70)
            if other.adjusted(-16, -16, 16, 16).intersects(candidate):
                point.setY(other.bottom() + 32)
        self._ensure_point(point)
        self._start_edit(point.x(), point.y())

    def _begin_keyboard_link(self):
        current = self._current_item()
        if current is None:
            return
        self._keyboard_multi = False
        self._keyboard_link_source = current
        self._select_keyboard(current)

    def _finish_keyboard_link(self):
        source, target = self._keyboard_link_source, self._current_item()
        if not source or not target or source == target:
            return
        self._keyboard_link_source = None
        if self.outline.connect(source, target, toggle=True):
            self._changed()
        self._update_keyboard_status()
        self.viewport().update()

    def _zoom_keyboard(self, factor):
        anchor = QPointF(self.viewport().rect().center())
        world = self.world_point(anchor)
        self.scale = max(0.05, min(5.0, self.scale * factor))
        self.offset = anchor - world * self.scale
        self._position_editor()
        self.viewport().update()

    def set_font_size(self, size):
        self._font.setPointSize(size)
        self._position_editor()
        self.rebuild()

    def apply_theme(self):
        colors = self.window.colors
        stylesheet = (
            f"QPlainTextEdit {{ background: {colors['active']}; color: {colors['text']}; "
            f"border: 1px solid {colors['link']}; padding: 5px; "
            f"selection-background-color: {colors['selection']}; selection-color: {colors['selection_text']}; }}")
        if self.editor.styleSheet() != stylesheet:
            self.editor.setStyleSheet(stylesheet)
        self.viewport().update()

    def _changed(self):
        self.window.changed()
        if hasattr(self.window, "update_breadcrumbs"):
            self.window.update_breadcrumbs()
        self.rebuild()

    def _position_editor(self):
        if not self._draft:
            return
        draft = self._draft
        rect = self._rects.get(draft.get("id"))
        if rect is None:
            rect = QRectF(draft["x"], draft["y"], 260, 70)
        pos = self.viewport_point(rect.topLeft())
        width = max(170, round(rect.width() * self.scale))
        font = QFont(self._font)
        font.setPointSizeF(max(6, font.pointSizeF() * self.scale))
        self.editor.setFont(font)
        metrics = QFontMetricsF(font)
        body = self.editor.toPlainText() or " "
        bounds = metrics.boundingRect(QRectF(0, 0, width - 22, 100000), Qt.TextWordWrap, body)
        height = max(48, min(self.viewport().height(), round(bounds.height() + 28)))
        self.editor.setGeometry(round(pos.x()), round(pos.y()), width, height)
        self.editor.raise_()

    def _start_edit(self, x=0, y=0, node_id=None, parent=None):
        if not self.finish_input():
            return
        self._keyboard_link_source = None
        self._keyboard_multi = False
        self._keyboard_current = node_id
        if node_id is not None:
            item = self._items.get(node_id)
            if item is None:
                return
            x, y = item.get("x", 0), item.get("y", 0)
            text = self.outline.nodes[node_id].get("title", "")
            self.selection = {node_id}
        else:
            text = ""
            self.selection.clear()
        self._draft = {"id": node_id, "x": x, "y": y, "parent": parent}
        self._loading = True
        self.editor.setPlainText(text)
        self._loading = False
        self._position_editor()
        self.editor.show()
        self.editor.setFocus(Qt.OtherFocusReason)
        cursor = self.editor.textCursor()
        cursor.movePosition(QTextCursor.End)
        self.editor.setTextCursor(cursor)
        self._update_keyboard_status()
        self.viewport().update()

    def _edited(self):
        if self._loading or self._draft is None:
            return
        text = self.editor.toPlainText()
        draft = self._draft
        if draft["id"] is None:
            if not text:
                self._position_editor()
                return
            draft["id"] = self.outline.create_text(text, draft["x"], draft["y"])
            if draft["parent"] in self.outline.nodes:
                self.outline.connect(draft["parent"], draft["id"])
            self.selection = {draft["id"]}
            self._keyboard_current = draft["id"]
        else:
            if not self.outline.set_text(draft["id"], text):
                self._position_editor()
                return
        self._changed()

    def finish_input(self):
        self._commit_keyboard_move()
        if self.composing:
            QApplication.inputMethod().commit()
            if self.composing:
                return False
        if self._draft is not None:
            had_focus = self.editor.hasFocus()
            self._edited()
            self._draft = None
            self.editor.hide()
            self.outline.boundary()
            if had_focus:
                self.setFocus(Qt.OtherFocusReason)
            self._update_keyboard_status()
        return True

    def focus_editor(self):
        if self._draft:
            self.editor.setFocus(Qt.OtherFocusReason)
        else:
            self.setFocus(Qt.OtherFocusReason)

    def _incoming(self, node_id):
        for candidate in self._items:
            if any(link.get("to") == node_id for link in self.outline.nodes.get(candidate, {}).get("links", [])):
                return candidate
        return None

    def _next_draft(self, child=False):
        draft = dict(self._draft) if self._draft else None
        if draft is None or not self.finish_input():
            return
        node_id = draft["id"]
        rect = self._rects.get(node_id, QRectF(draft["x"], draft["y"], 200, 50))
        if child:
            x, y, parent = rect.right() + 100, rect.top(), node_id
        else:
            x, y = rect.left(), rect.bottom() + 30
            parent = self._incoming(node_id) if node_id else draft.get("parent")
        self._ensure_point(QPointF(x, y))
        self._start_edit(x, y, parent=parent)

    def _ensure_point(self, point):
        current = self.viewport_point(point)
        if current.x() > self.viewport().width() - 220:
            self.offset.setX(self.offset.x() - (current.x() - self.viewport().width() + 260))
        if current.y() > self.viewport().height() - 90:
            self.offset.setY(self.offset.y() - (current.y() - self.viewport().height() + 120))
        if current.x() < 20:
            self.offset.setX(self.offset.x() + 20 - current.x())
        if current.y() < 20:
            self.offset.setY(self.offset.y() + 20 - current.y())

    def add_text(self, *_args):
        point = self.world_point(self.viewport().rect().center())
        self._start_edit(point.x() - 100, point.y() - 20)

    def _draw_arrow(self, painter, first, second, kind, label, colors):
        if first == second:
            return
        rightward = second.center().x() >= first.center().x()
        start = QPointF(first.right() if rightward else first.left(), first.center().y())
        end = QPointF(second.left() if rightward else second.right(), second.center().y())
        bend = max(30.0, abs(end.x() - start.x()) * 0.45) * (1 if rightward else -1)
        path = QPainterPath(start)
        path.cubicTo(start + QPointF(bend, 0), end - QPointF(bend, 0), end)
        pen = QPen(QColor(colors["link"]), 1.6 / self.scale)
        if kind in ("dash", "dashed"):
            pen.setStyle(Qt.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)
        if kind not in ("line", "none"):
            d = 8 / self.scale * (1 if rightward else -1)
            painter.setBrush(QColor(colors["link"]))
            painter.drawPolygon(QPolygonF([end, end + QPointF(-d, -4 / self.scale), end + QPointF(-d, 4 / self.scale)]))
        if label:
            point = path.pointAtPercent(0.5)
            painter.setFont(self._font)
            painter.setPen(QColor(colors["text"]))
            painter.drawText(point, str(label))

    def paintEvent(self, _event):
        colors = self.window.colors
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.viewport().rect(), QColor(colors["background"]))
        # A quiet dot grid supplies orientation without bounding the canvas.
        step = max(12, round(32 * self.scale))
        painter.setPen(QColor(colors["guide"]))
        for x in range(round(self.offset.x()) % step, self.viewport().width(), step):
            for y in range(round(self.offset.y()) % step, self.viewport().height(), step):
                painter.drawPoint(x, y)
        painter.translate(self.offset)
        painter.scale(self.scale, self.scale)
        world_rect = QRectF(self.world_point(QPointF(0, 0)), self.world_point(QPointF(self.viewport().width(), self.viewport().height())))
        for node_id in self._items:
            first = self._rects[node_id]
            for link in self.outline.nodes.get(node_id, {}).get("links", []):
                if link.get("to") in self._rects:
                    self._draw_arrow(painter, first, self._rects[link["to"]], link.get("kind", "line"), link.get("label", ""), colors)
        group = self.outline.nodes.get(self.outline.focus_id, {})
        for stroke in group.get("strokes", []):
            if not isinstance(stroke, dict):
                continue
            points = stroke.get("p", [])
            if isinstance(points, str):
                try:
                    points = [float(value) for value in re.split(r"[\s,]+", points.strip()) if value]
                except ValueError:
                    continue
            if not isinstance(points, (list, tuple)) or any(type(value) not in (int, float) or not math.isfinite(value) for value in points):
                continue
            if len(points) < 2:
                continue
            path = QPainterPath(QPointF(points[0], points[1]))
            for index in range(2, len(points) - 1, 2):
                path.lineTo(points[index], points[index + 1])
            width = stroke.get("w", 2)
            if type(width) not in (int, float) or not math.isfinite(width):
                width = 2
            painter.setPen(QPen(QColor(colors["link"]), max(0.1, min(1000, width))))
            painter.drawPath(path)
        ordered_rects = sorted(self._rects.items(), key=lambda entry: self._node(entry[0]).get("type") != "frame")
        for node_id, rect in ordered_rects:
            if not rect.intersects(world_rect):
                continue
            node = self._node(node_id)
            selected = node_id in self.selection
            special = node.get("type") != "text"
            painter.setPen(QPen(QColor(colors["link"] if selected else colors["border"]), (1.5 if selected else 1) / self.scale))
            painter.setBrush(Qt.NoBrush if node.get("type") == "frame" else QColor(colors["active"] if selected or special else colors["background"]))
            if selected or special:
                painter.drawRoundedRect(rect, 5, 5)
            if not self._draft and node_id in (self._keyboard_current, self._keyboard_link_source):
                focus_pen = QPen(QColor(colors["accent"]), 2 / self.scale, Qt.DashLine)
                painter.setPen(focus_pen)
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(rect.adjusted(-4 / self.scale, -4 / self.scale,
                                                      4 / self.scale, 4 / self.scale), 5, 5)
            if self._draft and self._draft["id"] == node_id:
                continue
            painter.setFont(self._font)
            painter.setPen(QColor(colors["text"]))
            title_rect = rect.adjusted(12, 9, -12, -9)
            painter.drawText(title_rect, Qt.TextWordWrap | Qt.AlignTop, self._item_text(node_id))
            title_height = QFontMetricsF(self._font).boundingRect(title_rect, Qt.TextWordWrap, self._item_text(node_id) or " ").height()
            if node.get("type") == "group":
                small = QFont(self._font); small.setPointSizeF(max(8, small.pointSizeF() - 3))
                painter.setFont(small); painter.setPen(QColor(colors["muted"]))
                painter.drawText(rect.adjusted(12, 0, -12, -7), Qt.AlignBottom, "▸ " + str(len(node.get("members", []))) + " 項目")
            elif node.get("body"):
                painter.setPen(QColor(colors["note"]))
                small = QFont(self._font); small.setPointSizeF(max(8, small.pointSizeF() - 2)); painter.setFont(small)
                body_rect = rect.adjusted(12, 16 + title_height, -12, -8)
                painter.drawText(body_rect, Qt.TextWordWrap, "\n".join(node["body"].splitlines()[:4]))
            image = self._image_for(node_id)
            if image is not None:
                target = QRectF(rect.left() + 12, rect.bottom() - 125, rect.width() - 24, 115)
                scaled = image.scaled(int(target.width()), int(target.height()), Qt.KeepAspectRatio, Qt.SmoothTransformation)
                painter.drawPixmap(target.topLeft(), scaled)
            if self._items[node_id].get("ref"):
                painter.setPen(QColor(colors["link"])); painter.drawText(rect.topRight() + QPointF(-15, 14), "↗")
        if self._gesture and self._gesture["kind"] == "link":
            start = self._rects[self._gesture["id"]].center()
            painter.setPen(QPen(QColor(colors["link"]), 2 / self.scale, Qt.DashLine))
            painter.drawLine(start, self._gesture["current"])
        if self._keyboard_link_source in self._rects and self._keyboard_current in self._rects:
            painter.setPen(QPen(QColor(colors["accent"]), 2 / self.scale, Qt.DashLine))
            painter.drawLine(self._rects[self._keyboard_link_source].center(),
                             self._rects[self._keyboard_current].center())
        if self._gesture and self._gesture["kind"] == "marquee":
            rect = QRectF(self._gesture["world"], self._gesture["current"]).normalized()
            color = QColor(colors["selection"]); color.setAlpha(90)
            painter.setPen(QPen(QColor(colors["link"]), 1 / self.scale)); painter.setBrush(color); painter.drawRect(rect)

    def _hit(self, point):
        for node_id, rect in reversed(list(self._rects.items())):
            if rect.contains(point):
                if self._node(node_id).get("type") == "frame" and rect.adjusted(8, 36, -8, -8).contains(point):
                    continue
                return node_id
        return None

    def mousePressEvent(self, event):
        if not self.finish_input():
            return
        self.setFocus(Qt.MouseFocusReason)
        point = self.world_point(event.pos())
        node_id = self._hit(point)
        self._keyboard_current = node_id
        self._keyboard_link_source = None
        self._keyboard_multi = False
        additive = bool(event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier))
        if event.button() == Qt.LeftButton:
            if node_id and additive:
                self.selection.symmetric_difference_update({node_id})
            elif node_id and node_id not in self.selection:
                self.selection = {node_id}
            self._gesture = {"kind": "press", "id": node_id, "screen": QPointF(event.pos()), "world": point,
                             "current": point, "additive": additive, "base": set(self.selection), "button": Qt.LeftButton}
        elif event.button() in (Qt.RightButton, Qt.MiddleButton):
            if node_id and node_id not in self.selection:
                self.selection = {node_id}
            self._gesture = {"kind": "right-press", "id": node_id, "screen": QPointF(event.pos()), "world": point,
                             "current": point, "offset": QPointF(self.offset), "button": event.button(),
                             "positions": {key: (self._items[key].get("x", 0), self._items[key].get("y", 0)) for key in self.selection if key in self._items}}
        self.viewport().update()
        self._update_keyboard_status()

    def mouseMoveEvent(self, event):
        gesture = self._gesture
        if not gesture:
            return
        screen = QPointF(event.pos())
        moved = (screen - gesture["screen"]).manhattanLength() > 4
        if gesture["kind"] == "press" and moved:
            gesture["kind"] = "link" if gesture["id"] else "marquee"
            if not gesture["additive"] and not gesture["id"]:
                gesture["base"] = set()
        elif gesture["kind"] == "right-press" and moved:
            gesture["kind"] = "move" if gesture["id"] else "pan"
        gesture["current"] = self.world_point(screen)
        if gesture["kind"] == "pan":
            self.offset = gesture["offset"] + screen - gesture["screen"]
        elif gesture["kind"] == "move":
            delta = (screen - gesture["screen"]) / self.scale
            self._moving_pos = {key: (pos[0] + delta.x(), pos[1] + delta.y()) for key, pos in gesture["positions"].items()}
            self.rebuild()
        elif gesture["kind"] == "marquee":
            rect = QRectF(gesture["world"], gesture["current"]).normalized()
            self.selection = gesture["base"] | {node_id for node_id, node_rect in self._rects.items() if rect.intersects(node_rect)}
        self.viewport().update()

    def mouseReleaseEvent(self, event):
        gesture, self._gesture = self._gesture, None
        if not gesture:
            return
        point = self.world_point(event.pos())
        kind = gesture["kind"]
        if kind == "press":
            if gesture["id"]:
                if not gesture["additive"] and self._node(gesture["id"]).get("type") != "group":
                    self._start_edit(node_id=gesture["id"])
            else:
                if gesture["additive"]:
                    self.selection.clear()
                else:
                    self._start_edit(point.x(), point.y())
        elif kind == "link":
            target = self._hit(point)
            if target and target != gesture["id"]:
                self.outline.connect(gesture["id"], target, toggle=True)
                self._changed()
            elif target is None:
                self._start_edit(point.x(), point.y(), parent=gesture["id"])
        elif kind == "move":
            positions, self._moving_pos = self._moving_pos, {}
            self.outline.move(self.outline.focus_id, positions)
            self._changed()
        elif kind == "right-press" and event.button() == Qt.RightButton:
            self._context_menu(event.pos(), gesture["id"])
        self.viewport().update()
        self._update_keyboard_status()

    def mouseDoubleClickEvent(self, event):
        node_id = self._hit(self.world_point(event.pos()))
        if node_id and self._node(node_id).get("type") == "group":
            self.open_group(node_id)
        elif node_id:
            self._start_edit(node_id=node_id)

    def _context_menu(self, position, node_id):
        menu = QMenu(self)
        if node_id:
            menu.addAction("文字を編集", lambda: self._start_edit(node_id=node_id))
            menu.addAction("本文を編集…", lambda: self.edit_body(node_id))
            if self._node(node_id).get("type") == "group":
                menu.addAction("グループを開く", lambda: self.open_group(node_id))
            menu.addAction("選択をグループにする…", self.group_selection)
            menu.addAction("削除", self.delete_selection)
        else:
            point = self.world_point(position)
            menu.addAction("文字を置く", lambda: self._start_edit(point.x(), point.y()))
            menu.addAction("全体を表示", self.fit_all)
            if self.outline.focus_id != "root":
                menu.addAction("親へ戻る", self.go_parent)
        menu.exec_(self.viewport().mapToGlobal(position))

    def edit_body(self, node_id):
        if not self.finish_input():
            return
        node = self.outline.nodes[node_id]
        text, accepted = QInputDialog.getMultiLineText(self, "本文を編集", node.get("title", "本文"), node.get("body", ""))
        if accepted:
            self.outline.set_text(node_id, node.get("title", ""), body=text)
            self._changed()

    def group_selection(self, *_args):
        if not self.finish_input() or not self.selection:
            return
        title, accepted = QInputDialog.getText(self, "グループにする", "グループ名", text="グループ")
        if accepted:
            node_id = self.outline.group_nodes(list(self.selection), title or "グループ")
            if node_id is None:
                return
            self.selection = {node_id}
            self._keyboard_current = node_id
            self._keyboard_multi = False
            self._changed()
            self._ensure_item_visible(node_id)

    def delete_selection(self, *_args):
        if not self.finish_input() or not self.selection:
            return
        self.outline.delete(list(self.selection))
        self.selection.clear()
        self._keyboard_multi = False
        self._keyboard_link_source = None
        self._changed()

    def connect_selection(self, kind="line"):
        if not self.finish_input() or len(self.selection) < 2:
            return
        ordered = [node_id for node_id in self._items if node_id in self.selection]
        for source, target in zip(ordered, ordered[1:]):
            self.outline.connect(source, target, kind=kind, toggle=True)
        self._changed()

    def undo(self, *_args):
        if not self.finish_input():
            return
        if self.outline.undo():
            self._restore_keyboard_selection()

    def redo(self, *_args):
        if not self.finish_input():
            return
        if self.outline.redo():
            self._restore_keyboard_selection()

    def _restore_keyboard_selection(self):
        self._keyboard_multi = False
        self._keyboard_link_source = None
        self._keyboard_current = self.outline.selected_id
        self.selection = {self._keyboard_current} if self._keyboard_current else set()
        self._changed()
        self._ensure_item_visible(self._keyboard_current)

    def open_group(self, group):
        if not self.finish_input():
            return
        resolved = self._node(group)
        if resolved.get("type") != "group":
            return
        group = resolved["id"]
        self._views[self.outline.focus_id] = (QPointF(self.offset), self.scale)
        self.outline.set_focus(group)
        self.selection.clear()
        self._keyboard_current = None
        self._keyboard_multi = False
        self._keyboard_link_source = None
        if group in self._views:
            self.offset, self.scale = self._views[group]
        else:
            self.offset, self.scale = QPointF(80, 80), 1.0
        self._changed()
        if group not in self._views:
            self.fit_all()

    def go_home(self, *_args):
        self.open_group("root")

    def go_parent(self, *_args):
        if self.outline.focus_id != "root":
            previous = self.outline.focus_id
            parents = self.outline.parents_of(previous)
            self.open_group(parents[0] if parents else "root")
            self._select_keyboard(previous)

    def fit_all(self, *_args):
        if not self.finish_input():
            return
        if not self._rects:
            self.scale, self.offset = 1.0, QPointF(80, 80)
        else:
            bounds = QRectF()
            for rect in self._rects.values():
                bounds = bounds.united(rect)
            margin = 60
            self.scale = max(1e-9, min(1.5, (self.viewport().width() - margin) / max(1, bounds.width()), (self.viewport().height() - margin) / max(1, bounds.height())))
            self.offset = QPointF(self.viewport().width() / 2, self.viewport().height() / 2) - bounds.center() * self.scale
        self.viewport().update()

    def wheelEvent(self, event):
        if event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            position = event.posF() if hasattr(event, "posF") else QPointF(event.pos())
            anchor = self.world_point(position)
            self.scale = max(0.05, min(5.0, self.scale * math.pow(1.0015, event.angleDelta().y())))
            self.offset = position - anchor * self.scale
        else:
            delta = event.pixelDelta() if not event.pixelDelta().isNull() else event.angleDelta() / 2
            self.offset += QPointF(delta)
        self._position_editor()
        self.viewport().update()
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_editor()

    def eventFilter(self, watched, event):
        if watched is self.editor:
            if event.type() == QEvent.InputMethod:
                self.composing = bool(event.preeditString())
            elif event.type() == QEvent.KeyPress and not self.composing:
                key, mods = event.key(), event.modifiers()
                if key in (Qt.Key_Return, Qt.Key_Enter) and not mods & Qt.ShiftModifier:
                    self._next_draft(False); return True
                if key == Qt.Key_Tab and not mods & (Qt.ControlModifier | Qt.MetaModifier):
                    self._next_draft(True); return True
                if key == Qt.Key_Escape:
                    if self.finish_input():
                        self.setFocus()
                    return True
                if mods & (Qt.ControlModifier | Qt.MetaModifier) and key == Qt.Key_Z:
                    self.redo() if mods & Qt.ShiftModifier else self.undo(); return True
        return super().eventFilter(watched, event)

    def event(self, event):
        # QWidget normally turns Tab into focus traversal before keyPressEvent.
        if (event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Tab, Qt.Key_Backtab)
                and event.modifiers() in (Qt.NoModifier, Qt.ShiftModifier)):
            self.keyPressEvent(event)
            return True
        return super().event(event)

    def keyReleaseEvent(self, event):
        if (not event.isAutoRepeat() and event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down)):
            self._commit_keyboard_move()
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event):
        self._commit_keyboard_move()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        key, mods = event.key(), event.modifiers()
        primary = bool(mods & (Qt.ControlModifier | Qt.MetaModifier))
        arrows = (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down)
        if not (key in arrows and mods == Qt.ShiftModifier):
            self._commit_keyboard_move()
        if primary and key == Qt.Key_Z:
            self.redo() if mods & Qt.ShiftModifier else self.undo()
        elif primary and key == Qt.Key_G:
            self.group_selection()
        elif primary and key == Qt.Key_0:
            self.fit_all()
        elif primary and key == Qt.Key_A:
            self.selection = set(self._items)
            self._keyboard_multi = True
            self._keyboard_link_source = None
            self._keyboard_current = self._current_item()
            self._update_keyboard_status()
            self.viewport().update()
        elif key == Qt.Key_Up and mods == Qt.AltModifier:
            self.go_parent()
        elif key == Qt.Key_Home and mods == Qt.AltModifier:
            self.go_home()
        elif key in arrows and mods == Qt.NoModifier:
            self._navigate_keyboard(key)
        elif key in arrows and mods == Qt.ShiftModifier:
            self._move_keyboard(key)
        elif key in arrows and mods in (Qt.ControlModifier, Qt.MetaModifier):
            dx, dy = {Qt.Key_Left: (100, 0), Qt.Key_Right: (-100, 0),
                      Qt.Key_Up: (0, 100), Qt.Key_Down: (0, -100)}[key]
            self.offset += QPointF(dx, dy)
            self.viewport().update()
        elif key in (Qt.Key_Tab, Qt.Key_Backtab) and mods in (Qt.NoModifier, Qt.ShiftModifier):
            self._cycle_keyboard(-1 if key == Qt.Key_Backtab or mods == Qt.ShiftModifier else 1)
        elif key == Qt.Key_Space and mods == Qt.NoModifier and not self._keyboard_link_source:
            self._mark_keyboard()
        elif key == Qt.Key_N and mods == Qt.NoModifier:
            self._new_keyboard_item()
        elif key == Qt.Key_C and mods == Qt.NoModifier:
            self._begin_keyboard_link()
        elif key in (Qt.Key_Plus, Qt.Key_Equal, Qt.Key_Minus) and mods in (Qt.NoModifier, Qt.ShiftModifier):
            self._zoom_keyboard(1 / 1.2 if key == Qt.Key_Minus else 1.2)
        elif key in (Qt.Key_Delete, Qt.Key_Backspace):
            self.delete_selection()
        elif key == Qt.Key_Escape:
            if self._keyboard_link_source:
                source, self._keyboard_link_source = self._keyboard_link_source, None
                self._select_keyboard(source)
            else:
                self.finish_input()
                self.selection.clear()
                self._keyboard_multi = False
                self._update_keyboard_status()
                self.viewport().update()
        elif key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_F2):
            if self._keyboard_link_source:
                self._finish_keyboard_link()
            else:
                node_id = self._current_item()
                if node_id is None:
                    self._new_keyboard_item()
                elif mods == Qt.ShiftModifier and key != Qt.Key_F2:
                    self.edit_body(node_id)
                elif self._node(node_id).get("type") == "group" and key != Qt.Key_F2:
                    self.open_group(node_id)
                else:
                    self._ensure_item_visible(node_id)
                    self._start_edit(node_id=node_id)
        elif event.text() and not primary and not mods & Qt.AltModifier:
            self.add_text(); self.editor.insertPlainText(event.text())
        else:
            super().keyPressEvent(event)
