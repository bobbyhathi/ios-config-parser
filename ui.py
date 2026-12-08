"""
RouterConfigParserUI: the Tkinter front-end. Which optional tabs (VPN
Status, BGP Status, VPN Traffic Flow, VRF Summary, Command Executor,
Multi-Device Analysis) are built is driven by tab_registry.py + settings.py
so the app can be run as a lighter-weight tool with only the tabs a given
user wants. The Log and Cisco IOS VRF Preview tabs are always present.
"""
import csv
import json
import os
import queue
import threading
from datetime import datetime
from threading import Thread
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from router_config_parser import RouterConfigParser
from settings import load_settings, update_settings
from tab_registry import TAB_REGISTRY, TAB_ORDER


class RouterConfigParserUI:

    def __init__(self, root):
        self.root = root
        self.root.title("Router Configuration Parser")
        self.root.geometry("1400x1200")
        self._build_menu_bar()
        self.wants_settings = False  # set True by _change_settings(); main.py checks this

        # Variables
        self.input_source = tk.StringVar(value="device")  # "device" or "file"
        self.input_file = tk.StringVar()
        self.config_file = tk.StringVar(value="devices.json")
        self.output_dir = tk.StringVar()
        self.status_text = tk.StringVar(value="Ready")
        self.progress_value = tk.IntVar(value=0)
        self.selected_vrf = tk.StringVar()
        self.selected_device = tk.StringVar()
        self._loaded = None          # (kind, name, time) of the config the VRF list came from
        self._device_busy = False    # a connect, fetch or disconnect is running
        self._shared_connection = None   # what the Command Executor tab was last given
        self.debug_mode = tk.BooleanVar(value=False)
        # On by default: outputs then never carry keys, passwords or hashes.
        self.remove_secrets = tk.BooleanVar(value=True)
        #self.connection_manager = DeviceConnectionManager(gui_callback=self.log_message)

        # Parse instance
        self.parser = None
        self.last_config = None

        # Tk may only be touched from its own thread. Background threads hand
        # widget updates to on_ui(), which queues them for this thread.
        self._ui_queue = queue.Queue()
        self._closed = False
        self._drain_after = self.root.after(50, self._drain_ui_queue)
        # Closing the window deletes the drain callback but not its timer,
        # which then fires into nothing ('invalid command name ..._drain_ui_queue').
        self.root.bind("<Destroy>", self._on_root_destroyed, add="+")
        
        # Setup UI
        self.create_widgets()
        self.load_device_config()

        # Add debug mode trace
        self.debug_mode.trace_add('write', self._on_debug_mode_changed)
        self.remove_secrets.trace_add('write', self._on_remove_secrets_changed)

    def _on_debug_mode_changed(self, *args):
        """Update debug mode when checkbox changes"""
        self.update_debug_mode()

    def _on_remove_secrets_changed(self, *args):
        if self.parser:
            self.parser.redact = self.remove_secrets.get()
        if self.remove_secrets.get():
            self.log_message("Secrets will be removed from outputs. Reload the config to apply.")
        else:
            self.log_message("Secrets will be KEPT in outputs (keys, passwords, hashes). "
                             "Reload the config to apply, and keep the files private.")

    def on_ui(self, fn, *args, **kwargs):
        """Run fn on the Tk thread: now if this is it, else at the next poll."""
        if threading.current_thread() is threading.main_thread():
            fn(*args, **kwargs)
        else:
            self._ui_queue.put((fn, args, kwargs))

    def _drain_ui_queue(self):
        while True:
            try:
                fn, args, kwargs = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args, **kwargs)
            except Exception as e:
                self.log_message(f"UI update failed: {type(e).__name__}: {e}")
        if not self._closed:                  # an update above may have closed the window
            self._drain_after = self.root.after(50, self._drain_ui_queue)

    def _on_root_destroyed(self, event):
        # Every child widget's <Destroy> reaches the root's binding too.
        if event.widget is not self.root:
            return
        self._closed = True
        if self._drain_after is not None:
            self.root.after_cancel(self._drain_after)
            self._drain_after = None

    def run_device_job(self, label, work, then=None):
        """Run work() in a background thread, holding the device connection.

        SSH commands take seconds, so they never run on the Tk thread, and
        the connection lock stops two jobs talking over one session at once.
        ``then`` runs on the Tk thread afterwards.
        """
        def job():
            try:
                lock = self.parser.connection_lock if self.parser else threading.RLock()
                with lock:
                    work()
            except Exception as e:
                self._show_error("Error", f"{label} failed:\n{type(e).__name__}: {e}")
            finally:
                if then:
                    self.on_ui(then)
        Thread(target=job, daemon=True).start()

    def _refresh_from_device(self, label, redraw):
        """Fetch fresh status in the background, then redraw with it."""
        self.log_message(f"Fetching fresh {label} from device...")

        def work():
            if self.parser.refresh_status_data():
                self.log_message(f"{label} refreshed from device")
            else:
                self.log_message("Failed to refresh from device, showing cached data")
        def then():
            redraw()
            self._connection_changed()
        self.run_device_job(f"Refreshing {label}", work, then=then)

    def _show_error(self, title, text):
        """Log an error and show it, from any thread."""
        self.log_message(f"{title}: {text}")
        self.on_ui(messagebox.showerror, title, text)

    def _parse_failure(self, what):
        """The message for a failed parse, with the reason the parser kept."""
        reason = getattr(self.parser, 'last_error', None) if self.parser else None
        return f"{what}:\n{reason}" if reason else f"{what}. See the Log tab for details."

    def update_debug_mode(self):
        """Update debug mode for the parser"""
        if hasattr(self, 'parser') and self.parser:
            self.parser.debug_mode = self.debug_mode.get()
            self.parser.config_parser.debug_mode = self.debug_mode.get()
            self.log_message(f"Debug mode updated to: {self.debug_mode.get()}")
            
            # Test debug messages
            self.parser.log("=== DEBUG MODE TEST ===", debug_level=True)
            self.parser.log("This debug message should only appear when debug mode is ON", debug_level=True)
            self.parser.log("This regular message should always appear")

    def _build_menu_bar(self):
        """Top menu bar. Settings > Change Settings... closes this window and
        hands control back to the Settings window (settings_window.py) so
        tabs/source can be reconfigured -- see main.py's run loop."""
        menubar = tk.Menu(self.root)
        settings_menu = tk.Menu(menubar, tearoff=0)
        settings_menu.add_command(label="Change Settings... (restart)", command=self._change_settings)
        menubar.add_cascade(label="Settings", menu=settings_menu)
        self.root.config(menu=menubar)

    def _change_settings(self):
        """Close the main window and signal main.py to reopen the Settings
        window. main.py checks self.wants_settings after its mainloop() call
        returns (see the run loop in main.py)."""
        self.wants_settings = True
        self.root.destroy()

    def _current_device_name(self):
        """Name for the loaded config, used in log messages and output
        filenames: the device it was fetched from, or the file's name
        without its extension."""
        if self._loaded:
            kind, name, _ = self._loaded
            return name if kind == "device" else os.path.splitext(os.path.basename(name))[0]
        if self.input_source.get() == "device":
            return self.selected_device.get()
        return os.path.splitext(os.path.basename(self.input_file.get()))[0]

    def create_widgets(self):
        """Build the GUI interface"""
        main_frame = ttk.Frame(self.root, padding="10")
        main_frame.pack(fill=tk.BOTH, expand=False)
    

        main_frame2 = ttk.Frame(self.root, padding="10")
        main_frame2.pack(fill=tk.BOTH, expand=True)


        # Source: a live device or a saved config file.
        source_frame = ttk.LabelFrame(main_frame, text="Source", padding=10)
        source_frame.grid(row=0, column=0, columnspan=6, rowspan=4, sticky=tk.NSEW, pady=5)
        source_frame.columnconfigure(1, weight=1)

        ttk.Radiobutton(source_frame, text="Live device", variable=self.input_source,
                        value="device").grid(row=0, column=0, sticky=tk.W, padx=(0, 8))
        self.device_combo = ttk.Combobox(source_frame, textvariable=self.selected_device, width=34, state="readonly")
        self.device_combo.grid(row=0, column=1, sticky=tk.EW)
        self.device_combo.bind("<<ComboboxSelected>>", lambda e: self._connection_changed())
        self.connect_button = ttk.Button(source_frame, text="Connect", width=11, command=self.toggle_connection)
        self.connect_button.grid(row=0, column=2, padx=(6, 0))
        self.get_config_button = ttk.Button(source_frame, text="Get Config", width=11, command=self.get_config)
        self.get_config_button.grid(row=0, column=3, padx=(6, 0))

        ttk.Radiobutton(source_frame, text="Config file", variable=self.input_source,
                        value="file").grid(row=1, column=0, sticky=tk.W, padx=(0, 8), pady=(8, 0))
        self.file_entry = ttk.Entry(source_frame, textvariable=self.input_file, width=36, state=tk.DISABLED)
        self.file_entry.grid(row=1, column=1, sticky=tk.EW, pady=(8, 0))
        self.file_entry.bind("<Return>", lambda e: self.load_config_file())
        self.browse_file_btn = ttk.Button(source_frame, text="Browse...", width=11,
                                          command=self.browse_input_file, state=tk.DISABLED)
        self.browse_file_btn.grid(row=1, column=2, padx=(6, 0), pady=(8, 0))
        self.reload_file_btn = ttk.Button(source_frame, text="Reload", width=11,
                                          command=self.load_config_file, state=tk.DISABLED)
        self.reload_file_btn.grid(row=1, column=3, padx=(6, 0), pady=(8, 0))

        ttk.Button(source_frame, text="⚙ Settings...", command=self._change_settings).grid(
            row=0, column=4, rowspan=2, padx=(14, 0))

        # Row 7: VRF selection
        vrf_frame = ttk.LabelFrame(main_frame, text="VRF Selection:", padding=10)
        vrf_frame.grid(row=6, column=0, columnspan=6, sticky=tk.EW, pady=5)
        #ttk.Label(vrf_frame, text="VRF:").grid(row=0, column=0)
        self.vrf_combo = ttk.Combobox(vrf_frame, textvariable=self.selected_vrf, width=28, state="readonly")
        self.vrf_combo.grid(row=0, column=0, sticky=tk.EW) #, padx=5
        ttk.Button(vrf_frame, text="Cisco IOS Preview", command=self.preview_vrf).grid(row=0, column=2, padx=5)
        ttk.Checkbutton(vrf_frame, text="Debug Mode", variable=self.debug_mode).grid(row=0, column=5, padx=10)
        ttk.Checkbutton(vrf_frame, text="Remove secrets", variable=self.remove_secrets).grid(row=0, column=6, padx=10)
    
        # Row 5: Output directory
        dir_frame =ttk.LabelFrame(main_frame, text="Output directory:",padding=10)
        dir_frame.grid(row=0, column=10, columnspan=3, sticky=tk.EW, padx=(10, 0), pady=5)
        ttk.Entry(dir_frame, textvariable=self.output_dir, width=40).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(dir_frame, text="Browse", command=self.browse_output_dir).pack(side=tk.LEFT, padx=5)
        #ttk.Checkbutton(dir_frame, text="Debug Mode", variable=self.debug_mode).pack(side=tk.LEFT, padx=10)


        # Row 8: File Output
        output_frame = ttk.LabelFrame(main_frame, text="File Output:", padding=10)
        output_frame.grid(row=6, column=10, columnspan=3, sticky=tk.EW, padx=(10, 0), pady=5)
        
        self.output_action = tk.StringVar()
        self.output_combo = ttk.Combobox(output_frame, textvariable=self.output_action, width=28, state="disabled",
                                         values=["Cisco IOS VRF Output", 
                                                 "Cisco IOS All VRF Output", 
                                                 "JSON VRF Output",
                                                 "JSON All VRF Output",
                                                 "Generate VPN Rollback"])
        self.output_combo.grid(row=0, column=0, padx=5)
        self.output_combo.set("Cisco IOS VRF Output") # Default value
        
        self.generate_output_button = ttk.Button(output_frame, text="Generate Output", command=self.run_output_action, state="disabled")
        self.generate_output_button.grid(row=0, column=1, padx=5)
        
        # Keep the rollback button
        #ttk.Button(output_frame, text="Generate VPN Rollback", command=self.generate_rollback).grid(row=0, column=2, padx=5)
        
        # Row 9: Progress and status -> I am unable to get this to work presently
        #ttk.Progressbar(main_frame, variable=self.progress_value, maximum=100).grid(row=14, column=0, columnspan=6, sticky=tk.EW)
        #ttk.Label(main_frame, textvariable=self.status_text).grid(row=15, column=0, columnspan=3, sticky=tk.W)
        

