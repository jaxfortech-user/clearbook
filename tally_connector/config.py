"""
Clearbook Tally Connector — Configuration loader.
Config is stored in %APPDATA%\\ClearbookConnector\\config.json so it persists
regardless of where the exe is launched from.
Shows a GUI setup wizard on first run / when credentials are missing.
"""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

REQUIRED_KEYS = ["clearbook_host", "api_key"]

DEFAULTS = {
    "clearbook_host": "clearbook-app.duckdns.org",
    "tally_host": "127.0.0.1",
    "tally_port": 9000,
}


def get_config_dir() -> Path:
    """Always use the %APPDATA%\\ClearbookConnector folder, whatever the launch location."""
    appdata = os.environ.get("APPDATA") or str(Path.home())
    d = Path(appdata) / "ClearbookConnector"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _show_setup_wizard(config_path: Path, existing=None) -> dict | None:
    # Tk must remain on the UI process's main thread.
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("The connection wizard must run on the main thread.")
    from pairing_ui import show_pairing
    result = show_pairing(config_path, DEFAULTS, existing,
                          manual=lambda: _show_key_wizard(config_path, existing))
    if result.get('manual'):
        return _show_key_wizard(config_path, existing)
    if result.get('config'):
        return result['config']
    if existing is not None:
        return None
    sys.exit(0)


def _show_key_wizard(config_path: Path, existing=None) -> dict | None:
    """GUI wizard — asks only for the API Key, saves config.json."""
    try:
        import tkinter as tk
        from tkinter import messagebox
    except ImportError:
        print("[Clearbook] tkinter not available. Edit config.json manually.")
        sys.exit(1)

    root = tk.Tk()
    root.title("Clearbook Connector — Setup")
    root.resizable(False, False)
    root.geometry("460x240")
    root.attributes("-topmost", True)

    # Center on screen
    root.update_idletasks()
    x = (root.winfo_screenwidth() - 460) // 2
    y = (root.winfo_screenheight() - 240) // 2
    root.geometry(f"460x240+{x}+{y}")

    tk.Label(root, text="Clearbook Tally Connector",
             font=("Segoe UI", 14, "bold")).pack(pady=(22, 4))
    tk.Label(root,
             text="Enter the API Key from:\nJaxfor Finance → Settings → Tally PCs",
             font=("Segoe UI", 9), fg="#555", justify="center").pack(pady=(0, 18))

    # API Key only — no Client ID needed (one connector per firm)
    tk.Label(root, text="API Key", font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x", padx=36)
    api_var = tk.StringVar()
    tk.Entry(root, textvariable=api_var, font=("Segoe UI", 10), width=50, show="•").pack(padx=36, pady=(2, 20))

    result = {}

    def on_save():
        key = api_var.get().strip()
        if not key:
            messagebox.showwarning("Missing field", "Please enter the API Key.")
            return
        result["api_key"] = key
        root.destroy()

    tk.Button(root, text="  Connect  ", command=on_save,
              bg="#2563eb", fg="white", font=("Segoe UI", 10, "bold"),
              relief="flat", padx=20, pady=8, cursor="hand2").pack()

    root.mainloop()

    if not result:
        if existing is not None:
            return None
        sys.exit(0)

    config = {**DEFAULTS, **(existing or {}), **result}
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)

    return config


SETUP_FILE_NAME = "clearbook-setup.json"
_SETUP_KEYS = ("clearbook_host", "api_key", "tally_host", "tally_port")


def _app_dir() -> Path:
    """Folder that holds the exe (or this script when run from source)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _import_setup_file(config_path: Path) -> bool:
    """
    If a setup file sits beside the exe (downloaded from Clearbook with this
    PC's key already in it), copy it into the saved config and delete it.
    Lets the CA set up a PC by double-clicking, with no key to paste.
    """
    setup = _app_dir() / SETUP_FILE_NAME
    if not setup.exists():
        return False
    try:
        data = json.loads(setup.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not str(data.get("api_key", "")).strip():
        return False
    config = {**DEFAULTS, **{k: data[k] for k in _SETUP_KEYS if k in data}}
    config["api_key"] = str(data["api_key"]).strip()
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
    try:
        setup.unlink()
    except OSError:
        pass
    return True


def _run_setup_process() -> bool:
    """Keep Tcl/Tk out of the long-running connector process.

    Destroying a Tk root does not guarantee its Python objects are collected
    on the main thread. A separate process also isolates native Tcl crashes.
    """
    frozen = getattr(sys, "frozen", False)
    command = ([sys.executable, "--configure"] if frozen else
               [sys.executable, str(Path(__file__).with_name("connector.py")), "--configure"])
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"} if frozen else None
    return subprocess.run(command, env=env, check=False).returncode == 0


def load_config() -> dict:
    config_path = get_config_dir() / "config.json"
    _import_setup_file(config_path)

    config = json.loads(config_path.read_text(encoding="utf-8-sig")) if config_path.exists() else {}
    if not config.get("api_key") or str(config["api_key"]).startswith("REPLACE_"):
        if not _run_setup_process():
            raise SystemExit("Connection setup was cancelled or failed.")
        config = json.loads(config_path.read_text(encoding="utf-8-sig")) if config_path.exists() else {}
        if not config.get("api_key") or str(config["api_key"]).startswith("REPLACE_"):
            raise RuntimeError("Connection setup did not save a connector key.")

    return config


def save_config(config: dict) -> None:
    config_path = get_config_dir() / "config.json"
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)


def reset_config() -> None:
    """Delete saved config so wizard shows on next launch."""
    config_path = get_config_dir() / "config.json"
    if config_path.exists():
        config_path.unlink()


def change_credentials():
    path = get_config_dir() / "config.json"
    current = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    return _show_setup_wizard(path, current) is not None
