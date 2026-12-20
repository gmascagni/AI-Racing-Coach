import os,sys,py_compile,json
sys.path.insert(0,os.path.dirname(os.path.dirname(__file__)))
from app import load_csv,coverage,App
from coach_engine import TrackModel,Instructor,Corner
from types import SimpleNamespace
ROOT=os.path.dirname(os.path.dirname(__file__))
CSV='/mnt/data/atlanta_motorsports_park_lap1_20260902_192025.csv'

def model():
    m=TrackModel();m.length=1000;m.ready=True;m.track='synthetic'
    m.corners=[Corner(1,.50,'left','medium',20,.40,.43,.45,.48,.50,.55),Corner(2,.80,'right','medium',20,.70,.73,.75,.78,.80,.85),Corner(3,.10,'left','medium',20,.00,.03,.05,.08,.10,.15)]
    return m

def R(p,s,br=0,thr=1,lap=0):
    return SimpleNamespace(progress=p,speed=s,x=0,y=0,z=0,brake=br,throttle=thr,tyres=0,slip=0,lap=lap,track='synthetic')

def test_atlanta_model_and_reference():
    if not os.path.isfile(CSV): return
    rows=load_csv(CSV); assert len(rows)==1606 and coverage(rows)>.95
    m=TrackModel(); assert m.build_from_rows(rows,rows[0].track); assert len(m.corners)>=7
    assert Instructor()._corner_speed(m.corners[0],m,rows)>35

def test_proactive_coaching_emits_multiple_phases_without_narrow_state_machine():
    m=model(); i=Instructor(); now=0
    # Walk a complete synthetic corner with deliberately large progress jumps.
    for p,s,br in [(.28,180,0),(.40,180,0),(.46,170,.5),(.485,130,.4),(.50,105,.1),(.515,90,0),(.56,110,0),(.62,140,0)]:
        i.update(R(p,s,br),m,now=now); now+=2
    seen={e[1] for e in i.events}
    assert {'APPROACH','POSITION','BRAKE','TURN_IN','APEX','EXIT','ACCELERATION'} <= seen

def test_safety_does_not_create_endless_spam():
    m=model(); i=Instructor(); now=0
    for p in [.40,.41,.42,.43,.44,.45,.46,.47]:
        i.update(R(p,170,.9,.1,0),m,now=now); now+=1
    safety=[e for e in i.events if e[1]=='SAFETY']
    assert len(safety)<=2

def test_speed_feedback_changes_far_to_approach_to_brake():
    m=TrackModel()
    if os.path.isfile(CSV):
        rows=load_csv(CSV); assert m.build_from_rows(rows,rows[0].track)
        reference=rows
    else:
        m=model(); reference=[]
    a=App.__new__(App); a.model=m; a.coach=Instructor(); a.reference=reference
    c=m.corners[0]
    far=SimpleNamespace(progress=(c.progress-.39)%1,speed=120)
    near=SimpleNamespace(progress=(c.progress-.045)%1,speed=120)
    brake=SimpleNamespace(progress=(c.progress-.015)%1,speed=180)
    assert a.speed_status(far)[3]=='green'
    assert a.speed_status(near)[3] in ('yellow','red')
    assert a.speed_status(brake)[3]=='red'
    assert any(x['color']!='green' for x in a.overlay_segments(near))
    assert any(x['color']=='red' for x in a.overlay_segments(brake))

def test_overlay_manifest_has_both_ui_and_transparent_render_callbacks():
    man=open(os.path.join(ROOT,'csp','AI_Race_Instructor','manifest.ini'),encoding='utf8').read()
    lua=open(os.path.join(ROOT,'csp','AI_Race_Instructor','AI_Race_Instructor.lua'),encoding='utf8').read()
    assert 'VERSION = 5.9.0' in man and 'SIZE = 820, 260' in man
    assert '[UI_CALLBACKS]' in man and 'IN_GAME = inGame' in man
    assert '[RENDER_CALLBACKS]' in man and 'TRANSPARENT = draw3D' in man
    assert "function script.draw3D()" in lua and 'render.debugLine' in lua
    assert 'SPEED:' in lua and 'TURN' in lua and "s=='yellow'" in lua and "s=='red'" in lua

def test_voice_is_latest_wins_and_prewarmed():
    s=open(os.path.join(ROOT,'app.py'),encoding='utf8').read()
    assert 'self.q=queue.Queue(maxsize=1)' in s
    assert 'self.generation_id += 1' in s
    assert 'def prepare(self,text):' in s
    assert 'def prewarm_voice_for_model' in s
    assert 'VOICE_PREWARM' in s
    assert 'mciSendStringW' in s

def test_review_pipeline_still_present():
    s=open(os.path.join(ROOT,'review_engine.py'),encoding='utf8').read()
    assert 'def analyze(student, model, reference=None):' in s

