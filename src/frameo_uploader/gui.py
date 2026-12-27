"""Grafische Oberfläche des Frameo Uploaders (tkinter)."""

from __future__ import annotations

import json
import queue
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from tkinter.simpledialog import SimpleDialog

from . import engine as eng
from . import imageprep, usbdcim
from .history import SIMILAR_BITS, SentHistory
from .imageprep import (
    SUPPORTED_EXTENSIONS,
    Cancelled,
    Prepared,
    WorkArea,
    collect_files,
    human_size,
    is_supported,
    is_video,
)
from .paths import asset_path, data_dir, default_config, license_files

try:  # optional: Drag & Drop aus dem Explorer
    from tkinterdnd2 import DND_FILES, TkinterDnD

    _DND_AVAILABLE = True
except Exception:  # pragma: no cover
    DND_FILES = None
    TkinterDnD = None
    _DND_AVAILABLE = False

_BaseWindow = TkinterDnD.Tk if _DND_AVAILABLE else tk.Tk


APP_VERSION = "1.0.0"
PROJECT_URL = "https://github.com/borje/unframeo"

COLOR_MUTED = "#6b7280"
COLOR_TEXT = "#111827"
COLOR_ACCENT = "#2563eb"
COLOR_ACCENT_DARK = "#1d4ed8"
COLOR_OK = "#15803d"
COLOR_WARN_BG = "#fff7ed"
COLOR_WARN_BORDER = "#fdba74"

FONT = "Segoe UI"

# So oft wird das Sende-Protokoll während des Sendens gespeichert (Sekunden).
_AUTOSAVE_SECONDS = 10.0

# Antworten auf die Frage nach evtl. schon übertragenen Dateien (_confirm_unsure).
_ARRIVED, _AGAIN, _LEAVE_OUT = range(3)


_HISTORY_WARNING = (
    "Hinweis: Das Sende-Protokoll (sent.json) ließ sich gerade nicht speichern. Das Programm "
    "versucht es beim nächsten Senden und beim Beenden erneut. Gelingt es nicht, bietet "
    "„Ordner abgleichen“ nach einem Neustart schon übertragene Fotos wieder als neu an."
)


def _bullets(lines: list[str]) -> str:
    """Aufzählung für einen Dialog, höchstens acht Zeilen."""
    text = "\n".join(f"• {line}" for line in lines[:8])
    if len(lines) > 8:
        text += f"\n… und {len(lines) - 8} weitere (siehe Protokoll)"
    return text


def _one_line(text: str) -> str:
    """Mehrzeilige Meldung für eine einzeilige Anzeige."""
    return " ".join(line.strip() for line in text.splitlines() if line.strip())


# --------------------------------------------------------------------------
# Einstellungen
# --------------------------------------------------------------------------


# Grenzen für eine eigene Bildgröße (0 = automatisch).
_MIN_SIDE, _MAX_SIDE = 480, 5120


def _side(value: int) -> int:
    """Bildgröße in den erlaubten Grenzen; 0 oder weniger heißt automatisch."""
    return min(max(value, _MIN_SIDE), _MAX_SIDE) if value > 0 else 0


class Settings:
    DEFAULTS = {
        "frame": "",
        "optimize": True,
        "max_side": 0,          # 0 = Bildschirmgröße des Rahmens verwenden
        "quality": 88,
        "fit": False,
        "caption": "",
        "last_dir": "",
        "net": "auto",
        "format": 2,            # fehlt in Dateien bisheriger Fassungen
    }

    def __init__(self) -> None:
        self.path = data_dir() / "settings.json"
        self.values = dict(self.DEFAULTS)
        self.side_reset = False  # Altwert 1280 wurde auf automatisch gestellt
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(stored, dict):
            return
        for key, default in self.DEFAULTS.items():
            value = stored.get(key)
            if type(default) is int and type(value) is float and value.is_integer():
                value = int(value)
            if type(value) is type(default):  # sonst gilt die Vorgabe
                self.values[key] = value
        self.values["max_side"] = _side(self.values["max_side"])
        if not 1 <= self.values["quality"] <= 100:
            self.values["quality"] = self.DEFAULTS["quality"]
        if "format" not in stored and self.values["max_side"] == 1280:
            # Eine frühere Fassung speicherte die Größe eines 1280er-Rahmens
            # ungefragt als eigene Einstellung. Nur dieses eine Mal zurücksetzen.
            self.values["max_side"] = 0
            self.side_reset = True
        self.values["format"] = self.DEFAULTS["format"]

    def __getitem__(self, key):
        return self.values.get(key, self.DEFAULTS.get(key))

    def __setitem__(self, key, value) -> None:
        self.values[key] = value

    def save(self) -> None:
        try:
            # Nur ASCII: ein Ordnername mit halbem Emoji ist kein gültiges UTF-8.
            self.path.write_text(json.dumps(self.values, indent=2), encoding="utf-8")
        except OSError:
            pass


# --------------------------------------------------------------------------
# Hauptfenster
# --------------------------------------------------------------------------


