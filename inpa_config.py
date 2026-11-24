"""
inpa_config.py
Read and edit the INPA loader configuration in INPA\\CFGDAT:

  * INPA.INI  [CONFIG]  - the start screen (function keys -> models)
  * <MODEL>.ENG / .GER  - the per-model menu (ECU entries in ROOT_* groups)

All files are plain text in Windows-1252. Every write is preceded by a backup
so the installation can always be restored:
  %LOCALAPPDATA%\\BimmerDaten\\INPA_backups\\default\\   - pristine, made once
  %LOCALAPPDATA%\\BimmerDaten\\INPA_backups\\<timestamp>\\ - before each save
"""
from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("bimmerdaten.inpa_config")

ENCODING = "cp1252"


def _read_lines(path: Path) -> tuple[list[str], str]:
    """Read a cp1252 file, returning (lines, newline) without altering bytes.

    Uses the file's own newline and preserves a trailing empty line, so an
    unchanged round-trip is byte-for-byte identical.
    """
    data = path.read_bytes().decode(ENCODING, errors="replace")
    newline = "\r\n" if "\r\n" in data else "\n"
    return data.split(newline), newline


def _write_lines(path: Path, lines: list[str], newline: str) -> None:
    path.write_bytes(newline.join(lines).encode(ENCODING))

# INPA numbers keys 1..20. 1..10 are the left column (F1..F10), 11..20 are the
# right column (Shift+F1..Shift+F10). These four are INPA built-ins, not models.
RESERVED_KEYS = {1: "Information", 10: "End", 11: "Change Editor", 20: "Exit"}
EDITABLE_KEYS = [n for n in range(2, 20) if n not in RESERVED_KEYS]  # 2..9, 12..19


def key_label(num: int) -> str:
    """1->'F1', 12->'Shift+F2' - how INPA shows the key on screen."""
    if num <= 10:
        return f"F{num}"
    return f"Shift+F{num - 10}"


# ---------------------------------------------------------------------------
# Start screen: INPA.INI [CONFIG]
# ---------------------------------------------------------------------------


@dataclass
class StartupEntry:
    num: int                       # 2..19
    name: str = ""                 # e.g. "E46" (also the menu-file base name)
    button: str = ""               # _KNOPF: short label; empty -> name is used
    text: str = ""                 # _TEXT / _Text: longer description
    archiv: str = ""               # _ARCHIV: SGBD group
    extra: dict[str, str] = field(default_factory=dict)  # unrecognised subfields
    text_field: str = "TEXT"       # keep the spelling INPA used (_TEXT vs _Text)
    raw_lines: list[str] = field(default_factory=list)  # original source lines
    _orig: tuple = ()

    def _snapshot(self) -> tuple:
        return (self.name, self.button, self.text, self.text_field,
                self.archiv, tuple(self.extra.items()))

    def _changed(self) -> bool:
        return self._orig != self._snapshot()

    @property
    def key(self) -> str:
        return key_label(self.num)

    @property
    def display(self) -> str:
        return self.button or self.name


@dataclass
class StartupConfig:
    ini_path: Path
    entries: list[StartupEntry] = field(default_factory=list)
    _pre_lines: list[str] = field(default_factory=list)   # [CONFIG]..before 1st F
    _head_lines: list[str] = field(default_factory=list)  # everything before [CONFIG]
    _tail_lines: list[str] = field(default_factory=list)  # after the last F-entry
    _post_lines: list[str] = field(default_factory=list)  # blanks after last entry
    _newline: str = "\n"

    def entry(self, num: int) -> StartupEntry | None:
        return next((e for e in self.entries if e.num == num), None)


_SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\]]+)\]\s*$")
_KV_RE = re.compile(r"^(?P<key>[A-Za-z0-9_]+)\s*=\s*(?P<val>.*?)\s*$")
_FKEY_RE = re.compile(r"^F(?P<num>\d+)(?:_(?P<sub>[A-Za-z]+))?$")