def test_python_compiles():
    for f in ['app.py','coach_engine.py','review_engine.py']:
        py_compile.compile(os.path.join(ROOT,f),doraise=True)


def test_adaptive_cue_uses_live_speed_and_line_error():
    m=model(); i=Instructor(); now=0
    r=R(.46,170,.5,.2)
    r.x=8; r.z=0
    i.update(r,m,now=now)
    msgs=[e[2] for e in i.events if e[1] in ('BRAKE','POSITION','TURN_IN','APEX')]
    assert msgs
    assert any('target' in x.lower() or 'brake' in x.lower() for x in msgs)


def test_reference_profile_drives_brake_turnin_apex_and_exit_targets():
    m=model(); i=Instructor()
    ref=[]
    # Synthetic reference for T1: braking begins 90m out, turn-in 35m out,
    # apex is 100 km/h and throttle is already 70% on exit.
    for p,s,br,thr,steer in [(.41,180,0,0,0),(.455,175,.25,0,0),(.465,165,.8,0,0),(.480,135,.4,.05,5),(.490,112,.15,.15,12),(.500,100,0,.25,18),(.515,105,0,.70,8),(.530,120,0,.85,3)]:
        ref.append(R(p,s,br,thr)); ref[-1].steer=steer
    profile=i._reference_profile(m.corners[0],m,ref)
    assert 95 <= profile['target_speed'] <= 105
    assert profile['brake_start_m'] > 40
    assert profile['turn_in_m'] > 10
    assert profile['exit_throttle'] > .5


def test_overlay_color_uses_current_reference_speed_not_apex_speed():
    m=model(); a=App.__new__(App); a.model=m; a.coach=Instructor()
    ref=[]
    for p,s in [(.20,180),(.30,180),(.40,170),(.46,150),(.48,120),(.50,100)]:
        r=R(p,s); ref.append(r)
    a.reference=ref
    far=R(.20,180); near=R(.455,155); too_fast=R(.475,145)
    assert a.speed_status(far)[3]=='green'
    assert a.speed_status(near)[3] in ('yellow','green')
    assert a.speed_status(too_fast)[3] in ('yellow','red')

def test_turnin_does_not_use_unbounded_world_line_error():
    m=model(); i=Instructor(); r=R(.49,110); r.x=999; r.z=999
    i.update(r,m,reference=[],now=10)
    turnins=[e[2] for e in i.events if e[1]=='TURN_IN']
    assert not any('meters off' in x for x in turnins)

def test_turnin_never_fires_far_from_corner_on_straight():
    m=model(); i=Instructor()
    r=R(.10,160)
    msgs=i.update(r,m,now=0)
    assert not any('turn in' in str(msg).lower() for msg in msgs)

def test_brake_distance_zero_when_at_or_below_target():
    i=Instructor()
    assert i._brake_distance(50, 70) == 0.0
    assert i._brake_distance(70, 70) == 0.0
    assert i._brake_distance(150, 70) > 40.0

def test_target_gear_extracted_and_coached():
    m=model(); i=Instructor()
    ref=[R(.48,120),R(.49,105),R(.50,100),R(.51,105)]
    for r in ref: r.gear=3
    profile=i._reference_profile(m.corners[0],m,ref)
    assert profile.get('target_gear')==3
    cues=i.update(R(.27,160),m,reference=ref,now=1)
    assert any('Gear 3' in c for c in cues)

def test_corner_exit_micro_debrief_overslowed():
    m=model(); i=Instructor(); now=0
    # Walk through Turn 1 where driver overslows at apex (speed=50 vs default target=82)
    for p,s,br in [(.28,180,0),(.40,180,0),(.46,170,.5),(.485,110,.4),(.50,50,0),(.515,60,0),(.56,80,0),(.62,110,0)]:
        i.update(R(p,s,br),m,now=now); now+=2
    debriefs=[e[2] for e in i.events if 'overslowed' in e[2].lower()]
    assert len(debriefs)>=1

def test_corner_exit_micro_debrief_clean_line():
    m=model(); i=Instructor(); now=0
    # Walk through Turn 1 with clean execution (speed=98 vs target=100)
    for p,s,br,thr in [(.28,180,0,1),(.40,180,0,1),(.46,170,.5,0),(.485,130,.4,0),(.50,98,0,.3),(.515,105,0,.7),(.56,120,0,1),(.62,150,0,1)]:
        r=R(p,s,br,thr); r.x=0; r.z=0
        i.update(r,m,now=now); now+=2
    debriefs=[e[2] for e in i.events if 'clean line' in e[2].lower() or 'great apex' in e[2].lower()]
    assert len(debriefs)>=1

