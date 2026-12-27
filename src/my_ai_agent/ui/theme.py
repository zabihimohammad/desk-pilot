"""Application theme (applied after the panel styles so it wins)."""

APP_STYLE = """
QMainWindow, QWidget { background: #141518; color: #e8e9ec; }
QFrame#sidebar, QFrame#sidebar QWidget { background: #1a1b1f; }
QLabel#appTitle { font-size: 17px; font-weight: 700; padding: 6px 4px; }
QLabel#footer { color: #8b8e96; font-size: 10px; }
QLabel#status { color: #8fd6b4; padding: 4px; }
QListWidget { border: 0; background: transparent; }
QListWidget::item { padding: 8px; border-radius: 8px; }
QListWidget::item:hover, QListWidget::item:selected { background: #262930; color: #ffffff; }
QPushButton { background: transparent; border: 1px solid #33363e; border-radius: 9px; padding: 7px 11px; }
QPushButton:hover { background: #262930; }
QPushButton:focus { border-color: #6ea0ff; }
QPushButton:checked { background: #24344f; border-color: #4a6fae; }
QPushButton:disabled { color: #666a73; border-color: #272a30; }
QFrame#sidebar QPushButton#nav { border: 0; text-align: right; }
QFrame#sidebar QPushButton#nav:checked { background: #262930; }
QFrame#sidebar QPushButton#newChat { border-color: #3d414b; font-weight: 600; padding: 10px; }
QPushButton#round { border-radius: 16px; min-width: 14px; }
QPushButton#round::menu-indicator { image: none; }
QPushButton#runButton { background: #3d74e0; border: 0; border-radius: 16px; color: white; font-weight: 700; }
QPushButton#runButton:disabled { background: #2a2d34; color: #777b84; }
QPushButton#stopButton, QFrame#sidebar QPushButton#stopButton { color: #ffb4bd; border-color: #6b3a43; }
QLineEdit, QComboBox, QPlainTextEdit { background: #1d1f24; border: 1px solid #33363e; border-radius: 9px; padding: 8px 10px; selection-background-color: #3d74e0; }
QLineEdit:focus, QComboBox:focus { border-color: #6ea0ff; }
QFrame#composer { background: #1f2126; border: 1px solid #363a43; border-radius: 16px; }
QFrame#composer QPlainTextEdit { background: transparent; border: 0; font-size: 13px; }
QTextBrowser#chatView { border: 0; padding: 12px; font-size: 11pt; }
QLabel#streamPreview { background: #1d1f24; border-radius: 10px; padding: 10px; }
QTabWidget#mainTabs::pane { border: 0; }
QScrollBar:vertical { background: transparent; width: 9px; }
QScrollBar::handle:vertical { background: #3a3e47; border-radius: 4px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QLabel#greeting { font-size: 24px; font-weight: 600; padding: 18px; }
QComboBox#quick { background: transparent; border: 0; color: #a0a3ab; padding: 5px 8px; }
QComboBox#quick:hover, QComboBox#quick:focus { background: #2b2e35; color: #ffffff; }
QFrame#modelBar { background: transparent; border: 0; }
QFrame#composer { border-radius: 22px; }
QPushButton#stopButton:disabled { color: #666a73; border-color: transparent; }
QFrame#composer QWidget { background: transparent; }
QFrame#composer QPushButton#runButton { background: #3d74e0; }
QFrame#composer QPushButton#devModeButton:checked { background: #24344f; }
QPushButton, QFrame#modelBar QPushButton#monitorToggle { min-height: 22px; border-radius: 18px; padding: 6px 14px; border-color: transparent; background: #23252b; }
QPushButton:hover { background: #2f323a; }
QPushButton:checked { background: #24344f; }
QPushButton:focus { border-color: #6ea0ff; }
QFrame#composer QPushButton { background: transparent; }
QFrame#composer QPushButton:hover { background: #2f323a; }
QFrame#composer QPushButton#runButton { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #3b82f6, stop:1 #2563eb); color: white; border-radius: 14px; font-weight: 700; padding: 6px 12px; }
QFrame#composer QPushButton#runButton:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #4f8ef7, stop:1 #1d4ed8); }
QFrame#composer QPushButton#runButton:pressed { background: #1d4ed8; }
QFrame#composer QPushButton#runButton:disabled { background: #33363e; color: #777b84; }
QFrame#sidebar QPushButton#nav { background: transparent; border-radius: 16px; }
QFrame#sidebar QPushButton#nav:checked, QFrame#sidebar QPushButton#nav:hover { background: #2b2e35; }
QFrame#sidebar QPushButton#newChat { background: #2b2e35; border-radius: 19px; }
QFrame#sidebar QPushButton#stopButton { background: transparent; }
QLineEdit, QComboBox { min-height: 20px; border-radius: 18px; padding: 7px 14px; }
QListWidget::item { border-radius: 14px; }
QComboBox#quick { border-radius: 15px; }
"""
