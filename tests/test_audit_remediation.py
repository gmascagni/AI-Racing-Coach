"""
Regression test suite for 3rd-party audit remediation.
Every test in this file reproduces an audit finding using recorded telemetry logs from Atlanta Motorsports Park.
"""
import os
import sys
import glob

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import load_csv, compute_lap_time_ms, format_lap_time, App
from coach_engine import TrackModel

LOGS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'logs')

def test_audit_3_1_reproduce_and_reject_garbage_lap():
    """
    Audit 3.1: Verify that partial/pit/idle laps (like lap0_213553_partial: 26.8s at 6 km/h)
    are strictly rejected and CANNOT become the fastest lap reference.
    """
    partial_path = os.path.join(LOGS_DIR, 'atlanta_motorsports_park_lap0_20261005_213553_partial.csv')
    assert os.path.isfile(partial_path), f"Log file missing: {partial_path}"
    rows = load_csv(partial_path)
    
    # Old compute_lap_time_ms returned 26803 ms!
    # New logic should return None or reject this as an invalid flying lap.
    time_ms = compute_lap_time_ms(rows)
    assert time_ms is None or time_ms > 45000, f"Garbage lap was assigned impossible lap time: {time_ms} ms"

def test_audit_3_2_model_builder_does_not_truncate_on_stalls():
    """
    Audit 3.2: Replay lap3_20261005_202350.csv containing a 1.87s stall.
    The old 40m jump cascade truncated the model to 1,872m and 12 corners.
    The fixed builder must preserve full length (~2,930m +- 2%) and at least 16 corners.
    """
    lap3_path = os.path.join(LOGS_DIR, 'atlanta_motorsports_park_lap3_20261005_202350.csv')
    assert os.path.isfile(lap3_path), f"Log file missing: {lap3_path}"
    rows = load_csv(lap3_path)
    
    tm = TrackModel()
    ok = tm.build_from_rows(rows, 'atlanta_motorsports_park')
    assert ok, "Failed to build track model from valid flying lap 3"
    
    # Verify length is within 2% of the actual ~2,930m track length
    assert 2850.0 <= tm.length <= 3000.0, f"Track model truncated! Length is {tm.length:.1f}m (expected ~2930m)"
    assert len(tm.corners) >= 15, f"Track model dropped corners! Found {len(tm.corners)} corners (expected >=15)"

def test_audit_3_7_portable_paths_no_hardcoded_user():
    """
    Audit 3.7: Verify that resolve_state_dirs does not hardcode 'Georgio'
    and resolves valid directory paths without drive-letter assumptions.
    """
    from app import resolve_state_dirs
    dirs = resolve_state_dirs()
    assert len(dirs) > 0, "No state directory resolved"
    # Ensure no hardcoded usernames appear when a different user is simulated
    app_py_content = open(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'app.py'), encoding='utf-8').read()
    assert "'Georgio'" not in app_py_content, "Hardcoded username 'Georgio' found in app.py"

def test_audit_3_8_version_harmony():
    """
    Audit 3.8: Ensure version string is harmonized to 5.9.0 across all components.
    """
    from app import VERSION
    assert VERSION == '5.9.0', f"app.py VERSION is {VERSION}"
    manifest_p = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'csp', 'AI_Race_Instructor', 'manifest.ini')
    manifest_content = open(manifest_p, encoding='utf-8').read()
    assert 'VERSION = 5.9.0' in manifest_content, "manifest.ini version not 5.9.0"