###############################

        status_row = ttk.Frame(main_frame)
        #status_row.pack(fill=tk.X, pady=(5, 0))

        status_row.grid(row=12, column=0, columnspan=13, sticky=tk.EW, pady=5)

        ttk.Label(status_row, text="Status:").pack(side=tk.LEFT, padx=(0, 5))
        self.status_label = ttk.Label(status_row, text="")
        self.status_label.pack(side=tk.LEFT)

################################

        # Row 11: Notebook for output
        notebook = ttk.Notebook(main_frame2)
        notebook.grid(row=0, column=0, columnspan=6, sticky=tk.NSEW) # 
    
        # Log tab
        log_frame = ttk.Frame(notebook)
        self.log_text = tk.Text(log_frame, wrap=tk.WORD, state=tk.DISABLED)
        scroll = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.pack(fill=tk.BOTH, expand=True)
        notebook.add(log_frame, text="Log")
    
        # Preview tab
        preview_frame = ttk.Frame(notebook)
        self.preview_text = tk.Text(preview_frame, wrap=tk.WORD, state=tk.DISABLED, font=('Courier', 10))
        scroll_preview = ttk.Scrollbar(preview_frame, command=self.preview_text.yview)
        self.preview_text.configure(yscrollcommand=scroll_preview.set)
        scroll_preview.pack(side=tk.RIGHT, fill=tk.Y)
        self.preview_text.pack(fill=tk.BOTH, expand=True)
        notebook.add(preview_frame, text="Cisco IOS VRF Preview")

        self.notebook = notebook

        # Build whichever optional tabs are enabled in settings.json (all of
        # them, by default). See tab_registry.py for what each one does.
        self.settings = load_settings()
        self.build_optional_tabs()

        # Configure grid weights
        main_frame2.columnconfigure(0, weight=1)
        main_frame2.rowconfigure(0, weight=1)

        # Switching source enables its controls, remembers the choice, and
        # loads the remembered file when switching to "Config file".
        self.input_source.trace_add('write', self.toggle_input_source)
        self.toggle_input_source()

    def build_optional_tabs(self):
        """(Re)build the optional tabs listed in self.settings['enabled_tabs'].

        Tabs are additive-only here: this is called once at startup, using
        whatever was chosen in the Settings window (settings_window.py)
        before this main window was built -- so there's no "restart to see
        your tab change" step, since the tab list is already final by the
        time this runs.
        """
        enabled = set(self.settings.get("enabled_tabs", TAB_ORDER))
        for tab_id in TAB_ORDER:
            if tab_id in enabled:
                TAB_REGISTRY[tab_id]["build"](self)

    def update_connection_status(self):
        """The status line: the open session, and where the VRF list came from."""
        parser = self.parser
        if parser and parser.is_connected():
            jumphost = parser.devices.get(parser.current_device, {}).get("jumphost")
            session = f"Connected to {parser.current_device}" + (f" via {jumphost}" if jumphost else "")
            colour = "green"
        else:
            session, colour = "Not connected", ""
        if self._loaded:
            kind, name, when = self._loaded
            shown = name if kind == "device" else os.path.basename(name)
            config = f"config from {shown}, {'fetched' if kind == 'device' else 'loaded'} {when:%H:%M}"
        else:
            config = ("no config yet: click Get Config" if self.input_source.get() == "device"
                      else "no config yet: choose a file")
            colour = colour or "orange"
        self.status_label.config(text=f"{session}  ·  {config}", foreground=colour)

    def _update_source_buttons(self):
        """Connect reads Disconnect while a session is open; nothing starts
        while a connect, fetch or disconnect is running."""
        live = self.input_source.get() == "device"
        parser = self.parser
        connected = bool(parser and parser.is_connected())
        to_selected = bool(parser and parser.is_connected(self.selected_device.get()))
        # Disconnect when connected to the selected device, or in file mode;
        # Connect (switching sessions) when another device is selected.
        disconnect = to_selected or (connected and not live)
        busy = self._device_busy
        self.connect_button.config(
            text="Disconnect" if disconnect else "Connect",
            state=tk.DISABLED if busy or not (live or connected) else tk.NORMAL)
        self.get_config_button.config(state=tk.NORMAL if live and not busy else tk.DISABLED)
        self.reload_file_btn.config(
            state=tk.NORMAL if not live and self.input_file.get() else tk.DISABLED)

    def _connection_changed(self):
        """Bring the status line, the buttons and the Command Executor tab up to date."""
        self.update_connection_status()
        self._update_source_buttons()
        connection = self.parser.current_connection if self.parser else None
        if hasattr(self, 'command_executor_tab') and connection is not self._shared_connection:
            if connection is not None:
                self.command_executor_tab.set_connection(connection)
            else:
                self.command_executor_tab.current_connection = None
                self.command_executor_tab.update_connection_status()
                self.command_executor_tab.append_output("\n[DISCONNECTED] Session closed.\n", 'error')
        self._shared_connection = connection

    def _remember_source(self):
        """Open with the same source next time."""
        try:
            update_settings(input_source=self.input_source.get(), input_file=self.input_file.get())
        except OSError as e:
            self.log_message(f"Could not save the source to settings.json: {e}")

    def _ensure_parser_exists(self):
        """Ensure parser exists with current debug mode settings"""
        if not hasattr(self, 'parser') or not self.parser:
            self.parser = RouterConfigParser(
                config_file=self.config_file.get(),
                output_dir=self.output_dir.get(),
                gui_callback=self.log_message,
                debug_mode=self.debug_mode.get(),
                redact=self.remove_secrets.get(),
            )
        else:
            # Update existing parser's debug mode
            self.parser.debug_mode = self.debug_mode.get()
            self.parser.config_parser.debug_mode = self.debug_mode.get()
            self.parser.redact = self.remove_secrets.get()


