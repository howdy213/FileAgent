#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FAExtension - 扩展名注册表编辑器。

作用范围仅限“文件扩展名”相关的注册表项：
- HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts\\<ext>\\UserChoice
- HKCU\\Software\\Classes\\<ext>（默认值 = ProgID）、\\OpenWithProgids
- HKCU\\Software\\Classes\\<ext>\\shell\\open\\command
- HKCU\\Software\\Classes\\<ProgID>（及其 \\shell\\open\\command、\\DefaultIcon）
- 以上各项在 HKCR 下的合并视图（只读显示，修改请写 HKCU\\Software\\Classes）

不包含任何 FileAgent 专用逻辑：不调用 FileAgent.exe，不处理安装标记与 OriginalCommand 备份。
每个值都可直接编辑、删除，也可新建值/子键；删除键会连同子项一并删除。
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import tkinter as tk
import tkinter.font as tkfont
import winreg
from tkinter import messagebox, simpledialog, ttk

USER_CHOICE_BASE = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts"
CLASSES = r"Software\Classes"

HKCU = winreg.HKEY_CURRENT_USER
HKCR = winreg.HKEY_CLASSES_ROOT

NO_VALUE = "（默认）"
NO_TYPE = "—"

TYPE_NAMES = {
    winreg.REG_SZ: "字符串",
    winreg.REG_EXPAND_SZ: "可扩展字符串",
    winreg.REG_MULTI_SZ: "多字符串",
    winreg.REG_DWORD: "DWORD",
    winreg.REG_QWORD: "QWORD",
    winreg.REG_BINARY: "二进制",
    winreg.REG_NONE: "无类型",
}

# 可编辑的类型：其余类型只读显示，允许删除
EDITABLE_TYPES = {
    "字符串": winreg.REG_SZ,
    "可扩展字符串": winreg.REG_EXPAND_SZ,
    "DWORD": winreg.REG_DWORD,
}


# ==================== DPI 与缩放（与 FAConfig.pyw 一致） ====================

def set_dpi_awareness() -> None:
    """在 Windows 上启用 DPI 感知，避免高 DPI 缩放下界面模糊。

    必须在创建任何窗口（包括 Tk 根窗口）之前调用。
    """
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # PROCESS_SYSTEM_DPI_AWARE
        return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except (AttributeError, OSError):
        pass


def apply_tk_dpi_scaling(app: tk.Tk) -> None:
    """启用 DPI 感知后，让 tkinter 按实际 DPI 缩放，避免控件变得过小。"""
    if sys.platform != "win32":
        return
    try:
        dpi = ctypes.windll.user32.GetDpiForWindow(app.winfo_id())
        if dpi:
            app.tk.call("tk", "scaling", dpi / 72.0)
    except Exception:
        pass


def notify_shell() -> None:
    """通知资源管理器刷新文件关联。"""
    try:
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, 0)
    except (AttributeError, OSError):
        pass


# ==================== 注册表基础操作 ====================

def _access(flag: int) -> int:
    # 32 位 Python 也统一访问 64 位注册表视图
    return flag | getattr(winreg, "KEY_WOW64_64KEY", 0)


def key_exists(root, path: str) -> bool:
    try:
        with winreg.OpenKey(root, path, 0, _access(winreg.KEY_READ)):
            return True
    except OSError:
        return False


def read_value(root, path: str, name: str = ""):
    try:
        with winreg.OpenKey(root, path, 0, _access(winreg.KEY_READ)) as key:
            value, kind = winreg.QueryValueEx(key, name)
    except OSError:
        return None, None
    return value, kind


def write_value(root, path: str, name: str, value, kind: int) -> None:
    with winreg.CreateKeyEx(root, path, 0, _access(winreg.KEY_WRITE)) as key:
        winreg.SetValueEx(key, name, 0, kind, value)


def delete_value(root, path: str, name: str) -> bool:
    try:
        with winreg.OpenKey(root, path, 0, _access(winreg.KEY_SET_VALUE)) as key:
            winreg.DeleteValue(key, name)
        return True
    except OSError:
        return False


