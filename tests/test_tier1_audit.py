"""
Tier-1 Dual-Audit Regression Suite:
Covers every physics, coaching, InteractiveCoach, server security/threading,
WebGL/HTML cockpit UI, and CSP Lua HUD remediation pass fix.
"""
import json
import math
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import App, BrakeTonePlayer, T, clamp
from coach_engine import CarProfile, Corner, Instructor, TrackModel
from enhanced_coaching_engine import (
    LoadCellTelemetryFrame,
    ProactiveTelemetryCoach,
    evaluate_corner_pedal_shape,
)
from interactive_coach import InteractiveCoachAgent
from review_engine import analyze, generate_pit_debrief

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_enhanced_coaching_static_abs_and_coasting_fixes():
    # 1. Static AC1 ABS setting (abs_active = 0.12) must NOT suppress front-scrub Unwind cue,
    #    whereas active ABS intervention (abs_active = 1.0) MUST suppress it.
    ptc_static = ProactiveTelemetryCoach()
    res_static = None
    for i in range(4):
        f_static = LoadCellTelemetryFrame(
            timestamp=10.0 + i * 0.02, speed_kmh=110.0, brake_pressure=0.05, throttle=0.2,
            steer_angle_deg=95.0, gear=3, latg=0.9, longg=-0.2,
            slip_f=3.2, slip_r=1.1, ffb_torque_nm=6.0, progress=0.45, lap=1,
            abs_active=0.12, car_max_g=1.6,
        )
        r = ptc_static.evaluate_telemetry(
            f_static, {'number': 3, 'apex_progress': 0.45, 'track_length_m': 3000.0, 'is_closed': True}
        )
        if r:
            res_static = r
    assert 'Unwind' in str(res_static), f'Static ABS 0.12 blocked Unwind cue: {res_static}'

    ptc_active = ProactiveTelemetryCoach()
    res_active = None
    for i in range(4):
        f_active = LoadCellTelemetryFrame(
            timestamp=10.0 + i * 0.02, speed_kmh=110.0, brake_pressure=0.60, throttle=0.0,
            steer_angle_deg=95.0, gear=3, latg=0.9, longg=-0.9,
            slip_f=3.2, slip_r=1.1, ffb_torque_nm=6.0, progress=0.45, lap=1,
            abs_active=1.0, car_max_g=1.6,
        )
        r = ptc_active.evaluate_telemetry(
            f_active, {'number': 3, 'apex_progress': 0.45, 'track_length_m': 3000.0, 'is_closed': True}
        )
        if r:
            res_active = r
    assert 'Unwind' not in str(res_active), f'Active ABS 1.0 should suppress Unwind: {res_active}'

    # 2. Lift-only sweeper (expected_brake_demand < 0.25) must not fire No-Coasting alert
    ptc_coast = ProactiveTelemetryCoach()
    msgs_sweeper = []
    for k in range(30):
        fc = LoadCellTelemetryFrame(
            timestamp=20.0 + k * 0.03, speed_kmh=160.0, brake_pressure=0.0, throttle=0.0,
            steer_angle_deg=18.0, gear=5, latg=1.1, longg=-0.1,
            slip_f=0.4, slip_r=0.4, ffb_torque_nm=4.0, progress=0.60, lap=1,
            abs_active=0.12, expected_brake_demand=0.12,
        )
        r = ptc_coast.evaluate_telemetry(
            fc, {'number': 7, 'apex_progress': 0.62, 'track_length_m': 3000.0, 'is_closed': True, 'expected_brake_demand': 0.12}
        )
        if r and r.get('text'):
            msgs_sweeper.append(r['text'])
    assert not any('coast' in m.lower() for m in msgs_sweeper), f'Lift sweeper triggered coasting: {msgs_sweeper}'

    # 3. evaluate_corner_pedal_shape stops coasting on exit throttle pickup & ignores static 0.12 ABS
    rows = []
    for i in range(10):
        rows.append(T(
            ts=i * 0.02, speed=180.0 - i * 4.0, throttle=0.0, brake=0.90 - i * 0.05,
            steer=5.0, gear=4, rpm=6500, latg=0.2, longg=-1.2, slip=0.35,
            tyres=0, progress=0.10 + i * 0.002, lap=1, lap_ms=10000, last_ms=0, best_ms=0,
            x=0, y=0, z=0, track='t', car='c', abs_active=0.12, slip_f=0.35, slip_r=0.30,
        ))
    for j in range(15):
        rows.append(T(
            ts=(10 + j) * 0.02, speed=120.0 + j * 2.0, throttle=0.80 if j >= 3 else 0.0,
            brake=0.0, steer=15.0, gear=3, rpm=6000, latg=0.8, longg=0.3, slip=0.30,
            tyres=0, progress=0.12 + j * 0.002, lap=1, lap_ms=10500, last_ms=0, best_ms=0,
            x=0, y=0, z=0, track='t', car='c', abs_active=0.12, slip_f=0.30, slip_r=0.30,
        ))
    stats = evaluate_corner_pedal_shape(rows, steer_scale=1.0)
    assert stats['abs_pct'] == 0.0, f'Static ABS 0.12 leaked into abs_pct: {stats}'
    assert stats['coasting_ms'] <= 100.0, f'Exit throttle counted as coasting: {stats}'


def test_review_engine_overspeed_scoring_and_debrief():
    tm = TrackModel()
    n = 120
    pts = [(150.0 * math.cos((i / n) * math.pi * 2.0), 0.0, 150.0 * math.sin((i / n) * math.pi * 2.0)) for i in range(n)]
    c = Corner(
        number=1, progress=0.50, direction='LEFT', severity='MEDIUM', peak_deg=45.0,
        approach=0.38, position=0.50, brake=0.40, turn_in=0.45, apex=0.50, exit=0.58,
        min_radius_m=35.0, arc_m=95.0, solver_speed_kmh=75.0, solver_brake_dist_m=85.0,
    )
    tm.points = pts
    tm.length = 2.0 * math.pi * 150.0
    tm.is_closed = True
    tm.corners = [c]
    tm.ready = True

    stu = []
    for i in range(n):
        p = i / n
        spd = 98.0 if 0.40 <= p <= 0.60 else 150.0
        brk = 0.25 if 0.42 <= p <= 0.46 else 0.0
        thr = 0.85 if p > 0.52 or p < 0.40 else 0.0
        stu.append(T(
            ts=i * 0.15, speed=spd, throttle=thr, brake=brk, steer=0.2,
            gear=3, rpm=6200, latg=1.2, longg=-0.2 if brk else 0.2, slip=0.3,
            tyres=0, progress=p, lap=1, lap_ms=int(i * 150), last_ms=0, best_ms=0,
            x=pts[i][0], y=0.0, z=pts[i][2], track='t', car='c',
        ))

    lessons = analyze(stu, tm, reference=None)
    assert len(lessons) == 1
    l1 = lessons[0]
    assert l1.speed_delta < -15.0, f'Expected strong negative speed_delta on overspeed: {l1.speed_delta}'
    assert l1.impact_score >= abs(l1.speed_delta) * 1.4, f'impact_score ignored overspeed: {l1.impact_score}'
    assert l1.sub_scores.get('exit', 100) <= 90, f'Overspeed received +10 exit bonus: {l1.sub_scores}'

    debrief = generate_pit_debrief(lessons, tm, reference=None, speed_unit='mph')
    opps = debrief.get('opportunities') or []
    assert len(opps) >= 1 and (
        'excess' in opps[0].get('telemetry_fault', '').lower()
        or 'overspeed' in opps[0].get('domino_effect', '').lower()
        or 'brake earlier' in debrief.get('summary_text', '').lower()
    ), f'Pit debrief ignored overspeed lesson: {debrief}'


def test_coach_engine_v2_gear_migration_and_anti_overspeed_fixes():
    with tempfile.TemporaryDirectory() as td:
        pfile = os.path.join(td, 'legacy_gt3.json')
        with open(pfile, 'w', encoding='utf-8') as f:
            json.dump({
                'version': 1,
                'car_id': 'legacy_gt3',
                'car_spec': {'car_id': 'legacy_gt3', 'gear_count': 6},
                # AC1 un-normalized gears: 1=Neutral glitch, 2=1st, 3=2nd, 4=3rd, 5=4th, 6=5th (un-topped 5th)
                'gear_top_kmh': {'1': 220.0, '2': 95.0, '3': 132.0, '4': 168.0, '5': 205.0, '6': 198.0},
            }, f)
        cp = CarProfile('legacy_gt3', profile_dir=td)
        assert cp.gear_top_kmh.get(1) == 95.0, f'1st gear not shifted from AC1 gear 2: {cp.gear_top_kmh}'
        assert cp.gear_top_kmh.get(4) == 205.0, f'4th gear dropped improperly: {cp.gear_top_kmh}'
        assert cp.gear_top_kmh.get(5) == 198.0, f'5th gear dropped despite lower top speed: {cp.gear_top_kmh}'
        assert 6 not in cp.gear_top_kmh

    inst = Instructor()
    c5 = Corner(
        number=5, progress=0.50, direction='LEFT', severity='MEDIUM', peak_deg=45.0,
        approach=0.38, position=0.50, brake=0.40, turn_in=0.45, apex=0.50, exit=0.55,
        min_radius_m=40.0, solver_speed_kmh=90.0, solver_brake_dist_m=80.0,
    )
    base_d = inst._brake_distance(170.0, 90.0)
    inst.watch_corners = {5: {'extra_brake_lead_m': 20.0, 'extra_overspeed_margin_kmh': 0.0}}
    watched_d = inst.effective_brake_distance(c5, 170.0, 90.0)
    assert abs((watched_d - base_d) - 20.0) < 1e-4, f'Expected +20m watch lead: {watched_d} vs {base_d}'

    # _emit enforces minimum spacing even for priority=True (except SAFETY)
    t0 = 100.0
    m1 = inst._emit('TURN_IN', 'Turn 5: target 55, Gear 2.', t0, priority=True, key='k1')
    assert m1 is not None
    m2 = inst._emit('EXIT', 'Turn 5: unwind.', t0 + 0.30, priority=True, key='k2')
    assert m2 is None, 'priority=True bypassed min_gap inside 1.05s'
    m3 = inst._emit('SAFETY', 'Slow down — flag!', t0 + 0.35, priority=True, key='k3')
    assert m3 is not None, 'SAFETY priority should still interrupt immediately'

    # _evaluate_corner_debrief preserves max(prev_lead, extra_lead) across partial laps
    tm = TrackModel()
    tm.corners = [c5]
    tm.length = 3000.0
    tm.is_closed = True
    inst.auto_watch_corners[5] = {'extra_brake_lead_m': 24.0}
    inst.corner_mistake_streaks[5] = 2
    cm = inst._empty_corner_metrics()
    cm.update({
        'min_speed': 102.0,
        'apex_speed': 104.0,
        'max_entry_overspeed': 9.0,
        'brake_start_dist': 65.0,
    })
    inst._evaluate_corner_debrief(c5, cm, tm, target=90.0, turn_in_dist=35.0, now=110.0, speak_allowed=True)
    assert inst.auto_watch_corners[5]['extra_brake_lead_m'] >= 24.0


