import asyncio
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from winsdk.windows.devices.enumeration import DeviceInformation, DeviceWatcher, DeviceWatcherStatus
from winsdk.windows.media.audio import AudioPlaybackConnection, AudioPlaybackConnectionOpenResultStatus, AudioPlaybackConnectionState
from winsdk.windows.devices.bluetooth import BluetoothDevice, BluetoothConnectionStatus
from winsdk.windows.foundation import Uri
from winsdk.windows.system import Launcher

# --- Configuration ---
THEME_BG = "#212121"
THEME_ACCENT = "#181818"
THEME_TEXT = "#FFFFFF"
THEME_HIGHLIGHT = "#333333"
THEME_BUTTON = "#0078D7"

# --- Backend: Bluetooth Audio Sink ---

class BluetoothManager:
    def __init__(self, loop, update_ui_callback):
        self.loop = loop
        self.update_ui_callback = update_ui_callback
        self.devices = {}  # id -> DeviceInformation
        self.connections = {}  # id -> AudioPlaybackConnection
        self.watcher = None

    def start_watcher(self):
        selector = AudioPlaybackConnection.get_device_selector()
        self.watcher = DeviceInformation.create_watcher(selector, [])
        self.watcher.add_added(self._on_device_added)
        self.watcher.add_updated(self._on_device_updated)
        self.watcher.add_removed(self._on_device_removed)
        self.watcher.start()

    def _on_device_added(self, watcher, device_info):
        self.devices[device_info.id] = device_info
        self.loop.call_soon_threadsafe(self.update_ui_callback, "add", device_info)

    def _on_device_updated(self, watcher, device_update):
        if device_update.id in self.devices:
            self.devices[device_update.id].update(device_update)
            self.loop.call_soon_threadsafe(self.update_ui_callback, "update", self.devices[device_update.id])

    def _on_device_removed(self, watcher, device_update):
        if device_update.id in self.devices:
            del self.devices[device_update.id]
            self.loop.call_soon_threadsafe(self.update_ui_callback, "remove", device_update.id)

    async def toggle_connection(self, device_id):
        if device_id in self.connections:
            # Disconnect
            connection = self.connections[device_id]
            connection.close()
            del self.connections[device_id]
            return "Disconnected"
        else:
            # Connect
            try:
                connection = AudioPlaybackConnection.try_create_from_id(device_id)
                if not connection:
                    return "Failed to create connection object"
                
                # Handle state changes
                connection.add_state_changed(self._on_connection_state_changed)
                
                # print("DEBUG: Calling open_async()...")
                result = await connection.open_async()
                # print(f"DEBUG: open_async returned: {result.status}")
                
                if result.status == AudioPlaybackConnectionOpenResultStatus.SUCCESS:
                    self.connections[device_id] = connection
                    if connection.state != AudioPlaybackConnectionState.OPENED:
                         # print("DEBUG: State is not OPENED after success, calling start_async...")
                         await connection.start_async()
                    return "Streaming Connected"
                
                elif result.status == AudioPlaybackConnectionOpenResultStatus.DENIED_BY_SYSTEM:
                    # Passive mode: wait for incoming connection
                    self.connections[device_id] = connection
                    # print("DEBUG: Connection denied by system. Waiting for incoming connection...")
                    self.loop.create_task(self._poll_connection_state(connection, device_id))
                    return "Waiting for device to connect..."
                
                else:
                    connection.close()
                    return f"Connection Failed: {result.status.name}"

            except Exception as e:
                import traceback
                traceback.print_exc()
                return f"Error: {str(e)}"

    async def _poll_connection_state(self, connection, device_id):
        # print(f"DEBUG: Starting polling for device {device_id}")
        while device_id in self.connections:
            try:
                # Use BluetoothDevice to check actual connection status
                bt_device = await BluetoothDevice.from_id_async(device_id)
                if bt_device:
                    if bt_device.connection_status == BluetoothConnectionStatus.CONNECTED:
                        # print("DEBUG: BluetoothDevice is CONNECTED!")
                        
                        # Now try to open the audio connection if it's not already
                        if connection.state != AudioPlaybackConnectionState.OPENED:
                            # print("DEBUG: Audio connection not OPENED. Retrying OpenAsync...")
                            open_result = await connection.open_async()
                            # print(f"DEBUG: Retry OpenAsync result: {open_result.status}")
                            
                            if open_result.status == AudioPlaybackConnectionOpenResultStatus.SUCCESS:
                                # print("DEBUG: OpenAsync Success! Calling start_async...")
                                await connection.start_async()
                                self.loop.call_soon_threadsafe(self.update_ui_callback, "status_update", (device_id, "Streaming Connected"))
                                break
                            else:
                                # print(f"DEBUG: OpenAsync failed with {open_result.status}. Trying start_async directly...")
                                await connection.start_async()
                                # Check state again
                                if connection.state == AudioPlaybackConnectionState.OPENED:
                                     self.loop.call_soon_threadsafe(self.update_ui_callback, "status_update", (device_id, "Streaming Connected"))
                                     break
                # else:
                    # print("DEBUG: Could not get BluetoothDevice")

            except Exception as e:
                print(f"Polling error: {e}")
            await asyncio.sleep(2)

    def _on_connection_state_changed(self, sender, args):
        # print(f"DEBUG: Connection state changed to: {sender.state}")
        if sender.state == AudioPlaybackConnectionState.OPENED:
             # print("DEBUG: State is OPENED, ensuring playback started...")
             try:
                 async def start_playback():
                     await sender.start_async()
                 
                 asyncio.run_coroutine_threadsafe(start_playback(), self.loop)
                 self.loop.call_soon_threadsafe(self.update_ui_callback, "status_update", (sender.device_id, "Streaming Connected"))
             except Exception as e:
                 print(f"Error starting playback: {e}")
        elif sender.state == AudioPlaybackConnectionState.CLOSED:
             self.loop.call_soon_threadsafe(self.update_ui_callback, "status_update", (sender.device_id, "Disconnected"))

    async def launch_bluetooth_settings(self):
        uri = Uri("ms-settings:bluetooth")
        await Launcher.launch_uri_async(uri)