def delete_tree(root, path: str) -> bool:
    """递归删除注册表项；项不存在时静默返回 False。"""
    try:
        with winreg.OpenKey(root, path, 0, _access(winreg.KEY_ALL_ACCESS)) as key:
            while True:
                try:
                    sub = winreg.EnumKey(key, 0)
                except OSError:
                    break
                delete_tree(root, path + "\\" + sub)
    except OSError:
        return False

    parent, _, name = path.rpartition("\\")
    if not name:
        return False
    try:
        with winreg.OpenKey(root, parent, 0, _access(winreg.KEY_ALL_ACCESS)) as key:
            winreg.DeleteKey(key, name)
        return True
    except OSError:
        return False


def enum_subkeys(root, path: str | None = None) -> list[str]:
    names: list[str] = []
    try:
        with winreg.OpenKey(root, "" if path is None else path, 0, _access(winreg.KEY_READ)) as key:
            index = 0
            while True:
                try:
                    names.append(winreg.EnumKey(key, index))
                except OSError:
                    break
                index += 1
    except OSError:
        pass
    return names


def enum_values(root, path: str) -> list[tuple[str, int, object]]:
    values: list[tuple[str, int, object]] = []
    try:
        with winreg.OpenKey(root, path, 0, _access(winreg.KEY_READ)) as key:
            index = 0
            while True:
                try:
                    name, data, kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                values.append((name, kind, data))
                index += 1
    except OSError:
        pass
    return values


# ==================== 扩展名相关注册表位置 ====================

def class_key(name: str) -> str:
    return CLASSES + "\\" + name


def user_choice_key(ext: str) -> str:
    return USER_CHOICE_BASE + "\\" + ext + r"\UserChoice"


def command_key(name: str) -> str:
    return class_key(name) + r"\shell\open\command"


def effective_progid(ext: str) -> str:
    """按 UserChoice → HKCU 类 → HKCR → OpenWithProgids 的顺序取生效 ProgID。"""
    progid = read_value(HKCU, user_choice_key(ext), "Progid")[0]
    if isinstance(progid, str) and progid:
        return progid
    progid = read_value(HKCU, class_key(ext))[0]
    if isinstance(progid, str) and progid:
        return progid
    progid = read_value(HKCR, ext)[0]
    if isinstance(progid, str) and progid:
        return progid
    for name, _kind, _data in enum_values(HKCU, class_key(ext) + r"\OpenWithProgids"):
        if name:
            return name
    return ""


def scope_keys(ext: str) -> list[tuple[object, str, str]]:
    """列出编辑某个扩展名时会用到的注册表键：(hive, 路径, 说明)。"""
    entries: list[tuple[object, str, str]] = [
        (HKCU, user_choice_key(ext), "UserChoice"),
        (HKCU, class_key(ext), "HKCU\\Classes\\<ext>"),
        (HKCU, class_key(ext) + r"\OpenWithProgids", "HKCU\\Classes\\<ext>\\OpenWithProgids"),
        (HKCU, command_key(ext), "HKCU\\Classes\\<ext>\\shell\\open\\command"),
        (HKCR, ext, "HKCR\\<ext>（只读）"),
        (HKCR, ext + r"\shell\open\command", "HKCR\\<ext>\\shell\\open\\command（只读）"),
    ]

    progid = effective_progid(ext)
    if progid:
        entries.extend([
            (HKCU, class_key(progid), "HKCU\\Classes\\<ProgID>"),
            (HKCU, command_key(progid), "HKCU\\Classes\\<ProgID>\\shell\\open\\command"),
            (HKCU, class_key(progid) + r"\DefaultIcon", "HKCU\\Classes\\<ProgID>\\DefaultIcon"),
            (HKCR, progid, "HKCR\\<ProgID>（只读）"),
            (HKCR, progid + r"\shell\open\command", "HKCR\\<ProgID>\\shell\\open\\command（只读）"),
        ])
    return entries