def test_interactive_coach_auto_study_opt_out_and_badge_dismiss():
    with tempfile.TemporaryDirectory() as td:
        ic = InteractiveCoachAgent(logs_dir=td)
        ic.set_context_key('global')
        ic.handle_message('Warn me if approaching too fast')
        # Inherit global focus prefs into new track__car context
        ic.set_context_key('test_track__gt3')
        assert ic.profile.early_overspeed_alert is True

        # Opt out of auto-study and confirm apply_auto_habit_study respects it
        res_off = ic.handle_message('disable auto study')
        assert ic.profile.auto_study_enabled is False, f'Auto study opt-out failed: {res_off}'
        ic.apply_auto_habit_study({'corners': {3: {'extra_brake_lead_m': 20.0}}, 'early_overspeed_alert': True, 'habit_summary': 'T3'})
        assert 3 not in ic.profile.auto_watch_corners, 'Auto habit study bypassed auto_study_enabled=False'

        # Manual watch + dismiss_badge (underscore ID format watch_4)
        ic.handle_message('I keep overshooting Turn 4', active_corner_num=4)
        badges = ic.active_badges()
        assert any(b.get('id') == 'watch_4' for b in badges), f'Expected watch_4 badge: {badges}'
        ic.dismiss_badge('watch_4')
        assert all(b.get('id') != 'watch_4' for b in ic.active_badges())


def test_app_shark_fin_target_brake_tones_and_server_security():
    btp = BrakeTonePlayer()
    btp._play_step = lambda step: None
    assert btp.update(1, 2, 1.0, brake_pressure=0.0, voice_busy=True) is None
    assert btp.update(1, 2, -0.25, brake_pressure=0.0, voice_busy=False) is None
    assert btp.update(1, 2, 1.0, brake_pressure=0.0, voice_busy=False) == 3
    assert btp.update(1, 2, 0.4, brake_pressure=0.0, voice_busy=False) == 2
    assert btp.update(1, 2, 0.05, brake_pressure=0.0, voice_busy=False) == 1

    # Shark-fin target_brake_pct formula: peak (~0.88) at start of braking (dist=100, bd=100)
    # and trails OFF (<0.20) near apex (dist=20, bd=100)
    bd = 100.0
    pct_entry = round(clamp((max(0.0, 100.0 - 8.0) / max(12.0, bd - 8.0)) * 0.88, 0.0, 0.95), 2)
    pct_trail = round(clamp((max(0.0, 20.0 - 8.0) / max(12.0, bd - 8.0)) * 0.88, 0.0, 0.95), 2)
    assert pct_entry > 0.80 and pct_trail < 0.20 and pct_entry > pct_trail

    srv_src = open(os.path.join(ROOT, 'cockpit_server.py'), encoding='utf-8').read()
    assert "msg.get('_is_local', True)" in srv_src
    assert 'os.path.realpath' in srv_src
    assert 'run_in_executor' in srv_src
    assert 'dismiss_badge' in srv_src


def test_ui_webgl_and_lua_hud_audit_contracts():
    html = open(os.path.join(ROOT, 'cockpit_ui', 'index.html'), encoding='utf-8').read()
    r3d_js = open(os.path.join(ROOT, 'cockpit_ui', 'replay3d.js'), encoding='utf-8').read()
    lua = open(os.path.join(ROOT, 'csp', 'AI_Race_Instructor', 'AI_Race_Instructor.lua'), encoding='utf-8').read()

    assert 'new window.Replay3DEngine(stageEl)' in html
    assert '.track-stage.mode-2d #rev-webgl-canvas' in html
    assert 'coach-chip' in html and 'wf-chip' in html and 'chip-btn' not in html
    assert 'OPT BRK' in html and 'YOUR BRK' in html
    assert 'hw-brk-delta' in html
    assert 'dismiss_badge' in html
    assert 'review_version' in html
    assert 'watch_${c.number}' in html and 'auto_watch_${c.number}' in html
    for tok in ('cmp-box-entry', 'cmp-box-apex', 'cmp-box-exit', 'syncPhaseCards', 'phase-active', 'preservePlayback', 'findCornerIdxForLapDist'):
        assert tok in html, f'Missing live Race Review phase/follow token {tok} in index.html'

    assert 'this.domElement = dom' in r3d_js
    assert 'sRGBEncoding' in r3d_js
    assert 'this.renderer.shadowMap.enabled = false' in r3d_js
    assert 'this.staticGateGroup' in r3d_js
    assert 'ResizeObserver' in r3d_js
    assert 'v.distanceTo(this.camera.position)' in r3d_js
    assert 'preserveCam' in r3d_js
    assert '_stint_cache_key' in open(os.path.join(ROOT, 'app.py'), encoding='utf-8').read()

    assert 'km/h' not in lua
    assert 'abs_in_action' in lua and 'tc_in_action' in lua
    assert 'render.CullMode.None' in lua
    assert 'quadSupported' in lua
    assert 'traceAccum' in lua
    assert 'BRAKE IN %.0fm' in lua
    assert 'local podH = 104' in lua
    assert 'local tw, th = 32, 16' in lua
    assert 'local plotW = pw - 86' in lua
    assert 'car.tcInAction' not in lua, 'Invalid CSP FFI field car.tcInAction crashes draw3D/update!'
    assert 'car.tractionControlInAction' in lua


def test_no_unsolicited_voice_feedback_on_launch_only_on_review_request():
    app_src = open(os.path.join(ROOT, 'app.py'), encoding='utf-8').read()
    html = open(os.path.join(ROOT, 'cockpit_ui', 'index.html'), encoding='utf-8').read()

    # Launch / track initialization must never speak habit study feedback automatically
    assert 'def _run_pre_race_habit_study(self, speak_briefing: bool = False)' in app_src
    assert '_run_pre_race_habit_study(speak_briefing=True)' not in app_src
    assert '_run_pre_race_habit_study(speak_briefing=False)' in app_src

    # Verify default _run_pre_race_habit_study call stays silent on voice and radio text
    class _StubVoice:
        def __init__(self):
            self.spoken = []

        def say(self, text, **kw):
            self.spoken.append(text)

    class _StubCoach:
        enabled = True
        last_message = 'Start Assetto Corsa and enter a track session.'

    stub = App.__new__(App)
    stub.active_track_key = 'test_track'
    stub.active_car = 'gt3'
    stub.model = type('M', (), {'ready': True})()
    stub._habit_study_pair = ''
    stub.latest_telemetry = None
    stub.voice = _StubVoice()
    stub.coach = _StubCoach()
    stub.log = lambda *a, **k: None
    stub.get_coach_stint_payload = lambda apply_auto_study=True: {
        'study': {'applied': True, 'briefing': 'Studied last 3 laps...'}
    }
    stub._run_pre_race_habit_study()
    assert stub.voice.spoken == [], f'Unsolicited voice spoken on launch: {stub.voice.spoken}'
    assert stub.coach.last_message == 'Start Assetto Corsa and enter a track session.'

    # Race Review stays focused (no Sample Telemetry / Refresh / duplicate Ask Coach / duplicate Stage Voice clutter)
    for gone_id in ('id="rev-demo"', 'id="rev-refresh"', 'id="rev-coach-input"', 'id="rev-coach-ask"', 'id="pb-voice-walk"'):
        assert gone_id not in html, f'Decluttered UI token still present: {gone_id}'
    # Live Coach exposes true hands-free Gemini 3.8 Live Pit-Wall Comms Bar (no typing box)
    for gone_live in ('id="coach-input"', 'id="coach-send"', 'recInst.continuous'):
        assert gone_live not in html, f'Legacy typing/browser-speech token still present: {gone_live}'
    for live_tok in ('id="coach-mic"', 'id="coach-chat-log"', 'id="ai-mic-meter"', 'id="ai-live-pill"', 'id="sel-mic"', 'toggle_live_mic', 'set_live_mic_device'):
        assert live_tok in html, f'Missing Live Pit-Wall Comms token: {live_tok}'
    assert 'flex-wrap: wrap' in html and 'id="coach-ai-reload"' in html
    assert 'st.coach_prompt.question' not in html
    with tempfile.TemporaryDirectory() as td_ic:
        ic_u = InteractiveCoachAgent(logs_dir=td_ic)
        res_u = ic_u.handle_message('unmute')
        assert res_u.get('action_cmd') == 'unmute', f'Expected unmute action_cmd: {res_u}'

        # Full App.handle_cockpit_coach_chat regression (ensures build_proactive_prompt never crashes with unexpected args)
        chat_stub = App.__new__(App)
        chat_stub.interactive_coach = ic_u
        chat_stub.active_track_key = 'test_track'
        chat_stub.active_track = 'test_track'
        chat_stub.active_car = 'gt3'
        chat_stub.review = None
        chat_stub.model = type('M', (), {'ready': True, 'track': 'test_track'})()
        chat_stub.coach = Instructor()
        chat_stub.coach.enabled = False
        chat_stub._stint_cache = None
        chat_stub._speed_unit = lambda: 'mph'
        chat_stub._hw_stats_snapshot = lambda: {}
        chat_stub.toggle_coaching = lambda: setattr(chat_stub.coach, 'enabled', not chat_stub.coach.enabled)
        chat_stub.log = lambda *a, **k: None
        chat_stub.voice = None
        res_chat = chat_stub.handle_cockpit_coach_chat('unmute', speak_reply=False)
        assert res_chat.get('action_cmd') == 'unmute', f'handle_cockpit_coach_chat failed: {res_chat}'
        assert len(res_chat.get('history') or []) >= 2, f'Expected history in chat reply: {res_chat}'
        assert chat_stub.coach.enabled is True