def load_startup(inpa_path: str | Path) -> StartupConfig:
    """Parse INPA.INI and return the start-screen configuration."""
    ini = _cfgdat_dir(inpa_path) / "INPA.INI"
    cfg = StartupConfig(ini_path=ini)
    if not ini.is_file():
        return cfg

    lines, cfg._newline = _read_lines(ini)
    section = ""
    in_config = False
    entries: dict[int, StartupEntry] = {}
    order: list[int] = []
    seen_first_f = False
    pending_blanks: list[str] = []  # blank/other lines after the last F so far

    for line in lines:
        sect = _SECTION_RE.match(line)
        if sect:
            section = sect.group("name").strip().upper()
            was_config = in_config
            in_config = section == "CONFIG"
            if was_config and seen_first_f:
                cfg._post_lines = pending_blanks  # trailing blanks inside [CONFIG]
                pending_blanks = []
            if not in_config and seen_first_f:
                cfg._tail_lines.append(line)
            elif not in_config:
                cfg._head_lines.append(line)
            else:
                cfg._pre_lines.append(line)
            continue

        if not in_config:
            (cfg._tail_lines if seen_first_f else cfg._head_lines).append(line)
            continue

        kv = _KV_RE.match(line)
        fkey = _FKEY_RE.match(kv.group("key")) if kv else None
        if not fkey:
            # TITEL stays as header; blanks after entries are separators (re-added).
            if not seen_first_f:
                cfg._pre_lines.append(line)
            else:
                pending_blanks.append(line)
            continue

        seen_first_f = True
        pending_blanks = []  # a new entry starts; preceding blanks were separators
        num = int(fkey.group("num"))
        sub = (fkey.group("sub") or "").upper()
        raw_sub = fkey.group("sub") or ""
        value = kv.group("val")
        entry = entries.get(num)
        if entry is None:
            entry = StartupEntry(num=num)
            entries[num] = entry
            order.append(num)
        entry.raw_lines.append(line)
        if not sub:
            entry.name = value
        elif sub == "KNOPF":
            entry.button = value
        elif sub == "TEXT":
            entry.text = value
            entry.text_field = raw_sub  # preserve TEXT vs Text
        elif sub == "ARCHIV":
            entry.archiv = value
        else:
            entry.extra[raw_sub] = value

    if in_config and seen_first_f and not cfg._post_lines:
        cfg._post_lines = pending_blanks  # [CONFIG] is the last section in the file
    cfg.entries = [entries[n] for n in order]
    for entry in cfg.entries:
        entry._orig = entry._snapshot()
    return cfg


def format_startup(cfg: StartupConfig) -> str:
    """Render the full INPA.INI text from a (possibly edited) config."""
    out: list[str] = []
    out.extend(cfg._head_lines)
    out.extend(cfg._pre_lines)
    if cfg._pre_lines and cfg._pre_lines[-1].strip():
        out.append("")
    for index, entry in enumerate(cfg.entries):
        if entry.raw_lines and not entry._changed():
            out.extend(entry.raw_lines)   # keep the original lines verbatim
        else:
            out.extend(_format_entry(entry))
        if index != len(cfg.entries) - 1:
            out.append("")  # one blank line between entries
    out.extend(cfg._post_lines)
    out.extend(cfg._tail_lines)
    return cfg._newline.join(out)


def _format_entry(entry: StartupEntry) -> list[str]:
    # The original aligns '=' per entry: 1-digit F-numbers to col 22, 2-digit to 23.
    pad = 21 + len(str(entry.num))

    def kv(key: str, value: str) -> str:
        return f"{key:<{pad}}= {value}"

    lines = [kv(f"F{entry.num}", entry.name)]
    if entry.button:
        lines.append(kv(f"F{entry.num}_KNOPF", entry.button))
    if entry.text:
        lines.append(kv(f"F{entry.num}_{entry.text_field}", entry.text))
    for key, value in entry.extra.items():
        lines.append(kv(f"F{entry.num}_{key}", value))
    if entry.archiv:
        lines.append(kv(f"F{entry.num}_ARCHIV", entry.archiv))
    return lines