def scan_extensions() -> list[tuple[str, str]]:
    """扫描 HKCU 与 HKCR 中所有以点开头的扩展名项。"""
    found: dict[str, tuple[str, str]] = {}
    for root, label in ((HKCU, "HKCU"), (HKCR, "HKCR")):
        path = CLASSES if root is HKCU else None
        for name in enum_subkeys(root, path):
            if not name.startswith(".") or len(name) < 2:
                continue
            key = name.lower()
            previous = found.get(key)
            if previous is None:
                found[key] = (name, label)
            elif label not in previous[1]:
                found[key] = (previous[0], previous[1] + "/" + label)
    return sorted(found.values(), key=lambda item: item[0].lower())


def format_value(kind: int, data: object) -> str:
    if kind in (winreg.REG_DWORD, winreg.REG_QWORD) and isinstance(data, int):
        return f"{data} (0x{data:X})"
    if kind == winreg.REG_MULTI_SZ and isinstance(data, list):
        return " | ".join(str(item) for item in data)
    if kind == winreg.REG_BINARY and isinstance(data, bytes):
        text = " ".join(f"{byte:02X}" for byte in data[:24])
        return text + (" ..." if len(data) > 24 else "")
    return str(data)


def parse_data(text: str, kind: int):
    if kind == winreg.REG_DWORD:
        raw = text.strip()
        value = int(raw, 16) if raw.lower().startswith("0x") else int(raw, 10)
        return value & 0xFFFFFFFF
    return text


class ValueRow:
    """值表格中的一行：既可能是真实的值，也可能是“该键当前没有值”的占位行。"""

    __slots__ = ("root", "path", "note", "name", "kind", "data", "missing", "readonly")

    def __init__(self, root, path: str, note: str, name: str = "", kind: int | None = None,
                 data: object = "", missing: bool = False, readonly: bool = False):
        self.root = root
        self.path = path
        self.note = note
        self.name = name
        self.kind = kind
        self.data = data
        self.missing = missing
        self.readonly = readonly


def build_value_rows(ext: str) -> list[ValueRow]:
    rows: list[ValueRow] = []
    for root, path, note in scope_keys(ext):
        readonly = root is HKCR
        values = enum_values(root, path)
        if not values:
            rows.append(ValueRow(root, path, note, missing=True, readonly=readonly))
            continue
        for name, kind, data in values:
            rows.append(ValueRow(root, path, note, name, kind, data, readonly=readonly))
    return rows


def hive_prefix(root) -> str:
    return "HKEY_CLASSES_ROOT" if root is HKCR else "HKEY_CURRENT_USER"