class App(_BaseWindow):
    def __init__(self) -> None:
        super().__init__()
        self.title("Frameo Uploader")
        self.geometry("1120x900")
        self.minsize(900, 620)

        self.engine = eng.Engine()
        self.settings = Settings()
        self.history = SentHistory()
        self.files: list[Path] = []
        self.frames: list[eng.Frame] = []
        self.frame_info: eng.FrameInfo | None = None
        self.devices: list[usbdcim.UsbDevice] = []
        # busy: ein exklusiver Vorgang läuft (Senden, Koppeln, Freigabe,
        # Entfernen, USB-Kopie). Währenddessen startet nichts anderes.
        self.busy = False
        self._workers: list[threading.Thread] = []
        # Per USB kopiert, aber nicht bestätigt: (DCIM-Ordner, Datei).
        self._usb_unsure: set[tuple[str, Path]] = set()
        self._cancel_event = threading.Event()
        self._closing = threading.Event()
        self._busy_widgets: list = []

        self.q: queue.Queue = queue.Queue()

        self._init_style()
        self._build_ui()
        self._restore_state()
        self._poll_id = self.after(80, self._poll_queue)
        self._startup_id = self.after(250, self._startup)

    # -- Aufbau --------------------------------------------------------

    def _init_style(self) -> None:
        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure(".", font=(FONT, 10))
        style.configure("Muted.TLabel", foreground=COLOR_MUTED)
        style.configure("Title.TLabel", font=(FONT, 19, "bold"), foreground=COLOR_TEXT)
        style.configure("Sub.TLabel", foreground=COLOR_MUTED, font=(FONT, 10))
        style.configure("Section.TLabelframe.Label", font=(FONT, 10, "bold"))
        style.configure("Hint.TLabel", foreground=COLOR_MUTED, font=(FONT, 9))
        style.configure("Progress.Horizontal.TProgressbar", thickness=8)
        style.configure("Treeview", rowheight=26, font=(FONT, 10))
        style.configure("Treeview.Heading", font=(FONT, 9, "bold"))
        try:
            icon = asset_path("icon.ico")
            if icon.is_file():
                self.iconbitmap(default=str(icon))
        except tk.TclError:
            pass

    def _build_ui(self) -> None:
        header = tk.Frame(self, bg="white", highlightthickness=0)
        header.pack(fill="x")
        inner = tk.Frame(header, bg="white")
        inner.pack(fill="x", padx=18, pady=(14, 12))
        tk.Label(
            inner, text="Frameo Uploader", bg="white", fg=COLOR_TEXT,
            font=(FONT, 18, "bold"),
        ).pack(side="left")
        tk.Label(
            inner,
            text="Fotos vom Windows-PC direkt auf den Bilderrahmen",
            bg="white", fg=COLOR_MUTED, font=(FONT, 10),
        ).pack(side="left", padx=(12, 0), pady=(5, 0))
        self.header_state = tk.Label(
            inner, text="", bg="white", fg=COLOR_MUTED, font=(FONT, 9),
        )
        self.header_state.pack(side="right", pady=(5, 0))

        tk.Frame(self, bg="#e5e7eb", height=1).pack(fill="x")

        self.banner = tk.Frame(self, bg=COLOR_WARN_BG, highlightbackground=COLOR_WARN_BORDER,
                               highlightthickness=1)
        banner_inner = tk.Frame(self.banner, bg=COLOR_WARN_BG)
        banner_inner.pack(fill="x", padx=14, pady=8)
        self.banner_text = tk.Label(
            banner_inner,
            text="Noch kein Rahmen gekoppelt – bitte zuerst den Code vom Rahmen eingeben.",
            bg=COLOR_WARN_BG, fg="#9a3412", font=(FONT, 10), anchor="w",
        )
        self.banner_text.pack(side="left", fill="x", expand=True)
        tk.Button(
            banner_inner, text="Jetzt einrichten", command=lambda: self._show_tab(1),
            bg=COLOR_WARN_BG, fg="#9a3412", relief="flat", bd=0, cursor="hand2",
            font=(FONT, 10, "underline"),
        ).pack(side="right")

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(10, 6))

        self.tab_send = ttk.Frame(self.notebook, padding=(8, 10))
        self.tab_setup = ttk.Frame(self.notebook, padding=(8, 10))
        self.tab_usb = ttk.Frame(self.notebook, padding=(8, 10))
        self.tab_info = ttk.Frame(self.notebook, padding=(8, 10))
        self.notebook.add(self.tab_send, text="  Senden  ")
        self.notebook.add(self.tab_setup, text="  Einrichten  ")
        self.notebook.add(self.tab_usb, text="  USB-Kabel  ")
        self.notebook.add(self.tab_info, text="  Info  ")

        self._build_send_tab()
        self._build_setup_tab()
        self._build_usb_tab()
        self._build_info_tab()

        bar = tk.Frame(self, bg="#f3f4f6")
        bar.pack(fill="x", side="bottom")
        self.status = tk.Label(
            bar, text="Bereit.", anchor="w", bg="#f3f4f6", fg=COLOR_MUTED,
            font=(FONT, 9), padx=12, pady=4,
        )
        self.status.pack(side="left")
        self.config_label = tk.Label(
            bar, text="", anchor="e", bg="#f3f4f6", fg="#9ca3af", font=(FONT, 8),
            padx=12, pady=4,
        )
        self.config_label.pack(side="right")

    # -- Reiter: Senden ------------------------------------------------

    def _build_send_tab(self) -> None:
        self.tab_send.columnconfigure(0, weight=1)
        self.tab_send.rowconfigure(1, weight=1)

        top = ttk.Frame(self.tab_send)
        top.grid(row=0, column=0, sticky="ew")
        ttk.Label(top, text="Rahmen:").pack(side="left")
        self.frame_var = tk.StringVar()
        self.frame_combo = ttk.Combobox(top, textvariable=self.frame_var, state="readonly", width=34)
        self.frame_combo.pack(side="left", padx=(6, 8))
        self.frame_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_frame_changed())
        self.refresh_btn = ttk.Button(top, text="Aktualisieren", command=self._refresh_frames)
        self.refresh_btn.pack(side="left")
        self.connection_label = ttk.Label(top, text="", style="Muted.TLabel")
        self.connection_label.pack(side="left", padx=(12, 0))

        files_box = ttk.LabelFrame(self.tab_send, text=" Bilder ", padding=(10, 8))
        files_box.grid(row=1, column=0, sticky="nsew", pady=(12, 0))
        files_box.columnconfigure(0, weight=1)
        files_box.rowconfigure(0, weight=1)

        list_wrap = ttk.Frame(files_box)
        list_wrap.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(list_wrap, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        self.file_list = tk.Listbox(
            list_wrap, selectmode="extended", activestyle="none",
            font=(FONT, 10), yscrollcommand=scrollbar.set, height=5,
            borderwidth=1, relief="solid", highlightthickness=0,
            selectbackground="#dbeafe", selectforeground=COLOR_TEXT,
        )
        self.file_list.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.file_list.yview)
        self.file_list.bind("<Delete>", lambda _e: self._remove_selected())
        self.file_list.bind("<Double-Button-1>", lambda _e: self._preview_selected())
        self._enable_dnd()

        bar = ttk.Frame(files_box)
        bar.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        ttk.Button(bar, text="Bilder hinzufügen …", command=self._add_files).pack(side="left")
        ttk.Button(bar, text="Ordner …", command=self._add_folder).pack(side="left", padx=(6, 0))
        self.sync_btn = ttk.Button(bar, text="Ordner abgleichen …", command=self._sync_folder)
        self.sync_btn.pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Entfernen", command=self._remove_selected).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Leeren", command=self._clear_files).pack(side="left", padx=(6, 0))
        self.files_summary = ttk.Label(bar, text="Keine Bilder", style="Muted.TLabel")
        self.files_summary.pack(side="right")

        options = ttk.LabelFrame(self.tab_send, text=" Optionen ", padding=(10, 8))
        options.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        options.columnconfigure(3, weight=1)

        self.optimize_var = tk.BooleanVar(value=bool(self.settings["optimize"]))
        ttk.Checkbutton(
            options, text="Für den Rahmen optimieren", variable=self.optimize_var,
            command=self._update_option_state,
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(options, text="max. lange Kante:", style="Muted.TLabel").grid(
            row=0, column=1, sticky="e", padx=(18, 4)
        )
        self.max_side_var = tk.StringVar()
        self.max_side_spin = ttk.Spinbox(
            options, from_=_MIN_SIDE, to=_MAX_SIDE, increment=80, width=7,
            textvariable=self.max_side_var, command=self._on_max_side,
        )
        self.max_side_spin.grid(row=0, column=2, sticky="w")
        self.max_side_spin.bind("<Return>", lambda _e: self._on_max_side())
        self.max_side_spin.bind("<FocusOut>", lambda _e: self._on_max_side())
        self._max_side_shown = ""  # vom Programm eingetragen, nicht getippt
        self.screen_hint = ttk.Label(options, text="", style="Hint.TLabel")
        self.screen_hint.grid(row=0, column=3, sticky="w", padx=(10, 0))

        self.fit_var = tk.BooleanVar(value=bool(self.settings["fit"]))
        ttk.Checkbutton(
            options, text="Ganzes Bild zeigen (nicht zuschneiden)",
            variable=self.fit_var,
        ).grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))
        ttk.Label(
            options,
            text="Ohne Haken wird der Bildschirm gefüllt; an den Rändern wird dann beschnitten.",
            style="Hint.TLabel",
        ).grid(row=2, column=0, columnspan=4, sticky="w", padx=(24, 0))

        ttk.Label(options, text="Bildunterschrift:").grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.caption_var = tk.StringVar(value=str(self.settings["caption"]))
        caption = ttk.Entry(options, textvariable=self.caption_var)
        caption.grid(row=3, column=1, columnspan=3, sticky="ew", pady=(8, 0))
        caption.bind("<Return>", lambda _e: self._start_send())

        action = ttk.Frame(self.tab_send)
        action.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        self.progress = ttk.Progressbar(
            action, mode="determinate", style="Progress.Horizontal.TProgressbar"
        )
        self.progress.pack(fill="x")
        row = ttk.Frame(action)
        row.pack(fill="x", pady=(8, 0))
        self.action_status = ttk.Label(row, text="Bereit.", style="Muted.TLabel")
        self.action_status.pack(side="left")

        self.cancel_btn = ttk.Button(row, text="Abbrechen", command=self._cancel, state="disabled")
        self.cancel_btn.pack(side="right")
        self.send_btn = tk.Button(
            row, text="Fotos senden", command=self._start_send,
            bg=COLOR_ACCENT, fg="white", activebackground=COLOR_ACCENT_DARK,
            activeforeground="white", relief="flat", bd=0, padx=24, pady=8,
            font=(FONT, 10, "bold"), cursor="hand2",
        )
        self.send_btn.pack(side="right", padx=(0, 8))
        self.send_btn.bind("<Enter>", lambda _e: self.send_btn.configure(bg=COLOR_ACCENT_DARK))
        self.send_btn.bind("<Leave>", lambda _e: self.send_btn.configure(bg=COLOR_ACCENT))

        # Bilderliste und Protokoll teilen sich den freien Platz.
        self.tab_send.rowconfigure(4, weight=1)
        log_box = ttk.LabelFrame(self.tab_send, text=" Protokoll ", padding=(6, 6))
        log_box.grid(row=4, column=0, sticky="nsew", pady=(12, 0))
        self.log = ScrolledText(
            log_box, height=8, bg="#0f172a", fg="#e2e8f0",
            insertbackground="#e2e8f0", font=("Consolas", 9),
            relief="flat", borderwidth=0, wrap="word",
        )
        self.log.pack(fill="both", expand=True)
        self.log.configure(state="disabled")

    def _enable_dnd(self) -> None:
        if not _DND_AVAILABLE:
            return
        for widget in (self, self.file_list):
            try:
                widget.drop_target_register(DND_FILES)  # type: ignore[attr-defined]
                widget.dnd_bind("<<Drop>>", self._on_drop)  # type: ignore[attr-defined]
            except (AttributeError, tk.TclError):
                return

    def _on_drop(self, event) -> None:
        try:
            paths = self.tk.splitlist(event.data)
        except tk.TclError:
            return
        self._add_paths(paths)

    # -- Reiter: Einrichten --------------------------------------------

    def _build_setup_tab(self) -> None:
        intro = ttk.Label(
            self.tab_setup,
            text=(
                "Den Code erzeugt der Rahmen selbst: am Rahmen auf den Bildschirm tippen "
                "und „Freund hinzufügen“ wählen. Der Code ist 12 Stunden gültig und wird "
                "nur einmal benötigt. Der Rahmen braucht dafür Internet."
            ),
            wraplength=900, justify="left",
        )
        intro.pack(fill="x")

        pair_box = ttk.LabelFrame(self.tab_setup, text=" 1. Rahmen koppeln ", padding=(12, 10))
        pair_box.pack(fill="x", pady=(10, 0))
        pair_box.columnconfigure(1, weight=1)

        ttk.Label(pair_box, text="Code vom Rahmen:").grid(row=0, column=0, sticky="w")
        self.code_var = tk.StringVar()
        code_entry = ttk.Entry(
            pair_box, textvariable=self.code_var, width=18,
            font=("Consolas", 14),
        )
        code_entry.grid(row=0, column=1, sticky="w", padx=(10, 0))
        code_entry.bind("<Return>", lambda _e: self._start_pair())

        ttk.Label(pair_box, text="Name auf dem Rahmen:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self._name_filled = "Windows-PC"  # vom Programm eingetragen, nicht getippt
        self.name_var = tk.StringVar(value=self._name_filled)
        ttk.Entry(pair_box, textvariable=self.name_var, width=28).grid(
            row=1, column=1, sticky="w", padx=(10, 0), pady=(8, 0)
        )
        self.pair_btn = ttk.Button(pair_box, text="Koppeln", command=self._start_pair)
        self.pair_btn.grid(row=0, column=2, rowspan=2, sticky="e", padx=(14, 0))

        help_text = ttk.Label(
            pair_box,
            text=(
                "Der Name erscheint später am Rahmen als Absender. "
                "Die Kopplung wird in einer Datei mit privatem Schlüssel gespeichert – "
                "diese Datei ist so wertvoll wie ein Passwort."
            ),
            style="Hint.TLabel", wraplength=820, justify="left",
        )
        help_text.grid(row=2, column=0, columnspan=3, sticky="w", pady=(10, 0))

        discover_box = ttk.LabelFrame(self.tab_setup, text=" 2. Rahmen im Netzwerk finden ", padding=(12, 10))
        discover_box.pack(fill="both", expand=True, pady=(12, 0))
        row = ttk.Frame(discover_box)
        row.pack(fill="x")
        self.discover_btn = ttk.Button(row, text="Netzwerk durchsuchen", command=self._start_discover)
        self.discover_btn.pack(side="left")
        self.discover_hint = ttk.Label(row, text="", style="Muted.TLabel")
        self.discover_hint.pack(side="left", padx=(12, 0))
        self.discover_list = tk.Listbox(
            discover_box, height=4, font=(FONT, 9), relief="solid", borderwidth=1,
            highlightthickness=0, activestyle="none",
        )
        self.discover_list.pack(fill="both", expand=True, pady=(8, 0))

        paired_box = ttk.LabelFrame(self.tab_setup, text=" 3. Gekoppelte Rahmen ", padding=(12, 10))
        paired_box.pack(fill="both", expand=True, pady=(12, 0))
        left = ttk.Frame(paired_box)
        left.pack(side="left", fill="both", expand=True)
        self.paired_list = tk.Listbox(
            left, height=4, font=(FONT, 10), relief="solid", borderwidth=1,
            highlightthickness=0, activestyle="none",
        )
        self.paired_list.pack(fill="both", expand=True)
        self.paired_list.bind("<<ListboxSelect>>", lambda _e: self._on_paired_select())

        right = ttk.Frame(paired_box)
        right.pack(side="right", fill="y", padx=(12, 0))
        self.test_btn = ttk.Button(right, text="Verbindung testen", command=self._test_connection)
        self.test_btn.pack(fill="x")
        self.perm_view_btn = ttk.Button(
            right, text="Fotos ansehen erlauben", command=lambda: self._ask_permission("view")
        )
        self.perm_view_btn.pack(fill="x", pady=(6, 0))
        self.perm_manage_btn = ttk.Button(
            right, text="Verwalten erlauben", command=lambda: self._ask_permission("manage")
        )
        self.perm_manage_btn.pack(fill="x", pady=(6, 0))
        self.forget_btn = ttk.Button(right, text="Rahmen entfernen", command=self._forget_frame)
        self.forget_btn.pack(fill="x", pady=(6, 0))

        foot = ttk.Frame(self.tab_setup)
        foot.pack(fill="x", pady=(12, 0))
        ttk.Label(foot, text=f"Kopplungsdatei: {default_config()}", style="Hint.TLabel").pack(
            side="left"
        )
        ttk.Button(foot, text="Ordner öffnen", command=self._open_config_folder).pack(side="right")

    # -- Reiter: USB ---------------------------------------------------

    def _build_usb_tab(self) -> None:
        steps = (
            "1.  Rahmen per USB-Kabel mit dem PC verbinden (Datenkabel, kein reines Ladekabel).\n"
            "2.  Am Rahmen: Einstellungen → Fotos verwalten → Von Computer übertragen → einschalten.\n"
            "3.  Der Rahmen erscheint als Gerät in „Dieser PC“. Hier nach Geräten suchen.\n"
            "4.  Bilder aus dem Reiter „Senden“ werden in den Ordner DCIM kopiert und "
            "vom Rahmen automatisch importiert.\n\n"
            "Hinweis: Der Kabel-Modus ist der offizielle Weg von Frameo, funktioniert aber "
            "nicht an jedem Modell. Die Übertragung über das Netzwerk (Reiter „Senden“) "
            "ist bequemer und funktioniert ohne Kabel."
        )
        box = ttk.LabelFrame(self.tab_usb, text=" So funktioniert der Kabel-Modus ", padding=(12, 10))
        box.pack(fill="x")
        ttk.Label(box, text=steps, justify="left", wraplength=900).pack(anchor="w")

        dev_box = ttk.LabelFrame(self.tab_usb, text=" Gerät ", padding=(12, 10))
        dev_box.pack(fill="both", expand=True, pady=(12, 0))
        row = ttk.Frame(dev_box)
        row.pack(fill="x")
        self.find_dev_btn = ttk.Button(row, text="Nach Geräten suchen", command=self._find_devices)
        self.find_dev_btn.pack(side="left")
        self.usb_hint = ttk.Label(row, text="", style="Muted.TLabel")
        self.usb_hint.pack(side="left", padx=(12, 0))

        self.usb_combo = ttk.Combobox(dev_box, state="readonly", width=70)
        self.usb_combo.pack(fill="x", pady=(10, 0))

        actions = ttk.Frame(dev_box)
        actions.pack(fill="x", pady=(10, 0))
        self.usb_copy_btn = ttk.Button(
            actions, text="Bilder in DCIM kopieren", command=self._usb_copy, state="disabled"
        )
        self.usb_copy_btn.pack(side="left")
        ttk.Button(actions, text="DCIM im Explorer öffnen", command=self._usb_open).pack(
            side="left", padx=(8, 0)
        )
        self.usb_cancel_btn = ttk.Button(
            actions, text="Abbrechen", command=self._cancel, state="disabled"
        )
        self.usb_cancel_btn.pack(side="left", padx=(8, 0))

        self.usb_log = ScrolledText(
            dev_box, height=8, font=("Consolas", 9), relief="solid", borderwidth=1,
            wrap="word",
        )
        self.usb_log.pack(fill="both", expand=True, pady=(10, 0))
        self.usb_log.configure(state="disabled")

    # -- Reiter: Info --------------------------------------------------

    def _build_info_tab(self) -> None:
        text = tk.Text(
            self.tab_info, wrap="word", relief="flat", borderwidth=0,
            font=(FONT, 10), padx=10, pady=10,
        )
        text.pack(fill="both", expand=True)
        text.insert(
            "1.0",
            f"Frameo Uploader {APP_VERSION}\n\n"
            "Fotos vom Windows-PC auf einen Frameo-Bilderrahmen übertragen – ohne "
            "Android-Gerät und ohne Konto.\n\n"
            "Technik\n"
            "Frameo-Rahmen akzeptieren Fotos ausschließlich über das eigene Protokoll "
            "(Trifork SecureDeviceGrid). Dieses Programm nutzt dafür die "
            "Open-Source-Engine „unframeo“, die dieses Protokoll implementiert.\n\n"
            "Übertragungswege\n"
            "• Netzwerk: Rahmen und PC im selben WLAN – schnell, ohne Kabel.\n"
            "• Relay: Frameo-Server vermitteln die Verbindung, wenn der Rahmen "
            "woanders steht (z. B. bei Verwandten).\n"
            "• USB-Kabel: offizieller Import über den DCIM-Ordner.\n\n"
            "Datenschutz\n"
            "Die Kopplungsdatei enthält einen privaten Schlüssel. Wer sie besitzt, "
            f"kann wie dieser PC Fotos senden. Sie liegt unter:\n{default_config()}\n\n"
            "Lizenzhinweise\n"
            "Die Engine „unframeo“ steht unter GPL-3.0-or-later und basiert auf der "
            "C-Bibliothek opensdg. Auch dieses Programm steht unter GPL-3.0-or-later. "
            "Lizenztexte, Hinweise und die Herkunft der Quellen zeigt „Lizenztexte“.\n\n"
            "Dieses Programm ist nicht mit Frameo ApS oder Trifork verbunden.\n",
        )
        text.configure(state="disabled")

        links = ttk.Frame(self.tab_info)
        links.pack(fill="x")
        ttk.Button(links, text="unframeo auf GitHub", command=lambda: webbrowser.open(PROJECT_URL)).pack(
            side="left"
        )
        ttk.Button(
            links, text="Frameo-Hilfe: USB-Übertragung",
            command=lambda: webbrowser.open("https://support.frameo.com/hc/en-us/articles/12109654353170"),
        ).pack(side="left", padx=(8, 0))
        ttk.Button(links, text="Lizenztexte", command=self._show_licenses).pack(side="left", padx=(8, 0))

    def _show_licenses(self) -> None:
        """Zeigt die mitgelieferten Lizenzen (in der EXE liegen sie nur im Archiv)."""
        window = tk.Toplevel(self)
        window.title("Lizenztexte")
        window.geometry("760x600")
        book = ttk.Notebook(window)
        book.pack(fill="both", expand=True, padx=8, pady=8)
        for title, path in license_files():
            view = ScrolledText(book, font=("Consolas", 9), wrap="word")
            try:
                view.insert("1.0", path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                view.insert("1.0", f"Nicht lesbar: {path}\n{exc}")
            view.configure(state="disabled")
            book.add(view, text=title)

    # -- Zustand -------------------------------------------------------

    def _restore_state(self) -> None:
        # Alles, was während eines exklusiven Vorgangs gesperrt wird.
        self._busy_widgets = [
            self.send_btn, self.pair_btn, self.refresh_btn, self.test_btn,
            self.perm_view_btn, self.perm_manage_btn, self.forget_btn,
            self.discover_btn, self.find_dev_btn, self.sync_btn,
        ]
        self._show_max_side()
        self._update_option_state()
        self._refresh_files_summary()
        self.config_label.configure(text=str(default_config()))
        if self.settings.side_reset:
            self._log(
                "Die gespeicherte Bildgröße 1280 wurde einmalig auf automatisch gestellt: eine "
                "frühere Fassung hatte sie ungefragt eingetragen. War 1280 gewollt, bitte im "
                "Feld „max. lange Kante“ noch einmal eintragen."
            )

    def _show_tab(self, index: int) -> None:
        self.notebook.select(index)

    @staticmethod
    def _append_log(widget, text: str) -> None:
        """Zeile anhängen. Nur mitscrollen, wenn der Nutzer gerade unten ist –
        wer hochgescrollt hat, um etwas nachzulesen, bleibt an seiner Stelle."""
        at_end = widget.yview()[1] >= 0.999
        widget.configure(state="normal")
        widget.insert("end", text.rstrip() + "\n")
        widget.configure(state="disabled")
        if at_end:
            widget.see("end")

    def _log(self, text: str) -> None:
        self._append_log(self.log, text)

    def _usb_log_line(self, text: str) -> None:
        self._append_log(self.usb_log, text)

    def _post(self, kind: str, payload=None) -> None:
        self.q.put((kind, payload))

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "usb_log":
                    self._usb_log_line(payload)
                elif kind == "status":
                    self.action_status.configure(text=payload)
                elif kind == "footer":
                    self.status.configure(text=payload)
                elif kind == "progress":
                    self.progress.configure(value=payload)
                elif kind == "call":
                    payload()
        except queue.Empty:
            pass
        finally:
            # Auch nach einem Fehler in einem Aufruf weiter abfragen – sonst käme
            # keine Meldung mehr an und die Bedienung bliebe gesperrt.
            self._poll_id = self.after(80, self._poll_queue)

    def _background(self, fn) -> None:
        """Startet ``fn`` in einem Hintergrund-Thread (nur vom Tk-Thread aus)."""
        if not self.busy:
            # Kurze Abfragen (Verbindungstest, Suche …) laufen nur, wenn kein
            # exklusiver Vorgang aktiv ist; ein alter Abbruch gilt nicht mehr.
            self.engine.reset_cancel()
        exclusive = self.busy

        def runner() -> None:
            try:
                fn()
            except Exception as exc:  # Sicherheitsnetz
                self._post("log", f"Interner Fehler: {exc!r}")
                self._post("status", "Interner Fehler – siehe Protokoll.")
                if exclusive:
                    self._post("call", lambda m=str(exc): self._exclusive_failed(m))

        thread = threading.Thread(target=runner, daemon=True, name="frameo-worker")
        self._workers = [t for t in self._workers if t.is_alive()]
        self._workers.append(thread)
        thread.start()

    def _exclusive_failed(self, message: str) -> None:
        """Unerwarteter Fehler in einem exklusiven Vorgang: Bedienung freigeben."""
        self._set_busy(False)
        messagebox.showerror("Interner Fehler", message, parent=self)

    def _ask(self, question):
        """(Worker) Lässt ``question`` auf dem Tk-Thread fragen und wartet auf
        die Antwort. Wird währenddessen abgebrochen: :class:`Cancelled`."""
        answer: queue.Queue = queue.Queue()
        self._post("call", lambda: answer.put(question()))
        while True:
            try:
                return answer.get(timeout=0.2)
            except queue.Empty:
                if self._cancel_event.is_set():
                    raise Cancelled() from None

    def _begin_exclusive(self, cancellable: bool = True) -> None:
        """Startet einen exklusiven Vorgang: sperrt die Bedienung und setzt
        den Abbruch zurück."""
        self._cancel_event.clear()
        self.engine.reset_cancel()
        self._set_busy(True, cancellable=cancellable)

    def _refuse_if_busy(self) -> bool:
        if self.busy:
            self._post("status", "Bitte warten, bis der laufende Vorgang beendet ist.")
            return True
        return False

    def _set_busy(self, busy: bool, cancellable: bool = True) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        for widget in self._busy_widgets:
            widget.configure(state=state)
        self.frame_combo.configure(state="disabled" if busy else "readonly")
        if busy:
            self.usb_copy_btn.configure(state="disabled")
        else:
            self.usb_copy_btn.configure(state="normal" if self._current_device() else "disabled")
        for button in (self.cancel_btn, self.usb_cancel_btn):
            button.configure(state="normal" if busy and cancellable else "disabled")

    # -- Start ---------------------------------------------------------

    def _startup(self) -> None:
        if not self.engine.available:
            messagebox.showerror(
                "Engine fehlt",
                "Die Übertragungs-Engine „unframeo.exe“ wurde nicht gefunden.\n\n"
                "Bitte das Programm vollständig entpacken bzw. neu installieren "
                "oder tools\\build-engine.ps1 ausführen.",
                parent=self,
            )
            self.header_state.configure(text="Engine fehlt")
            return
        self.footer_engine()
        self._refresh_frames(initial=True)

    def footer_engine(self) -> None:
        try:
            size = self.engine.exe.stat().st_size // (1024 * 1024)
            self.status.configure(text=f"Bereit. Engine: {self.engine.exe.name} ({size} MB)")
        except OSError:
            self.status.configure(text="Bereit.")
        self.config_label.configure(text=f"Kopplung: {self.engine.config}")

    # -- Rahmenliste ---------------------------------------------------

    def _refresh_frames(self, initial: bool = False) -> None:
        if self._refuse_if_busy():
            return

        def work() -> None:
            if not self.engine.config.exists():
                # Erster Start: noch keine Kopplung – kein Fehler.
                self._post("call", lambda: self._frames_loaded([], initial))
                return
            try:
                frames = self.engine.frames()
            except eng.EngineError as exc:
                self._post("call", lambda m=str(exc): self._frames_error(m, initial))
                return
            name = ""
            if frames:
                try:
                    name = self.engine.client_name()
                except eng.EngineError:
                    pass
            self._post("call", lambda: self._frames_loaded(frames, initial, name))

        self._background(work)

    def _frames_loaded(self, frames: list[eng.Frame], initial: bool, sender: str = "") -> None:
        if sender:
            if self.name_var.get().strip() == self._name_filled:
                self.name_var.set(sender)
            self._name_filled = sender
        self.frames = frames
        names = [f.name for f in frames]
        self.frame_combo.configure(values=names)
        self.paired_list.delete(0, "end")
        for frame in frames:
            mark = "★ " if frame.default else "   "
            self.paired_list.insert("end", f"{mark}{frame.name}   ({frame.paired})")

        if frames:
            self.banner.pack_forget()
            desired = str(self.settings["frame"])
            if desired not in names:
                desired = next((f.name for f in frames if f.default), names[0])
            if desired != self.frame_var.get():
                self.frame_var.set(desired)
                self.frame_info = None  # gehörte zum bisherigen Rahmen
                self._refresh_max_side()
            if not self.busy:
                self._test_connection()
        else:
            self.banner_text.configure(
                text="Noch kein Rahmen gekoppelt – bitte zuerst den Code vom Rahmen eingeben."
            )
            self.banner.pack_forget()
            self.banner.pack(fill="x", padx=10, pady=(8, 0), before=self.notebook)
            self.frame_var.set("")
            self.connection_label.configure(text="kein Rahmen gekoppelt")
            self.header_state.configure(text="nicht gekoppelt")
            if initial:
                self._show_tab(1)

    def _frames_error(self, message: str, initial: bool) -> None:
        self.connection_label.configure(text="Fehler")
        self.header_state.configure(text="Engine-Fehler")
        if initial:
            self._log("✖ " + message)
            self.banner_text.configure(text=_one_line(message))
            self.banner.pack_forget()
            self.banner.pack(fill="x", padx=10, pady=(8, 0), before=self.notebook)
        else:
            messagebox.showwarning("Rahmenliste", message, parent=self)

    def _on_frame_changed(self) -> None:
        self.settings["frame"] = self.frame_var.get()
        self._on_max_side()  # Getipptes nicht verlieren
        self.frame_info = None
        self._show_max_side()
        self.screen_hint.configure(text="")
        self._test_connection()

    def _selected_frame(self) -> str | None:
        value = self.frame_var.get().strip()
        return value or None

    def _test_connection(self) -> None:
        if self._refuse_if_busy():
            return
        frame = self._selected_frame()
        if not frame:
            return
        self.connection_label.configure(text="verbinde …")
        self.header_state.configure(text="verbinde …")

        def work() -> None:
            try:
                info = self.engine.info(frame)
            except eng.EngineError as exc:
                self._post("call", lambda m=str(exc): self._info_failed(frame, m))
                return
            self._post("call", lambda: self._info_loaded(frame, info))

        self._background(work)

    def _info_loaded(self, frame: str, info: eng.FrameInfo) -> None:
        if frame != self._selected_frame():
            return  # späte Antwort eines nicht mehr gewählten Rahmens
        self.frame_info = info
        self._refresh_max_side()
        label = info.name or info.label or "Rahmen"
        bits = [label, info.screen]
        if info.reached:
            bits.append(f"über {info.reached}")
        self.connection_label.configure(text=" · ".join(bits))
        self.header_state.configure(text=f"verbunden · {info.screen}", fg=COLOR_OK)
        if info.width and info.height:
            self.screen_hint.configure(text=f"Bildschirm: {info.screen}")
        perms = []
        if info.may_view:
            perms.append("ansehen")
        if info.may_manage:
            perms.append("verwalten")
        self.status.configure(
            text=f"{label}: {info.screen}" + (f" · Rechte: {', '.join(perms)}" if perms else " · nur senden")
        )

    def _info_failed(self, frame: str, text: str) -> None:
        if frame != self._selected_frame():
            return
        self.connection_label.configure(text=_one_line(text))
        self.header_state.configure(text="nicht erreichbar", fg="#b91c1c")
        self._log(f"✖ Verbindung zu „{frame}“: {text}")

    # -- Dateien -------------------------------------------------------

    def _add_files(self) -> None:
        patterns = " ".join(f"*{ext}" for ext in sorted(SUPPORTED_EXTENSIONS))
        paths = filedialog.askopenfilenames(
            parent=self,
            title="Bilder auswählen",
            filetypes=[("Bilder und Videos", patterns), ("Alle Dateien", "*.*")],
            initialdir=self.settings["last_dir"] or None,
        )
        if paths:
            self.settings["last_dir"] = str(Path(paths[0]).parent)
            self._add_paths(paths)

    def _add_folder(self) -> None:
        folder = filedialog.askdirectory(
            parent=self, title="Ordner auswählen",
            initialdir=self.settings["last_dir"] or None,
        )
        if folder:
            self.settings["last_dir"] = folder
            self._add_paths([folder])

    def _history_key(self, frame: str) -> str:
        """Schlüssel im Sende-Protokoll: die Geräte-Kennung des Rahmens (bleibt
        beim Umbenennen gleich), ersatzweise sein Name."""
        for item in self.frames:
            if item.name == frame and item.peer:
                return item.peer
        return frame

    def _sync_folder(self) -> None:
        """Ordner wählen und nur Bilder in die Liste übernehmen, die laut
        Sende-Protokoll noch nicht an den gewählten Rahmen gingen."""
        if self._refuse_if_busy():
            return
        frame = self._selected_frame()
        if not frame:
            messagebox.showinfo(
                "Kein Rahmen",
                "Bitte zuerst einen Rahmen koppeln (Reiter „Einrichten“).",
                parent=self,
            )
            self._show_tab(1)
            return
        folder = filedialog.askdirectory(
            parent=self, title="Ordner mit dem Rahmen abgleichen",
            initialdir=self.settings["last_dir"] or None,
        )
        if not folder:
            return
        self.settings["last_dir"] = folder
        key = self._history_key(frame)
        if not self.history.reload():
            self._log("Das Sende-Protokoll sent.json ist nicht lesbar – bereits Gesendetes wird "
                      "evtl. nicht erkannt. Eine beschädigte Datei wird vor dem nächsten "
                      "Speichern als sent.defekt-….json aufgehoben.")

        # Ohne bisheriges Protokoll lässt sich nicht erkennen, was schon auf dem
        # Rahmen ist (der Rahmen liefert keine Dateinamen oder Prüfsummen).
        mark_all = False
        if self.history.count(key) == 0:
            answer = messagebox.askyesnocancel(
                "Noch kein Sende-Protokoll",
                f"Für „{frame}“ gibt es noch kein Sende-Protokoll.\n\n"
                "Sind die Bilder aus diesem Ordner bereits auf dem Rahmen "
                "(früher ohne Protokoll gesendet)?\n\n"
                "Ja – alle als bereits gesendet merken, nichts senden.\n"
                "Nein – alle als neu behandeln und zum Senden vormerken.",
                parent=self,
            )
            if answer is None:
                return
            mark_all = bool(answer)

        self._begin_exclusive()
        self.progress.configure(value=0)
        self._post("status", "Ordner wird durchsucht …")
        self._post("log", f"— Abgleich: {folder} ↔ „{frame}“ —")
        stop = self._cancel_event.is_set
        listed = {str(f).lower() for f in self.files}

        def work() -> None:
            new: list[Path] = []
            present: list = []  # (Fingerabdruck, Name) der zu merkenden Bilder
            known = duplicates = failed = 0
            try:
                found = collect_files([folder], stop=stop)
                files = [f for f in found if not is_video(f)]
                if len(found) > len(files):
                    self._post("log", f"  {len(found) - len(files)} Video(s) nicht berücksichtigt (nur Fotos).")
                total = len(files)
                self._post("call", lambda: self.progress.configure(maximum=max(total, 1)))
                seen_sha: set[str] = set()
                seen_images: list[tuple[int, str]] = []  # (Bild-Hash, Dateiname)
                for done, file in enumerate(files, 1):
                    if stop():
                        raise Cancelled()
                    try:
                        fp = self.history.fingerprint(file)
                    except OSError:
                        failed += 1
                        continue
                    # Doppelt im Ordner selbst: gleiche Datei oder gleiches Motiv.
                    twin = None
                    if fp.sha in seen_sha:
                        twin = ""
                    elif fp.phash is not None:
                        for other, name in seen_images:
                            if (other ^ fp.phash).bit_count() <= SIMILAR_BITS:
                                twin = name
                                break
                    match = None
                    if twin is None and not mark_all:
                        match = self.history.find(key, fp)
                    if twin is None and match is None:
                        # Nur mit übernommenen Bildern vergleichen: sonst reicht
                        # die Ähnlichkeit von einem übersprungenen zum nächsten.
                        seen_sha.add(fp.sha)
                        if fp.phash is not None:
                            seen_images.append((fp.phash, file.name))

                    if twin is not None:
                        duplicates += 1
                        if twin:
                            self._post("log", f"  ähnlich im Ordner: {file.name} ≈ {twin} (übersprungen)")
                    elif mark_all:
                        present.append((fp, file.name))
                        known += 1
                    elif match is not None:
                        known += 1
                        if not match.exact:
                            self._post(
                                "log",
                                f"  ähnlich: {file.name} ≈ bereits gesendetes "
                                f"{match.name} (übersprungen)",
                            )
                    elif str(file).lower() not in listed:
                        new.append(file)
                    if done % 10 == 0 or done == total:
                        self._post("progress", done)
                        self._post("status", f"Abgleich: {done} von {total} Dateien geprüft …")
                # Erst jetzt merken: nach einem Abbruch wäre das Protokoll nur
                # halb gefüllt, und die Frage käme beim nächsten Mal nicht mehr.
                for fp, name in present:
                    self.history.mark_sent(key, fp, name)
            except Cancelled:
                self._post("call", lambda: self._sync_done(None, 0, 0, 0, False))
                return
            finally:
                if not self.history.save():
                    self._post("log", _HISTORY_WARNING)
            result = (new, known, duplicates, failed, mark_all)
            self._post("call", lambda: self._sync_done(*result))

        self._background(work)

    def _sync_done(self, new, known: int, duplicates: int, failed: int, marked: bool) -> None:
        self._set_busy(False)
        if new is None:
            self._post("status", "Abgleich abgebrochen.")
            self._log("✖ Abgleich abgebrochen.")
            return
        listed = {str(f).lower() for f in self.files}  # evtl. inzwischen ergänzt
        self.files += [file for file in new if str(file).lower() not in listed]
        self._refresh_files_summary()
        parts = []
        if marked:
            parts.append(f"{known} als bereits gesendet gemerkt")
        else:
            parts.append(f"{len(new)} neu")
            parts.append(f"{known} schon auf dem Rahmen")
        if duplicates:
            parts.append(f"{duplicates} doppelt im Ordner")
        if failed:
            parts.append(f"{failed} nicht lesbar")
        summary = ", ".join(parts)
        self._log(f"Abgleich: {summary}.")
        if new:
            self._post("status", f"Abgleich: {len(new)} neue Datei(en) vorgemerkt – „Fotos senden“ drücken.")
        else:
            self._post("status", f"Abgleich: nichts Neues ({summary}).")

    def _add_paths(self, paths) -> None:
        skipped: list[Path] = []
        if not any(Path(path).is_dir() for path in paths):
            self._paths_found(collect_files(paths, skipped), skipped)
            return
        # Ein großer Ordner oder ein Netzlaufwerk darf das Fenster nicht
        # einfrieren. Läuft auch neben einer Übertragung her, deshalb fängt
        # work() alle Fehler selbst ab.
        self._post("status", "Ordner wird durchsucht …")

        def work() -> None:
            try:
                found = collect_files(paths, skipped, stop=self._closing.is_set)
            except Cancelled:
                return
            except Exception as exc:
                self._post("log", f"✖ Ordner nicht lesbar: {exc}")
                self._post("status", "Ordner nicht lesbar – siehe Protokoll.")
                return
            self._post("call", lambda: self._paths_found(found, skipped))

        self._background(work)

    def _paths_found(self, new_files: list[Path], skipped: list[Path]) -> None:
        if skipped:
            names = ", ".join(p.name for p in skipped[:5]) + (" …" if len(skipped) > 5 else "")
            self._log(f"Nicht übernommen (kein unterstütztes Bild-/Videoformat): {names}")
            messagebox.showwarning(
                "Nicht übernommen",
                f"{len(skipped)} Datei(en) sind keine unterstützten Bilder oder Videos "
                f"und wurden nicht übernommen:\n\n{names}",
                parent=self,
            )
        if not new_files:
            self._post("status", "Keine Datei hinzugefügt.")
            if not skipped:
                messagebox.showinfo(
                    "Keine Bilder gefunden",
                    "In der Auswahl waren keine unterstützten Bild- oder Videodateien.",
                    parent=self,
                )
            return
        existing = {str(f).lower() for f in self.files}
        added = 0
        for file in new_files:
            if str(file).lower() in existing:
                continue
            self.files.append(file)
            existing.add(str(file).lower())
            added += 1
        self._refresh_files_summary()
        self._post("status", f"{added} Datei(en) hinzugefügt.")

    def _refresh_files_summary(self) -> None:
        self.file_list.delete(0, "end")
        total = 0
        for index, file in enumerate(self.files, 1):
            try:
                size = file.stat().st_size
            except OSError:
                size = 0
            total += size
            self.file_list.insert("end", f"{index:>3}.  {file.name}    ({human_size(size)})")
        if self.files:
            self.files_summary.configure(text=f"{len(self.files)} Datei(en) · {human_size(total)}")
        else:
            self.files_summary.configure(text="Keine Bilder")

    def _remove_selected(self) -> None:
        selection = sorted(self.file_list.curselection(), reverse=True)
        for index in selection:
            if 0 <= index < len(self.files):
                del self.files[index]
        self._refresh_files_summary()

    def _clear_files(self) -> None:
        self.files.clear()
        self._refresh_files_summary()

    def _preview_selected(self) -> None:
        selection = self.file_list.curselection()
        if not selection:
            return
        index = selection[0]
        if 0 <= index < len(self.files):
            file = self.files[index]
            # Nur Bilder/Videos öffnen – nie etwas, das Windows ausführen würde.
            if not is_supported(file) or not file.is_file():
                return
            try:
                import os

                os.startfile(file)  # type: ignore[attr-defined]
            except OSError:
                pass

    def _update_option_state(self) -> None:
        enabled = bool(self.optimize_var.get())
        self.max_side_spin.configure(state="normal" if enabled else "disabled")

    def _on_max_side(self) -> None:
        """Übernimmt eine Eingabe im Größenfeld. 0 (oder leer) heißt automatisch:
        die Größe folgt dem Bildschirm des gewählten Rahmens."""
        text = self.max_side_var.get().strip()
        if text != self._max_side_shown:  # sonst hat es das Programm eingetragen
            try:
                self.settings["max_side"] = _side(int(float(text or 0)))
            except (ValueError, OverflowError):
                pass  # keine Zahl: bisherigen Wert wieder anzeigen
        self._show_max_side()

    def _refresh_max_side(self) -> None:
        """Zeigt nach einer Antwort des Rahmens die passende Größe. Steht der
        Cursor im Feld, bleibt es unberührt: eine halb getippte Zahl darf weder
        übernommen noch ergänzt werden. Das Verlassen des Felds holt es nach."""
        if str(self.tk.call("focus")) != str(self.max_side_spin):
            self._on_max_side()

    def _show_max_side(self) -> None:
        value = int(self.settings["max_side"] or 0) or self._frame_side()
        self._max_side_shown = str(value)
        self.max_side_var.set(self._max_side_shown)

    def _frame_side(self) -> int:
        """Lange Kante des gewählten Rahmens, 0 = unbekannt."""
        info = self.frame_info
        return max(info.width, info.height) if info and info.width else 0

    def _target_side(self) -> int | None:
        """Lange Kante, auf die Bilder verkleinert werden (None = gar nicht)."""
        if not self.optimize_var.get():
            return None
        self._on_max_side()
        return int(self.settings["max_side"] or 0) or self._frame_side() or 1920

    # -- Senden --------------------------------------------------------

    def _sendable(self, prepared: list[Prepared], skipped: list[str]) -> list[Prepared]:
        """(Worker) Lässt Dateien aus, die sich nicht übertragen lassen. Fotos,
        aus denen sich persönliche Daten nicht entfernen ließen, gehen nur nach
        Rückfrage hinaus. ``skipped`` erhält je Datei „Name: Grund“."""
        unclean = [item for item in prepared if item.unclean]
        allowed = bool(unclean) and self._ask(lambda: self._confirm_unclean(unclean))
        items = []
        for item in prepared:
            if item.error:
                skipped.append(f"{item.source.name}: {item.error}")
            elif item.unclean and not allowed:
                skipped.append(
                    f"{item.source.name}: Standort/persönliche Daten nicht entfernbar – {item.note}"
                )
            else:
                items.append(item)
        return items

    def _without_unsure(
        self, items: list[Prepared], prints: dict, key: str, skipped: list[str],
        arrived: list[Path],
    ) -> list[Prepared]:
        """(Worker) Fotos, bei denen die Übertragung zuletzt abriss, können schon
        am Rahmen sein: nur nach Rückfrage noch einmal senden, und dann zuletzt –
        liegt der Abriss am Foto selbst, kommen so wenigstens die übrigen an.
        Was laut Benutzer dort ist, gilt als gesendet und steht dann in ``arrived``."""
        unsure = [
            item for item in items
            if prints.get(item.source) is not None and self.history.is_unsure(key, prints[item.source])
        ]
        if not unsure:
            return items
        rest = [item for item in items if item not in unsure]
        answer = self._ask(lambda: self._confirm_unsure([item.source.name for item in unsure]))
        if answer == _AGAIN:
            return rest + unsure
        if answer == _ARRIVED:
            for item in unsure:
                self.history.mark_sent(key, prints[item.source], item.source.name)
                arrived.append(item.source)
            return rest
        skipped += [f"{item.source.name}: evtl. schon auf dem Rahmen" for item in unsure]
        return rest

    def _confirm_unsure(self, names: list[str]) -> int:
        """Antwort: _ARRIVED, _AGAIN oder _LEAVE_OUT. Eigene Beschriftungen, weil
        „Ja/Nein/Abbrechen“ hier leicht falsch verstanden wird."""
        text = (
            f"Bei {len(names)} Datei(en) blieb zuletzt die Bestätigung aus, dass sie "
            f"vollständig angekommen sind:\n\n{_bullets(names)}\n\n"
            "Bitte auf dem Rahmen nachsehen: Schon da?"
        )
        if len(names) > 1:
            text += "\nDie Antwort gilt für alle genannten Dateien."
        dialog = SimpleDialog(
            self, title="Evtl. schon auf dem Rahmen", text=text,
            buttons=["Ja, schon da", "Nein, noch einmal übertragen", "Weiß nicht, jetzt auslassen"],
            default=_LEAVE_OUT, cancel=_LEAVE_OUT,
        )
        try:
            return dialog.go()
        except tk.TclError:  # das Programm wurde inzwischen geschlossen
            return _LEAVE_OUT

    def _confirm_unclean(self, items: list[Prepared]) -> bool:
        names = _bullets([item.source.name for item in items])
        return messagebox.askyesno(
            "Standort nicht entfernbar",
            f"{len(items)} Bild(er) ließen sich nicht verarbeiten:\n\n{names}\n\n"
            "Darin können Standort und persönliche Daten stehen.\n"
            "Trotzdem im Original übertragen? „Nein“ lässt sie aus.",
            icon="warning", default="no", parent=self,
        )

    def _start_send(self) -> None:
        if self.busy:
            return
        if not self.engine.available:
            messagebox.showerror("Engine fehlt", "unframeo.exe wurde nicht gefunden.", parent=self)
            return
        frame = self._selected_frame()
        if not frame:
            messagebox.showinfo(
                "Kein Rahmen",
                "Bitte zuerst einen Rahmen koppeln (Reiter „Einrichten“).",
                parent=self,
            )
            self._show_tab(1)
            return
        if not self.files:
            messagebox.showinfo("Keine Bilder", "Bitte zuerst Bilder hinzufügen.", parent=self)
            return

        files = [f for f in self.files if not is_video(f)]
        videos = len(self.files) - len(files)
        if videos:
            self._log(
                f"{videos} Video(s) übersprungen – übers Netzwerk werden nur Fotos "
                "gesendet (Videos ggf. über den Reiter „USB-Kabel“)."
            )
        if not files:
            messagebox.showinfo(
                "Keine Fotos",
                "Die Liste enthält nur Videos. Übers Netzwerk werden nur Fotos gesendet; "
                "Videos lassen sich über den Reiter „USB-Kabel“ übertragen.",
                parent=self,
            )
            return
        caption = self.caption_var.get()
        fit = bool(self.fit_var.get())
        quality = int(self.settings["quality"])
        max_side = self._target_side()

        self.settings["frame"] = frame
        self.settings["caption"] = caption
        self.settings["fit"] = fit
        self.settings["optimize"] = max_side is not None

        self._begin_exclusive()
        total = len(files)
        self.progress.configure(maximum=total, value=0)
        self._post("status", f"Bilder werden vorbereitet: 0 von {total} …")
        self._post("footer", "Übertragung läuft …")
        stop = self._cancel_event.is_set

        history_key = self._history_key(frame)

        def work() -> None:
            area = None
            prints: dict = {}  # Fingerabdruck je Quelldatei (oder None)
            items: list[Prepared] = []
            skipped: list[str] = []
            arrived: list[Path] = []
            progress = eng.SendProgress(total=total)
            error = None
            try:
                area = WorkArea()
                self._post("log", f"— Sende {total} Datei(en) an „{frame}“ —")
                self._post("log", f"Schritt 1/2: {total} Datei(en) vorbereiten …")

                def on_item(done: int, item: Prepared) -> None:
                    try:
                        prints[item.source] = self.history.fingerprint(item.source)
                    except OSError:
                        prints[item.source] = None
                    if item.path != item.source:
                        self._post(
                            "log",
                            f"  {item.source.name}: {human_size(item.bytes_in)} → "
                            f"{item.size_text} ({item.note})",
                        )
                    else:
                        self._post(
                            "log", f"  {item.source.name}: {item.error or item.note or 'unverändert'}"
                        )
                    self._post("progress", done)
                    self._post("status", f"Bilder werden vorbereitet: {done} von {total} …")

                prepared = area.prepare(
                    files, max_side=max_side, quality=quality, stop=stop, on_item=on_item
                )
                items = self._sendable(prepared, skipped)
                items = self._without_unsure(items, prints, history_key, skipped, arrived)
                if not items and (skipped or not arrived):
                    raise eng.EngineError("Es wurde nichts gesendet.")
                volume = sum(item.bytes_out for item in items)
                self._post(
                    "log",
                    f"Schritt 2/2: {len(items)} Datei(en), {human_size(volume)} "
                    f"an „{frame}“ übertragen …",
                )
                self._post("progress", 0)
                self._post("status", f"Verbinde mit „{frame}“ …")

                progress.total = len(items)
                recorded = 0

                def on_line(line: str) -> None:
                    nonlocal recorded
                    self._post("log", line)
                    # Jede bestätigte Datei sofort im Sende-Protokoll vermerken,
                    # damit auch ein abgebrochener Durchgang nichts doppelt
                    # sendet. In die Datei schreibt es autosave alle paar Sekunden.
                    while recorded < len(progress.ids):
                        source = items[progress.indices[recorded]].source
                        fp = prints.get(source)
                        if fp is not None:
                            self.history.mark_sent(
                                history_key, fp, source.name, progress.ids[recorded]
                            )
                        recorded += 1
                    if progress.sent:
                        self._post("progress", progress.sent)
                        self._post(
                            "status",
                            f"{progress.sent} von {progress.total} gesendet …",
                        )

                with self.history.autosave(_AUTOSAVE_SECONDS):
                    self.engine.send(
                        [item.path for item in items],
                        frame=frame,
                        caption=caption,
                        fit=fit,
                        progress=progress,
                        on_line=on_line,
                    )
            except Cancelled:
                error = "Abgebrochen."
            except eng.EngineError as exc:
                error = str(exc)
            except Exception as exc:  # pragma: no cover - unerwartete Fehler
                error = f"Unerwarteter Fehler:\n{exc}"
            finally:
                if area is not None:
                    area.cleanup()
            for index, reason in progress.failed:
                skipped.append(f"{items[index].source.name}: {_one_line(reason)}")
            unsure = [items[index].source for index in progress.unsure]
            for source in unsure:
                if prints.get(source) is not None:
                    self.history.mark_unsure(history_key, prints[source], source.name)
            sent = [items[index].source for index in progress.indices]
            # Ob das Protokoll gespeichert werden kann, ändert nichts daran, was
            # am Rahmen angekommen ist.
            saved = self.history.save()
            names = [source.name for source in unsure]
            self._post(
                "call", lambda: self._finish_send(sent, skipped, error, names, saved, arrived)
            )

        self._background(work)

    def _finish_send(
        self, sent: list[Path], skipped: list[str], error: str | None,
        unsure: list[str], saved: bool, arrived: list[Path],
    ) -> None:
        """Bestätigte Fotos (und laut Benutzer schon vorhandene) verlassen die
        Liste: ein erneutes „Fotos senden“ überträgt nur, was noch fehlt."""
        self._set_busy(False)
        done = {*sent, *arrived}
        if done:
            self.files[:] = [f for f in self.files if f not in done]
            self._refresh_files_summary()
        for file in arrived:
            self._log(f"  schon auf dem Rahmen, als gesendet gemerkt: {file.name}")
        for line in skipped:
            self._log(f"  nicht gesendet: {line}")
        for name in unsure:
            self._log(f"  unsicher, evtl. schon auf dem Rahmen: {name}")
        details = ""
        if arrived:
            details += f"\n\n{len(arrived)} Datei(en) waren schon da und gelten jetzt als gesendet."
        if unsure:
            details += (
                f"\n\nOffen ist, ob angekommen:\n{_bullets(unsure)}\n"
                "Hier riss die Übertragung ab, bevor der Rahmen den Empfang bestätigt hat. "
                "Beim nächsten Senden fragt das Programm nach und schickt zuerst die übrigen Fotos."
            )
        if skipped:
            details += f"\n\n{len(skipped)} Datei(en) wurden nicht gesendet:\n{_bullets(skipped)}"
        if not saved:
            self._log(_HISTORY_WARNING)
            details += "\n\n" + _HISTORY_WARNING

        count = len(sent)
        if error is None:
            self._post("status", f"Fertig: {count} Datei(en) gesendet.")
            self._post("footer", f"{count} Datei(en) erfolgreich übertragen.")
            self._log("✔ Übertragung abgeschlossen.")
            problems = unsure or skipped or not saved
            show = messagebox.showwarning if problems else messagebox.showinfo
            title, text = "Gesendet", (
                f"{count} Datei(en) wurden an den Rahmen übertragen.\n\n"
                "Der Rahmen zeigt neue Fotos je nach Einstellung sofort oder "
                "beim nächsten Wechsel an."
            )
            if not count:
                title, text = "Nichts mehr zu senden", "Es war nichts mehr zu übertragen."
            show(title, text + details, parent=self)
        else:
            if count:
                error += (
                    f"\n\n{count} Datei(en) sind schon auf dem Rahmen und wurden aus der "
                    "Liste genommen. „Fotos senden“ überträgt nur noch den Rest."
                )
            self._post("status", "Übertragung fehlgeschlagen.")
            self._post("footer", "Übertragung fehlgeschlagen.")
            self._log("✖ " + error)
            messagebox.showerror("Übertragung fehlgeschlagen", error + details, parent=self)

    def _cancel(self) -> None:
        self._cancel_event.set()
        self.engine.cancel()
        self._post("status", "Wird abgebrochen …")

    # -- Koppeln -------------------------------------------------------

    def _start_pair(self) -> None:
        if self.busy:
            return
        code = self.code_var.get().strip().replace(" ", "")
        if not code:
            messagebox.showinfo(
                "Code fehlt",
                "Bitte den Code eingeben, den der Rahmen nach Tippen auf "
                "„Freund hinzufügen“ anzeigt.",
                parent=self,
            )
            return
        name = self.name_var.get().strip()
        typed = name != self._name_filled
        known = bool(self.frames)

        self._begin_exclusive()
        self._post("status", "Koppeln … der Rahmen muss eingeschaltet und online sein.")
        self._post("log", f"— Koppeln mit Code {code} —")
        self._show_tab(1)

        def work() -> None:
            try:
                # Der Name gilt für alle Rahmen: außer bei der ersten Kopplung
                # nur ändern, wenn der Benutzer ihn geändert hat.
                keep = not typed and (known or self._has_sender_name())
                output = self.engine.pair(code, "" if keep else name)
            except eng.EngineError as exc:
                self._post("call", lambda m=str(exc): self._pair_failed(m))
                return
            for line in output.splitlines():
                self._post("log", line)
            self._post("call", self._pair_done)

        self._background(work)

    def _has_sender_name(self) -> bool:
        """(Worker) Hat der Benutzer schon einen Absendernamen gewählt, obwohl die
        Rahmenliste leer aussieht (alle entfernt, noch nicht geladen, Fehler beim
        Laden)? Im Zweifel ja – ein gewählter Name darf nicht verloren gehen."""
        if not self.engine.config.exists():
            return False
        try:
            return bool(self.engine.client_name(saved_only=True))
        except eng.EngineError:
            return True

    def _pair_done(self) -> None:
        self._set_busy(False)
        self.code_var.set("")
        self._post("status", "Rahmen gekoppelt.")
        self._refresh_frames()
        messagebox.showinfo(
            "Gekoppelt",
            "Der Rahmen ist jetzt mit diesem PC verbunden.\n\n"
            "Ab sofort lassen sich Fotos im Reiter „Senden“ übertragen – "
            "auch wenn der Rahmen woanders steht.",
            parent=self,
        )

    def _pair_failed(self, message: str) -> None:
        self._set_busy(False)
        self._post("status", "Koppeln fehlgeschlagen.")
        self._post("log", "✖ " + message)
        messagebox.showerror("Koppeln fehlgeschlagen", message, parent=self)

    def _start_discover(self) -> None:
        if self.busy:
            return
        self.discover_hint.configure(text="suche …")
        self.discover_list.delete(0, "end")

        def work() -> None:
            try:
                found = self.engine.discover(4)
            except eng.EngineError as exc:
                self._post("call", lambda m=str(exc): self._discover_failed(m))
                return
            self._post("call", lambda: self._discover_done(found))

        self._background(work)

    def _discover_done(self, found: list[eng.Discovery]) -> None:
        self.discover_list.delete(0, "end")
        if not found:
            self.discover_hint.configure(
                text="Kein Rahmen gefunden – bitte WLAN und Standby prüfen."
            )
            return
        self.discover_hint.configure(text=f"{len(found)} Gerät(e) gefunden.")
        for device in found:
            self.discover_list.insert(
                "end", f"{device.endpoint}   ·   {device.advertised}   ·   {device.paired_as}"
            )

    def _discover_failed(self, message: str) -> None:
        self.discover_hint.configure(text=_one_line(message))
        self._log("✖ Netzwerksuche: " + message)

    def _on_paired_select(self) -> None:
        if self._refuse_if_busy():
            return
        selection = self.paired_list.curselection()
        if not selection:
            return
        index = selection[0]
        if 0 <= index < len(self.frames):
            self.frame_var.set(self.frames[index].name)
            self._on_frame_changed()

    def _ask_permission(self, kind: str) -> None:
        if self.busy:
            return
        frame = self._selected_frame()
        if not frame:
            messagebox.showinfo("Kein Rahmen", "Bitte zuerst einen Rahmen auswählen.", parent=self)
            return
        self._begin_exclusive()
        what ="Fotos ansehen" if kind == "view" else "Fotos verwalten"
        self._post("status", f"Anfrage an den Rahmen gesendet – bitte am Rahmen bestätigen ({what}).")

        def work() -> None:
            try:
                output = self.engine.request_permission(kind, frame)
            except eng.EngineError as exc:
                self._post("call", lambda m=str(exc): self._permission_done(False, m))
                return
            self._post("call", lambda: self._permission_done(True, output))

        self._background(work)

    def _permission_done(self, ok: bool, message: str) -> None:
        self._set_busy(False)
        if ok:
            self._post("log", message)
            messagebox.showinfo("Freigabe", message, parent=self)
            self._test_connection()
        else:
            messagebox.showwarning("Freigabe", message, parent=self)

    def _forget_frame(self) -> None:
        if self._refuse_if_busy():
            return
        frame = self._selected_frame()
        if not frame:
            return
        if not messagebox.askyesno(
            "Rahmen entfernen",
            f"Kopplung mit „{frame}“ auf diesem PC entfernen?\n\n"
            "Der Rahmen muss danach erneut gekoppelt werden (neuer Code am Rahmen).",
            parent=self,
        ):
            return
        self._begin_exclusive(cancellable=False)

        def work() -> None:
            try:
                self.engine.forget(frame)
            except eng.EngineError as exc:
                self._post("call", lambda m=str(exc): self._forget_done(m))
                return
            self._post("call", lambda: self._forget_done(None))

        self._background(work)

    def _forget_done(self, error: str | None) -> None:
        self._set_busy(False)
        if error:
            messagebox.showerror("Entfernen", error, parent=self)
            return
        self._refresh_frames()

    def _open_config_folder(self) -> None:
        folder = self.engine.config.parent
        folder.mkdir(parents=True, exist_ok=True)
        try:
            import os

            os.startfile(folder)  # type: ignore[attr-defined]
        except OSError:
            pass

    # -- USB -----------------------------------------------------------

    def _find_devices(self) -> None:
        if self._refuse_if_busy():
            return
        self.usb_hint.configure(text="suche …")

        def work() -> None:
            try:
                devices = usbdcim.find_devices()
            except Exception as exc:
                self._post("call", lambda m=str(exc): self._usb_failed(m))
                return
            self._post("call", lambda: self._usb_found(devices))

        self._background(work)

    def _usb_found(self, devices: list[usbdcim.UsbDevice]) -> None:
        self.devices = devices
        with_dcim = [d for d in devices if d.has_dcim]
        self.usb_combo.configure(values=[f"{d.name}  ({d.dcim_path})" for d in with_dcim])
        if with_dcim:
            self.usb_combo.current(0)
            self.usb_copy_btn.configure(state="normal")
            self.usb_hint.configure(text=f"{len(with_dcim)} Gerät(e) mit DCIM-Ordner gefunden.")
        elif devices:
            self.usb_combo.configure(values=[])
            self.usb_copy_btn.configure(state="disabled")
            self.usb_hint.configure(
                text="Gerät gefunden, aber kein DCIM-Ordner – bitte am Rahmen "
                "„Von Computer übertragen“ einschalten."
            )
        else:
            self.usb_combo.configure(values=[])
            self.usb_copy_btn.configure(state="disabled")
            self.usb_hint.configure(
                text="Kein Gerät gefunden. Kabel, USB-Modus am Rahmen und ggf. "
                "den Geräte-Manager prüfen."
            )

    def _usb_failed(self, message: str) -> None:
        self.usb_hint.configure(text=_one_line(message))
        self._usb_log_line("✖ " + message)

    def _current_device(self) -> usbdcim.UsbDevice | None:
        with_dcim = [d for d in self.devices if d.has_dcim]
        index = self.usb_combo.current()
        if 0 <= index < len(with_dcim):
            return with_dcim[index]
        return None

    def _usb_copy(self) -> None:
        if self._refuse_if_busy():
            return
        device = self._current_device()
        if not device:
            messagebox.showinfo(
                "Kein Gerät", "Bitte zuerst nach dem angeschlossenen Rahmen suchen.", parent=self
            )
            return
        if not self.files:
            messagebox.showinfo(
                "Keine Bilder",
                "Bitte im Reiter „Senden“ Bilder auswählen – diese werden dann kopiert.",
                parent=self,
            )
            return

        target = device.dcim_path
        files = list(self.files)
        unsure = [f for f in files if (target, f) in self._usb_unsure]
        answer = self._confirm_unsure([f.name for f in unsure]) if unsure else _AGAIN
        if answer != _AGAIN:
            files = [f for f in files if f not in unsure]
            if answer == _ARRIVED:
                self._usb_unsure -= {(target, f) for f in unsure}
                self.files[:] = [f for f in self.files if f not in unsure]
                self._refresh_files_summary()
                for file in unsure:
                    self._usb_log_line(f"  schon auf dem Rahmen: {file.name}")
            if not files:
                self.usb_hint.configure(text="Es wurde nichts kopiert.")
                return
        quality = int(self.settings["quality"])
        max_side = self._target_side()

        self._begin_exclusive()
        self._usb_log_line(f"— Kopiere {len(files)} Datei(en) nach {device.name} —")
        self.usb_hint.configure(text="Bilder werden vorbereitet …")
        stop = self._cancel_event.is_set

        def work() -> None:
            area = None
            skipped: list[str] = []
            items: list[Prepared] = []
            progress = usbdcim.CopyProgress()
            copied: list[Path] | None = None
            error = None

            def on_line(line: str) -> None:
                if line.startswith("WAIT\t"):
                    seconds = line.split("\t")[-1]
                    note = f" – seit {seconds} s kein Fortschritt" if int(seconds) >= 10 else ""
                else:
                    self._post("usb_log", "  " + line)
                    note = ""
                text = f"{len(progress.copied)} von {len(items)} Datei(en) bestätigt{note} …"
                self._post("call", lambda: self.usb_hint.configure(text=text))

            try:
                area = WorkArea()
                prepared = area.prepare(files, max_side=max_side, quality=quality, stop=stop)
                items = self._sendable(prepared, skipped)
                for item in items:
                    self._post(
                        "usb_log",
                        f"  {item.source.name}: {item.size_text} ({item.note or 'unverändert'})",
                    )
                for item in items:
                    if item.path != item.source:
                        self._post("usb_log", f"  → {item.path.name}")

                copied = usbdcim.copy_files(
                    target, [item.path for item in items], on_line=on_line,
                    stop=stop, progress=progress,
                )
            except Cancelled:
                error = "Abgebrochen."
            except Exception as exc:
                error = str(exc) or exc.__class__.__name__
            finally:
                if area is not None:
                    area.cleanup()
            if copied is None:  # vorzeitig beendet: es zählt, was schon bestätigt ist
                copied = [items[index].path for index in progress.copied]
            arrived = set(copied)
            done = [item.source for item in items if item.path in arrived]
            doubtful = [items[index].source for index in progress.unsure]
            self._post("call", lambda: self._usb_done(target, len(files), done, doubtful, skipped, error))

        self._background(work)

    def _usb_done(
        self, target: str, total: int, copied: list[Path], unsure: list[Path],
        skipped: list[str], error: str | None,
    ) -> None:
        """Bestätigte Dateien verlassen die Liste: ein erneutes Kopieren
        überträgt nur, was noch fehlt."""
        self._set_busy(False)
        self._usb_unsure -= {(target, file) for file in copied}
        self._usb_unsure |= {(target, file) for file in unsure}
        if copied:
            done = set(copied)
            self.files[:] = [f for f in self.files if f not in done]
            self._refresh_files_summary()

        for name in (file.name for file in unsure):
            self._usb_log_line(f"  unsicher, evtl. schon auf dem Rahmen: {name}")
        for line in skipped:
            self._usb_log_line(f"  ausgelassen: {line}")
        if error:
            self._usb_log_line("✖ " + error)
        summary = f"{len(copied)} von {total} Datei(en) im DCIM-Ordner bestätigt."
        self._usb_log_line(("✔ " if len(copied) == total else "") + summary)
        self.usb_hint.configure(text=summary)
        self.status.configure(text=f"USB: {len(copied)}/{total} kopiert.")

        parts = [error] if error else []
        parts.append(
            f"{len(copied)} Datei(en) wurden in den DCIM-Ordner kopiert"
            + (" und aus der Liste genommen." if copied else ".")
        )
        if copied:
            parts.append(
                "Der Rahmen importiert sie automatisch. Bitte das Kabel erst trennen, "
                "wenn der Rahmen fertig ist."
            )
        if unsure:
            parts.append(
                f"Unsicher, evtl. unvollständig:\n{_bullets([file.name for file in unsure])}\n"
                "Diese Dateien können im DCIM-Ordner liegen, das Gerät hat aber nicht bestätigt, "
                "dass sie vollständig sind. Bitte am Rahmen oder im Explorer nachsehen und "
                "Unvollständiges dort löschen."
            )
        failed = total - len(copied) - len(unsure) - len(skipped)
        if failed > 0:
            # Kein Rat, von Hand zu kopieren: die Originale enthalten den Standort noch.
            parts.append(
                f"{failed} Datei(en) wurden nicht kopiert und stehen weiter in der Liste. "
                "„Bilder in DCIM kopieren“ versucht es noch einmal."
            )
        if skipped:
            parts.append(f"{len(skipped)} Datei(en) wurden ausgelassen:\n{_bullets(skipped)}")
        text = "\n\n".join(parts)
        if error and error != "Abgebrochen.":
            messagebox.showerror("Kopieren fehlgeschlagen", text, parent=self)
        elif len(copied) == total:
            messagebox.showinfo("Kopiert", text, parent=self)
        else:
            title = "Abgebrochen" if error else "Teilweise kopiert"
            messagebox.showwarning(title, text, parent=self)

    def _usb_open(self) -> None:
        device = self._current_device()
        if not device:
            messagebox.showinfo(
                "Kein Gerät", "Bitte zuerst nach dem angeschlossenen Rahmen suchen.", parent=self
            )
            return
        usbdcim.open_in_explorer(device.dcim_path)

    # -- Schließen -----------------------------------------------------

    def _on_close(self) -> None:
        """Fenster schließen: während einer Übertragung erst nach Rückfrage."""
        if self.busy and not messagebox.askyesno(
            "Vorgang läuft noch",
            "Es läuft noch ein Vorgang, zum Beispiel eine Übertragung.\n\n"
            "Trotzdem abbrechen und schließen? Dabei kann auf dem Rahmen eine "
            "unvollständige Datei zurückbleiben.",
            icon="warning", default="no", parent=self,
        ):
            return
        self.destroy()

    def destroy(self) -> None:
        self._closing.set()
        for attr in ("_poll_id", "_startup_id"):
            job = getattr(self, attr, None)
            if job:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
                setattr(self, attr, None)
        alive = [t for t in self._workers if t.is_alive()]
        if alive:
            self._cancel_event.set()
            self.engine.cancel()
            self.withdraw()  # ist schon zu, auch wenn das Aufräumen noch dauert
            # Eine USB-Kopie, die nicht reagiert, wird erst nach _STOP_SECONDS
            # beendet; danach räumt der Worker noch seine Kopien weg.
            deadline = time.monotonic() + 3 + (usbdcim._STOP_SECONDS if self.busy else 0)
            for worker in alive:
                worker.join(timeout=max(0.0, deadline - time.monotonic()))
        self.history.save()  # falls die Datei beim letzten Mal gesperrt war
        self._on_max_side()
        self.settings.save()
        super().destroy()


def main() -> None:
    if imageprep.Image is None:
        # Ohne Pillow ließen sich Standort und persönliche Daten nicht entfernen.
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "Pillow fehlt",
            "Das Python-Paket „pillow“ ist nicht installiert. Ohne es lassen sich Fotos "
            "weder verkleinern noch von Standortdaten befreien.\n\n"
            "Bitte ausführen: python -m pip install -r requirements.txt",
            parent=root,
        )
        root.destroy()
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
    except Exception:
        pass
    try:
        import ctypes

        # Eigene App-Kennung: sonst ordnet Windows das Fenster beim Start aus
        # dem Quelltext pythonw.exe zu und zeigt in der Taskleiste das
        # Python-Symbol statt des Fenster-Icons.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(  # type: ignore[attr-defined]
            "FrameoUploader.App"
        )
    except Exception:
        pass

    app = App()
    app.protocol("WM_DELETE_WINDOW", app._on_close)
    app.mainloop()
