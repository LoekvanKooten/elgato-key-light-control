# Elgato Key Light Control

A lightweight desktop app for controlling [Elgato Key Lights](https://www.elgato.com/key-light) over your local network. Built with Python and Tkinter — no Elgato software required.

![Screenshot](screenshot.png)

## Features

- **Auto-discovery** — finds Key Lights on your network via mDNS, no manual setup needed
- **Brightness & color temperature** — smooth sliders with live gradient visualizations
- **Power control** — toggle lights on/off with a single click
- **BLE WiFi provisioning** — push WiFi credentials to new or factory-reset lights over Bluetooth
- **Persistent config** — remembers your lights between sessions
- **Dark theme** — easy on the eyes in any lighting

## Installation

Requires **Python 3.10+** and **Tkinter** (included with most Python installations).

```bash
git clone https://github.com/YOUR_USERNAME/elgato-key-light-control.git
cd elgato-key-light-control
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Usage

```bash
python main.py
```

The app will automatically scan for Elgato Key Lights on your network. You can also add lights manually by IP address.

### BLE Provisioning

If a Key Light has lost its WiFi configuration (or is fresh out of the box):

1. Put the light into pairing mode (hold the power button for ~5 seconds)
2. Enter your WiFi password in the provisioning section
3. Click **Provision via BLE**

The app will find the light over Bluetooth and send your WiFi credentials using the ESP-IDF Security0 protocol.

## Configuration

Edit the constants at the top of `main.py` to match your setup:

```python
WIFI_SSID = "Your WiFi SSID"     # Used for BLE provisioning
DEFAULT_LIGHTS = [               # Fallback if no lights.json exists
    {"name": "Left Light", "ip": "192.168.1.100", "port": 9123},
]
```

Discovered lights are automatically saved to `lights.json`.

## How It Works

- **Network control** — communicates with lights via their local HTTP API (`PUT /elgato/lights`)
- **Discovery** — uses Zeroconf/mDNS to browse for `_elg._tcp.local.` services
- **BLE provisioning** — implements the ESP-IDF protobuf provisioning protocol (Security0) using [Bleak](https://github.com/hbldh/bleak)

## Dependencies

| Package | Purpose |
|---------|---------|
| [bleak](https://pypi.org/project/bleak/) | Bluetooth Low Energy communication |
| [zeroconf](https://pypi.org/project/zeroconf/) | mDNS service discovery |

## Platform Support

Tested on Linux. Should work on macOS and Windows (Tkinter and Bleak are cross-platform), though BLE provisioning may require platform-specific Bluetooth setup.

## License

[GPL-3.0](LICENSE)
