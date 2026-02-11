"""Tkinter GUI for controlling Elgato Key Lights with auto-discovery."""

import asyncio
import json
import math
import os
import threading
import tkinter as tk
from tkinter import messagebox
from urllib.request import Request, urlopen
from urllib.error import URLError

from bleak import BleakScanner, BleakClient
from zeroconf import ServiceBrowser, ServiceStateChange, Zeroconf

MDNS_SERVICE = "_elg._tcp.local."
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lights.json")

# Default known lights (update IPs to match your setup)
DEFAULT_LIGHTS = [
    {"name": "Left Light", "ip": "192.168.1.100", "port": 9123},
    {"name": "Right Light", "ip": "192.168.1.101", "port": 9123},
]


def load_config():
    """Load saved lights from config file, or return defaults."""
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r") as f:
            return json.load(f)
    return DEFAULT_LIGHTS[:]


def save_config(lights):
    """Persist light list to config file."""
    with open(CONFIG_FILE, "w") as f:
        json.dump(lights, f, indent=2)


WIFI_SSID = "Your WiFi SSID"


# --- ESP-IDF protobuf helpers (Security0, minimal hand-encoding) ---

def _encode_varint(value):
    """Encode an integer as a protobuf varint."""
    result = []
    while value > 127:
        result.append((value & 0x7F) | 0x80)
        value >>= 7
    result.append(value & 0x7F)
    return bytes(result)


def _encode_field(field_number, wire_type, data):
    """Encode a protobuf field with tag."""
    tag = (field_number << 3) | wire_type
    return _encode_varint(tag) + data


def _encode_varint_field(field_number, value):
    """Encode a varint field."""
    return _encode_field(field_number, 0, _encode_varint(value))


def _encode_bytes_field(field_number, data):
    """Encode a length-delimited (bytes/string/submessage) field."""
    return _encode_field(field_number, 2, _encode_varint(len(data)) + data)


def build_session_request():
    """Build Security0 session establishment request.

    SessionData { sec_ver=SecScheme0(0), sec0=Sec0Payload { msg=S0_Session_Command(0) } }
    """
    sec0_payload = _encode_varint_field(1, 0)  # Sec0Payload.msg = S0_Session_Command = 0
    session_data = (
        _encode_varint_field(2, 0) +           # sec_ver = SecScheme0 = 0
        _encode_bytes_field(10, sec0_payload)   # sec0 (oneof field 10)
    )
    return session_data


def build_wifi_config_set(ssid, passphrase):
    """Build WiFiConfigPayload to set credentials.

    WiFiConfigPayload { msg=TypeCmdSetConfig(0),
        cmd_set_config=CmdSetConfig { ssid=..., passphrase=... } }
    """
    cmd_set_config = (
        _encode_bytes_field(1, ssid.encode()) +
        _encode_bytes_field(2, passphrase.encode())
    )
    wifi_config = (
        _encode_varint_field(1, 0) +                # msg = TypeCmdSetConfig = 0
        _encode_bytes_field(10, cmd_set_config)      # cmd_set_config (oneof field 10)
    )
    return wifi_config


def build_wifi_config_apply():
    """Build WiFiConfigPayload to apply credentials.

    WiFiConfigPayload { msg=TypeCmdApplyConfig(1) }
    """
    return _encode_varint_field(1, 1)  # msg = TypeCmdApplyConfig = 1