# ---------------------------------------------------------------------------
# Per-model menu: <MODEL>.ENG / .GER
# ---------------------------------------------------------------------------


@dataclass
class ModelMenuEntry:
    category: str          # ROOT_MOTOR, ROOT_KAROSSERIE, ...
    script: str            # INPA script name, e.g. "kombi"
    label: str = ""        # description shown in INPA
    enabled: bool = True    # False == line commented out with a leading ';'
    is_spacer: bool = False  # "ENTRY=,," -> blank line in the menu
    trailing: str = ""      # anything after the 2nd comma (kept verbatim)
    line_index: int = -1   # position in the raw file (for stable writing)
    raw: str = ""           # the original line, verbatim
    _orig: tuple = ()       # (enabled, script, label, trailing) as parsed

    def _changed(self) -> bool:
        return self._orig != (self.enabled, self.script, self.label, self.trailing)


@dataclass
class ModelMenu:
    path: Path
    description: str = ""
    categories: list[str] = field(default_factory=list)
    entries: list[ModelMenuEntry] = field(default_factory=list)
    _raw_lines: list[str] = field(default_factory=list)
    _newline: str = "\n"

    def by_category(self, category: str) -> list[ModelMenuEntry]:
        return [e for e in self.entries if e.category == category and not e.is_spacer]

    def is_dirty(self) -> bool:
        return any(e._changed() for e in self.entries)


_ENTRY_RE = re.compile(r"^(?P<off>;?)\s*ENTRY\s*=\s*(?P<body>.*)$", re.IGNORECASE)


def model_menu_path(inpa_path: str | Path, model: str, variant: str = "ENG") -> Path:
    return _cfgdat_dir(inpa_path) / f"{model}.{variant}"


def list_models(inpa_path: str | Path, variant: str = "ENG") -> list[str]:
    """Model menu files present (E46, E60, ...), excluding shared menus."""
    cfgdat = _cfgdat_dir(inpa_path)
    skip = {"BMW_ALT", "GETRIEBE", "SONDER"}
    models = []
    for path in sorted(cfgdat.glob(f"*.{variant}")):
        name = path.stem.upper()
        if name not in skip:
            models.append(path.stem)
    return models


def load_model_menu(path: str | Path) -> ModelMenu:
    path = Path(path)
    menu = ModelMenu(path=path)
    if not path.is_file():
        return menu
    lines, menu._newline = _read_lines(path)
    menu._raw_lines = lines
    category = ""
    for index, line in enumerate(lines):
        sect = _SECTION_RE.match(line)
        if sect:
            category = sect.group("name").strip().upper()
            if category == "ROOT":
                continue
            if category.startswith("ROOT_") and category not in menu.categories:
                menu.categories.append(category)
            continue
        if category == "ROOT":
            kv = _KV_RE.match(line)
            if kv and kv.group("key").upper() == "DESCRIPTION":
                menu.description = kv.group("val")
            continue
        m = _ENTRY_RE.match(line)
        if not m or not category.startswith("ROOT_"):
            continue
        body = m.group("body")
        parts = body.split(",", 2)
        script = parts[0].strip()
        label = parts[1].strip() if len(parts) > 1 else ""
        trailing = parts[2] if len(parts) > 2 else ""
        enabled = m.group("off") != ";"
        menu.entries.append(ModelMenuEntry(
            category=category,
            script=script,
            label=label,
            enabled=enabled,
            is_spacer=(script == "" and label == ""),
            trailing=trailing,
            line_index=index,
            raw=line,
            _orig=(enabled, script, label, trailing),
        ))
    return menu