#################Create TABS for VPN, BGP, status, summary etc

    def create_vpn_status_tab(self):
        """Create the VPN status monitoring tab"""
        vpn_frame = ttk.Frame(self.notebook)
        self.notebook.add(vpn_frame, text="VPN Status")
        
        # Treeview
        self.vpn_tree = ttk.Treeview(vpn_frame, columns=('vrf', 'peer', 'interface', 'status', 'uptime' , 'description'), show='headings')
        self.vpn_tree.heading('vrf', text='VRF')
        self.vpn_tree.heading('peer', text='Peer')
        self.vpn_tree.heading('interface', text='Interface')
        self.vpn_tree.heading('status', text='Status')
        self.vpn_tree.heading('uptime', text='Uptime')
        self.vpn_tree.heading('description', text='Description')
        
        # Scrollbar
        scroll_vpn = ttk.Scrollbar(vpn_frame, orient="vertical", command=self.vpn_tree.yview)
        self.vpn_tree.configure(yscrollcommand=scroll_vpn.set)
        
        # Pack widgets
        scroll_vpn.pack(side=tk.RIGHT, fill=tk.Y)
        self.vpn_tree.pack(fill=tk.BOTH, expand=True)

        # Button frame
        btn_frame = ttk.Frame(vpn_frame)
        btn_frame.pack(fill=tk.X, pady=5)

        # Add buttons
        ttk.Button(btn_frame, text="Refresh", command=lambda: self.refresh_vpn_status(manual_refresh=True)).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Export to CSV", command=self.export_vpn_status).pack(side=tk.LEFT)
        ttk.Button(btn_frame, text="Export to JSON", command=lambda: self.export_vpn_status('json')).pack(side=tk.LEFT)
        
        # Add double-click binding to show details
        self.vpn_tree.bind('<Double-1>', self.on_vpn_double_click)

    
    def create_bgp_status_tab(self):
        """Create a tab for BGP session monitoring"""
        bgp_frame = ttk.Frame(self.notebook)
        self.notebook.add(bgp_frame, text='BGP Status')
        
        # Treeview
        self.bgp_tree = ttk.Treeview(bgp_frame, columns=('vrf', 'neighbor', 'as', 'uptime', 'state', 'prefixes'), show='headings')
        self.bgp_tree.heading('vrf', text='VRF')
        self.bgp_tree.heading('neighbor', text='Neighbor')
        self.bgp_tree.heading('as', text='AS')
        self.bgp_tree.heading('uptime', text='Uptime')
        self.bgp_tree.heading('state', text='State')
        self.bgp_tree.heading('prefixes', text='Prefixes')
    
        # Scrollbar
        scroll_bgp = ttk.Scrollbar(bgp_frame, orient="vertical", command=self.bgp_tree.yview)
        self.bgp_tree.configure(yscrollcommand=scroll_bgp.set)

        # Pack widgets
        scroll_bgp.pack(side=tk.RIGHT, fill=tk.Y)
        self.bgp_tree.pack(fill=tk.BOTH, expand=True)
    
        # Button frame
        btn_frame = ttk.Frame(bgp_frame)
        btn_frame.pack(fill=tk.X, pady=5)      

        # Add buttons
        ttk.Button(btn_frame, text="Refresh", command=lambda: self.refresh_bgp_status(manual_refresh=True)).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Export to CSV", command=self.export_bgp_status).pack(side=tk.LEFT)
        ttk.Button(btn_frame, text="Export to JSON", command=lambda: self.export_bgp_status('json')).pack(side=tk.LEFT)

        # Add double-click binding to show details
        self.bgp_tree.bind('<Double-1>', self.on_bgp_double_click)
            


    def create_vpn_traffic_tab(self):
        """Create a tab for VPN traffic flow."""
        traffic_frame = ttk.Frame(self.notebook)
        self.notebook.add(traffic_frame, text="VPN Traffic Flow")

        # Treeview
        self.traffic_tree = ttk.Treeview(traffic_frame, columns=('vrf', 'peer', 'interface', 'description', 'local_ident', 'remote_ident', 'pkts_encrypt', 'pkts_decrypt'), show='headings')
        self.traffic_tree.heading('vrf', text='VRF')
        self.traffic_tree.heading('peer', text='Peer')
        self.traffic_tree.heading('interface', text='Interface')
        self.traffic_tree.heading('description', text='Description')
        self.traffic_tree.heading('local_ident', text='Local_ident')
        self.traffic_tree.heading('remote_ident', text='Remote_ident')
        self.traffic_tree.heading('pkts_encrypt', text='Pkts_encrypt')
        self.traffic_tree.heading('pkts_decrypt', text='Pkts_decrypt')
        
        # Scrollbar
        scroll_traffic = ttk.Scrollbar(traffic_frame, orient="vertical", command=self.traffic_tree.yview)
        self.traffic_tree.configure(yscrollcommand=scroll_traffic.set)
        
        # Pack widgets
        scroll_traffic.pack(side=tk.RIGHT, fill=tk.Y)
        self.traffic_tree.pack(fill=tk.BOTH, expand=True)
        
        # Add status label
        self.traffic_status_label = ttk.Label(traffic_frame, text="Status: Ready")
        self.traffic_status_label.pack(side=tk.BOTTOM, fill=tk.X, pady=5)
        
        # Button frame
        btn_frame = ttk.Frame(traffic_frame)
        btn_frame.pack(fill=tk.X, pady=5)

        # Add buttons
        ttk.Button(btn_frame, text="Refresh VPN Traffic", command=lambda: self.refresh_vpn_traffic_status(manual_refresh=True)).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Export to CSV", command=lambda: self.export_traffic_data('csv')).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Export to JSON", command=lambda: self.export_traffic_data('json')).pack(side=tk.LEFT)
        ttk.Button(btn_frame, text="Debug Info", command=self.show_vpn_traffic_debug).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Test Data Flow", command=self.test_vpn_traffic_data_flow).pack(side=tk.LEFT, padx=5)

        # Add double-click binding to show details
        self.traffic_tree.bind('<Double-1>', self.on_traffic_double_click)



    def create_vrf_summary_tab(self):
        """Create a tab showing VRF configuration summaries"""
        summary_frame = ttk.Frame(self.notebook)
        self.notebook.add(summary_frame, text="VRF Summary")

        # Status label
        self.summary_status_label = ttk.Label(summary_frame, text="Status: Ready - Click Refresh to load VRF summaries")
        self.summary_status_label.pack(side=tk.BOTTOM, fill=tk.X, pady=5)
        
        # Treeview
        self.summary_tree = ttk.Treeview(summary_frame, 
                    columns=('vrf_name', 'site_role', 'tunnel_interfaces', 'interface_count', 'has_inside_nat', 'has_outside_nat', 'has_dynamic_nat','total_nat_rules', 'acl_count', 'bgp_configured', 'static_route_count', 'ipsec_profiles', 'migration_complexity'), 
                    show='headings')
        self.summary_tree.heading('vrf_name', text='VRF Name')
        self.summary_tree.heading('site_role', text='Site Role')
        self.summary_tree.heading('tunnel_interfaces', text='Tunnel Ifaces')
        self.summary_tree.heading('interface_count', text='Total Ifaces')
        self.summary_tree.heading('has_inside_nat', text='Inside NAT')
        self.summary_tree.heading('has_outside_nat', text='Outside NAT')
        self.summary_tree.heading('has_dynamic_nat', text='Dynamic NAT')
        self.summary_tree.heading('total_nat_rules', text='NAT rules')
        self.summary_tree.heading('acl_count', text='ACLs')
        self.summary_tree.heading('bgp_configured', text='BGP')
        self.summary_tree.heading('static_route_count', text='Static Routes')
        self.summary_tree.heading('ipsec_profiles', text='IPSec Profiles')
        self.summary_tree.heading('migration_complexity', text='Complexity')    
        
        # Add scrollbar
        scroll_summary = ttk.Scrollbar(summary_frame, orient="vertical", command=self.summary_tree.yview)
        self.summary_tree.configure(yscrollcommand=scroll_summary.set)
        
        # Pack widgets
        scroll_summary.pack(side=tk.RIGHT, fill=tk.Y)
        self.summary_tree.pack(fill=tk.BOTH, expand=True)

        # Button frame
        btn_frame = ttk.Frame(summary_frame)
        btn_frame.pack(fill=tk.X, pady=5)
        
        ttk.Button(btn_frame, text="Refresh VRF Summary", command=self.refresh_vrf_summary).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Export to CSV", command=self.export_vrf_summary).pack(side=tk.LEFT, padx=5)
        ttk.Button(btn_frame, text="Sort by Complexity", command=self.sort_by_complexity).pack(side=tk.LEFT, padx=5)
        
        # Add double-click binding to show details
        self.summary_tree.bind('<Double-1>', self.on_summary_double_click)
        
     
        
        
        