def test_cue_timing_layout_length_direction_and_banked_sweeper():
    import ctypes
    from app import Static
    from coach_engine import ahead_dist

    # 1. Static struct exposes AC trackSPlineLength and trackConfiguration at exact 684-byte layout
    assert ctypes.sizeof(Static) == 684, f'Unexpected Static size: {ctypes.sizeof(Static)}'
    assert hasattr(Static, 'trackSPlineLength') and hasattr(Static, 'trackConfiguration')

    # 2. Length mismatch guard & _load_spline_payload reject Oval spline when Roval length expected
    assert App._track_length_matches(3877.2, 3877.24)
    assert not App._track_length_matches(2432.8, 3877.24)
    with tempfile.TemporaryDirectory() as td:
        sp_path = os.path.join(td, 'track_spline.json')
        with open(sp_path, 'w', encoding='utf-8') as f:
            json.dump({
                'track_id': 'aa_atlanta_motor_speedway',
                'layout_id': 'oval',
                'length_m': 2432.82,
                'points': [[float(i), 0.0, 0.0, 20.0, 8.0] for i in range(20)],
            }, f)
        stub = App.__new__(App)
        stub._state_search_dirs = lambda: [td]
        stub._csp_status = None
        d_bad, _ = stub._load_spline_payload('aa_atlanta_motor_speedway', 'aa_atlanta_motor_speedway', expected_length_m=3877.24)
        assert d_bad is None, f'Should reject 2432m spline when 3877m expected: {d_bad}'
        d_ok, _ = stub._load_spline_payload('aa_atlanta_motor_speedway', 'aa_atlanta_motor_speedway', expected_length_m=2432.82)
        assert d_ok is not None

    # 3. AC XZ direction sign: counter-clockwise circle in XZ (theta increasing from +X toward -Z, wait: in AC +X right +Z down, CCW oval has x=R*cos(t), z=-R*sin(t) => left turn!)
    tm_ccw = TrackModel('ccw_oval', '')
    n_pts = 180
    r_oval = 200.0
    pts_ccw = [(r_oval * math.cos(2.0 * math.pi * i / n_pts), 0.0, -r_oval * math.sin(2.0 * math.pi * i / n_pts)) for i in range(n_pts)]
    # Add two tighter bends by squashing into an oval-like loop with clear corners
    pts_oval = [
        (300.0 * math.cos(2.0 * math.pi * i / n_pts), 0.0, -140.0 * math.sin(2.0 * math.pi * i / n_pts))
        for i in range(n_pts)
    ]
    assert tm_ccw.build_from_spline(pts_oval, is_closed=True, track='ccw_oval')
    assert all(c.direction == 'left' for c in tm_ccw.corners), f'CCW AC oval detected wrong direction: {[c.direction for c in tm_ccw.corners]}'
    for c in tm_ccw.corners:
        d_ti = ahead_dist(c.turn_in, c.apex, tm_ccw.length, True)
        assert 6.0 <= d_ti <= 30.0, f'turn_in distance out of [6, 30]m: {d_ti}'

    # 4. Instructor suppresses Turn-in when already pulling >=0.65G in same direction & skips false OVERSPEED on banked sweeper
    inst = Instructor()
    inst.set_car('test_gt3')
    inst.solve_lap(tm_ccw, inst.car_profile)
    c1 = tm_ccw.corners[0]
    t_already_turning = T(
        ts=2.0, speed=140.0, throttle=0.5, brake=0.0, steer=-0.15, gear=4, rpm=6500,
        latg=0.85, longg=0.0, slip=0.2, tyres=0, progress=(c1.turn_in - 18.0 / tm_ccw.length) % 1.0,
        lap=1, lap_ms=2000, last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0, track='ccw_oval', car='test_gt3',
    )
    msgs_turning = inst.update(t_already_turning, tm_ccw, None, now=2.0)
    assert not any('turn in' in m.lower() for m in msgs_turning), f'Turn-in fired while already pulling 0.85G left: {msgs_turning}'

    # Clean banked sweeper: wide-radius zero-brake turn does not fire Too fast! or escalate auto_watch_corners
    tm_bank = TrackModel('bank_trk')
    pts_bank = [
        (300.0 * math.cos(2.0 * math.pi * i / 120), 0.0, -300.0 * math.sin(2.0 * math.pi * i / 120))
        for i in range(120)
    ]
    assert tm_bank.build_from_spline(pts_bank, is_closed=True, track='bank_trk')
    c_bank = Corner(
        number=10, progress=0.50, direction='left', severity='hard', peak_deg=120.0,
        approach=0.35, position=0.45, brake=0.47, turn_in=0.49, apex=0.50, exit=0.60,
        min_radius_m=186.0, solver_speed_kmh=141.0, solver_brake_dist_m=0.0,
    )
    tm_bank.corners = [c_bank]
    inst2 = Instructor()
    inst2.set_car('test_gt3')
    t_bank = T(
        ts=5.0, speed=174.0, throttle=1.0, brake=0.0, steer=-0.09, gear=4, rpm=6500,
        latg=1.6, longg=0.2, slip=0.2, tyres=0, progress=0.485,
        lap=1, lap_ms=5000, last_ms=0, best_ms=0, x=pts_bank[58][0], y=0.0, z=pts_bank[58][2], track='bank_trk', car='test_gt3',
    )
    msgs_bank = inst2.update(t_bank, tm_bank, None, now=5.0)
    assert not any('too fast' in m.lower() for m in msgs_bank), f'False OVERSPEED on banked sweeper: {msgs_bank}'
    cm_bank = inst2._empty_corner_metrics()
    cm_bank.update({
        'min_speed': 190.0,
        'apex_speed': 192.0,
        'apex_line_error': 1.0,
        'brake_start_dist': None,
        'exit_throttle_sum': 3.0,
        'exit_samples': 3,
    })
    _, _, _, _, _ = inst2._evaluate_corner_debrief(c_bank, cm_bank, tm_bank, target=141.0, turn_in_dist=20.0, now=50.0, speak_allowed=True)
    assert 10 not in inst2.auto_watch_corners, f'Clean banked sweeper poisoned auto_watch_corners: {inst2.auto_watch_corners}'
    assert inst2.corner_clean_speed_kmh.get(10, 0.0) > 180.0

    # 5. InteractiveCoachAgent ignores zero-loss on-line overspeed in auto-study
    with tempfile.TemporaryDirectory() as td:
        ic = InteractiveCoachAgent(logs_dir=td)
        res = ic.apply_auto_habit_study({
            'laps_analyzed': 3,
            'avg_coasting_ms': 100,
            'corner_stats': [{
                'number': 10, 'dominant_issue': 'overspeed',
                'avg_time_loss_s': 0.0, 'avg_line_error_m': 1.0, 'avg_speed_delta': -59.4,
            }],
        }, track_name='Atlanta')
        assert not res['applied'] and not ic.profile.auto_watch_corners, f'Zero-loss sweeper poisoned study: {res}'


def test_lap_timing_carryover_and_overspeed_prewarm():
    import time
    from app import Session, compute_lap_time_ms

    # 1. compute_lap_time_ms must ignore Lap N-2 carryover in rows[:5] and Lap N-1 carryover in lap_ms[:5],
    #    and must NOT accept a stale Lap N-1 last_ms in rows[-15:].
    rows = []
    for k in range(150):
        # First 4 frames still hold Lap N-2 last_ms=114796 and Lap N-1 final lap_ms=103932
        lms = 103932 if k < 4 else (k * 688)
        last_v = 114796 if k < 4 else 103938
        rows.append(T(
            ts=1000.0 + k * 0.02, speed=140.0, throttle=0.8, brake=0.0, steer=0.0,
            gear=4, rpm=6500, latg=0.2, longg=0.1, slip=0.1, tyres=0,
            progress=k / 150.0, lap=5, lap_ms=lms, last_ms=last_v, best_ms=100000,
            x=0.0, y=0.0, z=0.0, track='aa_atlanta_motor_speedway', car='mpg_corvette_c8_zr1',
        ))
    # Actual Lap 5 max lap_ms at finish is 103197 (since 149*688 = 102512, let's set final frames to 103197),
    # while stale last_ms remains 103938.
    rows[-1].lap_ms = 103197
    assert compute_lap_time_ms(rows) == 103197, f'Picked stale last_ms: {compute_lap_time_ms(rows)}'

    # 2. Session.add() holds _pending_lap past frame 4 until frame 6 when AC updates last_ms
    import app as _app_mod
    with tempfile.TemporaryDirectory() as td:
        orig_logs = _app_mod.LOGS
        _app_mod.LOGS = td
        try:
            saved = []

            class _DummyWriter:
                def write_row(self, path, row):
                    pass

            sess = Session(writer=_DummyWriter())
            for k in range(130):
                r = T(
                    ts=2000.0 + k * 0.017, speed=160.0, throttle=1.0, brake=0.0, steer=0.0,
                    gear=4, rpm=6500, latg=0.1, longg=0.2, slip=0.1, tyres=0,
                    progress=min(0.999, k / 130.0), lap=4, lap_ms=k * 790, last_ms=114796, best_ms=100000,
                    x=0.0, y=0.0, z=0.0, track='aa_atlanta_motor_speedway', car='mpg_corvette_c8_zr1',
                )
                sess.add(r, is_closed=True, layout='roval')
            # Simulate lap rollover where last_ms does not update until frame 6
            sess._last_split_ts = time.time() - 5.0
            for f_idx in range(1, 7):
                new_last = 103938 if f_idx == 6 else 114796
                r_next = T(
                    ts=2002.5 + f_idx * 0.017, speed=180.0, throttle=1.0, brake=0.0, steer=0.0,
                    gear=5, rpm=6500, latg=0.0, longg=0.2, slip=0.1, tyres=0,
                    progress=0.001 * f_idx, lap=5, lap_ms=17 * f_idx, last_ms=new_last, best_ms=100000,
                    x=0.0, y=0.0, z=0.0, track='aa_atlanta_motor_speedway', car='mpg_corvette_c8_zr1',
                )
                res = sess.add(r_next, is_closed=True, layout='roval', on_lap_saved=lambda p, rw, mt: saved.append((p, mt)))
                if f_idx < 6:
                    assert sess._pending_lap is not None, f'_pending_lap timed out too early on frame {f_idx}'
                else:
                    assert res is not None and sess._pending_lap is None
            time.sleep(0.15)
            for th in sess._save_threads:
                th.join(timeout=2.0)
            assert saved and saved[-1][1].get('lap_time_ms') == 103938, f'Missed frame-6 last_ms update: {saved}'
        finally:
            _app_mod.LOGS = orig_logs

    # 3. _corner_warm_texts() covers proactive overspeed/hot-approach phrases & no coasting in prewarm_voice_for_model
    tm = TrackModel('aa_atlanta_motor_speedway', 'roval')
    c1 = Corner(
        number=1, progress=0.50, direction='left', severity='medium', peak_deg=45.0,
        approach=0.38, position=0.45, brake=0.47, turn_in=0.49, apex=0.50, exit=0.58,
        min_radius_m=47.8, solver_speed_kmh=92.0, solver_brake_dist_m=120.0,
    )
    tm.corners = [c1]
    tm.length = 3877.24
    tm.ready = True
    inst = Instructor()
    inst.set_car('mpg_corvette_c8_zr1')
    stub = App.__new__(App)
    stub.model = tm
    stub.coach = inst
    stub.reference = []
    stub._csp_status = {'car_spec': {'gear_count': 8}}
    warm_list = stub._corner_warm_texts(c1, tm.corners)
    assert any('Too fast! Brake hard to' in s for s in warm_list), f'Missing Too fast prewarm: {warm_list[:5]}'
    assert any('Coming in fast for Turn 1' in s for s in warm_list), 'Missing Coming in fast prewarm'
    assert any('Watch Turn 1' in s for s in warm_list), 'Missing Watch Turn prewarm'
    assert any('Still too fast for Turn 1' in s for s in warm_list), 'Missing Still too fast prewarm'
    app_src = open(os.path.join(ROOT, 'app.py'), encoding='utf-8').read()
    assert 'No coasting — brake earlier or stay on gas.' in app_src


