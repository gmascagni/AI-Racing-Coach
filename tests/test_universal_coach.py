"""Comprehensive Phase 3 verification suite for universal any-track, any-car,
Speak-Complete-Before-Action audio timing, and CSP 3D racing-line reliability.
"""

import json
import math
import os
import queue
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_mod
from app import App, Session, StructuredCue, T, Voice, is_valid_lap, load_csv
from coach_engine import CarProfile, Instructor, TrackModel, solve_lap_profile
from enhanced_coaching_engine import LoadCellTelemetryFrame, ProactiveTelemetryCoach
import review_engine as re_eng

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _make_serpentine_points(length_m: float, n: int, turns: int = 8, amplitude: float = 0.018, is_closed: bool = True, sides=None):
    """Build smooth synthetic track centerlines with configurable scale and corner count."""
    pts = []
    if is_closed:
        # Modulate radius around a closed loop to guarantee exact closure and distinct corners.
        # Compute arc lengths first so length matches length_m after uniform scaling.
        raw = []
        base_r = length_m / (2.0 * math.pi)
        lobe = min(0.28, max(0.08, amplitude * base_r * 0.12))
        for i in range(n):
            th = (2.0 * math.pi * i) / n
            r = base_r * (1.0 + lobe * math.sin(turns * th) + 0.06 * math.cos(2 * th))
            y = 12.0 * math.sin(3.0 * th)
            raw.append((r * math.cos(th), y, r * math.sin(th)))
        arc = 0.0
        for i in range(1, n):
            dx = raw[i][0] - raw[i - 1][0]
            dy = raw[i][1] - raw[i - 1][1]
            dz = raw[i][2] - raw[i - 1][2]
            arc += math.sqrt(dx * dx + dy * dy + dz * dz)
        dx0 = raw[0][0] - raw[-1][0]
        dy0 = raw[0][1] - raw[-1][1]
        dz0 = raw[0][2] - raw[-1][2]
        arc += math.sqrt(dx0 * dx0 + dy0 * dy0 + dz0 * dz0)
        scale = length_m / max(arc, 1.0)
        for i, (x, y, z) in enumerate(raw):
            if sides:
                pts.append([round(x * scale, 3), round(y * scale, 3), round(z * scale, 3), sides[0], sides[1]])
            else:
                pts.append((x * scale, y * scale, z * scale))
    else:
        seg = length_m / max(1, n - 1)
        x = z = th = 0.0
        for i in range(n):
            p = i / max(1, n - 1)
            curv = amplitude * math.sin(p * math.pi * turns)
            th += curv * seg
            x += math.cos(th) * seg
            z += math.sin(th) * seg
            y = 18.0 * math.sin(p * math.pi * 2.0)
            if sides:
                pts.append([round(x, 3), round(y, 3), round(z, 3), sides[0], sides[1]])
            else:
                pts.append((x, y, z))
    return pts


def _make_oval_points(straight_m: float = 600.0, radius_m: float = 180.0, n: int = 400):
    perim = 2.0 * straight_m + 2.0 * math.pi * radius_m
    pts = []
    for i in range(n):
        s = (i / n) * perim
        if s < straight_m:
            x, z = s, -radius_m
        elif s < straight_m + math.pi * radius_m:
            a = -math.pi / 2.0 + (s - straight_m) / radius_m
            x, z = straight_m + radius_m * math.cos(a), radius_m * math.sin(a)
        elif s < 2.0 * straight_m + math.pi * radius_m:
            x, z = straight_m - (s - straight_m - math.pi * radius_m), radius_m
        else:
            a = math.pi / 2.0 + (s - 2.0 * straight_m - math.pi * radius_m) / radius_m
            x, z = radius_m * math.cos(a), radius_m * math.sin(a)
        pts.append((x, 0.0, z))
    return pts, perim


def _make_headless_app(tmpdir: str) -> App:
    a = App.__new__(App)
    a.running = True
    a.cache_dir = os.path.join(tmpdir, 'track_models')
    os.makedirs(a.cache_dir, exist_ok=True)
    a.diag = []
    a._diag_lock = threading.Lock()
    a._diag_q = queue.Queue(maxsize=256)
    a.session = Session(writer=None)
    a.session.rows = []
    a.session.current = []
    a.session.completed = []
    a.session.path = None
    a.model = TrackModel()
    a.coach = Instructor(verbosity='adaptive')
    a.voice = Voice.__new__(Voice)
    a.voice.running = True
    a.voice.mode = 'Windows voice'
    a.voice.edge_voice = 'en-US-AriaNeural'
    a.voice.edge_available = lambda: False
    a.voice.reset_prewarm = lambda: 1
    a.voice.prepare_for_voice = lambda *args, **kwargs: None
    a.voice.clear = lambda: None
    a.voice.say = lambda *args, **kwargs: None
    a.reference = []
    a.fastest_lap_ms = None
    a.fastest_lap_time_str = '--:--.---'
    a.fastest_lap_rows = []
    a.active_track = ''
    a.active_layout = ''
    a.active_track_key = ''
    a.active_car = ''
    a.active_session_pair = None
    a.track_init_done = False
    a.track_init_attempts = 0
    a._track_init_seq = 0
    a._spline_track_key = ''
    a._spline_upgrade_inflight = ''
    a._track_lap_splits = []
    a.session_uid = 'test-uid'
    a._state_seq = 0
    a._csp_status = {}
    a._csp_last_seen_ts = 0.0
    a._last_csp_poll = 0.0
    a._active_state_dir = tmpdir
    a._state_search_dirs = lambda: [tmpdir]
    a._find_candidate_lap_files = lambda *args, **kwargs: []
    a.coach_online_announced = False
    a.show_racing_line = True
    a.last_cmd_id = ''
    a._last_cue_anchor_progress = 0.0
    a._last_car_spec_sig = None
    a.latest_telemetry = None
    return a


def test_universal_tracks_all_scales():
    with tempfile.TemporaryDirectory() as td:
        # 1. Kart circuit (~900m)
        kart_pts = _make_serpentine_points(900.0, 300, turns=6, amplitude=0.05, is_closed=True)
        m_kart = TrackModel('kart_short')
        assert m_kart.build_from_spline(kart_pts, length_m=900.0, track='kart_short', is_closed=True)
        assert m_kart.ready and m_kart.is_closed is True
        assert 4 <= len(m_kart.corners) <= 14, f'Unexpected kart corner count: {len(m_kart.corners)}'

        # 2. Stadium oval (~2330m)
        oval_pts, oval_len = _make_oval_points()
        m_oval = TrackModel('test_oval')
        assert m_oval.build_from_spline(oval_pts, length_m=oval_len, track='test_oval', is_closed=True)
        assert m_oval.ready and m_oval.is_closed is True
        assert 2 <= len(m_oval.corners) <= 4, f'Oval plateau over-split: {len(m_oval.corners)}'

        # 3. Open-ended point-to-point stage (5000m) with 5-tuple sides + cache persistence
        open_pts = _make_serpentine_points(5000.0, 600, turns=8, amplitude=0.015, is_closed=False, sides=(4.5, 6.2))
        m_open = TrackModel('pikes_stage', 'uphill')
        assert m_open.build_from_spline(open_pts, length_m=5000.0, track='pikes_stage', layout='uphill')
        assert m_open.ready and m_open.is_closed is False
        assert len(m_open.corners) >= 5
        assert m_open.sides and len(m_open.sides) == len(m_open.points)
        c_end, d_end = m_open.next_corner(0.995)
        assert c_end is None and d_end == 0.0, f'Open stage wrapped to start corner: {c_end}'
        assert m_open.dist_between(0.90, 0.10) > 10000.0 or m_open.dist_between(0.10, 0.20) == 500.0
        assert abs(m_open.dist_between(0.10, 0.20) - 500.0) < 1e-3

        cache_path = os.path.join(td, 'pikes_stage__uphill.json')
        m_open.save(cache_path)
        m_open_reloaded = TrackModel()
        assert m_open_reloaded.load_cache(cache_path)
        assert m_open_reloaded.is_closed is False
        assert m_open_reloaded.track_key == 'pikes_stage__uphill'
        assert len(m_open_reloaded.sides) == len(m_open_reloaded.points)

        # 4. 20.8km Nordschleife-scale long track performance & correctness
        nords_pts = _make_serpentine_points(20800.0, 5200, turns=28, amplitude=0.004, is_closed=True)
        t0 = time.perf_counter()
        m_nords = TrackModel('nordschleife_sim')
        ok = m_nords.build_from_spline(nords_pts, length_m=20800.0, track='nordschleife_sim', is_closed=True)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert ok and m_nords.ready
        assert len(m_nords.corners) >= 24, f'Expected >=24 corners on 20.8km track, got {len(m_nords.corners)}'
        assert elapsed_ms < 1500.0, f'20.8km spline build too slow: {elapsed_ms:.1f}ms'
        t_q0 = time.perf_counter()
        for k in range(200):
            p = k / 200.0
            px, _, pz = m_nords.target_at(p)
            m_nords.project(px, pz, fallback=p)
            m_nords.next_corner(p)
            m_nords.signed_line_error(px + 1.0, pz, p)
        q_ms = (time.perf_counter() - t_q0) * 1000.0
        assert q_ms < 250.0, f'200 long-track queries too slow: {q_ms:.1f}ms'