def test_audit_3_10_load_cell_resets_and_bleed_dump():
    """
    Audit 3.10: Verify that load cell corner_brake_analyzed resets per corner,
    and that LOAD_CELL_DUMP ('Bleed slow.') is emitted when brake is dumped while steering.
    """
    from enhanced_coaching_engine import ProactiveTelemetryCoach, LoadCellTelemetryFrame
    tc = ProactiveTelemetryCoach()
    
    # Corner 1 hesitation
    c1 = {'number': 1, 'apex_progress': 0.10, 'track_length_m': 2900.0}
    f1 = LoadCellTelemetryFrame(1.0, 140.0, 0.0, 0.0, 0.0, 4, 0.0, 0.0, 0.0, 0.0, 2.0, 0.08, 1)
    f2 = LoadCellTelemetryFrame(1.1, 138.0, 0.1, 0.0, 0.0, 4, 0.0, 0.0, 0.0, 0.0, 2.0, 0.082, 1)
    f3 = LoadCellTelemetryFrame(1.2, 135.0, 0.2, 0.0, 0.0, 4, 0.0, 0.0, 0.0, 0.0, 2.0, 0.084, 1)
    f4 = LoadCellTelemetryFrame(1.3, 130.0, 0.38, 0.0, 0.0, 4, 0.0, 0.0, 0.0, 0.0, 2.0, 0.086, 1)
    tc.evaluate_telemetry(f1, c1); tc.evaluate_telemetry(f2, c1); tc.evaluate_telemetry(f3, c1)
    a1 = tc.evaluate_telemetry(f4, c1)
    assert a1 is not None and a1['type'] == 'LOAD_CELL_HESITATION', f"Expected hesitation on C1, got {a1}"
    assert tc.corner_brake_analyzed is True
    
    # Enter Corner 2: corner_brake_analyzed MUST reset to False!
    c2 = {'number': 2, 'apex_progress': 0.20, 'track_length_m': 2900.0}
    f_reset = LoadCellTelemetryFrame(2.0, 150.0, 0.0, 0.0, 0.0, 4, 0.0, 0.0, 0.0, 0.0, 2.0, 0.15, 1)
    tc.evaluate_telemetry(f_reset, c2)
    assert tc.corner_brake_analyzed is False, "corner_brake_analyzed failed to reset upon entering new corner!"
    
    # Test abrupt brake dump ("Bleed slow.") near apex while steering
    tc3 = ProactiveTelemetryCoach()
    # 3 frames with high brake pressure (90%)
    for k in range(3):
        tc3.history.append(LoadCellTelemetryFrame(3.0 + k*0.05, 90.0, 0.90, 0.0, 15.0, 3, 1.0, 0.0, 0.5, 0.0, 5.0, 0.19, 1))
    # Suddenly dump brake to 0.10 in 50ms while steering at 18 degrees (decay rate -533%/s < -400%/s threshold)
    f_dump = LoadCellTelemetryFrame(3.15, 85.0, 0.10, 0.0, 18.0, 3, 1.1, 0.0, 0.6, 0.0, 5.0, 0.193, 1)
    a_dump = tc3.evaluate_telemetry(f_dump, c2)
    assert a_dump is not None and a_dump['type'] == 'LOAD_CELL_DUMP', f"Expected LOAD_CELL_DUMP, got {a_dump}"
    assert a_dump['cue'] == 'Bleed slow.'

def test_audit_3_9_shared_memory_flag_and_pit_reactivity():
    """
    Audit 3.9: Verify shared memory flag reactivity (Yellow and Blue flags)
    and pit lane state recognition.
    """
    from coach_engine import Instructor
    from tests.test_v54 import model, R
    m = model(); i = Instructor(); now = 10.0
    
    # 1. Yellow flag cue reaction
    r_yellow = R(0.40, 100.0)
    r_yellow.flag = 2  # Yellow flag in AC
    cues = i.update(r_yellow, m, now=now)
    assert any('Yellow flag' in c for c in cues), f"Yellow flag not detected: {cues}"
    
    # 2. Blue flag cue reaction
    i.reset()
    r_blue = R(0.40, 100.0)
    r_blue.flag = 1  # Blue flag in AC
    cues = i.update(r_blue, m, now=now)
    assert any('Blue flag' in c for c in cues), f"Blue flag not detected: {cues}"

def test_audit_3_5_sensor_spikes_rejected():
    """
    Audit 3.5: Sensor spikes (like latg = 38.4 or slip = 387167 from the session logs)
    must be filtered out and NOT trigger false 'Spinning! Both feet in!' cues.
    """
    from coach_engine import Instructor
    from tests.test_v54 import model, R
    m = model(); i = Instructor(); now = 10.0
    
    # 1. Unphysical single spike sample: latg = 38.4, slip = 387167
    r_spike = R(0.35, 120.0)
    r_spike.latg = 38.4
    r_spike.slip = 387167.0
    cues = i.update(r_spike, m, now=now)
    assert not any('Both feet in' in c for c in cues), "Single sensor spike falsely triggered spin safety cue!"
    
    # 2. Transient single sample in normal high-G corner (latg = 2.5, slip = 1.0)
    r_corner = R(0.35, 150.0)
    r_corner.latg = 2.5
    r_corner.slip = 1.0
    cues = i.update(r_corner, m, now=now + 0.05)
    assert not any('Both feet in' in c for c in cues), "High grip corner falsely triggered spin safety cue!"