def test_gemini_live_coach_architecture_and_safety():
    import gemini_live_coach as glc
    from interactive_coach import FocusProfile

    gitignore = open(os.path.join(ROOT, '.gitignore'), encoding='utf-8').read()
    assert '.env' in gitignore, '.gitignore must exclude .env files'
    assert glc.GEMINI_LIVE_MODEL == 'gemini-3.8-live'
    glc_src = open(os.path.join(ROOT, 'gemini_live_coach.py'), encoding='utf-8').read()
    assert 'v1beta' in glc_src, 'gemini_live_coach must specify api_version v1beta for gemini-3.8-live'
    assert 'language_code="en-US"' in glc_src and 'EXCLUSIVELY in clear American English' in glc_src

    # Adaptive noise gate & speaker echo suppression (post DC removal)
    gate_coach = glc.GeminiLiveCoach(base_dir=ROOT)
    assert gate_coach.evaluate_mic_gate(0.015, 100.0, False) == (False, False)
    assert gate_coach.evaluate_mic_gate(0.08, 100.1, False) == (True, False)
    gate_coach._was_streaming_audio = True
    # Stays open within 850ms hangover even if signal momentarily dips
    assert gate_coach.evaluate_mic_gate(0.015, 100.4, False) == (True, False)
    # Emits stream end after hangover expires cleanly when signal returns to quiet floor
    assert gate_coach.evaluate_mic_gate(0.015, 101.1, False) == (False, True)
    # AI speaker echo window blocks even loud room peaks
    gate_coach._ai_drain_until_ts = 105.0
    assert gate_coach.evaluate_mic_gate(0.40, 105.2, False) == (False, False)
    # Noisy idle mic (0.145) must cap _noise_floor <= 0.085 and still open for normal speech (0.18)
    noisy_gate = glc.GeminiLiveCoach(base_dir=ROOT)
    for k in range(250):
        noisy_gate.evaluate_mic_gate(0.145, 200.0 + k * 0.1, False)
    assert noisy_gate._noise_floor <= 0.085, f'Noisy mic runaway _noise_floor={noisy_gate._noise_floor}'
    assert noisy_gate.evaluate_mic_gate(0.18, 230.0, False) == (True, False)
    # Multi-turn receive loop must wrap session.receive() in while self._running
    assert 'while self._running and not stop_session.is_set():\n                        got_any = False\n                        async for response in session.receive():' in glc_src
    # Stale session resumption handle clears cleanly on reload_api_key
    gate_coach._resumption_handle = 'stale-handle-1008'
    gate_coach.reload_api_key()
    assert gate_coach._resumption_handle is None

    decls = glc.build_live_tool_declarations()
    assert len(decls) >= 5
    for d in decls:
        assert 'NON_BLOCKING' in str(d.behavior), f'Tool {d.name} must be NON_BLOCKING: {d.behavior}'

    with tempfile.TemporaryDirectory() as td:
        assert glc.load_gemini_api_key(td) == ''
        env_p = os.path.join(td, '.env')
        with open(env_p, 'w', encoding='utf-8') as f:
            f.write('# local secret\nGEMINI_API_KEY="test-key-123"\n')
        orig_env = os.environ.pop('GEMINI_API_KEY', None)
        try:
            assert glc.load_gemini_api_key(td) == 'test-key-123'
            with open(env_p, 'w', encoding='utf-8') as f:
                f.write('GEMINI_API_KEY=Bearer AQ.Abcdef1234567890_xyz123456\n')
            assert glc.load_gemini_api_key(td) == 'AQ.Abcdef1234567890_xyz123456'
        finally:
            if orig_env is not None:
                os.environ['GEMINI_API_KEY'] = orig_env

    # Safe-straight & pit gating for unprompted teacher check-ins
    assert glc.is_safe_for_proactive_checkin(0.0, 20.0, 0.0, 0.0, 'PIT') is True
    assert glc.is_safe_for_proactive_checkin(0.0, 20.0, 0.0, 0.0, 'STAGING (STANDBY)') is True
    assert glc.is_safe_for_proactive_checkin(150.0, 300.0, 2.0, 0.0, 'FLYING') is True
    assert glc.is_safe_for_proactive_checkin(140.0, 160.0, 14.0, 0.0, 'FLYING') is True
    assert glc.is_safe_for_proactive_checkin(150.0, 120.0, 2.0, 0.0, 'FLYING') is False
    assert glc.is_safe_for_proactive_checkin(150.0, 300.0, 2.0, 0.3, 'FLYING') is False
    assert glc.is_safe_for_proactive_checkin(150.0, 300.0, 25.0, 0.0, 'FLYING') is False
    assert glc.match_gemini_voice_for_edge_voice('Natural HD - Ava (Lifelike)') == 'Aoede'
    assert glc.match_gemini_voice_for_edge_voice('Natural HD - Andrew (Race Engineer)') == 'Puck'

    # Single real AI voice mode silences scripted Edge-TTS while connected & listening
    pv_stub = App.__new__(App)
    pv_stub.live_ai = type('AI', (), {'get_status': lambda _s: {'connected': True, 'mic_enabled': True}})()
    assert pv_stub._is_live_ai_primary_voice() is True
    pv_stub.live_ai = type('AI', (), {'get_status': lambda _s: {'connected': True, 'mic_enabled': False}})()
    assert pv_stub._is_live_ai_primary_voice() is False

    # FocusProfile current_drill serialization & badge
    with tempfile.TemporaryDirectory() as td_ic:
        ic = InteractiveCoachAgent(logs_dir=td_ic)
        ic.profile.current_drill = 'Turn 9 Trail-Brake'
        ic._save()
        ic2 = InteractiveCoachAgent(logs_dir=td_ic)
        assert ic2.profile.current_drill == 'Turn 9 Trail-Brake'
        assert any(b.get('id') == 'current_drill' and 'DRILL:' in b.get('label', '') for b in ic2.active_badges())
        ic2.dismiss_badge('current_drill')
        assert ic2.profile.current_drill == ''

    # Dossier and corner telemetry snapshot on stub App
    stub = App.__new__(App)
    stub.model = type('M', (), {'ready': True, 'track': 'Atlanta', 'corners': [
        Corner(
            number=5, progress=0.5, direction='left', severity='hard', peak_deg=45.0,
            approach=0.38, position=0.45, brake=0.47, turn_in=0.49, apex=0.50, exit=0.55,
            solver_speed_kmh=100.0, solver_brake_dist_m=90.0,
        ),
    ], 'next_corner': lambda _self, p: (None, 350.0)})()
    stub.active_track = 'Atlanta'
    stub.active_track_key = 'Atlanta__roval'
    stub.active_car = 'gt3'
    stub.active_layout = 'roval'
    stub.fastest_lap_time_str = '1:24.100'
    stub.latest_telemetry = None
    stub.interactive_coach = InteractiveCoachAgent(logs_dir=tempfile.gettempdir())
    stub._stint_cache = {'laps_analyzed': 2, 'avg_skill_score': 82, 'avg_coasting_ms': 140, 'top_corners': [], 'corner_stats': [
        {'number': 5, 'avg_time_loss_s': 0.42, 'dominant_issue': 'overspeed'}
    ]}
    stub._prev_lap_corner_map = {5: {'turn': 5, 'time_loss_s': 0.45}}
    stub._speed_scale = lambda: 0.621371
    stub._speed_label = lambda: 'MPH'
    dossier = stub.get_live_driving_dossier()
    assert dossier['ok'] is True and dossier['stint_laps'] == 2
    snap = stub.get_corner_telemetry_snapshot(5)
    assert snap['ok'] is True and snap['turn_number'] == 5 and snap['last_completed_lap']['time_loss_s'] == 0.45


