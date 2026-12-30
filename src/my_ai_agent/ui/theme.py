"""Cohesive dark-slate & sapphire UI design system for Desk Pilot (RTL-first, low eye strain)."""

APP_STYLE = """
QMainWindow, QDialog, QWidget {
    background-color: #0f1117;
    color: #e6eaf2;
}
QLabel, QCheckBox, QRadioButton {
    background: transparent;
}
QToolTip {
    background-color: #1c2232;
    color: #f1f5f9;
    border: 1px solid #334155;
    border-radius: 8px;
    padding: 6px 10px;
}

/* Sidebar */
QFrame#sidebar, QFrame#sidebar QWidget {
    background-color: #141821;
}
QFrame#sidebar {
    border-left: 1px solid #222836;
}
QLabel#appTitle {
    color: #f8fafc;
    font-size: 18px;
    font-weight: 800;
    padding: 6px 6px 1px 6px;
    background: transparent;
}
QLabel#appSubtitle {
    color: #7c869b;
    font-size: 11px;
    padding: 0 6px 6px 6px;
    background: transparent;
}
QLabel#sidebarSection {
    color: #6c768a;
    font-size: 10px;
    font-weight: 700;
    padding: 8px 8px 2px 8px;
    background: transparent;
}
QLabel#footer {
    color: #7f899e;
    font-size: 10px;
    padding: 2px 4px;
    background: transparent;
}
QFrame#sidebar QLabel#status {
    background-color: #132620;
    color: #6ee7b7;
    border: 1px solid #1f473a;
    border-radius: 10px;
    padding: 6px 10px;
    font-size: 11px;
    font-weight: 600;
}

/* Navigation & Lists */
QListWidget {
    background-color: #11151e;
    border: 1px solid #222938;
    border-radius: 12px;
    padding: 4px;
    outline: none;
}
QFrame#sidebar QListWidget {
    background-color: transparent;
    border: 0;
    padding: 2px;
}
QListWidget::item {
    padding: 8px 10px;
    border-radius: 10px;
    color: #cbd5e1;
    margin: 1px 0;
}
QListWidget::item:hover {
    background-color: #1d2433;
    color: #f8fafc;
}
QListWidget::item:selected {
    background-color: #202d46;
    color: #ffffff;
    font-weight: 600;
}

/* Buttons */
QPushButton {
    background-color: #1a202d;
    border: 1px solid #2a3244;
    border-radius: 11px;
    padding: 7px 13px;
    min-height: 22px;
    color: #e2e8f0;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #242c3e;
    border-color: #3c4863;
    color: #ffffff;
}
QPushButton:pressed {
    background-color: #171c27;
}
QPushButton:focus {
    border-color: #3b82f6;
}
QPushButton:checked {
    background-color: #1e3256;
    border-color: #3b82f6;
    color: #eff6ff;
    font-weight: 600;
}
QPushButton:disabled {
    background-color: #151922;
    color: #596275;
    border-color: #1e2430;
}

QFrame#sidebar QPushButton#nav {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 10px;
    text-align: right;
    padding: 8px 12px;
    color: #b8c2d4;
}
QFrame#sidebar QPushButton#nav:hover {
    background-color: #1c2230;
    color: #f1f5f9;
}
QFrame#sidebar QPushButton#nav:checked {
    background-color: #1c2942;
    border-right: 3px solid #3b82f6;
    color: #ffffff;
    font-weight: 700;
}
QFrame#sidebar QPushButton#newChat {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #2563eb, stop:1 #1d4ed8);
    border: 1px solid #3b82f6;
    border-radius: 12px;
    color: #ffffff;
    font-weight: 700;
    padding: 9px 12px;
}
QFrame#sidebar QPushButton#newChat:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #3b82f6, stop:1 #2563eb);
}

QPushButton#runButton {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #3b82f6, stop:1 #2563eb);
    border: 1px solid #60a5fa;
    border-radius: 18px;
    color: #ffffff;
    font-weight: 700;
    padding: 7px 18px;
    min-height: 22px;
}
QPushButton#runButton:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #4f8ff7, stop:1 #2563eb);
}
QPushButton#runButton:pressed {
    background-color: #1d4ed8;
}
QPushButton#runButton:disabled {
    background-color: #1e2330;
    border-color: #282f3f;
    color: #646e82;
}

QPushButton#stopButton, QFrame#sidebar QPushButton#stopButton {
    background-color: #26161d;
    color: #fda4af;
    border: 1px solid #592836;
    border-radius: 11px;
    font-weight: 600;
}
QPushButton#stopButton:hover, QFrame#sidebar QPushButton#stopButton:hover {
    background-color: #3a1c26;
    border-color: #e11d48;
    color: #ffe4e6;
}
QPushButton#stopButton:disabled {
    background-color: #171a22;
    color: #555d6e;
    border-color: #222734;
}

QPushButton#round {
    border-radius: 18px;
    min-width: 14px;
}
QPushButton#round::menu-indicator {
    image: none;
}

/* Inputs, Combos, SpinBoxes */
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
    background-color: #161b26;
    border: 1px solid #293246;
    border-radius: 10px;
    padding: 7px 11px;
    color: #eef2f8;
    selection-background-color: #2563eb;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus {
    border-color: #3b82f6;
    background-color: #19202e;
}
QLineEdit:disabled, QComboBox:disabled {
    background-color: #12151d;
    color: #5f687a;
    border-color: #1d222e;
}
QComboBox::drop-down {
    border: 0;
    width: 22px;
}
QComboBox QAbstractItemView {
    background-color: #181d28;
    color: #e6eaf2;
    border: 1px solid #2f384d;
    selection-background-color: #2563eb;
    padding: 4px;
}

/* Checkboxes */
QCheckBox {
    spacing: 8px;
    color: #d7deeb;
    padding: 3px 0;
}
QCheckBox::indicator {
    width: 17px;
    height: 17px;
    border-radius: 5px;
    border: 1px solid #394359;
    background-color: #151923;
}
QCheckBox::indicator:hover {
    border-color: #60a5fa;
}
QCheckBox::indicator:checked {
    background-color: #2563eb;
    border-color: #60a5fa;
}

/* GroupBoxes, Cards & Tables */
QGroupBox {
    background-color: #141822;
    border: 1px solid #242c3d;
    border-radius: 14px;
    margin-top: 16px;
    padding: 20px 14px 14px 14px;
    font-weight: 700;
    color: #f1f5f9;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top right;
    top: 2px;
    right: 14px;
    background-color: #182030;
    border: 1px solid #2b3750;
    border-radius: 7px;
    padding: 2px 10px;
    color: #93c5fd;
}
QLabel#subtitle {
    color: #94a0b8;
    font-size: 12px;
}
QLabel#sectionLabel {
    color: #cbd5e1;
    font-weight: 700;
}

QTableWidget {
    background-color: #12161f;
    alternate-background-color: #151a25;
    border: 1px solid #232a3a;
    border-radius: 12px;
    gridline-color: #1e2433;
    selection-background-color: #1f3154;
    selection-color: #ffffff;
}
QHeaderView::section {
    background-color: #181d29;
    color: #9aa7bf;
    border: 0;
    border-bottom: 1px solid #262e40;
    padding: 8px 10px;
    font-weight: 700;
}

/* Tabs */
QTabWidget#mainTabs::pane {
    border: 0;
    background-color: #0f1117;
}
QTabWidget::pane {
    border: 1px solid #242b3b;
    border-radius: 10px;
    background-color: #131720;
}
QTabBar::tab {
    background-color: #161b26;
    color: #94a0b8;
    border: 1px solid #232a3a;
    border-bottom: 0;
    border-top-left-radius: 9px;
    border-top-right-radius: 9px;
    padding: 6px 9px;
    margin-left: 2px;
    font-weight: 600;
}
QTabBar::tab:hover {
    background-color: #1e2433;
    color: #e2e8f0;
}
QTabBar::tab:selected {
    background-color: #1f3050;
    color: #ffffff;
    border-color: #3b82f6;
}

/* Chat Area, Hero Welcome & Composer */
QTextBrowser#chatView {
    background-color: #0f1117;
    border: 0;
    padding: 8px 10px;
    font-size: 11pt;
}
QFrame#welcomeHero {
    background-color: transparent;
    border: 0;
}
QLabel#greeting {
    color: #f8fafc;
    font-size: 25px;
    font-weight: 800;
    padding: 8px 12px 2px 12px;
}
QLabel#greetingSub {
    color: #8c98b0;
    font-size: 13px;
    padding: 0 16px 14px 16px;
}
QPushButton#starterCard {
    background-color: #151a24;
    border: 1px solid #242d40;
    border-radius: 14px;
    padding: 13px 16px;
    text-align: right;
    color: #dce3f0;
    font-size: 12px;
}
QPushButton#starterCard:hover {
    background-color: #1c2436;
    border-color: #3b82f6;
    color: #ffffff;
}

QFrame#progressCard, QFrame#progressCard QWidget {
    background-color: #151a25;
}
QFrame#progressCard {
    border: 1px solid #253047;
    border-radius: 12px;
}
QLabel#streamPreview {
    background-color: #151b26;
    border: 1px solid #263248;
    border-right: 3px solid #3b82f6;
    border-radius: 12px;
    padding: 11px 14px;
    color: #e2e8f0;
}

QFrame#composer {
    background-color: #161b26;
    border: 1px solid #2a3347;
    border-radius: 20px;
}
QFrame#composer QWidget {
    background-color: transparent;
}
QFrame#composer QPlainTextEdit {
    background-color: transparent;
    border: 0;
    padding: 6px 8px;
    font-size: 13px;
    color: #f1f5f9;
}
QFrame#composer QPushButton {
    background-color: #1e2433;
    border: 1px solid #2b3448;
    border-radius: 14px;
    padding: 6px 11px;
}
QFrame#composer QPushButton:hover {
    background-color: #273044;
    border-color: #3e4c69;
}
QFrame#composer QPushButton:checked {
    background-color: #1f3358;
    border-color: #3b82f6;
    color: #ffffff;
}
QFrame#composer QPushButton#devModeButton:checked {
    background-color: #4c1d95;
    border-color: #8b5cf6;
    color: #f5f3ff;
}
QFrame#composer QPushButton#runButton {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #3b82f6, stop:1 #2563eb);
    border: 1px solid #60a5fa;
    border-radius: 17px;
    color: #ffffff;
    font-weight: 700;
    padding: 6px 18px;
}
QFrame#composer QPushButton#runButton:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #5294ff, stop:1 #2563eb);
}
QFrame#composer QPushButton#runButton:disabled {
    background-color: #1f2430;
    border-color: #293040;
    color: #636d80;
}
QLabel#composerHint {
    color: #6c778c;
    font-size: 11px;
    padding: 0 4px;
}

/* Modern Slim Scrollbars (no classic dithered track) */
QScrollBar:vertical {
    border: none;
    background: #121620;
    width: 8px;
    margin: 2px;
    border-radius: 4px;
}
QScrollBar::handle:vertical {
    background: #2d364a;
    border-radius: 4px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: #43506e;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
    border: none;
    background: none;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: none;
}
QScrollBar:horizontal {
    border: none;
    background: #121620;
    height: 8px;
    margin: 2px;
    border-radius: 4px;
}
QScrollBar::handle:horizontal {
    background: #2d364a;
    border-radius: 4px;
    min-width: 28px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
    border: none;
    background: none;
}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: none;
}
"""