# --- Frontend: Tkinter GUI ---

class App(tk.Tk):
    def __init__(self, loop):
        super().__init__()
        self.loop = loop
        self.title("a2dpPC - Bluetooth Speaker")
        self.geometry("400x600")
        self.configure(bg=THEME_BG)
        self.resizable(False, False)

        self.manager = BluetoothManager(loop, self.handle_device_update)
        self.device_widgets = {} # id -> frame

        self._setup_ui()
        
        # Start backend watcher
        self.loop.call_soon_threadsafe(self.manager.start_watcher)

    def _setup_ui(self):
        # Header
        header = tk.Frame(self, bg=THEME_BG, height=60)
        header.pack(fill=tk.X, padx=20, pady=20)
        
        title_frame = tk.Frame(header, bg=THEME_BG)
        title_frame.pack(fill=tk.X)
        
        tk.Label(title_frame, text="Connect", font=("Segoe UI", 24, "bold"), bg=THEME_BG, fg=THEME_TEXT).pack(side=tk.LEFT)
        
        # Pair Button
        pair_btn = tk.Button(title_frame, text="Pair New Device", font=("Segoe UI", 9), bg=THEME_HIGHLIGHT, fg=THEME_TEXT, 
                             activebackground=THEME_BUTTON, activeforeground=THEME_TEXT, relief=tk.FLAT, padx=10, pady=5,
                             command=self._on_pair_click)
        pair_btn.pack(side=tk.RIGHT, pady=5)

        # Subheader
        tk.Label(self, text="Paired devices ready to stream", font=("Segoe UI", 10), bg=THEME_BG, fg="#AAAAAA").pack(anchor=tk.W, padx=20, pady=(0, 10))

        # Device List Container (Scrollable)
        container = tk.Frame(self, bg=THEME_BG)
        container.pack(fill=tk.BOTH, expand=True, padx=10)
        
        self.canvas = tk.Canvas(container, bg=THEME_BG, highlightthickness=0)
        self.scrollbar = ttk.Scrollbar(container, orient="vertical", command=self.canvas.yview)
        self.scrollable_frame = tk.Frame(self.canvas, bg=THEME_BG)

        self.scrollable_frame.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        )

        self.canvas.create_window((0, 0), window=self.scrollable_frame, anchor="nw", width=380) # Fixed width to fit
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        # Footer
        footer = tk.Frame(self, bg=THEME_ACCENT, height=50)
        footer.pack(fill=tk.X, side=tk.BOTTOM)
        tk.Label(footer, text="Ready to receive audio", font=("Segoe UI", 9), bg=THEME_ACCENT, fg="#888888").pack(pady=15)

    def handle_device_update(self, action, data):
        if action == "add":
            self._add_device_row(data)
        elif action == "update":
            pass
        elif action == "remove":
            self._remove_device_row(data)
        elif action == "status_update":
            device_id, status_text = data
            if device_id in self.device_widgets:
                row = self.device_widgets[device_id]
                text_frame = row.winfo_children()[1]
                status_lbl = text_frame.winfo_children()[1]
                
                # Disconnect button is the 3rd child (index 2) if it exists
                disconnect_btn = None
                if len(row.winfo_children()) > 2:
                    disconnect_btn = row.winfo_children()[2]
                
                self._update_status(status_lbl, status_text, disconnect_btn)

    def _add_device_row(self, device_info):
        if device_info.id in self.device_widgets:
            return

        row = tk.Frame(self.scrollable_frame, bg=THEME_BG, height=60)
        row.pack(fill=tk.X, pady=1)
        
        # Hover effect
        def on_enter(e): row.configure(bg=THEME_HIGHLIGHT)
        def on_leave(e): row.configure(bg=THEME_BG)
        row.bind("<Enter>", on_enter)
        row.bind("<Leave>", on_leave)
        row.bind("<Button-1>", lambda e: self._on_device_click(device_info.id, status_lbl))

        # Icon (Music Note placeholder)
        icon_lbl = tk.Label(row, text="🎵", font=("Segoe UI Emoji", 16), bg=THEME_BG, fg=THEME_TEXT)
        icon_lbl.pack(side=tk.LEFT, padx=15)
        
        # Text Container
        text_frame = tk.Frame(row, bg=THEME_BG)
        text_frame.pack(side=tk.LEFT, fill=tk.Y, pady=10)
        
        name_lbl = tk.Label(text_frame, text=device_info.name, font=("Segoe UI", 11), bg=THEME_BG, fg=THEME_TEXT, anchor="w")
        name_lbl.pack(fill=tk.X)
        
        status_lbl = tk.Label(text_frame, text=text_frame, font=("Segoe UI", 9), bg=THEME_BG, fg="#888888", anchor="w")
        status_lbl.config(text="Tap to connect") # Initialize text
        status_lbl.pack(fill=tk.X)

        # Disconnect Button (Initially hidden)
        disconnect_btn = tk.Button(row, text="Disconnect", font=("Segoe UI", 8), bg=THEME_BG, fg="#FF5555",
                                   activebackground=THEME_BG, activeforeground="#FF0000", relief=tk.FLAT,
                                   command=lambda: self._on_disconnect_click(device_info.id, status_lbl, disconnect_btn))
        disconnect_btn.pack(side=tk.RIGHT, padx=10)
        disconnect_btn.pack_forget() # Hide by default

        # Bind events to children too so clicking text works
        for widget in [icon_lbl, text_frame, name_lbl, status_lbl]:
            widget.bind("<Enter>", lambda e: on_enter(e))
            widget.bind("<Leave>", lambda e: on_leave(e))
            widget.bind("<Button-1>", lambda e: self._on_device_click(device_info.id, status_lbl))

        self.device_widgets[device_info.id] = row

    def _remove_device_row(self, device_id):
        if device_id in self.device_widgets:
            self.device_widgets[device_id].destroy()
            del self.device_widgets[device_id]

    def _on_pair_click(self):
        asyncio.run_coroutine_threadsafe(self.manager.launch_bluetooth_settings(), self.loop)

    def _on_device_click(self, device_id, status_lbl):
        # If already connected, clicking the row does nothing (use disconnect button)
        # Or we can keep toggle behavior? User asked for disconnect button.
        # Let's keep toggle behavior on row click for convenience, but button is explicit.
        
        # Find the button to pass to update_status
        row = self.device_widgets[device_id]
        disconnect_btn = row.winfo_children()[2]

        status_lbl.config(text="Connecting...", fg=THEME_BUTTON)
        
        async def connect_task():
            status = await self.manager.toggle_connection(device_id)
            self.after(0, lambda: self._update_status(status_lbl, status, disconnect_btn))

        asyncio.run_coroutine_threadsafe(connect_task(), self.loop)

    def _on_disconnect_click(self, device_id, status_lbl, disconnect_btn):
        async def disconnect_task():
            # Force disconnect
            status = await self.manager.toggle_connection(device_id)
            self.after(0, lambda: self._update_status(status_lbl, status, disconnect_btn))
        
        asyncio.run_coroutine_threadsafe(disconnect_task(), self.loop)

    def _update_status(self, label, text, disconnect_btn=None):
        color = THEME_BUTTON if "Connected" in text else "#888888"
        label.config(text=text, fg=color)
        
        if disconnect_btn:
            if "Streaming Connected" in text:
                disconnect_btn.pack(side=tk.RIGHT, padx=10)
            else:
                disconnect_btn.pack_forget()

# --- Main Entry Point ---

def start_asyncio_loop(loop):
    asyncio.set_event_loop(loop)
    loop.run_forever()

def main():
    # Create a new event loop for the background thread
    loop = asyncio.new_event_loop()
    
    # Start the background thread
    t = threading.Thread(target=start_asyncio_loop, args=(loop,), daemon=True)
    t.start()

    # Start the GUI
    app = App(loop)
    try:
        app.mainloop()
    finally:
        loop.call_soon_threadsafe(loop.stop)

if __name__ == "__main__":
    main()