def test_audio_scv_gain_limiter_and_duplex_ducking():
    import array
    import gemini_live_coach as glc
    from app import Voice, scale_pcm16_with_limiter

    # 1. Both PCM16 limiters handle silence, passthrough, 2.5x boost soft-limiting, and odd byte counts
    raw = array.array('h', [0, 8000, -16000, 26000, -30000]).tobytes()
    assert scale_pcm16_with_limiter(raw, 0.0) == b'\x00' * len(raw)
    assert scale_pcm16_with_limiter(raw, 1.0) == raw
    boosted = scale_pcm16_with_limiter(raw, 2.5, normalize_peak=True)
    out_arr = array.array('h')
    out_arr.frombytes(boosted)
    assert max(abs(x) for x in out_arr) <= 32767 and abs(out_arr[1]) > 8000

    assert glc._scale_pcm16_with_limiter(raw, 0.0) == b'\x00' * len(raw)
    assert glc._scale_pcm16_with_limiter(raw + b'\x01', 1.8) != b''  # odd-byte safe
    glc_arr = array.array('h')
    glc_arr.frombytes(glc._scale_pcm16_with_limiter(raw, 2.4))
    assert max(abs(x) for x in glc_arr) <= 32767 and abs(glc_arr[1]) > 15000

    # 2. SCV adaptive gain scales cleanly across off / mild / strong and resets when disconnected
    stub = App.__new__(App)
    stub.voice_volume_pct = 140
    stub.adaptive_volume_mode = 'off'
    stub.connected = True
    stub._cached_max_rpm = 8000
    stub.latest_telemetry = T(ts=1.0, speed=230.0, throttle=1.0, brake=0.0, steer=0.0, gear=6, rpm=7800, latg=0.0, longg=0.2, slip=0.1, tyres=0, progress=0.1, lap=1, lap_ms=1000, last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0, track='amp', car='gt3')
    assert abs(stub.compute_live_voice_gain() - 1.40) < 1e-4

    stub.adaptive_volume_mode = 'mild'
    g_mild = stub.compute_live_voice_gain()
    stub.adaptive_volume_mode = 'strong'
    g_strong = stub.compute_live_voice_gain()
    assert g_strong > g_mild > 1.40 and g_strong <= 2.5
    stub.connected = False
    assert abs(stub.compute_live_voice_gain() - 1.40) < 1e-4

    # 3. GeminiLiveCoach ducking suppression, _out_stream=None leak protection, and all tool calls
    with tempfile.TemporaryDirectory() as td:
        ic = InteractiveCoachAgent(logs_dir=td)
        app_stub = App.__new__(App)
        app_stub.interactive_coach = ic
        app_stub.coach = Instructor()
        app_stub.voice = type('V', (), {'is_playing': True, 'say': lambda *a, **k: None})()
        app_stub.active_track_key = 'amp'
        app_stub.active_car = 'gt3'
        app_stub.brake_tones_enabled = True
        app_stub.voice_volume_pct = 140
        app_stub.adaptive_volume_mode = 'strong'
        app_stub.connected = False
        app_stub._cached_max_rpm = 8000
        app_stub.latest_telemetry = None
        app_stub._speed_unit = lambda: 'mph'
        app_stub._audio_prefs_path = lambda: os.path.join(td, 'audio_prefs.json')
        app_stub.log = lambda *a, **k: None
        app_stub._apply_focus_profile_to_engine = lambda: app_stub.coach.set_focus_profile(ic.profile.to_dict())
        app_stub._combined_focus_badges = lambda: ic.active_badges()
        app_stub.apply_live_practice_drill = lambda d, fg='auto', t=None, q=False, clear_all=False: {'ok': True, 'drill': d, 'turns': t, 'cleared': clear_all}
        app_stub.toggle_brake_tones = lambda: setattr(app_stub, 'brake_tones_enabled', not app_stub.brake_tones_enabled)

        live_ai = glc.GeminiLiveCoach(app_ref=app_stub, base_dir=ROOT)
        # Blocked during local TTS or when output stream fails
        live_ai._push_output_pcm(raw * 10)
        assert len(live_ai._out_buf) == 0
        app_stub.voice.is_playing = False
        live_ai._ducked_until_ts = 9e12
        live_ai._push_output_pcm(raw * 10)
        assert len(live_ai._out_buf) == 0
        live_ai._ducked_until_ts = 0.0
        live_ai._ensure_output_stream = lambda: None
        live_ai._out_stream = None
        live_ai._push_output_pcm(raw * 10)
        assert len(live_ai._out_buf) == 0

        r_cal = live_ai._execute_tool_call('calibrate_corner_cues', {'turn_number': 7, 'flat_out': True, 'target_speed_mph': 75.0})
        assert r_cal['ok'] is True and 7 in ic.profile.flat_corners
        r_vol = live_ai._execute_tool_call('adjust_voice_volume', {'volume_pct': 10, 'adaptive_mode': 'mild'})
        assert r_vol['ok'] is True and r_vol['voice_volume_pct'] == 40 and r_vol['adaptive_volume_mode'] == 'mild'
        r_drill = live_ai._execute_tool_call('set_practice_drill', {'drill_name': 'T5 Apex', 'focus_goal': 'apex_line', 'target_turns': [5.0]})
        assert r_drill['ok'] is True and r_drill['turns'] == [5]
        r_bt = live_ai._execute_tool_call('set_brake_tones', {'enabled': False})
        assert r_bt['ok'] is True and r_bt['brake_tones_enabled'] is False
        r_clr = live_ai._execute_tool_call('clear_practice_drills', {})
        assert r_clr['ok'] is True and r_clr['cleared'] is True

    # 4. Voice.get_duration_s works safely with cache hit under lock
    v_test = Voice.__new__(Voice)
    import collections, threading
    v_test.lock = threading.RLock()
    v_test.edge_voice = 'en-US-AvaNeural'
    v_test._pcm_cache = collections.OrderedDict()
    v_test._dur_cache = {}
    v_test._mp3_est_cache = {}
    v_test.cache_dir = ''
    k = v_test._cue_cache_key('en-US-AvaNeural', v_test._cue_rate('Turn in.'), 'Turn in.')
    v_test._pcm_cache[k] = (b'\x00\x00' * 24000, 24000, 1)
    assert abs(v_test.get_duration_s('Turn in.') - 1.0) < 0.01


def test_collaborative_calibration_flat_out_and_last_corner_qa():
    with tempfile.TemporaryDirectory() as td:
        ic = InteractiveCoachAgent(logs_dir=td)
        # 1. Ambiguity & phrasing guards
        r_now = ic.handle_message('now turn brake tones on')
        assert r_now['action_cmd'] == 'brake_tones_on', f'False off on "now": {r_now}'
        r_q_flat = ic.handle_message('Is Turn 5 flat out?')
        assert 5 not in ic.profile.flat_corners, f'Question mutated flat_corners: {r_q_flat}'
        r_ti_earlier = ic.handle_message('Call turn-in earlier than that')
        assert ic.profile.turn_in_offset_m > 0.0, f'"earlier than that" went wrong sign: {r_ti_earlier}'

        # 2. _last corner Q&A resolves to _last even when active_corner_num is the upcoming turn
        live_map = {
            '_last': {
                'turn': 5, 'rating': 'early_turn_in', 'brake_start_m': 70.0,
                'apex_speed_kmh': 96.56, 'target_speed_kmh': 104.6,
                'apex_line_error_m': 2.4, 'debrief': 'Patient on turn-in.',
            },
            7: {
                'turn': 7, 'rating': 'clean', 'brake_start_m': 0.0,
                'apex_speed_kmh': 140.0, 'target_speed_kmh': 140.0,
                'apex_line_error_m': 0.5, 'debrief': 'Clean.',
            },
        }
        r_last = ic.handle_message('How was that last corner?', active_corner_num=7, live_corners=live_map, speed_unit='mph')
        assert 'Turn 5' in r_last['reply'] and '60 vs 65 MPH' in r_last['reply'] and 'early turn in' in r_last['reply'], f'Wrong last corner Q&A: {r_last}'

        # 3. calibrate_corner flat_out + dismiss_badge('flat_N') cleanly removes corner_overrides['flat_out']
        ic.calibrate_corner(turn_number=3, flat_out=True, target_speed_kmh=100.0, speed_unit='kmh')
        badges_kmh = ic.active_badges(speed_unit='kmh')
        assert any('flat_3' == b['id'] for b in badges_kmh)
        assert any('100KMH' in b['label'] for b in badges_kmh), f'Expected KMH badge: {badges_kmh}'
        ic.dismiss_badge('flat_3')
        assert 3 not in ic.profile.flat_corners
        assert not (ic.profile.corner_overrides.get('3') or {}).get('flat_out')

        # 4. Instructor honors flat_corners completely (no carry-speed/overspeed/brake/yellow HUD) + negative turn-in offset clamps safely before apex
        pts = [(260.0 * math.cos(2.0 * math.pi * i / 120), 0.0, -260.0 * math.sin(2.0 * math.pi * i / 120)) for i in range(120)]
        tm = TrackModel('flat_cal_test')
        tm.build_from_spline(pts, is_closed=True, track='flat_cal_test')
        c1 = Corner(
            number=1, progress=0.50, direction='left', severity='hard', peak_deg=70.0,
            approach=0.35, position=0.45, brake=0.47, turn_in=0.494, apex=0.50, exit=0.56,
            min_radius_m=48.0, solver_speed_kmh=90.0, solver_brake_dist_m=110.0,
        )
        tm.corners = [c1]
        inst = Instructor(verbosity='detailed', speed_unit='mph')
        inst.set_car('test_gt3')
        inst.set_focus_profile({'flat_corners': [1], 'turn_in_offset_m': -20.0})
        t_hot = T(ts=10.0, speed=170.0, throttle=1.0, brake=0.0, steer=0.0, gear=4, rpm=6800, latg=0.2, longg=0.1, slip=0.1, tyres=0, progress=0.46, lap=1, lap_ms=5000, last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0, track='flat_cal_test', car='test_gt3')
        msgs_flat = inst.update(t_hot, tm, None, now=10.0)
        assert not msgs_flat, f'Flat-out corner spoke unexpected cues: {msgs_flat}'

        # Check negative turn-in offset stays strictly ahead of c1.apex (cal_ti_p < c1.apex)
        inst.set_focus_profile({'flat_corners': [], 'turn_in_offset_m': -24.0})
        trig = inst._triggers(c1, t_hot, tm, None)
        assert trig['cal_turn_in_dist'] >= 2.0

        # Static AC1 ABS=0.12 does NOT block lockup alert
        t_lock = T(ts=12.0, speed=120.0, throttle=0.0, brake=0.90, steer=0.0, gear=3, rpm=5500, latg=0.1, longg=-1.1, slip=1.9, tyres=0, progress=0.10, lap=1, lap_ms=6000, last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0, track='flat_cal_test', car='test_gt3', slip_f=1.9, slip_r=0.2, abs_active=0.12)
        msgs_lock = inst.update(t_lock, tm, None, now=12.0)
        assert any('Front lock' in m for m in msgs_lock), f'Static ABS=0.12 suppressed front lock: {msgs_lock}'

        # App speed_status respects flat_corners
        stub = App.__new__(App)
        stub.model = tm
        stub.coach = inst
        stub.reference = []
        inst.set_focus_profile({'flat_corners': [1]})
        lbl, _, _, col = stub.speed_status(t_hot)
        assert lbl == 'GREEN' and col == 'green', f'Expected GREEN for flat-out corner: {(lbl, col)}'