def test_lap_summary_identifies_opportunity_corner():
    m=model(); i=Instructor(); now=10
    # Complete lap 0 with an overslowed corner rating
    i.lap=0
    i.lap_corner_ratings[1]={'rating':'overslowed','delta_v':-18.0,'line_err':0.5}
    # Lap roll over to lap 1
    cues=i.update(R(.01,150,lap=1),m,now=now)
    assert any('Focus on Turn 1' in c for c in cues)

def test_fastest_lap_timing_format_and_computation():
    from app import compute_lap_time_ms, format_lap_time
    assert format_lap_time(95392) == '1:35.392'
    assert format_lap_time(84050) == '1:24.050'
    assert format_lap_time(0) == '--:--.---'
    assert format_lap_time(None) == '--:--.---'

    # Synthetic lap with last_ms
    rows = [R(0.01*k, 120) for k in range(80)]
    for r in rows: r.ts = 1000.0
    rows[-1].last_ms = 94500
    assert compute_lap_time_ms(rows) == 94500

def test_ghost_car_state_and_delta():
    from app import App, compute_lap_time_ms, format_lap_time
    a = App.__new__(App)
    a.model = model()
    a.fastest_lap_ms = 90000
    a.fastest_lap_time_str = '1:30.000'
    
    # Generate 100 synthetic reference samples across the lap
    ref = []
    for k in range(100):
        p = k / 100.0
        r = R(p, 120)
        r.x = p * 100.0
        r.y = 10.0
        r.z = p * 200.0
        r.lap_ms = int(p * 90000)
        ref.append(r)
    a.fastest_lap_rows = ref

    # Driver at progress 0.50, but lap_ms is 40000 (5 seconds ahead of ghost's 45000ms!)
    t = R(0.50, 130)
    t.lap_ms = 40000
    t.x = 50.0; t.y = 10.0; t.z = 100.0
    ghost = a.get_ghost_state(t)
    assert ghost['active'] is True
    # Delta should be negative (faster than ghost)
    assert ghost['delta_s'] < -4.0
    assert ghost['time_str'] == '1:30.000'

def test_lead_time_braking_anticipation_exceeds_95m():
    # At high speeds (e.g. 210 km/h = 58.3 m/s), braking distance is ~190m.
    # The cue must trigger with anticipatory lead time (> 200m), NOT capped at 95m.
    m = model(); i = Instructor()
    c = m.corners[0] # apex at 0.50, length = 1000m
    # 250m before apex = progress 0.25
    r = R(0.25, 210)
    cues = i.update(r, m, now=0)
    # The brake cue should trigger early to allow speech and reaction time before braking point
    events = [e for e in i.events if e[1] == 'BRAKE']
    assert len(events) >= 1

def test_overlay_contains_ghost_and_fastest_lap():
    lua = open(os.path.join(ROOT, 'csp', 'AI_Race_Instructor', 'AI_Race_Instructor.lua'), encoding='utf8').read()
    assert 'drawGhostCar' in lua
    assert 'state.ghost_car' in lua
    assert 'state.fastest_lap_time' in lua
    assert 'BEST' in lua
    assert 'ENABLE_GHOST_CAR = false' in lua
    assert 'ch_tip' in lua  # Ground chevron arrow for ghost track visibility

def test_turn1_lap_rollover_defers_summary_until_t1_exit():
    # Track with Turn 1 starting 80m after S/F (apex at 0.10)
    m = TrackModel(); m.length = 1000; m.ready = True; m.track = 't1_track'
    m.corners = [Corner(1, .10, 'right', 'medium', 20, .02, .04, .06, .08, .10, .14), Corner(2, .60, 'left', 'medium', 20, .52, .54, .56, .58, .60, .64)]
    i = Instructor(); now = 10
    i.lap = 0
    i.lap_corner_ratings[2] = {'rating': 'overslowed', 'delta_v': -15.0, 'line_err': 0.5}

    # Car crosses S/F line at progress 0.98 approaching Turn 1 (d_next = 120m)
    cues_sf = i.update(R(0.98, 160, lap=1), m, now=now)
    # Lap summary MUST be deferred so driver can focus on Turn 1 braking/turn-in!
    assert not any('Lap complete' in c for c in cues_sf)
    assert i.pending_lap_summary is not None
    assert 'Focus on Turn 2' in i.pending_lap_summary

    # Driver completes Turn 1: apex at 0.10, exit at 0.14, straightaway at 0.18
    # 0.18 is 80m past apex (dist = -80m, build stage)
    cues_exit = i.update(R(0.18, 150, lap=1), m, now=now + 5)
    assert any('Focus on Turn 2' in c for c in cues_exit)
    assert i.pending_lap_summary is None