#    def create_troubleshooting_tab(self):
#        """Create a tab for troubleshooting commands"""
#        troubleshooting_frame = ttk.Frame(self.notebook)
#        
#        # Text widget for commands
#        self.troubleshooting_text = tk.Text(troubleshooting_frame, wrap=tk.WORD, state=tk.DISABLED, font=('Courier', 10))
#        scroll = ttk.Scrollbar(troubleshooting_frame, command=self.troubleshooting_text.yview)
#        self.troubleshooting_text.configure(yscrollcommand=scroll.set)
#        
#        # Button frame
#        btn_frame = ttk.Frame(troubleshooting_frame)
#        ttk.Button(btn_frame, text="Generate Troubleshooting Commands", 
#                   command=self._generate_troubleshooting_with_check).pack(side=tk.LEFT, padx=5)
#        ttk.Button(btn_frame, text="Copy to Clipboard", 
#                   command=self.copy_troubleshooting_to_clipboard).pack(side=tk.LEFT, padx=5)
#        ttk.Button(btn_frame, text="Save to File", 
#                   command=self.save_troubleshooting_to_file).pack(side=tk.LEFT, padx=5)
#        
#        # Layout
#        btn_frame.pack(fill=tk.X, pady=5)
#        scroll.pack(side=tk.RIGHT, fill=tk.Y)
#        self.troubleshooting_text.pack(fill=tk.BOTH, expand=True)
#        
#        self.notebook.add(troubleshooting_frame, text="Troubleshooting")

    
    def _generate_troubleshooting_with_check(self):
        """Helper method to check if VRF is selected before generating commands"""
        if not self.selected_vrf.get():
            messagebox.showerror("Error", "No VRF selected")
            return
        
        if not hasattr(self, 'parser') or not self.parser:
            messagebox.showerror("Error", "Parser not initialized")
            return
        
        # Use the parser's method to generate troubleshooting commands
        commands = self.parser.generate_troubleshooting_commands(self.selected_vrf.get())

        
        # Display in the troubleshooting text widget
        self.troubleshooting_text.config(state=tk.NORMAL)
        self.troubleshooting_text.delete(1.0, tk.END)
        self.troubleshooting_text.insert(tk.END, commands)
        self.troubleshooting_text.config(state=tk.DISABLED)
    
    def copy_troubleshooting_to_clipboard(self):
        """Copy troubleshooting commands to clipboard"""
        commands = self.troubleshooting_text.get(1.0, tk.END)
        if commands.strip():
            self.root.clipboard_clear()
            self.root.clipboard_append(commands)
            messagebox.showinfo("Success", "Troubleshooting commands copied to clipboard")
        else:
            messagebox.showwarning("Warning", "No troubleshooting commands to copy")
    
    def save_troubleshooting_to_file(self):
        """Save troubleshooting commands to file"""
        commands = self.troubleshooting_text.get(1.0, tk.END)
        if not commands.strip():
            messagebox.showwarning("Warning", "No troubleshooting commands to save")
            return
            
        filename = filedialog.asksaveasfilename(
            title="Save Troubleshooting Commands",
            defaultextension=".txt",
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
            initialfile=f"troubleshooting_{self.selected_vrf.get()}.txt"
        )
        
        if filename:
            try:
                with open(filename, 'w') as f:
                    f.write(commands)
                messagebox.showinfo("Success", f"Troubleshooting commands saved to {filename}")
            except Exception as e:
                messagebox.showerror("Error", f"Failed to save file: {str(e)}")


############Export to file VPN and BGP statuses

    def export_vpn_status(self, format='csv'):
        """Export VPN status to file"""
        if not hasattr(self.parser, 'last_vpn_status'):
            messagebox.showerror("Error", "No VPN status data to export")
            return
        
        filename = filedialog.asksaveasfilename(
            defaultextension=f".{format}",
            filetypes=[("CSV Files", "*.csv"), ("JSON Files", "*.json")],
            title=f"Export VPN Status as {format.upper()}"
        )
        
        if not filename:
            return
        
        try:
            # Collect all sessions
            sessions = []
            for cmd, data in self.parser.last_vpn_status.items():
                if isinstance(data, list):
                    sessions.extend(data)
            
            if format == 'csv':
                with open(filename, 'w', newline='') as f:
                    writer = csv.writer(f)
                    writer.writerow(['VRF', 'Peer' , 'Interface', 'Status', 'Uptime' , 'Description', 'Timestamp'])
                    for session in sessions:
                        writer.writerow([
                            session.get('vrf', ''),
                            session.get('peer', ''),
                            session.get('interface', ''),
                            session.get('status', session.get('session_status', '')),
                            session.get('uptime', ''),
                            session.get('description'),
                            datetime.now().isoformat()
                        ])
            else:  # JSON
                export_data = {
                    'timestamp': datetime.now().isoformat(),
                    'sessions': sessions
                }
                with open(filename, 'w') as f:
                    json.dump(export_data, f, indent=2)
            
            messagebox.showinfo("Success", f"VPN status exported to {filename}")
        except Exception as e:
            messagebox.showerror("Export Failed", str(e))




    def export_bgp_status(self, format='csv'):
        """Export BGP status to file"""
        if not hasattr(self.parser, 'last_bgp_status'):
            messagebox.showerror("Error", "No BGP status data to export")
            return
        
        filename = filedialog.asksaveasfilename(
            defaultextension=f".{format}",
            filetypes=[("CSV Files", "*.csv"), ("All Files", "*.*")],
            title="Export BGP Status"
        )
        
        if not filename:
            return
        
        try:
            # Collect all BGP peers
            all_peers = []
            for vrf, peers in self.parser.last_bgp_status.items():
                if isinstance(peers, list):  # Skip error messages
                    for peer in peers:
                        peer['vrf'] = vrf
                        all_peers.append(peer)
            
            if format == 'csv':
                with open(filename, 'w', newline='') as f:
                    writer = csv.writer(f)
                    writer.writerow(['VRF', 'Neighbor', 'AS', 'State', 'Prefixes', 'Uptime', 'Timestamp'])
                    for peer in all_peers:
                        writer.writerow([
                            peer.get('vrf', ''),
                            peer.get('neighbor', ''),
                            peer.get('remote_as', ''),
                            peer.get('state', ''),
                            peer.get('prefixes', ''),
                            peer.get('uptime', ''),
                            datetime.now().isoformat()
                        ])
            
            messagebox.showinfo("Success", f"BGP status exported to {filename}")
        except Exception as e:
            messagebox.showerror("Export Failed", str(e))

