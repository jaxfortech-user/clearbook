"""
Clearbook Tally Connector
Runs on the CA firm's Windows machine alongside TallyPrime.
Connects outbound to Clearbook cloud via WebSocket tunnel.
Features: system tray icon, single-instance, auto-start on login.
"""

import asyncio
import faulthandler
from time import monotonic
import json
import logging
import os
import hashlib
import re
import subprocess
import xml.etree.ElementTree as ET
from urllib.parse import urlencode
import sys
import threading
import winreg
from pathlib import Path

import httpx
import websockets

from tally_guard import validate_export
from config import get_config_dir, load_config, change_credentials

# ── Logging ───────────────────────────────────────────────────────────────────
log_path = get_config_dir() / "connector.log"
_handlers = [logging.FileHandler(str(log_path), encoding="utf-8")]
if sys.stdout is not None:   # windowed exe (console=False) has no stdout
    _handlers.append(logging.StreamHandler(sys.stdout))
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=_handlers,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(__name__)
_crash_file = None


def _enable_crash_diagnostics():
    global _crash_file
    try:
        _crash_file = (get_config_dir() / "connector-crash.log").open("a", encoding="utf-8")
        faulthandler.enable(file=_crash_file, all_threads=True)
    except (OSError, RuntimeError):
        log.warning("Native crash diagnostics could not be enabled.")

# ── Single-instance lock ───────────────────────────────────────────────────────
_MUTEX_NAME = "Global\\ClearbookConnector_SingleInstance"


def _acquire_single_instance(*, notify=False):
    """Return a mutex handle or exit if another instance is already running."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    # CreateMutexW requests full access to an existing object. An older
    # elevated connector may grant a normal user only SYNCHRONIZE.
    create = kernel.CreateMutexExW
    create.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD)
    create.restype = wintypes.HANDLE
    synchronize = 0x00100000
    ctypes.set_last_error(0)
    mutex = create(None, _MUTEX_NAME, 0, synchronize)
    err = ctypes.get_last_error()
    if not mutex or err == 183:
        if mutex:
            kernel.CloseHandle(wintypes.HANDLE(mutex))
            message = "Clearbook Connector is already running."
            log.info(message)
        else:
            message = f"Windows could not check for another connector (error {err})."
            log.error(message)
        if notify:
            ctypes.windll.user32.MessageBoxW(
                None, message + "\n\nTo upgrade, open the Windows system tray, right-click "
                "Clearbook Connector, choose Exit, then open the new connector again. "
                "You can leave Tally open.", "Jaxfor Finance", 0x40)
        sys.exit(0 if mutex else 1)
    return mutex  # keep reference alive for process lifetime


# ── Auto-start registry ───────────────────────────────────────────────────────
_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_REG_VALUE = "ClearbookConnector"


def _set_autostart(enabled: bool) -> None:
    command = f'"{sys.executable}"'
    if not getattr(sys, "frozen", False):
        command += f' "{Path(__file__).resolve()}"'
    try:
        key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _REG_KEY, 0, winreg.KEY_SET_VALUE)
        if enabled:
            winreg.SetValueEx(key, _REG_VALUE, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, _REG_VALUE)
            except FileNotFoundError:
                pass
        winreg.CloseKey(key)
    except Exception as e:
        log.warning(f"Could not update autostart registry: {e}")


def _is_autostart_enabled() -> bool:
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_KEY, 0, winreg.KEY_READ)
        winreg.QueryValueEx(key, _REG_VALUE)
        winreg.CloseKey(key)
        return True
    except FileNotFoundError:
        return False


# ── Tally connectivity ────────────────────────────────────────────────────────
BACKOFF_INITIAL = 5
BACKOFF_MAX = 60

_tally_host = "127.0.0.1"
_tally_port = 9000
_connected = False   # WebSocket connected
_tally_alive = False


_auth_error = False
_state = "checking"
_reload = threading.Event()
HEALTH_INTERVAL = 15
RECOVERY_SECONDS = 120
# Preserve recovery across websocket reconnects. Heartbeats can still tell
# the server the PC is unavailable without sending anything to Tally.
_recovering = {}
_company_names = {}


def pause_tally(host, port):
    _recovering[host, port] = monotonic() + RECOVERY_SECONDS


_HEALTH_XML = (
    "<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>"
    "<TYPE>Collection</TYPE><ID>CBHealth</ID></HEADER><BODY><DESC>"
    "<STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES>"
    '<TDL><TDLMESSAGE><COLLECTION NAME="CBHealth"><TYPE>Company</TYPE><FETCH>Name</FETCH>'
    "</COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>"
)


def company_id(name):
    return hashlib.sha256(name.strip().casefold().encode()).hexdigest()


def pending_local_read(host, port):
    """Don't queue more XML while Tally still holds a timed-out local request."""
    if host not in ("localhost", "127.0.0.1"):
        return False
    try:
        result = subprocess.run(
            [str(Path(os.environ["SystemRoot"]) / "System32" / "netstat.exe"), "-an", "-p", "tcp"],
            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=2, check=True,
        )
    except (OSError, subprocess.SubprocessError, KeyError):
        return False
    for line in result.stdout.splitlines():
        row = line.split()
        if (len(row) >= 4 and row[1] == f"127.0.0.1:{port}".encode()
                and row[3] == b"CLOSE_WAIT"):
            return True
    return False