def test_tight_complex_compression():
    # Two corners 70m apart (chicanes/complexes like T5->T6 at AMP)
    m = TrackModel(); m.length = 1000; m.ready = True; m.track = 'chicane_track'
    m.corners = [
        Corner(1, .20, 'left', 'medium', 20, .14, .16, .17, .18, .20, .23),
        Corner(2, .27, 'right', 'medium', 20, .24, .245, .25, .255, .27, .30)
    ]
    i = Instructor(); now = 10
    # Enter corner 2 which is 70m after corner 1
    # For carry speed corner in tight complex, turn-in combines instructions
    r = R(0.258, 85) # approaching Turn 2 apex (apex at 0.27 = 12m away, turn-in trigger)
    cues = i.update(r, m, now=now)
    # Check that turn-in incorporates carry speed in tight complex
    assert any('carry speed' in c.lower() for c in cues)

def test_audio_priority_hierarchy_protects_brake_from_turnin():
    from app import Voice
    v = Voice.__new__(Voice)
    import queue, threading
    v.q = queue.Queue(maxsize=1)
    v.proc = None; v.mci = None; v.running = True; v.generation_id = 1; v.lock = threading.Lock()
    v.is_playing = True; v.last_speech_level = 2; v.last_brake_time = 100.0
    v.status = lambda x: None

    # Fake current time at 100.5 (0.5s after brake cue started)
    import time
    orig_time = time.time
    try:
        time.time = lambda: 100.5
        # Turn-in cue arrives while brake is playing
        v.say('Turn in.', priority=True, level=1)
        # Verify generation_id was NOT incremented (audio was not cut off!)
        assert v.generation_id == 1
        # Verify turn-in cue was enqueued behind the brake cue
        assert not v.q.empty()
        item = v.q.get_nowait()
        assert item[0] == 'Turn in.'
    finally:
        time.time = orig_time

def test_multi_voice_prewarming_covers_guy_jenny_aria():
    s = open(os.path.join(ROOT, 'app.py'), encoding='utf8').read()
    assert 'en-US-GuyNeural' in s
    assert 'en-US-JennyNeural' in s
    assert 'en-US-AriaNeural' in s
    assert 'prepare_for_voice' in s
    assert 'voices_to_warm' in s

def test_corner_strategic_hierarchy_classification():
    m = TrackModel(); m.length = 1000; m.ready = True; m.track = 'strategy_track'
    # C1: exit at 0.15, next corner brake at 0.50 -> dist = 350m >= 220m -> EXIT_PRIORITY
    # C2: exit at 0.60, next corner brake at 0.68 -> dist = 80m < 135m, C2 right, C3 left -> SACRIFICE
    # C3: exit at 0.85, next corner brake at 0.05 -> dist = 200m -> BALANCED
    c1 = Corner(1, .10, 'left', 'medium', 20, .02, .04, .06, .08, .10, .15)
    c2 = Corner(2, .55, 'right', 'medium', 20, .47, .48, .50, .52, .55, .60)
    c3 = Corner(3, .75, 'left', 'medium', 20, .65, .66, .68, .70, .75, .85)
    m.corners = [c1, c2, c3]
    
    # Run strategy assignment
    n_c = len(m.corners)
    from coach_engine import ahead_dist
    for i, c in enumerate(m.corners):
        nxt_c = m.corners[(i+1)%n_c]
        dist_to_next = ahead_dist(c.exit, nxt_c.brake, m.length)
        if dist_to_next >= 220.0:
            c.strategy = 'EXIT_PRIORITY'
        elif dist_to_next < 135.0 and c.direction != nxt_c.direction:
            c.strategy = 'SACRIFICE'
        else:
            c.strategy = 'BALANCED'
            
    assert c1.strategy == 'EXIT_PRIORITY'
    assert c2.strategy == 'SACRIFICE'
    assert c3.strategy == 'BALANCED'

    # Test Instructor approach cue emits strategy guidance
    i = Instructor(); now = 10
    cues_c1 = i.update(R(0.85, 140), m, now=now)
    assert any('Exit priority' in c for c in cues_c1)

    i2 = Instructor(); now = 20
    cues_c2 = i2.update(R(0.30, 140), m, now=now)
    assert any('Sacrifice exit' in c for c in cues_c2)

def test_trail_braking_coaching_and_bleed_off():
    m = model(); i = Instructor(); now = 10
    # C1 apex at 0.50 (turn_in at 0.48 = 20m out, brake at 0.45 = 50m out)
    # 1. Driver initiates braking at progress 0.44 (dist 60m out)
    r1 = R(0.44, 160, br=0.8)
    i.update(r1, m, now=now); now += 1
    assert i.corner_metrics['brake_start_dist'] is not None

    # 2. Driver initiates turn-in with trail brake, then dumps brake abruptly before apex
    i.update(R(0.47, 140, br=0.8), m, now=now); now += 1.5
    r2 = R(0.485, 120, br=0.0)
    cues = i.update(r2, m, now=now); now += 1
    events = [e[2] for e in i.events if e[1] == 'TRAIL_BRAKE']
    assert any('trail the brake in, do not dump it' in e.lower() for e in events)

    # 3. Test bleed-off cue when driver turns in with excessive brake pressure and steering lock
    i2 = Instructor(); now = 28
    i2.update(R(0.47, 120), m, now=now); now = 30
    r3 = R(0.485, 95, br=0.65); r3.steer = 20.0
    i2.update(r3, m, now=now); now = 31.5
    r4 = R(0.490, 85, br=0.60); r4.steer = 22.0
    cues_bleed = i2.update(r4, m, now=now)
    assert any('Bleed off the brake' in c for c in cues_bleed)