##################End export

        
    def toggle_input_source(self, *args):
        """Enable the chosen source's controls; a remembered file loads at once."""
        live = self.input_source.get() == "device"
        self.device_combo.config(state="readonly" if live else tk.DISABLED)
        self.file_entry.config(state=tk.DISABLED if live else tk.NORMAL)
        self.browse_file_btn.config(state=tk.DISABLED if live else tk.NORMAL)
        self._connection_changed()
        if args:                     # a real switch, not the initial set-up
            self._remember_source()
            path = self.input_file.get()
            if not live and path and (self._loaded or ())[:2] != ("file", path):
                self.load_config_file()

    def log_message(self, message):
        """Add message to log, from any thread."""
        if threading.current_thread() is not threading.main_thread():
            self.on_ui(self.log_message, message)
            return
        self.log_text.config(state=tk.NORMAL)
        self.log_text.insert(tk.END, message + "\n")
        self.log_text.config(state=tk.DISABLED)
        self.log_text.see(tk.END)
        self.root.update_idletasks()
        
    def browse_input_file(self):
        """Choose a saved config file and load it straight away."""
        file = filedialog.askopenfilename(title="Select Config File",
                                          filetypes=[("Text", "*.txt"), ("All Files", "*.*")])
        if file:
            self.input_file.set(file)
            if self.input_source.get() == "file":
                self.load_config_file()
            else:
                self.input_source.set("file")    # the switch loads it

    def load_device_config(self):
        """Load devices from config file"""
        try:
            self.parser = RouterConfigParser(
                config_file=self.config_file.get(),
                output_dir=self.output_dir.get(),
                gui_callback=self.log_message,
                debug_mode=self.debug_mode.get(),
                redact=self.remove_secrets.get(),
            )
            self.device_combo['values'] = list(self.parser.devices.keys())
            if self.parser.devices:
                self.selected_device.set(next(iter(self.parser.devices.keys())))
            self.log_message("Device config loaded successfully")
            
            # Test debug mode
            self.parser.log("=== INITIAL DEBUG TEST ===", debug_level=True)
            self.parser.log("This debug message should appear if debug mode is ON", debug_level=True)
            
        except Exception as e:
            self.log_message(f"Error loading config: {str(e)}")


    def _load_config_file(self, path, device_name):
        """Threaded config file loader: reads and parses here, updates widgets on the Tk thread."""
        try:
            with open(path, 'r') as f:
                config_lines = f.readlines()
            success, vrf_list = self.parser.parse_configuration(
                config_lines, preview_only=True, device_name=device_name)
            if success:
                self.on_ui(self._config_loaded, config_lines, vrf_list, from_device=False, name=path)
            else:
                self._show_error("Error", self._parse_failure("Could not parse the config file"))
        except Exception as e:
            self._show_error("Error", f"Could not load the config file:\n{type(e).__name__}: {e}")

    def _config_loaded(self, config_lines, vrf_list, from_device, name):
        """After a successful parse: fill the VRF list and refresh the enabled tabs."""
        self.vrf_combo['values'] = vrf_list
        if vrf_list:
            self.selected_vrf.set(vrf_list[0])
        self.log_message(f"Found {len(vrf_list)} VRFs")
        self.last_config = config_lines
        self._loaded = ("device" if from_device else "file", name, datetime.now())
        self.output_combo.config(state="readonly")
        self.generate_output_button.config(state="normal")
        self._connection_changed()

        # Only the tabs that are enabled/built (see settings.json).
        if from_device:
            if hasattr(self, 'vpn_tree'):
                self.refresh_vpn_status()
            if hasattr(self, 'bgp_tree'):
                self.refresh_bgp_status()
            self.log_message("Configuration fetched successfully - refreshing all status tabs")
        else:
            self.log_message("Configuration loaded from file - refreshing status tabs")
        if hasattr(self, 'traffic_tree'):
            self.refresh_vpn_traffic_status()


    def load_config_file(self):
        """Read and parse the chosen config file in the background."""
        path = self.input_file.get()
        if not path:
            messagebox.showerror("Error", "No config file selected")
            return
        self.output_combo.config(state="disabled")
        self.generate_output_button.config(state="disabled")
        self._update_source_buttons()
        self._remember_source()
        self.log_message(f"Loading config from {path}...")
        # Tk variables are read here, on the Tk thread, and passed in.
        self._ensure_parser_exists()
        Thread(target=self._load_config_file,
               args=(path, os.path.splitext(os.path.basename(path))[0]), daemon=True).start()

    def toggle_connection(self):
        """The Connect / Disconnect button."""
        if self.parser and (self.parser.is_connected(self.selected_device.get())
                            or (self.parser.is_connected() and self.input_source.get() == "file")):
            self.disconnect_device()
        else:
            self.connect_device()

    def _start_device_job(self, label, work):
        """Run a connect, fetch or disconnect, with the buttons held until it ends."""
        self._device_busy = True
        self._update_source_buttons()

        def done():
            self._device_busy = False
            self._connection_changed()
        self.run_device_job(label, work, then=done)

    def connect_device(self):
        """Open a session to the selected device, without fetching anything."""
        device = self.selected_device.get()
        if not device:
            messagebox.showerror("Error", "No device selected")
            return
        self._ensure_parser_exists()
        self.log_message(f"Connecting to {device}...")

        def work():
            if self.parser.connect(device) is None:
                raise ConnectionError(self.parser.last_connect_error or "see the Log tab")
        self._start_device_job(f"Connecting to {device}", work)

    def disconnect_device(self):
        """Close the session."""
        if not (self.parser and self.parser.is_connected()):
            return
        self._start_device_job("Disconnecting", self.parser.disconnect)

    def get_config(self):
        """Fetch the selected device's config, connecting first if needed."""
        device = self.selected_device.get()
        if not device:
            messagebox.showerror("Error", "No device selected")
            return
        self.output_combo.config(state="disabled")
        self.generate_output_button.config(state="disabled")
        self._ensure_parser_exists()
        self.log_message(f"Getting the configuration from {device}...")
        self._start_device_job(f"Getting the configuration from {device}",
                               lambda: self._connect_and_parse(device))

    def _connect_and_parse(self, device):
        """In the background: fetch and parse, then fill the window on the Tk thread."""
        config_lines = self.parser.fetch_live_config(device)
        if not config_lines:
            reason = self.parser.last_connect_error
            self._show_error("Error", "Could not get the configuration from the device"
                             + (f":\n{reason}" if reason else ". See the Log tab for each attempt."))
            return
        success, vrf_list = self.parser.parse_configuration(
            config_lines, preview_only=True, device_name=device)
        if success:
            self.on_ui(self._config_loaded, config_lines, vrf_list, from_device=True, name=device)
        else:
            self._show_error("Error", self._parse_failure("Could not parse the device's config"))


    def start_parsing(self, selected_only=False):
        """Start parsing process"""
        if selected_only and not self.selected_vrf.get():
            messagebox.showerror("Error", "No VRF selected")
            return
        
        if not self.last_config:
            messagebox.showerror("Error", "No configuration loaded")
            return
        
        Thread(
            target=self._run_parsing,
            args=(self.selected_vrf.get() if selected_only else None, self._current_device_name()),
            daemon=True
        ).start()


    def _run_parsing(self, selected_vrf, device_name):
        """Threaded parsing handler: writes the output files, then reports on the Tk thread."""
        try:
            success, _ = self.parser.parse_configuration(
                config_source=self.last_config,
                selected_vrf=selected_vrf,
                device_name=device_name
            )
            if not success:
                self._show_error("Error", self._parse_failure("Parsing failed"))
            elif selected_vrf:
                config_date = self.parser.config_parser.get_config_last_change_date(self.last_config)
                output_dir = os.path.join(self.parser.OUTPUT_DIR, 'deployed', selected_vrf)
                suffix = f"_{config_date}" if config_date else ""
                output_filename = os.path.join(output_dir, f"{device_name}-{selected_vrf}{suffix}.txt")
                self.on_ui(self._display_ios_preview_from_file, output_filename)
                self.on_ui(messagebox.showinfo, "Success",
                           f"Parsing completed successfully. Output saved to {output_filename}")
            else:
                self.on_ui(messagebox.showinfo, "Success",
                           "Parsing completed successfully. All VRF outputs saved to files.")
        except Exception as e:
            self._show_error("Error", f"Parsing failed:\n{type(e).__name__}: {e}")


    def browse_output_dir(self):
        """Select output directory"""
        dir = filedialog.askdirectory(title="Select Output Directory")
        if dir:
            self.output_dir.set(dir)
            
                     
    def preview_vrf(self):
        """Preview selected VRF config in proper Cisco format"""
        if not self.selected_vrf.get():
            messagebox.showerror("Error", "No VRF selected")
            return
        
        self.notebook.select(self.preview_text.master)
    
        self.preview_text.config(state=tk.NORMAL)
        self.preview_text.delete(1.0, tk.END)
    
        try:
            config_lines = self.parser.get_vrf_config(self.selected_vrf.get())
            if not config_lines:
                self.preview_text.insert(tk.END, "No configuration available")
                return
            
            # Start with Cisco-style header
            formatted_output = [
                f"! Command: show running-config vrf {self.selected_vrf.get()}",
                "!",
                ""
            ]
        
            # The lines exactly as the router has them: no re-indenting.
            formatted_output.extend(line.rstrip() for line in config_lines)

            # Add Cisco-style footer
            formatted_output.extend(["", "!"])
        
            # Insert the formatted configuration
            self.preview_text.insert(tk.END, '\n'.join(formatted_output))
        
        except Exception as e:
            self.preview_text.insert(tk.END, f"Error: {str(e)}")
    
        self.preview_text.config(state=tk.DISABLED)
    

   
    
