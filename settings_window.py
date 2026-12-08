"""
Pre-flight Settings window, shown by main.py before the main app window
opens. It holds what is fixed while the main window is open:

  1. The device inventory: which devices.json lists the routers and
     jumphosts.
  2. Which optional tabs to show (see tab_registry.py) -- Log and Cisco IOS
     VRF Preview are always shown and aren't listed here.

Whether to read a live device or a saved config file is chosen in the main
window's Source panel, which remembers the choice for next time.

Clicking Launch saves these to settings.json and closes the window; main.py
then reads self.settings / self.launched to decide what to do next.
"""
import tkinter as tk
from tkinter import ttk, filedialog

from settings import load_settings, update_settings
from tab_registry import TAB_REGISTRY, TAB_ORDER


class SettingsWindow:
    def __init__(self, root):
        self.root = root
        self.root.title("Router Configuration Parser -- Settings")
        self.root.resizable(False, False)

        # Set by _launch(); main.py checks these after root.mainloop() returns.
        self.launched = False
        self.settings = None

        saved = load_settings()
        self.config_file = tk.StringVar(value=saved["config_file"])
        self._saved_enabled_tabs = set(saved["enabled_tabs"])

        self._build()

    def _build(self):
        pad = {"padx": 14, "pady": 6}

        intro = ttk.Label(
            self.root,
            text="Choose the device inventory and which optional tabs to show,\n"
                 "then click Launch. You pick a live device or a saved config\n"
                 "file in the main window.",
            justify=tk.LEFT,
        )
        intro.pack(anchor=tk.W, **pad)

        # --- Device inventory ------------------------------------------
        inventory_frame = ttk.LabelFrame(self.root, text="Device inventory (devices.json)", padding=10)
        inventory_frame.pack(fill=tk.X, **pad)
        inventory_frame.columnconfigure(0, weight=1)
        ttk.Entry(inventory_frame, textvariable=self.config_file, width=42).grid(
            row=0, column=0, sticky=tk.EW, padx=(0, 6))
        ttk.Button(inventory_frame, text="Browse...", command=self._browse_devices_json).grid(row=0, column=1)
        ttk.Label(inventory_frame, text="The routers and jumphosts you can connect to.",
                  foreground="gray").grid(row=1, column=0, columnspan=2, sticky=tk.W, pady=(4, 0))

        # --- Optional tabs -----------------------------------------------
        tabs_frame = ttk.LabelFrame(self.root, text="Optional Tabs", padding=10)
        tabs_frame.pack(fill=tk.X, **pad)
        ttk.Label(
            tabs_frame, text="Log and Cisco IOS VRF Preview are always shown.", foreground="gray",
        ).pack(anchor=tk.W, pady=(0, 6))

        self.tab_vars = {}
        for tab_id in TAB_ORDER:
            info = TAB_REGISTRY[tab_id]
            var = tk.BooleanVar(value=tab_id in self._saved_enabled_tabs)
            self.tab_vars[tab_id] = var
            row = ttk.Frame(tabs_frame)
            row.pack(fill=tk.X, pady=2, anchor=tk.W)
            ttk.Checkbutton(row, text=info["label"], variable=var, width=22).pack(side=tk.LEFT)
            ttk.Label(row, text=info["description"], foreground="gray").pack(side=tk.LEFT, padx=8)

        ttk.Button(self.root, text="Launch", command=self._launch).pack(pady=(6, 16))

    def _browse_devices_json(self):
        file = filedialog.askopenfilename(title="Select devices.json", filetypes=[("JSON", "*.json"), ("All Files", "*.*")])
        if file:
            self.config_file.set(file)

    def _launch(self):
        # The source (device or file) is the main window's; keep it as saved.
        self.settings = update_settings(
            enabled_tabs=[t for t in TAB_ORDER if self.tab_vars[t].get()],
            config_file=self.config_file.get(),
        )
        self.launched = True
        self.root.destroy()