async def ble_provision_lights(ssid, passphrase, status_callback):
    """Scan for Elgato lights in BLE provisioning mode and push WiFi credentials."""
    status_callback("Scanning for BLE devices (10s)...")

    devices = await BleakScanner.discover(timeout=10.0)

    # Filter for potential Elgato devices
    elgato_devices = []
    for d in devices:
        name = (d.name or "").lower()
        if "elgato" in name or "key light" in name or "elg" in name:
            elgato_devices.append(d)

    if not elgato_devices:
        status_callback("No Elgato BLE devices found. Is the light in pairing mode?")
        return False

    success = False
    for device in elgato_devices:
        status_callback(f"Connecting to {device.name} ({device.address})...")
        try:
            async with BleakClient(device) as client:
                # Find provisioning characteristics by looking for writable ones
                session_char = None
                config_char = None

                for service in client.services:
                    chars = list(service.characteristics)
                    writable = [c for c in chars if "write" in c.properties]

                    if len(writable) >= 2:
                        # ESP-IDF convention: session char comes before config char
                        # Often there's a proto-ver char first (read-only), then session, then config
                        session_char = writable[0]
                        config_char = writable[1]
                        break

                if not session_char or not config_char:
                    status_callback(f"No provisioning service found on {device.name}")
                    continue

                # Step 1: Establish session (Security0)
                status_callback(f"Establishing session with {device.name}...")
                session_req = build_session_request()
                await client.write_gatt_char(session_char, session_req, response=True)

                # Step 2: Set WiFi config
                status_callback(f"Sending WiFi credentials to {device.name}...")
                config_set = build_wifi_config_set(ssid, passphrase)
                await client.write_gatt_char(config_char, config_set, response=True)

                # Step 3: Apply config
                status_callback(f"Applying config on {device.name}...")
                config_apply = build_wifi_config_apply()
                await client.write_gatt_char(config_char, config_apply, response=True)

                status_callback(f"Provisioned {device.name}! It should join {ssid} shortly.")
                success = True

        except Exception as e:
            status_callback(f"Failed on {device.name}: {e}")

    return success


# --- Dark theme colors ---
BG = "#1e1e2e"
BG_PANEL = "#2a2a3d"
BG_ENTRY = "#3a3a50"
FG = "#e0e0e0"
FG_DIM = "#888899"
ACCENT = "#7c6ff7"
ACCENT_HOVER = "#9d93fa"
GREEN = "#50fa7b"
RED = "#ff5555"


def kelvin_to_rgb(kelvin):
    """Convert color temperature in Kelvin to an (R, G, B) tuple."""
    temp = max(1000, min(kelvin, 12000)) / 100.0

    if temp <= 66:
        r = 255
        g = 99.4708025861 * math.log(temp) - 161.1195681661
        g = max(0, min(255, g))
        if temp <= 19:
            b = 0
        else:
            b = 138.5177312231 * math.log(temp - 10) - 305.0447927307
            b = max(0, min(255, b))
    else:
        r = 329.698727446 * ((temp - 60) ** -0.1332047592)
        r = max(0, min(255, r))
        g = 288.1221695283 * ((temp - 60) ** -0.0755148492)
        g = max(0, min(255, g))
        b = 255

    return int(r), int(g), int(b)


class GradientBar(tk.Canvas):
    """A canvas that draws a horizontal gradient with a position marker."""

    def __init__(self, parent, width=220, height=24, **kwargs):
        super().__init__(parent, width=width, height=height,
                         highlightthickness=0, bg=BG_PANEL, **kwargs)
        self._width = width
        self._height = height
        self._colors = []
        self._position = 0.0  # 0.0 to 1.0

    def set_gradient(self, colors):
        """Set gradient as a list of hex color strings (left to right)."""
        self._colors = colors
        self._draw()

    def set_position(self, fraction):
        """Set marker position as a fraction 0.0–1.0."""
        self._position = max(0.0, min(1.0, fraction))
        self._draw()

    def _draw(self):
        self.delete("all")
        if not self._colors:
            return

        bar_y0 = 4
        bar_y1 = self._height - 4
        num_steps = self._width
        num_colors = len(self._colors)

        for x in range(num_steps):
            t = x / max(num_steps - 1, 1)
            seg = t * (num_colors - 1)
            i = int(seg)
            f = seg - i
            if i >= num_colors - 1:
                i = num_colors - 2
                f = 1.0

            c1 = self._colors[i]
            c2 = self._colors[i + 1]
            r = int(int(c1[1:3], 16) * (1 - f) + int(c2[1:3], 16) * f)
            g = int(int(c1[3:5], 16) * (1 - f) + int(c2[3:5], 16) * f)
            b = int(int(c1[5:7], 16) * (1 - f) + int(c2[5:7], 16) * f)
            color = f"#{r:02x}{g:02x}{b:02x}"
            self.create_line(x, bar_y0, x, bar_y1, fill=color)

        # Round corners overlay
        self.create_rectangle(0, bar_y0, 3, bar_y1, fill=BG_PANEL, outline=BG_PANEL)
        self.create_rectangle(self._width - 3, bar_y0, self._width, bar_y1, fill=BG_PANEL, outline=BG_PANEL)

        # Marker
        mx = int(self._position * (self._width - 1))
        self.create_oval(mx - 6, 0, mx + 6, self._height - 1,
                         fill="white", outline="#333333", width=2)


