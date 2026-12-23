"""Windows pairing wizard. Credentials travel only over HTTPS."""
import json
import queue
import re
import threading
import tkinter as tk
from tkinter import ttk
import httpx


def pair_code(code, host):
    clean = re.sub(r'[\s-]', '', code).upper()
    if not re.fullmatch(r'[0-9A-F]{16}', clean):
        raise ValueError('Enter the 16-character code shown in Jaxfor.')
    response = httpx.post(f'https://{host}/api/v1/tally-pairing/redeem',
                          json={'code': clean}, timeout=20, follow_redirects=False)
    if response.status_code == 429:
        raise ValueError('Too many attempts. Wait a few minutes or generate a new code.')
    if response.status_code == 400:
        raise ValueError('This code is invalid, expired or already used. Generate a new code in Jaxfor.')
    if response.status_code != 200:
        raise ValueError('Jaxfor could not complete pairing. Check your connection and try again.')
    data = response.json()
    if not isinstance(data.get('api_key'), str) or not data['api_key'].startswith('cb_'):
        raise ValueError('Jaxfor returned an invalid pairing response.')
    return data


def show_pairing(config_path, defaults, existing=None, manual=None):
    root = tk.Tk()
    root.title('Jaxfor · Connect Tally PC')
    root.geometry('520x340')
    root.resizable(False, False)
    root.configure(bg='#f3f6fc')
    root.eval('tk::PlaceWindow . center')
    style = ttk.Style(root)
    style.configure('Pair.TButton', font=('Segoe UI', 10, 'bold'), padding=10)
    frame = tk.Frame(root, bg='#f3f6fc', padx=30, pady=22)
    frame.pack(fill='both', expand=True)
    tk.Label(frame, text='JAXFOR  /  TALLY CONNECTION', bg='#f3f6fc',
             fg='#3155c6', font=('Segoe UI', 9, 'bold')).pack(anchor='w')
    tk.Label(frame, text='Connect this PC', bg='#f3f6fc', fg='#172747',
             font=('Segoe UI', 22, 'bold')).pack(anchor='w', pady=(8, 4))
    tk.Label(frame, text='In Jaxfor, open Settings → Tally PCs and generate a pairing code.',
             bg='#f3f6fc', fg='#455773', font=('Segoe UI', 10),
             wraplength=450, justify='left').pack(anchor='w', pady=(0, 14))
    code = tk.StringVar()
    entry = ttk.Entry(frame, textvariable=code, font=('Consolas', 15))
    entry.pack(fill='x', ipady=5)
    entry.focus_set()
    status = tk.StringVar(value='The code expires after 10 minutes.')
    tk.Label(frame, textvariable=status, bg='#f3f6fc', fg='#455773',
             wraplength=450, justify='left', font=('Segoe UI', 9)).pack(anchor='w', pady=10)
    results = queue.Queue()
    result = {}
    busy = False
    host = (existing or {}).get('clearbook_host') or defaults['clearbook_host']

    def poll():
        nonlocal busy
        try:
            ok, value = results.get_nowait()
        except queue.Empty:
            root.after(150, poll)
            return
        busy = False
        if ok:
            config = {**defaults, **(existing or {}), 'api_key': value['api_key']}
            config_path.write_text(json.dumps(config, indent=2), encoding='utf-8')
            result['config'] = config
            root.destroy()
        else:
            status.set(value)
            connect.configure(state='normal')
            entry.configure(state='normal')

    def submit():
        nonlocal busy
        if busy:
            return
        busy = True
        value = code.get()
        connect.configure(state='disabled')
        entry.configure(state='disabled')
        status.set('Securely pairing with Jaxfor…')
        def work():
            try:
                results.put((True, pair_code(value, host)))
            except ValueError as exc:
                results.put((False, str(exc)))
            except Exception:
                results.put((False, 'Cannot reach Jaxfor. Check the internet connection and try again.'))
        threading.Thread(target=work, daemon=True).start()
        root.after(150, poll)

    def advanced():
        if not busy and manual:
            result['manual'] = True
            root.destroy()
    def close():
        if not busy:
            root.destroy()
    root.protocol('WM_DELETE_WINDOW', close)
    connect = ttk.Button(frame, text='Pair securely', style='Pair.TButton', command=submit)
    connect.pack(fill='x')
    if manual:
        tk.Button(frame, text='Advanced setup', command=advanced, relief='flat',
                  bg='#f3f6fc', fg='#3155c6', cursor='hand2').pack(anchor='w', pady=4)
    root.bind('<Return>', lambda _: submit())
    root.mainloop()
    return result