async def probe(host, port):
    """Require a completed XML export. A frozen Tally can still accept TCP."""
    endpoint = (host, port)
    if _recovering.get(endpoint, 0) > monotonic():
        return "unresponsive", set()
    state, names = await _probe_once(host, port)
    if state == "unresponsive":
        pause_tally(host, port)
    else:
        _recovering.pop(endpoint, None)
    return state, names


async def _probe_once(host, port):
    try:
        if (_state in {"unresponsive", "checking"} or (host, port) in _recovering) and await asyncio.to_thread(pending_local_read, host, port):
            return "unresponsive", set()
        xml = await asyncio.wait_for(forward_to_tally(_HEALTH_XML, host, port), 4)
        root = ET.fromstring(xml.replace("\x00", "").lstrip("\ufeff"))
        if root.findtext("./HEADER/STATUS") != "1" or root.find(".//COLLECTION") is None:
            return "unresponsive", set()
        _company_names.clear()
        _company_names.update({company_id(c.get("NAME")): c.get("NAME")
                               for c in root.iter("COMPANY") if c.get("NAME")})
        names = set(_company_names)
        return ("online" if names else "no_company"), names
    except httpx.ConnectError:
        return "offline", set()
    except (httpx.HTTPError, TimeoutError, ET.ParseError, ValueError):
        return "unresponsive", set()


def requested_company(xml):
    match = re.search(r"<SVCURRENTCOMPANY>(.*?)</SVCURRENTCOMPANY>", xml, re.I | re.S)
    return (ET.fromstring(match.group()).text or "").strip() if match else ""


async def forward_to_tally(xml_payload: str, host: str, port: int) -> str:
    validate_export(xml_payload)
    url = f"http://{host}:{port}"
    async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
        response = await client.post(
            url,
            content=xml_payload.encode("utf-8"),
            headers={"Content-Type": "text/xml; charset=utf-8"},
        )
        response.raise_for_status()
        if not response.content.strip():
            raise httpx.ReadError("Empty Tally response")
        return response.text


