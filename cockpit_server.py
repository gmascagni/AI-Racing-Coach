import asyncio
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import webbrowser

try:
    from aiohttp import web
    AIOHTTP_AVAILABLE = True
except Exception:
    web = None
    AIOHTTP_AVAILABLE = False


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
COCKPIT_UI_DIR = os.path.join(BASE_DIR, 'cockpit_ui')


def get_lan_ip():
    """Return the local LAN IPv4 address for tablet/second-screen access."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.25)
        try:
            s.connect(('8.8.8.8', 80))
            ip = s.getsockname()[0]
        finally:
            s.close()
        if ip and not ip.startswith('127.'):
            return ip
    except Exception:
        pass
    return '127.0.0.1'


def open_cockpit_window(url):
    """Open the HD Pro Cockpit in a clean native app-mode Chromium/Edge window, or default browser."""
    candidates = [
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
        shutil.which('msedge'),
        shutil.which('chrome'),
    ]
    profile_dir = os.path.join(BASE_DIR, 'logs', 'cockpit_window_profile')
    try:
        os.makedirs(profile_dir, exist_ok=True)
    except Exception:
        profile_dir = None
    for exe in candidates:
        if exe and os.path.isfile(exe):
            try:
                args = [
                    exe,
                    f'--app={url}',
                    '--window-size=960,590',
                    '--window-position=80,60',
                    '--disable-extensions',
                ]
                if profile_dir:
                    args.append(f'--user-data-dir={profile_dir}')
                subprocess.Popen(
                    args,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
            except Exception:
                continue
    try:
        webbrowser.open(url)
        return True
    except Exception:
        return False


class CockpitWebServer:
    """Background aiohttp HTTP + WebSocket server powering the HD Classic Racing Cockpit."""

    def __init__(self, app_ref=None, host='0.0.0.0', port=8765):
        self.app_ref = app_ref
        self.host = host
        self.port = int(port)
        self.actual_port = self.port
        self.lan_ip = get_lan_ip()
        self._lock = threading.Lock()
        self._state = {
            'connected': False,
            'status_text': 'WAITING FOR ASSETTO CORSA',
            'status_color': 'yellow',
            'speed': 0.0,
            'target_speed': 0.0,
            'rpm': 0,
            'max_rpm': 9000,
            'gear': 0,
            'speed_unit': 'mph',
            'unit_label': 'MPH',
            'brake': 0.0,
            'throttle': 0.0,
            'steer': 0.0,
            'target_gear': 0,
            'lap': 1,
            'progress': 0.0,
            'track': '—',
            'car': '—',
            'next_corner': 'GRID / STAGING',
            'approach_label': 'READY',
            'approach_color': 'green',
            'line_error': '—',
            'track_model': 'LEARNING',
            'fastest_lap': '--:--.---',
            'lap_delta': '—',
            'lap_delta_color': 'muted',
            'instructor_msg': 'Start Assetto Corsa and enter a track session.',
            'is_staged': True,
            'session_active': False,
            'voice_enabled': True,
            'voice_speaking': False,
            'voice_volume_pct': 140,
            'adaptive_volume_mode': 'strong',
            'voice_effective_pct': 140,
            'racing_line_on': True,
            'call_corner_speed': True,
            'verbosity': 'adaptive',
            'brake_tones_enabled': True,
            'ffb_pct': 0.0,
            'ffb_nm': 0.0,
            'ffb_clipping': False,
            'ffb_clip_pct': 0.0,
            'brake_gamma_warning': False,
            'focus_profile': {},
            'focus_badges': [],
            'coach_prompt': {},
            'coach_chat_history': [],
            'live_ai': {
                'connected': False,
                'has_key': False,
                'mic_enabled': False,
                'mic_level': 0.0,
                'state': 'STANDBY',
                'current_drill': '',
                'last_error': '',
                'model': 'gemini-3.8-live',
            },
            'checks': {
                'ac': {'text': '○ STANDBY', 'state': 'muted'},
                'overlay': {'text': '○ WAITING AC', 'state': 'muted'},
                'track': {'text': '○ STANDBY', 'state': 'muted'},
                'voice': {'text': '● READY', 'state': 'ok'},
                'hardware': {'text': '○ READY', 'state': 'muted'},
            },
            'lan_url': f'http://{self.lan_ip}:{self.port}',
            'ts': time.time(),
        }
        self._clients = set()
        self._loop = None
        self._thread = None
        self._running = False
        self._ready_ev = threading.Event()

    @property
    def local_url(self):
        return f'http://127.0.0.1:{self.actual_port}'

    @property
    def lan_url(self):
        return f'http://{self.lan_ip}:{self.actual_port}'

    def push_state(self, snapshot: dict):
        if not isinstance(snapshot, dict):
            return
        with self._lock:
            self._state.update(snapshot)
            self._state['lan_url'] = self.lan_url
            self._state['ts'] = time.time()

    def get_state(self) -> dict:
        with self._lock:
            st = dict(self._state)
            st['lan_url'] = self.lan_url
            return st

    def start(self, wait_timeout=1.5) -> bool:
        if not AIOHTTP_AVAILABLE or self._running:
            return False
        self._running = True
        self._ready_ev.clear()
        self._thread = threading.Thread(target=self._run_loop, name='CockpitWebServer', daemon=True)
        self._thread.start()
        return self._ready_ev.wait(timeout=wait_timeout)

    def stop(self):
        self._running = False
        loop = self._loop
        if loop and loop.is_running():
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass

    def _dispatch_command(self, msg: dict):
        app = self.app_ref
        if app is None or not isinstance(msg, dict):
            return
        cmd = str(msg.get('cmd', '') or '').strip().lower()
        val = msg.get('value')

        def _apply():
            try:
                if cmd == 'toggle_session' and hasattr(app, 'toggle_session'):
                    app.toggle_session()
                elif cmd == 'toggle_coaching' and hasattr(app, 'toggle_coaching'):
                    app.toggle_coaching()
                elif cmd == 'toggle_racing_line' and hasattr(app, 'toggle_racing_line'):
                    app.toggle_racing_line()
                elif cmd == 'test_voice' and hasattr(app, 'voice'):
                    app.voice.test()
                elif cmd == 'set_unit':
                    su_lbl = 'km/h' if 'km' in str(val or '').lower() else 'MPH'
                    if hasattr(app, 'unit_var'):
                        app.unit_var.set(su_lbl)
                    if hasattr(app, '_on_unit_change'):
                        app._on_unit_change()
                elif cmd == 'set_call_speed':
                    en = bool(val)
                    if hasattr(app, 'call_speed_var'):
                        app.call_speed_var.set(en)
                    if hasattr(app, '_on_call_speed_change'):
                        app._on_call_speed_change()
                elif cmd == 'set_verbosity':
                    v = str(val or 'adaptive').lower()
                    label_map = {
                        'adaptive': 'Adaptive (Silence when clean)',
                        'concise': 'Concise (Pro Coach)',
                        'detailed': 'Detailed (Novice)',
                    }
                    if hasattr(app, 'verbosity_var') and v in label_map:
                        app.verbosity_var.set(label_map[v])
                    if hasattr(app, '_on_verbosity_change'):
                        app._on_verbosity_change()
                elif cmd == 'load_review_csv':
                    if isinstance(val, str) and val.strip() and hasattr(app, 'load_review_file'):
                        cand = os.path.realpath(val.strip())
                        allowed_root = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs'))
                        if bool(msg.get('_is_local', True)) or cand.startswith(allowed_root + os.sep):
                            app.load_review_file(cand)
                    elif hasattr(app, 'load_student'):
                        app.load_student()
                elif cmd == 'refresh_review' and hasattr(app, 'auto_init_review'):
                    app.auto_init_review()
                elif cmd == 'export_diag' and hasattr(app, 'export_diag'):
                    app.export_diag()
                elif cmd == 'speak_review_lap' and hasattr(app, 'speak_cockpit_review_lap'):
                    app.speak_cockpit_review_lap(text_override=(val if isinstance(val, str) and val.strip() else None))
                elif cmd == 'speak_review_corner' and hasattr(app, 'speak_cockpit_review_corner'):
                    if isinstance(val, dict):
                        app.speak_cockpit_review_corner(corner_num=val.get('corner'), text_override=val.get('text'))
                    else:
                        app.speak_cockpit_review_corner(corner_num=val)
                elif cmd == 'stop_review_voice' and hasattr(app, 'stop_cockpit_review_voice'):
                    app.stop_cockpit_review_voice()
                elif cmd == 'toggle_brake_tones' and hasattr(app, 'toggle_brake_tones'):
                    app.toggle_brake_tones()
                elif cmd == 'coach_chat' and hasattr(app, 'handle_cockpit_coach_chat'):
                    if isinstance(val, dict):
                        app.handle_cockpit_coach_chat(val.get('text', ''), selected_corner=val.get('corner'), speak_reply=bool(val.get('speak', True)))
                    else:
                        app.handle_cockpit_coach_chat(str(val or ''))
                elif cmd == 'clear_focus' and hasattr(app, 'handle_cockpit_coach_chat'):
                    app.handle_cockpit_coach_chat('Reset focus', speak_reply=True)
                elif cmd == 'watch_corner' and hasattr(app, 'handle_cockpit_coach_chat'):
                    c_n = int(val) if val else None
                    if c_n:
                        app.handle_cockpit_coach_chat(f'I keep overshooting Turn {c_n}', selected_corner=c_n, speak_reply=True)
                elif cmd == 'dismiss_badge' and hasattr(app, 'handle_cockpit_dismiss_badge'):
                    app.handle_cockpit_dismiss_badge(str(val or ''))
                elif cmd == 'toggle_live_mic' and hasattr(app, 'toggle_live_mic'):
                    app.toggle_live_mic(val if val is not None else None)
                elif cmd == 'set_live_mic_device' and hasattr(app, 'set_live_mic_device'):
                    app.set_live_mic_device(val)
                elif cmd == 'reload_ai_key' and hasattr(app, 'reload_live_ai_key'):
                    app.reload_live_ai_key()
                elif cmd == 'set_voice_volume' and hasattr(app, 'set_voice_volume'):
                    app.set_voice_volume(val)
                elif cmd == 'set_adaptive_volume' and hasattr(app, 'set_adaptive_volume'):
                    app.set_adaptive_volume(val)
                elif cmd == 'calibrate_cues' and hasattr(app, 'calibrate_live_cues'):
                    app.calibrate_live_cues(val)
                elif cmd == 'mark_flat_corner' and hasattr(app, 'calibrate_live_cues'):
                    if isinstance(val, dict):
                        app.calibrate_live_cues({
                            'corner': val.get('corner'),
                            'flat_out': val.get('flat_out'),
                            'toggle_flat': ('flat_out' not in val),
                        })
                    else:
                        app.calibrate_live_cues({'corner': val, 'toggle_flat': True})
                elif cmd == 'set_voice':
                    v_str = str(val or '').strip()
                    if v_str and hasattr(app, 'voice_var'):
                        app.voice_var.set(v_str)
                    if hasattr(app, '_on_voice_change'):
                        app._on_voice_change()
                elif cmd == 'quit_app' and hasattr(app, 'close'):
                    if bool(msg.get('_is_local', True)):
                        app.close()
            except Exception as exc:
                if hasattr(app, 'log'):
                    try:
                        app.log('COCKPIT_CMD_ERR', f'{cmd}: {exc}')
                    except Exception:
                        pass

        root = getattr(app, 'root', None)
        if root is not None:
            try:
                root.after(0, _apply)
                return
            except Exception as exc:
                if hasattr(app, 'log'):
                    try:
                        app.log('COCKPIT_CMD_ERR', f'{cmd}: {exc}')
                    except Exception:
                        pass
        _apply()

    def _run_loop(self):
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)

        async def _index(_request):
            index_path = os.path.join(COCKPIT_UI_DIR, 'index.html')
            if os.path.isfile(index_path):
                resp = web.FileResponse(index_path)
                resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
                resp.headers['Pragma'] = 'no-cache'
                resp.headers['Expires'] = '0'
                return resp
            return web.Response(text='Cockpit UI missing', status=404)

        async def _api_state(_request):
            return web.json_response(self.get_state())

        async def _api_review(_request):
            app = self.app_ref
            if app is not None and hasattr(app, 'get_cockpit_review_payload'):
                try:
                    payload = await loop.run_in_executor(None, app.get_cockpit_review_payload)
                    return web.json_response(payload)
                except Exception as exc:
                    return web.json_response({'ready': False, 'error': str(exc)})
            return web.json_response({'ready': False, 'corners': [], 'track_points': []})

        async def _api_diag(_request):
            app = self.app_ref
            if app is not None and hasattr(app, 'get_cockpit_diag_payload'):
                try:
                    payload = await loop.run_in_executor(None, app.get_cockpit_diag_payload)
                    return web.json_response(payload)
                except Exception as exc:
                    return web.json_response({'lines': [f'ERR: {exc}'], 'summary': ''})
            return web.json_response({'lines': [], 'summary': 'Diagnostics ready.'})

        async def _api_coach_stint(_request):
            app = self.app_ref
            if app is not None and hasattr(app, 'get_coach_stint_payload'):
                try:
                    payload = await loop.run_in_executor(None, app.get_coach_stint_payload)
                    return web.json_response(payload)
                except Exception as exc:
                    return web.json_response({'error': str(exc), 'stint': {}, 'prompt': {}, 'active_badges': []})
            return web.json_response({'stint': {}, 'prompt': {}, 'active_badges': []})

        async def _api_coach_chat(request):
            app = self.app_ref
            try:
                body = await request.json()
            except Exception:
                body = {}
            if app is not None and hasattr(app, 'handle_cockpit_coach_chat'):
                try:
                    text_val = body.get('text', '')
                    corner_val = body.get('corner')
                    speak_val = bool(body.get('speak', True))
                    root = getattr(app, 'root', None)
                    if root is not None:
                        done_ev = threading.Event()
                        box = {}

                        def _run_on_tk():
                            try:
                                box['res'] = app.handle_cockpit_coach_chat(text_val, selected_corner=corner_val, speak_reply=speak_val)
                            except Exception as exc:
                                box['err'] = exc
                            finally:
                                done_ev.set()

                        try:
                            root.after(0, _run_on_tk)
                            done_ok = await loop.run_in_executor(None, done_ev.wait, 2.5)
                            if not done_ok:
                                return web.json_response({'reply': 'Coach request timed out; retry.', 'active_badges': []}, status=504)
                            if 'err' in box:
                                raise box['err']
                            return web.json_response(box.get('res') or {'reply': 'Coach busy.', 'active_badges': []})
                        except Exception as exc:
                            return web.json_response({'reply': f'Error: {exc}', 'active_badges': []}, status=500)
                    res = await loop.run_in_executor(
                        None,
                        lambda: app.handle_cockpit_coach_chat(text_val, selected_corner=corner_val, speak_reply=speak_val),
                    )
                    return web.json_response(res)
                except Exception as exc:
                    return web.json_response({'reply': f'Error: {exc}', 'active_badges': []})
            return web.json_response({'reply': 'Coach not ready.', 'active_badges': []})

        async def _api_coach_calibrate(request):
            app = self.app_ref
            try:
                body = await request.json()
            except Exception:
                body = {}
            if app is not None and hasattr(app, 'calibrate_live_cues'):
                try:
                    if not isinstance(body, dict):
                        body = {}
                    root = getattr(app, 'root', None)
                    if root is not None:
                        done_ev = threading.Event()
                        box = {}

                        def _run_cal_on_tk():
                            try:
                                box['res'] = app.calibrate_live_cues(body)
                            except Exception as exc:
                                box['err'] = exc
                            finally:
                                done_ev.set()

                        root.after(0, _run_cal_on_tk)
                        done_ok = await loop.run_in_executor(None, done_ev.wait, 2.5)
                        if not done_ok:
                            return web.json_response({'ok': False, 'error': 'Calibration timed out'}, status=504)
                        if 'err' in box:
                            raise box['err']
                        return web.json_response(box.get('res') or {'ok': False})
                    res = await loop.run_in_executor(None, lambda: app.calibrate_live_cues(body))
                    return web.json_response(res)
                except Exception as exc:
                    return web.json_response({'ok': False, 'error': str(exc)}, status=500)
            return web.json_response({'ok': False, 'error': 'Coach unavailable'}, status=503)

        async def _replay3d_js(_request):
            js_path = os.path.join(COCKPIT_UI_DIR, 'replay3d.js')
            if os.path.isfile(js_path):
                resp = web.FileResponse(js_path)
                resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
                return resp
            return web.Response(text='// replay3d missing', status=404, content_type='application/javascript')

        async def _vendor_asset(request):
            name = os.path.basename(str(request.match_info.get('name', '') or ''))
            vendor_root = os.path.realpath(os.path.join(COCKPIT_UI_DIR, 'vendor'))
            v_path = os.path.realpath(os.path.join(vendor_root, name)) if name else ''
            if name and v_path.startswith(vendor_root + os.sep) and os.path.isfile(v_path):
                return web.FileResponse(v_path)
            return web.Response(text='Not found', status=404)

        async def _ws_handler(request):
            ws = web.WebSocketResponse(heartbeat=20.0)
            await ws.prepare(request)
            self._clients.add(ws)
            is_local = str(getattr(request, 'remote', '') or '') in ('127.0.0.1', '::1', 'localhost', '::ffff:127.0.0.1')
            try:
                await ws.send_str(json.dumps(self.get_state()))
                async for msg in ws:
                    if msg.type == web.WSMsgType.TEXT:
                        try:
                            data = json.loads(msg.data)
                            if isinstance(data, dict):
                                data['_is_local'] = is_local
                            self._dispatch_command(data)
                        except Exception:
                            pass
            finally:
                self._clients.discard(ws)
            return ws

        async def _broadcaster():
            while self._running:
                if self._clients:
                    payload = json.dumps(self.get_state())
                    dead = []
                    for ws in list(self._clients):
                        try:
                            await ws.send_str(payload)
                        except Exception:
                            dead.append(ws)
                    for ws in dead:
                        self._clients.discard(ws)
                await asyncio.sleep(0.033)  # ~30 Hz smooth streaming

        async def _start_server():
            webapp = web.Application()
            webapp.router.add_get('/', _index)
            webapp.router.add_get('/replay3d.js', _replay3d_js)
            webapp.router.add_get('/vendor/{name}', _vendor_asset)
            webapp.router.add_get('/api/state', _api_state)
            webapp.router.add_get('/api/review', _api_review)
            webapp.router.add_get('/api/diag', _api_diag)
            webapp.router.add_get('/api/coach/stint', _api_coach_stint)
            webapp.router.add_post('/api/coach/chat', _api_coach_chat)
            webapp.router.add_post('/api/coach/calibrate', _api_coach_calibrate)
            webapp.router.add_get('/ws', _ws_handler)
            runner = web.AppRunner(webapp, access_log=None)
            await runner.setup()

            site = None
            for candidate_port in (self.port, self.port + 1, self.port + 2, 0):
                try:
                    site = web.TCPSite(runner, self.host, candidate_port)
                    await site.start()
                    sockets = getattr(site, '_server', None)
                    if sockets and getattr(sockets, 'sockets', None):
                        self.actual_port = sockets.sockets[0].getsockname()[1]
                    else:
                        self.actual_port = candidate_port
                    break
                except OSError:
                    continue
            if site is None:
                self._running = False
                self._ready_ev.set()
                return
            self._ready_ev.set()
            loop.create_task(_broadcaster())

        try:
            loop.run_until_complete(_start_server())
            if self._running:
                loop.run_forever()
        except Exception:
            self._ready_ev.set()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()
            except Exception:
                pass