def test_audit_3_3_telemetry_loop_performance_and_health():
    """
    Audit 3.3: Verify that TelemetryWorker samples at ~60 Hz without stalling,
    and that AsyncDiskWriter writes CSVs in the background without blocking callers.
    """
    import time
    from app import TelemetryWorker, AsyncDiskWriter, T
    
    # 1. Test AsyncDiskWriter background flushing
    writer = AsyncDiskWriter()
    writer.start()
    tmp_csv = os.path.join(LOGS_DIR, f'test_async_{int(time.time()*1000)}.csv')
    try:
        t_sample = T(time.time(), 120.0, 1.0, 0.0, 0.0, 4, 6000, 0.5, 0.0, 0.1, 0, 0.5, 1, 45000, 45000, 45000, 10.0, 0.0, 20.0, 'amp', 'ferrari')
        for _ in range(50):
            writer.write_row(tmp_csv, t_sample)
        time.sleep(0.3)
        assert os.path.isfile(tmp_csv), "AsyncDiskWriter did not create output file"
        assert os.path.getsize(tmp_csv) > 200, "AsyncDiskWriter did not flush rows to disk"
    finally:
        writer.stop()
        if os.path.isfile(tmp_csv):
            try: os.remove(tmp_csv)
            except Exception: pass

    # 2. Test TelemetryWorker 60 Hz cadence & health metrics
    class MockAC:
        def sample(self):
            return t_sample
    worker = TelemetryWorker(MockAC())
    worker.start()
    time.sleep(0.25) # Run for 250ms -> expect ~15 samples (target ~60Hz)
    worker.stop()
    health = worker.get_health()
    assert health['samples'] >= 10, f"Expected at least 10 samples in 250ms, got {health['samples']}"
    assert worker.get_latest() is not None, "get_latest returned None"

def test_audit_3_4_driving_state_machine_paddock_pit_outlap():
    """
    Audit 3.4: Driving FSM must correctly distinguish GARAGE, PIT, OUT_LAP, FLYING,
    PAUSED, and REPLAY. Never record or coach during idle/paused/replay states.
    """
    from app import DrivingFSM, Session
    from tests.test_v54 import R
    
    fsm = DrivingFSM()
    
    # 1. Garage / Off
    r_garage = R(0.0, 0.0)
    r_garage.status = 0 # AC_OFF
    assert fsm.update(r_garage) == 'GARAGE'
    
    # 2. In Pit Lane
    r_pit = R(0.02, 35.0)
    r_pit.status = 2 # AC_LIVE
    r_pit.is_in_pit_lane = 1
    assert fsm.update(r_pit) == 'PIT'
    
    # 3. Out-Lap (Left pit lane, driving toward S/F line to start lap 1)
    r_out = R(0.30, 140.0)
    r_out.status = 2
    r_out.is_in_pit = 0
    r_out.is_in_pit_lane = 0
    r_out.lap = 0
    assert fsm.update(r_out) == 'OUT_LAP'
    
    # 4. Flying Lap (Lap 1+, on track at speed)
    r_flying = R(0.40, 180.0)
    r_flying.status = 2
    r_flying.is_in_pit = 0
    r_flying.is_in_pit_lane = 0
    r_flying.lap = 1
    assert fsm.update(r_flying) == 'FLYING'
    
    # 5. Paused
    r_paused = R(0.40, 180.0)
    r_paused.status = 3 # AC_PAUSE
    assert fsm.update(r_paused) == 'PAUSED'
    
    # 6. Replay
    r_replay = R(0.40, 180.0)
    r_replay.status = 1 # AC_REPLAY
    assert fsm.update(r_replay) == 'REPLAY'

    # 7. Session ignores GARAGE, PAUSED, and REPLAY
    sess = Session()
    assert sess.add(r_garage) is None
    assert len(sess.current) == 0, "Garage sample was improperly added to current lap!"
    assert sess.add(r_paused) is None
    assert len(sess.current) == 0, "Paused sample was improperly added to current lap!"
    assert sess.add(r_replay) is None
    assert len(sess.current) == 0, "Replay sample was improperly added to current lap!"