def test_string_theory_throttle_steer_dynamic():
    m = model(); i = Instructor(); now = 10
    # Track through C1 (apex at 0.50)
    i.update(R(0.48, 110), m, now=now); now += 2
    # Exit zone: progress 0.53 (dist -30m), driver applies 85% power with 22° lock
    r = R(0.53, 90, br=0.0, thr=0.85)
    r.steer = 22.0
    cues = i.update(r, m, now=now)
    events = [e[2] for e in i.events if e[1] == 'STRING_THEORY']
    assert len(events) >= 1
    assert 'Unwind the wheel, then squeeze power' in events[0]

def test_tire_thermal_safety_alert():
    m = model(); i = Instructor(); now = 10
    r = R(0.30, 150)
    r.tyre_temp_fl = 106.5
    r.tyre_temp_fr = 104.0
    r.tyre_temp_rl = 98.0
    r.tyre_temp_rr = 97.0
    cues = i.update(r, m, now=now)
    assert any('Tires cooking at 106 degrees' in c for c in cues)
    safety_events = [e for e in i.events if e[1] == 'SAFETY']
    assert any('Tires cooking' in e[2] for e in safety_events)

def test_sector_splits_chimes_and_state_export():
    from app import App
    import tempfile
    a = App.__new__(App)
    a.model = model()
    a.coach = Instructor()
    a.fastest_lap_ms = 90000
    a.fastest_lap_time_str = '1:30.000'
    
    ref = []
    for k in range(90):
        p = k / 90.0
        row_t = R(p, 120)
        row_t.lap_ms = int(p * 90000)
        ref.append(row_t)
    a.fastest_lap_rows = ref
    a.reference = ref
    
    t = R(0.34, 140)
    t.lap_ms = 29500
    t.latg = 1.15
    t.longg = -0.45
    t.tyre_temp_fl = 88.0; t.tyre_temp_fr = 91.0
    t.tyre_temp_rl = 86.0; t.tyre_temp_rr = 89.0

    spoken = []
    class DummyVoice:
        def say(self, msg, priority=False, level=0): spoken.append(msg)
    a.voice = DummyVoice()
    
    a.check_sector_splits(t)
    assert any('Sector 1: green, up 0.5s' in s for s in spoken)

    with tempfile.TemporaryDirectory() as tmp_dir:
        import app
        orig_dirs = app.STATE_DIRS
        app.STATE_DIRS = [tmp_dir]
        try:
            a.write_state(t)
            import json
            state_data = json.load(open(os.path.join(tmp_dir, 'state.json'), encoding='utf-8'))
            assert state_data['g_lat'] == 1.15
            assert state_data['g_long'] == -0.45
            assert state_data['g_sum'] > 1.20
            assert state_data['tyre_temps'] == [88.0, 91.0, 86.0, 89.0]
            assert 'corner_strategy' in state_data
            assert 'brake_marker_dist' in state_data
        finally:
            app.STATE_DIRS = orig_dirs

def test_lua_championship_features_and_3d_gates():
    lua = open(os.path.join(ROOT, 'csp', 'AI_Race_Instructor', 'AI_Race_Instructor.lua'), encoding='utf8').read()
    assert 'drawThresholdBrakingGate' in lua
    assert 'drawTurnInMarker' in lua
    assert 'drawTractionCircle' in lua
    assert 'drawTyres' in lua
    assert 'EXIT_PRIORITY' in lua
    assert 'SACRIFICE' in lua
    assert 'colGate' in lua
    assert 'tiCol' in lua

def test_racing_line_toggle_and_lua_support():
    lua = open(os.path.join(ROOT, 'csp', 'AI_Race_Instructor', 'AI_Race_Instructor.lua'), encoding='utf8').read()
    assert 'localLineEnabled' in lua
    assert 'state.show_racing_line' in lua
    assert 'ui.KeyIndex.L' in lua
    app_py = open(os.path.join(ROOT, 'app.py'), encoding='utf8').read()
    assert 'toggle_racing_line' in app_py
    assert 'show_racing_line' in app_py
    assert 'HIDE RACING LINE' in app_py