# ==================== 主界面 ====================

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        # 启用 DPI 感知后按实际 DPI 调整 tk 缩放（与 FAConfig.pyw 相同）
        apply_tk_dpi_scaling(self)

        self.title("FAExtension - 扩展名注册表编辑器")
        win_w, win_h = self._calculate_window_size()
        self.geometry(f"{win_w}x{win_h}")
        self.minsize(win_w * 9 // 10, win_h * 8 // 10)

        self.all_extensions: list[tuple[str, str]] = []
        self.manual_extensions: list[str] = []
        self.value_rows: list[ValueRow] = []
        self.current_row: ValueRow | None = None

        self._build_ui()
        self.refresh_extensions()

    # ---- 尺寸 ----
    def _calculate_window_size(self) -> tuple[int, int]:
        try:
            font = tkfont.nametofont("TkDefaultFont")
            line_height = font.metrics("linespace") or 16
            char_width = font.measure("0") or 8
        except (tk.TclError, AttributeError):
            return 1120, 760
        width = max(1020, char_width * 128)
        height = max(700, line_height * 44)
        return width, height

    # ---- 界面 ----
    def _build_ui(self) -> None:
        try:
            style = ttk.Style(self)
            if "vista" in style.theme_names():
                style.theme_use("vista")
            try:
                default_font = tkfont.nametofont("TkDefaultFont")
                style.configure("Treeview", rowheight=default_font.metrics("linespace") + 6)
            except (tk.TclError, AttributeError):
                pass
        except tk.TclError:
            pass

        main = ttk.Frame(self, padding=10)
        main.pack(fill=tk.BOTH, expand=True)

        hint = ttk.Label(main, text=(
            "仅编辑文件扩展名相关的注册表项：UserChoice、HKCU\\Software\\Classes\\<扩展名>、"
            "shell\\open\\command、ProgID 的类项与 DefaultIcon。HKCR 行为合并视图，只读显示。"
        ), foreground="#555555")
        hint.pack(anchor=tk.W, pady=(0, 6))

        paned = ttk.PanedWindow(main, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True)

        # ---- 左：扩展名列表 ----
        left = ttk.LabelFrame(paned, text="扩展名", padding=(8, 6))
        paned.add(left, weight=1)

        left_bar = ttk.Frame(left)
        left_bar.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(left_bar, text="刷新", command=self.refresh_extensions).pack(side=tk.LEFT)
        ttk.Button(left_bar, text="添加", command=self._on_add_extension).pack(side=tk.LEFT, padx=6)

        filter_row = ttk.Frame(left)
        filter_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(filter_row, text="筛选").pack(side=tk.LEFT)
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *_args: self._apply_filter())
        ttk.Entry(filter_row, textvariable=self.filter_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        ext_frame = ttk.Frame(left)
        ext_frame.pack(fill=tk.BOTH, expand=True)
        self.ext_tree = ttk.Treeview(ext_frame, columns=("ext", "source"), show="headings",
                                     selectmode="browse")
        self.ext_tree.heading("ext", text="扩展名")
        self.ext_tree.heading("source", text="存在位置")
        self.ext_tree.column("ext", width=170, stretch=True)
        self.ext_tree.column("source", width=110, stretch=False)
        ext_vsb = ttk.Scrollbar(ext_frame, orient=tk.VERTICAL, command=self.ext_tree.yview)
        self.ext_tree.configure(yscrollcommand=ext_vsb.set)
        self.ext_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ext_vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.ext_tree.bind("<<TreeviewSelect>>", lambda _event: self._load_values())

        # ---- 右：注册表值 ----
        right = ttk.LabelFrame(paned, text="相关注册表值", padding=(8, 6))
        paned.add(right, weight=3)

        value_bar = ttk.Frame(right)
        value_bar.pack(fill=tk.X, pady=(0, 6))
        self.value_title_var = tk.StringVar(value="请选择扩展名")
        ttk.Label(value_bar, textvariable=self.value_title_var, foreground="#333333").pack(side=tk.LEFT)
        ttk.Button(value_bar, text="刷新值", command=self._load_values).pack(side=tk.RIGHT)

        value_frame = ttk.Frame(right)
        value_frame.pack(fill=tk.BOTH, expand=True)
        self.value_tree = ttk.Treeview(value_frame,
                                       columns=("note", "name", "type", "data"),
                                       show="headings", selectmode="browse")
        self.value_tree.heading("note", text="位置")
        self.value_tree.heading("name", text="值名称")
        self.value_tree.heading("type", text="类型")
        self.value_tree.heading("data", text="数据")
        self.value_tree.column("note", width=250, stretch=False)
        self.value_tree.column("name", width=130, stretch=False)
        self.value_tree.column("type", width=100, stretch=False)
        self.value_tree.column("data", width=380, stretch=True)
        value_vsb = ttk.Scrollbar(value_frame, orient=tk.VERTICAL, command=self.value_tree.yview)
        self.value_tree.configure(yscrollcommand=value_vsb.set)
        self.value_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        value_vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.value_tree.bind("<<TreeviewSelect>>", lambda _event: self._load_selected_row())

        # ---- 编辑区 ----
        edit = ttk.LabelFrame(right, text="编辑", padding=(8, 6))
        edit.pack(fill=tk.X, pady=(8, 0))

        self.key_var = tk.StringVar()
        self.name_var = tk.StringVar()
        self.type_var = tk.StringVar(value="字符串")
        self.data_var = tk.StringVar()

        ttk.Label(edit, text="键").grid(row=0, column=0, sticky=tk.W, pady=3)
        ttk.Entry(edit, textvariable=self.key_var, state="readonly").grid(
            row=0, column=1, columnspan=3, sticky=tk.EW, padx=6, pady=3)

        ttk.Label(edit, text="值名称").grid(row=1, column=0, sticky=tk.W, pady=3)
        ttk.Entry(edit, textvariable=self.name_var).grid(row=1, column=1, sticky=tk.EW, padx=6, pady=3)
        ttk.Label(edit, text="（留空表示默认值）", foreground="#777777").grid(
            row=1, column=2, sticky=tk.W)

        ttk.Label(edit, text="类型").grid(row=2, column=0, sticky=tk.W, pady=3)
        self.type_combo = ttk.Combobox(edit, textvariable=self.type_var, state="readonly",
                                       values=list(EDITABLE_TYPES.keys()), width=16)
        self.type_combo.grid(row=2, column=1, sticky=tk.W, padx=6, pady=3)

        ttk.Label(edit, text="数据").grid(row=3, column=0, sticky=tk.W, pady=3)
        ttk.Entry(edit, textvariable=self.data_var).grid(
            row=3, column=1, columnspan=3, sticky=tk.EW, padx=6, pady=3)

        buttons = ttk.Frame(edit)
        buttons.grid(row=4, column=0, columnspan=4, sticky=tk.W, pady=(6, 0))
        ttk.Button(buttons, text="写入值", command=self._on_write_value).pack(side=tk.LEFT)
        ttk.Button(buttons, text="删除值", command=self._on_delete_value).pack(side=tk.LEFT, padx=6)
        ttk.Button(buttons, text="新建子键", command=self._on_new_subkey).pack(side=tk.LEFT)
        ttk.Button(buttons, text="删除键（含子项）", command=self._on_delete_key).pack(side=tk.LEFT, padx=6)
        ttk.Button(buttons, text="复制键路径", command=self._copy_key_path).pack(side=tk.LEFT)
        ttk.Button(buttons, text="打开 regedit", command=self._open_regedit).pack(side=tk.LEFT, padx=6)
        edit.columnconfigure(1, weight=1)

        # ---- 状态栏 ----
        status_frame = ttk.Frame(self, padding=(10, 4))
        status_frame.pack(fill=tk.X, side=tk.BOTTOM)
        self.status_var = tk.StringVar(value="")
        ttk.Label(status_frame, textvariable=self.status_var).pack(side=tk.LEFT)

    # ---- 工具 ----
    def log(self, message: str) -> None:
        self.status_var.set(message)

    def refresh_extensions(self) -> None:
        scanned = scan_extensions()
        existing = {name.lower() for name, _source in scanned}
        for ext in self.manual_extensions:
            if ext.lower() not in existing:
                scanned.append((ext, "手动"))
                existing.add(ext.lower())
        self.all_extensions = sorted(scanned, key=lambda item: item[0].lower())
        self._apply_filter()
        self.log(f"共 {len(self.all_extensions)} 个扩展名（HKCU / HKCR 中以点开头的类项）")

    def _apply_filter(self) -> None:
        keyword = self.filter_var.get().strip().lower()
        selected = self._selected_ext()
        self.ext_tree.delete(*self.ext_tree.get_children())
        for ext, source in self.all_extensions:
            if keyword and keyword not in ext.lower():
                continue
            self.ext_tree.insert("", tk.END, iid=ext, values=(ext, source))
        target = selected if selected and self.ext_tree.exists(selected) else None
        if target is None and self.ext_tree.get_children():
            target = keyword_match(self.ext_tree.get_children(), keyword)
        if target:
            self.ext_tree.selection_set(target)
            self.ext_tree.see(target)
        self._load_values()

    def _selected_ext(self) -> str | None:
        selection = self.ext_tree.selection()
        return selection[0] if selection else None

    # ---- 值列表 ----
    def _load_values(self) -> None:
        ext = self._selected_ext()
        self.value_tree.delete(*self.value_tree.get_children())
        self.value_rows = []
        self.current_row = None
        self._clear_editor()

        if ext is None:
            self.value_title_var.set("请选择扩展名")
            return

        self.value_title_var.set(f"{ext} 的相关注册表值（{len(scope_keys(ext))} 个位置）")
        try:
            rows = build_value_rows(ext)
        except OSError as error:
            messagebox.showerror("读取失败", str(error))
            return

        self.value_rows = rows
        for index, row in enumerate(rows):
            if row.missing:
                values = (row.note + ("（键不存在）" if not key_exists(row.root, row.path) else "（无值）"),
                          NO_TYPE, NO_TYPE, "")
            else:
                type_name = TYPE_NAMES.get(row.kind, f"类型 {row.kind}")
                values = (row.note + ("（只读）" if row.readonly else ""),
                          row.name if row.name else NO_VALUE,
                          type_name,
                          format_value(row.kind, row.data))
            self.value_tree.insert("", tk.END, iid=str(index), values=values)

        if rows:
            self.value_tree.selection_set("0")
            self._load_selected_row()

    def _selected_row(self) -> ValueRow | None:
        selection = self.value_tree.selection()
        if not selection:
            return None
        try:
            index = int(selection[0])
        except ValueError:
            return None
        if 0 <= index < len(self.value_rows):
            return self.value_rows[index]
        return None

    def _load_selected_row(self) -> None:
        row = self._selected_row()
        self.current_row = row
        if row is None:
            self._clear_editor()
            return
        self.key_var.set(f"{hive_prefix(row.root)}\\{row.path}")
        self.name_var.set(row.name)
        if row.missing:
            self.type_var.set("字符串")
            self.data_var.set("")
            return
        self.type_var.set(TYPE_NAMES.get(row.kind, f"类型 {row.kind}"))
        self.data_var.set(format_value(row.kind, row.data))

    def _clear_editor(self) -> None:
        self.key_var.set("")
        self.name_var.set("")
        self.type_var.set("字符串")
        self.data_var.set("")

    def _require_row(self) -> ValueRow | None:
        row = self._selected_row()
        if row is None:
            messagebox.showwarning("提示", "请先在右侧表格中选择一个注册表值或位置。")
        return row

    def _after_change(self, message: str) -> None:
        notify_shell()
        self._load_values()
        self.log(message)

    # ---- 值操作 ----
    def _on_write_value(self) -> None:
        row = self._require_row()
        if row is None:
            return
        if row.readonly:
            messagebox.showwarning(
                "只读视图",
                "HKCR 为合并视图，不能直接写入。\n"
                "请在 HKCU\\Software\\Classes 下对应的项中修改（可先用“新建子键”创建）。")
            return

        type_name = self.type_var.get().strip()
        kind = EDITABLE_TYPES.get(type_name)
        if kind is None:
            messagebox.showwarning("提示", f"类型“{type_name}”不支持编辑，只能删除后重建。")
            return

        try:
            data = parse_data(self.data_var.get(), kind)
        except ValueError:
            messagebox.showerror("数据无效", "DWORD 需要填写十进制或 0x 开头的十六进制整数。")
            return

        name = self.name_var.get()
        try:
            write_value(row.root, row.path, name, data, kind)
        except OSError as error:
            messagebox.showerror("写入失败", str(error))
            return
        self._after_change(f"已写入 {hive_prefix(row.root)}\\{row.path}"
                           f"[{name or '默认'}] = {format_value(kind, data)}")

    def _on_delete_value(self) -> None:
        row = self._require_row()
        if row is None:
            return
        if row.readonly:
            messagebox.showwarning("只读视图", "HKCR 只读显示，请到 HKCU\\Software\\Classes 下删除。")
            return
        if row.missing:
            messagebox.showinfo("提示", "该位置当前没有值，无需删除。")
            return
        label = row.name or "默认值"
        if not messagebox.askyesno("确认", f"删除值 {label}？\n{hive_prefix(row.root)}\\{row.path}"):
            return
        if not delete_value(row.root, row.path, row.name):
            messagebox.showerror("删除失败", "该值可能不存在或没有权限。")
            return
        self._after_change(f"已删除值 {label}（{row.path}）")

    def _on_new_subkey(self) -> None:
        row = self._require_row()
        if row is None:
            return
        if row.readonly:
            messagebox.showwarning("只读视图", "HKCR 只读显示，请到 HKCU\\Software\\Classes 下新建。")
            return
        name = simpledialog.askstring("新建子键", f"在下列键下新建子键：\n{hive_prefix(row.root)}\\{row.path}",
                                      parent=self)
        if not name:
            return
        name = name.strip().strip("\\")
        if not name:
            return
        try:
            with winreg.CreateKeyEx(row.root, row.path + "\\" + name, 0, _access(winreg.KEY_WRITE)):
                pass
        except OSError as error:
            messagebox.showerror("新建失败", str(error))
            return
        self._after_change(f"已新建子键 {row.path}\\{name}")

    def _on_delete_key(self) -> None:
        row = self._require_row()
        if row is None:
            return
        if row.readonly:
            messagebox.showwarning("只读视图", "HKCR 只读显示，请到 HKCU\\Software\\Classes 下删除。")
            return
        path = f"{hive_prefix(row.root)}\\{row.path}"
        if not messagebox.askyesno("确认删除", f"删除整个键（含所有子项）？\n{path}\n\n此操作不可撤销。"):
            return
        if not delete_tree(row.root, row.path):
            messagebox.showerror("删除失败", "该键可能不存在或没有权限。")
            return
        self._after_change(f"已删除键 {path}")

    def _copy_key_path(self) -> None:
        row = self._key_target()
        if row is None:
            return
        path = f"Computer\\{hive_prefix(row.root)}\\{row.path}"
        self.clipboard_clear()
        self.clipboard_append(path)
        self.log(f"已复制：{path}（regedit 中按 Ctrl+F 粘贴）")

    def _key_target(self) -> ValueRow | None:
        row = self._selected_row()
        if row is not None:
            return row
        ext = self._selected_ext()
        if ext is None:
            messagebox.showwarning("提示", "请先选择扩展名。")
            return None
        return ValueRow(HKCU, class_key(ext), "HKCU\\Classes\\<ext>")

    def _open_regedit(self) -> None:
        try:
            subprocess.Popen(["regedit.exe"])
        except OSError as error:
            messagebox.showerror("启动失败", f"无法启动 regedit：{error}")

    # ---- 扩展名 ----
    def _on_add_extension(self) -> None:
        value = simpledialog.askstring("添加扩展名", "请输入扩展名（可带或不带前导点，例如 .txt）：",
                                       parent=self)
        if not value:
            return
        ext = value.strip()
        if not ext:
            return
        if not ext.startswith("."):
            ext = "." + ext
        if any(name.lower() == ext.lower() for name, _source in self.all_extensions):
            self.log(f"{ext} 已在列表中")
        else:
            self.manual_extensions.append(ext)
        self.refresh_extensions()
        display = next((name for name, _source in self.all_extensions if name.lower() == ext.lower()), None)
        if display and self.ext_tree.exists(display):
            self.ext_tree.selection_set(display)
            self.ext_tree.see(display)
            self._load_values()
        self.log(f"已定位 {ext}（编辑后点击“写入值”才会修改注册表）")


def keyword_match(children, keyword: str) -> str | None:
    if not children:
        return None
    if not keyword:
        return children[0]
    for item in children:
        if item.lower() == keyword:
            return item
    return children[0]


def main() -> int:
    # 必须在创建任何窗口（包括 Tk 根窗口）之前启用 DPI 感知
    set_dpi_awareness()
    try:
        app = App()
    except Exception as error:  # 兜底提示，避免静默退出
        try:
            messagebox.showerror("启动失败", f"程序启动失败：{error}")
        except Exception:
            print(f"启动失败：{error}", file=sys.stderr)
        return 1
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
