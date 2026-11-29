"""Keep in-document composition readable in the editor's own palette.

IBus Mozc supplies fixed black/pale-blue colors for the selected segment.
Candidate-panel theming does not change those preedit attributes.
"""
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QInputMethodEvent, QPalette, QTextCharFormat, QTextFormat
from PyQt5.QtWidgets import QLineEdit, QPlainTextEdit


def themed_preedit_event(event, palette):
    attributes = []
    changed = False
    for attribute in event.attributes():
        # Preserve Cursor/Selection/Language/Ruby unchanged. In particular,
        # reading an invalid Cursor.value can crash PyQt5's QVariant bridge.
        if attribute.type != QInputMethodEvent.TextFormat:
            attributes.append(attribute)
            continue
        value = attribute.value
        if isinstance(value, QTextCharFormat):
            fmt = QTextCharFormat(value)
        elif hasattr(value, "toCharFormat"):
            fmt = value.toCharFormat()
        else:
            attributes.append(attribute)
            continue
        highlighted = (fmt.hasProperty(QTextCharFormat.BackgroundBrush)
                       and fmt.background().style() != Qt.NoBrush
                       and fmt.background().color().alpha() != 0)
        foreground = palette.brush(QPalette.HighlightedText if highlighted else QPalette.Text)
        fmt.setForeground(foreground)
        if highlighted:
            fmt.setBackground(palette.brush(QPalette.Highlight))
        if fmt.hasProperty(QTextCharFormat.TextUnderlineColor):
            fmt.setUnderlineColor(foreground.color())
        # Qt expects QVariant<QTextFormat>. Passing QTextCharFormat directly
        # through PyQt preserves it as a Python object that native edits ignore.
        attributes.append(QInputMethodEvent.Attribute(
            attribute.type, attribute.start, attribute.length, QTextFormat(fmt)))
        changed = True
    if not changed:
        return event
    result = QInputMethodEvent(event.preeditString(), attributes)
    result.setCommitString(event.commitString(), event.replacementStart(), event.replacementLength())
    result.setAccepted(event.isAccepted())
    return result


class _ThemedInput:
    def inputMethodEvent(self, event):
        themed = themed_preedit_event(event, self.palette())
        super().inputMethodEvent(themed)
        event.setAccepted(themed.isAccepted())


class ThemedLineEdit(_ThemedInput, QLineEdit):
    pass


class ThemedPlainTextEdit(_ThemedInput, QPlainTextEdit):
    pass