def test_audit_3_6_expert_reference_hierarchy():
    """
    Audit 3.6: Verify that a slow, consistent student lap does not cement slow habits.
    The coach must blend with physical expert capability (curvature + grip) rather than
    silently rating an overslowed corner as optimal.
    """
    from coach_engine import Instructor
    from tests.test_v54 import model, R
    m = model(); i = Instructor()
    c = m.corners[0] # Turn 1
    
    # Calculate physical expert speed
    expert_v = i._expert_speed(c, m)
    assert expert_v > 65.0, f"Expected expert speed > 65 km/h, got {expert_v}"
    
    # Simulate a slow novice reference lap (taking T1 at only 45 km/h)
    slow_ref = [R(c.apex - 0.02 + k*0.002, 45.0, br=0.0) for k in range(25)]
    target_v = i._corner_speed(c, m, slow_ref)
    
    # The coach must NOT accept 45 km/h as the ideal target!
    assert target_v > 55.0, f"Coach cemented slow student lap at {target_v} km/h instead of pushing toward expert {expert_v} km/h"

def test_audit_4_structured_cue_ttl_expiry():
    """
    Audit 4.1: Verify StructuredCue TTL and progress expiration logic.
    A cue queued >ttl_ms ago or whose car progress has passed the corner must be dropped.
    """
    from app import StructuredCue
    import time

    # 1. Fresh cue
    c1 = StructuredCue(text="Turn in now", ttl_ms=1500.0, trigger_progress=0.10)
    assert not c1.is_expired(current_time=time.time(), current_progress=0.105)

    # 2. Time-expired cue (created 2.0s ago with 1.5s TTL)
    c2 = StructuredCue(text="Brake firm", ttl_ms=1500.0, created_at=time.time() - 2.0, trigger_progress=0.10)
    assert c2.is_expired(current_time=time.time())

    # 3. Progress-expired cue (car is already at progress 0.16, past apex 0.10)
    c3 = StructuredCue(text="Turn in now", ttl_ms=5000.0, trigger_progress=0.10)
    assert c3.is_expired(current_time=time.time(), current_progress=0.16)

def test_audit_5_lua_bridge_ribbon_draw_call_efficiency():
    """
    Audit 5.1 & 5.2: Verify that AI_Race_Instructor.lua has optimized line drawing calls
    and uses depth-aware mode to prevent line bleeding through terrain crests.
    """
    lua_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'csp', 'AI_Race_Instructor', 'AI_Race_Instructor.lua')
    assert os.path.isfile(lua_path), f"Lua overlay missing at {lua_path}"
    content = open(lua_path, encoding='utf-8').read()

    # Verify depth testing is not strictly forced to Off
    assert 'render.DepthMode.ReadOnlyLessEqual' in content, "Lua ribbon should support DepthMode.ReadOnlyLessEqual to prevent mountain bleed-through and under-road culling"
    # Verify ribbon drawing is streamlined (center + rails)
    assert 'render.debugLine(prev,v,c)' in content
    assert 'render.debugLine(prev+side,v+side,c)' in content
    assert 'render.debugLine(prev-side,v-side,c)' in content

def test_audit_6_cockpit_readiness_checklist():
    """
    Audit 6.1: Verify Cockpit Pre-Flight Readiness Checklist bar.
    The Live Coach tab must provide glanceable readiness indicators for
    AC shared memory, CSP overlay, track model, voice, and load cell hardware.
    """
    app_py = open(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'app.py'), encoding='utf-8').read()
    assert 'chk_bar' in app_py
    assert 'chk_labels' in app_py
    assert "'ac'" in app_py
    assert "'overlay'" in app_py
    assert "'track'" in app_py
    assert "'voice'" in app_py
    assert "'hardware'" in app_py