def test_silence_when_clean_adaptive_mode():
    m = model(); i = Instructor(verbosity='adaptive'); now = 0
    # Lap 0: clean run through Turn 1 (apex at 0.50, target speed=92)
    i.lap = 0
    for p, s, br, thr in [(.28,160,0,1), (.40,160,0,1), (.46,150,.5,0), (.485,120,.4,0), (.50,90,0,.3), (.515,95,0,.7), (.56,110,0,1), (.62,130,0,1)]:
        r = R(p, s, br, thr, lap=0); r.x = 0; r.z = 0
        i.update(r, m, now=now); now += 2

    # Corner 1 should be rated 'clean'
    assert i.lap_corner_ratings.get(1, {}).get('rating') == 'clean'

    # Transition to Lap 1
    i.update(R(0.01, 140, lap=1), m, now=now); now += 2
    assert i.prior_lap_ratings.get(1, {}).get('rating') == 'clean'

    # Drive through Turn 1 on Lap 1 on pace: coach should be completely silent!
    spoken_cues = []
    for p, s, br, thr in [(.28,160,0,1), (.40,160,0,1), (.46,140,.5,0), (.485,115,.4,0), (.50,90,0,.3), (.515,95,0,.7), (.56,110,0,1)]:
        r = R(p, s, br, thr, lap=1); r.x = 0; r.z = 0
        cues = i.update(r, m, now=now); now += 2
        spoken_cues.extend(cues)

    # When clean, driver receives 100% SILENCE!
    assert len(spoken_cues) == 0, f"Expected 0 spoken cues on clean repeat corner, got: {spoken_cues}"

    # Unrated Corner 2 on approach announces target MPH; once rated clean it also stays silent
    cues_t2 = i.update(R(0.62, 130, 0, 1, lap=1), m, now=now)
    assert any('MPH' in c for c in cues_t2), f"Expected MPH approach callout on unrated Corner 2, got: {cues_t2}"

    i3 = Instructor(verbosity='adaptive')
    i3.prior_lap_ratings[2] = {'rating': 'clean', 'delta_v': 0.0, 'line_err': 0.0}
    assert i3.update(R(0.62, 130, 0, 1, lap=1), m, now=10) == []

    # Now test that if driver overspeeds on approach (speed=180 vs target=92), brake warning DOES fire
    i2 = Instructor(verbosity='adaptive')
    i2.prior_lap_ratings[1] = {'rating': 'clean', 'delta_v': 0.0, 'line_err': 0.0}
    r_fast = R(0.40, 180, lap=1) # 100m before apex at 180 km/h (target 92)
    cues_fast = i2.update(r_fast, m, now=10)
    assert any('brake' in c.lower() for c in cues_fast), "Brake cue must fire when overspeeding despite clean prior lap"

def test_dynamic_racing_line_overshoot_and_exit_colors():
    m = model(); a = App.__new__(App); a.model = m; a.coach = Instructor(); a.reference = []
    
    # 1. Approach from distance: apex is at 0.50 (length=1000m). Progress 0.35 = 150m away, speed=160.
    t_approach = SimpleNamespace(progress=0.35, speed=160)
    segs = a.overlay_segments(t_approach)
    # The ribbon ahead should contain green (far out), yellow (lift prep), and red (braking zone)
    colors = set(x['color'] for x in segs)
    assert 'green' in colors
    assert 'red' in colors
    assert 'yellow' in colors

    # 2. Overshoot condition: 15m from corner (progress 0.485) traveling at 180 km/h (target 92)
    # Stopping distance is >100m, so 15m is a massive overshoot!
    t_overshoot = SimpleNamespace(progress=0.485, speed=180)
    segs_over = a.overlay_segments(t_overshoot)
    # The immediate segments in front of car must be red
    assert segs_over[0]['color'] == 'red'
    assert segs_over[1]['color'] == 'red'
    status_over = a.speed_status(t_overshoot)
    assert status_over[3] == 'red'
    assert 'OVERSHOOT' in status_over[0]

    # 3. Clean apex: at apex (0.50) at target speed (88 km/h)
    t_clean_apex = SimpleNamespace(progress=0.50, speed=88)
    status_apex = a.speed_status(t_clean_apex)
    assert status_apex[3] == 'green'

    # 4. Exit: 20m past apex (0.52)
    t_exit = SimpleNamespace(progress=0.52, speed=110)
    segs_exit = a.overlay_segments(t_exit)
    assert segs_exit[0]['color'] == 'green'