def test_review_pedal_shapes_and_cockpit_calibrate_api():
    import urllib.request
    from cockpit_server import CockpitWebServer

    # 1. Square threshold plateau should score as SHARK-FIN, NOT CLIFF-DUMP
    plateau_rows = []
    for k in range(36):
        t_k = k * 0.02
        if k < 4:
            b = 0.25 * (k + 1)
        elif k < 18:
            b = 0.88 if k != 17 else 0.90  # slight bump at end of threshold plateau
        else:
            b = max(0.0, 0.86 * (1.0 - (k - 17) / 16.0))
        thr = 0.9 if b <= 0.0 else 0.0
        plateau_rows.append({'ts': 10.0 + t_k, 'brake': b, 'throttle': thr, 'speed': 130.0 - k * 1.5, 'steer': 0.1, 'abs_active': 0.0, 'slip_f': 0.2, 'slip_r': 0.2, 'final_ff': 0.3})
    ps = evaluate_corner_pedal_shape(plateau_rows)
    assert ps['brake_shape'] == 'SHARK-FIN', f'Plateau misclassified as {ps["brake_shape"]}'
    assert ps['pre_brake_coast_ms'] == 0 and ps['mid_corner_coast_ms'] == 0

    # 2. Lift-only coasting classifies as mid_corner_coast_ms, NOT pre_brake_coast_ms
    lift_rows = [{'ts': 20.0 + k * 0.05, 'brake': 0.0, 'throttle': 0.0, 'speed': 110.0, 'steer': 0.15, 'abs_active': 0.0, 'slip_f': 0.1, 'slip_r': 0.1, 'final_ff': 0.2} for k in range(12)]
    ls = evaluate_corner_pedal_shape(lift_rows)
    assert ls['pre_brake_coast_ms'] == 0 and ls['mid_corner_coast_ms'] >= 450, f'Expected mid_corner_coast_ms: {ls}'

    # 3. Clean-lap generate_pit_debrief must not fabricate a fake "Time Leak" on a clean corner
    from review_engine import CornerReview
    clean_cr = [
        CornerReview(number=1, progress=0.2, direction='left', target_speed=100.0, min_speed=100.0, speed_delta=0.0, brake_start_m=80.0, line_error_m=0.5, exit_throttle=0.95, lesson='Clean', time_loss_est=0.02, impact_score=2.0, skill_score=95),
        CornerReview(number=2, progress=0.6, direction='right', target_speed=110.0, min_speed=109.5, speed_delta=0.5, brake_start_m=60.0, line_error_m=0.4, exit_throttle=0.96, lesson='Clean', time_loss_est=0.01, impact_score=1.5, skill_score=96),
    ]
    deb = generate_pit_debrief(clean_cr, TrackModel('clean_trk'))
    assert deb['opportunities'] == [], f'Fabricated opportunities on all-clean lap: {deb["opportunities"]}'

    # 4. CockpitWebServer /api/coach/calibrate & load_student / quit_app security
    calls = []
    class _SrvApp:
        def __init__(self):
            self.ic = InteractiveCoachAgent(logs_dir=tempfile.gettempdir())
            self.interactive_coach = self.ic
        def calibrate_live_cues(self, payload):
            calls.append(('cal', payload))
            return self.ic.calibrate_corner(
                turn_number=payload.get('corner'),
                turn_in_offset_delta_m=float(payload.get('turn_in_delta_m', 0.0) or 0.0),
                flat_out=payload.get('toggle_flat'),
            )
        def load_student(self): calls.append(('load_student', None))
        def load_review_file(self, p): calls.append(('load_review_file', p))
        def close(self): calls.append(('close', None))

    s_app = _SrvApp()
    srv = CockpitWebServer(s_app, host='127.0.0.1', port=0)
    assert srv.start(wait_timeout=2.0)
    try:
        req = urllib.request.Request(
            srv.local_url + '/api/coach/calibrate',
            data=json.dumps({'turn_in_delta_m': -8, 'speak': True}).encode('utf-8'),
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            assert resp.status == 200
            ans = json.loads(resp.read().decode('utf-8'))
            assert ans['ok'] is True and 'TURN-IN' in ans['active_badges'][0]['label']

        # load_review_csv with value=None calls load_student() without TypeError
        srv._dispatch_command({'cmd': 'load_review_csv', 'value': None, '_is_local': True})
        # quit_app blocked when _is_local=False, allowed when True
        srv._dispatch_command({'cmd': 'quit_app', 'value': None, '_is_local': False})
        assert ('close', None) not in calls
        srv._dispatch_command({'cmd': 'quit_app', 'value': None, '_is_local': True})
        import time as _t; _t.sleep(0.05)
        assert ('load_student', None) in calls and ('close', None) in calls
    finally:
        srv.stop()

    html = open(os.path.join(ROOT, 'cockpit_ui', 'index.html'), encoding='utf-8').read()
    lua = open(os.path.join(ROOT, 'csp', 'AI_Race_Instructor', 'AI_Race_Instructor.lua'), encoding='utf-8').read()
    for tok in ('id="rng-vol"', 'id="vol-eff-lbl"', 'id="sel-scv"', 'id="coach-cal-chips"', 'id="rev-flat-corner"', 'id="rev-debrief-card"', 'id="rev-activate-drill"'):
        assert tok in html, f'Missing Phase 2-4 UI element {tok}'
    assert 'Toggle Live AI Mic' in lua and "sendCommand('toggle_mic')" in lua


def test_qa_audit2_regressions():
    import collections, threading, time as _t
    from app import App, TelemetryWorker, T
    from coach_engine import Corner, Instructor, TrackModel
    from review_engine import CornerReview, analyze_with_unit, generate_pit_debrief

    # 1. 4-corner clean lap generate_pit_debrief must return opportunities == []
    clean_4 = [
        CornerReview(
            number=i, progress=0.15 * i, direction='right' if i % 2 else 'left',
            target_speed=100.0, min_speed=99.0 + i * 0.2, speed_delta=1.0 - i * 0.2,
            brake_start_m=70.0, line_error_m=0.4, exit_throttle=0.94,
            lesson='Clean', time_loss_est=0.02, impact_score=2.0 + i, skill_score=95,
        )
        for i in range(1, 5)
    ]
    deb4 = generate_pit_debrief(clean_4, TrackModel('clean_4_trk'))
    assert deb4['opportunities'] == [], f'Expected no opportunities on 4-corner clean lap: {deb4["opportunities"]}'

    # 2. TelemetryWorker.get_latest(max_age_s=0.05) expires stale samples while get_latest() keeps last sample
    sample_t = T(
        ts=1.0, speed=120.0, throttle=1.0, brake=0.0, steer=0.0, gear=4, rpm=6500,
        latg=0.0, longg=0.2, slip=0.1, tyres=0, progress=0.25, lap=1, lap_ms=12000,
        last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0, track='trk', car='car',
    )
    class _FakeAC:
        def sample(self):
            return None
    w = TelemetryWorker(_FakeAC())
    w.ring_buffer.append(sample_t)
    w._last_sample_mono = _t.perf_counter() - 0.25
    assert w.get_latest() is sample_t, 'Parameterless get_latest() must preserve last sample'
    assert w.get_latest(max_age_s=0.05) is None, 'Bounded get_latest(max_age_s=0.05) must expire stale data'
    w._last_sample_mono = _t.perf_counter()
    assert w.get_latest(max_age_s=1.0) is sample_t

    # 3. overlay_segments returns 100% green when current corner c (and next corner c2) are flat-out
    pts = [(260.0 * math.cos(2.0 * math.pi * i / 120), 0.0, -260.0 * math.sin(2.0 * math.pi * i / 120)) for i in range(120)]
    tm = TrackModel('overlay_flat_test')
    tm.build_from_spline(pts, is_closed=True, track='overlay_flat_test')
    c1 = Corner(number=1, progress=0.40, direction='left', severity='medium', peak_deg=45.0, approach=0.30, position=0.35, brake=0.37, turn_in=0.39, apex=0.40, exit=0.45, min_radius_m=80.0, solver_speed_kmh=105.0, solver_brake_dist_m=60.0)
    c2 = Corner(number=2, progress=0.48, direction='right', severity='medium', peak_deg=45.0, approach=0.42, position=0.44, brake=0.45, turn_in=0.47, apex=0.48, exit=0.52, min_radius_m=85.0, solver_speed_kmh=105.0, solver_brake_dist_m=55.0)
    tm.corners = [c1, c2]
    inst = Instructor(verbosity='detailed', speed_unit='mph')
    inst.set_car('test_gt3')
    inst.set_focus_profile({'flat_corners': [1, 2]})
    stub = App.__new__(App)
    stub.model = tm
    stub.coach = inst
    stub.reference = []
    for p_test in (0.36, 0.402, 0.415):  # before apex, rem in (-8, 0), and rem < -8 post-apex
        t_pos = T(ts=5.0, speed=180.0, throttle=1.0, brake=0.0, steer=0.0, gear=5, rpm=7200, latg=0.4, longg=0.1, slip=0.1, tyres=0, progress=p_test, lap=1, lap_ms=5000, last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0, track='overlay_flat_test', car='test_gt3')
        segs = stub.overlay_segments(t_pos)
        assert segs and all(s['color'] == 'green' for s in segs), f'Flat-out overlay leaked non-green at p={p_test}: {[s for s in segs if s["color"] != "green"][:5]}'

    # 4. get_live_driving_dossier and get_corner_telemetry_snapshot handle apex_speed_kmh & 'turn'
    stub.active_track = 'overlay_flat_test'
    stub.active_layout = ''
    stub.active_car = 'test_gt3'
    stub.fastest_lap_time_str = '1:23.456'
    stub._stint_cache = {'laps_analyzed': 1, 'corner_stats': [{'number': 1}]}
    stub._prev_lap_corner_map = {}
    stub.interactive_coach = None
    stub.telemetry_worker = w
    stub._speed_unit = lambda: 'mph'
    stub._speed_scale = lambda: 0.621371
    stub._speed_label = lambda: 'MPH'
    live_entry = {
        'turn': 1, 'lap': 2, 'direction': 'left', 'rating': 'overspeed',
        'apex_speed_kmh': 100.0, 'target_speed_kmh': 90.0, 'delta_v_kmh': 10.0,
        'apex_line_error_m': 1.5, 'debrief': 'Trail longer.',
    }
    inst.live_corner_history = {1: live_entry}
    inst.last_exited_corner = live_entry
    dossier = stub.get_live_driving_dossier()
    assert dossier['ok'] is True
    assert dossier['live_corner_telemetry'][1]['apex_speed'] == 62.1
    assert dossier['live_corner_telemetry'][1]['min_speed'] == 62.1
    assert dossier['last_exited_corner']['apex_speed'] == 62.1
    snap = stub.get_corner_telemetry_snapshot(1)
    assert snap['ok'] is True
    assert snap['live_corner_telemetry']['apex_speed'] == 62.1
    assert snap['last_exited_corner'] is not None and snap['last_exited_corner']['turn'] == 1
    assert snap['last_exited_corner']['apex_speed'] == 62.1

    # 5. Lap-completion callback path uses analyze_with_unit + CornerReview.number
    app_src = open(os.path.join(ROOT, 'app.py'), encoding='utf-8').read()
    assert 'analyze_review(' not in app_src or 'speed_unit=' not in app_src.split('lap_lessons')[1][:300]
    assert 'lr.corner.number' not in app_src and 'x.corner.number' not in app_src
    fake_rows = [
        T(ts=i * 0.05, speed=110.0, throttle=0.8, brake=0.1, steer=0.1, gear=3, rpm=5500, latg=0.5, longg=0.0, slip=0.1, tyres=0, progress=0.35 + i * 0.004, lap=1, lap_ms=i * 50, last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0, track='overlay_flat_test', car='test_gt3')
        for i in range(45)
    ]
    lap_rev = analyze_with_unit(fake_rows, tm, reference=None, speed_unit='mph')
    assert isinstance(lap_rev, list)
    for item in lap_rev:
        assert isinstance(item.number, int)

    # 6. Cockpit UI tachometer scales needle via dialMaxRpm
    html = open(os.path.join(ROOT, 'cockpit_ui', 'index.html'), encoding='utf-8').read()
    assert 'const dialMaxRpm = tachMaxK * 1000;' in html
    assert 'updDial(g, clamp(anim.rpm / dialMaxRpm, 0, 1)' in html


def test_single_channel_voice_arbitration():
    import queue, threading, time as _t
    from app import StructuredCue, Voice
    import gemini_live_coach as glc

    # 1. Interrupted Gemini turn stays dropped until turn_complete / next turn (never resumes mid-sentence)
    stub_app = type('A', (), {})()
    stub_app.voice = type('V', (), {'is_busy': False, 'is_playing': False})()
    ai = glc.GeminiLiveCoach(app_ref=stub_app, base_dir=ROOT)
    ai._ensure_output_stream = lambda: setattr(ai, '_out_stream', object())
    ai._driver_question_until_ts = _t.time() + 2.5
    # Disconnected session must NEVER keep is_conversing latched
    assert ai._connected is False and ai.is_conversing is False
    ai._connected = True
    assert ai.is_conversing is True
    ai._model_turn_active = True
    ai._push_output_pcm(b'\x10\x00' * 120)
    assert len(ai._out_buf) == 240 and ai.is_conversing is True
    ai.interrupt_for_urgent_cue()
    assert len(ai._out_buf) == 0 and ai._drop_current_model_turn is True and ai._driver_question_until_ts == 0.0
    # Even after duck window expires, remaining chunks from THAT interrupted turn are dropped
    ai._ducked_until_ts = 0.0
    ai._push_output_pcm(b'\x10\x00' * 120)
    assert len(ai._out_buf) == 0
    # Once turn resets for the next conversation turn, output flows cleanly
    ai._model_turn_active = False
    ai._drop_current_model_turn = False
    assert ai.is_conversing is False
    ai._push_output_pcm(b'\x10\x00' * 120)
    assert len(ai._out_buf) == 240

    # 2. Voice.say yields normal automatic cues (priority <= 2) while AI Coach is conversing/answering,
    #    while critical OVERSPEED/SAFETY cues (priority >= 3) and manual UI actions (cue=None, priority=True) break through
    v = Voice.__new__(Voice)
    v.q = queue.Queue(maxsize=1)
    v.lock = threading.Lock()
    v._wave_lock = threading.Lock()
    v.generation_id = 0
    v.is_playing = False
    v._busy_until_ts = 0.0
    v.last_brake_time = 0.0
    v.last_speech_level = 0
    v.proc = None
    v.mci = None
    v.status = lambda *a, **k: None
    will_calls = []
    v.on_will_speak = lambda lvl: will_calls.append(lvl)
    v.ai_is_speaking_fn = lambda: True

    v.say('Exit clear, good pickup.', priority=False, level=0)
    assert v.q.empty() and not will_calls and not v.is_busy, 'Low-priority cue talked over active AI!'

    auto_brake = StructuredCue(text='Brake', priority=2, ttl_ms=1600.0, created_at=_t.time())
    auto_turnin = StructuredCue(text='Turn in.', priority=1, ttl_ms=1200.0, created_at=_t.time())
    v.say(auto_brake, priority=True, level=2)
    v.say(auto_turnin, priority=True, level=1)
    assert v.q.empty() and not will_calls and not v.is_busy, 'Automatic Neural cue interrupted AI Coach answer!'

    crit_overspeed = StructuredCue(text='Approaching Turn 1 too fast! Brake early!', priority=3, ttl_ms=2200.0, created_at=_t.time())
    v.say(crit_overspeed, priority=True, level=2)
    assert will_calls == [2] and v.is_busy is True and not v.q.empty(), 'Critical OVERSPEED cue must break through!'

    v.clear()
    will_calls.clear()
    v.say('Manual lap review playback.', priority=True, level=2)
    assert will_calls == [2] and v.is_busy is True and not v.q.empty(), 'Manual UI speech must still preempt'

    # 3. trigger_proactive_checkin refuses to fire while local Voice.is_busy is True
    enq = []
    ai._connected = True
    ai._mic_enabled = True
    ai._ducked_until_ts = 0.0
    ai._out_buf.clear()
    ai._ai_drain_until_ts = 0.0
    ai._enqueue = lambda kind, payload: enq.append((kind, payload))
    stub_app.voice = v
    ai.trigger_proactive_checkin('Good lap so far!')
    assert enq == [], f'Proactive check-in fired over busy local Voice: {enq}'


def test_overspeed_and_ideal_apex_review():
    from app import App, T
    from coach_engine import Corner, Instructor, TrackModel
    from review_engine import analyze_with_unit, generate_pit_debrief

    # 1. Build a spline track with an EXIT_PRIORITY (LATE APEX) corner and test ideal apex geometry + review payload
    n_pts = 180
    pts = [(260.0 * math.cos(2.0 * math.pi * i / n_pts), 0.0, -260.0 * math.sin(2.0 * math.pi * i / n_pts)) for i in range(n_pts)]
    tm = TrackModel('ideal_apex_test')
    tm.build_from_spline(pts, is_closed=True, track='ideal_apex_test')
    tm.sides = [(6.5, 6.5) for _ in range(len(tm.points))]
    c1 = Corner(
        number=1, progress=0.50, direction='left', severity='hard', peak_deg=75.0,
        approach=0.35, position=0.43, brake=0.45, turn_in=0.485, apex=0.50, exit=0.56,
        min_radius_m=42.0, solver_speed_kmh=82.0, solver_brake_dist_m=105.0, strategy='EXIT_PRIORITY',
    )
    tm.corners = [c1]

    # Build a driver lap that washes ~3.5m wide of the inside left curb and apexes early
    stu_rows = []
    L = tm.length
    for k in range(180):
        p = (0.30 + k * 0.0022) % 1.0
        idx = int(round(p * (len(tm.points) - 1))) % len(tm.points)
        px, py, pz = tm.points[idx][0], tm.points[idx][1], tm.points[idx][2]
        # Shift 3.0m outward (opposite left curb) near apex
        spd = 165.0 if p < 0.45 else (88.0 if p < 0.52 else 115.0)
        brk = 0.7 if 0.45 <= p < 0.49 else 0.0
        thr = 0.9 if p >= 0.52 or p < 0.44 else 0.0
        stu_rows.append(T(
            ts=k * 0.05, speed=spd, throttle=thr, brake=brk, steer=0.25 if 0.47 <= p <= 0.53 else 0.0,
            gear=3, rpm=6200, latg=1.1 if 0.47 <= p <= 0.53 else 0.1, longg=-0.8 if brk else 0.3,
            slip=0.2, tyres=0, progress=p, lap=1, lap_ms=k * 50, last_ms=0, best_ms=0,
            x=px, y=py, z=pz, track='ideal_apex_test', car='test_gt3',
        ))

    revs = analyze_with_unit(stu_rows, tm, reference=None, speed_unit='mph')
    assert len(revs) == 1
    r1 = revs[0]
    assert r1.ideal_apex_type == 'LATE APEX', f'Expected LATE APEX for EXIT_PRIORITY, got {r1.ideal_apex_type}'
    assert r1.ideal_apex_side == 'inside left curb'
    assert r1.ideal_apex_offset_m > 0.0
    assert r1.apex_miss_m >= 3.0, f'Centerline driver should be ~5m away from inside curb, got {r1.apex_miss_m}'
    assert 'late apex' in r1.ideal_apex_note.lower() and 'inside left curb' in r1.ideal_apex_note.lower()

    # 2. App.get_cockpit_review_payload & spoken review include ideal apex 3D/2D coords & discussion
    stub = App.__new__(App)
    stub.model = tm
    stub.coach = Instructor(verbosity='detailed', speed_unit='mph')
    stub.coach.set_car('test_gt3')
    stub.review = (tm, stu_rows, [], revs, 'test.csv')
    stub.active_track = 'ideal_apex_test'
    stub._stint_cache = None
    stub._speed_scale = lambda: 0.621371
    stub._speed_label = lambda: 'MPH'
    stub._speed_unit = lambda: 'mph'
    spoken_log = []
    stub.voice = type('V', (), {'say': lambda self, txt, **kw: spoken_log.append(txt)})()
    stub.live_ai = None
    stub.log = lambda *a, **k: None

    payload = stub.get_cockpit_review_payload()
    assert payload['ready'] is True and len(payload['corners']) == 1
    c_pay = payload['corners'][0]
    assert c_pay['ideal_apex_type'] == 'LATE APEX'
    assert isinstance(c_pay['ideal_apex_3d'], list) and len(c_pay['ideal_apex_3d']) == 3
    assert isinstance(c_pay['ideal_apex_2d'], list) and len(c_pay['ideal_apex_2d']) == 2
    assert isinstance(c_pay['driver_apex_3d'], list) and len(c_pay['driver_apex_3d']) == 3
    assert 'late apex' in c_pay['ideal_apex_note'].lower()

    spoken_corner = stub.speak_cockpit_review_corner(1)
    assert 'late apex' in spoken_corner.lower() and 'inside left curb' in spoken_corner.lower()
    spoken_lap = stub.speak_cockpit_review_lap()
    assert 'late apex' in spoken_lap.lower()

    # 3. Live approaching-too-fast warning fires early when closing hot with no brake
    inst = Instructor(verbosity='detailed', speed_unit='mph', announce_corner_speed=True)
    inst.set_car('test_gt3')
    t_hot_probe = T(ts=5.0, speed=195.0, throttle=1.0, brake=0.0, steer=0.0, gear=5, rpm=7400, latg=0.0, longg=0.2, slip=0.1, tyres=0, progress=0.40, lap=1, lap_ms=5000, last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0, track='ideal_apex_test', car='test_gt3')
    trig = inst._triggers(c1, t_hot_probe, tm, None)
    d_approach = trig['brake_point'] + 18.0
    p_approach = (c1.apex - d_approach / L) % 1.0
    t_approach = T(ts=6.0, speed=195.0, throttle=1.0, brake=0.0, steer=0.0, gear=5, rpm=7400, latg=0.0, longg=0.2, slip=0.1, tyres=0, progress=p_approach, lap=1, lap_ms=6000, last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0, track='ideal_apex_test', car='test_gt3')
    msgs = inst.update(t_approach, tm, None, now=6.0)
    assert any('too fast' in m.lower() for m in msgs), f'Expected approaching-too-fast warning, got {msgs}'

    # 4. UI / 3D replay assets contain Ideal Apex visual markers
    html = open(os.path.join(ROOT, 'cockpit_ui', 'index.html'), encoding='utf-8').read()
    r3d = open(os.path.join(ROOT, 'cockpit_ui', 'replay3d.js'), encoding='utf-8').read()
    assert 'id="rev-apex-card"' in html and '★ IDEAL APEX' in html
    assert '_buildIdealApexBeacon' in r3d and '★ IDEAL ' in r3d


def test_zero_latency_tts_and_coach_mode_execution():
    import numpy as np
    import gemini_live_coach as glc
    from app import Voice
    from interactive_coach import InteractiveCoachAgent

    # 1. Humanized duration estimate accounts for 'MPH' -> 'miles an hour' expansion
    dur_mph = Voice._estimate_text_duration_s('Brake to 85 MPH')
    assert dur_mph >= 1.55, f'Expected humanized MPH duration >= 1.55s, got {dur_mph:.2f}s'

    # Voice.is_cached checks in-memory PCM cache cleanly
    v = Voice.__new__(Voice)
    v.edge_voice = 'en-US-JennyNeural'
    v.cache_dir = tempfile.mkdtemp()
    v._pcm_cache = {}
    assert v.is_cached('Brake now!') is False
    ck = v._cue_cache_key('en-US-JennyNeural', v._cue_rate('Brake now!'), 'Brake now!')
    v._pcm_cache[ck] = (b'\x00' * 9600, 24000, 1)
    assert v.is_cached('Brake now!') is True

    # 2. quiet_non_focus with focus_goal='apex_line' must NEVER silence BRAKE cues
    inst_q = Instructor(verbosity='detailed', speed_unit='mph')
    inst_q.quiet_non_focus = True
    inst_q.focus_goal = 'apex_line'
    inst_q.watch_corners = {10: {'extra_brake_lead_m': 16.0, 'overspeed_alert': True}}
    assert inst_q._should_speak_for_focus('BRAKE', 12) is True, 'BRAKE must bypass quiet_non_focus'
    assert inst_q._should_speak_for_focus('OVERSPEED', 12) is True

    # 3. Road Atlanta-like Turn 12 (rad=139.5m, bd_sol=21.0m) must NOT be silenced by banked_accel_sweeper
    tm = TrackModel('jr_road_atlanta_2022', 'full')
    pts = [
        (math.cos(2 * math.pi * i / 120) * 480.0, 0.0, math.sin(2 * math.pi * i / 120) * 480.0)
        for i in range(120)
    ]
    assert tm.build_from_spline(pts, is_closed=True, track='jr_road_atlanta_2022')
    c12 = Corner(
        number=12, progress=0.88, direction='right', severity='medium', peak_deg=48.0,
        approach=0.80, position=0.84, brake=0.86, turn_in=0.872, apex=0.88, exit=0.92,
        min_radius_m=139.5, solver_speed_kmh=158.0, solver_brake_dist_m=21.0,
    )
    tm.corners = [c12]
    inst_ra = Instructor(verbosity='detailed', speed_unit='mph', announce_corner_speed=True)
    inst_ra.set_car('mpg_corvette_c8_zr1')
    t_probe = T(
        ts=10.0, speed=210.0, throttle=1.0, brake=0.0, steer=0.0, gear=5, rpm=6500,
        latg=0.2, longg=0.1, slip=0.1, tyres=0, progress=0.84,
        lap=1, lap_ms=10000, last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0,
        track='jr_road_atlanta_2022', car='mpg_corvette_c8_zr1',
    )
    trig = inst_ra._triggers(c12, t_probe, tm, None)
    d_brk = trig['brake_point'] + 5.0
    p_brk = (c12.apex - d_brk / tm.length) % 1.0
    t_brk = T(
        ts=11.0, speed=210.0, throttle=1.0, brake=0.0, steer=0.0, gear=5, rpm=6500,
        latg=0.2, longg=0.1, slip=0.1, tyres=0, progress=p_brk,
        lap=1, lap_ms=11000, last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0,
        track='jr_road_atlanta_2022', car='mpg_corvette_c8_zr1',
    )
    msgs_ra = inst_ra.update(t_brk, tm, None, now=11.0)
    assert any(('brake' in m.lower() or 'too fast' in m.lower()) for m in msgs_ra), (
        f'Road Atlanta Turn 12 braking cue was wrongly silenced: {msgs_ra}'
    )

    # 4. GeminiLiveCoach configure_coaching_mode tool declaration, prompt honesty rule, and execution
    decls = {d.name: d for d in glc.build_live_tool_declarations()}
    assert 'configure_coaching_mode' in decls
    assert 'NON_BLOCKING' in str(decls['configure_coaching_mode'].behavior)
    prompt = glc.build_instructor_system_prompt()
    assert 'STRICT HONESTY & EXECUTION RULE' in prompt

    with tempfile.TemporaryDirectory() as td:
        stub = App.__new__(App)
        stub.coach = Instructor(verbosity='adaptive', speed_unit='mph')
        stub.interactive_coach = InteractiveCoachAgent(logs_dir=td)
        stub.active_track_key = 'jr_road_atlanta_2022__full'
        stub.active_car = 'mpg_corvette_c8_zr1'
        stub.announce_corner_speed = True
        stub.log = lambda *a, **k: None
        live = glc.GeminiLiveCoach(app_ref=stub, base_dir=ROOT)
        res = live._execute_tool_call('configure_coaching_mode', {
            'early_overspeed_alert': True,
            'quiet_other_corners': False,
            'verbosity': 'detailed',
            'call_corner_speed': True,
        })
        assert res.get('ok') is True, f'configure_coaching_mode failed: {res}'
        assert res.get('early_overspeed_alert') is True
        assert res.get('quiet_other_corners') is False
        assert res.get('verbosity') == 'detailed'
        assert stub.coach.early_overspeed_alert is True
        assert stub.coach.quiet_non_focus is False
        assert stub.coach.verbosity == 'detailed'


def test_open_wheeler_calibration_sweeper_braking_and_midcorner_gates():
    from coach_engine import CarProfile, solve_lap_profile

    # 1. Open-wheeler CarProfile must NOT collapse lat_g_bins under wheelspin or flip has_abs when abs_modes=0
    cp = CarProfile('ks_ferrari_sf15t')
    cp.update_from_car_spec({
        'car_id': 'ks_ferrari_sf15t',
        'is_open_wheeler': True,
        'is_racing_car': True,
        'abs_modes': 0,
        'tc_modes': 0,
        'mass_kg': 702,
        'gear_count': 8,
        'steer_lock_deg': 180,
    })
    assert cp.has_abs is False
    for k in range(80):
        # Power-on wheelspin + stray abs_act=0.10 must NOT collapse grip or enable ABS
        t_spin = T(
            ts=float(k) * 0.05, speed=260.0, throttle=0.95, brake=0.0, steer=0.10,
            gear=6, rpm=12000, latg=1.1, longg=0.4, slip=0.85, tyres=0, progress=0.2,
            lap=1, lap_ms=1000, last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0,
            track='monza', car='ks_ferrari_sf15t',
        )
        t_spin.abs = 0.10
        cp.update_from_telemetry(t_spin)
    assert cp.has_abs is False, 'abs_modes=0 F1 car wrongly flipped has_abs=True'
    assert cp.lat_g_bins[3] >= 3.35 and cp.lat_g_bins[3] >= cp.lat_g_bins[2] >= cp.lat_g_bins[1] >= cp.lat_g_bins[0], (
        f'Open-wheeler aero grip collapsed or inverted: {cp.lat_g_bins}'
    )

    # Peak braking decel (4.1G) must pull brake_decel_bins[3] up without mild ramp frames collapsing it
    for k in range(25):
        t_brk = T(
            ts=10.0 + k * 0.02, speed=285.0, throttle=0.0, brake=0.98, steer=0.0,
            gear=6, rpm=11000, latg=0.0, longg=-4.10, slip=0.35, tyres=0, progress=0.12,
            lap=1, lap_ms=5000, last_ms=0, best_ms=0, x=0.0, y=0.0, z=0.0,
            track='monza', car='ks_ferrari_sf15t',
        )
        cp.update_from_telemetry(t_brk)
    assert cp.brake_decel_bins[3] >= 38.0, f'Expected F1 high-speed decel >= 38 m/s^2, got {cp.brake_decel_bins}'

    # 2. Monza Parabolica (T12) sweeping-corner solver walk must measure full entry braking ramp (> 60m), not 9m
    monza_json = os.path.join(ROOT, 'logs', 'track_models', 'monza.json')
    if os.path.isfile(monza_json):
        tm_m = TrackModel('monza', '')
        assert tm_m.load_cache(monza_json)
        solve_lap_profile(tm_m, cp)
        c12 = next((c for c in tm_m.corners if c.number == 12), None)
        c3 = next((c for c in tm_m.corners if c.number == 3), None)
        assert c12 is not None and c12.solver_brake_dist_m >= 60.0, (
            f'Parabolica solver_brake_dist_m broke on mid-corner plateau: {getattr(c12, "solver_brake_dist_m", None)}'
        )
        assert c3 is not None and c3.solver_brake_dist_m <= 5.0 and c3.solver_speed_kmh >= 250.0, (
            f'Curva Grande should be flat-out in F1: v={getattr(c3, "solver_speed_kmh", None)} bd={getattr(c3, "solver_brake_dist_m", None)}'
        )