def test_real_csv_track_models_and_reviews():
    datasets = [
        ('logs/ks_laguna_seca_lap2_20261111_205546.csv', 'ks_laguna_seca', 20),
        ('logs/atlanta_motorsports_park_lap3_20261005_202350.csv', 'atlanta_motorsports_park', 15),
    ]
    for rel, trk, exp_corners in datasets:
        path = os.path.join(ROOT, rel)
        if not os.path.isfile(path):
            continue
        rows = load_csv(path)
        m = TrackModel(trk)
        assert m.build_from_rows(rows, trk) and m.ready
        assert len(m.corners) == exp_corners, f'{trk}: expected {exp_corners} corners, got {len(m.corners)}'
        # Verify monotonic corner milestone ordering & valid split-compound radii
        for idx, c in enumerate(m.corners):
            d_br = m.dist_between(c.brake, c.apex)
            d_ti = m.dist_between(c.turn_in, c.apex)
            assert d_br > d_ti > 0.0, f'{trk} T{c.number}: non-monotonic brake={d_br:.1f}m <= turn_in={d_ti:.1f}m'
            assert c.min_radius_m < 1900.0, f'{trk} T{c.number}: suspicious radius {c.min_radius_m}'
            if idx > 0:
                prev = m.corners[idx - 1]
                assert m.dist_between(prev.apex, c.brake) < m.length * 0.9, f'{trk} T{c.number} brake wrapped behind T{prev.number}'

        t0 = time.perf_counter()
        rev = re_eng.analyze(rows, m, rows)
        wt = re_eng.get_track_walkthrough_data(m)
        brief = re_eng.generate_track_briefing(m)
        debrief = re_eng.generate_pit_debrief(rev, model=m, reference=rows)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        assert len(rev) == len(m.corners) and len(wt) == len(m.corners)
        assert trk.split('_')[0] in brief.lower() or 'circuit' in brief.lower()
        assert debrief['opportunities'] and debrief['positives']
        assert dt_ms < 500.0, f'Review benchmark exceeded 500ms on {trk}: {dt_ms:.1f}ms'


def test_car_profile_lua_spec_calibration_and_solver():
    with tempfile.TemporaryDirectory() as td:
        # Verify Fix #6: Lua car_spec keys produce expected class tiers & steering lock
        cp_kart = CarProfile('test_kart', profile_dir=td)
        cp_kart.update_from_car_spec({'car_id': 'test_kart', 'mass_kg': 165.0, 'gear_count': 1, 'steer_lock_deg': 180.0, 'is_racing_car': False})

        cp_street = CarProfile('test_street', profile_dir=td)
        cp_street.update_from_car_spec({'car_id': 'test_street', 'mass_kg': 1420.0, 'gear_count': 6, 'steer_lock_deg': 540.0, 'is_racing_car': False, 'abs_modes': 1, 'tyre_opt_temp': 75.0})

        cp_gt3 = CarProfile('test_gt3', profile_dir=td)
        cp_gt3.update_from_car_spec({'car_id': 'test_gt3', 'mass_kg': 1260.0, 'gear_count': 6, 'steer_lock_deg': 320.0, 'is_racing_car': True, 'abs_modes': 1, 'tc_modes': 1, 'tyre_opt_temp': 85.0})

        cp_f1 = CarProfile('test_f1', profile_dir=td)
        cp_f1.update_from_car_spec({'car_id': 'test_f1', 'mass_kg': 798.0, 'gear_count': 8, 'steer_lock_deg': 180.0, 'is_racing_car': True, 'is_open_wheeler': True, 'tyre_opt_temp': 100.0})

        assert cp_kart.steer_lock_deg == 180.0 and abs(cp_kart.max_g - 1.55) < 0.05
        assert cp_street.steer_lock_deg == 540.0 and cp_street.has_abs and cp_street.max_g < 1.15
        assert cp_gt3.steer_lock_deg == 320.0 and cp_gt3.has_abs and cp_gt3.has_tc and abs(cp_gt3.max_g - 1.95) < 0.05
        assert cp_gt3.tire_temp_range == [67.0, 77.0, 97.0, 107.0]
        assert cp_f1.max_g > cp_gt3.max_g > cp_kart.max_g > cp_street.max_g

        # Legacy keys compatibility check
        cp_legacy = CarProfile('test_legacy', profile_dir=td)
        cp_legacy.update_from_car_spec({'steer_lock': 450.0, 'is_racing': True, 'mass': 1100.0})
        assert cp_legacy.steer_lock_deg == 450.0 and cp_legacy.max_g >= 1.8

        # Telemetry self-calibration + off-track/pit/spike rejection
        before_bins = list(cp_gt3.lat_g_bins)
        assert cp_gt3.update_from_telemetry(T(1.0, 150.0, 0.5, 0.0, 0.2, 4, 6000, 2.2, 0.0, 0.2, 3, 0.1, 0, 0, 0, 0, 0, 0, 0, 't', 'test_gt3')) is False  # 3 wheels off
        assert cp_gt3.update_from_telemetry(T(2.0, 150.0, 0.5, 0.0, 0.2, 4, 6000, 2.2, 0.0, 0.2, 0, 0.1, 0, 0, 0, 0, 0, 0, 0, 't', 'test_gt3', is_in_pit=1)) is False
        assert cp_gt3.update_from_telemetry(T(3.0, 150.0, 0.5, 0.0, 0.2, 4, 6000, 9.5, 0.0, 0.2, 0, 0.1, 0, 0, 0, 0, 0, 0, 0, 't', 'test_gt3')) is False  # spike
        for k in range(15):
            assert cp_gt3.update_from_telemetry(T(10.0 + k * 0.05, 165.0, 0.5, 0.0, 0.2, 4, 6500, 2.25, 0.0, 0.25, 0, 0.2, 0, 0, 0, 0, 0, 0, 0, 't', 'test_gt3')) is True
        assert cp_gt3.lat_g_bins[2] > before_bins[2]
        assert cp_gt3.save()
        cp_reloaded = CarProfile('test_gt3', profile_dir=td)
        assert abs(cp_reloaded.lat_g_bins[2] - cp_gt3.lat_g_bins[2]) < 1e-3

        # Solver differentiates car classes on identical circuit
        pts = _make_serpentine_points(2800.0, 450, turns=6, amplitude=0.015, is_closed=True)
        m = TrackModel('solver_test')
        assert m.build_from_spline(pts, length_m=2800.0, is_closed=True)
        prof_f1 = solve_lap_profile(m, cp_f1)
        prof_gt3 = solve_lap_profile(m, cp_gt3)
        prof_street = solve_lap_profile(m, cp_street)
        assert max(prof_f1) > max(prof_gt3) > max(prof_street)
        assert min(prof_f1) > min(prof_gt3) > min(prof_street)


