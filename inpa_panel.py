"""
inpa_panel.py
INPA tab: edit the INPA loader menus (CFGDAT), with backup and restore.

Two sub-tabs:
  * Start screen - the function-key menu from INPA.INI ([CONFIG])
  * Model menu   - the per-model ECU list from <MODEL>.ENG
"""
from __future__ import annotations

import logging
import os
import platform
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import inpa_config as ic
from winkfp_widgets import COLOR_MUTED, COLOR_OK, COLOR_WARNING, WINKFP_STYLE

logger = logging.getLogger("bimmerdaten.inpa_panel")

CATEGORY_LABELS = {
    "ROOT_MOTOR": "Engine",
    "ROOT_GETRIEBE": "Transmission",
    "ROOT_FAHRWERK": "Chassis",
    "ROOT_KAROSSERIE": "Body",
    "ROOT_KOMMUNIKATION": "Communication systems",
    "ROOT_SONSTIGE": "Other",
}


def _category_label(name: str) -> str:
    return CATEGORY_LABELS.get(name, name.replace("ROOT_", "").title())


class InpaPanel(QWidget):
    """Top-level INPA tab."""

    def __init__(self, inpa_path: str = "", parent=None):
        super().__init__(parent)
        self._inpa_path = inpa_path or ""
        self._startup: ic.StartupConfig | None = None
        self._menu: ic.ModelMenu | None = None
        self._menus: dict[str, ic.ModelMenu] = {}   # model -> menu (keeps edits)
        self._startup_dirty = False
        self._status_dirty = False
        self._build_ui()
        self.reload()

    # --- UI -----------------------------------------------------------------

    def _build_ui(self):
        self.setStyleSheet(WINKFP_STYLE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.path_label = QLabel()
        self.path_label.setStyleSheet(f"color: {COLOR_MUTED};")
        layout.addWidget(self.path_label)

        note = QLabel(
            "⚠ Close INPA before saving. Every save makes a backup; "
            "“Restore default” brings back the state from before BimmerDaten’s first change."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {COLOR_WARNING};")
        layout.addWidget(note)

        self.sub_tabs = QTabWidget()
        layout.addWidget(self.sub_tabs, 1)
        self.sub_tabs.addTab(self._build_startup_tab(), "⌨ Start screen")
        self.sub_tabs.addTab(self._build_model_tab(), "🚗 Model menu")

        buttons = QHBoxLayout()
        self.status_label = QLabel("")
        buttons.addWidget(self.status_label, 1)
        self.reload_btn = QPushButton("↩ Discard changes")
        self.reload_btn.clicked.connect(self.reload)
        self.restore_btn = QPushButton("🛟 Restore default")
        self.restore_btn.clicked.connect(self._restore_default)
        self.save_btn = QPushButton("💾 Save")
        self.save_btn.clicked.connect(self._save)
        self.open_btn = QPushButton("📂 Open folder")
        self.open_btn.clicked.connect(self._open_folder)
        for b in (self.open_btn, self.restore_btn, self.reload_btn, self.save_btn):
            buttons.addWidget(b)
        layout.addLayout(buttons)

    def _build_startup_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 6, 0, 0)
        info = QLabel(
            "The function keys of the INPA start screen. Edit the button label and "
            "description (what you see on screen); use the arrows to move an entry to "
            "another key."
        )
        info.setWordWrap(True)
        lay.addWidget(info)

        self.startup_table = QTableWidget()
        self.startup_table.setColumnCount(5)
        self.startup_table.setHorizontalHeaderLabels(
            ["Key", "Model / file", "Button label", "Description", "SGBD group"]
        )
        self.startup_table.verticalHeader().setVisible(False)
        self.startup_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.startup_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.startup_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.startup_table.itemChanged.connect(self._on_startup_item_changed)
        lay.addWidget(self.startup_table, 1)

        row = QHBoxLayout()
        self.up_btn = QPushButton("↑ Move up")
        self.up_btn.clicked.connect(lambda: self._move_startup(-1))
        self.down_btn = QPushButton("↓ Move down")
        self.down_btn.clicked.connect(lambda: self._move_startup(1))
        row.addWidget(self.up_btn)
        row.addWidget(self.down_btn)
        row.addStretch(1)
        lay.addLayout(row)
        return page

    def _build_model_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 6, 0, 0)

        top = QHBoxLayout()
        top.addWidget(QLabel("Model:"))
        self.model_combo = QComboBox()
        self.model_combo.currentIndexChanged.connect(self._load_selected_model)
        top.addWidget(self.model_combo)
        top.addStretch(1)
        self.model_hint = QLabel("")
        self.model_hint.setStyleSheet(f"color: {COLOR_MUTED};")
        top.addWidget(self.model_hint)
        lay.addLayout(top)

        info = QLabel(
            "Tick to show an ECU in this model’s menu, untick to hide it. "
            "Double-click a label to rename it."
        )
        info.setWordWrap(True)
        lay.addWidget(info)

        self.model_tree = QTreeWidget()
        self.model_tree.setColumnCount(2)
        self.model_tree.setHeaderLabels(["Entry", "Script"])
        self.model_tree.setColumnWidth(0, 420)
        self.model_tree.itemChanged.connect(self._on_model_item_changed)
        lay.addWidget(self.model_tree, 1)
        return page

    # --- Load ---------------------------------------------------------------

    def set_inpa_path(self, path: str):
        self._inpa_path = path or ""
        self.reload()

    def reload(self):
        self.path_label.setText(
            f"INPA: {self._inpa_path}" if self._inpa_path else "INPA installation not found"
        )
        ok = bool(self._inpa_path) and (ic._cfgdat_dir(self._inpa_path)).is_dir()
        for b in (self.save_btn, self.reload_btn, self.restore_btn):
            b.setEnabled(ok)
        self.restore_btn.setEnabled(ok and ic.has_default_backup())
        if not ok:
            self.status_label.setText("No INPA\\CFGDAT folder found.")
            return
        self._menus.clear()
        self._startup_dirty = False
        self._load_startup()
        self._load_models()
        self._set_status("", False)

    def _load_startup(self):
        self._startup = ic.load_startup(self._inpa_path)
        table = self.startup_table
        table.blockSignals(True)
        table.setRowCount(len(self._startup.entries))
        for row, entry in enumerate(self._startup.entries):
            key_item = QTableWidgetItem(entry.key)
            key_item.setFlags(key_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            key_item.setData(Qt.ItemDataRole.UserRole, entry.num)
            table.setItem(row, 0, key_item)
            for col, text in enumerate(
                (entry.name, entry.button, entry.text, entry.archiv), start=1
            ):
                table.setItem(row, col, QTableWidgetItem(text))
        table.blockSignals(False)

    def _load_models(self):
        self.model_combo.blockSignals(True)
        current = self.model_combo.currentText()
        self.model_combo.clear()
        models = ic.list_models(self._inpa_path)
        self.model_combo.addItems(models)
        if current in models:
            self.model_combo.setCurrentText(current)
        self.model_combo.blockSignals(False)
        self._load_selected_model()

    def _load_selected_model(self):
        model = self.model_combo.currentText()
        tree = self.model_tree
        tree.blockSignals(True)
        tree.clear()
        if not model:
            tree.blockSignals(False)
            return
        menu = self._menus.get(model)
        if menu is None:
            menu = ic.load_model_menu(ic.model_menu_path(self._inpa_path, model))
            self._menus[model] = menu  # cache so edits survive switching models
        self._menu = menu
        self.model_hint.setText(self._menu.description)
        for category in self._menu.categories:
            parent = QTreeWidgetItem([_category_label(category), ""])
            parent.setFlags(Qt.ItemFlag.ItemIsEnabled)
            font = parent.font(0)
            font.setBold(True)
            parent.setFont(0, font)
            tree.addTopLevelItem(parent)
            parent.setExpanded(True)
            for entry in self._menu.by_category(category):
                child = QTreeWidgetItem([entry.label, entry.script])
                child.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsEditable
                    | Qt.ItemFlag.ItemIsSelectable
                )
                child.setCheckState(
                    0, Qt.CheckState.Checked if entry.enabled else Qt.CheckState.Unchecked
                )
                child.setData(0, Qt.ItemDataRole.UserRole, entry)
                parent.addChild(child)
        tree.blockSignals(False)

    # --- Edits --------------------------------------------------------------

    def _on_startup_item_changed(self, item: QTableWidgetItem):
        if not self._startup:
            return
        entry = self._startup.entries[item.row()]
        value = item.text().strip()
        col = item.column()
        if col == 1:
            entry.name = value
        elif col == 2:
            entry.button = value
        elif col == 3:
            entry.text = value
        elif col == 4:
            entry.archiv = value
        self._startup_dirty = True
        self._set_status("Unsaved changes", True)

    def _on_model_item_changed(self, item: QTreeWidgetItem, column: int):
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(entry, ic.ModelMenuEntry):
            return
        entry.enabled = item.checkState(0) == Qt.CheckState.Checked
        if column == 0:
            entry.label = item.text(0).strip()
        self._set_status("Unsaved changes", True)

    def _move_startup(self, direction: int):
        if not self._startup:
            return
        row = self.startup_table.currentRow()
        if row < 0:
            return
        target = row + direction
        entries = self._startup.entries
        if target < 0 or target >= len(entries):
            return
        # Swap the function-key numbers so the two entries change places.
        entries[row].num, entries[target].num = entries[target].num, entries[row].num
        entries[row], entries[target] = entries[target], entries[row]
        self._refresh_startup_keys()
        self.startup_table.selectRow(target)
        self._startup_dirty = True
        self._set_status("Unsaved changes", True)

    def _refresh_startup_keys(self):
        table = self.startup_table
        table.blockSignals(True)
        for row, entry in enumerate(self._startup.entries):
            key_item = table.item(row, 0)
            key_item.setText(entry.key)
            key_item.setData(Qt.ItemDataRole.UserRole, entry.num)
            table.item(row, 1).setText(entry.name)
            table.item(row, 2).setText(entry.button)
            table.item(row, 3).setText(entry.text)
            table.item(row, 4).setText(entry.archiv)
        table.blockSignals(False)

    # --- Save / restore -----------------------------------------------------

    def _save(self):
        if not self._inpa_path:
            return
        dirty_menus = [m for m in self._menus.values() if m.is_dirty()]
        if not self._startup_dirty and not dirty_menus:
            self._set_status("Nothing to save.", False)
            return
        if self._running_warning():
            return
        try:
            ic.ensure_default_backup(self._inpa_path)
            ic.make_timestamp_backup(self._inpa_path)
            if self._startup_dirty and self._startup:
                ic.write_startup(self._startup)
            for menu in dirty_menus:
                ic.write_model_menu(menu)
        except Exception as exc:
            logger.exception("Failed to save INPA config")
            QMessageBox.critical(self, "INPA", f"Could not save:\n{exc}")
            return
        saved = len(dirty_menus) + (1 if self._startup_dirty else 0)
        self.reload()
        self._set_status(f"Saved {saved} file(s). A backup was created.", False)

    def _running_warning(self) -> bool:
        """Return True if the user cancels because INPA is running."""
        running = False
        if platform.system() == "Windows":
            try:
                out = os.popen('tasklist /FI "IMAGENAME eq INPA.exe"').read().lower()
                running = "inpa.exe" in out
            except Exception:
                running = False
        if not running:
            return False
        reply = QMessageBox.question(
            self, "INPA is running",
            "INPA seems to be running. Saving now may have no effect until you restart it, "
            "and INPA could overwrite the files on exit.\n\nSave anyway?",
        )
        return reply != QMessageBox.StandardButton.Yes

    def _restore_default(self):
        if not ic.has_default_backup():
            QMessageBox.information(
                self, "Restore default",
                "There is no default backup yet. It is created automatically the first "
                "time you save a change.",
            )
            return
        reply = QMessageBox.question(
            self, "Restore default",
            "Replace the current INPA menu files with the saved default "
            "(the state before BimmerDaten’s first change)?\n\n"
            "The current state is backed up first.",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            ic.restore_default(self._inpa_path)
        except Exception as exc:
            logger.exception("Failed to restore INPA default")
            QMessageBox.critical(self, "INPA", f"Could not restore:\n{exc}")
            return
        self.reload()
        self._set_status("Default restored.", False)

    def _open_folder(self):
        if not self._inpa_path:
            return
        folder = ic._cfgdat_dir(self._inpa_path)
        try:
            if platform.system() == "Windows":
                os.startfile(str(folder))
            else:
                QMessageBox.information(self, "INPA", f"CFGDAT folder:\n{folder}")
        except Exception:
            logger.exception("Failed to open CFGDAT folder")

    def _set_status(self, text: str, dirty: bool):
        self._status_dirty = dirty
        color = COLOR_WARNING if dirty else COLOR_OK
        self.status_label.setText(f"<span style='color:{color};'>{text}</span>" if text else "")