class LightPanel:
    """Controls for a single Key Light with gradient visuals."""

    def __init__(self, parent, name, ip, port, on_remove):
        self.base_url = f"http://{ip}:{port}/elgato/lights"
        self.name = name
        self.ip = ip
        self.port = port
        self._sending = False

        self.frame = tk.Frame(parent, bg=BG_PANEL, padx=15, pady=12)
        self.frame.pack(fill="x", padx=12, pady=6)

        # Header row
        header = tk.Frame(self.frame, bg=BG_PANEL)
        header.pack(fill="x")

        tk.Label(header, text=name, font=("Segoe UI", 11, "bold"),
                 bg=BG_PANEL, fg=FG).pack(side="left")
        tk.Label(header, text=f"  {ip}", font=("Segoe UI", 9),
                 bg=BG_PANEL, fg=FG_DIM).pack(side="left")

        self.remove_btn = tk.Button(
            header, text="x", font=("Segoe UI", 9, "bold"), bg=BG_PANEL, fg=RED,
            bd=0, activebackground=BG_PANEL, activeforeground="#ff8888",
            cursor="hand2", command=lambda: on_remove(self)
        )
        self.remove_btn.pack(side="right")

        # Power toggle
        power_frame = tk.Frame(self.frame, bg=BG_PANEL)
        power_frame.pack(fill="x", pady=(10, 5))

        self.power_var = tk.BooleanVar(value=False)
        self.power_btn = tk.Button(
            power_frame, text="OFF", font=("Segoe UI", 10, "bold"),
            width=6, bg="#3a3a50", fg=RED, bd=0, relief="flat",
            activebackground="#4a4a60", cursor="hand2",
            command=self._toggle_power
        )
        self.power_btn.pack(side="left")

        self.status_label = tk.Label(power_frame, text="", font=("Segoe UI", 8),
                                     bg=BG_PANEL, fg=FG_DIM)
        self.status_label.pack(side="right")

        # Intensity
        int_frame = tk.Frame(self.frame, bg=BG_PANEL)
        int_frame.pack(fill="x", pady=(8, 2))

        tk.Label(int_frame, text="Intensity", font=("Segoe UI", 9),
                 bg=BG_PANEL, fg=FG_DIM).pack(side="left")
        self.brightness_label = tk.Label(int_frame, text="50%", font=("Segoe UI", 9, "bold"),
                                         bg=BG_PANEL, fg=FG, width=5, anchor="e")
        self.brightness_label.pack(side="right")

        self.brightness_var = tk.IntVar(value=50)
        self.intensity_gradient = GradientBar(self.frame, width=280, height=22)
        self.intensity_gradient.pack(fill="x", pady=2)
        self._build_intensity_gradient()

        self.brightness_scale = tk.Scale(
            self.frame, from_=3, to=100, variable=self.brightness_var,
            orient="horizontal", showvalue=False, length=280,
            bg=BG_PANEL, fg=FG, troughcolor=BG_ENTRY, highlightthickness=0,
            sliderrelief="flat", bd=0, sliderlength=0, width=0,
            command=lambda _: self._on_slider_change()
        )
        self.brightness_scale.pack(fill="x")

        # Color temperature
        col_frame = tk.Frame(self.frame, bg=BG_PANEL)
        col_frame.pack(fill="x", pady=(8, 2))

        tk.Label(col_frame, text="Color", font=("Segoe UI", 9),
                 bg=BG_PANEL, fg=FG_DIM).pack(side="left")
        self.temp_label = tk.Label(col_frame, text="5000K", font=("Segoe UI", 9, "bold"),
                                   bg=BG_PANEL, fg=FG, width=6, anchor="e")
        self.temp_label.pack(side="right")

        self.temp_var = tk.IntVar(value=200)
        self.color_gradient = GradientBar(self.frame, width=280, height=22)
        self.color_gradient.pack(fill="x", pady=2)
        self._build_color_gradient()

        self.temp_scale = tk.Scale(
            self.frame, from_=143, to=344, variable=self.temp_var,
            orient="horizontal", showvalue=False, length=280,
            bg=BG_PANEL, fg=FG, troughcolor=BG_ENTRY, highlightthickness=0,
            sliderrelief="flat", bd=0, sliderlength=0, width=0,
            command=lambda _: self._on_slider_change()
        )
        self.temp_scale.pack(fill="x")

        # Bind click/drag on gradients to adjust values
        self.intensity_gradient.bind("<Button-1>", self._on_intensity_click)
        self.intensity_gradient.bind("<B1-Motion>", self._on_intensity_click)
        self.color_gradient.bind("<Button-1>", self._on_color_click)
        self.color_gradient.bind("<B1-Motion>", self._on_color_click)

    def _build_intensity_gradient(self):
        """Generate black-to-white gradient colors."""
        steps = 32
        colors = []
        for i in range(steps):
            v = int(255 * i / (steps - 1))
            colors.append(f"#{v:02x}{v:02x}{v:02x}")
        self.intensity_gradient.set_gradient(colors)

    def _build_color_gradient(self):
        """Generate warm(red) -> white -> cool(blue) gradient."""
        steps = 32
        colors = []
        for i in range(steps):
            t = i / (steps - 1)
            if t < 0.5:
                # Red to white (first half)
                f = t / 0.5
                r = 255
                g = int(255 * f)
                b = int(255 * f)
            else:
                # White to blue (second half)
                f = (t - 0.5) / 0.5
                r = int(255 * (1 - f))
                g = int(255 * (1 - f))
                b = 255
            colors.append(f"#{r:02x}{g:02x}{b:02x}")
        self.color_gradient.set_gradient(colors)

    def _on_intensity_click(self, event):
        frac = max(0.0, min(1.0, event.x / self.intensity_gradient._width))
        val = int(3 + frac * (100 - 3))
        self.brightness_var.set(val)
        self._on_slider_change()

    def _on_color_click(self, event):
        frac = max(0.0, min(1.0, event.x / self.color_gradient._width))
        val = int(344 - frac * (344 - 143))
        self.temp_var.set(val)
        self._on_slider_change()

    def _toggle_power(self):
        self.power_var.set(not self.power_var.get())
        self._update_power_btn()
        self.send_state()

    def _update_power_btn(self):
        if self.power_var.get():
            self.power_btn.config(text="ON", fg=GREEN, bg="#2a4a2a",
                                  activebackground="#3a5a3a")
        else:
            self.power_btn.config(text="OFF", fg=RED, bg="#3a3a50",
                                  activebackground="#4a4a60")

    def _on_slider_change(self):
        self._update_labels()
        self._update_gradients()
        self.send_state()

    def _update_gradients(self):
        # Intensity position
        b = self.brightness_var.get()
        self.intensity_gradient.set_position((b - 3) / (100 - 3))

        # Color position (344=left/warm, 143=right/cool)
        t = self.temp_var.get()
        self.color_gradient.set_position((344 - t) / (344 - 143))

    def fetch_state(self):
        """Pull current state from the light and update controls."""
        req = Request(self.base_url)
        with urlopen(req, timeout=3) as resp:
            state = json.loads(resp.read())

        light = state["lights"][0]
        self.power_var.set(bool(light["on"]))
        self.brightness_var.set(light["brightness"])
        self.temp_var.set(light["temperature"])
        self._update_power_btn()
        self._update_labels()
        self._update_gradients()
        self.status_label.config(text="Connected", fg=GREEN)

    def send_state(self):
        """Push current slider values to the light."""
        if self._sending:
            return
        self._sending = True

        payload = {
            "numberOfLights": 1,
            "lights": [{
                "on": int(self.power_var.get()),
                "brightness": self.brightness_var.get(),
                "temperature": self.temp_var.get(),
            }]
        }

        data = json.dumps(payload).encode()
        req = Request(self.base_url, data=data, method="PUT")
        req.add_header("Content-Type", "application/json")

        try:
            with urlopen(req, timeout=3):
                self.status_label.config(text="OK", fg=GREEN)
        except URLError as e:
            self.status_label.config(text=f"Error: {e.reason}", fg=RED)
        finally:
            self._sending = False

    def _update_labels(self):
        self.brightness_label.config(text=f"{self.brightness_var.get()}%")
        kelvin = int(1_000_000 / max(self.temp_var.get(), 1))
        self.temp_label.config(text=f"{kelvin}K")

    def destroy(self):
        self.frame.destroy()


class ElgatoApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Elgato Key Light Control")
        self.root.configure(bg=BG)
        self.root.minsize(380, 200)
        self.panels = []
        self.known_ips = set()

        # --- Header ---
        header = tk.Frame(root, bg=BG, pady=8)
        header.pack(fill="x", padx=16)
        tk.Label(header, text="Elgato Key Light Control", font=("Segoe UI", 14, "bold"),
                 bg=BG, fg=FG).pack(side="left")

        # --- Discovery frame ---
        disc_frame = tk.Frame(root, bg=BG_PANEL, padx=12, pady=10)
        disc_frame.pack(fill="x", padx=12, pady=4)

        self.discover_btn = tk.Button(
            disc_frame, text="Discover Lights", font=("Segoe UI", 9, "bold"),
            bg=ACCENT, fg="white", bd=0, padx=12, pady=4, cursor="hand2",
            activebackground=ACCENT_HOVER, activeforeground="white",
            command=self.discover
        )
        self.discover_btn.grid(row=0, column=0, padx=(0, 10))

        self.status_var = tk.StringVar(value="Press 'Discover Lights' to scan.")
        tk.Label(disc_frame, textvariable=self.status_var, font=("Segoe UI", 9),
                 bg=BG_PANEL, fg=FG_DIM).grid(row=0, column=1, columnspan=4, sticky="w")

        # Manual add
        tk.Label(disc_frame, text="Manual IP:", font=("Segoe UI", 9),
                 bg=BG_PANEL, fg=FG_DIM).grid(row=1, column=0, sticky="w", pady=(8, 0))

        self.ip_entry = tk.Entry(disc_frame, width=14, font=("Segoe UI", 9),
                                 bg=BG_ENTRY, fg=FG, insertbackground=FG, bd=0, relief="flat")
        self.ip_entry.insert(0, "192.168.1.100")
        self.ip_entry.grid(row=1, column=1, padx=5, pady=(8, 0))

        tk.Label(disc_frame, text=":", font=("Segoe UI", 9),
                 bg=BG_PANEL, fg=FG_DIM).grid(row=1, column=2, pady=(8, 0))

        self.port_entry = tk.Entry(disc_frame, width=5, font=("Segoe UI", 9),
                                   bg=BG_ENTRY, fg=FG, insertbackground=FG, bd=0, relief="flat")
        self.port_entry.insert(0, "9123")
        self.port_entry.grid(row=1, column=3, padx=5, pady=(8, 0))

        add_btn = tk.Button(
            disc_frame, text="Add", font=("Segoe UI", 9),
            bg=BG_ENTRY, fg=FG, bd=0, padx=8, pady=2, cursor="hand2",
            activebackground="#4a4a60", command=self.add_manual
        )
        add_btn.grid(row=1, column=4, padx=5, pady=(8, 0))

        # --- BLE Provisioning frame ---
        prov_frame = tk.Frame(root, bg=BG_PANEL, padx=12, pady=10)
        prov_frame.pack(fill="x", padx=12, pady=4)

        tk.Label(prov_frame, text="WiFi Provisioning (BLE)", font=("Segoe UI", 9, "bold"),
                 bg=BG_PANEL, fg=FG).grid(row=0, column=0, columnspan=5, sticky="w")

        tk.Label(prov_frame, text=f"SSID: {WIFI_SSID}", font=("Segoe UI", 9),
                 bg=BG_PANEL, fg=FG_DIM).grid(row=1, column=0, sticky="w", pady=(6, 0))

        tk.Label(prov_frame, text="Password:", font=("Segoe UI", 9),
                 bg=BG_PANEL, fg=FG_DIM).grid(row=2, column=0, sticky="w", pady=(6, 0))

        self.wifi_pass_entry = tk.Entry(prov_frame, width=18, font=("Segoe UI", 9),
                                        bg=BG_ENTRY, fg=FG, insertbackground=FG,
                                        bd=0, relief="flat", show="*")
        self.wifi_pass_entry.grid(row=2, column=1, columnspan=2, padx=5, pady=(6, 0), sticky="w")

        self.provision_btn = tk.Button(
            prov_frame, text="Provision via BLE", font=("Segoe UI", 9, "bold"),
            bg="#e06020", fg="white", bd=0, padx=10, pady=3, cursor="hand2",
            activebackground="#f08040", activeforeground="white",
            command=self._start_provisioning
        )
        self.provision_btn.grid(row=2, column=3, padx=8, pady=(6, 0))

        self.prov_status_var = tk.StringVar(value="Use when a light has lost its WiFi config.")
        tk.Label(prov_frame, textvariable=self.prov_status_var, font=("Segoe UI", 8),
                 bg=BG_PANEL, fg=FG_DIM, wraplength=350, justify="left").grid(
            row=3, column=0, columnspan=5, sticky="w", pady=(4, 0)
        )

        # --- Container for light panels ---
        self.lights_frame = tk.Frame(root, bg=BG)
        self.lights_frame.pack(fill="both", expand=True)

        # Turn lights off on close
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # Load saved lights, then also run mDNS discovery
        self.root.after(100, self._connect_saved_lights)
        self.root.after(200, self.discover)

    def _connect_saved_lights(self):
        """Try connecting to previously known lights and turn them on."""
        saved = load_config()
        for entry in saved:
            name = entry.get("name", entry["ip"])
            ip = entry["ip"]
            port = entry.get("port", 9123)

            if ip in self.known_ips:
                continue

            panel = LightPanel(self.lights_frame, name, ip, port, on_remove=self.remove_light)
            try:
                panel.fetch_state()
                self.panels.append(panel)
                self.known_ips.add(ip)
                # Turn on
                panel.power_var.set(True)
                panel._update_power_btn()
                panel.send_state()
            except (URLError, KeyError, IndexError):
                panel.destroy()

        if self.panels:
            self.status_var.set(f"Reconnected to {len(self.panels)} saved light(s).")

    def _save_current_lights(self):
        """Persist the current light list to disk."""
        lights = []
        for panel in self.panels:
            lights.append({
                "name": panel.name,
                "ip": panel.ip,
                "port": panel.port,
            })
        save_config(lights)

    def discover(self):
        self.discover_btn.config(state="disabled")
        self.status_var.set("Scanning network (8s)...")
        self._discovered = []

        thread = threading.Thread(target=self._run_discovery, daemon=True)
        thread.start()

    def _run_discovery(self):
        zc = Zeroconf()
        browser = ServiceBrowser(zc, MDNS_SERVICE, handlers=[self._on_service_found])
        # Wait long enough for all lights on the network to respond
        threading.Event().wait(8.0)
        browser.cancel()
        zc.close()
        self.root.after(0, self._finish_discovery)

    def _on_service_found(self, **kwargs):
        state_change = kwargs.get("state_change")
        if state_change != ServiceStateChange.Added:
            return

        zc = kwargs.get("zeroconf")
        service_type = kwargs.get("service_type", "")
        name = kwargs.get("name", "")
        info = zc.get_service_info(service_type, name)
        if info is None:
            return

        addresses = info.parsed_addresses()
        if not addresses:
            return

        ip = addresses[0]
        port = info.port
        display_name = info.server.replace(".local.", "") if info.server else name

        # Avoid duplicates in case the handler fires more than once
        seen = {entry[1] for entry in self._discovered}
        if ip not in seen:
            self._discovered.append((display_name, ip, port))

    def _finish_discovery(self):
        self.discover_btn.config(state="normal")

        added = 0
        for display_name, ip, port in self._discovered:
            if ip in self.known_ips:
                continue

            panel = LightPanel(self.lights_frame, display_name, ip, port, on_remove=self.remove_light)
            try:
                panel.fetch_state()
                self.panels.append(panel)
                self.known_ips.add(ip)
                added += 1
                # Turn on
                panel.power_var.set(True)
                panel._update_power_btn()
                panel.send_state()
            except (URLError, KeyError, IndexError):
                panel.destroy()

        if added:
            self.status_var.set(f"Found {added} new light(s). Total: {len(self.panels)}")
            self._save_current_lights()
        elif self.panels:
            self.status_var.set(f"No new lights. Total: {len(self.panels)}")
        else:
            self.status_var.set("No lights found. Check your network connection.")

    def add_manual(self):
        ip = self.ip_entry.get().strip()
        port = self.port_entry.get().strip()

        if ip in self.known_ips:
            self.status_var.set(f"{ip} already added.")
            return

        panel = LightPanel(self.lights_frame, ip, ip, int(port), on_remove=self.remove_light)
        try:
            panel.fetch_state()
            self.panels.append(panel)
            self.known_ips.add(ip)
            self.status_var.set(f"Added {ip}. Total: {len(self.panels)}")
            self._save_current_lights()
        except (URLError, KeyError, IndexError) as e:
            panel.destroy()
            messagebox.showerror(
                "Connection Error",
                f"Could not reach light at {ip}:{port}\n\n"
                f"Make sure you are on the same network as the light.\n\n"
                f"{e}"
            )

    def _start_provisioning(self):
        """Launch BLE provisioning in a background thread."""
        passphrase = self.wifi_pass_entry.get()
        if not passphrase:
            self.prov_status_var.set("Enter the WiFi password first.")
            return

        self.provision_btn.config(state="disabled")
        self.prov_status_var.set("Starting BLE scan...")

        def run():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(
                    ble_provision_lights(
                        WIFI_SSID, passphrase,
                        status_callback=lambda msg: self.root.after(0, self.prov_status_var.set, msg)
                    )
                )
            except Exception as e:
                self.root.after(0, self.prov_status_var.set, f"BLE error: {e}")
            finally:
                loop.close()
                self.root.after(0, self.provision_btn.config, {"state": "normal"})

        threading.Thread(target=run, daemon=True).start()

    def _on_close(self):
        """Turn off all lights, then exit."""
        for panel in self.panels:
            panel.power_var.set(False)
            panel.send_state()
        self.root.destroy()

    def remove_light(self, panel):
        self.known_ips.discard(panel.ip)
        panel.destroy()
        self.panels.remove(panel)
        self._save_current_lights()


if __name__ == "__main__":
    app = tk.Tk(className="elgato-lights")
    ElgatoApp(app)
    app.mainloop()