def test_demand_scaled_load_cell_and_open_stage_telemetry():
    # Light brush corner (<55% demand) must not shout "Hit harder."
    ptc_light = ProactiveTelemetryCoach()
    alert = None
    for i in range(12):
        f = LoadCellTelemetryFrame(
            timestamp=10.0 + i * 0.016,
            speed_kmh=130.0,
            brake_pressure=min(0.45, 0.045 * i),
            throttle=0.0,
            steer_angle_deg=2.0,
            gear=4,
            latg=0.2,
            longg=-0.4,
            slip_f=0.2,
            slip_r=0.2,
            ffb_torque_nm=2.0,
            progress=0.40 + i * 0.0002,
            lap=0,
            expected_brake_demand=0.25,
        )
        res = ptc_light.evaluate_telemetry(f, {'number': 1, 'apex_progress': 0.45, 'track_length_m': 3000.0, 'is_closed': True})
        if res:
            alert = res
    assert alert is None, f'Unexpected light-brush alert: {alert}'

    # Heavy demand with hesitant application MUST fire LOAD_CELL_HESITATION
    ptc_heavy = ProactiveTelemetryCoach()
    got_hes = None
    for i in range(15):
        f = LoadCellTelemetryFrame(
            timestamp=20.0 + i * 0.016,
            speed_kmh=210.0,
            brake_pressure=min(0.60, 0.025 * i),  # ~1.56/s hesitant rise
            throttle=0.0,
            steer_angle_deg=1.0,
            gear=5,
            latg=0.1,
            longg=-0.6,
            slip_f=0.15,
            slip_r=0.15,
            ffb_torque_nm=1.5,
            progress=0.40 + i * 0.0002,
            lap=0,
            expected_brake_demand=1.0,
        )
        res = ptc_heavy.evaluate_telemetry(f, {'number': 2, 'apex_progress': 0.45, 'track_length_m': 3000.0, 'is_closed': True})
        if res and res['type'] == 'LOAD_CELL_HESITATION':
            got_hes = res
    assert got_hes is not None and got_hes['cue'] == 'Hit harder.'

    # ABS suppression on front scrub
    ptc_abs = ProactiveTelemetryCoach()
    got_scrub = None
    for i in range(5):
        f = LoadCellTelemetryFrame(
            timestamp=30.0 + i * 0.016,
            speed_kmh=110.0,
            brake_pressure=0.8,
            throttle=0.0,
            steer_angle_deg=35.0,
            gear=3,
            latg=1.2,
            longg=-1.0,
            slip_f=2.0,
            slip_r=0.5,
            ffb_torque_nm=6.0,
            progress=0.42,
            lap=0,
            abs_active=1.0,
        )
        res = ptc_abs.evaluate_telemetry(f, {'number': 3, 'apex_progress': 0.45, 'track_length_m': 3000.0, 'is_closed': True})
        if res and res['type'] == 'DIRECT_DRIVE_SCRUB':
            got_scrub = res
    assert got_scrub is None

    # Open stage: dist_to_apex across finish->start boundary does NOT wrap to false apex proximity
    ptc_open = ProactiveTelemetryCoach()
    open_dump = None
    for i in range(6):
        f = LoadCellTelemetryFrame(
            timestamp=40.0 + i * 0.016,
            speed_kmh=120.0,
            brake_pressure=max(0.0, 0.8 - i * 0.25),
            throttle=0.0,
            steer_angle_deg=25.0,
            gear=3,
            latg=1.1,
            longg=-0.3,
            slip_f=0.4,
            slip_r=0.4,
            ffb_torque_nm=4.0,
            progress=0.992,
            lap=0,
        )
        res = ptc_open.evaluate_telemetry(f, {'number': 1, 'apex_progress': 0.005, 'track_length_m': 5000.0, 'is_closed': False})
        if res and res['type'] == 'LOAD_CELL_DUMP':
            open_dump = res
    assert open_dump is None, 'Open-stage telemetry should not wrap progress 0.992 -> corner apex 0.005!'


def test_voice_trim_duration_and_speak_complete_before_action():
    # 1. PCM trailing silence trim (Fix #5): 0.55s tone + 1.30s digital silence -> ~0.60s
    sr, ch = 24000, 1
    n_speech = int(sr * 0.55)
    n_sil = int(sr * 1.30)
    samples = [int(8000 * math.sin(2.0 * math.pi * 440.0 * i / sr)) for i in range(n_speech)] + [0] * n_sil
    raw_pcm = struct.pack(f'<{len(samples)}h', *samples)
    trimmed = Voice._trim_pcm_silence(raw_pcm, sr, ch)
    trimmed_s = len(trimmed) / (sr * ch * 2)
    assert 0.54 <= trimmed_s <= 0.70, f'Expected trimmed duration ~0.55-0.70s, got {trimmed_s:.3f}s'

    # 2. Voice uncached + real cached MP3 duration accuracy
    v = Voice(lambda t: None, lambda s: None)
    try:
        est_ti = v.get_duration_s('Turn in.')
        assert 0.35 <= est_ti <= 0.85, f'Expected calibrated Turn in estimate <=0.85s, got {est_ti:.3f}s'
        key = v._cue_cache_key(v.edge_voice, v._cue_rate('Turn in.'), 'Turn in.')
        mp3_path = os.path.join(v.cache_dir, key + '.mp3')
        if os.path.isfile(mp3_path):
            pcm, p_sr, p_ch = v._decode_mp3_pcm(mp3_path, cache_key=key)
            pcm_s = len(pcm) / max(1, p_sr * p_ch * 2)
            assert pcm_s <= 0.80, f'Trimmed real MP3 for "Turn in." should be <=0.80s, got {pcm_s:.3f}s'
            assert abs(v.get_duration_s('Turn in.') - pcm_s) < 0.01

        # 3. Speak-Complete-Before-Action timing at 240 km/h on long open stage
        pts = _make_serpentine_points(4000.0, 500, turns=4, amplitude=0.016, is_closed=False)
        m = TrackModel('timing_stage')
        assert m.build_from_spline(pts, length_m=4000.0, is_closed=False)
        with tempfile.TemporaryDirectory() as td:
            inst = Instructor(verbosity='adaptive', voice_duration_fn=v.get_duration_s)
            inst.car_profile = CarProfile('gt3_timing', profile_dir=td)
            inst.car_profile.update_from_car_spec({'steer_lock_deg': 320.0, 'is_racing_car': True, 'mass_kg': 1260.0})
            c1 = m.corners[0]
            brake_called = False
            turnin_called = False
            dt = 1.0 / 60.0
            spd_kmh = 220.0
            p = max(0.0, c1.approach - 0.12)
            t_sim = 100.0
            while p < c1.apex - 0.001:
                row_t = T(t_sim, spd_kmh, 1.0, 0.0, 0.0, 5, 6500, 0.0, 0.0, 0.1, 0, p, 0, 1000, 0, 0, 0, 0, 0, 'timing_stage', 'gt3_timing')
                msgs = inst.update(row_t, m, now=t_sim)
                metas = list(getattr(inst, 'last_cues_meta', []) or [])
                for msg, meta in zip(msgs, metas):
                    ap = meta.get('action_progress')
                    stage = meta.get('stage')
                    if ap is not None and stage in ('BRAKE', 'TURN_IN'):
                        dist_m = m.dist_between(p, ap)
                        dur_s = v.get_duration_s(msg)
                        margin_m = dist_m - dur_s * (spd_kmh / 3.6)
                        assert margin_m >= 0.0, f'{stage} ({msg!r}) finished {-margin_m:.1f}m late before action!'
                        if stage == 'BRAKE':
                            brake_called = True
                        if stage == 'TURN_IN':
                            turnin_called = True
                p += (spd_kmh / 3.6) * dt / m.length
                t_sim += dt
            assert brake_called and turnin_called, f'Missing cues in high-speed test: brake={brake_called} turnin={turnin_called}'

        # 4. Real CSV replays across 3 tracks in both adaptive and detailed modes have zero wrapped action_progress & zero late BRAKE/TURN_IN cues
        real_replays = [
            ('ks_laguna_seca', 'logs/ks_laguna_seca_lap2_20261111_205546.csv'),
            ('atlanta_motorsports_park', 'logs/atlanta_motorsports_park_lap3_20261005_202350.csv'),
            ('ks_nurburgring', 'logs/ks_nurburgring_lap4_20261113_185219.csv'),
        ]
        for track_id, rel_csv in real_replays:
            csv_path = os.path.join(ROOT, rel_csv)
            if not os.path.isfile(csv_path):
                continue
            rows = load_csv(csv_path)
            tm = TrackModel(track_id)
            assert tm.build_from_rows(rows, track_id)
            with tempfile.TemporaryDirectory() as cp_td:
                for verb in ('adaptive', 'detailed'):
                    cid = rows[0].car or 'gt3_test'
                    inst_l = Instructor(verbosity=verb, voice_duration_fn=v.get_duration_s)
                    inst_l.car_profile = CarProfile(cid, profile_dir=cp_td)
                    inst_l.set_car(cid, {'steer_lock_deg': 450.0, 'is_racing_car': True, 'mass_kg': 1250.0})
                    for r in rows:
                        msgs = inst_l.update(r, tm, reference=rows, now=r.ts)
                        metas = list(getattr(inst_l, 'last_cues_meta', []) or [])
                        for msg, meta in zip(msgs, metas):
                            ap = meta.get('action_progress')
                            if ap is not None:
                                d_act = tm.dist_between(r.progress, ap)
                                assert 0.0 < d_act < tm.length * 0.5, f'{track_id} ({verb}) wrapped action_progress on {msg!r}: {d_act:.1f}m'
                                if meta.get('stage') in ('BRAKE', 'TURN_IN'):
                                    needed = v.get_duration_s(msg) * (r.speed / 3.6)
                                    assert d_act >= needed - 0.05, (
                                        f'{track_id} ({verb}) late {meta.get("stage")} {msg!r}: d_act={d_act:.1f}m < needed={needed:.1f}m'
                                    )
    finally:
        v.stop()

    # 5. StructuredCue TTL & action-progress gate
    cue_ok = StructuredCue(text='Turn in.', ttl_ms=1500.0, created_at=10.0, action_progress=0.25, track_length_m=3000.0, is_closed=True)
    assert cue_ok.is_expired(current_time=10.4, current_progress=0.24) is False
    assert cue_ok.is_expired(current_time=12.0, current_progress=0.24) is True  # TTL expired
    assert cue_ok.is_expired(current_time=10.4, current_progress=0.35) is True  # passed action_progress by >105m
    cue_open = StructuredCue(text='Brake now.', ttl_ms=2000.0, created_at=10.0, action_progress=0.10, track_length_m=5000.0, is_closed=False)
    assert cue_open.is_expired(current_time=10.2, current_progress=0.09) is False
    assert cue_open.is_expired(current_time=10.2, current_progress=0.12) is True  # 100m past on open stage