# ── System tray ───────────────────────────────────────────────────────────────
def _build_tray_icon(stop_event: threading.Event):
    """Create and run the pystray system tray icon (runs in its own thread)."""
    try:
        import pystray
        from PIL import Image, ImageDraw
    except ImportError:
        log.warning("pystray/Pillow not available — running without tray icon.")
        return False

    def _make_icon(color: str) -> "Image.Image":
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse([8, 8, 56, 56], fill=color)
        return img

    icon_obj = {"tray": None}

    def _status_text() -> str:
        if _auth_error:
            return "Access rejected - check key in Change Credentials"
        if not _connected:
            return "Cloud disconnected - reconnecting"
        return {"online": "Connected", "no_company": "Open a company in Tally",
                "unresponsive": "Tally not responding", "offline": "Tally offline"}.get(_state, "Checking Tally")

    def _update_icon():
        if icon_obj["tray"] is None:
            return
        if _connected and _tally_alive:
            icon_obj["tray"].icon = _make_icon("#22c55e")   # green
        elif _connected:
            icon_obj["tray"].icon = _make_icon("#f59e0b")   # amber
        else:
            icon_obj["tray"].icon = _make_icon("#ef4444")   # red
        icon_obj["tray"].title = f"Clearbook Connector — {_status_text()}"

    def _on_settings(_icon, _item):
        # Tk must own the main thread. The Windows tray invokes callbacks
        # outside that thread, so run the setup UI in a separate process.
        _launch_credentials_wizard()

    def _on_toggle_autostart(_icon, _item):
        enabled = _is_autostart_enabled()
        _set_autostart(not enabled)
        marker = get_config_dir() / "startup-disabled"
        if enabled:
            marker.touch()
        else:
            marker.unlink(missing_ok=True)

    def _on_exit(_icon, _item):
        stop_event.set()
        _icon.stop()

    def _autostart_checked(*_args):
        return _is_autostart_enabled()

    menu = pystray.Menu(
        pystray.MenuItem("Clearbook Connector", None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(lambda _: _status_text(), None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Change Credentials…", _on_settings),
        pystray.MenuItem("Start with Windows", _on_toggle_autostart,
                         checked=_autostart_checked),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Exit", _on_exit),
    )

    tray = pystray.Icon(
        "ClearbookConnector",
        _make_icon("#ef4444"),
        "Clearbook Connector — starting…",
        menu,
    )
    icon_obj["tray"] = tray

    # Expose update function globally so the async loop can call it
    global _update_tray
    _update_tray = _update_icon
    _update_icon()
    tray.run()
    return True


_update_tray = lambda: None   # replaced once tray starts


# ── Connector loop ────────────────────────────────────────────────────────────
async def session(ws, stop_event):
    """Serialize probes and requests so Tally never gets parallel work from this PC."""
    loop = asyncio.get_running_loop()
    due = 0
    companies = set()

    async def publish(state, names):
        global _state, _tally_alive
        nonlocal companies, due
        if state != _state:
            log.info("Tally status %s", state)
        _state, companies = state, names
        _tally_alive = state == "online"
        _update_tray()
        remaining = _recovering.get((_tally_host, _tally_port), 0) - monotonic()
        await ws.send(json.dumps({"tally_alive": _tally_alive, "state": state, "policy_scalars": True,
                                  "pause_seconds": max(0, int(remaining + 0.999)),
                                  "company_ids": sorted(names),
                                  "company_names": [_company_names[n] for n in sorted(names) if n in _company_names]}))
        due = loop.time() + HEALTH_INTERVAL

    while not stop_event.is_set() and not _reload.is_set():
        if loop.time() >= due:
            await publish(*await probe(_tally_host, _tally_port))
        try:
            raw = await asyncio.wait_for(ws.recv(), max(0.01, min(1, due - loop.time())))
        except TimeoutError:
            continue
        msg = json.loads(raw)
        if msg.get("type") == "ping":
            if _state != "unresponsive":
                due = 0
            continue
        rid, xml = msg.get("request_id"), msg.get("xml")
        if not rid or not xml:
            continue
        response = error = None
        try:
            company = requested_company(xml)
            if not _tally_alive:
                error = "Tally is unavailable. Wait for recovery and open the requested company."
            elif company and company_id(company) not in companies:
                error = f"Open {company} in Tally on this PC and wait for the next 15-second check."
            else:
                response = await asyncio.wait_for(forward_to_tally(xml, _tally_host, _tally_port), 27)
        except (httpx.HTTPError, TimeoutError) as exc:
            if not isinstance(exc, httpx.ConnectError):
                pause_tally(_tally_host, _tally_port)
            error = "Tally did not respond. Check the books before resending any posting."
            log.warning("Tally request %s failed (%s)", rid[:8], type(exc).__name__)
            await publish("offline" if isinstance(exc, httpx.ConnectError) else "unresponsive", set())
        except (ET.ParseError, ValueError):
            error = "Invalid Tally company field or unsafe export."
        await ws.send(json.dumps({"request_id": rid, "response_xml": response, "error": error}))


def rejected(exc):
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return (status in (401, 403) or getattr(exc, "status_code", None) in (401, 403)
            or getattr(getattr(exc, "rcvd", None), "code", None) == 4001)


async def run_connector(stop_event=None, *, service=False):
    global _connected, _tally_alive, _tally_host, _tally_port, _auth_error, _state
    stop_event = stop_event or threading.Event()
    startup_checked = service
    backoff = BACKOFF_INITIAL
    while not stop_event.is_set():
        _reload.clear()
        config = load_config()
        if not startup_checked and not (get_config_dir() / "startup-disabled").exists():
            _set_autostart(True)
        startup_checked = True
        ws_url = (f"wss://{config['clearbook_host']}/api/v1/tally/ws/?"
                  + urlencode({"token": config["api_key"]}))
        _tally_host = config.get("tally_host", "127.0.0.1")
        _tally_port = int(config.get("tally_port", 9000))
        try:
            async with websockets.connect(ws_url, open_timeout=15, ping_interval=30,
                                          ping_timeout=10, close_timeout=3) as ws:
                _connected, _auth_error, _state = True, False, "checking"
                backoff = BACKOFF_INITIAL
                log.info("Connected to Jaxfor")
                await session(ws, stop_event)
        except Exception as exc:
            if rejected(exc):
                if not _auth_error and not service:
                    threading.Thread(target=_show_auth_error, daemon=True).start()
                _auth_error = True
                backoff = BACKOFF_MAX
                log.error("Access rejected. Check the connector key in Settings > Tally PCs.")
            else:
                log.warning("Cloud connection interrupted (%s)", type(exc).__name__)
        finally:
            _connected = _tally_alive = False
            _update_tray()
        for second in range(backoff):
            if stop_event.is_set() or _reload.is_set():
                break
            if second and second % HEALTH_INTERVAL == 0:
                _state, _ = await probe(_tally_host, _tally_port)
                _update_tray()
            await asyncio.sleep(1)
        backoff = min(backoff * 2, BACKOFF_MAX)


_wizard_lock = threading.Lock()
_wizard_process = None


def _launch_credentials_wizard():
    global _wizard_process
    with _wizard_lock:
        if _wizard_process is not None and _wizard_process.poll() is None:
            return
        command = ([sys.executable, "--configure"] if getattr(sys, "frozen", False)
                   else [sys.executable, str(Path(__file__).resolve()), "--configure"])
        env = ({**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
               if getattr(sys, "frozen", False) else None)
        try:
            _wizard_process = subprocess.Popen(command, env=env)
        except OSError:
            log.exception("Could not open the connection wizard")
            return
        process = _wizard_process

    def watch():
        if process.wait() == 0:
            _reload.set()

    threading.Thread(target=watch, daemon=True).start()


def _show_auth_error():
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None,
            "Server rejected access. Open Settings > Tally PCs in Jaxfor Finance.\n"
            "Use the tray menu > Change Credentials to pair this PC.",
            "Jaxfor Connector — Authentication failed", 0x10
        )
    except Exception:
        log.exception("Could not display authentication notice")


_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def _keep_awake() -> None:
    """Stop Windows sleeping from idle while the connector runs (display may still turn off)."""
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
    except Exception:
        pass


def main():
    _mutex = _acquire_single_instance(notify=True)
    _keep_awake()
    # Run first-time pairing on the main Windows UI thread.
    load_config()

    stop_event = threading.Event()

    # Connector loop runs in a non-daemon background thread so it survives
    # independently of the main thread.  Tray must be on the main thread on
    # Windows — pystray's Win32 message loop requires it.
    def _run_loop():
        while not stop_event.is_set():
            try:
                asyncio.run(run_connector(stop_event))
            except Exception as exc:
                log.error("Connector crashed (%s: %s), restarting in 10s", type(exc).__name__, exc, exc_info=True)
                stop_event.wait(10)

    connector_thread = threading.Thread(target=_run_loop, daemon=False)
    connector_thread.start()

    # Tray blocks the main thread until the user clicks Exit.
    # If pystray is unavailable, fall back to blocking on stop_event.
    # Without a tray (pystray missing) this must block here; otherwise main
    # sets stop_event straight away and the connector thread exits before
    # its first connection attempt.
    try:
        tray_ran = _build_tray_icon(stop_event)
    except Exception as exc:
        log.warning("Tray icon unavailable (%s) — running headless.", exc)
        tray_ran = False
    if not tray_ran:
        log.info("Running without tray icon; connector keeps running until stopped.")
        stop_event.wait()

    # User clicked Exit — wait for connector thread to finish
    stop_event.set()
    connector_thread.join(timeout=5)


if __name__ == "__main__":
    _enable_crash_diagnostics()
    log.info("Starting connector process (pid=%s, mode=%s)", os.getpid(),
             "wizard" if "--configure" in sys.argv[1:] else "connector")
    if "--configure" in sys.argv[1:]:
        sys.exit(0 if change_credentials() else 1)
    main()