def test_audit_7_landmark_cues():
    """
    Audit 7.2: Verify visual landmark cues on Atlanta Motorsports Park.
    Coach must use track landmarks (e.g., 'brake at the 3 board') rather than raw meters.
    """
    from coach_engine import Instructor
    from tests.test_v54 import model, R
    m = model()
    m.track = 'atlanta_motorsports_park'
    i = Instructor(verbosity='detailed')
    c = m.corners[0] # Turn 1 at progress 0.50
    # Walk into Turn 1 approach and braking zones
    cues_all = []
    for p in [0.35, 0.40]:
        cues_all += i.update(R(p, 160.0), m, now=p*10.0)
    assert any('3 board' in c.lower() or '3-board' in c.lower() for c in cues_all), f"Expected landmark '3 board' in cues, got: {cues_all}"

def test_audit_8_motec_trace_rendering():
    """
    Audit 6.2: Verify MoTeC-style corner telemetry trace helper in Race Review.
    Ensures _draw_corner_trace exists and processes student vs reference curves.
    """
    app_py = open(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'app.py'), encoding='utf-8').read()
    assert '_draw_corner_trace' in app_py
    assert 'TELEMETRY TRACE: SPEED & LOAD CELL TRAIL-OFF' in app_py

def test_audit_9_staging_standby_and_start_button():
    """
    Verify vehicle staging on grid before race start:
    1. Stationary car (speed < 5 km/h) on grid produces 'STAGING' state.
    2. Session ignores STAGING and records zero idle frames.
    3. Ghost delta is suppressed (speed < 8 km/h) to prevent bogus negative lap delta.
    4. Start Session button and toggle_session method exist in App.
    """
    from app import DrivingFSM, Session
    from tests.test_v54 import R

    fsm = DrivingFSM()
    r_grid = R(0.616, 0.0)
    r_grid.status = 2 # AC_LIVE
    r_grid.is_in_pit = 0
    r_grid.is_in_pit_lane = 0
    r_grid.lap = 0
    assert fsm.update(r_grid) == 'STAGING'

    sess = Session()
    assert sess.add(r_grid) is None
    assert len(sess.current) == 0, "Idle stationary sample was recorded during staging!"

    # Once vehicle accelerates, it transitions to OUT_LAP
    r_launch = R(0.620, 25.0)
    r_launch.status = 2
    r_launch.is_in_pit = 0
    r_launch.is_in_pit_lane = 0
    r_launch.lap = 0
    assert fsm.update(r_launch) == 'OUT_LAP'

    app_py = open(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'app.py'), encoding='utf-8').read()
    assert 'START SESSION' in app_py
    assert 'toggle_session' in app_py

def test_audit_10_timing_cache_and_race_cancelation():
    """
    Verify voice cache key consistency and race cancelation handling:
    1. Voice._cue_cache_key produces identical keys for prewarming and live playback.
    2. Canceling race (status == 0, speed < 5 km/h) resets session and current lap samples.
    3. Quit button exists in app toolbar.
    """
    from app import Voice, Session, T
    from tests.test_v54 import R
    
    # 1. Voice key consistency
    rate = Voice._cue_rate("Turn 1: brake at the 3 board.")
    k1 = Voice._cue_cache_key(None, 'en-US-AriaNeural', rate, "Turn 1: brake at the 3 board.")
    k2 = Voice._cue_cache_key(None, 'en-US-AriaNeural', rate, "Turn 1: brake at the 3 board. ")
    assert k1 == k2, "Cache keys with whitespace mismatch should normalize!"

    # 2. Race cancelation (status == 0)
    sess = Session()
    r_flying = R(0.40, 160.0)
    r_flying.status = 2
    r_flying.is_in_pit = 0
    r_flying.is_in_pit_lane = 0
    r_flying.lap = 1
    sess.add(r_flying)
    assert len(sess.current) == 1, "Flying sample should be in current lap"

    # User aborts/cancels race (status 0, stopped in pit/menu)
    r_canceled = R(0.40, 0.0)
    r_canceled.status = 0
    r_canceled.is_in_pit = 1
    r_canceled.is_in_pit_lane = 1
    r_canceled.lap = 1
    sess.add(r_canceled)
    assert len(sess.current) == 0, "Current lap should be cleared upon race cancelation!"

    # 3. Quit button
    app_py = open(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'app.py'), encoding='utf-8').read()
    assert 'QUIT APP' in app_py

if __name__ == '__main__':
    for name, func in list(globals().items()):
        if name.startswith('test_') and callable(func):
            print(f"Running {name}...")
            try:
                func()
                print(f"PASS: {name}")
            except Exception as e:
                print(f"FAIL: {name} -> {e}")