def test_csp_bridge_schema_fixes_and_360m_open_line():
    with tempfile.TemporaryDirectory() as td:
        a = _make_headless_app(td)
        # Fix #2: anchor_progress always reflects live t.progress, track_length_m falls back to csp_status when model unready
        a.active_track = 'monza'
        a.active_track_key = 'monza'
        a.active_car = 'ks_ferrari_488_gt3'
        a._last_cue_anchor_progress = 0.87654
        a._csp_status = {'length_m': 5793.4}
        t_live = T(100.0, 250.0, 1.0, 0.0, 0.0, 5, 7200, 0.0, 0.0, 0.1, 0, 0.123456, 1, 20000, 0, 0, 0, 0, 0, 'monza', 'ks_ferrari_488_gt3')
        payload = a._build_state_payload(t_live)
        assert abs(payload['anchor_progress'] - 0.12346) < 1e-5
        assert abs(payload['track_length_m'] - 5793.4) < 0.2

        # Fix #3: track_spline.json with length_m + 5-tuples loads via both initialize_track_once & _poll_csp_bridge
        sp_pts = _make_serpentine_points(5793.0, 600, turns=8, amplitude=0.012, is_closed=True, sides=(5.0, 5.5))
        spline_file = os.path.join(td, 'track_spline.json')
        with open(spline_file, 'w', encoding='utf-8') as f:
            json.dump({
                'schema': 1,
                'track_id': 'monza',
                'layout_id': '',
                'track_key': 'monza',
                'length_m': 5793.0,
                'is_closed': True,
                'lap_splits': [0.33, 0.67],
                'points': sp_pts,
            }, f)

        a.track_init_done = False
        a.initialize_track_once('monza', car='ks_ferrari_488_gt3', async_load=False)
        assert a.model.ready and abs(a.model.length - 5793.0) < 1.0
        assert a.model.source == 'spline' and len(a._track_lap_splits) == 2

        # Also test _poll_csp_bridge upgrade & car_spec change detection (Fix #3 & #4)
        a2 = _make_headless_app(td)
        a2.active_track = 'monza'
        a2.active_track_key = 'monza'
        a2.active_car = 'ks_ferrari_488_gt3'
        a2.track_init_done = True
        a2.model = TrackModel('monza')
        calls = []
        orig_set_car = a2.coach.set_car
        a2.coach.set_car = lambda cid, spec=None: (calls.append((cid, dict(spec or {}))), orig_set_car(cid, spec))
        with open(os.path.join(td, 'csp_status.json'), 'w', encoding='utf-8') as f:
            json.dump({
                'timestamp': time.time(),
                'track_id': 'monza',
                'layout_id': '',
                'car_id': 'ks_ferrari_488_gt3',
                'has_spline': True,
                'car_spec': {'mass_kg': 1260.0, 'steer_lock_deg': 320.0, 'is_racing_car': True, 'tyre_opt_temp': 85.0},
            }, f)
        a2._poll_csp_bridge()
        assert len(calls) == 1
        # Same car_spec -> no duplicate set_car call
        a2._last_csp_poll = 0.0
        a2._poll_csp_bridge()
        assert len(calls) == 1
        # Changed Lua car_spec field (steer_lock_deg / tyre_opt_temp) -> triggers set_car
        with open(os.path.join(td, 'csp_status.json'), 'w', encoding='utf-8') as f:
            json.dump({
                'timestamp': time.time(),
                'track_id': 'monza',
                'layout_id': '',
                'car_id': 'ks_ferrari_488_gt3',
                'has_spline': True,
                'car_spec': {'mass_kg': 1260.0, 'steer_lock_deg': 400.0, 'is_racing_car': True, 'tyre_opt_temp': 92.0},
            }, f)
        a2._last_csp_poll = 0.0
        a2._poll_csp_bridge()
        assert len(calls) == 2

        # Stale named-layout spline must be rejected once csp_status confirms base layout (layout_id == '')
        with open(spline_file, 'w', encoding='utf-8') as f:
            json.dump({
                'schema': 1,
                'track_id': 'monza',
                'layout_id': 'layout_oval',
                'track_key': 'monza__layout_oval',
                'length_m': 2400.0,
                'is_closed': True,
                'points': sp_pts,
            }, f)
        a2._csp_status = {'track_id': 'monza', 'layout_id': ''}
        assert a2._load_spline_payload('monza', 'monza') == (None, '')
        a2._csp_status = {'track_id': 'monza', 'layout_id': 'layout_oval'}
        loaded_ov, _ = a2._load_spline_payload('monza', 'monza__layout_oval')
        assert loaded_ov is not None and loaded_ov.get('layout_id') == 'layout_oval'

        # Fix #4: 0..360m (91 segments) on closed tracks, clean termination before wrap on open stages
        segs_closed = a.overlay_segments(t_live)
        assert len(segs_closed) == 91 and segs_closed[0]['distance'] == 0 and segs_closed[-1]['distance'] == 360

        open_pts = _make_serpentine_points(5000.0, 500, turns=6, amplitude=0.015, is_closed=False)
        m_open = TrackModel('open_stage')
        assert m_open.build_from_spline(open_pts, length_m=5000.0, is_closed=False)
        a.model = m_open
        c_last = m_open.corners[-1]
        p_near_end = max(0.0, c_last.apex - 100.0 / 5000.0)
        t_end = T(100.0, 160.0, 1.0, 0.0, 0.0, 4, 6000, 0.0, 0.0, 0.1, 0, p_near_end, 0, 1000, 0, 0, 0, 0, 0, 'open_stage', 'gt3')
        segs_open = a.overlay_segments(t_end)
        assert segs_open and all(p_near_end + s['distance'] / 5000.0 <= 1.0001 for s in segs_open)

        # Sliding prewarm window on >22-corner tracks warms only initial window upfront
        warmed = []
        a.voice.mode = 'Natural Neural (Edge TTS)'
        a.voice.edge_available = lambda: True
        a.voice.prepare_for_voice = lambda text, voice=None, gen=None: warmed.append(text)
        nords_pts = _make_serpentine_points(20800.0, 4800, turns=26, amplitude=0.004, is_closed=True)
        m_big = TrackModel('nords_warm')
        assert m_big.build_from_spline(nords_pts, length_m=20800.0, is_closed=True)
        assert len(m_big.corners) > 22
        a.model = m_big
        a.prewarm_voice_for_model()
        assert len(getattr(a, '_prewarmed_corners', set())) == 14


