from PyQt5.QtCore import BoundSignal, process_events

class QApplication:
    alerts = 0
    def __init__(self, argv):
        self.argv = argv
    def exec_(self):
        while True:
            process_events(0.05)
    @staticmethod
    def alert(w, ms=0):
        QApplication.alerts += 1
    @staticmethod
    def beep():
        pass

class QWidget:
    def __init__(self, *a): pass
    def setStyleSheet(self, s): self.style = s
    def setToolTip(self, s): self.tip = s
    def setVisible(self, v): self.visible = v
    def setObjectName(self, n): self.name = n

class QMainWindow(QWidget):
    def setWindowTitle(self, t): self.title = t
    def resize(self, w, h): pass
    def setCentralWidget(self, w): self.central = w
    def show(self): pass
    def closeEvent(self, e): pass

class _Layout:
    def __init__(self, *a): self.items = []
    def addWidget(self, w, stretch=0): self.items.append(w)
    def addLayout(self, l): self.items.append(l)
    def addStretch(self): pass

class QVBoxLayout(_Layout): pass
class QHBoxLayout(_Layout): pass

class QLabel(QWidget):
    def __init__(self, text=""): self.t = text
    def setText(self, t): self.t = t
    def text(self): return self.t

class QComboBox(QWidget):
    def __init__(self): self.items = []; self.data = []; self.cur = 0; self.activated = BoundSignal()
    def addItems(self, items): self.items.extend(items); self.data.extend([None] * len(items))
    def addItem(self, item, data=None): self.items.append(item); self.data.append(data)
    def clear(self): self.items = []; self.data = []; self.cur = 0
    def count(self): return len(self.items)
    def setItemData(self, i, d): self.data[i] = d
    def itemData(self, i): return self.data[i]
    def currentData(self): return self.data[self.cur] if self.items else None
    def setItemText(self, i, t): self.items[i] = t
    def itemText(self, i): return self.items[i]
    def setCurrentIndex(self, i): self.cur = i
    def currentIndex(self): return self.cur
    def setToolTip(self, t): pass
    def currentText(self): return self.items[self.cur]
    def setCurrentText(self, t): self.cur = self.items.index(t)

class QTextBrowser(QWidget):
    def __init__(self): self.lines = []; self.anchorClicked = BoundSignal(); self.open_links = True
    def setOpenExternalLinks(self, v): pass
    def setOpenLinks(self, v): self.open_links = v
    def append(self, html):
        import time as _t
        self.lines.append(html)
        self.__dict__.setdefault('tl', []).append((_t.time(), html))

class QProgressBar(QWidget):
    def __init__(self): self.visible = False; self.value = 0; self.fmt = ""
    def setVisible(self, v): self.visible = v
    def setFormat(self, f): self.fmt = f
    def setValue(self, v): self.value = v

class QLineEdit(QWidget):
    def __init__(self): self.t = ""; self.returnPressed = BoundSignal()
    def text(self): return self.t
    def setText(self, t): self.t = t
    def clear(self): self.t = ""

class QPushButton(QWidget):
    def __init__(self, text=""): self.clicked = BoundSignal(); self.visible = True; self.text = text
    def setText(self, t): self.text = t

class QCheckBox(QWidget):
    def __init__(self, text=""): self.checked = False; self.text = text; self.toggled = BoundSignal()
    def isChecked(self): return self.checked
    def setChecked(self, v):
        v = bool(v)
        if v != self.checked:
            self.checked = v
            self.toggled.emit(v)

class QMessageBox:
    Yes, No = 0x4000, 0x10000
    answers = []          # tests push answers here; default Yes
    asked = []
    @staticmethod
    def question(parent, title, text, buttons=None, default=None):
        QMessageBox.asked.append((title, text))
        return QMessageBox.answers.pop(0) if QMessageBox.answers else QMessageBox.Yes

class QFileDialog:
    next_path = ""
    @staticmethod
    def getOpenFileName(*a): return QFileDialog.next_path, ""

class QInputDialog:
    @staticmethod
    def getItem(parent, title, label, items, cur, editable): return items[cur], True
