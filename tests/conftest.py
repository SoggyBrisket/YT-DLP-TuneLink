import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

# One for all tests, since world-radio has a window and there can only be one application.
app = QApplication.instance() or QApplication([])