############################


    def _display_ios_preview_from_file(self, file_path):
        """Display content of a Cisco IOS config file in the VRF Preview tab."""
        try:
            with open(file_path, 'r') as f:
                content = f.read()
            
            self.preview_text.config(state=tk.NORMAL)
            self.preview_text.delete(1.0, tk.END)
            self.preview_text.insert(tk.END, content)
            self.preview_text.config(state=tk.DISABLED)
            self.notebook.select(self.preview_text.master) # Select "Cisco IOS VRF Preview" tab
        except Exception as e:
            self.log_message(f"Error displaying file {file_path}: {str(e)}")
            messagebox.showerror("Error", f"Error displaying file: {str(e)}")

    def refresh_vpn_status(self, manual_refresh=False):
        """Refresh and display VPN status from crypto session brief"""
        if not hasattr(self, 'vpn_tree'):
            return  # VPN Status tab isn't enabled/built -- nothing to refresh
        # If manually triggered and we have an active connection, fetch fresh data
        if manual_refresh and self.parser and getattr(self.parser, 'current_connection', None):
            self._refresh_from_device("VPN status", self.refresh_vpn_status)
            return
        
        if not hasattr(self.parser, 'last_vpn_status') or not self.parser.last_vpn_status:
            self.log_message("No VPN status data available")
            return
            
        self.vpn_tree.delete(*self.vpn_tree.get_children())
        
        # Get both crypto sessions and interface descriptions
        crypto_sessions = []
        interface_descriptions = {}
        
        for cmd, data in self.parser.last_vpn_status.items():
            if 'show crypto session brief' in cmd and isinstance(data, list):
                crypto_sessions = data
            elif 'show interface description' in cmd and isinstance(data, dict):
                interface_descriptions = data
        
        # Add descriptions to crypto sessions
        for session in crypto_sessions:
            interface = session['interface']
            # Try exact match first
            if interface in interface_descriptions:
                session['description'] = interface_descriptions[interface]
            else:
                # Try tunnel interface variations
                if interface.startswith('Tu') and interface[2:].isdigit():
                    alt_name = f"Tunnel{interface[2:]}"
                elif interface.startswith('Tunnel') and interface[6:].isdigit():
                    alt_name = f"Tu{interface[6:]}"
                else:
                    alt_name = None
                
                if alt_name and alt_name in interface_descriptions:
                    session['description'] = interface_descriptions[alt_name]
                else:
                    session['description'] = 'N/A'
        
        # Configure columns
        self.vpn_tree['columns'] = ('vrf', 'peer', 'interface', 'status', 'uptime', 'description')
        for col in self.vpn_tree['columns']:
            self.vpn_tree.heading(col, text=col.replace('_', ' ').title())
        
        # Add to treeview
        for session in crypto_sessions:
            self.vpn_tree.insert('', 'end', values=(
                session.get('vrf', ''),
                session.get('peer', ''),
                session.get('interface', ''),
                session.get('status', ''),
                session.get('uptime', ''),
                session.get('description', 'N/A')
            ))
        
        # Color coding
        self.vpn_tree.tag_configure('active', foreground='green')
        self.vpn_tree.tag_configure('inactive', foreground='red')
        
        for item in self.vpn_tree.get_children():
            status = self.vpn_tree.item(item, 'values')[3].upper()
            tags = ('active',) if 'UA' in status or 'A-' in status else ('inactive',)
            self.vpn_tree.item(item, tags=tags)

        
    
    def refresh_bgp_status(self, manual_refresh=False):
        """Refresh and display BGP session status by VRF"""
        if not hasattr(self, 'bgp_tree'):
            return  # BGP Status tab isn't enabled/built -- nothing to refresh
        # If manually triggered and we have an active connection, fetch fresh data
        if manual_refresh and self.parser and getattr(self.parser, 'current_connection', None):
            self._refresh_from_device("BGP status", self.refresh_bgp_status)
            return
        
        if not hasattr(self.parser, 'last_bgp_status') or not self.parser.last_bgp_status:
            self.log_message("No BGP status data available")
            return
        
        self.log_message(f"Refreshing BGP status with {len(self.parser.last_bgp_status)} VRFs") 

        # Clear existing tree items
        self.bgp_tree.delete(*self.bgp_tree.get_children())
    
        # Collect and sort all BGP peers
        all_peers = []
        for vrf, peers in self.parser.last_bgp_status.items():
            self.log_message(f"Processing VRF {vrf} with {len(peers) if isinstance(peers, list) else 1} entries")
            if isinstance(peers, list):  # Skip error messages
                for peer in peers:
                    peer['vrf'] = vrf
                    all_peers.append(peer)
            else:
                self.log_message(f"VRF {vrf} has non-list data: {peers}")
        
        # Sort by VRF and neighbor IP
        all_peers.sort(key=lambda p: (p['vrf'], p['neighbor']))

        # Populate treeview
        for peer in all_peers:
            self.bgp_tree.insert('', 'end', values=(
                peer.get('vrf', ''),
                peer.get('neighbor', ''),
                peer.get('remote_as', ''),
                peer.get('uptime', ''),
                peer.get('state', ''),
                peer.get('prefixes', '')
            ))

        # Color coding
        self.bgp_tree.tag_configure('established', foreground='green')
        self.bgp_tree.tag_configure('idle', foreground='red')
        self.bgp_tree.tag_configure('active', foreground='orange')

        for item in self.bgp_tree.get_children():
            state = self.bgp_tree.item(item, 'values')[4].lower()
            if state == 'established':
                tags = ('established',)
            elif state == 'idle':
                tags = ('idle',)
            else:
                tags = ('active',)
            self.bgp_tree.item(item, tags=tags)


    def run_output_action(self):
        """Execute the selected file output action."""
        action = self.output_action.get()
        self.log_message(f"=== run_output_action called with: '{action}' ===")
        
        if action == "Cisco IOS VRF Output":
            self.start_parsing(True)
        elif action == "Cisco IOS All VRF Output":
            self.start_parsing(False)
        elif action == "JSON VRF Output":
            self.generate_json_for_selected()
        elif action == "JSON All VRF Output":
            self.generate_json_for_all_vrfs()
        elif action == "Generate VPN Rollback":  # Fixed: Capital 'R' to match dropdown
            self.log_message("Matched 'Generate VPN Rollback' - calling generate_rollback()")
            self.generate_rollback()
        else:
            self.log_message(f"ERROR: Unknown action '{action}'")
            messagebox.showerror("Error", f"Unknown output action: {action}")


    def generate_json_for_selected(self):
        if not self.selected_vrf.get():
            messagebox.showerror("Error", "No VRF selected")
            return
        if not self.parser:
            messagebox.showerror("Error", "No configuration parsed")
            return

        json_output = self.parser.generate_vrf_json(self.selected_vrf.get())
        
        device_name = self._current_device_name()
        config_date = self.parser.config_parser.get_config_last_change_date(self.last_config)
        
        output_dir = os.path.join(self.parser.OUTPUT_DIR, 'json')
        os.makedirs(output_dir, exist_ok=True)
        
        if config_date:
            output_file = os.path.join(output_dir, f"{device_name}-{self.selected_vrf.get()}_{config_date}.json")
        else:
            output_file = os.path.join(output_dir, f"{device_name}-{self.selected_vrf.get()}.json")
            
        if output_file:
            with open(output_file, 'w') as f:
                f.write(json_output)
            messagebox.showinfo("Success", f"JSON output saved to {output_file}")
            
            # Display in Cisco IOS VRF Preview tab
            self.preview_text.config(state=tk.NORMAL)
            self.preview_text.delete(1.0, tk.END)
            self.preview_text.insert(tk.END, json_output)
            self.preview_text.config(state=tk.DISABLED)
            self.notebook.select(self.preview_text.master)


    def generate_json_for_all_vrfs(self):
        """Generate JSON output for all VRFs in separate files with same structure as Cisco IOS"""
        if not self.parser:
            messagebox.showerror("Error", "No configuration parsed")
            return
        
        # Check if we have VRF data - it's stored in config_parser.vrfs
        if not hasattr(self.parser.config_parser, 'vrfs') or not self.parser.config_parser.vrfs:
            messagebox.showerror("Error", "No VRFs found to export. Please parse a configuration first.")
            return
    
        try:
            device_name = self._current_device_name()
            config_date = self.parser.config_parser.get_config_last_change_date(self.last_config)
            
            # Create output directory structure identical to Cisco IOS All VRF Output
            base_output_dir = os.path.join(self.parser.OUTPUT_DIR, 'deployed')
            
            vrf_count = 0
            exported_vrfs = []
            
            for vrf_name, vrf_data in self.parser.config_parser.vrfs.items():
                # Create VRF-specific directory (same as Cisco IOS output structure)
                vrf_output_dir = os.path.join(base_output_dir, 'json', vrf_name)
                os.makedirs(vrf_output_dir, exist_ok=True)
                
                # Create a copy to avoid modifying original data
                data_to_dump = vrf_data.copy()
                
                # Convert sets to lists for JSON serialization
                for key, value in data_to_dump.items():
                    if isinstance(value, set):
                        data_to_dump[key] = list(value)
    
                # Populate content for route-maps and prefix-lists
                if 'route_maps' in data_to_dump:
                    data_to_dump['route_maps'] = {rm: self.parser.config_parser.route_maps.get(rm, []) for rm in data_to_dump['route_maps']}
                if 'prefix_lists' in data_to_dump:
                    data_to_dump['prefix_lists'] = {pf: self.parser.config_parser.prefix_lists.get(pf, []) for pf in data_to_dump['prefix_lists']}
                
                # Remove duplicate tunnel interfaces key
                if 'tunnel_interfaces' in data_to_dump:
                    del data_to_dump['tunnel_interfaces']
                
                # Generate filename identical to Cisco IOS output but with .json extension
                if config_date:
                    output_file = os.path.join(vrf_output_dir, f"{device_name}-{vrf_name}_{config_date}.json")
                else:
                    output_file = os.path.join(vrf_output_dir, f"{device_name}-{vrf_name}.json")
                
                # Write individual VRF JSON file
                with open(output_file, 'w') as f:
                    json.dump(data_to_dump, f, indent=2)
                
                vrf_count += 1
                exported_vrfs.append({
                    'vrf_name': vrf_name,
                    'file_path': output_file,
                    'file_name': os.path.basename(output_file)
                })
                
                self.log_message(f"Exported VRF '{vrf_name}' to {output_file}")
            
            # Create a summary file in the base directory
            summary_data = {
                'metadata': {
                    'device_name': device_name,
                    'config_date': config_date,
                    'export_timestamp': datetime.now().isoformat(),
                    'total_vrfs': vrf_count,
                    'base_output_directory': base_output_dir
                },
                'exported_vrfs': exported_vrfs
            }
            
            summary_file = os.path.join(base_output_dir, 'json', f"{device_name}-all_vrfs_json_export_summary.json")
            with open(summary_file, 'w') as f:
                json.dump(summary_data, f, indent=2)
            
            # Display the summary in preview tab
            self.preview_text.config(state=tk.NORMAL)
            self.preview_text.delete(1.0, tk.END)
            self.preview_text.insert(tk.END, "JSON All VRF Export Summary\n")
            self.preview_text.insert(tk.END, "===========================\n")
            self.preview_text.insert(tk.END, f"Device: {device_name}\n")
            self.preview_text.insert(tk.END, f"Config Date: {config_date or 'N/A'}\n")
            self.preview_text.insert(tk.END, f"Base Output Directory: {base_output_dir}\n")
            self.preview_text.insert(tk.END, f"Total VRFs Exported: {vrf_count}\n\n")
            self.preview_text.insert(tk.END, "Exported VRFs:\n")
            for vrf_info in exported_vrfs:
                self.preview_text.insert(tk.END, f"  - {vrf_info['vrf_name']}: {vrf_info['file_name']}\n")
            self.preview_text.insert(tk.END, f"\nSummary file: {os.path.basename(summary_file)}")
            self.preview_text.config(state=tk.DISABLED)
            self.notebook.select(self.preview_text.master)
            
            messagebox.showinfo("Success", 
                              f"All VRF JSON output completed!\n\n"
                              f"Total VRFs exported: {vrf_count}\n"
                              f"Base output directory: {base_output_dir}/json/\n\n"
                              f"Each VRF saved in its own subdirectory with naming:\n"
                              f"{device_name}-<vrf_name>_{config_date or ''}.json")
            
        except Exception as e:
            self.log_message(f"Error generating all VRF JSON: {str(e)}")
            messagebox.showerror("Error", f"Failed to generate all VRF JSON:\n{str(e)}")

   
    def generate_rollback(self):
        """Generate rollback script for selected VRF"""
        self.log_message("=== Starting Rollback Generation ===")
        
        if not self.selected_vrf.get():
            self.log_message("ERROR: No VRF selected")
            messagebox.showerror("Error", "No VRF selected")
            return
        
        self.log_message(f"Selected VRF: {self.selected_vrf.get()}")
        
        if not self.last_config:
            self.log_message("ERROR: No configuration loaded")
            messagebox.showerror("Error", "No configuration loaded")
            return
        
        self.log_message(f"Config loaded: {len(self.last_config)} lines")
        
        try:
            # Ensure parser exists
            self.log_message("Ensuring parser exists...")
            self._ensure_parser_exists()
            self.log_message(f"Parser exists: {self.parser is not None}")
            
            # First ensure we have parsed the config
            device_name = self._current_device_name()
            self.log_message(f"Device name: {device_name}")
            self.log_message("Parsing configuration...")
            
            success, _ = self.parser.parse_configuration(self.last_config, preview_only=True, device_name=device_name)
            self.log_message(f"Parse result: {success}")
            
            if not success:
                messagebox.showerror("Error", self._parse_failure("Failed to parse configuration"))
                return
            
            self.log_message("Generating rollback script...")
            
            # Check what VRFs are available
            available_vrfs = list(self.parser.config_parser.vrfs.keys())
            self.log_message(f"Available VRFs after parse: {available_vrfs}")
            self.log_message(f"Looking for VRF: '{self.selected_vrf.get()}'")
            
            rollback_commands = self.parser.generate_rollback_script(self.selected_vrf.get())
            self.log_message(f"Rollback commands generated: {rollback_commands is not None}")
            
            if rollback_commands:
                self.log_message(f"Generated {len(rollback_commands)} rollback commands")
            
            if not rollback_commands:
                self.log_message("ERROR: Failed to generate rollback script (empty result)")
                messagebox.showerror("Error", "Failed to generate rollback script")
                return
            
            # Ask for output file
            output_file = filedialog.asksaveasfilename(
                title="Save Rollback Script",
                defaultextension=".txt",
                filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
                initialfile=f"rollback_vrf_{self.selected_vrf.get()}.txt"
            )
            
            if output_file:  # User didn't cancel
                with open(output_file, 'w') as f:
                    f.write('\n'.join(rollback_commands))
                
                self.log_message(f"Rollback script saved to {output_file}")
                
                # Preview the rollback script
                self.preview_text.config(state=tk.NORMAL)
                self.preview_text.delete(1.0, tk.END)
                self.preview_text.insert(tk.END, '\n'.join(rollback_commands))
                self.preview_text.config(state=tk.DISABLED)
                
                messagebox.showinfo("Success", f"Rollback script saved to:\n{output_file}")
                
        except Exception as e:
            self.log_message(f"Error generating rollback script: {str(e)}")
            messagebox.showerror("Error", f"Failed to generate rollback script:\n{str(e)}")