def format_model_menu(menu: ModelMenu) -> str:
    """Rebuild the file text, applying enabled/label changes to ENTRY lines."""
    lines = list(menu._raw_lines)
    for entry in menu.entries:
        if entry.line_index < 0 or entry.line_index >= len(lines):
            continue
        if not entry._changed():
            continue  # keep the original line byte-for-byte
        only_toggle = (entry.enabled, entry.script, entry.label, entry.trailing)[1:] == entry._orig[1:]
        if only_toggle and entry.raw:
            body = entry.raw[1:] if entry.raw.startswith(";") else entry.raw
            lines[entry.line_index] = body if entry.enabled else ";" + body
        else:
            lines[entry.line_index] = _format_model_entry(entry)
    return menu._newline.join(lines)


def _format_model_entry(entry: ModelMenuEntry) -> str:
    prefix = "" if entry.enabled else ";"
    if entry.is_spacer:
        return f"{prefix}ENTRY=,,"
    body = f"{entry.script},{entry.label},"
    if entry.trailing:
        body = f"{entry.script},{entry.label},{entry.trailing}"
    # Keep the original spacing style "ENTRY=   script,..." when it was enabled.
    return f"{prefix}ENTRY={body}"


# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------


def backups_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "BimmerDaten" / "INPA_backups"


def default_backup_dir() -> Path:
    return backups_root() / "default"


def has_default_backup() -> bool:
    d = default_backup_dir()
    return d.is_dir() and (d / "INPA.INI").is_file()


def ensure_default_backup(inpa_path: str | Path) -> Path | None:
    """Snapshot the pristine CFGDAT once, the first time we touch it."""
    cfgdat = _cfgdat_dir(inpa_path)
    if not cfgdat.is_dir():
        return None
    dest = default_backup_dir()
    if has_default_backup():
        return dest
    _copy_cfgdat(cfgdat, dest)
    logger.info("Saved default INPA CFGDAT backup to %s", dest)
    return dest


def make_timestamp_backup(inpa_path: str | Path) -> Path | None:
    cfgdat = _cfgdat_dir(inpa_path)
    if not cfgdat.is_dir():
        return None
    dest = backups_root() / datetime.now().strftime("CFGDAT_%Y%m%d_%H%M%S")
    _copy_cfgdat(cfgdat, dest)
    return dest


def restore_default(inpa_path: str | Path) -> bool:
    """Copy the pristine default backup back over CFGDAT."""
    src = default_backup_dir()
    if not has_default_backup():
        return False
    cfgdat = _cfgdat_dir(inpa_path)
    make_timestamp_backup(inpa_path)  # keep current state before restoring
    for item in src.iterdir():
        if item.is_file():
            shutil.copy2(item, cfgdat / item.name)
    logger.info("Restored INPA CFGDAT from default backup")
    return True


def _copy_cfgdat(cfgdat: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for item in cfgdat.iterdir():
        if item.is_file():
            shutil.copy2(item, dest / item.name)


# ---------------------------------------------------------------------------
# Saving (always backs up first)
# ---------------------------------------------------------------------------


def write_startup(cfg: StartupConfig) -> None:
    """Write INPA.INI without taking a backup (caller handles backups)."""
    cfg.ini_path.write_bytes(format_startup(cfg).encode(ENCODING))


def write_model_menu(menu: ModelMenu) -> None:
    """Write a model menu file without taking a backup (caller handles backups)."""
    menu.path.write_bytes(format_model_menu(menu).encode(ENCODING))


def save_startup(cfg: StartupConfig, inpa_path: str | Path) -> None:
    ensure_default_backup(inpa_path)
    make_timestamp_backup(inpa_path)
    write_startup(cfg)


def save_model_menu(menu: ModelMenu, inpa_path: str | Path) -> None:
    ensure_default_backup(inpa_path)
    make_timestamp_backup(inpa_path)
    write_model_menu(menu)


# ---------------------------------------------------------------------------


def _cfgdat_dir(inpa_path: str | Path) -> Path:
    p = Path(inpa_path)
    if p.name.upper() == "CFGDAT":
        return p
    return p / "CFGDAT"