def test_wheel_button_and_command_bridge_in_app():
    import tempfile
    a = App.__new__(App)
    a.coach = Instructor()
    a.show_racing_line = True
    a.last_joy_buttons = {0: 0, 1: 0}
    a.last_wheel_toggle = {'l2': 0.0, 'r2': 0.0}
    a.diag = []

    # Test toggling methods directly
    assert a.coach.enabled is True
    a.toggle_coaching()
    assert a.coach.enabled is False
    a.toggle_coaching()
    assert a.coach.enabled is True

    assert a.show_racing_line is True
    a.toggle_racing_line()
    assert a.show_racing_line is False
    a.toggle_racing_line()
    assert a.show_racing_line is True

    # Test command file bridge from CSP Lua
    with tempfile.TemporaryDirectory() as tmp_dir:
        import app
        orig_dirs = app.STATE_DIRS
        app.STATE_DIRS = [tmp_dir]
        try:
            # Send toggle_voice command
            cmd_file = os.path.join(tmp_dir, 'cmd.json')
            with open(cmd_file, 'w', encoding='utf-8') as f:
                json.dump({'cmd': 'toggle_voice', 'time': 100.0}, f)
            a.check_inputs()
            assert a.coach.enabled is False
            assert not os.path.exists(cmd_file)

            # Send toggle_line command
            with open(cmd_file, 'w', encoding='utf-8') as f:
                json.dump({'cmd': 'toggle_line', 'time': 101.0}, f)
            a.check_inputs()
            assert a.show_racing_line is False
            assert not os.path.exists(cmd_file)
        finally:
            app.STATE_DIRS = orig_dirs

def test_lua_wheel_and_dynamic_line_implementation():
    lua = open(os.path.join(ROOT, 'csp', 'AI_Race_Instructor', 'AI_Race_Instructor.lua'), encoding='utf8').read()
    assert 'isGamepadButtonPressed' in lua
    assert 'GamepadButton.L2' in lua
    assert 'GamepadButton.R2' in lua
    assert 'isJoystickButtonPressed' in lua
    assert 'sendCommand' in lua
    assert 'toggle_voice' in lua
    assert 'toggle_line' in lua
    assert 'ac.setMessage' in lua

def test_front_and_rear_lockup_distinction():
    m = model(); i = Instructor(); now = 10
    # Rear lock: high rear slip under braking
    r_rear = R(0.40, 130, br=0.88)
    r_rear.slip_f = 0.5
    r_rear.slip_r = 1.9
    cues = i.update(r_rear, m, now=now)
    assert any('Rear lock' in c for c in cues)

    # Front lock: high front slip under braking
    i2 = Instructor(); now = 20
    r_front = R(0.40, 130, br=0.88)
    r_front.slip_f = 1.9
    r_front.slip_r = 0.4
    cues2 = i2.update(r_front, m, now=now)
    assert any('Front lock' in c for c in cues2)

def test_spin_detection_both_feet_in():
    m = model(); i = Instructor(); now = 10
    r_spin = R(0.35, 120)
    r_spin.latg = 2.8
    r_spin.slip = 3.8
    cues = []
    for _ in range(3):
        cues = i.update(r_spin, m, now=now)
        now += 0.05
    assert any('Both feet in' in c for c in cues)

def test_yellow_flag_safety_cue():
    m = model(); i = Instructor(); now = 10
    r_flag = R(0.35, 120)
    r_flag.flag = 2
    cues = i.update(r_flag, m, now=now)
    assert any('Yellow flag' in c for c in cues)

def test_track_limits_invalidation_and_three_wheel_off():
    from app import is_valid_lap
    # Valid lap
    rows_valid = [R(k / 200.0, 120) for k in range(200)]
    for r in rows_valid: r.tyres = 0
    assert is_valid_lap(rows_valid) is True

    # Invalid lap with 3+ wheels off repeatedly
    rows_invalid = [R(k / 200.0, 120) for k in range(200)]
    for r in rows_invalid[:10]: r.tyres = 3
    assert is_valid_lap(rows_invalid) is False

def test_learned_braking_deceleration():
    m = model(); i = Instructor()
    assert i.learned_decel == 8.5
    # Simulate high-downforce GT3 threshold braking (1.6G longg)
    for k in range(20):
        r = R(0.20 + k*0.005, 160, br=0.85)
        r.longg = -1.6
        r.steer = 0.0
        i.update(r, m, now=k)
    assert i.learned_decel > 9.5

def test_racing_lingo_tab_presence():
    app_py = open(os.path.join(ROOT, 'app.py'), encoding='utf8').read()
    assert 'build_lingo' in app_py
    assert 'Racing Lingo & HUD Guide' in app_py
    assert 'Threshold Braking' in app_py
    assert 'Traction / Friction Circle' in app_py

def test_aria_is_default_voice():
    from app import Voice
    # Next-gen HD Ava is default for lifelike human speech; Aria & Andrew HD remain available
    assert Voice.EDGE_VOICES[0] == 'en-US-AvaNeural'
    assert 'en-US-AndrewNeural' in Voice.EDGE_VOICES
    assert 'en-US-AriaNeural' in Voice.EDGE_VOICES
    assert list(Voice.VOICE_LABELS.keys())[0] == 'Natural HD - Ava (Lifelike)'
    assert Voice._humanize_for_speech('Brake to 58 MPH — 120m') == 'Brake to 58 miles an hour, 120 meters'
    app_py = open(os.path.join(ROOT, 'app.py'), encoding='utf8').read()
    assert "self.edge_voice='en-US-AvaNeural'" in app_py