def test_lua_ps1_and_version_parity():
    lua_path = os.path.join(ROOT, 'csp', 'AI_Race_Instructor', 'AI_Race_Instructor.lua')
    lua_src = open(lua_path, encoding='utf-8').read()
    # Fix #1: zero-is-truthy guard getEffectiveTrackLengthM
    assert 'local function getEffectiveTrackLengthM(sim)' in lua_src
    assert 'stLen > 10' in lua_src
    for fn_name in ('getAnchorDeltaM', 'drawThresholdBrakingGate', 'drawTurnInMarker', 'script.draw3D'):
        m = re.search(rf'{re.escape(fn_name)}\b.*?\nend\b', lua_src, re.S)
        assert m and 'getEffectiveTrackLengthM(sim)' in m.group(0), f'{fn_name} missing getEffectiveTrackLengthM(sim)'

    # CSP Lua SDK safety invariants
    assert 'SPLINE_SCHEMA_VERSION = 1' in lua_src
    assert 'render.DepthMode.ReadOnlyLessEqual' in lua_src
    assert 'ui.KeyIndex.L' in lua_src
    assert 'io.saveAsync' in lua_src
    for forbidden in ('os.rename', 'os.fileAttributes', 'ui.Key.L', 'render.DepthMode.Normal'):
        assert forbidden not in lua_src, f'Forbidden/broken Lua token found: {forbidden}'

    # PowerShell installer AST check & Copy-Item invariant
    ps1_path = os.path.join(ROOT, 'install_csp_overlay.ps1')
    ps1_src = open(ps1_path, encoding='utf-8').read()
    assert 'Copy-Item' in ps1_src and 'SymbolicLink' not in ps1_src
    proc = subprocess.run(
        [
            'powershell',
            '-NoProfile',
            '-Command',
            f"$e=$null; $t=$null; [void][System.Management.Automation.Language.Parser]::ParseFile('{ps1_path}', [ref]$t, [ref]$e); exit $e.Count",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode == 0, f'install_csp_overlay.ps1 AST errors: {proc.returncode} {proc.stderr}'

    # Version parity across all 5 files
    assert app_mod.VERSION == '5.9.0'
    assert "VERSION = 5.9.0" in open(os.path.join(ROOT, 'csp', 'AI_Race_Instructor', 'manifest.ini'), encoding='utf-8').read()
    assert "APP_VERSION = '5.9.0'" in lua_src
    assert '5.9.0' in ps1_src
    assert '5.9.0' in open(os.path.join(ROOT, 'run_ai_race_instructor.bat'), encoding='utf-8').read()


def test_session_lap_rollover_and_validity():
    with tempfile.TemporaryDirectory() as td:
        orig_logs = app_mod.LOGS
        app_mod.LOGS = td
        try:
            sess = Session(writer=None)
            t0 = 100.0
            # Simulate clean out-lap crossing S/F 0.985 -> 0.012 without double split
            for i in range(130):
                p = 0.05 + (i / 129.0) * 0.935
                sess.add(T(t0 + i * 0.05, 110.0, 0.8, 0.0, 0.0, 3, 5500, 0.2, 0.1, 0.1, 0, p, 0, i * 50, 0, 0, float(i), 0.0, 0.0, 'trk', 'car', status=2), is_closed=True)
            assert len(sess.completed) == 0
            # Wrap progress across S/F before AC increments completedLaps
            sess.add(T(t0 + 6.6, 120.0, 1.0, 0.0, 0.0, 4, 6000, 0.0, 0.2, 0.1, 0, 0.012, 0, 6600, 0, 0, 131.0, 0.0, 0.0, 'trk', 'car', status=2), is_closed=True)
            assert len(sess.completed) == 1
            # AC increments lap=1 shortly after wrap -> debounce prevents duplicate split
            for j in range(1, 5):
                sess.add(T(t0 + 6.6 + j * 0.05, 125.0, 1.0, 0.0, 0.0, 4, 6200, 0.0, 0.2, 0.1, 0, 0.012 + j * 0.005, 1, j * 50, 65000, 65000, 131.0 + j, 0.0, 0.0, 'trk', 'car', status=2), is_closed=True)
            assert len(sess.completed) == 1

            # Kart-speed clean lap vs cut lap validity
            kart_rows = [
                T(k * 0.1, 55.0, 0.8, 0.0, 0.0, 1, 8000, 0.8, 0.1, 0.1, 0, k / 200.0, 1, k * 100, 42000, 42000, float(k), 0.0, 0.0, 'kart_trk', 'kart')
                for k in range(200)
            ]
            assert is_valid_lap(kart_rows) is True
            cut_rows = list(kart_rows)
            for idx in range(50, 56):
                cut_rows[idx] = T(idx * 0.1, 55.0, 0.8, 0.0, 0.0, 1, 8000, 0.8, 0.1, 0.1, 4, idx / 200.0, 1, idx * 100, 42000, 42000, float(idx), 0.0, 0.0, 'kart_trk', 'kart')
            assert is_valid_lap(cut_rows) is False
        finally:
            app_mod.LOGS = orig_logs


def test_hud_mph_large_corner_numbers_and_hit_harder_lingo():
    lua_src = open(os.path.join(ROOT, 'csp', 'AI_Race_Instructor', 'AI_Race_Instructor.lua'), encoding='utf-8').read()
    assert 'KMH_TO_MPH = 0.621371' in lua_src
    assert 'TARGET %.0f MPH' in lua_src and 'CURRENT %.0f MPH' in lua_src
    assert 'Target: %.0f MPH' in lua_src
    assert 'km/h' not in lua_src
    assert 'drawScaledText' in lua_src and 'drawScaledText(turnLabel, 26' in lua_src

    app_src = open(os.path.join(ROOT, 'app.py'), encoding='utf-8').read()
    for required_term in ('Hit Harder', 'Bleed Slow', 'String Theory & Unwind', 'Threshold Braking', 'Traction / Friction Circle', 'MPH'):
        assert required_term in app_src, f'Missing Racing Lingo / HUD guide entry: {required_term}'

    with tempfile.TemporaryDirectory() as td:
        a = _make_headless_app(td)
        pts = _make_serpentine_points(3000.0, 480, turns=6, amplitude=0.016, is_closed=True)
        m = TrackModel('review_badges')
        assert m.build_from_spline(pts, length_m=3000.0, is_closed=True)
        assert len(m.corners) >= 4
        a.model = m
        a.review = None
        a.review_mode = 'review'
        a.ri = 0
        a.walkthrough_idx = 0
        a.review_zoom = 1.0
        a.review_pan_x = 0.0
        a.review_pan_y = 0.0

        drawn = {'ovals': [], 'texts': []}

        class _FakeCanvas:
            def delete(self, *_):
                drawn['ovals'].clear()
                drawn['texts'].clear()
            def winfo_width(self):
                return 960
            def winfo_height(self):
                return 640
            def create_line(self, *args, **kwargs):
                pass
            def create_oval(self, *args, **kwargs):
                drawn['ovals'].append((args, kwargs))
            def create_rectangle(self, *args, **kwargs):
                pass
            def create_text(self, *args, **kwargs):
                drawn['texts'].append((args, kwargs))

        a.canvas = _FakeCanvas()
        a.update_review_sidebar = lambda: None
        a.focus_corner = lambda idx, target_zoom=5.0: None
        a.draw_review()

        active_num = m.corners[0].number
        active_texts = [kw for _, kw in drawn['texts'] if kw.get('text') == str(active_num) and kw.get('font') == ('Segoe UI', 16, 'bold')]
        assert len(active_texts) == 1, f'Expected active 16pt bold badge for corner {active_num}'
        assert any(kw.get('text') == f'TURN {active_num} APEX' for _, kw in drawn['texts'])
        for c in m.corners[1:]:
            hits = [kw for _, kw in drawn['texts'] if kw.get('text') == str(c.number) and kw.get('font') == ('Segoe UI', 13, 'bold')]
            assert len(hits) == 1, f'Expected 13pt bold badge for corner {c.number}, got {hits}'

        # Clicking the badge coordinates of corner 2 switches a.ri to index 1
        c2_badge = [(sx, sy) for sx, sy, num, idx in a._corner_screen_points if idx == 1][-1]
        evt = type('Evt', (), {'x': c2_badge[0], 'y': c2_badge[1]})()
        a._on_canvas_press(evt)
        assert a.ri == 1


def test_mph_app_units_and_approach_speed_callouts():
    # 1. Coach emits target MPH approaching corners (and respects announce_corner_speed / speed_unit)
    lag_path = os.path.join(ROOT, 'logs', 'ks_laguna_seca_lap2_20261111_205546.csv')
    if os.path.isfile(lag_path):
        rows = load_csv(lag_path)
        tm = TrackModel('ks_laguna_seca')
        assert tm.build_from_rows(rows, 'ks_laguna_seca')
        cid = rows[0].car or 'gt3_test'
        spec = {'steer_lock_deg': 450.0, 'is_racing_car': True, 'mass_kg': 1250.0}
        with tempfile.TemporaryDirectory() as cp_td:
            inst_mph = Instructor(verbosity='adaptive', speed_unit='mph', announce_corner_speed=True)
            inst_mph.car_profile = CarProfile(cid, profile_dir=cp_td)
            inst_mph.set_car(cid, spec)
            spoken_mph = [c for r in rows for c in inst_mph.update(r, tm, reference=rows, now=r.ts)]
            assert any('MPH' in s and ('target' in s.lower() or 'brake to' in s.lower()) for s in spoken_mph), (
                f'Expected MPH corner speed callouts on approach, got {spoken_mph[:8]}'
            )

            inst_quiet = Instructor(verbosity='adaptive', speed_unit='mph', announce_corner_speed=False)
            inst_quiet.car_profile = CarProfile(cid, profile_dir=cp_td)
            inst_quiet.set_car(cid, spec)
            spoken_no_spd = [c for r in rows for c in inst_quiet.update(r, tm, reference=rows, now=r.ts)]
            assert not any('MPH' in s for s in spoken_no_spd)

            inst_kmh = Instructor(verbosity='adaptive', speed_unit='kmh', announce_corner_speed=True)
            inst_kmh.car_profile = CarProfile(cid, profile_dir=cp_td)
            inst_kmh.set_car(cid, spec)
            spoken_kmh = [c for r in rows for c in inst_kmh.update(r, tm, reference=rows, now=r.ts)]
            assert any('kilometers per hour' in s for s in spoken_kmh)

        # 2. Review & walkthrough default to MPH and support km/h
        rev_mph = re_eng.analyze(rows, tm, rows)
        wt_mph = re_eng.get_track_walkthrough_data(tm)
        deb_mph = re_eng.generate_pit_debrief(rev_mph, model=tm, reference=rows)
        assert any('MPH' in w['where_to_apex'] for w in wt_mph)
        assert any('MPH' in w['spoken'] for w in wt_mph)
        assert any('MPH' in r.lesson for r in rev_mph)
        assert any('MPH' in p['detail'] for p in deb_mph['positives'])

        wt_kmh = re_eng.get_track_walkthrough_data(tm, speed_unit='kmh')
        assert any('km/h' in w['where_to_apex'] for w in wt_kmh)

    # 3. Live Coach UI card, state payload, and voice prewarm default to MPH cleanly even on App.__new__
    with tempfile.TemporaryDirectory() as td:
        a = _make_headless_app(td)
        pts = _make_serpentine_points(2800.0, 420, turns=6, amplitude=0.015, is_closed=True)
        m = TrackModel('mph_ui_trk')
        assert m.build_from_spline(pts, length_m=2800.0, is_closed=True)
        a.model = m
        a.speed_unit = 'mph'

        class _Lbl:
            def __init__(self):
                self.kw = {}
            def config(self, **kw):
                self.kw.update(kw)

        keys = ['Speed', 'Brake', 'Throttle', 'Steering', 'Lap', 'Progress', 'Track',
                'Next Corner', 'Target Gear', 'Approach Speed', 'Line Error', 'Track Model', 'Fastest Lap', 'Lap Delta']
        a.vars = {k: _Lbl() for k in keys}
        a.msg = _Lbl()
        a.session_lbl = _Lbl()
        a.dstatus = _Lbl()
        a.session = type('Sess', (), {'path': 'sess.csv', 'rows': [], 'completed': [], 'current': [],
                                      'fsm': type('F', (), {'state': 'FLYING'})()})()
        a.telemetry_worker = type('TW', (), {'get_health': lambda self: {'sample_rate_hz': 60.0, 'p50_gap_ms': 16.6, 'p99_gap_ms': 16.6}})()
        a.session_active = True
        a.fastest_lap_time_str = '--:--.---'
        a.fastest_lap_ms = None
        a.reference = []

        t_sample = T(10.0, 160.0, 0.0, 1.0, 0.0, 4, 6500, 0.0, 0.0, 0.0, 0, m.corners[0].progress - 0.05, 1, 1000, 0, 0, 1.0, 0.0, 0.0, 'mph_ui_trk', 'gt3')
        a.update_ui(t_sample)
        assert a.vars['Speed'].kw.get('text') == '99 MPH', a.vars['Speed'].kw
        app_txt = a.vars['Approach Speed'].kw.get('text', '')
        assert 'MPH' in app_txt and 'km/h' not in app_txt, app_txt

        payload = a._build_state_payload(t_sample)
        assert payload.get('speed_unit') == 'mph'

        warm_texts = a._corner_warm_texts(m.corners[0], m.corners)
        assert any('MPH' in s and 'target' in s.lower() for s in warm_texts)

        # Switching to km/h updates UI labels consistently
        a.speed_unit = 'kmh'
        a.update_ui(t_sample)
        assert a.vars['Speed'].kw.get('text') == '160 km/h'


def test_telemetry_dispatch_speaks_string_priority_cues_and_amp_matching():
    from coach_engine import _is_amp_track
    assert _is_amp_track('atlanta_motorsports_park') is True
    assert _is_amp_track('amp') is True
    assert _is_amp_track('aa_atlanta_motor_speedway') is False
    assert _is_amp_track('aa_atlanta_motor_speedway__roval') is False

    # End-to-end App._on_telemetry_sample dispatch must speak HIGH / MED string-priority cues (no int('HIGH') crash!)
    with tempfile.TemporaryDirectory() as td:
        orig_logs = app_mod.LOGS
        app_mod.LOGS = td
        try:
            a = _make_headless_app(td)
            a.coach.car_profile = CarProfile('test_car', profile_dir=td)
            a.ac = type('MockAC', (), {'read_car_spec': lambda self: {}})()
            pts = _make_serpentine_points(4000.0, 500, turns=4, amplitude=0.032, is_closed=False)
            m = TrackModel('aa_atlanta_motor_speedway', 'roval')
            assert m.build_from_spline(pts, length_m=4000.0, track='aa_atlanta_motor_speedway', layout='roval', is_closed=False)
            a.model = m
            a.active_track = 'aa_atlanta_motor_speedway'
            a.active_layout = 'roval'
            a.active_track_key = 'aa_atlanta_motor_speedway__roval'
            a.active_car = 'gt3_test'
            a.active_session_pair = (a.active_track_key, a.active_car)
            a.track_init_done = True
            a.session_active = True
            a.coach_online_announced = True
            a._dispatch_state_write = lambda *_: None
            a._on_lap_saved_callback = lambda *_: None

            spoken = []
            a.voice.say = lambda cue, priority=False, level=0: spoken.append((cue, priority, level))

            # Drive approaching Turn 1 across APPROACH / BRAKE / TURN_IN windows
            c1 = m.corners[0]
            start_p = max(0.01, c1.apex - 420.0 / m.length)
            end_p = min(0.98, c1.apex - 6.0 / m.length)
            steps = 80
            for k in range(steps + 1):
                if k > 0:
                    a.coach.last_emit -= 2.0  # advance simulated cooldown clock
                p = start_p + (end_p - start_p) * (k / steps)
                px, py, pz = m.target_at(p)
                r = T(10.0 + k * 0.05, 185.0, 1.0, 0.0, 0.0, 5, 7000, 0.0, 0.0, 0.0, 0, p, 1, 1000 + k * 50, 0, 0, px, py, pz, 'aa_atlanta_motor_speedway', 'gt3_test', status=2)
                r.layout = 'roval'
                a._on_telemetry_sample(r)

            assert not any(entry[1] in ('VOICE_DISPATCH_ERR', 'TELEMETRY_ERR') for entry in a.diag), f'Dispatch error: {a.diag}'
            assert len(spoken) >= 2, f'Expected multiple spoken cues via _on_telemetry_sample, got {spoken}'
            assert any(isinstance(cue, StructuredCue) and cue.priority in (1, 2) for cue, _, _ in spoken)
            texts = [getattr(cue, 'text', str(cue)) for cue, _, _ in spoken]
            assert any('MPH' in tx for tx in texts), f'Expected MPH approach/brake cue in {texts}'
            assert not any('3 board' in tx or 'pit wall' in tx or 'Carousel bowl' in tx for tx in texts), f'False AMP landmarks leaked: {texts}'
        finally:
            app_mod.LOGS = orig_logs


def test_classic_cockpit_cluster_and_target_speed_dashboard():
    """Verify ClassicCockpitCluster brushed-aluminum analog gauges and Target Speed dashboard tile."""
    import tkinter as tk
    import app as app_mod
    from app import App, ClassicCockpitCluster, _GaugeVarProxy

    root = tk.Tk()
    root.withdraw()
    try:
        cluster = ClassicCockpitCluster(root, speed_unit='mph', height=298)
        cluster._redraw_static(1320, 298)
        assert set(cluster._layout.keys()) == {'brake', 'speed', 'target', 'gear', 'throt'}
        cluster.update_values(
            speed=112.0,
            target_speed=58.0,
            brake=0.72,
            throttle=0.0,
            steer=-24.5,
            target_gear=3,
            approach_label='BRAKE SOON',
            approach_color='yellow',
            corner_label='T5 LEFT • 110 m',
            is_staged=False,
        )
        assert cluster.itemcget(cluster._items['speed_txt'], 'text') == '112 MPH'
        assert cluster.itemcget(cluster._items['target_txt'], 'text') == '58 MPH'
        assert cluster.itemcget(cluster._items['gear_txt'], 'text') == 'G3'
        assert cluster.itemcget(cluster._items['brake_txt'], 'text') == '72%'
        assert cluster.itemcget(cluster._items['steer_txt'], 'text') == '-24.5°'
        assert cluster.itemcget(cluster._items['speed_target_bug'], 'state') == 'normal'

        cluster.set_speed_unit('kmh')
        assert cluster._max_speed() == 320.0
        assert cluster.itemcget(cluster._items['speed_txt'], 'text') == '112 km/h'
        assert cluster.itemcget(cluster._items['target_txt'], 'text') == '58 km/h'

        # Verify _GaugeVarProxy + App.update_ui wiring with Target Speed cell + cockpit_gauges
        p = _GaugeVarProxy()
        p.config(text='99 MPH', fg='white')
        assert p.cget('text') == '99 MPH'

        class _Lbl:
            def __init__(self): self.kw = {}
            def config(self, **kw): self.kw.update(kw)

        with tempfile.TemporaryDirectory() as td:
            a = _make_headless_app(td)
            pts = _make_serpentine_points(2800.0, 420, turns=6, amplitude=0.015, is_closed=True)
            m = TrackModel('aa_atlanta_motor_speedway')
            assert m.build_from_spline(pts, length_m=2800.0, is_closed=True)
            a.model = m
            a.speed_unit = 'mph'
            a.active_layout = 'roval'
            a.active_car = 'ks_porsche_911_gt3_r'
            a.session_active = True
            a.fastest_lap_ms = 93225
            a.fastest_lap_time_str = '1:33.225'
            a.reference = []
            a.coach.last_message = 'Brake to 58 MPH.'
            a.coach.last_line_error = 0.4
            a.session = type('S', (), {'path': 'test.csv', 'rows': [], 'completed': [], 'current': [],
                                        'fsm': type('F', (), {'state': 'FLYING'})()})()
            a.telemetry_worker = type('TW', (), {'get_health': lambda self: {'sample_rate_hz': 60.0, 'p50_gap_ms': 16.6, 'p99_gap_ms': 16.6}})()
            a.vars = {k: _Lbl() for k in [
                'Speed', 'Brake', 'Throttle', 'Steering', 'Lap', 'Progress', 'Track',
                'Next Corner', 'Target Speed', 'Target Gear', 'Approach Speed', 'Line Error',
                'Track Model', 'Fastest Lap', 'Lap Delta',
            ]}
            a.msg = _Lbl()
            a.session_lbl = _Lbl()
            a.dstatus = _Lbl()
            a.cockpit_gauges = cluster
            a.cockpit_gauges.set_speed_unit('mph')

            t_sample = T(10.0, 160.0, 0.0, 1.0, 12.0, 4, 6500, 0.0, 0.0, 0.0, 0, m.corners[0].progress - 0.05, 1, 1000, 0, 0, 1.0, 0.0, 0.0, 'aa_atlanta_motor_speedway', 'ks_porsche_911_gt3_r')
            a.update_ui(t_sample)
            assert a.vars['Speed'].kw.get('text') == '99 MPH'
            assert 'MPH' in a.vars['Target Speed'].kw.get('text', ''), a.vars['Target Speed'].kw
            assert cluster.itemcget(cluster._items['speed_txt'], 'text') == '99 MPH'
            assert 'MPH' in cluster.itemcget(cluster._items['target_txt'], 'text')
    finally:
        root.destroy()


def test_hd_pro_cockpit_web_server_and_commands():
    """Verify CockpitWebServer serves the HD HTML5/SVG classic cockpit, streams state, and dispatches commands."""
    import json
    import urllib.request
    from cockpit_server import CockpitWebServer, AIOHTTP_AVAILABLE
    assert AIOHTTP_AVAILABLE, 'aiohttp must be installed for HD Pro Cockpit'

    events = []
    class _Var:
        def __init__(self, v): self.v = v
        def set(self, v): self.v = v
        def get(self): return self.v

    class _MockApp:
        def __init__(self):
            self.unit_var = _Var('MPH')
            self.call_speed_var = _Var(True)
            self.verbosity_var = _Var('Adaptive (Silence when clean)')
        def toggle_session(self): events.append('toggle_session')
        def toggle_coaching(self): events.append('toggle_coaching')
        def toggle_racing_line(self): events.append('toggle_racing_line')
        def _on_unit_change(self): events.append(('unit', self.unit_var.get()))
        def _on_call_speed_change(self): events.append(('call_speed', self.call_speed_var.get()))
        def _on_verbosity_change(self): events.append(('verbosity', self.verbosity_var.get()))

    mock_app = _MockApp()
    srv = CockpitWebServer(mock_app, host='127.0.0.1', port=0)
    assert srv.start(wait_timeout=2.0), 'CockpitWebServer failed to start'
    try:
        srv.push_state({
            'connected': True,
            'speed': 112.0,
            'target_speed': 58.0,
            'unit_label': 'MPH',
            'track': 'Atlanta Motor Speedway (roval)',
            'next_corner': 'T5 LEFT • 110 m',
        })
        with urllib.request.urlopen(srv.local_url + '/', timeout=2.0) as resp:
            assert resp.status == 200
            html = resp.read().decode('utf-8')
            assert 'CHRONOMETRIC TELEMETRY CLUSTER' in html
            assert 'id="g-speed"' in html and 'id="speed-target-box"' in html and 'id="g-tach"' in html
            assert 'id="g-target"' not in html
            assert 'id="rev-speak-lap"' in html and 'HEAR COACH REVIEW LAP' in html
            assert 'id="btn-quit"' in html
            assert 'position: sticky' in html
            assert 'DEMO SWEEP' in html
            assert 'data-tab="live"' in html and 'data-tab="review"' in html
            assert 'data-tab="lingo"' in html and 'data-tab="diag"' in html
            assert 'YOUR SPEED' in html and 'TARGET SPEED' in html

        with urllib.request.urlopen(srv.local_url + '/api/state', timeout=2.0) as resp:
            assert resp.status == 200
            st = json.loads(resp.read().decode('utf-8'))
            assert st['speed'] == 112.0 and st['target_speed'] == 58.0
            assert st['unit_label'] == 'MPH'

        with urllib.request.urlopen(srv.local_url + '/api/review', timeout=2.0) as resp:
            assert resp.status == 200
            rev_js = json.loads(resp.read().decode('utf-8'))
            assert 'corners' in rev_js

        with urllib.request.urlopen(srv.local_url + '/api/diag', timeout=2.0) as resp:
            assert resp.status == 200
            dg_js = json.loads(resp.read().decode('utf-8'))
            assert 'lines' in dg_js and 'summary' in dg_js

        # Also verify App.get_cockpit_review_payload returns actual vs target speed & trace
        with tempfile.TemporaryDirectory() as td:
            a = _make_headless_app(td)
            pts = _make_serpentine_points(2800.0, 420, turns=6, amplitude=0.015, is_closed=True)
            m = TrackModel('test_rev_trk')
            assert m.build_from_spline(pts, length_m=2800.0, is_closed=True)
            drv = [
                T(i * 0.25, 120.0, 0.2, 0.6, 5.0, 3, 5500, float(pts[i][0]), 0.0, float(pts[i][2]), 0, i / float(len(pts)), 1, int(i * 250), 0, 0, 1.0, 0.0, 0.0, 'test_rev_trk', 'gt3')
                for i in range(0, len(pts), 2)
            ]
            lessons = re_eng.analyze_with_unit(drv, m, None, speed_unit='mph')
            a.review = (m, drv, [], lessons, 'sample.csv')
            a.speed_unit = 'mph'
            rp = a.get_cockpit_review_payload()
            assert rp['ready'] and rp['unit_label'] == 'MPH' and len(rp['corners']) >= 1, rp
            c0 = rp['corners'][0]
            assert 'actual_apex' in c0 and 'target_apex' in c0 and 'speed_delta' in c0
            assert len(c0['trace']) >= 20 and 'actual' in c0['trace'][0] and 'target' in c0['trace'][0]
            spoken_rev = []
            class _StrictVoice:
                def say(self, text, priority=False, level=None, cue=None):
                    spoken_rev.append((text, priority, level))
            a.voice = _StrictVoice()
            out_txt = a.speak_cockpit_review_lap()
            assert out_txt and len(spoken_rev) == 1 and 'MPH' in spoken_rev[0][0] and spoken_rev[0][1] is True
            out_c = a.speak_cockpit_review_corner(c0['number'])
            assert out_c and len(spoken_rev) == 2 and 'MPH' in spoken_rev[1][0]

        srv._dispatch_command({'cmd': 'toggle_session'})
        srv._dispatch_command({'cmd': 'set_unit', 'value': 'km/h'})
        srv._dispatch_command({'cmd': 'set_call_speed', 'value': False})
        assert 'toggle_session' in events
        assert ('unit', 'km/h') in events
        assert ('call_speed', False) in events
    finally:
        srv.stop()


def test_proactive_early_and_urgent_overspeed_warnings():
    """Verify coach warns early ('Coming in fast — slow to X MPH') and urgently ('Too fast! Brake hard') when overspeeding."""
    pts = _make_serpentine_points(5200.0, 600, turns=4, amplitude=0.018, is_closed=True)
    m = TrackModel('overspeed_test_trk')
    assert m.build_from_spline(pts, length_m=5200.0, is_closed=True)
    coach = Instructor(verbosity='adaptive', speed_unit='mph', announce_corner_speed=True)
    coach.solve_lap(m, coach.car_profile)
    # Pick the corner with the longest incoming straight
    c = max(m.corners, key=lambda x: coach._neighbour_gaps(x, m)[0])
    L = m.length

    # Compute exact approach window for 215 km/h (~134 MPH) toward this corner (throttle=1.0, brake=0.0)
    t_probe = T(4.0, 215.0, 1.0, 0.0, 0.0, 5, 7200, 0.0, 0.0, 0.0, 0, (c.apex - 300.0 / L) % 1.0, 1, 4000, 0, 0, 1.0, 0.0, 0.0, 'overspeed_test_trk', 'gt3')
    trig = coach._triggers(c, t_probe, m, None)
    d_early = min(coach._neighbour_gaps(c, m)[0] - 25.0, (trig['position'] + trig['setup']) * 0.5)

    # 1. Early advance overspeed heads-up well ahead of the braking zone (full throttle, no brake)
    p_early = (c.apex - d_early / L) % 1.0
    t_early = T(5.0, 215.0, 1.0, 0.0, 0.0, 5, 7200, 0.0, 0.0, 0.0, 0, p_early, 1, 5000, 0, 0, 1.0, 0.0, 0.0, 'overspeed_test_trk', 'gt3')
    cues_early = coach.update(t_early, m, now=5.0)
    assert any('Coming in fast' in q and 'MPH' in q for q in cues_early), f'Expected early overspeed cue, got {cues_early}'

    # 2. Urgent overspeed warning if driver reaches braking zone still flying with almost no brake (throttle=0.8, brake=0.05)
    d_late = max(trig['turn_in_dist'] + 12.0, min(trig['brake_point'] + 5.0, 80.0))
    p_late = (c.apex - d_late / L) % 1.0
    t_late = T(8.0, 205.0, 0.8, 0.05, 0.0, 5, 6800, 0.0, 0.0, 0.0, 0, p_late, 1, 8000, 0, 0, 1.0, 0.0, 0.0, 'overspeed_test_trk', 'gt3')
    cues_late = coach.update(t_late, m, now=8.0)
    assert any('Too fast!' in q and 'Brake hard' in q and 'MPH' in q for q in cues_late), f'Expected urgent overspeed cue, got {cues_late}'

    # 3. Clean / firmly braking approach (throttle=0.0, brake=0.85) does NOT trigger urgent 'Too fast!' alarm
    coach2 = Instructor(verbosity='adaptive', speed_unit='mph', announce_corner_speed=True)
    coach2.solve_lap(m, coach2.car_profile)
    t_braking = T(8.0, 205.0, 0.0, 0.85, 0.0, 5, 6800, 0.0, 0.0, 0.0, 0, p_late, 1, 8000, 0, 0, 1.0, 0.0, 0.0, 'overspeed_test_trk', 'gt3')
    cues_brk = coach2.update(t_braking, m, now=8.0)
    assert not any('Too fast!' in q for q in cues_brk), f'Unexpected overspeed alarm while already braking hard: {cues_brk}'

    # 4. Racing line color accuracy vs speed:
    #    - At or below target speed -> approach segments must be 100% GREEN (no false yellow/red)
    #    - Far above target speed -> approach segments must include green, yellow, and red
    from app import App
    with tempfile.TemporaryDirectory() as td:
        a = _make_headless_app(td)
        a.model = m
        a.coach = coach2
        a.reference = []
        tgt_kmh, _, _ = a._effective_corner_target(c)
        p_app = (c.apex - 160.0 / L) % 1.0
        t_slow = T(1.0, max(20.0, tgt_kmh - 15.0), 0.5, 0.0, 0.0, 3, 4000, 0.0, 0.0, 0.0, 0, p_app, 1, 1000, 0, 0, 1.0, 0.0, 0.0, 'overspeed_test_trk', 'gt3')
        segs_slow = a.overlay_segments(t_slow)
        pre_apex_slow = [s['color'] for s in segs_slow if s['distance'] <= 156]
        assert all(col == 'green' for col in pre_apex_slow), f'Expected all green below target speed, got {set(pre_apex_slow)}'

        t_hot = T(2.0, tgt_kmh + 65.0, 1.0, 0.0, 0.0, 5, 7000, 0.0, 0.0, 0.0, 0, p_app, 1, 2000, 0, 0, 1.0, 0.0, 0.0, 'overspeed_test_trk', 'gt3')
        segs_hot = a.overlay_segments(t_hot)
        pre_apex_hot = set(s['color'] for s in segs_hot if s['distance'] <= 156)
        assert {'green', 'yellow', 'red'}.issubset(pre_apex_hot), f'Expected green/yellow/red on hot approach, got {pre_apex_hot}'


if __name__ == '__main__':
    tests = [
        test_universal_tracks_all_scales,
        test_real_csv_track_models_and_reviews,
        test_car_profile_lua_spec_calibration_and_solver,
        test_demand_scaled_load_cell_and_open_stage_telemetry,
        test_voice_trim_duration_and_speak_complete_before_action,
        test_csp_bridge_schema_fixes_and_360m_open_line,
        test_lua_ps1_and_version_parity,
        test_session_lap_rollover_and_validity,
        test_hud_mph_large_corner_numbers_and_hit_harder_lingo,
        test_mph_app_units_and_approach_speed_callouts,
        test_telemetry_dispatch_speaks_string_priority_cues_and_amp_matching,
        test_classic_cockpit_cluster_and_target_speed_dashboard,
        test_hd_pro_cockpit_web_server_and_commands,
        test_proactive_early_and_urgent_overspeed_warnings,
    ]
    for fn in tests:
        t0 = time.perf_counter()
        fn()
        print(f'PASS {fn.__name__} ({(time.perf_counter() - t0)*1000:.1f}ms)')
    print(f'ALL {len(tests)} TESTS PASSED!')