###### START - Button option available in "VPN Fraffic flow tab"

    def export_traffic_data(self, format='csv'):
        """Export VPN traffic data to file"""
        traffic_data = self.parser.vpn_monitor.get_vpn_traffic_flow()
        if not traffic_data:
            messagebox.showerror("Error", "No VPN traffic data to export")
            return
        
        filename = filedialog.asksaveasfilename(
            defaultextension=f".{format}",
            filetypes=[("CSV Files", "*.csv"), ("JSON Files", "*.json")],
            title=f"Export VPN Traffic Data as {format.upper()}"
        )
        
        if not filename:
            return
        
        try:
            if format == 'csv':
                with open(filename, 'w', newline='') as f:
                    writer = csv.writer(f)
                    writer.writerow(['VRF', 'Peer', 'Interface', 'Description', 'Local Ident', 'Remote Ident', 'Packets Encrypted', 'Packets Decrypted', 'Timestamp'])
                    for session in traffic_data:
                        writer.writerow([
                            session.get('vrf', ''),
                            session.get('peer', ''),
                            session.get('interface', ''),
                            session.get('description', ''),
                            session.get('local_ident', ''),
                            session.get('remote_ident', ''),
                            session.get('pkts_encrypt', ''),
                            session.get('pkts_decrypt', ''),
                            datetime.now().isoformat()
                        ])
            else:  # JSON
                export_data = {
                    'timestamp': datetime.now().isoformat(),
                    'sessions': traffic_data
                }
                with open(filename, 'w') as f:
                    json.dump(export_data, f, indent=2)
            
            messagebox.showinfo("Success", f"VPN traffic data exported to {filename}")
        except Exception as e:
            messagebox.showerror("Export Failed", str(e))


    def refresh_vpn_traffic_status(self, manual_refresh=False):
        """Refresh and display VPN traffic flow."""
        if not hasattr(self, 'traffic_tree'):
            return  # VPN Traffic Flow tab isn't enabled/built -- nothing to refresh
        self.traffic_status_label.config(text="Status: Refreshing...")
        self.log_message("=== Refreshing VPN Traffic Status ===")
        
        if not self.parser:
            self.log_message("Parser not initialized")
            self.traffic_tree.delete(*self.traffic_tree.get_children())
            self.traffic_tree.insert('', 'end', values=("Error", "Parser not initialized", "", "", "", "", "", ""))
            self.traffic_status_label.config(text="Status: Parser not initialized")
            return
        
        # If manually triggered and we have an active connection, fetch fresh data
        if manual_refresh and getattr(self.parser, 'current_connection', None):
            self._refresh_from_device("VPN traffic data", self.refresh_vpn_traffic_status)
            return
            
        # Clear existing data
        self.traffic_tree.delete(*self.traffic_tree.get_children())
        
        # Check if we have VPN status data
        if not hasattr(self.parser, 'last_vpn_status'):
            self.log_message("No VPN status data available")
            self.traffic_tree.insert('', 'end', values=("No Data", "Fetch config first", "", "", "", "", "", ""))
            self.traffic_status_label.config(text="Status: No VPN data - Fetch config first")
            return
            
        if not self.parser.last_vpn_status:
            self.log_message("VPN status data is empty")
            self.traffic_tree.insert('', 'end', values=("Empty", "No VPN sessions found", "", "", "", "", "", ""))
            self.traffic_status_label.config(text="Status: No VPN sessions")
            return
        
        # Debug: Show what commands we have data for
        self.log_message(f"Available VPN status commands: {list(self.parser.last_vpn_status.keys())}")
        
        try:
            traffic_data = self.parser.vpn_monitor.get_vpn_traffic_flow()
            
            if not traffic_data:
                self.log_message("No VPN traffic data returned by parser")
                self.traffic_tree.insert('', 'end', values=(
                    "No Traffic", "No IPSec sessions active", "", "", "", "", "", ""
                ))
                self.traffic_status_label.config(text="Status: No IPSec traffic")
                return
            
            self.log_message(f"Displaying {len(traffic_data)} VPN traffic sessions")
            
            # Add to treeview
            for session in traffic_data:
                self.traffic_tree.insert('', 'end', values=(
                    session.get('vrf', 'N/A'),
                    session.get('peer', 'N/A'),
                    session.get('interface', 'N/A'),
                    session.get('description', 'N/A'),
                    session.get('local_ident', 'N/A'),
                    session.get('remote_ident', 'N/A'),
                    session.get('pkts_encrypt', 'N/A'),
                    session.get('pkts_decrypt', 'N/A')
                ))
                
            self.log_message(f"Successfully displayed {len(traffic_data)} traffic sessions")
            self.traffic_status_label.config(text=f"Status: Showing {len(traffic_data)} IPSec sessions")
                
        except Exception as e:
            error_msg = f"Error refreshing VPN traffic: {str(e)}"
            self.log_message(error_msg)
            self.traffic_tree.insert('', 'end', values=(
                "Error", str(e), "", "", "", "", "", ""
            ))
            self.traffic_status_label.config(text="Status: Error - see log")


    def show_vpn_traffic_debug(self):
        """Show detailed debug information about VPN traffic data"""
        self.log_message("=== VPN Traffic Debug Information ===")
        
        if not self.parser:
            self.log_message("Parser not available")
            return
            
        if not hasattr(self.parser, 'last_vpn_status'):
            self.log_message("No VPN status data available")
            return
            
        self.log_message(f"VPN status data keys: {list(self.parser.last_vpn_status.keys())}")
        
        # Check each command's data
        for cmd, data in self.parser.last_vpn_status.items():
            self.log_message(f"Command: {cmd}")
            self.log_message(f"  Type: {type(data)}")
            
            if isinstance(data, list):
                self.log_message(f"  List length: {len(data)}")
                if data and len(data) > 0:
                    self.log_message(f"  First item: {data[0]}")
                    
            elif isinstance(data, dict):
                self.log_message(f"  Dict keys: {list(data.keys())}")
                if data:
                    sample_key = list(data.keys())[0]
                    self.log_message(f"  Sample value: {data[sample_key]}")
                    
            elif isinstance(data, str):
                # This should only happen for error messages
                self.log_message(f"  Error message: {data}")


    def test_vpn_traffic_data_flow(self):
        """Test method to verify VPN traffic data flow"""
        self.log_message("=== Testing VPN Traffic Data Flow ===")
        
        if not self.parser or not hasattr(self.parser, 'last_vpn_status'):
            self.log_message("No parser or VPN status data available")
            return
        
        # Check if we have the IPSec SA data
        ipsec_data = self.parser.last_vpn_status.get('show crypto ipsec sa')
        if ipsec_data and isinstance(ipsec_data, list):
            self.log_message(f"IPSec SA data found: {len(ipsec_data)} sessions")
            self.log_message(f"Sample session: {ipsec_data[0] if ipsec_data else 'None'}")
        else:
            self.log_message("No IPSec SA data found or wrong type")
            return
        
        # Test the get_vpn_traffic_flow method
        traffic_data = self.parser.vpn_monitor.get_vpn_traffic_flow()
        self.log_message(f"Traffic flow data: {len(traffic_data)} sessions")
        if traffic_data:
            self.log_message(f"Sample traffic session: {traffic_data[0]}")