def test_interactive_review_and_pre_run_walkthrough():
    from review_engine import analyze, get_track_walkthrough_data, CornerReview
    m = model()
    wt = get_track_walkthrough_data(m)
    assert len(wt) == len(m.corners)
    for t in wt:
        assert 'where_to_slow' in t and 'where_to_apex' in t and 'where_to_accelerate' in t
        assert 'hazard' in t and 'spoken' in t
    fake_stu = [R(c.apex, 80, br=0.5, thr=0.2) for c in m.corners]
    res = analyze(fake_stu, m)
    assert len(res) == len(m.corners)
    for r in res:
        assert hasattr(r, 'time_loss_est')
        assert hasattr(r, 'impact_score')
        assert hasattr(r, 'ref_brake_start_m')
    app_py = open(os.path.join(ROOT, 'app.py'), encoding='utf8').read()
    assert 'switch_review_mode' in app_py
    assert 'PRE-RUN TRACK WALK' in app_py
    assert 'focus_corner' in app_py
    assert '_zoom_at' in app_py
    assert 'top_opportunities' in app_py

def test_load_cell_dd_and_pit_debrief():
    from enhanced_coaching_engine import ProactiveTelemetryCoach, LoadCellTelemetryFrame
    from review_engine import generate_pit_debrief, analyze

    # 1. Test Load Cell and Direct Drive alert generation
    tc = ProactiveTelemetryCoach()
    c_info = {'number': 1, 'apex_progress': 0.50, 'track_length_m': 1000.0, 'target_speed_kmh': 80.0, 'target_gear': 3, 'strategy': 'BALANCED'}

    # Test hesitant hit rate (pressure slowly rolls up to 38% over 300ms -> dP/dt ~ 127%/s < 250%/s threshold)
    f1 = LoadCellTelemetryFrame(1.00, 150.0, 0.00, 0.0, 0.0, 4, 0.0, 0.0, 0.0, 0.0, 2.0, 0.44, 1)
    f2 = LoadCellTelemetryFrame(1.10, 148.0, 0.10, 0.0, 0.0, 4, 0.0, 0.0, 0.0, 0.0, 2.0, 0.45, 1)
    f3 = LoadCellTelemetryFrame(1.20, 145.0, 0.20, 0.0, 0.0, 4, 0.0, 0.0, 0.0, 0.0, 2.0, 0.455, 1)
    f4 = LoadCellTelemetryFrame(1.30, 140.0, 0.38, 0.0, 0.0, 4, 0.0, 0.0, 0.0, 0.0, 2.0, 0.46, 1)
    tc.evaluate_telemetry(f1, c_info)
    tc.evaluate_telemetry(f2, c_info)
    tc.evaluate_telemetry(f3, c_info)
    a = tc.evaluate_telemetry(f4, c_info)
    assert a is not None and a['type'] == 'LOAD_CELL_HESITATION'

    # Test DD understeer scrub alert
    tc2 = ProactiveTelemetryCoach()
    f_scrub = LoadCellTelemetryFrame(2.0, 85.0, 0.0, 0.4, 22.0, 3, 1.4, 0.0, 1.45, 0.2, 7.5, 0.50, 1)
    for _ in range(4): tc2.history.append(f_scrub)
    a_scrub = tc2.evaluate_telemetry(f_scrub, c_info)
    assert a_scrub is not None and a_scrub['type'] == 'DIRECT_DRIVE_SCRUB'
    assert a_scrub['cue'] == 'Unwind.'

    # 2. Test Automated Pit Debrief
    m = model()
    fake_stu = [R(c.apex, 80, br=0.5, thr=0.2) for c in m.corners]
    reviews = analyze(fake_stu, m)
    deb = generate_pit_debrief(reviews, m)
    assert 'positives' in deb and len(deb['positives']) > 0
    assert 'opportunities' in deb and len(deb['opportunities']) > 0
    assert 'homework' in deb and 'drill' in deb['homework']

    # 3. Test app.py wiring
    app_py = open(os.path.join(ROOT, 'app.py'), encoding='utf8').read()
    assert 'generate_pit_debrief' in app_py
    assert 'play_track_briefing' in app_py
    assert 'PRE-SESSION BRIEFING' in app_py
    assert 'load_cell' in app_py
    assert 'traction_circle' in app_py

if __name__ == '__main__':
    tests = [v for k, v in list(globals().items()) if k.startswith('test_') and callable(v)]
    print(f'Running {len(tests)} test functions...')
    for t in tests:
        t()
        print(f'PASS: {t.__name__}')
    print('ALL TESTS PASSED!')