######## END   - Button option available in "VPN Fraffic flow" tab


######## START - Button options available in "VRF Summary" tab

    
    
    def refresh_vrf_summary(self):
        """Refresh the VRF summary table"""
        if not hasattr(self, 'parser') or not self.parser:
            self.summary_status_label.config(text="Status: No parser available - Load configuration first")
            return
        
        # Clear existing data
        self.summary_tree.delete(*self.summary_tree.get_children())
        
        self.summary_status_label.config(text="Status: Generating VRF summaries...")
        
        try:
            summaries = self.parser.get_vrf_summaries()
            
            if not summaries:
                self.summary_tree.insert('', 'end', values=("No VRFs", "Load config first", "", "", "", "", "", "", "", "", "", "", ""))
                self.summary_status_label.config(text="Status: No VRFs found - Parse configuration first")
                return
            
            # Add summaries to treeview
            for summary in summaries:
                values = (
                    summary['vrf_name'],
                    summary['site_role'],
                    summary['tunnel_interfaces'],
                    summary['interface_count'],
                    'Yes' if summary['has_inside_nat'] else 'No',
                    'Yes' if summary['has_outside_nat'] else 'No',
                    'Yes' if summary['has_dynamic_nat'] else 'No',
                    summary['total_nat_rules'],
                    summary['acl_count'],
                    'Yes' if summary['bgp_configured'] else 'No',
                    summary['static_route_count'],
                    summary['ipsec_profiles'],
                    summary['migration_complexity']
                )
                item = self.summary_tree.insert('', 'end', values=values)
                
                # Color code by complexity
                complexity = summary['migration_complexity']
                if complexity >= 5:
                    self.summary_tree.item(item, tags=('high',))
                elif complexity >= 3:
                    self.summary_tree.item(item, tags=('medium',))
                else:
                    self.summary_tree.item(item, tags=('low',))
            
            # Configure tags for color coding
            self.summary_tree.tag_configure('high', background='#ffcccc', foreground='black')  # Light red
            self.summary_tree.tag_configure('medium', background='#fff0cc', foreground='black')  # Light yellow
            self.summary_tree.tag_configure('low', background='#ccffcc', foreground='black')  # Light green
            
            self.summary_status_label.config(text=f"Status: Showing {len(summaries)} VRFs - Double-click for details")
            
        except Exception as e:
            self.summary_status_label.config(text=f"Status: Error - {str(e)}")
            self.log_message(f"Error generating VRF summaries: {str(e)}")
    
    def sort_by_complexity(self):
        """Sort the summary table by migration complexity"""
        if not hasattr(self, 'parser') or not self.parser:
            return
        
        try:
            summaries = self.parser.get_vrf_summaries()
            sorted_summaries = sorted(summaries, key=lambda x: x['migration_complexity'], reverse=True)
            
            # Clear and repopulate
            self.summary_tree.delete(*self.summary_tree.get_children())
            
            for summary in sorted_summaries:
                values = (
                    summary['vrf_name'],
                    summary['site_role'],
                    summary['tunnel_interfaces'],
                    summary['interface_count'],
                    'Yes' if summary['has_inside_nat'] else 'No',
                    'Yes' if summary['has_outside_nat'] else 'No',
                    'Yes' if summary['has_dynamic_nat'] else 'No',
                    summary['total_nat_rules'],
                    summary['acl_count'],
                    'Yes' if summary['bgp_configured'] else 'No',
                    summary['static_route_count'],
                    summary['ipsec_profiles'],
                    summary['migration_complexity']
                )
                item = self.summary_tree.insert('', 'end', values=values)
                
                complexity = summary['migration_complexity']
                if complexity >= 5:
                    self.summary_tree.item(item, tags=('high',))
                elif complexity >= 3:
                    self.summary_tree.item(item, tags=('medium',))
                else:
                    self.summary_tree.item(item, tags=('low',))
                    
            self.summary_status_label.config(text="Status: Sorted by complexity (high to low)")
            
        except Exception as e:
            self.summary_status_label.config(text=f"Status: Error sorting - {str(e)}")
    
    def on_summary_double_click(self, event):
        """Show detailed VRF information when double-clicked"""
        item = self.summary_tree.selection()[0] if self.summary_tree.selection() else None
        if item:
            vrf_name = self.summary_tree.item(item, 'values')[0]
            self.selected_vrf.set(vrf_name)
            self.preview_vrf()  # Show the detailed config
            self.notebook.select(self.preview_text.master)  # Switch to Cisco IOS Preview tab

    def on_bgp_double_click(self, event):
        """Show detailed VRF information when double-clicked"""
        item = self.bgp_tree.selection()[0] if self.bgp_tree.selection() else None
        if item:
            vrf_name = self.bgp_tree.item(item, 'values')[0]
            self.selected_vrf.set(vrf_name)
            self.preview_vrf()  # Show the detailed config
            self.notebook.select(self.preview_text.master)  # Switch to Cisco IOS Preview tab

    def on_vpn_double_click(self, event):
        """Show detailed VRF information when double-clicked"""
        item = self.vpn_tree.selection()[0] if self.vpn_tree.selection() else None
        if item:
            vrf_name = self.vpn_tree.item(item, 'values')[0]
            self.selected_vrf.set(vrf_name)
            self.preview_vrf()  # Show the detailed config
            self.notebook.select(self.preview_text.master)  # Switch to Cisco IOS Preview tab

    def on_traffic_double_click(self, event):
        """Show detailed VRF information when double-clicked"""
        item = self.traffic_tree.selection()[0] if self.traffic_tree.selection() else None
        if item:
            vrf_name = self.traffic_tree.item(item, 'values')[0]
            self.selected_vrf.set(vrf_name)
            self.preview_vrf()  # Show the detailed config
            self.notebook.select(self.preview_text.master)  # Switch to Cisco IOS Preview tab
    
    def export_vrf_summary(self):
        """Export VRF summary to CSV"""
        if not hasattr(self, 'parser') or not self.parser:
            messagebox.showerror("Error", "No VRF data available to export")
            return
        
        filename = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV Files", "*.csv"), ("All Files", "*.*")],
            title="Export VRF Summary"
        )
        
        if not filename:
            return
        
        try:
            summaries = self.parser.get_vrf_summaries()
            
            with open(filename, 'w', newline='') as f:
                writer = csv.writer(f)
                # Write header
                writer.writerow([
                    'VRF Name', 'Site Role', 'Tunnel Interfaces', 'Total Interfaces',
                    'Inside NAT', 'Outside NAT', 'Dynamic NAT', 'Total NAT Rules',
                    'ACL Count', 'BGP Configured', 'Static Routes', 'IPSec Profiles',
                    'Migration Complexity', 'Export Timestamp'
                ])
                
                # Write data
                for summary in summaries:
                    writer.writerow([
                        summary['vrf_name'],
                        summary['site_role'],
                        summary['tunnel_interfaces'],
                        summary['interface_count'],
                        'Yes' if summary['has_inside_nat'] else 'No',
                        'Yes' if summary['has_outside_nat'] else 'No',
                        'Yes' if summary['has_dynamic_nat'] else 'No',
                        summary['total_nat_rules'],
                        summary['acl_count'],
                        'Yes' if summary['bgp_configured'] else 'No',
                        summary['static_route_count'],
                        summary['ipsec_profiles'],
                        summary['migration_complexity'],
                        datetime.now().isoformat()
                    ])
            
            messagebox.showinfo("Success", f"VRF summary exported to {filename}")
            
        except Exception as e:
            messagebox.showerror("Export Failed", str(e))


###############END VRF Summary tab functions

#
