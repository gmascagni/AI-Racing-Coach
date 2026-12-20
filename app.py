import array, csv, ctypes, hashlib, io, json, math, mmap, os, queue, re, struct, subprocess, threading, time, glob, shutil, tempfile, sys, asyncio, bisect, collections, wave
from dataclasses import dataclass, asdict
from datetime import datetime
from typing import Optional
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from coach_engine import TrackModel, Instructor, circular, clamp, finite, _is_amp_track
from review_engine import analyze as analyze_review, analyze_with_unit, analyze_stint, get_track_walkthrough_data, generate_pit_debrief, generate_track_briefing, CornerReview
from interactive_coach import InteractiveCoachAgent
try:
    from cockpit_server import CockpitWebServer, open_cockpit_window
except Exception:
    CockpitWebServer = None
    open_cockpit_window = None
try:
    from gemini_live_coach import GeminiLiveCoach, is_safe_for_proactive_checkin, match_gemini_voice_for_edge_voice
except Exception:
    GeminiLiveCoach = None
    def is_safe_for_proactive_checkin(*args, **kwargs):
        return False
    def match_gemini_voice_for_edge_voice(*args, **kwargs):
        return 'Aoede'

VERSION='5.9.0'
KMH_TO_MPH=0.621371
BASE=os.path.dirname(os.path.abspath(__file__))
LOGS=os.path.join(BASE,'logs')
os.makedirs(LOGS,exist_ok=True)

def _norm_layout(layout_id):
    s = str(layout_id or '').strip()
    return '' if s.lower() in ('', 'default', 'none', 'nil') else s

def _make_track_key(track, layout=''):
    t = str(track or '').strip()
    lay = _norm_layout(layout)
    return f'{t}__{lay}' if lay else t

def _safe_slug(s):
    return re.sub(r'[^A-Za-z0-9_-]', '_', str(s or ''))

# Enable Per-Monitor High-DPI scaling on Windows so UI renders crisply on 1440p/4K gaming displays
if sys.platform == 'win32':
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

def resolve_state_dirs():
    paths=[]
    seen=set()
    def _add(cand):
        if not cand: return
        norm=os.path.normcase(os.path.normpath(cand))
        if norm not in seen:
            seen.add(norm); paths.append(cand)
    # 1. Official Windows CSIDL_PERSONAL (Documents folder, relocated or local)
    try:
        buf=ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None,5,None,0,buf)==0 and buf.value:
            _add(os.path.join(buf.value,'Assetto Corsa','cfg','extension','state','lua','app','AI_Race_Instructor'))
    except Exception:pass
    
    # 2. USERPROFILE and OneDrive Documents paths
    for base in (os.environ.get('USERPROFILE',''), os.environ.get('OneDrive',''), os.path.expanduser('~')):
        if base:
            _add(os.path.join(base,'Documents','Assetto Corsa','cfg','extension','state','lua','app','AI_Race_Instructor'))
            
    # 3. Dedicated Local AppData storage for app logs & models
    appdata=os.environ.get('LOCALAPPDATA', os.environ.get('APPDATA',''))
    if appdata:
        _add(os.path.join(appdata,'AI_Race_Instructor','state'))
        
    for p in paths:
        try: os.makedirs(p,exist_ok=True)
        except Exception:pass
    return [p for p in paths if os.path.isdir(p)]

STATE_DIRS=resolve_state_dirs()
STATE=STATE_DIRS[0] if STATE_DIRS else os.path.join(os.path.expanduser('~'),'Documents','Assetto Corsa','cfg','extension','state','lua','app','AI_Race_Instructor')

try:
    from ctypes import wintypes
    class JOYINFOEX(ctypes.Structure):
        _fields_ = [
            ('dwSize', wintypes.DWORD), ('dwFlags', wintypes.DWORD),
            ('dwXpos', wintypes.DWORD), ('dwYpos', wintypes.DWORD), ('dwZpos', wintypes.DWORD),
            ('dwRpos', wintypes.DWORD), ('dwUpos', wintypes.DWORD), ('dwVpos', wintypes.DWORD),
            ('dwButtons', wintypes.DWORD), ('dwButtonNumber', wintypes.DWORD),
            ('dwPOV', wintypes.DWORD), ('dwReserved1', wintypes.DWORD), ('dwReserved2', wintypes.DWORD)
        ]
    winmm = ctypes.windll.winmm
except Exception:
    JOYINFOEX = None; winmm = None

class Physics(ctypes.Structure):
    _pack_=4; _fields_=[('packetId',ctypes.c_int32),('gas',ctypes.c_float),('brake',ctypes.c_float),('fuel',ctypes.c_float),('gear',ctypes.c_int32),('rpms',ctypes.c_int32),('steerAngle',ctypes.c_float),('speedKmh',ctypes.c_float),('velocity',ctypes.c_float*3),('accG',ctypes.c_float*3),('wheelSlip',ctypes.c_float*4),('wheelLoad',ctypes.c_float*4),('wheelsPressure',ctypes.c_float*4),('wheelAngularSpeed',ctypes.c_float*4),('tyreWear',ctypes.c_float*4),('tyreDirtyLevel',ctypes.c_float*4),('tyreCoreTemperature',ctypes.c_float*4),('camberRAD',ctypes.c_float*4),('suspensionTravel',ctypes.c_float*4),('drs',ctypes.c_float),('tc',ctypes.c_float),('heading',ctypes.c_float),('pitch',ctypes.c_float),('roll',ctypes.c_float),('cgHeight',ctypes.c_float),('carDamage',ctypes.c_float*5),('numberOfTyresOut',ctypes.c_int32),('pitLimiterOn',ctypes.c_int32),('abs',ctypes.c_float),('kersCharge',ctypes.c_float),('kersInput',ctypes.c_float),('autoShifterOn',ctypes.c_int32),('rideHeight',ctypes.c_float*2),('turboBoost',ctypes.c_float),('ballast',ctypes.c_float),('airDensity',ctypes.c_float),('airTemp',ctypes.c_float),('roadTemp',ctypes.c_float),('localAngularVelocity',ctypes.c_float*3),('finalFF',ctypes.c_float)]
class Graphics(ctypes.Structure):
    _pack_=4; _fields_=[('packetId',ctypes.c_int32),('status',ctypes.c_int32),('session',ctypes.c_int32),('currentTime',ctypes.c_wchar*15),('lastTime',ctypes.c_wchar*15),('bestTime',ctypes.c_wchar*15),('split',ctypes.c_wchar*15),('completedLaps',ctypes.c_int32),('position',ctypes.c_int32),('iCurrentTime',ctypes.c_int32),('iLastTime',ctypes.c_int32),('iBestTime',ctypes.c_int32),('sessionTimeLeft',ctypes.c_float),('distanceTraveled',ctypes.c_float),('isInPit',ctypes.c_int32),('currentSectorIndex',ctypes.c_int32),('lastSectorTime',ctypes.c_int32),('numberOfLaps',ctypes.c_int32),('tyreCompound',ctypes.c_wchar*33),('replayTimeMultiplier',ctypes.c_float),('normalizedCarPosition',ctypes.c_float),('carCoordinates',ctypes.c_float*3),('penaltyTime',ctypes.c_float),('flag',ctypes.c_int32),('idealLineOn',ctypes.c_int32),('isInPitLane',ctypes.c_int32),('surfaceGrip',ctypes.c_float),('mandatoryPitDone',ctypes.c_int32),('windSpeed',ctypes.c_float),('windDirection',ctypes.c_float)]
class Static(ctypes.Structure):
    _pack_=4
    _fields_=[
        ('_smVersion',ctypes.c_wchar*15),
        ('_acVersion',ctypes.c_wchar*15),
        ('numberOfSessions',ctypes.c_int32),
        ('numCars',ctypes.c_int32),
        ('carModel',ctypes.c_wchar*33),
        ('track',ctypes.c_wchar*33),
        ('playerName',ctypes.c_wchar*33),
        ('playerSurname',ctypes.c_wchar*33),
        ('playerNick',ctypes.c_wchar*33),
        ('sectorCount',ctypes.c_int32),
        ('maxTorque',ctypes.c_float),
        ('maxPower',ctypes.c_float),
        ('maxRpm',ctypes.c_int32),
        ('maxFuel',ctypes.c_float),
        ('suspensionMaxTravel',ctypes.c_float*4),
        ('tyreRadius',ctypes.c_float*4),
        ('maxTurboBoost',ctypes.c_float),
        ('airTemp',ctypes.c_float),
        ('roadTemp',ctypes.c_float),
        ('penaltiesEnabled',ctypes.c_int32),
        ('aidFuelRate',ctypes.c_float),
        ('aidTireRate',ctypes.c_float),
        ('aidMechanicalDamage',ctypes.c_float),
        ('aidAllowTyreBlankets',ctypes.c_int32),
        ('aidStability',ctypes.c_float),
        ('aidAutoClutch',ctypes.c_int32),
        ('aidAutoBlip',ctypes.c_int32),
        ('hasDRS',ctypes.c_int32),
        ('hasERS',ctypes.c_int32),
        ('hasKERS',ctypes.c_int32),
        ('kersMaxJ',ctypes.c_float),
        ('engineBrakeSettingsCount',ctypes.c_int32),
        ('ersPowerControllerCount',ctypes.c_int32),
        ('trackSPlineLength',ctypes.c_float),
        ('trackConfiguration',ctypes.c_wchar*33),
        ('ersMaxJ',ctypes.c_float),
        ('isTimedRace',ctypes.c_int32),
        ('hasExtraLap',ctypes.c_int32),
        ('carSkin',ctypes.c_wchar*33),
        ('reversedGridPositions',ctypes.c_int32),
        ('PitWindowStart',ctypes.c_int32),
        ('PitWindowEnd',ctypes.c_int32),
    ]
@dataclass
class T:
    ts:float; speed:float; throttle:float; brake:float; steer:float; gear:int; rpm:int; latg:float; longg:float; slip:float; tyres:int; progress:float; lap:int; lap_ms:int; last_ms:int; best_ms:int; x:float; y:float; z:float; track:str; car:str
    tyre_temp_fl:float=0.0; tyre_temp_fr:float=0.0; tyre_temp_rl:float=0.0; tyre_temp_rr:float=0.0; sector:int=0
    slip_f:float=0.0; slip_r:float=0.0; flag:int=0
    status:int=2; is_in_pit:int=0; is_in_pit_lane:int=0
    abs_active:float=0.0; tc_active:float=0.0; pit_limiter:int=0; tyre_compound:str=''; layout:str=''; final_ff:float=0.0

def row(r):
    def g(*keys,d=0):
        for k in keys:
            if k in r and r[k] not in ('',None): return r[k]
        return d
    s_f=float(g('slip_f',d=g('wheel_slip','slip',d=0.0)))
    s_r=float(g('slip_r',d=g('wheel_slip','slip',d=0.0)))
    flg=int(float(g('flag',d=0)))
    st=int(float(g('status',d=2)))
    in_pit=int(float(g('is_in_pit','isInPit',d=0)))
    in_pitlane=int(float(g('is_in_pit_lane','isInPitLane',d=0)))
    abs_act=float(g('abs_active','abs',d=0.0))
    tc_act=float(g('tc_active','tc',d=0.0))
    pit_lim=int(float(g('pit_limiter','pitLimiterOn',d=0)))
    compound=str(g('tyre_compound','tyreCompound',d=''))
    lay=_norm_layout(g('layout',d=''))
    ff_val=float(g('final_ff','finalFF',d=0.0))
    return T(float(g('ts')),float(g('speed_kmh','speed')),float(g('throttle','gas')),float(g('brake')),float(g('steer','steer_angle')),int(float(g('gear'))),int(float(g('rpm','rpms'))),float(g('acc_lat','latg')),float(g('acc_long','longg')),float(g('wheel_slip','slip')),int(float(g('tyres_out','tyres'))),float(g('progress')),int(float(g('lap'))),int(float(g('lap_time_ms','lap_ms'))),int(float(g('last_lap_ms','last_ms'))),int(float(g('best_lap_ms','best_ms'))),float(g('x')),float(g('y')),float(g('z')),str(g('track',d='')),str(g('car',d='')),float(g('tyre_temp_fl',d=0.0)),float(g('tyre_temp_fr',d=0.0)),float(g('tyre_temp_rl',d=0.0)),float(g('tyre_temp_rr',d=0.0)),int(float(g('sector',d=0))),s_f,s_r,flg,st,in_pit,in_pitlane,abs_act,tc_act,pit_lim,compound,lay,ff_val)

def load_csv(path):
    with open(path,encoding='utf-8-sig',newline='') as f:return [row(r) for r in csv.DictReader(f)]

def save_csv(path,rows):
    if not rows:return
    with open(path,'w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=list(asdict(rows[0]).keys()));w.writeheader();w.writerows(asdict(x) for x in rows)

def coverage(rows):
    if not rows: return 0.0
    ps=sorted({max(0.,min(1.,r.progress)) for r in rows if finite(getattr(r,'progress',None))})
    if len(ps)<2:return 0.
    gaps=[ps[i+1]-ps[i] for i in range(len(ps)-1)]+[ps[0]+1-ps[-1]]
    return 1-max(gaps)

def compute_off_track_stats(rows):
    """Computes time and distance with 3+ wheels off track, rate-independent."""
    if not rows or len(rows)<2: return 0.0, 0.0
    off_time = 0.0
    off_dist = 0.0
    for i in range(1, len(rows)):
        r = rows[i]
        if getattr(r, 'tyres', 0) >= 3:
            prev_ts = getattr(rows[i-1], 'ts', None)
            curr_ts = getattr(r, 'ts', None)
            if prev_ts is not None and curr_ts is not None:
                dt = max(0.0, min(1.0, curr_ts - prev_ts))
            else:
                dt = 0.05  # fallback ~20 Hz
            speed_mps = getattr(r, 'speed', 0.0) / 3.6
            off_time += dt
            off_dist += speed_mps * dt
    return round(off_time, 3), round(off_dist, 1)

def is_valid_lap(rows):
    """Rate-independent validation: coverage >= 0.95, off-track time <= 0.40s, kart-to-F1 speeds."""
    if not rows or len(rows)<120: return False
    cov = coverage(rows)
    if cov < 0.95: return False
    off_time, off_dist = compute_off_track_stats(rows)
    if off_time > 0.40 or off_dist > 15.0: return False
    avg_speed = sum(getattr(r, 'speed', 0.0) for r in rows) / len(rows)
    max_speed = max((getattr(r, 'speed', 0.0) for r in rows), default=0.0)
    if avg_speed < 25.0 or max_speed < 45.0: return False
    lap_ms = compute_lap_time_ms(rows)
    if lap_ms is not None and lap_ms < 10000: return False
    return True

def compute_lap_time_ms(rows):
    """Authoritative lap timing guarding against multi-frame stale iLastTime/iCurrentTime carryover."""
    if not rows or len(rows) < 50:
        return None
    n = len(rows)
    # Sample stable prior-lap iLastTime from the middle third (rows[:5] may still hold Lap N-2).
    mid_last = 0
    for r in rows[n // 3:(2 * n) // 3]:
        v = getattr(r, 'last_ms', 0)
        if v and v > 0:
            mid_last = int(v)
            break
    if mid_last <= 0:
        for r in rows[:5]:
            v = getattr(r, 'last_ms', 0)
            if v and v > 0:
                mid_last = int(v)
                break
    # Skip initial carryover frames of prior lap's iCurrentTime at lap start.
    skip = min(20, n // 4)
    tail_lap_ms = max((getattr(r, 'lap_ms', 0) for r in rows[skip:]), default=0)
    if tail_lap_ms <= 10000:
        tail_lap_ms = max((getattr(r, 'lap_ms', 0) for r in rows), default=0)
    # Prefer freshly updated AC last_ms in tail when it differs from mid_last and agrees with tail_lap_ms.
    for r in reversed(rows[-15:]):
        val = getattr(r, 'last_ms', 0)
        if val and val > 10000 and (mid_last <= 0 or int(val) != mid_last):
            if tail_lap_ms <= 10000 or abs(int(val) - tail_lap_ms) <= max(5000, int(tail_lap_ms * 0.15)):
                return int(val)
    if tail_lap_ms > 10000:
        return int(tail_lap_ms)
    return None

def generate_lap_metadata(rows, csv_path='', layout='', override_last_ms=None):
    """Generates JSON metadata sidecar for a lap file."""
    cov = round(coverage(rows), 4)
    off_time, off_dist = compute_off_track_stats(rows)
    avg_spd = round(sum(getattr(r, 'speed', 0.0) for r in rows) / max(1, len(rows)), 1)
    max_spd = round(max((getattr(r, 'speed', 0.0) for r in rows), default=0.0), 1)
    lap_ms = int(override_last_ms) if (override_last_ms and override_last_ms > 10000) else compute_lap_time_ms(rows)
    is_part = '_partial' in (csv_path or '').lower()
    valid = (not is_part) and is_valid_lap(rows)
    track = rows[0].track if rows and hasattr(rows[0], 'track') else ''
    car = rows[0].car if rows and hasattr(rows[0], 'car') else ''
    lay = _norm_layout(layout or (getattr(rows[0], 'layout', '') if rows else ''))
    return {
        'lap_time_ms': lap_ms,
        'lap_time_str': format_lap_time(lap_ms) if lap_ms else '--:--.---',
        'valid': bool(valid),
        'coverage': cov,
        'off_track_time_s': off_time,
        'off_track_dist_m': off_dist,
        'is_partial': bool(is_part),
        'avg_speed_kmh': avg_spd,
        'max_speed_kmh': max_spd,
        'car': car,
        'track': track,
        'layout': lay,
        'track_key': _make_track_key(track, lay),
        'samples': len(rows),
        'app_version': VERSION
    }

def format_lap_time(ms):
    if not ms or ms<=0 or ms==float('inf'): return '--:--.---'
    sec=ms/1000.0
    m=int(sec//60); s=sec%60
    return f'{m}:{s:06.3f}'

def play_split_chime(is_green):
    def _beep():
        try:
            import winsound
            if is_green:
                winsound.Beep(1046, 75)
                winsound.Beep(1318, 95)
            else:
                winsound.Beep(440, 115)
        except Exception:pass
    threading.Thread(target=_beep, daemon=True).start()


class BrakeTonePlayer:
    """Zero-latency 3-2-1 rhythmic WAV countdown pips for braking repeatability."""

    def __init__(self):
        self._wavs = {
            3: self._synth_wav(620.0, 48, 0.32),
            2: self._synth_wav(784.0, 48, 0.36),
            1: self._synth_wav(1046.0, 78, 0.44),
        }
        self._last_key = None
        self._fired_steps = set()

    @staticmethod
    def _synth_wav(freq_hz: float, dur_ms: int, volume: float) -> bytes:
        sr = 22050
        n = max(64, int(sr * dur_ms / 1000))
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            frames = bytearray()
            for i in range(n):
                env = 0.5 * (1.0 - math.cos(2.0 * math.pi * i / max(1, n - 1)))
                val = int(max(-32767, min(32767, 32767.0 * volume * env * math.sin(2.0 * math.pi * freq_hz * i / sr))))
                frames.extend(struct.pack('<h', val))
            wf.writeframes(bytes(frames))
        return buf.getvalue()

    def _play_step(self, step: int):
        data = self._wavs.get(step)
        if not data or sys.platform != 'win32':
            return
        try:
            import winsound
            winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_ASYNC)
        except Exception:
            pass

    def reset(self):
        self._last_key = None
        self._fired_steps.clear()

    def update(self, lap: int, corner_no: Optional[int], tte_s: Optional[float], brake_pressure: float = 0.0, voice_busy: bool = False) -> Optional[int]:
        if corner_no is None or tte_s is None:
            return None
        key = (int(lap), int(corner_no))
        if key != self._last_key:
            self._last_key = key
            self._fired_steps.clear()
        if brake_pressure >= 0.18 or tte_s < -0.18:
            return None
        if voice_busy:
            return None
        step = None
        if tte_s <= 0.12 and 1 not in self._fired_steps:
            step = 1
        elif 0.12 < tte_s <= 0.65 and 2 not in self._fired_steps:
            step = 2
        elif 0.65 < tte_s <= 1.25 and 3 not in self._fired_steps:
            step = 3
        if step is not None:
            self._fired_steps.add(step)
            self._play_step(step)
        return step

class AC:
    def __init__(self):self.maps={};self.p=self.g=self.s=None;self.last_spline_length=0.0
    def connect(self):
        self.close()
        try:
            for n,typ,tag in [('p',Physics,'acpmf_physics'),('g',Graphics,'acpmf_graphics'),('s',Static,'acpmf_static')]:
                m=mmap.mmap(-1,ctypes.sizeof(typ),tagname=tag);self.maps[n]=m;setattr(self,n,typ.from_buffer(m))
            return True
        except Exception:self.close();return False
    def read_car_spec(self):
        if self.s is None and not self.connect(): return {}
        try:
            s, g = self.s, self.g
            car = str(s.carModel).split('\x00')[0].strip() if s else ''
            comp = str(g.tyreCompound).split('\x00')[0].strip() if g else ''
            tr = [float(v) for v in s.tyreRadius] if s and getattr(s, 'tyreRadius', None) else [0.3, 0.3, 0.3, 0.3]
            lay = _norm_layout(str(getattr(s, 'trackConfiguration', '') or '').split('\x00')[0].strip()) if s else ''
            sp_len = float(getattr(s, 'trackSPlineLength', 0.0) or 0.0) if s else 0.0
            if sp_len > 50.0:
                self.last_spline_length = sp_len
            return {
                'car_id': car,
                'layout': lay,
                'track_length_m': sp_len,
                'max_power': float(getattr(s, 'maxPower', 0.0) or 0.0),
                'max_torque': float(getattr(s, 'maxTorque', 0.0) or 0.0),
                'max_rpm': int(getattr(s, 'maxRpm', 0) or 0),
                'max_turbo_boost': float(getattr(s, 'maxTurboBoost', 0.0) or 0.0),
                'tyre_radius': tr,
                'tyre_compound': comp,
                'sector_count': int(getattr(s, 'sectorCount', 3) or 3),
                'surface_grip': float(getattr(g, 'surfaceGrip', 1.0) or 1.0) if g else 1.0,
            }
        except Exception:
            return {}
    def sample(self):
        if self.p is None and not self.connect():return None
        try:
            p,g,s=self.p,self.g,self.s
            track=str(s.track).split('\x00')[0].strip(); car=str(s.carModel).split('\x00')[0].strip()
            layout=_norm_layout(str(getattr(s,'trackConfiguration','') or '').split('\x00')[0].strip())
            sp_len=float(getattr(s,'trackSPlineLength',0.0) or 0.0)
            if sp_len > 50.0:
                self.last_spline_length = sp_len
            t_fl=float(p.tyreCoreTemperature[0]); t_fr=float(p.tyreCoreTemperature[1]); t_rl=float(p.tyreCoreTemperature[2]); t_rr=float(p.tyreCoreTemperature[3])
            slip_f=(abs(float(p.wheelSlip[0]))+abs(float(p.wheelSlip[1])))/2.0
            slip_r=(abs(float(p.wheelSlip[2]))+abs(float(p.wheelSlip[3])))/2.0
            sec_idx=int(getattr(g,'currentSectorIndex',0))
            curr_flag=int(getattr(g,'flag',0))
            ac_status=int(getattr(g,'status',2))
            is_in_pit=int(getattr(g,'isInPit',0))
            is_in_pit_lane=int(getattr(g,'isInPitLane',0))
            abs_act=float(getattr(p,'abs',0.0) or 0.0)
            tc_act=float(getattr(p,'tc',0.0) or 0.0)
            pit_lim=int(getattr(p,'pitLimiterOn',0) or 0)
            comp=str(getattr(g,'tyreCompound','')).split('\x00')[0].strip()
            final_ff=float(getattr(p,'finalFF',0.0) or 0.0)
            raw_gear=int(getattr(p,'gear',1) or 1)
            norm_gear=-1 if raw_gear<=0 else (raw_gear-1)
            return T(time.time(),float(p.speedKmh),max(0,min(1,float(p.gas))),max(0,min(1,float(p.brake))),float(p.steerAngle),norm_gear,int(p.rpms),float(p.accG[0]),float(p.accG[2]),sum(abs(v) for v in p.wheelSlip)/4,int(p.numberOfTyresOut),max(0,min(1,float(g.normalizedCarPosition))),int(g.completedLaps),int(g.iCurrentTime),int(g.iLastTime),int(g.iBestTime),float(g.carCoordinates[0]),float(g.carCoordinates[1]),float(g.carCoordinates[2]),track,car,t_fl,t_fr,t_rl,t_rr,sec_idx,slip_f,slip_r,curr_flag,ac_status,is_in_pit,is_in_pit_lane,abs_act,tc_act,pit_lim,comp,layout,final_ff)
        except Exception:self.close();return None
    def close(self):
        self.p=self.g=self.s=None
        for m in self.maps.values():
            try:m.close()
            except:pass
        self.maps={}

@dataclass
class StructuredCue:
    text: str
    id: str = ''
    priority: int = 1
    ttl_ms: float = 2500.0
    created_at: float = 0.0
    trigger_progress: Optional[float] = None
    interruptible: bool = True
    min_gap_ms: float = 400.0
    action_progress: Optional[float] = None
    track_length_m: Optional[float] = None
    is_closed: bool = True

    def __post_init__(self):
        if self.created_at == 0.0:
            self.created_at = time.time()

    def is_expired(self, current_time: float = None, current_progress: float = None,
                   track_length_m: float = None, is_closed: bool = None) -> bool:
        t = current_time if current_time is not None else time.time()
        if (t - self.created_at) * 1000.0 > self.ttl_ms:
            return True
        ref_p = self.action_progress if self.action_progress is not None else self.trigger_progress
        if current_progress is not None and ref_p is not None:
            closed = self.is_closed if is_closed is None else bool(is_closed)
            L = track_length_m if track_length_m is not None else self.track_length_m
            dp = ((current_progress - ref_p) % 1.0) if closed else (current_progress - ref_p)
            if L is not None and L > 0.0:
                past_m = dp * L
                max_past_m = max(22.0, min(65.0, L * 0.035))
                if past_m > max_past_m and dp < 0.50:
                    return True
            else:
                if 0.035 < dp < 0.50:
                    return True
        return False

if sys.platform == 'win32':
    try:
        from ctypes import wintypes as _wt
        class _WAVEFORMATEX(ctypes.Structure):
            _pack_ = 1
            _fields_ = [
                ('wFormatTag', _wt.WORD), ('nChannels', _wt.WORD), ('nSamplesPerSec', _wt.DWORD),
                ('nAvgBytesPerSec', _wt.DWORD), ('nBlockAlign', _wt.WORD),
                ('wBitsPerSample', _wt.WORD), ('cbSize', _wt.WORD)
            ]
        class _MPEGLAYER3WAVEFORMAT(ctypes.Structure):
            _pack_ = 1
            _fields_ = [
                ('wfx', _WAVEFORMATEX), ('wID', _wt.WORD), ('fdwFlags', _wt.DWORD),
                ('nBlockSize', _wt.WORD), ('nFramesPerBlock', _wt.WORD), ('nCodecDelay', _wt.WORD)
            ]
        class _ACMSTREAMHEADER(ctypes.Structure):
            _fields_ = [
                ('cbStruct', _wt.DWORD), ('fdwStatus', _wt.DWORD), ('dwUser', ctypes.c_size_t),
                ('pbSrc', ctypes.POINTER(ctypes.c_ubyte)), ('cbSrcLength', _wt.DWORD), ('cbSrcLengthUsed', _wt.DWORD),
                ('dwSrcUser', ctypes.c_size_t), ('pbDst', ctypes.POINTER(ctypes.c_ubyte)), ('cbDstLength', _wt.DWORD),
                ('cbDstLengthUsed', _wt.DWORD), ('dwDstUser', ctypes.c_size_t), ('dwReservedDriver', ctypes.c_size_t * 15)
            ]
        class _WAVEHDR(ctypes.Structure):
            _fields_ = [
                ('lpData', ctypes.c_void_p), ('dwBufferLength', _wt.DWORD), ('dwBytesRecorded', _wt.DWORD),
                ('dwUser', ctypes.c_size_t), ('dwFlags', _wt.DWORD), ('dwLoops', _wt.DWORD),
                ('lpNext', ctypes.c_void_p), ('reserved', ctypes.c_size_t)
            ]
        _k32 = ctypes.windll.kernel32
        _k32.CreateEventW.argtypes = [ctypes.c_void_p, _wt.BOOL, _wt.BOOL, _wt.LPCWSTR]
        _k32.CreateEventW.restype = ctypes.c_void_p
        _k32.SetEvent.argtypes = [ctypes.c_void_p]; _k32.SetEvent.restype = _wt.BOOL
        _k32.ResetEvent.argtypes = [ctypes.c_void_p]; _k32.ResetEvent.restype = _wt.BOOL
        _k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, _wt.DWORD]; _k32.WaitForSingleObject.restype = _wt.DWORD
        _k32.CloseHandle.argtypes = [ctypes.c_void_p]; _k32.CloseHandle.restype = _wt.BOOL

        _winmm_wave = ctypes.windll.winmm
        _winmm_wave.waveOutOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), _wt.UINT, ctypes.POINTER(_WAVEFORMATEX), ctypes.c_size_t, ctypes.c_size_t, _wt.DWORD]
        _winmm_wave.waveOutOpen.restype = _wt.UINT
        _winmm_wave.waveOutPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), _wt.UINT]
        _winmm_wave.waveOutPrepareHeader.restype = _wt.UINT
        _winmm_wave.waveOutWrite.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), _wt.UINT]
        _winmm_wave.waveOutWrite.restype = _wt.UINT
        _winmm_wave.waveOutReset.argtypes = [ctypes.c_void_p]; _winmm_wave.waveOutReset.restype = _wt.UINT
        _winmm_wave.waveOutUnprepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), _wt.UINT]
        _winmm_wave.waveOutUnprepareHeader.restype = _wt.UINT
        _winmm_wave.waveOutClose.argtypes = [ctypes.c_void_p]; _winmm_wave.waveOutClose.restype = _wt.UINT

        _msacm32 = ctypes.windll.msacm32
        _msacm32.acmStreamOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.POINTER(_MPEGLAYER3WAVEFORMAT), ctypes.POINTER(_WAVEFORMATEX), ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t, _wt.DWORD]
        _msacm32.acmStreamOpen.restype = _wt.UINT
        _msacm32.acmStreamSize.argtypes = [ctypes.c_void_p, _wt.DWORD, ctypes.POINTER(_wt.DWORD), _wt.DWORD]
        _msacm32.acmStreamSize.restype = _wt.UINT
        _msacm32.acmStreamPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ACMSTREAMHEADER), _wt.DWORD]
        _msacm32.acmStreamPrepareHeader.restype = _wt.UINT
        _msacm32.acmStreamConvert.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ACMSTREAMHEADER), _wt.DWORD]
        _msacm32.acmStreamConvert.restype = _wt.UINT
        _msacm32.acmStreamUnprepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ACMSTREAMHEADER), _wt.DWORD]
        _msacm32.acmStreamUnprepareHeader.restype = _wt.UINT
        _msacm32.acmStreamClose.argtypes = [ctypes.c_void_p, _wt.DWORD]
        _msacm32.acmStreamClose.restype = _wt.UINT
        _WIN32_WAVEOUT_OK = True
    except Exception:
        _WIN32_WAVEOUT_OK = False
else:
    _WIN32_WAVEOUT_OK = False


def _strip_id3_and_parse_mp3(data: bytes):
    """Strip ID3v2/ID3v1 tags and parse first MPEG audio frame header."""
    if not data or len(data) < 8:
        return b'', 24000, 1, 48000, 144
    start = 0
    if data[:3] == b'ID3' and len(data) >= 10:
        sz = ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) | ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
        start = min(len(data), 10 + sz + (10 if (data[5] & 0x10) else 0))
    end = len(data)
    if end - start > 128 and data[end - 128:end - 125] == b'TAG':
        end -= 128
    # Find first MPEG sync
    pos = start
    while pos + 4 <= end:
        if data[pos] == 0xFF and (data[pos + 1] & 0xE0) == 0xE0 and ((data[pos + 1] >> 1) & 3) != 0:
            break
        pos += 1
    if pos + 4 > end:
        return b'', 24000, 1, 48000, 144
    body = data[pos:end]
    b1, b2, b3 = body[1], body[2], body[3]
    ver = (b1 >> 3) & 3  # 3=MPEG1, 2=MPEG2, 0=MPEG2.5
    sr_idx = (b2 >> 2) & 3
    sr = {3: [44100, 48000, 32000, 44100], 2: [22050, 24000, 16000, 24000], 0: [11025, 12000, 8000, 12000]}.get(ver, [24000, 24000, 24000, 24000])[sr_idx]
    br_idx = (b2 >> 4) & 0xF
    if ver == 3:
        br_tab = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
    else:
        br_tab = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0]
    br = (br_tab[br_idx] or 48) * 1000
    ch = 1 if ((b3 >> 6) & 3) == 3 else 2
    blk = max(1, ((72 if ver != 3 else 144) * br) // max(1, sr))
    return body, sr, ch, br, blk


def scale_pcm16_with_limiter(pcm_bytes: bytes, gain: float, normalize_peak: bool = False) -> bytes:
    """Scale signed 16-bit PCM audio with soft-knee tanh limiting so boosts >1.0 stay punchy without harsh clipping."""
    if not pcm_bytes:
        return pcm_bytes
    g = max(0.0, min(2.5, float(1.0 if gain is None else gain)))
    if g <= 0.005:
        n_b = len(pcm_bytes) - (len(pcm_bytes) % 2)
        return b'\x00' * max(0, n_b)
    if not normalize_peak and abs(g - 1.0) < 1e-3:
        return pcm_bytes
    try:
        import numpy as _np
        samples = _np.frombuffer(pcm_bytes, dtype=_np.int16).astype(_np.float32)
        if samples.size == 0:
            return pcm_bytes
        norm_boost = 1.0
        if normalize_peak:
            peak = float(_np.max(_np.abs(samples)))
            if 250.0 < peak < 18000.0:
                norm_boost = min(1.45, 22000.0 / peak)
        eff_g = min(2.6, g * norm_boost)
        norm = samples / 32767.0
        scaled = norm * eff_g
        over = _np.abs(scaled) > 0.85
        if _np.any(over):
            sign = _np.sign(scaled[over])
            excess = (_np.abs(scaled[over]) - 0.85) / 0.15
            scaled[over] = sign * (0.85 + 0.14 * _np.tanh(excess))
        out = _np.clip(_np.round(scaled * 32767.0), -32767.0, 32767.0).astype(_np.int16)
        return out.tobytes()
    except Exception:
        arr = array.array('h')
        n_bytes = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if n_bytes <= 0:
            return pcm_bytes
        arr.frombytes(pcm_bytes[:n_bytes])
        norm_boost = 1.0
        if normalize_peak and arr:
            peak = max(abs(x) for x in arr)
            if 250 < peak < 18000:
                norm_boost = min(1.45, 22000.0 / float(peak))
        eff_g = min(2.6, g * norm_boost)
        for i, s in enumerate(arr):
            v = (s / 32767.0) * eff_g
            if abs(v) > 0.85:
                sign = 1.0 if v >= 0 else -1.0
                v = sign * (0.85 + 0.14 * math.tanh((abs(v) - 0.85) / 0.15))
            arr[i] = max(-32767, min(32767, int(round(v * 32767.0))))
        return arr.tobytes()


class Voice:
    """Microsoft Edge Neural TTS with next-gen HD Multilingual voices and Windows SAPI fallback."""
    EDGE_VOICES=[
        'en-US-AvaNeural',
        'en-US-AndrewNeural',
        'en-US-BrianNeural',
        'en-US-EmmaNeural',
        'en-US-AriaNeural',
        'en-US-GuyNeural',
        'en-US-JennyNeural',
        'en-US-ChristopherNeural',
        'en-GB-RyanNeural',
    ]
    VOICE_LABELS={
        'Natural HD - Ava (Lifelike)': 'en-US-AvaNeural',
        'Natural HD - Andrew (Race Engineer)': 'en-US-AndrewNeural',
        'Natural HD - Brian (Track Coach)': 'en-US-BrianNeural',
        'Natural HD - Emma (Studio)': 'en-US-EmmaNeural',
        'Natural Neural - Aria': 'en-US-AriaNeural',
        'Natural Neural - Guy': 'en-US-GuyNeural',
        'Natural Neural - Jenny': 'en-US-JennyNeural',
        'Natural Neural - Christopher (Deep Coach)': 'en-US-ChristopherNeural',
        'Natural Neural - Ryan (UK Race Engineer)': 'en-GB-RyanNeural',
    }
    def __init__(self,on_complete=None,on_status=None,progress_fn=None,gain_fn=None):
        self.q=queue.Queue(maxsize=1); self.proc=None; self.mci=None; self.running=True; self.on_complete=on_complete; self.on_status=on_status; self.progress_fn=progress_fn; self.gain_fn=gain_fn; self.generation_id=0; self.lock=threading.Lock()
        self.edge_voice='en-US-AvaNeural'; self.mode='Windows voice'; self.install_attempted=False; self.last_error=''; self.cache_dir=os.path.join(LOGS,'tts_cache'); os.makedirs(self.cache_dir,exist_ok=True); self.prep_inflight=set(); self.prep_q=queue.Queue()
        self.is_playing=False
        self._busy_until_ts = 0.0
        self.on_will_speak = None
        self.ai_is_speaking_fn = None
        self.last_brake_time=0.0; self.last_speech_level=0
        self.prep_gen = 0
        self._wave_lock = threading.Lock()
        self._active_waveout = None
        self._active_wave_event = None
        self._pcm_cache = collections.OrderedDict()
        self._pcm_cache_bytes = 0
        self._pcm_cache_max_bytes = 20 * 1024 * 1024
        self._dur_cache = {}
        self._mp3_est_cache = {}
        self._async_loop = None
        self._async_thread = None
        self.clean_cache()
        self.ensure_edge_tts()
        if self.edge_available():
            self.mode='Natural Neural (Edge TTS)'
            self._start_async_loop()
        self.thread=threading.Thread(target=self.run,daemon=True,name='VoicePlayback'); self.thread.start()
        self.prep_thread=threading.Thread(target=self._prep_worker,daemon=True,name='VoicePrep-1'); self.prep_thread.start()
        self._prep_threads=[self.prep_thread]
        for idx in range(2, 4):
            t = threading.Thread(target=self._prep_worker, daemon=True, name=f'VoicePrep-{idx}')
            t.start()
            self._prep_threads.append(t)

    def _start_async_loop(self):
        if self._async_thread and self._async_thread.is_alive():
            return
        ready = threading.Event()
        def _loop_runner():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._async_loop = loop
            ready.set()
            try:
                loop.run_forever()
            finally:
                try:
                    loop.close()
                except Exception:
                    pass
                self._async_loop = None
        self._async_thread = threading.Thread(target=_loop_runner, daemon=True, name='EdgeTTSLoop')
        self._async_thread.start()
        ready.wait(timeout=1.5)

    def clean_cache(self):
        """Purge 0-byte or corrupted files and enforce a 200 MB LRU cache cap."""
        try:
            files=glob.glob(os.path.join(self.cache_dir,'*.mp3'))
            # Purge orphaned temp files and zero-byte MP3s
            for tmpf in glob.glob(os.path.join(self.cache_dir,'*.tmp*')):
                try: os.remove(tmpf)
                except Exception: pass
            for f in files:
                try:
                    if os.path.getsize(f)==0: os.remove(f)
                except Exception:pass
            valid_files=[f for f in glob.glob(os.path.join(self.cache_dir,'*.mp3')) if os.path.isfile(f)]
            total=sum(os.path.getsize(f) for f in valid_files)
            if total > 200*1024*1024:
                valid_files.sort(key=lambda x: os.path.getmtime(x))
                for f in valid_files:
                    try:
                        sz=os.path.getsize(f)
                        os.remove(f)
                        total-=sz
                        if total <= 160*1024*1024: break
                    except Exception:pass
        except Exception:pass

    @staticmethod
    def edge_available():
        try:
            import edge_tts
            return True
        except Exception:
            return False

    def status(self,text):
        self.last_error=text if text.startswith('ERROR') else self.last_error
        if self.on_status:
            try:self.on_status(text)
            except Exception:pass

    def ensure_edge_tts(self):
        if self.edge_available():
            self.status('Edge Neural TTS ready')
            return True
        self.status('Offline mode: Using Windows SAPI voice engine (edge-tts package not detected)')
        return False

    def voices(self):
        vals=[]
        if self.edge_available(): vals += list(self.VOICE_LABELS.keys())
        vals += ['Windows default voice']
        return vals

    def set_voice(self,name):
        if name in self.VOICE_LABELS and self.edge_available():
            self.edge_voice=self.VOICE_LABELS[name]; self.mode='Natural Neural (Edge TTS)'; self.status('Selected '+self.edge_voice)
            self.reset_prewarm()
        elif name=='Windows default voice':
            self.mode='Windows voice'; self.status('Selected Windows default voice')

    def reset_prewarm(self):
        """Cancel queued prewarm items on track or voice change."""
        lock = getattr(self, 'lock', None)
        prep_q = getattr(self, 'prep_q', None)
        if lock:
            with lock:
                self.prep_gen = getattr(self, 'prep_gen', 0) + 1
                if hasattr(self, 'prep_inflight'):
                    self.prep_inflight.clear()
                gen = self.prep_gen
        else:
            self.prep_gen = getattr(self, 'prep_gen', 0) + 1
            gen = self.prep_gen
        if prep_q:
            while True:
                try:
                    prep_q.get_nowait()
                    prep_q.task_done()
                except queue.Empty:
                    break
        return gen

    @property
    def is_busy(self) -> bool:
        q = getattr(self, 'q', None)
        has_q = False
        if q is not None:
            try:
                has_q = not q.empty()
            except Exception:
                has_q = False
        return bool(getattr(self, 'is_playing', False)) or has_q or (time.time() < float(getattr(self, '_busy_until_ts', 0.0) or 0.0))

    def clear(self):
        with self.lock:
            self.generation_id += 1
            self.is_playing = False
            self._busy_until_ts = 0.0
        wlock = getattr(self, '_wave_lock', None)
        if wlock:
            with wlock:
                hwo = getattr(self, '_active_waveout', None)
                hev = getattr(self, '_active_wave_event', None)
                if hev and _WIN32_WAVEOUT_OK:
                    try: _k32.SetEvent(hev)
                    except Exception: pass
                if hwo and _WIN32_WAVEOUT_OK:
                    try: _winmm_wave.waveOutReset(hwo)
                    except Exception: pass
        if sys.platform == 'win32' and hasattr(self, 'mci') and self.mci:
            try: self.mci('stop airiMP3', None, 0, 0)
            except Exception: pass
            try: self.mci('close airiMP3', None, 0, 0)
            except Exception: pass
        with self.lock:
            while True:
                try:
                    self.q.get_nowait()
                    self.q.task_done()
                except queue.Empty:
                    break
            proc = self.proc
            if proc and proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass
                self.proc = None

    def say(self,text,priority=False,level=None,cue=None):
        if isinstance(text, StructuredCue):
            cue = text
            text = cue.text
            if priority is False and cue.priority > 1:
                priority = True
        now = time.time()
        if level is None:
            t_low = text.lower()
            if any(w in t_low for w in ('brake', 'lock', 'track limits', 'new fastest lap', 'hit harder', 'bleed')):
                level = 2
            elif any(w in t_low for w in ('turn in', 'carry speed', 'unwind')):
                level = 1
            elif priority:
                level = 1
            else:
                level = 0

        ai_fn = getattr(self, 'ai_is_speaking_fn', None)
        is_critical_cue = (cue is not None and int(getattr(cue, 'priority', 0) or 0) >= 3)
        if (not is_critical_cue) and (cue is not None or (not priority and level == 0)) and callable(ai_fn):
            try:
                if ai_fn():
                    return
            except Exception:
                pass

        if not priority and level == 0 and getattr(self,'is_playing',False):
            return

        # Prevent Turn-in from cutting off the active Brake cue in mid-sentence
        if level == 1 and getattr(self,'is_playing',False) and getattr(self,'last_speech_level',0) >= 2 and (now - getattr(self,'last_brake_time',0.0) < 1.1):
            will_speak_fn = getattr(self, 'on_will_speak', None)
            if callable(will_speak_fn):
                try:
                    will_speak_fn(level)
                except Exception:
                    pass
            self._busy_until_ts = time.time() + 0.45
            with self.lock:
                while not self.q.empty():
                    try:
                        self.q.get_nowait()
                        self.q.task_done()
                    except Exception:
                        break
                token = self.generation_id
                try:
                    self.q.put_nowait((text, True, token, cue))
                except queue.Full:
                    pass
            self.last_speech_level = level
            return

        self.clear()
        will_speak_fn = getattr(self, 'on_will_speak', None)
        if callable(will_speak_fn):
            try:
                will_speak_fn(level)
            except Exception:
                pass
        self._busy_until_ts = time.time() + 0.45
        if level >= 2:
            self.last_brake_time = now
        self.last_speech_level = level

        with self.lock:
            token = self.generation_id
            while not self.q.empty():
                try:
                    self.q.get_nowait()
                    self.q.task_done()
                except Exception:
                    break
            try:
                self.q.put_nowait((text, priority, token, cue))
            except queue.Full:
                self.status('ERROR: voice queue full')

    def test(self):
        """Force a single test utterance and report the actual engine used."""
        self.say('AI Race Instructor audio test. This is the natural neural coaching voice.',True)
        self.status('Voice test started: '+('Edge Neural '+self.edge_voice if self.mode.startswith('Natural') else 'Windows SAPI'))

    def _current_gain(self) -> float:
        fn = getattr(self, 'gain_fn', None)
        if callable(fn):
            try:
                return max(0.0, min(2.5, float(fn())))
            except Exception:
                pass
        return 1.0

    def play_radio_chirp(self, opening: bool = True):
        """Non-blocking crisp dual-tone pit-radio PTT squelch chirp."""
        if not _WIN32_WAVEOUT_OK:
            return
        gain = min(1.2, max(0.0, self._current_gain() * 0.45))
        if gain <= 0.02:
            return
        def _worker():
            try:
                sr = 24000
                dur_samples = int(sr * 0.055)
                f1, f2 = (1180.0, 1760.0) if opening else (1620.0, 980.0)
                mid = dur_samples // 2
                arr = array.array('h')
                for i in range(dur_samples):
                    freq = f1 if i < mid else f2
                    env = min(1.0, i / 120.0) * min(1.0, (dur_samples - i) / 160.0)
                    val = math.sin(2.0 * math.pi * freq * (i / sr)) * env * 0.35 * gain
                    arr.append(max(-32767, min(32767, int(round(val * 32767.0)))))
                pcm = arr.tobytes()
                wfx = _WAVEFORMATEX()
                wfx.wFormatTag = 1
                wfx.nChannels = 1
                wfx.nSamplesPerSec = sr
                wfx.wBitsPerSample = 16
                wfx.nBlockAlign = 2
                wfx.nAvgBytesPerSec = sr * 2
                wfx.cbSize = 0
                hEv = _k32.CreateEventW(None, True, False, None)
                hwo = ctypes.c_void_p()
                WAVE_MAPPER = 0xFFFFFFFF
                CALLBACK_EVENT = 0x00050000 if hEv else 0
                if _winmm_wave.waveOutOpen(ctypes.byref(hwo), WAVE_MAPPER, ctypes.byref(wfx), hEv or 0, 0, CALLBACK_EVENT) != 0:
                    if hEv:
                        try: _k32.CloseHandle(hEv)
                        except Exception: pass
                    return
                buf = (ctypes.c_char * len(pcm)).from_buffer_copy(pcm)
                hdr = _WAVEHDR()
                hdr.lpData = ctypes.addressof(buf)
                hdr.dwBufferLength = len(pcm)
                hdr.dwFlags = 0
                if _winmm_wave.waveOutPrepareHeader(hwo, ctypes.byref(hdr), ctypes.sizeof(_WAVEHDR)) == 0:
                    _winmm_wave.waveOutWrite(hwo, ctypes.byref(hdr), ctypes.sizeof(_WAVEHDR))
                    if hEv:
                        deadline = time.monotonic() + 0.18
                        while time.monotonic() < deadline and not (hdr.dwFlags & 1):
                            _k32.WaitForSingleObject(hEv, 20)
                    else:
                        time.sleep(0.09)
                    try: _winmm_wave.waveOutReset(hwo)
                    except Exception: pass
                    try: _winmm_wave.waveOutUnprepareHeader(hwo, ctypes.byref(hdr), ctypes.sizeof(_WAVEHDR))
                    except Exception: pass
                try: _winmm_wave.waveOutClose(hwo)
                except Exception: pass
                if hEv:
                    try: _k32.CloseHandle(hEv)
                    except Exception: pass
            except Exception:
                pass
        threading.Thread(target=_worker, daemon=True).start()

    def _windows(self,text):
        vol_pct = int(max(0, min(100, round(self._current_gain() * 100.0))))
        if vol_pct <= 0:
            return
        want_female = any(n in str(getattr(self, 'edge_voice', '') or '').lower() for n in ('ava', 'emma', 'aria', 'jenny', 'sara', 'michelle', 'ana'))
        gender_sel = (
            "$v=$s.GetInstalledVoices()|Where-Object{$_.Enabled -and $_.VoiceInfo.Gender -eq 'Female'}|Select-Object -First 1; "
            if want_female else
            "$v=$s.GetInstalledVoices()|Where-Object{$_.Enabled -and $_.VoiceInfo.Gender -eq 'Male'}|Select-Object -First 1; "
        )
        ps=(
            "Add-Type -AssemblyName System.Speech; "
            "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            + gender_sel +
            "if($v){$s.SelectVoice($v.VoiceInfo.Name)}; "
            f"$s.Volume={vol_pct}; $s.Rate=1; $s.Speak([Console]::In.ReadToEnd())"
        )
        with self.lock:
            proc = subprocess.Popen(['powershell','-NoProfile','-ExecutionPolicy','Bypass','-Command',ps],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,text=True,creationflags=0x08000000)
            self.proc = proc
        self.is_playing=True
        try:proc.communicate(text.replace('\n',' '),timeout=30)
        finally:
            self.is_playing=False
            with self.lock:
                if self.proc is proc:
                    self.proc=None

    @staticmethod
    def _cue_rate(text):
        # Natural human race-engineer cadence (avoid robotic +32% speed-up)
        return '+8%' if len(text) < 65 else '+2%'

    @staticmethod
    def _humanize_for_speech(text: str) -> str:
        s = re.sub(r'\s*[—–]\s*', ', ', str(text or '').replace('\n', ' '))
        s = re.sub(r'\b(\d+(?:\.\d+)?)\s*MPH\b', r'\1 miles an hour', s)
        s = re.sub(r'\b(\d+(?:\.\d+)?)\s*km/h\b', r'\1 kilometers an hour', s, flags=re.IGNORECASE)
        s = re.sub(r'\b(\d+(?:\.\d+)?)s\b', r'\1 seconds', s)
        s = re.sub(r'(?<![A-Za-z])(\d+)m\b', r'\1 meters', s)
        return re.sub(r'\s{2,}', ' ', s).strip()

    def _cue_cache_key(self, voice, rate, text):
        return hashlib.sha1((voice + '|' + rate + '|' + text.strip()).encode('utf-8')).hexdigest()

    @staticmethod
    def _estimate_text_duration_s(text: str) -> float:
        s = Voice._humanize_for_speech(text)
        if not s:
            return 0.0
        words = len(s.split())
        chars = len(s)
        digits = sum(1 for ch_c in s if ch_c.isdigit())
        mult = 1.08 if chars < 65 else 1.02
        return max(0.35, (0.22 + max(chars * 0.052, words * 0.26) + digits * 0.16) / mult)

    def is_cached(self, text: str, voice: str = None) -> bool:
        """O(1) check whether this exact cue is already cached locally (zero cloud TTS latency)."""
        if not text:
            return True
        v = voice or getattr(self, 'edge_voice', 'en-US-AvaNeural')
        rate = self._cue_rate(text)
        key = self._cue_cache_key(v, rate, text)
        lock = getattr(self, 'lock', None)
        pcm_cache = getattr(self, '_pcm_cache', None)
        if pcm_cache is not None:
            if lock is not None:
                with lock:
                    if key in pcm_cache:
                        return True
            elif key in pcm_cache:
                return True
        cache_dir = getattr(self, 'cache_dir', '')
        if cache_dir:
            mp3_path = os.path.join(cache_dir, key + '.mp3')
            if os.path.isfile(mp3_path) and os.path.getsize(mp3_path) >= 1024:
                return True
        return False

    @staticmethod
    def _trim_pcm_silence(pcm: bytes, sr: int, ch: int) -> bytes:
        n_bytes = len(pcm) - (len(pcm) % max(2, int(ch) * 2))
        if n_bytes < 160:
            return pcm
        arr = array.array('h')
        arr.frombytes(pcm[:n_bytes])
        sig_peak = max(abs(min(arr)), abs(max(arr)))
        if sig_peak < 150:
            return pcm
        thresh = max(140, int(sig_peak * 0.015))
        step = max(int(ch), (int(sr // 100) or 1) * int(ch))
        first_act = None
        last_act = None
        total_samples = len(arr)
        for c_idx, pos in enumerate(range(0, total_samples, step)):
            chunk = arr[pos:pos + step]
            if not chunk:
                continue
            c_peak = max(abs(min(chunk)), abs(max(chunk)))
            if c_peak >= thresh:
                if first_act is None:
                    first_act = c_idx
                last_act = c_idx
        if first_act is None or last_act is None:
            return pcm
        start_idx = max(0, (first_act - 1) * step)   # ~10ms lead margin
        end_idx = min(total_samples, (last_act + 6) * step)  # ~50ms tail margin
        if start_idx >= end_idx:
            return pcm
        if end_idx - start_idx >= total_samples:
            return pcm
        out = array.array('h', arr[start_idx:end_idx])
        fade_in = min(len(out) // 4, max(int(ch), (int(sr // 200) or 1) * int(ch))) if start_idx > 0 else 0
        for i in range(fade_in):
            out[i] = int(out[i] * ((i + 1) / max(1, fade_in)))
        fade_out = min(len(out) // 4, max(int(ch), (int(sr * 15 // 1000) or 1) * int(ch))) if end_idx < total_samples else 0
        for i in range(fade_out):
            idx = len(out) - 1 - i
            out[idx] = int(out[idx] * (i / max(1, fade_out)))
        return out.tobytes()

    def get_duration_s(self, text: str, voice: str = None) -> float:
        """O(1) estimate or trimmed spoken duration in seconds for Speak-Complete-Before-Action timing."""
        if not text:
            return 0.0
        v = voice or getattr(self, 'edge_voice', 'en-US-AriaNeural')
        rate = self._cue_rate(text)
        key = self._cue_cache_key(v, rate, text)
        pcm_cache = getattr(self, '_pcm_cache', None)
        dur_cache = getattr(self, '_dur_cache', None)
        est_cache = getattr(self, '_mp3_est_cache', None)
        lock = getattr(self, 'lock', None)
        if lock is not None:
            with lock:
                hit = pcm_cache.get(key) if pcm_cache is not None else None
                if hit is not None:
                    pcm, sr, ch = hit
                    return len(pcm) / max(1, sr * ch * 2)
                if dur_cache and key in dur_cache:
                    return dur_cache[key]
                est_hit = est_cache.get(key) if est_cache else None
        else:
            hit = pcm_cache.get(key) if pcm_cache is not None else None
            if hit is not None:
                pcm, sr, ch = hit
                return len(pcm) / max(1, sr * ch * 2)
            if dur_cache and key in dur_cache:
                return dur_cache[key]
            est_hit = est_cache.get(key) if est_cache else None
        est = self._estimate_text_duration_s(text)
        if est_hit is not None:
            return est_hit
        cache_dir = getattr(self, 'cache_dir', '')
        if cache_dir:
            mp3_path = os.path.join(cache_dir, key + '.mp3')
            if os.path.isfile(mp3_path) and os.path.getsize(mp3_path) >= 1024:
                try:
                    with open(mp3_path, 'rb') as f:
                        head = f.read(4096)
                    body_off = 0
                    if head[:3] == b'ID3' and len(head) >= 10:
                        body_off = 10 + (((head[6]&0x7F)<<21)|((head[7]&0x7F)<<14)|((head[8]&0x7F)<<7)|(head[9]&0x7F))
                    body, sr, ch, br, _ = _strip_id3_and_parse_mp3(head)
                    if br > 0 and body:
                        fsize = os.path.getsize(mp3_path)
                        body_len = max(256, fsize - body_off - (128 if fsize > 128 else 0))
                        raw_dur = (body_len * 8.0) / br
                        # Edge TTS MP3 files contain ~0.8-1.4s of lead+tail silence; subtract baseline before full PCM decode
                        dur = max(0.38, min(est * 1.15, max(raw_dur - 0.95, est * 0.90)))
                        if isinstance(est_cache, dict):
                            if lock is not None:
                                with lock:
                                    est_cache[key] = dur
                            else:
                                est_cache[key] = dur
                        return dur
                except Exception:
                    pass
        return est

    def _decode_mp3_pcm(self, path: str, cache_key: str = None):
        """Decode MP3 into 16-bit PCM using Win32 msacm32, with LRU in-memory cache."""
        if not _WIN32_WAVEOUT_OK:
            raise RuntimeError('Win32 msacm32 unavailable')
        pcm_cache = getattr(self, '_pcm_cache', None)
        lock = getattr(self, 'lock', None)
        if cache_key and pcm_cache is not None and lock is not None:
            with lock:
                if cache_key in pcm_cache:
                    pcm_cache.move_to_end(cache_key)
                    return pcm_cache[cache_key]

        with open(path, 'rb') as f:
            raw_mp3 = f.read()
        body, sr, ch, br, blk = _strip_id3_and_parse_mp3(raw_mp3)
        if not body:
            raise RuntimeError('No valid MPEG frames in MP3')

        src = _MPEGLAYER3WAVEFORMAT()
        src.wfx.wFormatTag = 0x0055
        src.wfx.nChannels = ch
        src.wfx.nSamplesPerSec = sr
        src.wfx.nAvgBytesPerSec = br // 8
        src.wfx.nBlockAlign = 1
        src.wfx.wBitsPerSample = 0
        src.wfx.cbSize = 12
        src.wID = 1
        src.fdwFlags = 2  # MPEGLAYER3_FLAG_PADDING_OFF
        src.nBlockSize = blk
        src.nFramesPerBlock = 1
        src.nCodecDelay = 0

        dst = _WAVEFORMATEX()
        dst.wFormatTag = 1
        dst.nChannels = ch
        dst.nSamplesPerSec = sr
        dst.wBitsPerSample = 16
        dst.nBlockAlign = ch * 2
        dst.nAvgBytesPerSec = sr * dst.nBlockAlign
        dst.cbSize = 0

        has = ctypes.c_void_p()
        rc = _msacm32.acmStreamOpen(ctypes.byref(has), None, ctypes.byref(src), ctypes.byref(dst), None, 0, 0, 0)
        if rc != 0 or not has.value:
            raise RuntimeError(f'acmStreamOpen failed rc={rc}')

        chunks = []
        try:
            pos = 0
            total = len(body)
            first = True
            while pos < total:
                chunk_len = min(65536, total - pos)
                dst_cap = _wt.DWORD(0)
                _msacm32.acmStreamSize(has, chunk_len, ctypes.byref(dst_cap), 0)
                dbuf_len = max(65536, int(dst_cap.value) + 16384)
                sbuf = (ctypes.c_ubyte * chunk_len).from_buffer_copy(body[pos:pos + chunk_len])
                dbuf = (ctypes.c_ubyte * dbuf_len)()
                hdr = _ACMSTREAMHEADER()
                hdr.cbStruct = ctypes.sizeof(_ACMSTREAMHEADER)
                hdr.pbSrc = sbuf
                hdr.cbSrcLength = chunk_len
                hdr.pbDst = dbuf
                hdr.cbDstLength = dbuf_len
                pr = _msacm32.acmStreamPrepareHeader(has, ctypes.byref(hdr), 0)
                if pr != 0:
                    raise RuntimeError(f'acmStreamPrepareHeader failed rc={pr}')
                try:
                    flags = (0x10 if first else 0) | (0x20 if (pos + chunk_len >= total) else 0)
                    cr = _msacm32.acmStreamConvert(has, ctypes.byref(hdr), flags)
                    if cr != 0:
                        raise RuntimeError(f'acmStreamConvert failed rc={cr}')
                    used = int(hdr.cbSrcLengthUsed)
                    out_n = int(hdr.cbDstLengthUsed)
                    if out_n > 0:
                        chunks.append(bytes(dbuf[:out_n]))
                finally:
                    hdr.cbSrcLength = chunk_len
                    hdr.cbDstLength = dbuf_len
                    _msacm32.acmStreamUnprepareHeader(has, ctypes.byref(hdr), 0)
                first = False
                if used <= 0:
                    break
                pos += used
        finally:
            _msacm32.acmStreamClose(has, 0)

        pcm = b''.join(chunks)
        if not pcm:
            raise RuntimeError('ACM decoded empty PCM')
        pcm = self._trim_pcm_silence(pcm, sr, ch)

        if cache_key and hasattr(self, '_dur_cache') and isinstance(self._dur_cache, dict):
            if lock is not None:
                with lock:
                    self._dur_cache[cache_key] = len(pcm) / max(1, sr * ch * 2)
            else:
                self._dur_cache[cache_key] = len(pcm) / max(1, sr * ch * 2)

        if cache_key and pcm_cache is not None and lock is not None and len(pcm) <= 2 * 1024 * 1024:
            with lock:
                if cache_key not in pcm_cache:
                    pcm_cache[cache_key] = (pcm, sr, ch)
                    self._pcm_cache_bytes = getattr(self, '_pcm_cache_bytes', 0) + len(pcm)
                    max_b = getattr(self, '_pcm_cache_max_bytes', 20 * 1024 * 1024)
                    while self._pcm_cache_bytes > max_b and len(pcm_cache) > 1:
                        _, (ev_pcm, _, _) = pcm_cache.popitem(last=False)
                        self._pcm_cache_bytes = max(0, self._pcm_cache_bytes - len(ev_pcm))
        return pcm, sr, ch

    def _play_pcm(self, pcm: bytes, sample_rate: int, channels: int, token: int):
        """Zero-lag WinMM waveOut playback with CALLBACK_EVENT and deterministic waveOutReset cancel."""
        if not _WIN32_WAVEOUT_OK:
            raise RuntimeError('Win32 waveOut unavailable')
        gain = self._current_gain()
        if gain <= 0.01:
            return
        pcm = scale_pcm16_with_limiter(pcm, gain, normalize_peak=True)
        if not pcm:
            return
        wfx = _WAVEFORMATEX()
        wfx.wFormatTag = 1
        wfx.nChannels = int(channels)
        wfx.nSamplesPerSec = int(sample_rate)
        wfx.wBitsPerSample = 16
        wfx.nBlockAlign = wfx.nChannels * 2
        wfx.nAvgBytesPerSec = wfx.nSamplesPerSec * wfx.nBlockAlign
        wfx.cbSize = 0

        hEvent = _k32.CreateEventW(None, True, False, None)
        if not hEvent:
            raise RuntimeError('CreateEventW failed')
        hwo = ctypes.c_void_p()
        WAVE_MAPPER = 0xFFFFFFFF
        CALLBACK_EVENT = 0x00050000
        rc = _winmm_wave.waveOutOpen(ctypes.byref(hwo), WAVE_MAPPER, ctypes.byref(wfx), hEvent, 0, CALLBACK_EVENT)
        if rc != 0 or not hwo.value:
            _k32.CloseHandle(hEvent)
            raise RuntimeError(f'waveOutOpen failed rc={rc}')

        pcm_buf = (ctypes.c_char * len(pcm)).from_buffer_copy(pcm)
        hdr = _WAVEHDR()
        hdr.lpData = ctypes.addressof(pcm_buf)
        hdr.dwBufferLength = len(pcm)
        hdr.dwFlags = 0
        prepared = False
        wlock = getattr(self, '_wave_lock', None)
        try:
            rc_prep = _winmm_wave.waveOutPrepareHeader(hwo, ctypes.byref(hdr), ctypes.sizeof(_WAVEHDR))
            if rc_prep != 0:
                raise RuntimeError(f'waveOutPrepareHeader failed rc={rc_prep}')
            prepared = True
            _k32.ResetEvent(hEvent)
            if wlock:
                with wlock:
                    self._active_waveout = hwo
                    self._active_wave_event = hEvent
            with self.lock:
                if self.generation_id != token:
                    return
            rc_wr = _winmm_wave.waveOutWrite(hwo, ctypes.byref(hdr), ctypes.sizeof(_WAVEHDR))
            if rc_wr != 0:
                raise RuntimeError(f'waveOutWrite failed rc={rc_wr}')
            self.is_playing = True
            self.status('VOICE_STARTED: ' + getattr(self, 'edge_voice', 'waveOut'))
            dur_s = len(pcm) / max(1, wfx.nAvgBytesPerSec)
            deadline = time.monotonic() + max(5.0, dur_s + 3.0)
            while time.monotonic() < deadline:
                with self.lock:
                    if self.generation_id != token or not getattr(self, 'running', True):
                        break
                if hdr.dwFlags & 1:  # WHDR_DONE
                    break
                _k32.WaitForSingleObject(hEvent, 25)
                if hdr.dwFlags & 1:
                    break
                with self.lock:
                    if self.generation_id != token or not getattr(self, 'running', True):
                        break
                _k32.ResetEvent(hEvent)
        finally:
            self.is_playing = False
            if wlock:
                with wlock:
                    self._active_waveout = None
                    self._active_wave_event = None
                    try: _winmm_wave.waveOutReset(hwo)
                    except Exception: pass
                    if prepared:
                        try: _winmm_wave.waveOutUnprepareHeader(hwo, ctypes.byref(hdr), ctypes.sizeof(_WAVEHDR))
                        except Exception: pass
                    try: _winmm_wave.waveOutClose(hwo)
                    except Exception: pass
                    try: _k32.CloseHandle(hEvent)
                    except Exception: pass
            else:
                try: _winmm_wave.waveOutReset(hwo)
                except Exception: pass
                if prepared:
                    try: _winmm_wave.waveOutUnprepareHeader(hwo, ctypes.byref(hdr), ctypes.sizeof(_WAVEHDR))
                    except Exception: pass
                try: _winmm_wave.waveOutClose(hwo)
                except Exception: pass
                try: _k32.CloseHandle(hEvent)
                except Exception: pass

    def _edge_generate(self,text,voice=None):
        v = voice or self.edge_voice
        rate = self._cue_rate(text)
        key = self._cue_cache_key(v, rate, text)
        out=os.path.join(self.cache_dir,key+'.mp3')
        if os.path.isfile(out) and os.path.getsize(out)>=1024:
            try:
                if time.time() - os.path.getmtime(out) > 86400:
                    os.utime(out, None)
            except Exception: pass
            return out
        import edge_tts
        tmp = f'{out}.tmp.{threading.get_ident()}'
        loop = getattr(self, '_async_loop', None)
        async def generate():
            # Do NOT pass a shared TCPConnector into edge_tts.Communicate: edge_tts closes the connector
            # when its internal ClientSession exits, which caused 'Session is closed' on subsequent calls.
            spoken_txt = self._humanize_for_speech(text)
            communicate = edge_tts.Communicate(spoken_txt, v, rate=rate, volume='+0%', pitch='+0Hz')
            await asyncio.wait_for(communicate.save(tmp), timeout=10.0)
        try:
            if loop is not None and not loop.is_closed():
                fut = asyncio.run_coroutine_threadsafe(generate(), loop)
                fut.result(timeout=11.0)
            else:
                asyncio.run(generate())
            if os.path.isfile(tmp) and os.path.getsize(tmp) >= 1024:
                os.replace(tmp, out)
        finally:
            if os.path.isfile(tmp):
                try: os.remove(tmp)
                except Exception: pass
        if not os.path.isfile(out) or os.path.getsize(out)<1024: raise RuntimeError('Edge TTS returned no usable audio file')
        return out

    def prepare(self,text):
        self.prepare_for_voice(text, self.edge_voice)

    def prepare_for_voice(self,text,voice=None,gen=None):
        # Pre-generate & pre-decode neural audio so coaching cues start with 0ms lag and exact trimmed durations.
        if not self.edge_available() or not self.mode.startswith('Natural'): return
        v = voice or self.edge_voice
        rate = self._cue_rate(text)
        key = self._cue_cache_key(v, rate, text)
        path=os.path.join(self.cache_dir,key+'.mp3')
        g_id = self.prep_gen if gen is None else gen
        with self.lock:
            dur_known = (key in getattr(self, '_pcm_cache', {})) or (key in getattr(self, '_dur_cache', {}))
            if os.path.isfile(path) and os.path.getsize(path)>=1024 and (dur_known or not _WIN32_WAVEOUT_OK):
                return
            if key in self.prep_inflight:return
            self.prep_inflight.add(key)
        self.prep_q.put((text,key,v,g_id))

    def _prep_worker(self):
        while self.running:
            try:item=self.prep_q.get(timeout=0.5)
            except queue.Empty:continue
            g_id = None
            if len(item)==4: text,key,v,g_id = item
            elif len(item)==3: text,key,v = item
            else: text,key = item; v = self.edge_voice
            try:
                if g_id is not None and g_id != getattr(self, 'prep_gen', 0):
                    continue
                out_path = self._edge_generate(text,voice=v)
                if _WIN32_WAVEOUT_OK and out_path and (g_id is None or g_id == getattr(self, 'prep_gen', 0)):
                    with self.lock:
                        already_cached = key in getattr(self, '_pcm_cache', {})
                    if not already_cached:
                        try:
                            self._decode_mp3_pcm(out_path, cache_key=key)
                        except Exception:
                            pass
            except Exception as e:
                self.status('ERROR: Neural pre-generation failed: '+str(e)[:180])
            finally:
                with self.lock:self.prep_inflight.discard(key)
                self.prep_q.task_done()

    def _play_mp3(self,path,token,cache_key=None):
        if sys.platform != 'win32': raise RuntimeError('Edge Neural playback is Windows-only in this build')
        if _WIN32_WAVEOUT_OK:
            try:
                pcm, sr, ch = self._decode_mp3_pcm(path, cache_key=cache_key)
                self._play_pcm(pcm, sr, ch, token)
                return
            except Exception:
                pass
        from ctypes import windll, wintypes, create_unicode_buffer
        get_short=windll.kernel32.GetShortPathNameW; get_short.argtypes=[wintypes.LPCWSTR,wintypes.LPWSTR,wintypes.DWORD]; get_short.restype=wintypes.DWORD
        size=0
        while True:
            buf=create_unicode_buffer(size); needed=get_short(path,buf,size)
            if size>=needed: short=buf.value; break
            size=max(needed,260)
        mci=windll.winmm.mciSendStringW; mci.argtypes=[wintypes.LPCWSTR,wintypes.LPWSTR,wintypes.UINT,wintypes.HWND]; mci.restype=wintypes.UINT
        self.mci=mci
        def cmd(c):
            rc=mci(c,None,0,0)
            if rc: raise RuntimeError(f'Windows audio error {rc}')
        try:
            mci('close airiMP3',None,0,0)
            cmd(f'open "{short}" type MPEGVideo alias airiMP3')
            cmd('play airiMP3')
            self.is_playing = True
            self.status('VOICE_STARTED: '+self.edge_voice)
            sbuf=create_unicode_buffer(64)
            # Duration-aware playback: allow up to 45 seconds for long messages (briefings, walkthroughs)
            max_ticks = 900 if len(short) > 0 else 160
            for _ in range(max_ticks):
                time.sleep(0.05)
                with self.lock:
                    if self.generation_id != token: break
                mci('status airiMP3 mode',sbuf,64,0)
                if sbuf.value in ('stopped',''): break
        finally:
            self.is_playing = False
            try:mci('close airiMP3',None,0,0)
            except Exception:pass
            self.mci=None

    def _current_progress_ctx(self):
        pfn = getattr(self, 'progress_fn', None)
        if not pfn:
            return None, None, None
        try:
            val = pfn()
            if isinstance(val, tuple):
                return val[0], (val[1] if len(val) > 1 else None), (val[2] if len(val) > 2 else None)
            return val, None, None
        except Exception:
            return None, None, None

    def run(self):
        while self.running:
            try:raw=self.q.get(timeout=.2)
            except queue.Empty:continue
            if len(raw)==4: text,priority,token,cue = raw
            else: text,priority,token = raw; cue = None
            cur_p, trk_len, is_cl = self._current_progress_ctx()
            if cue and hasattr(cue, 'is_expired') and cue.is_expired(current_progress=cur_p, track_length_m=trk_len, is_closed=is_cl):
                self.status(f'CUE DROPPED (TTL EXPIRED): {text}')
                self.q.task_done()
                continue
            ok=False; used=self.mode
            try:
                with self.lock:
                    if token != self.generation_id:
                        self.q.task_done(); continue
                if self.mode.startswith('Natural') and self.edge_available():
                    speak_text = text
                    if cue is not None and int(getattr(cue, 'priority', 0) or 0) >= 2 and not self.is_cached(text):
                        # Never stall an urgent braking/overspeed call on a 500-1500ms cloud TTS download
                        t_low = text.lower()
                        fallbacks = (
                            ('Too fast! Brake hard!', 'Approaching too fast! Brake early!', 'Brake hard!', 'Brake now!')
                            if 'too fast' in t_low else
                            ('Brake now!', 'Brake hard!', 'Turn in.')
                            if 'brake' in t_low else
                            ('Turn in.',)
                            if 'turn in' in t_low else
                            ()
                        )
                        for fb in fallbacks:
                            if self.is_cached(fb):
                                self.prepare(text)
                                speak_text = fb
                                break
                    key = self._cue_cache_key(self.edge_voice, self._cue_rate(speak_text), speak_text)
                    path=self._edge_generate(speak_text)
                    with self.lock:
                        if token != self.generation_id: path=None
                    cur_p, trk_len, is_cl = self._current_progress_ctx()
                    if cue and hasattr(cue, 'is_expired') and cue.is_expired(current_progress=cur_p, track_length_m=trk_len, is_closed=is_cl):
                        self.status(f'CUE DROPPED (TTL EXPIRED AFTER GEN): {text}')
                        self.q.task_done(); continue
                    if path:
                        self._play_mp3(path,token,cache_key=key); ok=True
                    used='Natural Neural (Edge TTS)'
                    with self.lock:
                        if token != self.generation_id: ok=False
                else:
                    self._windows(text); used='Windows voice'; ok=True
            except Exception as e:
                self.status('ERROR: '+('Edge Neural TTS failed: ' if self.mode.startswith('Natural') else 'Windows voice failed: ')+str(e)[:220])
                if self.mode.startswith('Natural'):
                    with self.lock: stale=(token != self.generation_id)
                    if not stale:
                        try:
                            self._windows(text); used='Windows voice fallback'; ok=True
                        except Exception as e2:
                            self.status('ERROR: Windows fallback also failed: '+str(e2)[:220])
                else:
                    ok=False
            if ok:self.status('VOICE PLAYED: '+used)
            if ok and self.on_complete:
                try:self.on_complete(text)
                except Exception:pass
            self.q.task_done()

    def stop(self):
        self.running=False; self.clear()
        loop = getattr(self, '_async_loop', None)
        if loop and not loop.is_closed():
            try: loop.call_soon_threadsafe(loop.stop)
            except Exception: pass


class DrivingFSM:
    """State machine governing driving status from AC shared memory."""
    def __init__(self):
        self.state = 'GARAGE'
        self.last_state = 'GARAGE'
        self.launched = False

    def update(self, t):
        st = getattr(t, 'status', 2)
        in_pit = getattr(t, 'is_in_pit', 0)
        in_pitlane = getattr(t, 'is_in_pit_lane', 0)
        laps = getattr(t, 'lap', 0)
        speed = getattr(t, 'speed', 0.0)

        prev = self.state
        if st == 3:
            self.state = 'PAUSED'
        elif st == 1:
            self.state = 'REPLAY'
        elif st == 0:
            self.state = 'GARAGE'
            self.launched = False
        elif (in_pit or in_pitlane) and speed < 4.0:
            self.state = 'GARAGE'
        elif in_pit or in_pitlane:
            if prev in ('FLYING', 'IN_LAP'):
                self.state = 'IN_LAP'
            else:
                self.state = 'PIT'
        elif not self.launched and speed < 5.0 and laps == 0:
            self.state = 'STAGING'
        else:
            if speed >= 5.0:
                self.launched = True
            if laps == 0:
                self.state = 'OUT_LAP'
            else:
                self.state = 'FLYING'
                
        self.last_state = prev
        return self.state


class AsyncDiskWriter:
    """Asynchronous batched CSV disk writer. Eliminates open/append overhead from telemetry loop."""
    def __init__(self):
        self.q = queue.Queue(maxsize=20000)
        self.running = False
        self.thread = None
        self._current_path = None
        self._file = None
        self._writer = None

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True, name="AsyncDiskWriter")
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=0.8)

    def write_row(self, path, row_obj):
        try:
            self.q.put_nowait((path, asdict(row_obj)))
        except queue.Full:
            pass

    def _run(self):
        batch = []
        while self.running or not self.q.empty():
            try:
                item = self.q.get(timeout=0.1)
                batch.append(item)
                while len(batch) < 150:
                    try: batch.append(self.q.get_nowait())
                    except queue.Empty: break
            except queue.Empty:
                pass

            if batch:
                for path, r_dict in batch:
                    try:
                        if path != self._current_path:
                            if self._file:
                                try: self._file.close()
                                except Exception: pass
                            self._current_path = path
                            exists = os.path.isfile(path) and os.path.getsize(path) > 0
                            self._file = open(path, 'a', newline='', encoding='utf-8')
                            self._writer = csv.DictWriter(self._file, fieldnames=list(r_dict.keys()))
                            if not exists:
                                self._writer.writeheader()
                        self._writer.writerow(r_dict)
                    except Exception:
                        pass
                if self._file:
                    try: self._file.flush()
                    except Exception: pass
                batch.clear()

        if self._file:
            try: self._file.close()
            except Exception: pass


class TelemetryWorker:
    """Dedicated 60 Hz telemetry sampling loop with lock-free ring buffer and jitter metrics."""
    def __init__(self, ac, on_sample=None, on_error=None):
        self.ac = ac
        self.on_sample = on_sample
        self.on_error = on_error
        self._last_err_ts = 0.0
        self.running = False
        self.thread = None
        self.ring_buffer = collections.deque(maxlen=1800)  # ~30s at 60Hz
        self.lock = threading.Lock()
        self._last_sample_mono = 0.0
        self.sample_count = 0
        self.sample_rate_hz = 0.0
        self.max_gap_ms = 0.0
        self.p50_gap_ms = 16.6
        self.p99_gap_ms = 16.6
        self.gaps = collections.deque(maxlen=300)

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True, name="Telemetry60Hz")
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=0.8)

    def _run(self):
        target_dt = 1.0 / 60.0
        last_t = time.perf_counter()
        while self.running:
            now_mono = time.perf_counter()
            dt = now_mono - last_t
            last_t = now_mono

            gap_ms = dt * 1000.0
            if self.sample_count > 5:
                self.gaps.append(gap_ms)
                if gap_ms > self.max_gap_ms:
                    self.max_gap_ms = gap_ms

            t = self.ac.sample()
            if t:
                with self.lock:
                    self.ring_buffer.append(t)
                    self._last_sample_mono = now_mono
                self.sample_count += 1
                if self.on_sample:
                    try:
                        self.on_sample(t)
                    except Exception as e:
                        if self.on_error and (now_mono - self._last_err_ts) >= 2.0:
                            self._last_err_ts = now_mono
                            try:
                                self.on_error(repr(e))
                            except Exception:
                                pass

            if len(self.gaps) >= 60:
                sg = sorted(self.gaps)
                self.p50_gap_ms = sg[len(sg)//2]
                self.p99_gap_ms = sg[int(len(sg)*0.99)]
                self.sample_rate_hz = 1000.0 / max(1.0, self.p50_gap_ms)

            elapsed = time.perf_counter() - now_mono
            sleep_time = target_dt - elapsed
            if sleep_time > 0.001:
                time.sleep(sleep_time)

    def get_latest(self, max_age_s=None):
        with self.lock:
            if not self.ring_buffer:
                return None
            if max_age_s is not None and self._last_sample_mono > 0.0:
                if (time.perf_counter() - self._last_sample_mono) > float(max_age_s):
                    return None
            return self.ring_buffer[-1]

    def get_health(self):
        return {
            'sample_rate_hz': round(self.sample_rate_hz, 1),
            'p50_gap_ms': round(self.p50_gap_ms, 1),
            'p99_gap_ms': round(self.p99_gap_ms, 1),
            'max_gap_ms': round(self.max_gap_ms, 1),
            'samples': self.sample_count
        }


class Session:
    def __init__(self, writer=None):
        self.writer = writer
        self.rows = collections.deque(maxlen=5000)
        self.current = []
        self.current_lap = None
        self.completed = []
        self.path = None
        self.track = ''
        self.layout = ''
        self.track_key = ''
        self.car = ''
        self.session_key = None
        self.fsm = DrivingFSM()
        self._last_progress = None
        self._last_split_ts = 0.0
        self._pending_lap = None
        self._save_threads = []

    def _finalize_pending_lap(self, override_last_ms=None, on_lap_saved=None, sync=False):
        pend = self._pending_lap
        if not pend:
            return None
        self._pending_lap = None
        rows_snap = pend['rows']
        p = pend['path']
        lay = pend.get('layout', '')
        cb = on_lap_saved or pend.get('on_lap_saved')
        if override_last_ms and override_last_ms > 10000 and rows_snap:
            try:
                rows_snap[-1].last_ms = int(override_last_ms)
            except Exception:
                pass
        def _do_save():
            try:
                save_csv(p, rows_snap)
                meta = generate_lap_metadata(rows_snap, p, layout=lay, override_last_ms=override_last_ms)
                try:
                    with open(p.replace('.csv', '.meta.json'), 'w', encoding='utf-8') as mf:
                        json.dump(meta, mf, indent=2)
                except Exception:
                    pass
                self.completed.append(p)
                if cb:
                    try: cb(p, rows_snap, meta)
                    except Exception: pass
            except Exception:
                pass
        if sync or self.writer is None:
            _do_save()
        else:
            th = threading.Thread(target=_do_save, daemon=True, name='LapSaveWorker')
            th.start()
            self._save_threads.append(th)
            if len(self._save_threads) > 8:
                self._save_threads = [t for t in self._save_threads if t.is_alive()]
        return p

    def add(self, t, is_closed=True, layout='', on_lap_saved=None):
        if not t.track: return None
        state = self.fsm.update(t)
        car = str(getattr(t, 'car', '') or '').strip()
        lay = _norm_layout(layout or getattr(t, 'layout', ''))
        tkey = _make_track_key(t.track, lay)
        skey = (tkey, car)
        now = time.time()

        # Check delayed AC iLastTime update from just-finished lap (up to 24 frames / 450ms)
        completed = None
        if self._pending_lap is not None:
            pend = self._pending_lap
            pend['frames'] += 1
            cur_last = int(getattr(t, 'last_ms', 0) or 0)
            prev_last = pend.get('prev_last_ms', 0)
            if cur_last > 10000 and cur_last != prev_last:
                completed = self._finalize_pending_lap(override_last_ms=cur_last, on_lap_saved=on_lap_saved)
            elif pend['frames'] >= 24 or (now - pend['ts']) > 0.45:
                completed = self._finalize_pending_lap(on_lap_saved=on_lap_saved)

        # In GARAGE, STAGING, PAUSED, or REPLAY, do not record flying lap or spam session file
        if state in ('GARAGE', 'STAGING', 'PAUSED', 'REPLAY'):
            if state in ('GARAGE', 'PAUSED') and len(self.current) > 0 and getattr(t, 'speed', 0.0) < 5.0:
                self.current = [] # Canceled out of the race, clear in-progress aborted lap
                self._last_progress = None
            return completed

        if self.path is None or self.session_key != skey:
            if self._pending_lap is not None:
                self._finalize_pending_lap(sync=True)
            self.track = t.track
            self.layout = lay
            self.track_key = tkey
            self.car = car
            self.session_key = skey
            prefix = f'{_safe_slug(tkey)}__{_safe_slug(car)}' if car else _safe_slug(tkey)
            self.path = os.path.join(LOGS, f'{prefix}_session_{datetime.now():%Y%m%d_%H%M%S}.csv')
            self.rows.clear()
            self.rows.append(t)
            self.current = [t]
            self.current_lap = t.lap
            self._last_progress = getattr(t, 'progress', None)
            self._last_split_ts = 0.0
            if self.writer:
                self.writer.write_row(self.path, t)
            return completed

        if self.current_lap is None: self.current_lap = t.lap

        # Lap rollover OR genuine out-lap progress wrap detection (debounced against double-splits)
        cur_p = float(getattr(t, 'progress', 0.0) or 0.0)
        lap_changed = (t.lap != self.current_lap)
        prog_wrapped = (
            bool(is_closed)
            and self._last_progress is not None
            and self._last_progress > 0.85
            and cur_p < 0.15
            and getattr(t, 'speed', 0.0) > 15.0
            and state in ('FLYING', 'OUT_LAP', 'IN_LAP')
        )
        debounced = (now - self._last_split_ts) < 2.0

        if (lap_changed or prog_wrapped) and not debounced:
            self._last_split_ts = now
            if len(self.current) >= 120 and state != 'PIT':
                prefix = f'{_safe_slug(tkey)}__{_safe_slug(car)}' if car else _safe_slug(tkey)
                p = os.path.join(LOGS, f'{prefix}_lap{self.current_lap}_{datetime.now():%Y%m%d_%H%M%S}.csv')
                prev_last = int(getattr(self.current[-1], 'last_ms', 0) or 0)
                self._pending_lap = {
                    'rows': list(self.current),
                    'path': p,
                    'prev_last_ms': prev_last,
                    'ts': now,
                    'frames': 0,
                    'layout': lay,
                    'on_lap_saved': on_lap_saved,
                }
                if self.writer is None:
                    completed = self._finalize_pending_lap(sync=True)
            self.current = []
            self.current_lap = t.lap
        elif lap_changed:
            # Debounced AC lap increment immediately following a progress-wrap split
            self.current_lap = t.lap

        self._last_progress = cur_p
        self.rows.append(t)
        if state in ('FLYING', 'OUT_LAP', 'IN_LAP'):
            self.current.append(t)
        if self.writer:
            self.writer.write_row(self.path, t)
        return completed

    def flush(self):
        if self._pending_lap is not None:
            self._finalize_pending_lap(sync=True)
        if len(self.current)>=120 and self.track:
            prefix = f'{_safe_slug(self.track_key or self.track)}__{_safe_slug(self.car)}' if self.car else _safe_slug(self.track_key or self.track)
            p=os.path.join(LOGS,f'{prefix}_lap{self.current_lap}_{datetime.now():%Y%m%d_%H%M%S}_partial.csv');save_csv(p,self.current);return p


class StateWriterWorker:
    """Latest-wins background writer for state.json so Telemetry60Hz never blocks on file I/O."""
    def __init__(self, app_ref):
        self.app = app_ref
        self.lock = threading.Lock()
        self.ev = threading.Event()
        self.pending = None
        self.running = False
        self.thread = None

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True, name='StateWriterWorker')
        self.thread.start()

    def stop(self):
        self.running = False
        self.ev.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=0.5)

    def submit(self, t):
        with self.lock:
            self.pending = t
        self.ev.set()

    def _run(self):
        while self.running:
            self.ev.wait(timeout=0.25)
            self.ev.clear()
            with self.lock:
                t = self.pending
                self.pending = None
            if t is not None:
                try:
                    self.app._write_state_for_telemetry(t)
                except Exception:
                    pass


class _GaugeVarProxy:
    """Lightweight Label-compatible proxy for values rendered on the analog cockpit gauges."""
    def __init__(self, initial='—'):
        self._cfg = {'text': initial, 'fg': 'white'}
    def config(self, **kw):
        self._cfg.update(kw)
    configure = config
    def cget(self, key):
        return self._cfg.get(key, '')
    def __getitem__(self, key):
        return self._cfg.get(key, '')


class ClassicCockpitCluster(tk.Canvas):
    """Classic motorsport brushed-aluminum instrument dash with chrome-bezel analog gauges."""
    def __init__(self, master, speed_unit='mph', height=304, **kw):
        super().__init__(master, height=height, bg='#12161b', highlightthickness=0, bd=0, **kw)
        self.speed_unit = 'kmh' if str(speed_unit).lower() == 'kmh' else 'mph'
        self._last_size = (0, 0)
        self._items = {}
        self._state = {
            'speed': 0.0,
            'target_speed': 0.0,
            'brake': 0.0,
            'throttle': 0.0,
            'steer': 0.0,
            'target_gear': 0,
            'approach_label': 'READY',
            'approach_color': 'green',
            'corner_label': 'GRID / STAGING',
            'is_staged': True,
        }
        self._layout = {}
        self.bind('<Configure>', self._on_configure)

    def _max_speed(self):
        return 320.0 if self.speed_unit == 'kmh' else 200.0

    def _unit_label(self):
        return 'km/h' if self.speed_unit == 'kmh' else 'MPH'

    def set_speed_unit(self, unit):
        su = 'kmh' if str(unit).lower() == 'kmh' else 'mph'
        if su != self.speed_unit:
            self.speed_unit = su
            w = max(self.winfo_width(), 960)
            h = max(self.winfo_height(), 304)
            self._redraw_static(w, h)
            self._apply_dynamic()

    def _on_configure(self, event):
        w, h = int(event.width), int(event.height)
        if w < 200 or h < 120:
            return
        if (w, h) != self._last_size:
            self._last_size = (w, h)
            self._redraw_static(w, h)
            self._apply_dynamic()

    def _pt(self, cx, cy, r, deg):
        rad = math.radians(deg)
        return cx + r * math.cos(rad), cy - r * math.sin(rad)

    def _draw_screw(self, x, y, r=7.5, angle=32):
        # Counterbore recess
        self.create_oval(x - r - 2, y - r - 2, x + r + 2, y + r + 2, fill='#171b20', outline='#4d5662', width=1)
        # Machined screw head
        self.create_oval(x - r, y - r, x + r, y + r, fill='#8f99a6', outline='#232830', width=1)
        # Specular top-left sheen
        self.create_arc(x - r + 1, y - r + 1, x + r - 1, y + r - 1, start=45, extent=135, style='arc', outline='#dce3eb', width=1.6)
        # Angled slot
        x1, y1 = self._pt(x, y, r * 0.72, angle)
        x2, y2 = self._pt(x, y, r * 0.72, angle + 180)
        self.create_line(x1, y1, x2, y2, fill='#1b2026', width=2.2, capstyle='round')
        self.create_line(x1, y1 + 0.9, x2, y2 + 0.9, fill='#bfc8d4', width=0.8)

    def _draw_chrome_bezel(self, cx, cy, r):
        # Drop shadow under bezel
        self.create_oval(cx - r - 5, cy - r - 3, cx + r + 5, cy + r + 7, fill='#090c10', outline='')
        # Outer dark anodized housing
        self.create_oval(cx - r - 3, cy - r - 3, cx + r + 3, cy + r + 3, fill='#1c2128', outline='#0d1015', width=1.5)
        # Brushed chrome outer ring
        self.create_oval(cx - r, cy - r, cx + r, cy + r, fill='#6d7784', outline='#343b45', width=1)
        # Bright polished chrome inner bevel
        b1 = r - 3.5
        self.create_oval(cx - b1, cy - b1, cx + b1, cy + b1, fill='#b8c2ce', outline='#eef3f8', width=1.2)
        # Specular highlight arc (top-left) & dark shadow arc (bottom-right)
        self.create_arc(cx - b1 + 1, cy - b1 + 1, cx + b1 - 1, cy + b1 - 1, start=40, extent=130, style='arc', outline='#f4f8fc', width=2.2)
        self.create_arc(cx - b1 + 1, cy - b1 + 1, cx + b1 - 1, cy + b1 - 1, start=220, extent=130, style='arc', outline='#3a424d', width=2.2)
        # Recessed inner stepped lip
        b2 = r - 7.5
        self.create_oval(cx - b2, cy - b2, cx + b2, cy + b2, fill='#252b34', outline='#14181e', width=1)
        # Deep vintage satin-black instrument face
        fr = r - 10.5
        self.create_oval(cx - fr, cy - fr, cx + fr, cy + fr, fill='#0b0e13', outline='#1e252f', width=1.2)
        # Subtle glass reflection sheen at top of dial
        gr = fr - 3
        self.create_arc(cx - gr, cy - gr, cx + gr, cy + gr, start=52, extent=76, style='arc', outline='#1b222c', width=2.2)
        return fr

    def _draw_ticks(self, cx, cy, fr, max_val, major_step, minor_sub=2, start_deg=210.0, sweep_deg=240.0,
                    red_from=None, green_from=None, num_font=('Segoe UI', 8, 'bold')):
        total_steps = int(round(max_val / major_step))
        for i in range(total_steps * minor_sub + 1):
            val = (i / minor_sub) * major_step
            if val > max_val + 1e-6:
                break
            frac = val / max_val
            deg = start_deg - frac * sweep_deg
            is_major = (i % minor_sub == 0)
            col = '#dbe3ec' if is_major else '#6c7785'
            if red_from is not None and val >= red_from:
                col = '#ff5252' if is_major else '#b03a3a'
            elif green_from is not None and val >= green_from:
                col = '#3fb950' if is_major else '#287a38'
            r_out = fr - 4
            r_in = fr - (13 if is_major else 8)
            x1, y1 = self._pt(cx, cy, r_in, deg)
            x2, y2 = self._pt(cx, cy, r_out, deg)
            self.create_line(x1, y1, x2, y2, fill=col, width=(2.0 if is_major else 1.1))
            if is_major:
                tx, ty = self._pt(cx, cy, fr - 24, deg)
                self.create_text(tx, ty, text=f'{int(round(val))}', fill=col, font=num_font)

    def _draw_needle_poly(self, cx, cy, deg, length, tail=16, half_w=3.2):
        tip_x, tip_y = self._pt(cx, cy, length, deg)
        tail_x, tail_y = self._pt(cx, cy, tail, deg + 180.0)
        l_x, l_y = self._pt(cx, cy, half_w, deg + 90.0)
        r_x, r_y = self._pt(cx, cy, half_w, deg - 90.0)
        return [tip_x, tip_y, l_x, l_y, tail_x, tail_y, r_x, r_y]

    def _redraw_static(self, w, h):
        self.delete('all')
        self._items = {}
        pad = 6
        x0, y0, x1, y1 = pad, pad, w - pad, h - pad

        # Outer recessed aluminum panel frame
        self.create_rectangle(0, 0, w, h, fill='#11151a', outline='')
        self.create_rectangle(x0 - 2, y0 - 2, x1 + 2, y1 + 2, fill='#090c10', outline='#4c5664', width=1)
        # Main brushed aluminum faceplate
        self.create_rectangle(x0, y0, x1, y1, fill='#323842', outline='#6c7684', width=1.5)
        # Horizontal brushed-metal grain lines (lightweight deterministic streaks)
        for yy in range(y0 + 2, y1 - 1, 3):
            shade = '#383f4a' if (yy % 6 == 0) else '#2d333c'
            self.create_line(x0 + 2, yy, x1 - 2, yy, fill=shade, width=1)
        # Top specular bevel highlight & bottom shadow bevel
        self.create_line(x0 + 1, y0 + 1, x1 - 1, y0 + 1, fill='#8893a2', width=1.5)
        self.create_line(x0 + 1, y0 + 1, x0 + 1, y1 - 1, fill='#636d7a', width=1.2)
        self.create_line(x0 + 1, y1 - 1, x1 - 1, y1 - 1, fill='#171b21', width=2.0)
        self.create_line(x1 - 1, y0 + 1, x1 - 1, y1 - 1, fill='#1c2128', width=1.5)

        # Recessed dark inner instrument well
        wx0, wy0, wx1, wy1 = x0 + 18, y0 + 22, x1 - 18, y1 - 14
        self.create_rectangle(wx0, wy0, wx1, wy1, fill='#1b2027', outline='#576270', width=1)
        self.create_line(wx0, wy0, wx1, wy0, fill='#0e1217', width=2)
        self.create_line(wx0, wy0, wx0, wy1, fill='#10141a', width=2)

        # Machined slotted mounting screws (4 corners + 2 center top/bottom)
        self._draw_screw(x0 + 14, y0 + 13, r=6.5, angle=28)
        self._draw_screw(x1 - 14, y0 + 13, r=6.5, angle=142)
        self._draw_screw(x0 + 14, y1 - 13, r=6.5, angle=64)
        self._draw_screw(x1 - 14, y1 - 13, r=6.5, angle=115)
        self._draw_screw((x0 + x1) * 0.5, y0 + 11, r=5.5, angle=18)
        self._draw_screw((x0 + x1) * 0.5, y1 - 11, r=5.5, angle=162)

        # Engraved vintage motorsport nameplate
        self.create_text(
            (x0 + x1) * 0.5, y0 + 11,
            text='     GT CHRONOMETRIC TELEMETRY CLUSTER     ',
            fill='#c6d0dc', font=('Segoe UI', 8, 'bold'),
        )

        # Responsive gauge geometry (5 balanced dials across panel width)
        inner_w = wx1 - wx0
        cy = (wy0 + wy1) * 0.5 + 2
        avail_h = (wy1 - wy0) - 12
        r_big = min(avail_h * 0.48, inner_w * 0.112, 122.0)
        r_mid = min(r_big * 0.76, inner_w * 0.082, 92.0)
        r_sm = min(r_big * 0.67, inner_w * 0.072, 80.0)

        cx_brake = wx0 + inner_w * 0.095
        cx_speed = wx0 + inner_w * 0.300
        cx_target = wx0 + inner_w * 0.535
        cx_gear = wx0 + inner_w * 0.750
        cx_throt = wx0 + inner_w * 0.908

        self._layout = {
            'brake': (cx_brake, cy, r_sm),
            'speed': (cx_speed, cy, r_big),
            'target': (cx_target, cy, r_big),
            'gear': (cx_gear, cy, r_mid),
            'throt': (cx_throt, cy, r_sm),
        }

        max_spd = self._max_speed()
        spd_step = 40 if self.speed_unit == 'kmh' else 20
        ulbl = self._unit_label()

        # ── 1. BRAKE LOAD-CELL GAUGE (0-100%) ──
        fr_b = self._draw_chrome_bezel(cx_brake, cy, r_sm)
        self._draw_ticks(cx_brake, cy, fr_b, 100.0, 25.0, minor_sub=2, red_from=75.0, num_font=('Segoe UI', 7, 'bold'))
        self.create_text(cx_brake, cy - fr_b * 0.34, text='BRAKE', fill='#ff7b72', font=('Segoe UI', 8, 'bold'))
        self._items['brake_arc'] = self.create_arc(
            cx_brake - fr_b + 5, cy - fr_b + 5, cx_brake + fr_b - 5, cy + fr_b - 5,
            start=210, extent=0, style='arc', outline='#ff4d4f', width=4.5
        )
        self._items['brake_needle'] = self.create_polygon(
            self._draw_needle_poly(cx_brake, cy, 210.0, fr_b - 14, tail=10, half_w=2.4),
            fill='#ff4d4f', outline='#ff9999', width=0.6
        )
        self.create_oval(cx_brake - 6, cy - 6, cx_brake + 6, cy + 6, fill='#b8c2ce', outline='#1b2026', width=1.5)
        self.create_rectangle(cx_brake - 24, cy + fr_b * 0.36, cx_brake + 24, cy + fr_b * 0.68, fill='#070a0d', outline='#363f4a', width=1)
        self._items['brake_txt'] = self.create_text(cx_brake, cy + fr_b * 0.52, text='0%', fill='#ff7b72', font=('Consolas', 10, 'bold'))

        # ── 2. MAIN SPEEDOMETER (HERO DIAL) ──
        fr_s = self._draw_chrome_bezel(cx_speed, cy, r_big)
        self._draw_ticks(cx_speed, cy, fr_s, max_spd, spd_step, minor_sub=2, red_from=max_spd * 0.80, num_font=('Segoe UI', 8, 'bold'))
        self.create_text(cx_speed, cy - fr_s * 0.34, text='SPEED', fill='#9fb2c7', font=('Segoe UI', 9, 'bold'))
        self.create_text(cx_speed, cy - fr_s * 0.21, text=ulbl, fill='#e5b94c', font=('Segoe UI', 8, 'bold'))
        # Live Target Speed bug marker on speedometer rim (triangle)
        self._items['speed_target_bug'] = self.create_polygon(0, 0, 0, 0, 0, 0, fill='#3fb950', outline='#e6ffed', width=1, state='hidden')
        # Live speed sweep arc
        self._items['speed_arc'] = self.create_arc(
            cx_speed - fr_s + 5, cy - fr_s + 5, cx_speed + fr_s - 5, cy + fr_s - 5,
            start=210, extent=0, style='arc', outline='#ff6b35', width=3.5
        )
        # Main speedometer needle
        self._items['speed_needle'] = self.create_polygon(
            self._draw_needle_poly(cx_speed, cy, 210.0, fr_s - 15, tail=18, half_w=3.5),
            fill='#ff4b3e', outline='#ffd0c7', width=0.7
        )
        # Machined chrome center cap
        self.create_oval(cx_speed - 9, cy - 9, cx_speed + 9, cy + 9, fill='#cfd7e0', outline='#1b2026', width=2)
        self.create_oval(cx_speed - 3.5, cy - 3.5, cx_speed + 3.5, cy + 3.5, fill='#323842', outline='')
        # Recessed digital odometer box
        self.create_rectangle(cx_speed - 44, cy + fr_s * 0.34, cx_speed + 44, cy + fr_s * 0.67, fill='#07090d', outline='#434d5a', width=1.2)
        self._items['speed_txt'] = self.create_text(cx_speed, cy + fr_s * 0.50, text=f'0 {ulbl}', fill='#f4f7fa', font=('Consolas', 13, 'bold'))

        # ── 3. TARGET SPEED DIAL (TWIN HERO DIAL) ──
        fr_t = self._draw_chrome_bezel(cx_target, cy, r_big)
        self._draw_ticks(cx_target, cy, fr_t, max_spd, spd_step, minor_sub=2, num_font=('Segoe UI', 8, 'bold'))
        self.create_text(cx_target, cy - fr_t * 0.34, text='TARGET SPEED', fill='#e5b94c', font=('Segoe UI', 8, 'bold'))
        # Live approach status halo ring
        self._items['target_halo'] = self.create_oval(
            cx_target - fr_t + 3, cy - fr_t + 3, cx_target + fr_t - 3, cy + fr_t - 3,
            outline='#3fb950', width=2.8
        )
        self._items['target_arc'] = self.create_arc(
            cx_target - fr_t + 8, cy - fr_t + 8, cx_target + fr_t - 8, cy + fr_t - 8,
            start=210, extent=0, style='arc', outline='#e5b94c', width=4.0
        )
        self._items['target_needle'] = self.create_polygon(
            self._draw_needle_poly(cx_target, cy, 210.0, fr_t - 15, tail=18, half_w=3.5),
            fill='#e5b94c', outline='#fff3c4', width=0.7
        )
        self.create_oval(cx_target - 9, cy - 9, cx_target + 9, cy + 9, fill='#cfd7e0', outline='#1b2026', width=2)
        self.create_oval(cx_target - 3.5, cy - 3.5, cx_target + 3.5, cy + 3.5, fill='#323842', outline='')
        # Recessed target speed readout + corner subtitle
        self.create_rectangle(cx_target - 48, cy + fr_t * 0.28, cx_target + 48, cy + fr_t * 0.62, fill='#07090d', outline='#4c5766', width=1.2)
        self._items['target_txt'] = self.create_text(cx_target, cy + fr_t * 0.45, text='READY', fill='#3fb950', font=('Consolas', 13, 'bold'))
        self._items['target_sub'] = self.create_text(cx_target, cy + fr_t * 0.76, text='GRID / STAGING', fill='#9fb2c7', font=('Segoe UI', 7, 'bold'))

        # ── 4. GEAR & STEERING POD ──
        fr_g = self._draw_chrome_bezel(cx_gear, cy, r_mid)
        # Steering rim tick marks (-180°..+180° mapped to 225°..-45°)
        for ang in (-180, -135, -90, -45, 0, 45, 90, 135, 180):
            deg = 90.0 - (ang / 180.0) * 135.0
            is_zero = (ang == 0)
            x1t, y1t = self._pt(cx_gear, cy, fr_g - (12 if is_zero else 8), deg)
            x2t, y2t = self._pt(cx_gear, cy, fr_g - 3, deg)
            self.create_line(x1t, y1t, x2t, y2t, fill='#e5b94c' if is_zero else '#6a7685', width=(2.4 if is_zero else 1.2))
        self.create_text(cx_gear, cy - fr_g * 0.48, text='TARGET GEAR', fill='#8fb3d9', font=('Segoe UI', 7, 'bold'))
        # Live steering pointer on rim
        self._items['steer_bug'] = self.create_polygon(0, 0, 0, 0, 0, 0, fill='#58a6ff', outline='#d2e8ff', width=1)
        # Recessed oversized target gear LED window
        self.create_rectangle(cx_gear - 28, cy - 22, cx_gear + 28, cy + 20, fill='#070a0e', outline='#3f4a57', width=1.2)
        self._items['gear_txt'] = self.create_text(cx_gear, cy - 1, text='—', fill='#58a6ff', font=('Consolas', 22, 'bold'))
        self._items['steer_txt'] = self.create_text(cx_gear, cy + fr_g * 0.56, text='+0.0°', fill='#c8d4e3', font=('Consolas', 9, 'bold'))

        # ── 5. THROTTLE GAUGE (0-100%) ──
        fr_th = self._draw_chrome_bezel(cx_throt, cy, r_sm)
        self._draw_ticks(cx_throt, cy, fr_th, 100.0, 25.0, minor_sub=2, green_from=50.0, num_font=('Segoe UI', 7, 'bold'))
        self.create_text(cx_throt, cy - fr_th * 0.34, text='THROTTLE', fill='#3fb950', font=('Segoe UI', 8, 'bold'))
        self._items['throt_arc'] = self.create_arc(
            cx_throt - fr_th + 5, cy - fr_th + 5, cx_throt + fr_th - 5, cy + fr_th - 5,
            start=210, extent=0, style='arc', outline='#3fb950', width=4.5
        )
        self._items['throt_needle'] = self.create_polygon(
            self._draw_needle_poly(cx_throt, cy, 210.0, fr_th - 14, tail=10, half_w=2.4),
            fill='#3fb950', outline='#a8f5b8', width=0.6
        )
        self.create_oval(cx_throt - 6, cy - 6, cx_throt + 6, cy + 6, fill='#b8c2ce', outline='#1b2026', width=1.5)
        self.create_rectangle(cx_throt - 24, cy + fr_th * 0.36, cx_throt + 24, cy + fr_th * 0.68, fill='#070a0d', outline='#363f4a', width=1)
        self._items['throt_txt'] = self.create_text(cx_throt, cy + fr_th * 0.52, text='0%', fill='#3fb950', font=('Consolas', 10, 'bold'))

    def update_values(self, speed=0.0, target_speed=0.0, brake=0.0, throttle=0.0, steer=0.0,
                      target_gear=0, approach_label='READY', approach_color='green',
                      corner_label='GRID / STAGING', is_staged=False):
        self._state = {
            'speed': float(speed or 0.0),
            'target_speed': float(target_speed or 0.0),
            'brake': float(brake or 0.0),
            'throttle': float(throttle or 0.0),
            'steer': float(steer or 0.0),
            'target_gear': int(target_gear or 0),
            'approach_label': str(approach_label or 'READY'),
            'approach_color': str(approach_color or 'green'),
            'corner_label': str(corner_label or '—'),
            'is_staged': bool(is_staged),
        }
        self._apply_dynamic()

    def _apply_dynamic(self):
        if not self._items or not self._layout:
            return
        st = self._state
        max_spd = self._max_speed()
        ulbl = self._unit_label()
        col_map = {'green': '#3fb950', 'yellow': '#e5b94c', 'red': '#ff5252'}
        app_hex = col_map.get(st['approach_color'], '#3fb950')

        # Brake
        cx, cy, r = self._layout['brake']
        fr = r - 10.5
        bf = clamp(st['brake'], 0.0, 1.0)
        b_deg = 210.0 - bf * 240.0
        self.coords(self._items['brake_needle'], *self._draw_needle_poly(cx, cy, b_deg, fr - 14, tail=10, half_w=2.4))
        self.itemconfig(self._items['brake_arc'], start=b_deg, extent=bf * 240.0)
        self.itemconfig(self._items['brake_txt'], text=f'{bf * 100:.0f}%')

        # Main Speedometer
        cx, cy, r = self._layout['speed']
        fr = r - 10.5
        sf = clamp(st['speed'] / max_spd, 0.0, 1.0)
        s_deg = 210.0 - sf * 240.0
        self.coords(self._items['speed_needle'], *self._draw_needle_poly(cx, cy, s_deg, fr - 15, tail=18, half_w=3.5))
        self.itemconfig(self._items['speed_arc'], start=s_deg, extent=sf * 240.0)
        self.itemconfig(self._items['speed_txt'], text=f'{st["speed"]:.0f} {ulbl}')

        # Target Speed Bug on Speedometer Rim
        tgt = st['target_speed']
        if tgt > 0.5:
            tf = clamp(tgt / max_spd, 0.0, 1.0)
            t_deg = 210.0 - tf * 240.0
            tip_x, tip_y = self._pt(cx, cy, fr - 14, t_deg)
            b1_x, b1_y = self._pt(cx, cy, fr - 2, t_deg - 4.0)
            b2_x, b2_y = self._pt(cx, cy, fr - 2, t_deg + 4.0)
            self.coords(self._items['speed_target_bug'], tip_x, tip_y, b1_x, b1_y, b2_x, b2_y)
            self.itemconfig(self._items['speed_target_bug'], fill=app_hex, state='normal')
        else:
            self.itemconfig(self._items['speed_target_bug'], state='hidden')

        # Dedicated Target Speed Dial
        cx, cy, r = self._layout['target']
        fr = r - 10.5
        if tgt > 0.5:
            tf = clamp(tgt / max_spd, 0.0, 1.0)
            t_deg = 210.0 - tf * 240.0
            self.coords(self._items['target_needle'], *self._draw_needle_poly(cx, cy, t_deg, fr - 15, tail=18, half_w=3.5))
            self.itemconfig(self._items['target_arc'], start=t_deg, extent=tf * 240.0, outline=app_hex)
            self.itemconfig(self._items['target_halo'], outline=app_hex)
            self.itemconfig(self._items['target_txt'], text=f'{tgt:.0f} {ulbl}', fill=app_hex)
            sub = st['corner_label'][:20]
            self.itemconfig(self._items['target_sub'], text=sub, fill='#dbe7f3')
        else:
            self.coords(self._items['target_needle'], *self._draw_needle_poly(cx, cy, 210.0, fr - 15, tail=18, half_w=3.5))
            self.itemconfig(self._items['target_arc'], start=210.0, extent=0.0)
            self.itemconfig(self._items['target_halo'], outline='#3fb950' if st['is_staged'] else '#475361')
            self.itemconfig(self._items['target_txt'], text='READY' if st['is_staged'] else '—', fill='#3fb950' if st['is_staged'] else '#8b949e')
            self.itemconfig(self._items['target_sub'], text='GRID / STAGING' if st['is_staged'] else st['corner_label'][:20], fill='#8fa3b8')

        # Gear & Steering Pod
        cx, cy, r = self._layout['gear']
        fr = r - 10.5
        g = st['target_gear']
        self.itemconfig(self._items['gear_txt'], text=f'G{g}' if g > 0 else '—', fill='#58a6ff' if g > 0 else '#7c8896')
        st_clamped = clamp(st['steer'], -180.0, 180.0)
        st_deg = 90.0 - (st_clamped / 180.0) * 135.0
        st_tip = self._pt(cx, cy, fr - 14, st_deg)
        st_b1 = self._pt(cx, cy, fr - 2, st_deg - 6.0)
        st_b2 = self._pt(cx, cy, fr - 2, st_deg + 6.0)
        self.coords(self._items['steer_bug'], st_tip[0], st_tip[1], st_b1[0], st_b1[1], st_b2[0], st_b2[1])
        self.itemconfig(self._items['steer_txt'], text=f'{st["steer"]:+.1f}°')

        # Throttle
        cx, cy, r = self._layout['throt']
        fr = r - 10.5
        thf = clamp(st['throttle'], 0.0, 1.0)
        th_deg = 210.0 - thf * 240.0
        self.coords(self._items['throt_needle'], *self._draw_needle_poly(cx, cy, th_deg, fr - 14, tail=10, half_w=2.4))
        self.itemconfig(self._items['throt_arc'], start=th_deg, extent=thf * 240.0)
        self.itemconfig(self._items['throt_txt'], text=f'{thf * 100:.0f}%')


class App:
    def __init__(self,root):
        self.root=root;root.title(f'AI Race Instructor {VERSION}');root.geometry('1360x880');root.configure(bg='#0b1016')
        self.ac=AC()
        self.disk_writer=AsyncDiskWriter()
        self.disk_writer.start()
        self.session=Session(writer=self.disk_writer)
        self.voice_done=queue.Queue()
        self._diag_q=queue.Queue(maxsize=4096)
        self._diag_lock=threading.Lock()
        self.diag=[]
        self.running=True
        self.voice_volume_pct = 140
        self.adaptive_volume_mode = 'strong'
        self._cached_max_rpm = 0
        self._load_audio_prefs()
        self.voice=Voice(
            lambda text:self.voice_done.put(text),
            lambda msg:self.log('VOICE_STATUS',msg),
            progress_fn=self._get_live_progress_ctx,
            gain_fn=self.compute_live_voice_gain,
        )
        self.model=TrackModel()
        self.speed_unit='mph'
        self.announce_corner_speed=True
        try:
            self.coach=Instructor(
                verbosity='adaptive',
                voice_duration_fn=self.voice.get_duration_s,
                speed_unit=self.speed_unit,
                announce_corner_speed=self.announce_corner_speed,
            )
        except TypeError:
            self.coach=Instructor(verbosity='adaptive')
        self.reference=[]
        self.connected=False
        self.review=None
        self.active_track=''
        self.active_layout=''
        self.active_track_key=''
        self.active_car=''
        self.active_session_pair=None
        self.session_uid=f'{int(time.time())}-{os.getpid()}'
        self.track_init_done=False
        self.track_init_attempts=0
        self._track_init_seq=0
        self._spline_track_key=''
        self.last_coach_event=0
        self.last_cmd_id=''
        self._active_state_dir=''
        self._csp_status={}
        self._csp_last_seen_ts=0.0
        self._last_csp_poll=0.0
        self.cache_dir=os.path.join(LOGS,'track_models')
        os.makedirs(self.cache_dir,exist_ok=True)
        self.coach_online_announced=False
        self.fastest_lap_ms=None
        self.fastest_lap_time_str='--:--.---'
        self.fastest_lap_rows=[]
        self.show_racing_line=True
        self.last_joy_buttons={}
        self._joy_seeded=set()
        self.last_wheel_toggle={'l2':0.0,'r2':0.0}
        self.review_mode='review'
        self.review_zoom=1.0
        self.review_pan_x=0.0
        self.review_pan_y=0.0
        self.review_drag_start=None
        self.ri=0
        self.walkthrough_idx=0
        self.walkthrough_playing=False
        self.walkthrough_timer=None
        self.walkthrough_data=[]
        self.top_opportunities=[]
        self._corner_screen_points=[]
        self._last_state_write=0.0
        self.latest_telemetry=None
        self._last_prewarm_corner=None
        self.brake_tones_enabled=True
        self.brake_tone_player=BrakeTonePlayer()
        self._ffb_active_samples=0
        self._ffb_clip_samples=0
        self._brake_low_samples=0
        self._brake_mid_samples=0
        self._brake_gamma_warning=False
        self._review_version=0
        self._habit_study_pair=''
        self.interactive_coach=InteractiveCoachAgent(logs_dir=LOGS)
        self._stint_cache=None
        self._coach_prompt_cache=self.interactive_coach.build_proactive_prompt()
        self._apply_focus_profile_to_engine()
        self._user_muted_live_mic=False
        self._pending_ai_checkin=None
        self._last_ai_checkin_ts=0.0
        self._prev_lap_corner_map={}
        self._last_ai_ctx_push_ts=0.0
        self.live_ai=None
        if GeminiLiveCoach is not None:
            try:
                v_match = match_gemini_voice_for_edge_voice(self._current_voice_label())
                self.live_ai=GeminiLiveCoach(
                    app_ref=self,
                    on_transcript=self._on_live_ai_transcript,
                    on_log=self.log,
                    voice_name=v_match,
                    gain_fn=self.compute_live_voice_gain,
                )
                self.live_ai.start()
                if hasattr(self, 'voice') and self.voice is not None:
                    self.voice.on_will_speak = lambda _lvl: self.live_ai.interrupt_for_urgent_cue() if getattr(self, 'live_ai', None) is not None else None
                    self.voice.ai_is_speaking_fn = lambda: bool(getattr(self, 'live_ai', None) is not None and getattr(self.live_ai, 'is_conversing', self.live_ai.is_speaking))
            except Exception as exc:
                self.log('GEMINI_LIVE_INIT_ERR', str(exc))
                self.live_ai=None

        self.state_writer=StateWriterWorker(self)
        self.state_writer.start()

        # 60 Hz background telemetry sampling loop
        self.telemetry_worker=TelemetryWorker(
            self.ac,
            on_sample=self._on_telemetry_sample,
            on_error=lambda err: self.log('TELEMETRY_ERR', err),
        )
        self.telemetry_worker.start()

        # HD Web/WebSocket Pro Cockpit server (GPU-accelerated HTML5/SVG dashboard + tablet view)
        self.cockpit_web=None
        if CockpitWebServer is not None:
            try:
                srv=CockpitWebServer(self,host='0.0.0.0',port=8765)
                if srv.start(wait_timeout=1.0):
                    self.cockpit_web=srv
                    self.log('COCKPIT_WEB',f'HD Pro Cockpit ready at {srv.local_url} (LAN: {srv.lan_url})')
            except Exception as exc:
                self.log('COCKPIT_WEB_ERR',str(exc))

        self.build()
        root.after(100,self.tick)
        root.after(300,self.auto_init_review)
        use_legacy_tk = ('--legacy-tk' in sys.argv) or (self.cockpit_web is None)
        if not use_legacy_tk:
            # Single-window mode: hide the legacy Tkinter panel and launch ONLY the HD Pro Cockpit
            root.withdraw()
            root.after(250,self.open_pro_cockpit)
        else:
            root.focus_set()
        root.protocol('WM_DELETE_WINDOW',self.close)
    def open_pro_cockpit(self):
        srv=getattr(self,'cockpit_web',None)
        if srv is None and CockpitWebServer is not None:
            try:
                srv=CockpitWebServer(self,host='0.0.0.0',port=8765)
                if srv.start(wait_timeout=1.5):
                    self.cockpit_web=srv
            except Exception:
                srv=None
        if srv is not None and open_cockpit_window is not None:
            open_cockpit_window(srv.local_url)
            self.log('COCKPIT_WEB',f'opened HD Pro Cockpit window ({srv.local_url})')
        else:
            messagebox.showinfo('Pro Cockpit', 'Install aiohttp to enable the HD Web Cockpit server.')

    def _apply_focus_profile_to_engine(self):
        ic = getattr(self, 'interactive_coach', None)
        if ic is None:
            return
        prof = ic.profile
        prof_d = prof.to_dict()
        if hasattr(self, 'coach'):
            if hasattr(self.coach, 'set_focus_profile'):
                self.coach.set_focus_profile(prof_d)
            if hasattr(self.coach, 'set_auto_habit_plan'):
                self.coach.set_auto_habit_plan(prof_d)
        self.brake_tones_enabled = bool(prof.brake_tones_enabled)

    def _run_pre_race_habit_study(self, speak_briefing: bool = False):
        tkey = getattr(self, 'active_track_key', '') or ''
        car = getattr(self, 'active_car', '') or ''
        pair = (tkey, car)
        if not tkey or not getattr(getattr(self, 'model', None), 'ready', False):
            return None
        if getattr(self, '_habit_study_pair', None) == pair and speak_briefing:
            return None
        self._habit_study_pair = pair
        try:
            payload = self.get_coach_stint_payload(apply_auto_study=True)
            study = (payload or {}).get('study') or {}
            if study.get('applied') and study.get('briefing'):
                brief = study['briefing']
                self.log('HABIT_STUDY', brief)
                if speak_briefing:
                    if hasattr(self, 'coach') and self.coach:
                        self.coach.last_message = brief
                    lt = getattr(self, 'latest_telemetry', None)
                    spd = float(getattr(lt, 'speed', 0.0) or 0.0) if lt else 0.0
                    if spd < 45.0 and hasattr(self, 'voice') and self.voice and getattr(self.coach, 'enabled', True):
                        self.voice.say(brief, priority=False, level=2)
            return payload
        except Exception as e:
            if hasattr(self, 'log'):
                self.log('HABIT_STUDY_WARN', repr(e))
            return None

    def _hw_stats_snapshot(self):
        act = max(1, int(getattr(self, '_ffb_active_samples', 0) or 0))
        clip = int(getattr(self, '_ffb_clip_samples', 0) or 0)
        return {
            'ffb_clip_pct': round(100.0 * clip / act, 1) if getattr(self, '_ffb_active_samples', 0) > 0 else 0.0,
            'brake_gamma_warning': bool(getattr(self, '_brake_gamma_warning', False)),
        }

    def _audio_prefs_path(self):
        return os.path.join(LOGS, 'audio_prefs.json')

    def _load_audio_prefs(self):
        try:
            p = self._audio_prefs_path()
            if os.path.exists(p):
                with open(p, 'r', encoding='utf-8') as f:
                    d = json.load(f) or {}
                vol = int(round(float(d.get('voice_volume_pct', 140))))
                mode = str(d.get('adaptive_volume_mode', 'strong') or 'strong').strip().lower()
                self.voice_volume_pct = max(0, min(250, vol))
                self.adaptive_volume_mode = mode if mode in ('off', 'mild', 'strong') else 'strong'
        except Exception:
            pass

    def _save_audio_prefs(self):
        p = self._audio_prefs_path()
        tmp = f'{p}.{threading.get_ident()}.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump({
                    'voice_volume_pct': int(getattr(self, 'voice_volume_pct', 140)),
                    'adaptive_volume_mode': str(getattr(self, 'adaptive_volume_mode', 'strong')),
                }, f, indent=2)
            os.replace(tmp, p)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass

    def compute_live_voice_gain(self) -> float:
        """Compute base voice gain + speed/RPM-adaptive pit-radio boost (SCV)."""
        base = clamp(float(getattr(self, 'voice_volume_pct', 140)) / 100.0, 0.0, 2.5)
        mode = str(getattr(self, 'adaptive_volume_mode', 'strong') or 'strong').strip().lower()
        lt = getattr(self, 'latest_telemetry', None)
        if mode == 'off' or not getattr(self, 'connected', False) or lt is None:
            return base
        spd = float(getattr(lt, 'speed', 0.0) or 0.0)
        rpm = float(getattr(lt, 'rpm', 0.0) or 0.0)
        static_max = float(getattr(self, '_cached_max_rpm', 0) or 0)
        max_rpm = static_max if static_max >= 3000.0 else max(8000.0, rpm)
        speed_norm = clamp((spd - 60.0) / 170.0, 0.0, 1.0)
        rpm_norm = clamp((rpm - 2500.0) / max(1500.0, max_rpm - 2500.0), 0.0, 1.0)
        noise_idx = max(0.65 * speed_norm + 0.35 * rpm_norm, rpm_norm * 0.90)
        boost_max = 0.25 if mode == 'mild' else 0.55
        return clamp(base * (1.0 + boost_max * noise_idx), 0.0, 2.5)

    def set_voice_volume(self, pct):
        try:
            v = int(round(float(pct)))
        except (TypeError, ValueError):
            return {'ok': False, 'voice_volume_pct': int(getattr(self, 'voice_volume_pct', 140))}
        self.voice_volume_pct = max(0, min(250, v))
        self._save_audio_prefs()
        eff = int(round(self.compute_live_voice_gain() * 100.0))
        self.log('AUDIO_VOLUME', f'voice_volume_pct={self.voice_volume_pct}% effective={eff}%')
        return {'ok': True, 'voice_volume_pct': self.voice_volume_pct, 'voice_effective_pct': eff}

    def set_adaptive_volume(self, mode):
        m = str(mode or 'strong').strip().lower()
        if m not in ('off', 'mild', 'strong'):
            return {'ok': False, 'adaptive_volume_mode': str(getattr(self, 'adaptive_volume_mode', 'strong'))}
        self.adaptive_volume_mode = m
        self._save_audio_prefs()
        eff = int(round(self.compute_live_voice_gain() * 100.0))
        self.log('ADAPTIVE_VOLUME', f'mode={self.adaptive_volume_mode} effective={eff}%')
        return {'ok': True, 'adaptive_volume_mode': self.adaptive_volume_mode, 'voice_effective_pct': eff}

    def calibrate_live_cues(self, payload=None, **kwargs):
        ic = getattr(self, 'interactive_coach', None)
        if ic is None:
            return {'ok': False, 'error': 'Interactive coach unavailable'}
        d = dict(payload) if isinstance(payload, dict) else {}
        d.update(kwargs)
        tkey = getattr(self, 'active_track_key', '') or ''
        car = getattr(self, 'active_car', '') or ''
        ic.set_context_key(f'{tkey}__{car}' if (tkey and car) else (tkey or car))
        raw_c = d.get('corner') if d.get('corner') not in (None, '', 0, '0') else d.get('turn_number')
        try:
            cnum = int(raw_c) if raw_c not in (None, '', 0, '0') else None
        except (TypeError, ValueError):
            cnum = None
        flat_out = d.get('flat_out')
        if d.get('toggle_flat') and cnum:
            flat_out = int(cnum) not in [int(x) for x in (getattr(ic.profile, 'flat_corners', None) or [])]
        ti_delta = d.get('turn_in_delta_m') if d.get('turn_in_delta_m') is not None else d.get('turn_in_offset_delta_m', 0.0)
        brk_delta = d.get('brake_delta_m') if d.get('brake_delta_m') is not None else d.get('brake_offset_delta_m', 0.0)
        tgt_kmh = d.get('target_speed_kmh')
        if tgt_kmh is None and d.get('target_speed_mph') is not None:
            try:
                tgt_kmh = float(d.get('target_speed_mph')) / KMH_TO_MPH
            except (TypeError, ValueError):
                tgt_kmh = None
        su = self._speed_unit() if hasattr(self, '_speed_unit') else 'mph'
        res = ic.calibrate_corner(
            turn_number=cnum,
            flat_out=flat_out,
            brake_offset_delta_m=float(brk_delta or 0.0),
            turn_in_offset_delta_m=float(ti_delta or 0.0),
            target_speed_kmh=tgt_kmh,
            reset=bool(d.get('reset', False)),
            speed_unit=su,
        )
        self._apply_focus_profile_to_engine()
        msg = str(res.get('message') or '').strip()
        if msg and hasattr(self, 'coach') and self.coach:
            self.coach.last_message = msg
        if bool(d.get('speak', True)) and msg and hasattr(self, 'voice') and self.voice and getattr(self.coach, 'enabled', True):
            self.voice.say(msg, priority=True, level=1)
        if hasattr(self, 'log'):
            self.log('CUE_CALIBRATE', f'payload={d} -> {msg}')
        res['active_badges'] = self._combined_focus_badges() if hasattr(self, '_combined_focus_badges') else res.get('active_badges', [])
        res['history'] = list(ic.history[-10:])
        return res

    def toggle_brake_tones(self):
        self.brake_tones_enabled = not bool(getattr(self, 'brake_tones_enabled', True))
        ic = getattr(self, 'interactive_coach', None)
        if ic is not None:
            with getattr(ic, '_lock', threading.RLock()):
                tkey = getattr(self, 'active_track_key', '') or ''
                car = getattr(self, 'active_car', '') or ''
                ic.set_context_key(f'{tkey}__{car}' if (tkey and car) else (tkey or car))
                ic.profile.brake_tones_enabled = self.brake_tones_enabled
                ic._save()
        if hasattr(self, 'brake_tone_player') and not self.brake_tones_enabled:
            self.brake_tone_player.reset()
        self.log('BRAKE_TONES', f'3-2-1 brake tones {"ON" if self.brake_tones_enabled else "OFF"}')

    def get_coach_stint_payload(self, apply_auto_study: bool = False):
        ic = getattr(self, 'interactive_coach', None)
        tkey = getattr(self, 'active_track_key', '') or ''
        car = getattr(self, 'active_car', '') or ''
        ctx_key = f'{tkey}__{car}' if (tkey and car) else (tkey or car)
        if ic is not None:
            ic.set_context_key(ctx_key)
            self._apply_focus_profile_to_engine()
        m = getattr(self, 'model', None)
        rev = getattr(self, 'review', None)
        lessons = rev[3] if rev else []
        if (m is None or not getattr(m, 'ready', False)) and rev:
            m = rev[0]
        stint = {'laps_analyzed': 0, 'top_corners': [], 'session_habits': [], 'corner_stats': [], 'avg_skill_score': 0, 'avg_coasting_ms': 0}
        if m is not None and getattr(m, 'ready', False):
            t_slug = getattr(m, 'track_key', '') or getattr(m, 'track', '')
            c_slug = getattr(self, 'active_car', '') or ''
            pat = f'{_safe_slug(t_slug) if t_slug else "*"}*_lap*_*.csv'
            files = [p for p in sorted(glob.glob(os.path.join(LOGS, pat)), key=os.path.getmtime) if '_partial' not in p.lower()]
            if not files and t_slug:
                pat2 = f'*{t_slug}*_lap*_*.csv'
                files = [p for p in sorted(glob.glob(os.path.join(LOGS, pat2)), key=os.path.getmtime) if '_partial' not in p.lower()]
            recent_files = files[-6:]
            try:
                file_sig = tuple((os.path.basename(fp), round(os.path.getmtime(fp), 2)) for fp in recent_files)
            except Exception:
                file_sig = tuple(os.path.basename(fp) for fp in recent_files)
            rev_sig = (str(rev[4]), len(rev[1] or [])) if (rev and len(rev) >= 5) else ('', 0)
            stint_key = (
                t_slug,
                c_slug,
                self._speed_unit(),
                file_sig,
                len(self.reference or []),
                rev_sig,
            )
            if (
                getattr(self, '_stint_cache_key', None) == stint_key
                and isinstance(getattr(self, '_stint_cache', None), dict)
            ):
                stint = self._stint_cache
            else:
                datasets = []
                for fp in recent_files:
                    try:
                        rows = load_csv(fp)
                        if c_slug and rows and getattr(rows[0], 'car', '') and rows[0].car != c_slug:
                            continue
                        datasets.append((os.path.basename(fp), rows))
                    except Exception:
                        pass
                if not datasets and rev and rev[1]:
                    datasets = [(str(rev[4] or 'Current Lap'), rev[1])]
                if datasets:
                    stint = analyze_stint(datasets, m, reference=(self.reference if self.reference else (rev[2] if rev else None)), speed_unit=self._speed_unit())
                self._stint_cache_key = stint_key
        self._stint_cache = stint
        trk_disp = getattr(m, 'track', '') or getattr(self, 'active_track', '') or ''
        study = None
        if ic is not None and apply_auto_study and int(stint.get('laps_analyzed', 0) or 0) >= 1 and hasattr(ic, 'apply_auto_habit_study'):
            study = ic.apply_auto_habit_study(stint, track_name=trk_disp, speed_unit=self._speed_unit())
            self._apply_focus_profile_to_engine()
        prompt = ic.build_proactive_prompt(stint, review_lessons=lessons, track_name=trk_disp, speed_unit=self._speed_unit()) if ic else {'question': '', 'chips': []}
        self._coach_prompt_cache = prompt
        return {
            'stint': stint,
            'study': study,
            'prompt': prompt,
            'focus': ic.profile.to_dict() if ic else {},
            'active_badges': ic.active_badges(speed_unit=self._speed_unit()) if ic else [],
            'hw_stats': self._hw_stats_snapshot(),
            'history': list(ic.history[-10:]) if ic else [],
        }

    def _combined_focus_badges(self):
        ic = getattr(self, 'interactive_coach', None)
        su = self._speed_unit() if hasattr(self, '_speed_unit') else 'mph'
        badges = list(ic.active_badges(speed_unit=su)) if ic else []
        seen_ids = {str(b.get('id', '')) for b in badges}
        auto_map = getattr(self.coach, 'auto_watch_corners', None) or {}
        if isinstance(auto_map, dict):
            for cno, cfg in sorted(auto_map.items()):
                try:
                    cnum = int(cno)
                    bval = float((cfg or {}).get('extra_brake_lead_m', 0.0) or 0.0)
                except (TypeError, ValueError):
                    continue
                if bval <= 2.0:
                    continue
                bid = f'watch_{cnum}'
                aw_id = f'auto_watch_{cnum}'
                if bid in seen_ids or aw_id in seen_ids:
                    continue
                badges.append({'id': aw_id, 'label': f'AUTO T{cnum} (+{bval:.0f}m)', 'corner': cnum, 'kind': 'auto-watch'})
        return badges

    def handle_cockpit_dismiss_badge(self, badge_id):
        ic = getattr(self, 'interactive_coach', None)
        changed = False
        bid = str(badge_id or '').strip()
        if ic is not None and hasattr(ic, 'dismiss_badge'):
            ic.dismiss_badge(bid)
            changed = True
        if bid.startswith('auto_watch_') or bid.startswith('watch_'):
            try:
                cnum = int(bid.rsplit('_', 1)[1])
                for map_name in ('auto_watch_corners', 'watch_corners'):
                    m = getattr(self.coach, map_name, None)
                    if isinstance(m, dict) and cnum in m:
                        del m[cnum]
                        changed = True
            except (TypeError, ValueError):
                pass
        if changed:
            self._apply_focus_profile_to_engine()
            self._coach_prompt_cache = ic.build_proactive_prompt(stint_summary=getattr(self, '_stint_cache', None), speed_unit=self._speed_unit()) if ic else {}
        return {'ok': changed, 'active_badges': self._combined_focus_badges()}

    def _on_live_ai_transcript(self, role, text):
        clean = str(text or '').strip()
        if not clean:
            return
        ic = getattr(self, 'interactive_coach', None)
        if ic is not None:
            if hasattr(ic, 'record_history_entry'):
                ic.record_history_entry(role, clean)
            else:
                ic.history.append({'role': 'driver' if role == 'driver' else 'coach', 'text': clean})
                if len(ic.history) > 20:
                    del ic.history[:-20]
        if role == 'coach' and hasattr(self, 'coach') and self.coach:
            self.coach.last_message = clean

    def _is_live_ai_primary_voice(self) -> bool:
        ai = getattr(self, 'live_ai', None)
        if ai is None:
            return False
        st = ai.get_status()
        return bool(st.get('connected') and st.get('mic_enabled'))

    def toggle_live_mic(self, enabled=None):
        ai = getattr(self, 'live_ai', None)
        if ai is None:
            return False
        cur = bool(ai.get_status().get('mic_enabled', False))
        want = (not cur) if enabled is None else bool(enabled)
        actual = ai.set_mic_enabled(want)
        self._user_muted_live_mic = not actual
        if hasattr(self, 'voice') and self.voice:
            if actual:
                self.voice.clear()
            self.voice.play_radio_chirp(opening=actual)
        return actual

    def set_live_mic_device(self, device_index=None):
        ai = getattr(self, 'live_ai', None)
        if ai is None:
            return ''
        return ai.set_input_device(device_index)

    def reload_live_ai_key(self):
        ai = getattr(self, 'live_ai', None)
        if ai is None:
            return False
        ok = ai.reload_api_key()
        if ok and getattr(self, 'session_active', False) and not getattr(self, '_user_muted_live_mic', False):
            ai.set_mic_enabled(True)
        return ok

    def get_live_driving_dossier(self):
        m = getattr(self, 'model', None)
        ic = getattr(self, 'interactive_coach', None)
        stint = getattr(self, '_stint_cache', None) or {}
        lt = getattr(self, 'latest_telemetry', None)
        sc = self._speed_scale() if hasattr(self, '_speed_scale') else KMH_TO_MPH
        ulbl = self._speed_label() if hasattr(self, '_speed_label') else 'MPH'
        cur_c, cur_d = (None, 0.0)
        if lt is not None and m is not None and getattr(m, 'ready', False):
            try:
                cur_c, cur_d = m.next_corner(getattr(lt, 'progress', 0.0))
            except Exception:
                pass
        def _fmt_live_corner(entry):
            if not isinstance(entry, dict):
                return entry
            out = dict(entry)
            if 'apex_speed_kmh' in out:
                out['apex_speed'] = round(float(out.get('apex_speed_kmh', 0.0) or 0.0) * sc, 1)
            if 'min_speed_kmh' in out:
                out['min_speed'] = round(float(out.get('min_speed_kmh', 0.0) or 0.0) * sc, 1)
            elif 'apex_speed' in out:
                out['min_speed'] = out['apex_speed']
            if 'target_speed_kmh' in out:
                out['target_speed'] = round(float(out.get('target_speed_kmh', 0.0) or 0.0) * sc, 1)
            if 'delta_v_kmh' in out:
                out['delta_v'] = round(float(out.get('delta_v_kmh', 0.0) or 0.0) * sc, 1)
            out['speed_unit'] = ulbl
            return out

        live_hist_raw = dict(getattr(getattr(self, 'coach', None), 'live_corner_history', None) or {})
        live_hist = {int(k): _fmt_live_corner(v) for k, v in live_hist_raw.items() if k}
        last_exited = _fmt_live_corner(getattr(getattr(self, 'coach', None), 'last_exited_corner', None))
        return {
            'ok': True,
            'track': getattr(m, 'track', '') or getattr(self, 'active_track', '') or 'unknown',
            'layout': getattr(self, 'active_layout', '') or '',
            'car': getattr(self, 'active_car', '') or 'unknown',
            'speed_unit': ulbl,
            'current_lap': int(getattr(lt, 'lap', 0) + 1) if lt is not None else 0,
            'current_speed': round(float(getattr(lt, 'speed', 0.0) or 0.0) * sc, 1) if lt is not None else 0.0,
            'next_corner': f'Turn {cur_c.number} ({cur_c.direction}) in {cur_d:.0f}m' if cur_c else 'unknown',
            'fastest_lap': getattr(self, 'fastest_lap_time_str', '--:--.---'),
            'active_drill': str(getattr(getattr(ic, 'profile', None), 'current_drill', '') or '') if ic else '',
            'focus_goal': str(getattr(getattr(ic, 'profile', None), 'focus_goal', 'auto') or 'auto') if ic else 'auto',
            'watch_corners': dict(getattr(getattr(ic, 'profile', None), 'watch_corners', {}) or {}) if ic else {},
            'flat_corners': list(getattr(getattr(ic, 'profile', None), 'flat_corners', []) or []) if ic else [],
            'turn_in_offset_m': float(getattr(getattr(ic, 'profile', None), 'turn_in_offset_m', 0.0) or 0.0) if ic else 0.0,
            'brake_offset_m': float(getattr(getattr(ic, 'profile', None), 'brake_offset_m', 0.0) or 0.0) if ic else 0.0,
            'stint_laps': int(stint.get('laps_analyzed', 0) or 0),
            'avg_skill_score': stint.get('avg_skill_score', 0),
            'avg_coasting_ms': stint.get('avg_coasting_ms', 0),
            'top_problem_corners': list(stint.get('top_corners') or [])[:3],
            'session_habits': list(stint.get('session_habits') or []),
            'latest_corner_map': dict(getattr(self, '_prev_lap_corner_map', {}) or {}),
            'last_exited_corner': last_exited,
            'last_spoken_cue': str(getattr(getattr(self, 'coach', None), 'last_message', '') or ''),
            'live_corner_telemetry': live_hist,
        }

    def get_corner_telemetry_snapshot(self, turn_number: int):
        try:
            tno = int(turn_number)
        except (TypeError, ValueError):
            tno = 0
        if tno <= 0:
            return {'ok': False, 'error': 'Invalid turn number'}
        sc = self._speed_scale() if hasattr(self, '_speed_scale') else KMH_TO_MPH
        ulbl = self._speed_label() if hasattr(self, '_speed_label') else 'MPH'
        stint = getattr(self, '_stint_cache', None) or {}
        stint_entry = None
        for cs in (stint.get('corner_stats') or []):
            if int(cs.get('number', 0) or 0) == tno:
                stint_entry = dict(cs)
                break
        last_lap = (getattr(self, '_prev_lap_corner_map', {}) or {}).get(tno)
        live_hist_snap = dict(getattr(getattr(self, 'coach', None), 'live_corner_history', None) or {})
        live_raw = live_hist_snap.get(tno)
        def _fmt_snapshot_entry(entry):
            if not isinstance(entry, dict):
                return None
            res = dict(entry)
            apex_kmh = float(entry.get('apex_speed_kmh', entry.get('min_speed_kmh', 0.0)) or 0.0)
            res['apex_speed'] = round(apex_kmh * sc, 1)
            res['min_speed'] = round(apex_kmh * sc, 1)
            res['target_speed'] = round(float(entry.get('target_speed_kmh', 0.0) or 0.0) * sc, 1)
            if 'delta_v_kmh' in entry:
                res['delta_v'] = round(float(entry.get('delta_v_kmh', 0.0) or 0.0) * sc, 1)
            res['speed_unit'] = ulbl
            return res

        live_telemetry = _fmt_snapshot_entry(live_raw) if isinstance(live_raw, dict) else None
        last_exited = getattr(getattr(self, 'coach', None), 'last_exited_corner', None)
        last_exited_fmt = (
            _fmt_snapshot_entry(last_exited)
            if isinstance(last_exited, dict)
            and int(last_exited.get('turn', last_exited.get('number', 0)) or 0) == tno
            else None
        )
        model_info = None
        m = getattr(self, 'model', None)
        if m is not None and getattr(m, 'corners', None):
            for c in m.corners:
                if int(getattr(c, 'number', 0) or 0) == tno:
                    c_dir = str(getattr(c, 'direction', '') or '')
                    c_strat = str(getattr(c, 'strategy', 'BALANCED') or 'BALANCED').upper()
                    c_apex_type = 'LATE APEX' if c_strat in ('EXIT_PRIORITY', 'LATE APEX') else ('EARLY APEX' if c_strat in ('SACRIFICE', 'EARLY APEX') else 'GEOMETRIC APEX')
                    c_apex_side = 'inside left curb' if c_dir == 'left' else ('inside right curb' if c_dir == 'right' else 'inside curb')
                    model_info = {
                        'direction': c_dir,
                        'severity': getattr(c, 'severity', ''),
                        'strategy': c_strat,
                        'ideal_apex_type': c_apex_type,
                        'ideal_apex_side': c_apex_side,
                        'target_speed': round(float(getattr(c, 'solver_speed_kmh', 0.0) or 0.0) * sc, 1),
                        'brake_dist_m': round(float(getattr(c, 'solver_brake_dist_m', 0.0) or 0.0), 1),
                    }
                    break
        rev_apex = None
        rev = getattr(self, 'review', None)
        if rev and len(rev) >= 4:
            for r_c in (rev[3] or []):
                if int(getattr(r_c, 'number', 0) or 0) == tno:
                    rev_apex = {
                        'ideal_apex_type': str(getattr(r_c, 'ideal_apex_type', 'GEOMETRIC APEX') or 'GEOMETRIC APEX'),
                        'ideal_apex_side': str(getattr(r_c, 'ideal_apex_side', '') or ''),
                        'ideal_apex_offset_m': float(getattr(r_c, 'ideal_apex_offset_m', 0.0) or 0.0),
                        'apex_miss_m': float(getattr(r_c, 'apex_miss_m', 0.0) or 0.0),
                        'apex_timing_m': float(getattr(r_c, 'apex_timing_m', 0.0) or 0.0),
                        'ideal_apex_note': str(getattr(r_c, 'ideal_apex_note', '') or ''),
                    }
                    break
        return {
            'ok': True,
            'turn_number': tno,
            'speed_unit': ulbl,
            'corner_geometry': model_info,
            'ideal_apex': rev_apex or ({
                'ideal_apex_type': model_info['ideal_apex_type'],
                'ideal_apex_side': model_info['ideal_apex_side'],
                'ideal_apex_note': f"Ideal apex is a {model_info['ideal_apex_type'].lower()} on the {model_info['ideal_apex_side']}.",
            } if model_info else None),
            'stint_stats': stint_entry,
            'last_completed_lap': last_lap,
            'live_corner_telemetry': live_telemetry,
            'last_exited_corner': last_exited_fmt,
        }

    def apply_live_practice_drill(
        self,
        drill_name: str,
        focus_goal: str = 'auto',
        target_turns=None,
        quiet_other_corners: bool = False,
        clear_all: bool = False,
    ):
        ic = getattr(self, 'interactive_coach', None)
        if ic is None:
            return {'ok': False, 'error': 'Interactive coach unavailable'}
        tkey = getattr(self, 'active_track_key', '') or ''
        car = getattr(self, 'active_car', '') or ''
        ic.set_context_key(f'{tkey}__{car}' if (tkey and car) else (tkey or car))
        if clear_all:
            ic.clear_focus()
            if hasattr(self.coach, 'clear_all_focus'):
                self.coach.clear_all_focus()
            self._apply_focus_profile_to_engine()
            return {'ok': True, 'cleared': True, 'active_badges': self._combined_focus_badges()}

        from contextlib import nullcontext
        from interactive_coach import VALID_FOCUS_GOALS
        lock_ctx = getattr(ic, '_lock', None)
        with (lock_ctx if lock_ctx is not None else nullcontext()):
            prof = ic.profile
            prof.current_drill = str(drill_name or '').strip()
            fg = str(focus_goal or 'auto').strip().lower()
            prof.focus_goal = fg if fg in VALID_FOCUS_GOALS else 'auto'
            prof.quiet_non_focus = bool(quiet_other_corners)
            for tn in (target_turns or []):
                try:
                    ti = int(tn)
                except (TypeError, ValueError):
                    continue
                if ti > 0 and str(ti) not in prof.watch_corners:
                    prof.watch_corners[str(ti)] = {
                        'extra_brake_lead_m': 16.0,
                        'overspeed_alert': True,
                        'always_call_speed': True,
                        'note': f'Drill watch ({prof.current_drill or prof.focus_goal})',
                    }
            ic._save()
            drill_label = prof.current_drill
            goal_label = prof.focus_goal
        self._apply_focus_profile_to_engine()
        self.log('PRACTICE_DRILL', f'drill="{drill_label}" goal={goal_label} turns={target_turns}')
        return {
            'ok': True,
            'current_drill': drill_label,
            'focus_goal': goal_label,
            'active_badges': self._combined_focus_badges(),
        }

    def configure_coaching_mode(
        self,
        early_overspeed_alert=None,
        quiet_other_corners=None,
        verbosity=None,
        call_corner_speed=None,
    ):
        """Apply live coaching behavior adjustments requested by the driver via voice/UI."""
        from contextlib import nullcontext
        ic = getattr(self, 'interactive_coach', None)
        if ic is not None:
            tkey = getattr(self, 'active_track_key', '') or ''
            car = getattr(self, 'active_car', '') or ''
            ic.set_context_key(f'{tkey}__{car}' if (tkey and car) else (tkey or car))
            lock_ctx = getattr(ic, '_lock', None)
            with (lock_ctx if lock_ctx is not None else nullcontext()):
                p = ic.profile
                if early_overspeed_alert is not None:
                    p.early_overspeed_alert = bool(early_overspeed_alert)
                if quiet_other_corners is not None:
                    p.quiet_non_focus = bool(quiet_other_corners)
                ic._save()
                res_early = bool(p.early_overspeed_alert)
                res_quiet = bool(p.quiet_non_focus)
            self._apply_focus_profile_to_engine()
        else:
            if early_overspeed_alert is not None and hasattr(self, 'coach') and self.coach:
                self.coach.early_overspeed_alert = bool(early_overspeed_alert)
            if quiet_other_corners is not None and hasattr(self, 'coach') and self.coach:
                self.coach.quiet_non_focus = bool(quiet_other_corners)
            res_early = bool(getattr(getattr(self, 'coach', None), 'early_overspeed_alert', False))
            res_quiet = bool(getattr(getattr(self, 'coach', None), 'quiet_non_focus', False))

        if verbosity is not None:
            v_str = str(verbosity or '').strip().lower()
            if v_str in ('adaptive', 'concise', 'detailed'):
                if hasattr(self, 'coach') and self.coach:
                    self.coach.verbosity = v_str
                label_map = {'adaptive': 'Adaptive (Silence When Clean)', 'concise': 'Concise (Pro Coach)', 'detailed': 'Detailed (Novice)'}
                if hasattr(self, 'verbosity_var'):
                    try:
                        self.verbosity_var.set(label_map[v_str])
                    except Exception:
                        pass

        if call_corner_speed is not None:
            want_spd = bool(call_corner_speed)
            self.announce_corner_speed = want_spd
            if hasattr(self, 'coach') and self.coach:
                self.coach.announce_corner_speed = want_spd

        res_verb = str(getattr(getattr(self, 'coach', None), 'verbosity', 'adaptive') or 'adaptive')
        res_spd = bool(getattr(getattr(self, 'coach', None), 'announce_corner_speed', True))
        self.log('COACH_MODE', f'early_ov={res_early} quiet_other={res_quiet} verb={res_verb} call_spd={res_spd}')
        return {
            'ok': True,
            'early_overspeed_alert': res_early,
            'quiet_other_corners': res_quiet,
            'verbosity': res_verb,
            'call_corner_speed': res_spd,
            'active_badges': self._combined_focus_badges() if hasattr(self, '_combined_focus_badges') else [],
        }

    def handle_cockpit_coach_chat(self, text, selected_corner=None, speak_reply=True):
        ic = getattr(self, 'interactive_coach', None)
        if ic is None:
            return {'reply': 'Interactive coach unavailable.', 'active_badges': []}
        tkey = getattr(self, 'active_track_key', '') or ''
        car = getattr(self, 'active_car', '') or ''
        ic.set_context_key(f'{tkey}__{car}' if (tkey and car) else (tkey or car))
        rev = getattr(self, 'review', None)
        lessons = rev[3] if rev else None
        active_c = selected_corner or getattr(self.coach, 'last_driven_corner_no', None) or getattr(self.coach, 'corner_no', None)
        live_hist = dict(getattr(self.coach, 'live_corner_history', {}) or {})
        last_ex = getattr(self.coach, 'last_exited_corner', None)
        live_corners_ctx = dict(live_hist)
        if isinstance(last_ex, dict):
            live_corners_ctx['_last'] = last_ex
        res = ic.handle_message(
            text,
            active_corner_num=active_c,
            model=getattr(self, 'model', None),
            review_lessons=lessons,
            stint_summary=getattr(self, '_stint_cache', None),
            speed_unit=self._speed_unit(),
            hw_stats=self._hw_stats_snapshot(),
            live_corners=live_corners_ctx,
        )
        cmd = res.get('action_cmd')
        if cmd == 'reset' and hasattr(self.coach, 'clear_all_focus'):
            self.coach.clear_all_focus()
        self._apply_focus_profile_to_engine()
        if cmd == 'mute' and getattr(self.coach, 'enabled', True):
            self.toggle_coaching()
        elif cmd == 'unmute' and not getattr(self.coach, 'enabled', True):
            self.toggle_coaching()
        elif cmd == 'volume_up':
            v_res = self.set_voice_volume(getattr(self, 'voice_volume_pct', 140) + 30)
            res['reply'] = f"Copy — voice volume raised to {v_res['voice_volume_pct']}%."
            res['spoken_reply'] = f"Volume up to {v_res['voice_volume_pct']} percent."
        elif cmd == 'volume_down':
            v_res = self.set_voice_volume(getattr(self, 'voice_volume_pct', 140) - 30)
            res['reply'] = f"Copy — voice volume lowered to {v_res['voice_volume_pct']}%."
            res['spoken_reply'] = f"Volume down to {v_res['voice_volume_pct']} percent."
        elif cmd == 'concise' and hasattr(self, 'verbosity_var'):
            self.verbosity_var.set('Concise (Pro Coach)')
            self._on_verbosity_change()
        trk_disp = getattr(getattr(self, 'model', None), 'track', '') or getattr(self, 'active_track', '') or ''
        self._coach_prompt_cache = ic.build_proactive_prompt(
            stint_summary=getattr(self, '_stint_cache', None),
            review_lessons=lessons,
            track_name=trk_disp,
            speed_unit=self._speed_unit(),
        )
        if res.get('reply'):
            self.coach.last_message = res['reply']
        if speak_reply and res.get('spoken_reply') and hasattr(self, 'voice') and self.voice:
            self.voice.say(res['spoken_reply'], priority=True, level=1)
        self.log('COACH_CHAT', f'driver="{text}" -> focus={res["focus"].get("focus_goal")} watch={list((res["focus"].get("watch_corners") or {}).keys())}')
        res['active_badges'] = self._combined_focus_badges()
        res['history'] = list(ic.history[-10:])
        return res

    def get_cockpit_review_payload(self):
        rev = getattr(self, 'review', None)
        sc = self._speed_scale()
        ulbl = self._speed_label()
        if not rev:
            return {
                'ready': False,
                'source': 'No lap loaded yet',
                'track': getattr(self, 'active_track', '') or '—',
                'unit_label': ulbl,
                'track_points': [],
                'corners': [],
                'pit_debrief': {},
            }
        m, drv, tgt, lessons, src = rev
        pts = getattr(m, 'points', None) or []
        L = max(100.0, float(getattr(m, 'length', 0.0) or 1000.0))
        is_closed = bool(getattr(m, 'is_closed', True))

        xs = [float(p[0]) for p in pts] if pts else [0.0, 1.0]
        zs = [float(p[2]) if len(p) >= 3 else float(p[1]) for p in pts] if pts else [0.0, 1.0]
        min_x, max_x = min(xs), max(xs)
        min_z, max_z = min(zs), max(zs)
        span = max(max_x - min_x, max_z - min_z, 1e-3)
        pad_x = (span - (max_x - min_x)) * 0.5
        pad_z = (span - (max_z - min_z)) * 0.5

        def _norm_pt(x, z):
            return [round((x - min_x + pad_x) / span, 4), round((z - min_z + pad_z) / span, 4)]

        step = max(1, len(pts) // 260) if pts else 1
        track_points = [_norm_pt(float(pts[i][0]), float(pts[i][2]) if len(pts[i]) >= 3 else float(pts[i][1])) for i in range(0, len(pts), step)]

        def _rf(r, key, default=0.0):
            return r.get(key, default) if isinstance(r, dict) else getattr(r, key, default)

        def _sort_rows(rows):
            out = []
            for r in (rows or []):
                p = float(_rf(r, 'progress', 0.0) or 0.0)
                out.append((p, r))
            out.sort(key=lambda item: item[0])
            return [x[0] for x in out], [x[1] for x in out]

        drv_p, drv_r = _sort_rows(drv)
        tgt_p, tgt_r = _sort_rows(tgt)

        def _sample_row(ps, rs, p_query):
            if not ps:
                return None
            pq = (p_query % 1.0) if is_closed else clamp(p_query, 0.0, 1.0)
            idx = bisect.bisect_left(ps, pq)
            if idx <= 0:
                return rs[0]
            if idx >= len(ps):
                return rs[-1]
            return rs[idx] if abs(ps[idx] - pq) < abs(ps[idx - 1] - pq) else rs[idx - 1]

        corners_out = []
        for l in (lessons or []):
            # Find apex coordinates
            nx, nz = 0.5, 0.5
            if pts:
                p_idx = int(((l.progress % 1.0) if is_closed else clamp(l.progress, 0.0, 1.0)) * (len(pts) - 1))
                p_idx = max(0, min(len(pts) - 1, p_idx))
                nx, nz = _norm_pt(float(pts[p_idx][0]), float(pts[p_idx][2]) if len(pts[p_idx]) >= 3 else float(pts[p_idx][1]))

            tgt_apex_kmh = float(l.target_speed or 0.0)
            act_apex_kmh = float(l.min_speed or 0.0)
            trace = []
            for d_m in range(-140, 95, 6):
                p_q = l.progress + (d_m / L)
                dr = _sample_row(drv_p, drv_r, p_q)
                tr = _sample_row(tgt_p, tgt_r, p_q) if tgt_p else None
                act_kmh = float(_rf(dr, 'speed', 0.0) or 0.0) if dr else act_apex_kmh
                brk = float(_rf(dr, 'brake', 0.0) or 0.0) * 100.0 if dr else 0.0
                thr = float(_rf(dr, 'throttle', 0.0) or 0.0) * 100.0 if dr else 0.0
                st_raw = float(_rf(dr, 'steer', 0.0) or 0.0) if dr else 0.0
                st_deg = st_raw * (float(getattr(getattr(self.coach, 'car_profile', None), 'steer_lock_deg', 90.0)) if abs(st_raw) <= 1.0 else 1.0)
                if tr is not None:
                    t_kmh = float(_rf(tr, 'speed', tgt_apex_kmh) or tgt_apex_kmh)
                    r_brk = float(_rf(tr, 'brake', 0.0) or 0.0) * 100.0
                    r_thr = float(_rf(tr, 'throttle', 0.0) or 0.0) * 100.0
                    rst_raw = float(_rf(tr, 'steer', 0.0) or 0.0)
                    r_st_deg = rst_raw * (float(getattr(getattr(self.coach, 'car_profile', None), 'steer_lock_deg', 90.0)) if abs(rst_raw) <= 1.0 else 1.0)
                else:
                    # Physics-derived target speed profile around corner apex when no reference lap exists
                    if d_m < 0:
                        t_kmh = math.sqrt(max(0.0, (tgt_apex_kmh / 3.6) ** 2 + 2.0 * 9.5 * abs(d_m))) * 3.6
                    else:
                        t_kmh = math.sqrt(max(0.0, (tgt_apex_kmh / 3.6) ** 2 + 2.0 * 4.8 * d_m)) * 3.6
                    t_kmh = min(t_kmh, max(act_kmh + 25.0, tgt_apex_kmh * 2.1, 240.0))
                    r_brk = clamp(65.0 if (-95 <= d_m <= -12 and t_kmh > tgt_apex_kmh + 6) else 0.0, 0.0, 100.0)
                    r_thr = 95.0 if d_m > 12 else (100.0 if d_m < -105 else 0.0)
                    r_st_deg = st_deg * 0.85
                trace.append({
                    'd': d_m,
                    'actual': round(act_kmh * sc, 1),
                    'target': round(t_kmh * sc, 1),
                    'brake': round(clamp(brk, 0.0, 100.0), 1),
                    'throttle': round(clamp(thr, 0.0, 100.0), 1),
                    'ref_brake': round(clamp(r_brk, 0.0, 100.0), 1),
                    'ref_throttle': round(clamp(r_thr, 0.0, 100.0), 1),
                    'steer': round(st_deg, 1),
                    'ref_steer': round(r_st_deg, 1),
                })

            # Cumulative time delta along the -140m..+90m window
            cum_dt = 0.0
            for ti, tp in enumerate(trace):
                if ti > 0:
                    ds_m = max(1.0, tp['d'] - trace[ti - 1]['d'])
                    v_a = max(6.0, (tp['actual'] / max(sc, 1e-4)) / 3.6)
                    v_t = max(6.0, (tp['target'] / max(sc, 1e-4)) / 3.6)
                    cum_dt += (ds_m / v_a) - (ds_m / v_t)
                tp['delta_s'] = round(cum_dt, 3)

            entry_pt = next((x for x in trace if x['d'] >= -72), trace[0] if trace else {'actual': 0.0, 'target': 0.0})
            exit_pt = next((x for x in trace if x['d'] >= 54), trace[-1] if trace else {'actual': 0.0, 'target': 0.0})
            m_corner = next((mc for mc in (getattr(m, 'corners', None) or []) if int(mc.number) == int(l.number)), None)
            ideal_p = float(getattr(l, 'ideal_apex_progress', 0.0) or 0.0)
            if ideal_p <= 0.0 and float(l.progress or 0.0) > 0.0:
                raw_ip = float(l.progress or 0.0) + float(getattr(l, 'ideal_apex_offset_m', 0.0) or 0.0) / L
                ideal_p = (raw_ip % 1.0) if is_closed else clamp(raw_ip, 0.0, 1.0)
            ideal_apex_3d = None
            ideal_apex_2d = [nx, nz]
            driver_apex_3d = None
            driver_apex_2d = None
            sides_list = getattr(m, 'sides', None) or []
            if pts and len(pts) >= 6:
                n_pts_c = len(pts)
                i_idx = int(round(((ideal_p % 1.0) if is_closed else clamp(ideal_p, 0.0, 1.0)) * (n_pts_c - 1)))
                i_idx = max(0, min(n_pts_c - 1, i_idx))
                p_prev = pts[(i_idx - 1) % n_pts_c] if is_closed else pts[max(0, i_idx - 1)]
                p_cur = pts[i_idx]
                p_next = pts[(i_idx + 1) % n_pts_c] if is_closed else pts[min(n_pts_c - 1, i_idx + 1)]
                cx = float(p_cur[0])
                cy = float(p_cur[1]) if len(p_cur) >= 3 else 0.0
                cz = float(p_cur[2]) if len(p_cur) >= 3 else float(p_cur[1])
                fx = float(p_next[0]) - float(p_prev[0])
                fz = (float(p_next[2]) if len(p_next) >= 3 else float(p_next[1])) - (float(p_prev[2]) if len(p_prev) >= 3 else float(p_prev[1]))
                fl = math.hypot(fx, fz) or 1.0
                rx, rz = -fz / fl, fx / fl
                if len(sides_list) == n_pts_c:
                    lw_c = clamp(float(sides_list[i_idx][0]), 4.0, 14.0)
                    rw_c = clamp(float(sides_list[i_idx][1]), 4.0, 14.0)
                else:
                    lw_c, rw_c = 6.0, 6.0
                c_dir_l = str(l.direction or '').lower()
                if c_dir_l == 'left':
                    ix, iy, iz = cx - rx * (lw_c * 0.78), cy, cz - rz * (lw_c * 0.78)
                elif c_dir_l == 'right':
                    ix, iy, iz = cx + rx * (rw_c * 0.78), cy, cz + rz * (rw_c * 0.78)
                else:
                    ix, iy, iz = cx, cy, cz
                # If reference lap has real XYZ near ideal apex, snap to reference inside point
                if tgt_p:
                    tr_ap = _sample_row(tgt_p, tgt_r, ideal_p)
                    if tr_ap is not None:
                        rtx = float(_rf(tr_ap, 'x', 0.0) or 0.0)
                        rty = float(_rf(tr_ap, 'y', iy) or iy)
                        rtz = float(_rf(tr_ap, 'z', 0.0) or 0.0)
                        if (abs(rtx) > 1e-3 or abs(rtz) > 1e-3) and math.hypot(rtx - cx, rtz - cz) <= max(lw_c, rw_c) + 3.0:
                            ix, iy, iz = rtx, rty, rtz
                ideal_apex_3d = [round(ix, 2), round(iy, 2), round(iz, 2)]
                ideal_apex_2d = _norm_pt(ix, iz)
                drv_ap_p = ideal_p + (float(getattr(l, 'apex_timing_m', 0.0) or 0.0) / L)
                dr_ap = _sample_row(drv_p, drv_r, drv_ap_p)
                if dr_ap is not None:
                    dax = float(_rf(dr_ap, 'x', 0.0) or 0.0)
                    day = float(_rf(dr_ap, 'y', cy) or cy)
                    daz = float(_rf(dr_ap, 'z', 0.0) or 0.0)
                    if (abs(dax) > 1e-3 or abs(daz) > 1e-3) and math.hypot(dax - cx, daz - cz) <= 35.0:
                        driver_apex_3d = [round(dax, 2), round(day, 2), round(daz, 2)]
                        driver_apex_2d = _norm_pt(dax, daz)

            corners_out.append({
                'number': int(l.number),
                'name': str(getattr(m_corner, 'name', '') or '') if m_corner else '',
                'progress': round(float(l.progress or 0.0), 5),
                'ideal_apex_progress': round(ideal_p, 5),
                'direction': str(l.direction or ''),
                'strategy': str(getattr(l, 'strategy', 'BALANCED') or 'BALANCED'),
                'ideal_apex_type': str(getattr(l, 'ideal_apex_type', 'GEOMETRIC APEX') or 'GEOMETRIC APEX'),
                'ideal_apex_side': str(getattr(l, 'ideal_apex_side', '') or ''),
                'ideal_apex_offset_m': round(float(getattr(l, 'ideal_apex_offset_m', 0.0) or 0.0), 1),
                'apex_timing_m': round(float(getattr(l, 'apex_timing_m', 0.0) or 0.0), 1),
                'apex_miss_m': round(float(getattr(l, 'apex_miss_m', 0.0) or 0.0), 1),
                'ideal_apex_note': str(getattr(l, 'ideal_apex_note', '') or ''),
                'ideal_apex_3d': ideal_apex_3d,
                'ideal_apex_2d': ideal_apex_2d,
                'driver_apex_3d': driver_apex_3d,
                'driver_apex_2d': driver_apex_2d,
                'hazard_warning': str(getattr(l, 'hazard_warning', '') or ''),
                'lesson': str(l.lesson or ''),
                'nx': nx,
                'nz': nz,
                'actual_apex': round(act_apex_kmh * sc, 1),
                'target_apex': round(tgt_apex_kmh * sc, 1),
                'speed_delta': round((act_apex_kmh - tgt_apex_kmh) * sc, 1),
                'entry_actual': entry_pt['actual'],
                'entry_target': entry_pt['target'],
                'exit_actual': exit_pt['actual'],
                'exit_target': exit_pt['target'],
                'brake_start_m': round(float(l.brake_start_m or 0.0), 0),
                'ref_brake_start_m': round(float(getattr(l, 'ref_brake_start_m', 0.0) or 0.0), 0),
                'brake_delta_m': round(float(getattr(l, 'brake_delta_m', 0.0) or 0.0), 0),
                'line_error_m': round(float(l.line_error_m or 0.0), 1),
                'exit_throttle': round(float(l.exit_throttle or 0.0) * 100.0, 0),
                'time_loss_est': round(float(getattr(l, 'time_loss_est', 0.0) or 0.0), 2),
                'skill_score': int(getattr(l, 'skill_score', 80) or 80),
                'sub_scores': dict(getattr(l, 'sub_scores', {}) or {}),
                'brake_shape': str(getattr(l, 'brake_shape', 'SHARK-FIN') or 'SHARK-FIN'),
                'coasting_ms': int(getattr(l, 'coasting_ms', 0) or 0),
                'pre_brake_coast_ms': int(getattr(l, 'pre_brake_coast_ms', 0) or 0),
                'mid_corner_coast_ms': int(getattr(l, 'mid_corner_coast_ms', 0) or 0),
                'off_track_samples': int(getattr(l, 'off_track_samples', 0) or 0),
                'peak_brake_pct': round(float(getattr(l, 'peak_brake_pct', 0.0) or 0.0), 1),
                'abs_pct': round(float(getattr(l, 'abs_pct', 0.0) or 0.0), 1),
                'steer_sawing': round(float(getattr(l, 'steer_sawing', 0.0) or 0.0), 2),
                'ffb_clip_pct': round(float(getattr(l, 'ffb_clip_pct', 0.0) or 0.0), 1),
                'trace': trace,
            })

        # Build metric 3D track geometry + optimal (green) & driver (red) racing lines
        track_3d = []
        optimal_line = []
        driver_line = []
        sides = getattr(m, 'sides', None) or []
        if pts and len(pts) >= 6:
            n_pts = len(pts)
            n_samp = min(380, max(90, n_pts))
            idxs = [int(round(k * (n_pts - 1) / max(1, n_samp - 1))) for k in range(n_samp)]

            def _pt_xyz(idx):
                p = pts[idx]
                px = float(p[0])
                py = float(p[1]) if len(p) >= 3 else 0.0
                pz = float(p[2]) if len(p) >= 3 else float(p[1])
                return px, py, pz

            for k, idx in enumerate(idxs):
                px, py, pz = _pt_xyz(idx)
                prev_i = idxs[(k - 1) % n_samp] if is_closed else idxs[max(0, k - 1)]
                next_i = idxs[(k + 1) % n_samp] if is_closed else idxs[min(n_samp - 1, k + 1)]
                x0, _, z0 = _pt_xyz(prev_i)
                x2, _, z2 = _pt_xyz(next_i)
                v1x, v1z = px - x0, pz - z0
                v2x, v2z = x2 - px, z2 - pz
                l1 = math.hypot(v1x, v1z)
                l2 = math.hypot(v2x, v2z)
                curv = 0.0
                if l1 > 0.2 and l2 > 0.2:
                    cross = v1x * v2z - v1z * v2x
                    dot = v1x * v2x + v1z * v2z
                    ang = math.atan2(cross, dot)
                    curv = ang / max(0.5 * (l1 + l2), 1.0)
                if len(sides) == n_pts:
                    lw = clamp(float(sides[idx][0]), 4.0, 14.0)
                    rw = clamp(float(sides[idx][1]), 4.0, 14.0)
                else:
                    lw, rw = 6.5, 6.5
                prog = (float(pts[idx][3]) / L) if len(pts[idx]) >= 4 else (idx / max(1, n_pts - 1))
                prog = (prog % 1.0) if is_closed else clamp(prog, 0.0, 1.0)
                track_3d.append([round(px, 2), round(py, 2), round(pz, 2), round(lw, 2), round(rw, 2), round(prog, 5), round(curv, 5)])

            # Build synchronized optimal (reference/target) & driver lines along progress
            for row3d in track_3d:
                px, py, pz, _lw, _rw, prog, curv = row3d
                dr = _sample_row(drv_p, drv_r, prog)
                tr = _sample_row(tgt_p, tgt_r, prog) if tgt_p else None

                # Driver 3D point + telemetry
                dx, dy, dz = px, py, pz
                d_spd, d_brk, d_thr = 0.0, 0.0, 0.0
                if dr is not None:
                    rx = float(_rf(dr, 'x', 0.0) or 0.0)
                    ry = float(_rf(dr, 'y', py) or py)
                    rz = float(_rf(dr, 'z', 0.0) or 0.0)
                    if abs(rx) > 1e-3 or abs(rz) > 1e-3:
                        dx, dy, dz = rx, ry, rz
                    d_spd = float(_rf(dr, 'speed', 0.0) or 0.0) * sc
                    d_brk = clamp(float(_rf(dr, 'brake', 0.0) or 0.0) * 100.0, 0.0, 100.0)
                    d_thr = clamp(float(_rf(dr, 'throttle', 0.0) or 0.0) * 100.0, 0.0, 100.0)
                driver_line.append([round(dx, 2), round(dy, 2), round(dz, 2), round(d_spd, 1), round(d_brk, 1), round(d_thr, 1), prog])

                # Optimal 3D point + telemetry
                ox, oy, oz = px, py, pz
                if tr is not None:
                    tx_v = float(_rf(tr, 'x', 0.0) or 0.0)
                    ty_v = float(_rf(tr, 'y', py) or py)
                    tz_v = float(_rf(tr, 'z', 0.0) or 0.0)
                    if abs(tx_v) > 1e-3 or abs(tz_v) > 1e-3:
                        ox, oy, oz = tx_v, ty_v, tz_v
                    o_spd = float(_rf(tr, 'speed', 0.0) or 0.0) * sc
                    o_brk = clamp(float(_rf(tr, 'brake', 0.0) or 0.0) * 100.0, 0.0, 100.0)
                    o_thr = clamp(float(_rf(tr, 'throttle', 0.0) or 0.0) * 100.0, 0.0, 100.0)
                else:
                    # Physics-derived optimal speed when no reference lap exists
                    base_kmh = 215.0 if abs(curv) < 0.002 else math.sqrt(12.5 / max(abs(curv), 0.002)) * 3.6
                    for cn in (lessons or []):
                        dp_m = abs(((prog - float(cn.progress or 0.0) + 0.5) % 1.0) - 0.5) * L if is_closed else abs(prog - float(cn.progress or 0.0)) * L
                        if dp_m < 90.0:
                            c_tgt = float(cn.target_speed or 80.0)
                            if dp_m < 20.0:
                                base_kmh = min(base_kmh, c_tgt)
                            else:
                                blend = math.sqrt(max(0.0, (c_tgt / 3.6) ** 2 + 2.0 * 7.5 * (dp_m - 20.0))) * 3.6
                                base_kmh = min(base_kmh, blend)
                    o_spd = clamp(base_kmh, 35.0, 260.0) * sc
                    o_brk = 65.0 if abs(curv) > 0.012 else 0.0
                    o_thr = 0.0 if o_brk > 10.0 else 95.0
                optimal_line.append([round(ox, 2), round(oy, 2), round(oz, 2), round(o_spd, 1), round(o_brk, 1), round(o_thr, 1), prog])

        waterfall = sorted(
            [
                {
                    'number': c_o['number'],
                    'name': c_o['name'],
                    'time_loss_est': c_o['time_loss_est'],
                    'skill_score': c_o['skill_score'],
                    'brake_shape': c_o['brake_shape'],
                }
                for c_o in corners_out
            ],
            key=lambda x: (x['time_loss_est'], 100 - x['skill_score']),
            reverse=True,
        )[:5]
        stint_payload = {}
        try:
            stint_payload = self.get_coach_stint_payload() if hasattr(self, 'get_coach_stint_payload') else {}
        except Exception:
            stint_payload = {}

        try:
            pit_debrief = generate_pit_debrief(lessons, m, tgt, speed_unit=self._speed_unit())
        except Exception:
            pit_debrief = {}

        return {
            'ready': True,
            'source': str(src or 'Recorded Lap'),
            'track': str(getattr(m, 'track', '') or getattr(self, 'active_track', '') or 'Track'),
            'unit_label': ulbl,
            'lap_length_m': round(L, 1),
            'is_closed': bool(is_closed),
            'track_points': track_points,
            'track_3d': track_3d,
            'optimal_line': optimal_line,
            'driver_line': driver_line,
            'corners': corners_out,
            'waterfall': waterfall,
            'pit_debrief': pit_debrief,
            'stint': stint_payload.get('stint', {}),
            'prompt': stint_payload.get('prompt', {}),
            'active_badges': stint_payload.get('active_badges', []),
        }

    def get_cockpit_diag_payload(self):
        lock = getattr(self, '_diag_lock', None)
        if lock:
            with lock:
                entries = list(self.diag[-140:])
        else:
            entries = list(getattr(self, 'diag', [])[-140:])
        lines = [f'{datetime.fromtimestamp(ts):%H:%M:%S.%f}'[:-3] + f'  {k:<18} {m}' for ts, k, m in entries]
        health = self.telemetry_worker.get_health() if hasattr(self, 'telemetry_worker') else {'sample_rate_hz': 0.0, 'p50_gap_ms': 0.0, 'p99_gap_ms': 0.0}
        summary = (
            f'AC: {"CONNECTED" if getattr(self, "connected", False) else "WAITING"}  |  '
            f'Rate: {health.get("sample_rate_hz", 0.0)} Hz  |  '
            f'Track: {getattr(self, "active_track", "") or "—"}  |  '
            f'Car: {getattr(self, "active_car", "") or "—"}  |  '
            f'Model: {"READY (" + str(len(self.model.corners)) + "T)" if getattr(self, "model", None) and self.model.ready else "NOT READY"}'
        )
        return {'summary': summary, 'lines': lines}

    def speak_cockpit_review_lap(self, text_override=None):
        """Speak a concise full-lap Race Review debrief over the PC speaker."""
        if not hasattr(self, 'voice') or self.voice is None:
            return ''
        if getattr(self, 'live_ai', None) is not None:
            self.live_ai.interrupt_for_urgent_cue()
        if text_override:
            spoken = str(text_override).strip()
            self.voice.say(spoken, priority=True, level=2)
            self.log('REVIEW_VOICE', f'lap review spoken ({len(spoken)} chars)')
            return spoken
        rev = getattr(self, 'review', None)
        if not rev:
            spoken = 'No recorded lap is loaded yet. Drive a lap or load a session CSV to hear your race review.'
            self.voice.say(spoken, priority=True, level=2)
            return spoken
        m, _drv, _tgt, lessons, _src = rev
        sc = self._speed_scale()
        ulbl = self._speed_label()
        ranked = sorted(list(lessons or []), key=lambda x: float(getattr(x, 'impact_score', 0.0) or 0.0), reverse=True)
        top = ranked[:3]
        if not top:
            spoken = 'Clean lap overall with no major corner time losses detected.'
        else:
            parts = [f'Lap review for {getattr(m, "track", "this track") or "your session"}. Here are your top {len(top)} corners to gain time.']
            for c in top:
                act = int(round(float(c.min_speed or 0.0) * sc))
                tgt = int(round(float(c.target_speed or 0.0) * sc))
                diff = act - tgt
                if diff > 2:
                    spd_note = f'You carried {act} {ulbl} versus a {tgt} {ulbl} target, about {diff} {ulbl} too fast.'
                elif diff < -2:
                    spd_note = f'You slowed to {act} {ulbl} versus a {tgt} {ulbl} target, about {abs(diff)} {ulbl} below target.'
                else:
                    spd_note = f'Your apex speed of {act} {ulbl} was right on the {tgt} {ulbl} target.'
                lesson_clean = str(c.lesson or '').split('.')[0].strip()
                apex_note = str(getattr(c, 'ideal_apex_note', '') or '').strip()
                apex_part = f' {apex_note}' if apex_note else ''
                parts.append(f'Turn {c.number} {c.direction}. {spd_note} {lesson_clean}.{apex_part}')
            ic = getattr(self, 'interactive_coach', None)
            habit_note = ''
            stint_cache = getattr(self, '_stint_cache', None)
            if isinstance(stint_cache, dict) and stint_cache.get('top_habit'):
                habit_note = str(stint_cache.get('top_habit') or '').strip()
            elif ic is not None and getattr(ic.profile, 'last_study_summary', ''):
                habit_note = str(ic.profile.last_study_summary or '').strip()
            if habit_note:
                parts.append(habit_note.rstrip('.') + '.')
            spoken = ' '.join(parts)
        self.voice.say(spoken, priority=True, level=2)
        self.log('REVIEW_VOICE', f'lap review spoken ({len(spoken)} chars)')
        return spoken

    def speak_cockpit_review_corner(self, corner_num=None, text_override=None):
        """Speak the coaching review for a single selected corner."""
        if not hasattr(self, 'voice') or self.voice is None:
            return ''
        if getattr(self, 'live_ai', None) is not None:
            self.live_ai.interrupt_for_urgent_cue()
        if text_override:
            spoken = str(text_override).strip()
            self.voice.say(spoken, priority=True, level=2)
            self.log('REVIEW_VOICE', f'corner review spoken ({len(spoken)} chars)')
            return spoken
        rev = getattr(self, 'review', None)
        if not rev:
            spoken = 'No lap is loaded yet for corner review.'
            self.voice.say(spoken, priority=True, level=2)
            return spoken
        _m, _drv, _tgt, lessons, _src = rev
        c = next((x for x in (lessons or []) if int(x.number) == int(corner_num or -1)), (lessons[0] if lessons else None))
        if c is None:
            return ''
        sc = self._speed_scale()
        ulbl = self._speed_label()
        act = int(round(float(c.min_speed or 0.0) * sc))
        tgt = int(round(float(c.target_speed or 0.0) * sc))
        apex_note = str(getattr(c, 'ideal_apex_note', '') or '').strip()
        apex_prefix = f'{apex_note} ' if apex_note else ''
        spoken = f'Turn {c.number} {c.direction}. {apex_prefix}Apex speed {act} {ulbl} versus target {tgt} {ulbl}. {c.lesson}'
        self.voice.say(spoken, priority=True, level=2)
        self.log('REVIEW_VOICE', f'corner {c.number} spoken')
        return spoken

    def stop_cockpit_review_voice(self):
        """Immediately silence/mute any active or queued coach review speech."""
        if hasattr(self, 'voice') and self.voice is not None:
            self.voice.clear()
            self.log('REVIEW_VOICE', 'muted/stopped by user')
            return True
        return False
    def _get_live_progress_ctx(self):
        lt = getattr(self, 'latest_telemetry', None)
        if not lt:
            return None, None, None
        m = getattr(self, 'model', None)
        return (
            float(getattr(lt, 'progress', 0.0) or 0.0),
            (float(getattr(m, 'length', 0.0) or 0.0) if m and getattr(m, 'ready', False) else None),
            (bool(getattr(m, 'is_closed', True)) if m else True)
        )
    def _speed_unit(self):
        return 'kmh' if str(getattr(self, 'speed_unit', 'mph')).lower() == 'kmh' else 'mph'
    def _speed_scale(self):
        return 1.0 if self._speed_unit() == 'kmh' else KMH_TO_MPH
    def _speed_label(self):
        return 'km/h' if self._speed_unit() == 'kmh' else 'MPH'
    def log(self,k,m):
        ts_str = f'{datetime.now():%H:%M:%S.%f}'[:-3] + f'  {k:<20} {m}\n'
        lock = getattr(self, '_diag_lock', None)
        if lock:
            with lock:
                self.diag.append((time.time(),k,m))
                if len(self.diag) > 5000:
                    self.diag = self.diag[-5000:]
        else:
            self.diag.append((time.time(),k,m)); self.diag = self.diag[-5000:]
        dq = getattr(self, '_diag_q', None)
        if dq is not None:
            try:
                dq.put_nowait(ts_str)
                return
            except queue.Full:
                pass
        if hasattr(self,'diagbox') and threading.current_thread() is threading.main_thread():
            try:
                self.diagbox.insert('end', ts_str); self.diagbox.see('end')
            except Exception: pass
    def build(self):
        nb=ttk.Notebook(self.root);nb.pack(fill='both',expand=True,padx=14,pady=12)
        self.live=tk.Frame(nb,bg='#12161b');self.review_tab=tk.Frame(nb,bg='#0f151c');self.lingo_tab=tk.Frame(nb,bg='#0f151c');self.diag_tab=tk.Frame(nb,bg='#0f151c')
        nb.add(self.live,text=' Live Coach ');nb.add(self.review_tab,text=' Race Review ');nb.add(self.lingo_tab,text=' Racing Lingo & HUD Guide ');nb.add(self.diag_tab,text=' Diagnostics ')
        self.build_live();self.build_review();self.build_lingo();self.build_diag()
    def build_live(self):
        # Top anodized cockpit header bar
        hdr=tk.Frame(self.live,bg='#1a2028',highlightthickness=1,highlightbackground='#55606e')
        hdr.pack(fill='x',padx=14,pady=(8,5))
        tk.Label(hdr,text='⊕',bg='#1a2028',fg='#8d98a6',font=('Segoe UI',10,'bold')).pack(side='left',padx=(8,4),pady=4)
        self.status=tk.Label(hdr,text='WAITING FOR ASSETTO CORSA',bg='#1a2028',fg='#e5b94c',font=('Segoe UI',13,'bold'))
        self.status.pack(side='left',expand=True,fill='x',pady=4)
        tk.Label(hdr,text='⊕',bg='#1a2028',fg='#8d98a6',font=('Segoe UI',10,'bold')).pack(side='right',padx=(4,8),pady=4)

        # Cockpit Pre-Flight Readiness Switch Panel (brushed gunmetal aluminum)
        self.chk_bar=tk.Frame(self.live,bg='#222830',highlightthickness=1,highlightbackground='#566170')
        self.chk_bar.pack(fill='x',padx=14,pady=(0,6))
        self.chk_labels={}
        for key,title in [
            ('ac','AC SHARED MEMORY'),
            ('overlay','CSP LUA OVERLAY'),
            ('track','TRACK MODEL'),
            ('voice','COACHING VOICE'),
            ('hardware','LOAD CELL & DD')
        ]:
            col=tk.Frame(self.chk_bar,bg='#14181e',highlightthickness=1,highlightbackground='#38414d',padx=9,pady=4)
            col.pack(side='left',expand=True,fill='x',padx=3,pady=3)
            tk.Label(col,text=title,bg='#14181e',fg='#9fb2c7',font=('Segoe UI',7,'bold')).pack(anchor='w')
            lbl=tk.Label(col,text='○ STANDBY',bg='#14181e',fg='#8b949e',font=('Segoe UI',9,'bold'))
            lbl.pack(anchor='w')
            self.chk_labels[key]=lbl

        # Classic Brushed Aluminum Analog Instrument Cluster (5 Chrome-Bezel Gauges)
        self.cockpit_gauges=ClassicCockpitCluster(self.live,speed_unit=self._speed_unit(),height=298)
        self.cockpit_gauges.pack(fill='x',padx=14,pady=(0,6))

        # Recessed Digital Telemetry Strip (Brushed Aluminum Frame + Dark Recessed Instrument Windows)
        self.vars={
            'Speed': _GaugeVarProxy('0 MPH'),
            'Brake': _GaugeVarProxy('0%'),
            'Throttle': _GaugeVarProxy('0%'),
            'Steering': _GaugeVarProxy('+0.0°'),
        }
        strip_outer=tk.Frame(self.live,bg='#2a3039',highlightthickness=1,highlightbackground='#646f7d')
        strip_outer.pack(fill='x',padx=14,pady=(0,6))
        grid=tk.Frame(strip_outer,bg='#2a3039')
        grid.pack(fill='x',padx=6,pady=5)
        for c_idx in range(6):
            grid.grid_columnconfigure(c_idx,weight=1)

        def _make_cell(parent, key, title, row, col, colspan=1, accent='#9fb2c7', font_sz=12):
            f=tk.Frame(parent,bg='#0e1217',highlightthickness=1,highlightbackground='#444e5b')
            f.grid(row=row,column=col,columnspan=colspan,sticky='ew',padx=3,pady=3)
            tk.Label(f,text=title,bg='#0e1217',fg=accent,font=('Segoe UI',7,'bold')).pack(anchor='w',padx=8,pady=(4,0))
            v=tk.Label(f,text='—',bg='#0e1217',fg='#f2f6fa',font=('Consolas',font_sz,'bold'),anchor='w')
            v.pack(fill='x',padx=8,pady=(1,5))
            self.vars[key]=v

        # Row 0: Track (2 cols so long names stay single-line), Next Corner, Target Speed, Target Gear, Approach Speed
        _make_cell(grid,'Track','TRACK',0,0,colspan=2,font_sz=11)
        _make_cell(grid,'Next Corner','NEXT CORNER',0,2,font_sz=12)
        _make_cell(grid,'Target Speed','TARGET SPEED',0,3,accent='#e5b94c',font_sz=13)
        _make_cell(grid,'Target Gear','TARGET GEAR',0,4,accent='#58a6ff',font_sz=13)
        _make_cell(grid,'Approach Speed','APPROACH STATUS',0,5,font_sz=11)

        # Row 1: Line Error, Track Model, Lap, Progress, Fastest Lap, Lap Delta
        _make_cell(grid,'Line Error','LINE ERROR',1,0,font_sz=11)
        _make_cell(grid,'Track Model','TRACK MODEL',1,1,font_sz=11)
        _make_cell(grid,'Lap','LAP',1,2,font_sz=12)
        _make_cell(grid,'Progress','PROGRESS',1,3,font_sz=12)
        _make_cell(grid,'Fastest Lap','FASTEST LAP',1,4,accent='#f1e05a',font_sz=12)
        _make_cell(grid,'Lap Delta','LAP DELTA',1,5,font_sz=12)

        # Pit-Radio Instructor Callout Faceplate
        radio=tk.Frame(self.live,bg='#2a3039',highlightthickness=1,highlightbackground='#646f7d')
        radio.pack(fill='x',padx=14,pady=(0,6))
        radio_hdr=tk.Frame(radio,bg='#2a3039')
        radio_hdr.pack(fill='x',padx=8,pady=(4,2))
        tk.Label(radio_hdr,text='⊕  INSTRUCTOR PIT RADIO',bg='#2a3039',fg='#d0dae5',font=('Segoe UI',8,'bold')).pack(side='left')
        tk.Label(radio_hdr,text='LIVE CALLOUT  ⊕',bg='#2a3039',fg='#8f9aa8',font=('Segoe UI',7,'bold')).pack(side='right')
        radio_well=tk.Frame(radio,bg='#0b0f14',highlightthickness=1,highlightbackground='#434d5a')
        radio_well.pack(fill='x',padx=8,pady=(0,7))
        self.msg=tk.Label(radio_well,text='Start Assetto Corsa and enter a track session.',bg='#0b0f14',fg='#f4f8fc',font=('Segoe UI',17,'bold'),wraplength=1220,justify='left',anchor='w')
        self.msg.pack(fill='x',padx=12,pady=8)

        # Row 1: Cockpit Toggle Switches & Action Buttons
        btn=tk.Frame(self.live,bg='#12161b');btn.pack(fill='x',padx=14,pady=(2,4))
        self.session_active=False
        self.session_btn=tk.Button(btn,text='▶ START SESSION',command=self.toggle_session,bg='#238636',fg='white',relief='raised',bd=1,font=('Segoe UI',9,'bold'),padx=14,pady=7,takefocus=0)
        self.session_btn.pack(side='left',padx=(0,6))
        self.session_status_lbl=tk.Label(btn,text='○ STANDBY',bg='#12161b',fg='#e5b94c',font=('Segoe UI',9,'bold'),padx=4)
        self.session_status_lbl.pack(side='left',padx=(0,8))
        tk.Button(btn,text='✕ QUIT APP',command=self.close,bg='#4d2525',fg='#ff8c82',relief='raised',bd=1,font=('Segoe UI',9,'bold'),padx=10,pady=7,takefocus=0).pack(side='left',padx=(0,10))
        self.coach_btn=tk.Button(btn,text='MUTE VOICE',command=self.toggle_coaching,bg='#2f3640',fg='#eef3f8',relief='raised',bd=1,font=('Segoe UI',9,'bold'),padx=13,pady=7,takefocus=0);self.coach_btn.pack(side='left')
        self.coach_status_lbl=tk.Label(btn,text='● VOICE ACTIVE',bg='#12161b',fg='#3fb950',font=('Segoe UI',9,'bold'),padx=8);self.coach_status_lbl.pack(side='left')
        self.line_btn=tk.Button(btn,text='HIDE RACING LINE',command=self.toggle_racing_line,bg='#2f3640',fg='#eef3f8',relief='raised',bd=1,font=('Segoe UI',9,'bold'),padx=13,pady=7,takefocus=0);self.line_btn.pack(side='left',padx=(4,0))
        self.line_status_lbl=tk.Label(btn,text='● LINE ON',bg='#12161b',fg='#3fb950',font=('Segoe UI',9,'bold'),padx=6);self.line_status_lbl.pack(side='left')
        tk.Button(btn,text='TEST VOICE',command=self.voice.test,bg='#2f3640',fg='#eef3f8',relief='raised',bd=1,font=('Segoe UI',9,'bold'),padx=11,pady=7,takefocus=0).pack(side='left',padx=6)
        tk.Button(btn,text='SAVE DIAGNOSTICS',command=self.export_diag,bg='#2f3640',fg='#eef3f8',relief='raised',bd=1,font=('Segoe UI',9,'bold'),padx=11,pady=7,takefocus=0).pack(side='left')
        self.pro_cockpit_btn=tk.Button(btn,text='★ PRO COCKPIT (HD)',command=self.open_pro_cockpit,bg='#b8891e',fg='#0d1116',relief='raised',bd=1,font=('Segoe UI',9,'bold'),padx=12,pady=7,takefocus=0)
        self.pro_cockpit_btn.pack(side='left',padx=(8,2))
        self.wheel_lbl=tk.Label(btn,text='WHEEL: L2=Mute | R2=Line',bg='#12161b',fg='#7ab7ff',font=('Segoe UI',9),padx=6);self.wheel_lbl.pack(side='left')

        # Row 2: Brushed Aluminum Settings Bar (Coaching, Voice, Units, Corner Speed Callouts)
        cfg_bar=tk.Frame(self.live,bg='#222830',highlightthickness=1,highlightbackground='#55606e');cfg_bar.pack(fill='x',padx=14,pady=(4,4))
        tk.Label(cfg_bar,text='COACHING',bg='#222830',fg='#b8c7d9',font=('Segoe UI',8,'bold')).pack(side='left',padx=(12,6),pady=7)
        self.verbosity_var=tk.StringVar(value='Adaptive (Silence when clean)')
        self.verbosity_combo=ttk.Combobox(cfg_bar,textvariable=self.verbosity_var,values=['Adaptive (Silence when clean)','Concise (Pro Coach)','Detailed (Novice)'],state='readonly',width=27)
        self.verbosity_combo.pack(side='left',pady=7)
        self.verbosity_combo.bind('<<ComboboxSelected>>',self._on_verbosity_change)
        tk.Label(cfg_bar,text='VOICE',bg='#222830',fg='#b8c7d9',font=('Segoe UI',8,'bold')).pack(side='left',padx=(16,6),pady=7)
        self.voice_var=tk.StringVar(value=(list(Voice.VOICE_LABELS.keys())[0] if self.voice.mode.startswith('Natural') else 'Windows default voice'))
        self.voice_combo=ttk.Combobox(cfg_bar,textvariable=self.voice_var,values=self.voice.voices(),state='readonly',width=25)
        self.voice_combo.pack(side='left',pady=7)
        self.voice_combo.bind('<<ComboboxSelected>>',self._on_voice_change)
        tk.Label(cfg_bar,text='UNITS',bg='#222830',fg='#b8c7d9',font=('Segoe UI',8,'bold')).pack(side='left',padx=(14,6),pady=7)
        self.unit_var=tk.StringVar(value='MPH')
        self.unit_combo=ttk.Combobox(cfg_bar,textvariable=self.unit_var,values=['MPH','km/h'],state='readonly',width=7)
        self.unit_combo.pack(side='left',pady=7)
        self.unit_combo.bind('<<ComboboxSelected>>',self._on_unit_change)
        self.call_speed_var=tk.BooleanVar(value=True)
        self.call_speed_chk=tk.Checkbutton(cfg_bar,text='Call Corner Speed',variable=self.call_speed_var,command=self._on_call_speed_change,bg='#222830',fg='#eef3f8',selectcolor='#12161b',activebackground='#222830',activeforeground='white',font=('Segoe UI',9,'bold'))
        self.call_speed_chk.pack(side='left',padx=(12,4),pady=7)
        self.voice_hint=tk.Label(cfg_bar,text=('● Natural Neural active: '+self.voice.edge_voice if self.voice.edge_available() and self.voice.mode.startswith('Natural') else '● Windows voice active'),bg='#222830',fg='#3fb950' if self.voice.edge_available() else '#e5b94c',font=('Segoe UI',8,'bold'));self.voice_hint.pack(side='left',padx=12,pady=7)
        self.session_lbl=tk.Label(self.live,text='',bg='#12161b',fg='#9fb0c2',font=('Consolas',9),justify='left');self.session_lbl.pack(anchor='w',padx=18,pady=(2,4))
    def _on_voice_change(self,e=None):
        self.voice.set_voice(self.voice_var.get())
        if getattr(self, 'live_ai', None) is not None:
            self.live_ai.set_voice_name(match_gemini_voice_for_edge_voice(self.voice_var.get()))
        if hasattr(self,'voice_hint'):
            self.voice_hint.config(text=('● Natural Neural active: '+self.voice.edge_voice if self.voice.edge_available() and self.voice.mode.startswith('Natural') else '● Windows voice active'),fg='#3fb950' if self.voice.edge_available() else '#d29922')
        if self.model.ready:
            self.prewarm_voice_for_model(len(self.model.corners))
    def _on_verbosity_change(self,e=None):
        val=self.verbosity_var.get()
        if 'Adaptive' in val or 'Silence' in val: self.coach.verbosity='adaptive'
        elif 'Detailed' in val: self.coach.verbosity='detailed'
        else: self.coach.verbosity='concise'
        self.log('COACH_VERBOSITY',f'coaching mode set to {self.coach.verbosity}')
    def _on_unit_change(self,e=None):
        val=str(self.unit_var.get() or 'MPH').strip().lower()
        su='kmh' if 'km' in val else 'mph'
        self.speed_unit=su
        if hasattr(self,'coach') and self.coach:
            self.coach.speed_unit=su
        if hasattr(self,'cockpit_gauges') and self.cockpit_gauges:
            self.cockpit_gauges.set_speed_unit(su)
        if getattr(self,'model',None) and getattr(self.model,'ready',False):
            cp=getattr(getattr(self,'coach',None),'car_profile',None)
            self.walkthrough_data=get_track_walkthrough_data(self.model,car_profile=cp,speed_unit=su)
            if getattr(self,'review',None):
                m_r,drv,tgt,_old_l,src=self.review
                new_l=analyze_with_unit(drv,m_r,tgt if tgt else None,speed_unit=su)
                self.review=(m_r,drv,tgt,new_l,src)
            self.prewarm_voice_for_model(len(self.model.corners))
        if hasattr(self,'review_sidebar'):
            self.update_review_sidebar()
        self.log('SPEED_UNIT',f'display & voice speed unit set to {self._speed_label()}')
    def _on_call_speed_change(self):
        enabled=bool(self.call_speed_var.get())
        self.announce_corner_speed=enabled
        if hasattr(self,'coach') and self.coach:
            self.coach.announce_corner_speed=enabled
        self.log('CALL_SPEED',f'corner speed voice callouts {"ON" if enabled else "OFF"}')
    def build_lingo(self):
        wrap=tk.Frame(self.lingo_tab,bg='#0f151c');wrap.pack(fill='both',expand=True,padx=12,pady=12)
        sbar=tk.Scrollbar(wrap);sbar.pack(side='right',fill='y')
        txt=tk.Text(wrap,bg='#081018',fg='#dbe7f3',font=('Segoe UI',10),wrap='word',yscrollcommand=sbar.set,padx=18,pady=14,highlightthickness=0)
        txt.pack(side='left',fill='both',expand=True);sbar.config(command=txt.yview)

        txt.tag_configure('title',font=('Segoe UI',15,'bold'),foreground='#58a6ff',spacing1=4,spacing3=8)
        txt.tag_configure('section',font=('Segoe UI',12,'bold'),foreground='#7ee787',spacing1=14,spacing3=6)
        txt.tag_configure('term',font=('Segoe UI',10,'bold'),foreground='#f0883e')
        txt.tag_configure('desc',font=('Segoe UI',10),foreground='#c9d1d9',spacing3=6)

        guide=[
            ('title','AI RACE INSTRUCTOR — RACING LINGO & HUD GUIDE\n\n'),
            ('section','1. ON-TRACK 3D VISUAL ELEMENTS & HUD OVERLAY\n'),
            ('term','• Top HUD Bar (Large Turn Number Badge & MPH Speed Readout):\n'),
            ('desc','  Displays the upcoming corner number in large gold lettering (e.g., TURN 5 LEFT), corner strategy ([EXIT PRIORITY], [SACRIFICE], or [BALANCED]), live speed feedback status (GREEN / YELLOW / RED), plus TARGET speed in MPH, recommended GEAR, your CURRENT speed in MPH, delta, and NEXT CORNER distance in meters.\n\n'),
            ('term','• 3D Threshold Braking Gate (The Rectangles across the track):\n'),
            ('desc','  A 3D rectangular wireframe arch across the asphalt with upright diamond posts on the track edges. It marks the exact Threshold Braking Point where you must begin maximum straight-line braking.\n  - Orange color: Approaching the braking zone (~18-70m away). Prepare to brake.\n  - Bright Red color: Active threshold braking point (<18m). Hit full brake pressure now!\n\n'),
            ('term','• The 4 Small Rectangles on HUD (Tire Thermal Monitor):\n'),
            ('desc','  Located on the top-right of the in-game HUD overlay, representing the 4 tires (FL, FR, RL, RR) with real-time core temperatures and color coding:\n  - Cold Blue (<70°C): Cold tires with reduced grip. Warm them up before pushing hard.\n  - Optimal Green (70°C–95°C): Peak operating temperature and maximum mechanical grip.\n  - Warm Yellow (95°C–103°C): Getting hot. Be smooth with inputs to prevent slide scrub.\n  - Overheating Red (>103°C): Severe overheating. Tires will grease and lose adhesion.\n\n'),
            ('term','• G-G Traction / Friction Circle & The Blue Dot (HUD Right):\n'),
            ('desc','  The circular gauge shows total grip utilization across lateral (cornering) and longitudinal (braking/acceleration) G-forces. The little circle inside is your live G vector:\n  - Blue / Cyan Dot: Low grip load (<0.65G) — cruising on straights or relaxed transitions.\n  - Yellow / Gold Dot: Moderate tire load (0.65G–0.90G) — brisk cornering.\n  - Bright Green Dot: Peak grip utilization (>0.90G) — driving right on the tire adhesion limit!\n\n'),
            ('term','• 3D Turn-In Marker (The Cyan Diamond on track edge):\n'),
            ('desc','  A cyan diamond post located at the track limits with a green pointer aiming toward the apex. It shows the exact reference point where you initiate steering into the corner.\n\n'),
            ('term','• 3D Dynamic Racing Line Ribbon:\n'),
            ('desc','  Flat asphalt ribbon showing the optimal line. Green = acceleration zone; Orange/Yellow = deceleration / trail braking zone; Red = heavy threshold braking zone.\n\n'),
            ('term','• Translucent Ghost Car:\n'),
            ('desc','  A ghost wireframe car replaying your session fastest reference lap in real time to show your live time delta.\n\n'),
            ('section','2. DRIVING INSTRUCTOR TERMINOLOGY (RACING LINGO)\n'),
            ('term','• Corner Approach Speed Callout ("Turn 5: target 58 MPH, Gear 3."):\n'),
            ('desc','  Spoken while approaching a braking zone before the turn so you know the exact target apex speed and gear ahead of time—helping you judge braking pressure reliably even without motion cues.\n\n'),
            ('term','• Apex / Clipping Point:\n'),
            ('desc','  The innermost point of the driving line through a curve. "Late apex" means clipping the inside curb deeper into the turn, allowing you to straighten the car earlier and get on the power sooner for a following straight.\n\n'),
            ('term','• Threshold Braking ("Brake now!"):\n'),
            ('desc','  Applying maximum braking force immediately in a straight line right up to the limit of tire lockup or ABS activation, maximizing deceleration.\n\n'),
            ('term','• Hit Harder ("Hit harder."):\n'),
            ('desc','  A load-cell brake pedal coaching cue that fires on heavy braking corners when your initial brake application ramps up too slowly or hesitantly (lazy pressure build). Strike the brake pedal firmly and immediately to reach threshold stopping power right at the brake marker—stopping distance is shortest when full pressure hits early before you trail off into the turn.\n\n'),
            ('term','• Trail Braking & Bleed Slow ("Bleed off the brake" / "Bleed slow."):\n'),
            ('desc','  Gradually and smoothly releasing the brake pedal as you steer towards the apex. This keeps front tire weight loaded for crisp turn-in rotation while transitioning from straight-line braking grip to lateral cornering grip. If the coach warns "Bleed slow.", you dumped brake pressure off too abruptly mid-turn-in, snapping weight off the front tires.\n\n'),
            ('term','• String Theory & Unwind ("Unwind the wheel, then squeeze power" / "Unwind."):\n'),
            ('desc','  Imagine an invisible string tied from the bottom of your steering wheel to the throttle pedal. When the wheel is turned sharply, the string is tight and you cannot depress the throttle. As you straighten ("unwind") the wheel on corner exit, the string loosens and you progressively squeeze down full throttle. Hearing "Unwind." mid-corner means front tire scrub/slip is saturated—open the steering lock slightly to restore front grip.\n\n'),
            ('term','• Front Lock ("Front lock! Release brake slightly"):\n'),
            ('desc','  The front tires have locked or slid faster than the car under braking, creating sudden understeer (the car slides straight ahead). Ease pedal pressure 5-10% to restore tire rotation and steering grip.\n\n'),
            ('term','• Rear Lock ("Rear lock! Ease off the brake!"):\n'),
            ('desc','  The rear tires have locked under braking. Rear tire lockup instantly destabilizes the car and causes snap oversteer / spins. Immediately ease off the brake pedal!\n\n'),
            ('term','• Spin Detection ("Spinning! Both feet in!"):\n'),
            ('desc','  The #1 golden safety rule taught in all professional racing academies: if the car begins an uncontrollable spin, immediately slam both feet to the floor (left foot clutch all the way in, right foot brake locked). This prevents engine stalling and locks all 4 tires so the car slides in a predictable straight trajectory rather than darting sideways into traffic.\n\n'),
            ('term','• Overslowed:\n'),
            ('desc','  You braked too early or too hard, dropping below the corner\'s potential minimum rolling speed and surrendering free lap time.\n\n'),
            ('term','• Understeer ("Push") vs. Oversteer ("Loose"):\n'),
            ('desc','  - Understeer: Front tires run out of grip before rear tires; car pushes wide of your intended line.\n  - Oversteer: Rear tires lose grip first; the rear slides outward and rotates the car rapidly.\n\n'),
            ('term','• Exit Priority:\n'),
            ('desc','  A corner immediately leading onto a long straightaway. Maximizing exit speed here is far more valuable than carrying late entry speed, because every extra MPH of exit speed is carried all the way down the straight.\n\n'),
            ('term','• Sacrifice Corner:\n'),
            ('desc','  The first corner in a complex (e.g. chicane or Esses) where you intentionally compromise your entry or exit speed to place the car in the ideal position for the crucial next corner.\n\n'),
            ('term','• Delta / Lap Delta:\n'),
            ('desc','  The live difference in lap time between your current run and your session best lap (e.g. -0.35s = faster / green; +0.42s = slower / red).\n\n'),
        ]
        for tag,t in guide: txt.insert('end',t,tag)
        txt.config(state='disabled')
    def build_review(self):
        top_bar=tk.Frame(self.review_tab,bg='#0f151c')
        top_bar.pack(fill='x',padx=12,pady=(8,4))
        self.mode_btn_rev=tk.Button(top_bar,text='📊 LAP TELEMETRY REVIEW',command=lambda:self.switch_review_mode('review'),bg='#1f6feb',fg='white',relief='flat',font=('Segoe UI',9,'bold'),padx=12,pady=6)
        self.mode_btn_rev.pack(side='left',padx=3)
        self.mode_btn_walk=tk.Button(top_bar,text='🎙️ PRE-RUN TRACK WALK',command=lambda:self.switch_review_mode('walkthrough'),bg='#21262d',fg='white',relief='flat',font=('Segoe UI',9,'bold'),padx=12,pady=6)
        self.mode_btn_walk.pack(side='left',padx=3)
        self.mode_btn_brief=tk.Button(top_bar,text='🏁 PRE-SESSION BRIEFING',command=self.play_track_briefing,bg='#30363d',fg='white',relief='flat',font=('Segoe UI',9,'bold'),padx=10,pady=6)
        self.mode_btn_brief.pack(side='left',padx=3)
        self.mode_btn_mute=tk.Button(top_bar,text='🔇 MUTE COACH',command=self.stop_cockpit_review_voice,bg='#da3633',fg='white',relief='flat',font=('Segoe UI',9,'bold'),padx=10,pady=6)
        self.mode_btn_mute.pack(side='left',padx=3)

        for txt,cmd,col in [('LOAD LATEST LAP',self.load_latest_lap,'#238636'),('LOAD STUDENT',self.load_student,'#30363d'),('LOAD REFERENCE',self.load_reference,'#30363d'),('ANALYZE',self.analyze,'#1f6feb')]:
            tk.Button(top_bar,text=txt,command=cmd,bg=col,fg='white',relief='flat',font=('Segoe UI',9),padx=10,pady=6).pack(side='left',padx=3)

        self.rstatus=tk.Label(top_bar,text='Load a completed lap or start Pre-Run Walkthrough.',bg='#0f151c',fg='#8b949e',font=('Segoe UI',9))
        self.rstatus.pack(side='right',padx=6)

        body=tk.Frame(self.review_tab,bg='#0f151c')
        body.pack(fill='both',expand=True,padx=12,pady=4)

        canvas_container=tk.Frame(body,bg='#081018',highlightbackground='#30363d',highlightthickness=1)
        canvas_container.pack(side='left',fill='both',expand=True)

        vbar=tk.Frame(canvas_container,bg='#161b22')
        vbar.pack(fill='x',side='top',padx=0,pady=0)

        tk.Button(vbar,text='◀ PREV TURN',command=self.prev_corner,bg='#21262d',fg='white',relief='flat',font=('Segoe UI',8,'bold'),padx=8,pady=4).pack(side='left',padx=(6,2),pady=4)
        self.turn_combobox_var=tk.StringVar(value='All Track')
        self.turn_selector=ttk.Combobox(vbar,textvariable=self.turn_combobox_var,state='readonly',width=14,font=('Segoe UI',8))
        self.turn_selector['values']=['All Track']
        self.turn_selector.pack(side='left',padx=2,pady=4)
        self.turn_selector.bind('<<ComboboxSelected>>',self._on_turn_selected)

        tk.Button(vbar,text='NEXT TURN ▶',command=self.next_corner,bg='#21262d',fg='white',relief='flat',font=('Segoe UI',8,'bold'),padx=8,pady=4).pack(side='left',padx=2,pady=4)
        tk.Button(vbar,text='🎯 FOCUS CORNER',command=self.focus_current_corner,bg='#1f6feb',fg='white',relief='flat',font=('Segoe UI',8,'bold'),padx=8,pady=4).pack(side='left',padx=(6,2),pady=4)

        tk.Button(vbar,text='➕ ZOOM IN',command=self.zoom_in,bg='#21262d',fg='white',relief='flat',font=('Segoe UI',8),padx=8,pady=4).pack(side='left',padx=(10,2),pady=4)
        tk.Button(vbar,text='➖ ZOOM OUT',command=self.zoom_out,bg='#21262d',fg='white',relief='flat',font=('Segoe UI',8),padx=8,pady=4).pack(side='left',padx=2,pady=4)
        tk.Button(vbar,text='⛶ FIT TRACK',command=self.reset_view,bg='#21262d',fg='white',relief='flat',font=('Segoe UI',8),padx=8,pady=4).pack(side='left',padx=2,pady=4)

        self.zoom_lbl=tk.Label(vbar,text='Zoom: 100%',bg='#161b22',fg='#8b949e',font=('Segoe UI',8))
        self.zoom_lbl.pack(side='left',padx=8)

        tk.Label(vbar,text='💡 Scroll: Zoom • Drag: Pan • Click Apex: Focus',bg='#161b22',fg='#58a6ff',font=('Segoe UI',8)).pack(side='right',padx=8)

        self.canvas=tk.Canvas(canvas_container,bg='#081018',highlightthickness=0)
        self.canvas.pack(fill='both',expand=True)
        self.canvas.bind('<Configure>',lambda e:self.draw_review())
        self.canvas.bind('<ButtonPress-1>',self._on_canvas_press)
        self.canvas.bind('<B1-Motion>',self._on_canvas_drag)
        self.canvas.bind('<ButtonRelease-1>',self._on_canvas_release)
        self.canvas.bind('<MouseWheel>',self._on_canvas_wheel)
        self.canvas.bind('<Button-4>',lambda e:self._zoom_at(e.x,e.y,1.25))
        self.canvas.bind('<Button-5>',lambda e:self._zoom_at(e.x,e.y,0.8))

        self.review_sidebar=tk.Frame(body,bg='#141c25',width=440)
        self.review_sidebar.pack(side='right',fill='y',padx=(8,0))
        self.review_sidebar.pack_propagate(False)

        self.rmsg=tk.Label(self.review_sidebar,text='',bg='#141c25',fg='white') # compatibility
        self.update_review_sidebar()
    def build_diag(self):
        top=tk.Frame(self.diag_tab,bg='#0f151c');top.pack(fill='x',padx=12,pady=10);self.dstatus=tk.Label(top,text='Pipeline not connected',bg='#0f151c',fg='#d29922',font=('Consolas',11));self.dstatus.pack(side='left');tk.Button(top,text='CLEAR',command=lambda:self.diagbox.delete('1.0','end'),bg='#30363d',fg='white',relief='flat').pack(side='right');self.diagbox=tk.Text(self.diag_tab,bg='#081018',fg='#dbe7f3',font=('Consolas',9));self.diagbox.pack(fill='both',expand=True,padx=12,pady=(0,12))
    def toggle_session(self):
        self.session_active = not getattr(self, 'session_active', False)
        if self.session_active:
            if hasattr(self, 'session_btn'): self.session_btn.config(text='⏹ STOP SESSION', bg='#da3633')
            if hasattr(self, 'session_status_lbl'): self.session_status_lbl.config(text='● RECORDING ACTIVE', fg='#3fb950')
            if hasattr(self, 'session') and hasattr(self.session, 'fsm'): self.session.fsm.launched = True
            self.log('SESSION_STARTED', 'Driver manually started session recording')
            self.coach_online_announced = False
            ai = getattr(self, 'live_ai', None)
            if ai is not None and ai.has_key and not getattr(self, '_user_muted_live_mic', False):
                ai.set_mic_enabled(True)
            if self._is_live_ai_primary_voice():
                if hasattr(self, 'voice') and self.voice:
                    self.voice.clear()
                drill = ai.get_status().get('current_drill') or 'smooth braking and clean apexes'
                ai.trigger_proactive_checkin(
                    f"[SESSION STARTED] Driver just clicked START SESSION on {self.active_track or 'track'}. "
                    f"Active drill: {drill}. Give a crisp 1-sentence pit-radio check-in confirming you're live with them."
                )
            elif hasattr(self, 'voice') and self.voice:
                self.voice.say('Session started. Coach active.', priority=True)
        else:
            if hasattr(self, 'session_btn'): self.session_btn.config(text='▶ START SESSION', bg='#238636')
            if hasattr(self, 'session_status_lbl'): self.session_status_lbl.config(text='○ STANDBY', fg='#d29922')
            if hasattr(self, 'session'):
                self.session.flush()
                if hasattr(self.session, 'fsm'): self.session.fsm.launched = False
            self.log('SESSION_STOPPED', 'Driver manually stopped session')
            if not self._is_live_ai_primary_voice() and hasattr(self, 'voice') and self.voice:
                self.voice.say('Session stopped.', priority=False)
    def toggle_coaching(self):
        self.coach.enabled=not self.coach.enabled
        if hasattr(self,'voice') and self.voice: self.voice.clear()
        if self.coach.enabled:
            if hasattr(self,'coach_btn'): self.coach_btn.config(text='MUTE VOICE',bg='#30363d')
            if hasattr(self,'coach_status_lbl'): self.coach_status_lbl.config(text='● VOICE COACHING ACTIVE',fg='#3fb950')
            self.log('COACHING_RESUMED','voice instructor enabled')
        else:
            if hasattr(self,'coach_btn'): self.coach_btn.config(text='▶ UNMUTE VOICE',bg='#238636')
            if hasattr(self,'coach_status_lbl'): self.coach_status_lbl.config(text='○ VOICE MUTED (TELEMETRY & LINE RUNNING)',fg='#d29922')
            self.coach.last_message='Voice muted. Optimal line and telemetry recording continue.';self.log('COACHING_STOPPED','voice instructor muted; telemetry and line continue')
    def toggle_racing_line(self):
        self.show_racing_line=not getattr(self,'show_racing_line',True)
        if self.show_racing_line:
            if hasattr(self,'line_btn'): self.line_btn.config(text='HIDE RACING LINE',bg='#30363d')
            if hasattr(self,'line_status_lbl'): self.line_status_lbl.config(text='● LINE ON',fg='#3fb950')
            self.log('RACING_LINE','3D optimal racing line ribbon enabled')
        else:
            if hasattr(self,'line_btn'): self.line_btn.config(text='SHOW RACING LINE',bg='#238636')
            if hasattr(self,'line_status_lbl'): self.line_status_lbl.config(text='○ LINE OFF',fg='#8b949e')
            self.log('RACING_LINE','3D optimal racing line ribbon disabled')
    def check_inputs(self):
        # 1. Process command file sent from Assetto Corsa CSP Lua overlay
        for sdir in STATE_DIRS:
            cmd_file = os.path.join(sdir, 'cmd.json')
            if os.path.exists(cmd_file):
                try:
                    with open(cmd_file, 'r', encoding='utf-8') as f:
                        d = json.load(f)
                    os.remove(cmd_file)
                    self._active_state_dir = sdir
                    cmd = d.get('cmd')
                    cmd_id = str(d.get('cmd_id', '') or '')
                    if cmd_id and cmd_id == getattr(self, 'last_cmd_id', ''):
                        continue
                    if cmd_id:
                        self.last_cmd_id = cmd_id
                    if cmd == 'toggle_voice':
                        self.toggle_coaching()
                    elif cmd == 'toggle_mic':
                        self.toggle_live_mic()
                    elif cmd == 'toggle_line':
                        self.toggle_racing_line()
                    elif cmd == 'enable_line' and not getattr(self, 'show_racing_line', True):
                        self.toggle_racing_line()
                    elif cmd == 'disable_line' and getattr(self, 'show_racing_line', True):
                        self.toggle_racing_line()
                except Exception:
                    pass
        # 2. Check DirectInput joystick / racing wheel button presses (seeded on first poll to avoid boot false-toggles)
        if winmm and JOYINFOEX:
            now = time.time()
            seeded = getattr(self, '_joy_seeded', None)
            if seeded is None:
                seeded = set()
                self._joy_seeded = seeded
            for dev in (0, 1):
                try:
                    ji = JOYINFOEX()
                    ji.dwSize = ctypes.sizeof(JOYINFOEX)
                    ji.dwFlags = 0xFF
                    if winmm.joyGetPosEx(dev, ctypes.byref(ji)) == 0:
                        curr_b = int(ji.dwButtons or 0)
                        if curr_b == 0xFFFFFFFF:
                            continue
                        if dev not in seeded:
                            self.last_joy_buttons[dev] = curr_b
                            seeded.add(dev)
                            continue
                        prev_b = self.last_joy_buttons.get(dev, 0)
                        pressed = curr_b & (~prev_b)
                        self.last_joy_buttons[dev] = curr_b
                        if pressed:
                            for bit in range(32):
                                if (pressed >> bit) & 1:
                                    self.log('WHEEL_BUTTON', f'Device {dev} Button {bit} pressed')
                                    lt = getattr(self, 'latest_telemetry', None)
                                    is_stopped = lt is None or getattr(lt, 'speed', 0.0) < 5.0
                                    is_straight = lt is not None and abs(self.coach._steer_deg(lt)) < 12.0
                                    can_toggle_wheel = is_stopped or is_straight
                                    # L2 is Button 7 on Fanatec / standard wheels (bit 7)
                                    if bit in (7, 8) and can_toggle_wheel and (now - self.last_wheel_toggle['l2'] > 0.4):
                                        self.last_wheel_toggle['l2'] = now
                                        self.toggle_coaching()
                                    # R2 is Button 6 on Fanatec / standard wheels (bit 6)
                                    elif bit in (6,) and can_toggle_wheel and (now - self.last_wheel_toggle['r2'] > 0.4):
                                        self.last_wheel_toggle['r2'] = now
                                        self.toggle_racing_line()
                except Exception:
                    pass
    def _latest_cached_model_path(self):
        files = [f for f in glob.glob(os.path.join(self.cache_dir, '*.json')) if os.path.isfile(f)]
        if not files:
            return None
        files.sort(key=os.path.getmtime, reverse=True)
        return files[0]

    def load_latest_lap(self):
        candidates=sorted(glob.glob(os.path.join(LOGS,'*_lap*_*.csv')),key=os.path.getmtime,reverse=True)
        candidates=[p for p in candidates if '_partial' not in p.lower()]
        if not candidates:
            self.rstatus.config(text='No completed lap CSV found in logs.'); return
        p=candidates[0]; self.student=load_csv(p); self.student_path=p
        self.rstatus.config(text=f'Student: {os.path.basename(p)} • {len(self.student)} samples • Analyzing...')
        self.analyze()

    def auto_init_review(self):
        """Auto-populate review with fastest/latest lap or most recent cached track model."""
        try:
            candidates=sorted(glob.glob(os.path.join(LOGS,'*_lap*_*.csv')),key=os.path.getmtime,reverse=True)
            candidates=[p for p in candidates if '_partial' not in p.lower()]
            if candidates:
                self.load_latest_lap()
                return
            cache_file=self._latest_cached_model_path()
            if cache_file and os.path.exists(cache_file):
                tm=TrackModel()
                if tm.load_cache(cache_file):
                    self.model=tm
                    cp=getattr(getattr(self,'coach',None),'car_profile',None)
                    self.walkthrough_data=get_track_walkthrough_data(tm,car_profile=cp,speed_unit=self._speed_unit())
                    self.walkthrough_idx=0
                    self.ri=0
                    c_vals=['All Track']+[f'Turn {c.number}' for c in tm.corners]
                    self.turn_selector['values']=c_vals
                    self.turn_combobox_var.set('All Track')
                    self.switch_review_mode('walkthrough')
                    self.draw_review()
                    self.update_review_sidebar()
                    self._review_version=int(getattr(self,'_review_version',0) or 0)+1
                    self.rstatus.config(text=f'Ready: {tm.track} • {len(tm.corners)} turns loaded for Pre-Run Walkthrough')
        except Exception as e:
            self.log('AUTO_INIT_REVIEW_ERR',repr(e))

    def load_review_file(self, p):
        if p and os.path.exists(p):
            self.student=load_csv(p)
            self.student_path=p
            self.analyze()

    def load_student(self):
        p=filedialog.askopenfilename(filetypes=[('CSV','*.csv')]);
        if p:
            self.student=load_csv(p);self.student_path=p;self.rstatus.config(text=f'Student: {os.path.basename(p)} • {len(self.student)} samples • {coverage(self.student)*100:.1f}% coverage')
            self.analyze()
    def load_reference(self):
        p=filedialog.askopenfilename(filetypes=[('CSV','*.csv')]);
        if p:
            self.reference=load_csv(p);self.reference_path=p;self.rstatus.config(text=f'Reference: {os.path.basename(p)} • {len(self.reference)} samples • {coverage(self.reference)*100:.1f}% coverage')
    def analyze(self):
        try:
            d=getattr(self,'student',[])
            if len(d)<200:
                candidates=sorted(glob.glob(os.path.join(LOGS,'*_lap*_*.csv')),key=os.path.getmtime,reverse=True)
                candidates=[p for p in candidates if '_partial' not in p.lower()]
                if candidates:
                    d=load_csv(candidates[0]); self.student=d; self.student_path=candidates[0]
            if len(d)<200:self.rstatus.config(text='Need at least 200 student samples.');return
            if coverage(d)<.75:self.rstatus.config(text=f'Student telemetry covers only {coverage(d)*100:.1f}% of a lap.');return
            if self.reference and coverage(self.reference)<.75:self.rstatus.config(text=f'Reference telemetry covers only {coverage(self.reference)*100:.1f}% of a lap.');return
            track_name = getattr(d[0], 'track', '')
            lay = _norm_layout(getattr(d[0], 'layout', ''))
            tkey = _make_track_key(track_name, lay)
            m=TrackModel()
            ok = False
            cp_file = self._cache_path(tkey)
            if os.path.isfile(cp_file):
                ok = m.load_cache(cp_file)
            if not ok and not lay:
                ok=m.load(track_name)
            if not ok and self.reference: ok=m.build_from_rows(self.reference,track_name)
            if not m.ready: ok=m.build_from_rows(d,track_name)
            if not m.ready or len(m.corners)<1:self.rstatus.config(text='Could not build usable track geometry from this telemetry.');return
            cp=getattr(getattr(self,'coach',None),'car_profile',None)
            if cp is not None:
                try: m.car_profile = cp
                except Exception: pass
            driver=[r for r in d if abs(r.x)+abs(r.z)>.01]
            target=self.reference if self.reference else None
            if target: target=[r for r in target if abs(r.x)+abs(r.z)>.01]
            su=self._speed_unit()
            lessons=analyze_with_unit(driver,m,target,speed_unit=su)
            self.review=(m,driver,target or [],lessons,'reference telemetry' if target else 'student telemetry + track geometry')
            self.walkthrough_data=get_track_walkthrough_data(m,car_profile=cp,speed_unit=su)
            self._review_version=int(getattr(self,'_review_version',0) or 0)+1
            self.ri=0
            self.walkthrough_idx=0

            # Rank top time-loss opportunities
            ranked=sorted(lessons,key=lambda x:getattr(x,'impact_score',0.0),reverse=True)
            self.top_opportunities=[x for x in ranked if getattr(x,'time_loss_est',0.0)>0.05][:3]
            if not self.top_opportunities and ranked:
                self.top_opportunities=ranked[:3]

            # Populate corner selector dropdown
            c_vals=['All Track']+[f'Turn {c.number}' for c in m.corners]
            self.turn_selector['values']=c_vals
            self.turn_combobox_var.set(f'Turn {m.corners[0].number}')

            self.rstatus.config(text=f'{track_name} • {len(m.corners)} corners • {len(lessons)} lessons')
            self.log('REVIEW_ANALYZED',f'{track_name}: {len(m.corners)} corners, {len(lessons)} lessons')

            # Auto-focus on #1 opportunity if present, else turn 1
            if self.top_opportunities:
                top_turn=self.top_opportunities[0].number
                for idx,c in enumerate(m.corners):
                    if c.number==top_turn:
                        self.ri=idx
                        break
            self.focus_corner(self.ri,target_zoom=5.0)
            self.update_review_sidebar()
            self.draw_review()
        except Exception as e:
            self.rstatus.config(text='Analysis failed — see Diagnostics.')
            self.log('REVIEW_ERROR',repr(e))

    def switch_review_mode(self,mode):
        self.review_mode=mode
        if mode=='review':
            self.mode_btn_rev.config(bg='#1f6feb',fg='white')
            self.mode_btn_walk.config(bg='#21262d',fg='white')
            if hasattr(self,'walkthrough_playing') and self.walkthrough_playing:
                self.pause_walkthrough()
        else:
            self.mode_btn_rev.config(bg='#21262d',fg='white')
            self.mode_btn_walk.config(bg='#1f6feb',fg='white')
            m=None
            if self.review: m=self.review[0]
            elif self.model and self.model.ready: m=self.model
            if not m:
                cache_file=self._latest_cached_model_path()
                if cache_file and os.path.exists(cache_file):
                    tm=TrackModel()
                    if tm.load_cache(cache_file):
                        self.model=tm
                        m=tm
            cp=getattr(getattr(self,'coach',None),'car_profile',None)
            if m and not self.walkthrough_data:
                self.walkthrough_data=get_track_walkthrough_data(m,car_profile=cp,speed_unit=self._speed_unit())
            if m and hasattr(self,'turn_selector'):
                c_vals=['All Track']+[f'Turn {c.number}' for c in m.corners]
                self.turn_selector['values']=c_vals
            if self.walkthrough_data:
                self.walkthrough_idx=0
                self.focus_corner(0,target_zoom=5.5)
                self.play_walkthrough_audio()
        self.update_review_sidebar()
        self.draw_review()

    def _zoom_at(self,mx,my,factor):
        new_zoom=max(1.0,min(30.0,self.review_zoom*factor))
        if abs(new_zoom-self.review_zoom)>0.01:
            eff=new_zoom/self.review_zoom
            cw=max(100,self.canvas.winfo_width())
            ch=max(100,self.canvas.winfo_height())
            self.review_pan_x=(mx-cw/2)+(self.review_pan_x-(mx-cw/2))*eff
            self.review_pan_y=(my-ch/2)+(self.review_pan_y-(my-ch/2))*eff
            self.review_zoom=new_zoom
            if hasattr(self,'zoom_lbl'):
                self.zoom_lbl.config(text=f'Zoom: {int(self.review_zoom*100)}%')
            self.draw_review()

    def zoom_in(self):
        cw=max(100,self.canvas.winfo_width())
        ch=max(100,self.canvas.winfo_height())
        self._zoom_at(cw/2,ch/2,1.35)

    def zoom_out(self):
        cw=max(100,self.canvas.winfo_width())
        ch=max(100,self.canvas.winfo_height())
        self._zoom_at(cw/2,ch/2,1/1.35)

    def reset_view(self):
        self.review_zoom=1.0
        self.review_pan_x=0.0
        self.review_pan_y=0.0
        if hasattr(self,'zoom_lbl'): self.zoom_lbl.config(text='Zoom: 100%')
        if hasattr(self,'turn_combobox_var'): self.turn_combobox_var.set('All Track')
        self.draw_review()

    def focus_corner(self,idx,target_zoom=5.0):
        m=None
        if self.review: m=self.review[0]
        elif self.model and self.model.ready: m=self.model
        if not m or not m.ready or not m.corners: return
        idx=idx%len(m.corners)
        c=m.corners[idx]
        pt=m.target_at(c.apex)
        if not pt: return

        # Bounding box of full track
        pts=[(p[0],p[2]) for p in m.points]
        if not pts: return
        xs=[p[0] for p in pts]; zs=[p[1] for p in pts]
        min_x,max_x=min(xs),max(xs)
        min_z,max_z=min(zs),max(zs)
        sx=max(1.0,max_x-min_x); sz=max(1.0,max_z-min_z)

        cw=max(100,self.canvas.winfo_width())
        ch=max(100,self.canvas.winfo_height())
        sc0=min((cw-80.0)/sx,(ch-80.0)/sz)
        scale=sc0*target_zoom

        cx=(min_x+max_x)/2.0
        cz=(min_z+max_z)/2.0

        self.review_zoom=target_zoom
        self.review_pan_x=-(pt[0]-cx)*scale
        self.review_pan_y=-(pt[2]-cz)*scale
        if hasattr(self,'zoom_lbl'):
            self.zoom_lbl.config(text=f'Zoom: {int(self.review_zoom*100)}%')
        if hasattr(self,'turn_combobox_var'):
            self.turn_combobox_var.set(f'Turn {c.number}')
        self.draw_review()

    def focus_current_corner(self):
        idx = self.walkthrough_idx if self.review_mode=='walkthrough' else self.ri
        self.focus_corner(idx,target_zoom=5.5)

    def prev_corner(self):
        m=None
        if self.review: m=self.review[0]
        elif self.model and self.model.ready: m=self.model
        if not m or not m.corners: return
        n=len(m.corners)
        if self.review_mode=='walkthrough':
            self.walkthrough_idx=(self.walkthrough_idx-1)%n
            self.focus_corner(self.walkthrough_idx,target_zoom=5.5)
            self.play_walkthrough_audio()
        else:
            self.ri=(self.ri-1)%n
            self.focus_corner(self.ri,target_zoom=5.0)
        self.update_review_sidebar()

    def next_corner(self):
        m=None
        if self.review: m=self.review[0]
        elif self.model and self.model.ready: m=self.model
        if not m or not m.corners: return
        n=len(m.corners)
        if self.review_mode=='walkthrough':
            self.walkthrough_idx=(self.walkthrough_idx+1)%n
            self.focus_corner(self.walkthrough_idx,target_zoom=5.5)
            self.play_walkthrough_audio()
        else:
            self.ri=(self.ri+1)%n
            self.focus_corner(self.ri,target_zoom=5.0)
        self.update_review_sidebar()

    def _on_turn_selected(self,event=None):
        val=self.turn_combobox_var.get()
        if val=='All Track':
            self.reset_view()
            return
        m=None
        if self.review: m=self.review[0]
        elif self.model and self.model.ready: m=self.model
        if not m: return
        for idx,c in enumerate(m.corners):
            if f'Turn {c.number}'==val or val.startswith(f'Turn {c.number} ') or val.startswith(f'Turn {c.number}:'):
                if self.review_mode=='walkthrough':
                    self.walkthrough_idx=idx
                    self.play_walkthrough_audio()
                else:
                    self.ri=idx
                self.focus_corner(idx,target_zoom=5.5)
                self.update_review_sidebar()
                break

    def _on_canvas_press(self,event):
        self.review_drag_start=(event.x,event.y)
        # Check if clicked near an apex marker or large corner number badge
        pts=getattr(self,'_corner_screen_points',None) or []
        best_idx=None
        best_d=24.0
        for sx,sy,num,idx in pts:
            d=math.hypot(event.x-sx,event.y-sy)
            if d<=best_d:
                best_d=d
                best_idx=idx
        if best_idx is not None:
            if self.review_mode=='walkthrough':
                self.walkthrough_idx=best_idx
                self.play_walkthrough_audio()
            else:
                self.ri=best_idx
            self.focus_corner(best_idx,target_zoom=5.5)
            self.update_review_sidebar()
            return

    def _on_canvas_drag(self,event):
        if self.review_drag_start:
            dx=event.x-self.review_drag_start[0]
            dy=event.y-self.review_drag_start[1]
            self.review_pan_x+=dx
            self.review_pan_y+=dy
            self.review_drag_start=(event.x,event.y)
            self.draw_review()

    def _on_canvas_release(self,event):
        self.review_drag_start=None

    def _on_canvas_wheel(self,event):
        factor=1.25 if event.delta>0 else 0.8
        self._zoom_at(event.x,event.y,factor)

    def show_lesson(self):
        self.update_review_sidebar()

    def next_lesson(self):
        self.next_corner()

    def play_review_audio(self):
        if not self.review or not self.review[3]: return
        l=self.review[3]
        x=l[self.ri%len(l)]
        if hasattr(self,'voice') and self.voice:
            self.voice.clear()
            self.voice.say(x.lesson,priority=True)

    def play_walkthrough_audio(self):
        if not self.walkthrough_data: return
        t=self.walkthrough_data[self.walkthrough_idx%len(self.walkthrough_data)]
        spoken=t.get('spoken','')
        if spoken and hasattr(self,'voice') and self.voice:
            self.voice.clear()
            self.voice.say(spoken,priority=True)

    def play_track_briefing(self):
        m = self.review[0] if self.review else (self.model if self.model.ready else None)
        cp = getattr(getattr(self, 'coach', None), 'car_profile', None)
        if m and getattr(m, 'ready', False):
            raw_trk = getattr(m, 'track', '') or getattr(self, 'active_track', '') or 'track'
            tname = raw_trk.replace('_', ' ').title()
            if _is_amp_track(raw_trk):
                script = (
                    "Pre-session briefing for Atlanta Motorsports Park. "
                    "This is a high-commitment, 2.0-mile Tilke circuit with 100 feet of vertical displacement. "
                    "Turn 1 features high-speed downhill compression: hit threshold braking hard, as compression provides extra front grip. "
                    "In Turn 4, drop down into the banked Carousel bowl and be patient before unwinding power. "
                    "Turn 6 is an uphill blind crest: the rear unloads completely—avoid aggressive throttle until the car settles to prevent snap oversteer. "
                    "Turn 16 is your launch onto the front straight: rotate early on trail-brake and commit to 100% throttle before the apex curb. "
                    "Session focus: Hit threshold hard in Turn 1, and bleed off smoothly in Turn 16."
                )
            else:
                script = generate_track_briefing(m, car_profile=cp, speed_unit=self._speed_unit())
        else:
            tname = (getattr(self, 'active_track', '') or 'Track').replace('_', ' ').title()
            script = (
                "No track model is loaded yet. Connect to Assetto Corsa or drive one complete lap "
                "to build the 3D geometry and generate your corner-by-corner briefing."
            )
        if hasattr(self, 'voice') and self.voice:
            self.voice.clear()
            self.voice.say(script, priority=True)
        if hasattr(self, 'rstatus'):
            self.rstatus.config(text=f'Pre-Session Briefing playing for {tname}')

    def play_pit_debrief_audio(self):
        if not hasattr(self, 'last_debrief') or not self.last_debrief: return
        summary = self.last_debrief.get('summary_text', '')
        if summary and hasattr(self, 'voice') and self.voice:
            self.voice.clear()
            self.voice.say(summary, priority=True)

    def toggle_walkthrough_play(self):
        if getattr(self,'walkthrough_playing',False):
            self.pause_walkthrough()
        else:
            self.start_walkthrough()

    def start_walkthrough(self):
        self.walkthrough_playing=True
        if hasattr(self,'wt_play_btn'):
            self.wt_play_btn.config(text='⏸ PAUSE TOUR',bg='#d29922')
        self.focus_corner(self.walkthrough_idx,target_zoom=5.5)
        self.play_walkthrough_audio()
        self._schedule_walkthrough_next()

    def pause_walkthrough(self):
        self.walkthrough_playing=False
        if hasattr(self,'walkthrough_timer') and self.walkthrough_timer:
            try: self.root.after_cancel(self.walkthrough_timer)
            except: pass
            self.walkthrough_timer=None
        if hasattr(self,'wt_play_btn'):
            self.wt_play_btn.config(text='▶ PLAY TOUR',bg='#238636')

    def _schedule_walkthrough_next(self):
        if not self.walkthrough_playing: return
        # Auto-advance after 8.5 seconds (enough time for instructor voice cue)
        self.walkthrough_timer=self.root.after(8500,self._walkthrough_step_auto)

    def _walkthrough_step_auto(self):
        if not self.walkthrough_playing: return
        m=None
        if self.review: m=self.review[0]
        elif self.model and self.model.ready: m=self.model
        if not m or not m.corners: return
        n=len(m.corners)
        self.walkthrough_idx=(self.walkthrough_idx+1)%n
        self.focus_corner(self.walkthrough_idx,target_zoom=5.5)
        self.play_walkthrough_audio()
        self.update_review_sidebar()
        self._schedule_walkthrough_next()

    def update_review_sidebar(self):
        sb=self.review_sidebar
        for w in sb.winfo_children():
            if w!=self.rmsg: w.destroy()

        if self.review_mode=='walkthrough':
            # RENDER PRE-RUN WALKTHROUGH SIDEBAR
            m=None
            if self.review: m=self.review[0]
            elif self.model and self.model.ready: m=self.model
            tname=(getattr(m,'track','') or self.active_track or 'Current Track').replace('_',' ').title()

            hdr=tk.Frame(sb,bg='#161b22',padx=12,pady=10)
            hdr.pack(fill='x',padx=8,pady=(8,6))
            tk.Label(hdr,text='🎙️ PRE-RUN TRACK WALKTHROUGH',bg='#161b22',fg='#58a6ff',font=('Segoe UI',11,'bold')).pack(anchor='w')
            tk.Label(hdr,text=f'{tname} • AI Instructor Briefing',bg='#161b22',fg='#8b949e',font=('Segoe UI',9)).pack(anchor='w')

            # Tour Controls
            tctrl=tk.Frame(hdr,bg='#161b22')
            tctrl.pack(fill='x',pady=(8,0))
            self.wt_play_btn=tk.Button(tctrl,text='⏸ PAUSE TOUR' if self.walkthrough_playing else '▶ PLAY TOUR',command=self.toggle_walkthrough_play,bg='#d29922' if self.walkthrough_playing else '#238636',fg='white',relief='flat',font=('Segoe UI',8,'bold'),padx=10,pady=4)
            self.wt_play_btn.pack(side='left',padx=(0,4))
            tk.Button(tctrl,text='◀ PREV',command=self.prev_corner,bg='#21262d',fg='white',relief='flat',font=('Segoe UI',8),padx=8,pady=4).pack(side='left',padx=2)
            tk.Button(tctrl,text='NEXT ▶',command=self.next_corner,bg='#21262d',fg='white',relief='flat',font=('Segoe UI',8),padx=8,pady=4).pack(side='left',padx=2)
            tk.Button(tctrl,text='🔊 AUDIO',command=self.play_walkthrough_audio,bg='#1f6feb',fg='white',relief='flat',font=('Segoe UI',8),padx=8,pady=4).pack(side='right')

            su=self._speed_unit()
            sc=self._speed_scale()
            ulbl=self._speed_label()

            if not self.walkthrough_data and m and m.ready:
                self.walkthrough_data=get_track_walkthrough_data(m,speed_unit=su)

            if not self.walkthrough_data:
                tk.Label(sb,text='No track geometry loaded.\nDrive a lap or load telemetry to generate a walkthrough.',bg='#141c25',fg='#8b949e',font=('Segoe UI',10),padx=12,pady=20).pack(fill='both',expand=True)
                return

            t=self.walkthrough_data[self.walkthrough_idx%len(self.walkthrough_data)]

            # Turn Card
            card=tk.Frame(sb,bg='#1c2333',padx=12,pady=10)
            card.pack(fill='x',padx=8,pady=4)
            
            c_top=tk.Frame(card,bg='#1c2333')
            c_top.pack(fill='x')
            tk.Label(c_top,text=t.get('name',f'Turn {t["number"]}'),bg='#1c2333',fg='white',font=('Segoe UI',12,'bold')).pack(side='left')
            
            strat=t.get('strategy','BALANCED')
            strat_col='#238636' if strat=='EXIT_PRIORITY' else '#d29922' if strat=='SACRIFICE' else '#1f6feb'
            tk.Label(c_top,text=f' {strat.replace("_"," ")} ',bg=strat_col,fg='white',font=('Segoe UI',8,'bold')).pack(side='right')

            tk.Label(card,text=f'Target Speed: {t["target_speed"]*sc:.0f} {ulbl}  •  Brake Onset: ~{t["brake_dist_m"]:.0f}m before apex',bg='#1c2333',fg='#58a6ff',font=('Segoe UI',9)).pack(anchor='w',pady=(4,8))

            # Guidance sections
            for icon,title,body_txt,col in [
                ('🛑','WHERE TO SLOW DOWN',t['where_to_slow'],'#ff7b72'),
                ('🎯','WHERE TO APEX & ROTATE',t['where_to_apex'],'#e3b341'),
                ('🟢','WHERE TO ACCELERATE',t['where_to_accelerate'],'#3fb950'),
                ('⚠️','WATCH OUT FOR / HAZARD',t['hazard'],'#ffa657')
            ]:
                sec=tk.Frame(sb,bg='#161b22',padx=10,pady=6)
                sec.pack(fill='x',padx=8,pady=3)
                tk.Label(sec,text=f'{icon} {title}',bg='#161b22',fg=col,font=('Segoe UI',8,'bold')).pack(anchor='w')
                tk.Label(sec,text=body_txt,bg='#161b22',fg='#c9d1d9',font=('Segoe UI',9),wraplength=390,justify='left').pack(anchor='w',pady=(2,0))

        else:
            # RENDER LAP TELEMETRY REVIEW SIDEBAR
            if not self.review or not self.review[3]:
                tk.Label(sb,text='No Lap Analyzed.\n\nClick "LOAD LATEST LAP" or "ANALYZE"\nto review your lines against the optimal track geometry.',bg='#141c25',fg='#8b949e',font=('Segoe UI',10),padx=12,pady=30).pack(fill='both',expand=True)
                return

            su=self._speed_unit()
            sc=self._speed_scale()
            ulbl=self._speed_label()
            m,driver,target,lessons,src=self.review
            cur_turn=lessons[self.ri%len(lessons)]

            # Top Opportunities Banner
            if self.top_opportunities:
                opp_box=tk.Frame(sb,bg='#161b22',padx=10,pady=8)
                opp_box.pack(fill='x',padx=8,pady=(8,4))
                tk.Label(opp_box,text='⚡ TOP OPPORTUNITIES (TIME LOSS)',bg='#161b22',fg='#f0883e',font=('Segoe UI',9,'bold')).pack(anchor='w')

                for rank,op in enumerate(self.top_opportunities,1):
                    row=tk.Frame(opp_box,bg='#21262d',padx=6,pady=4)
                    row.pack(fill='x',pady=2)
                    dt=getattr(op,'time_loss_est',0.0)
                    t_lbl=f'#{rank} Turn {op.number}: -{dt:.2f}s' if dt>0 else f'#{rank} Turn {op.number}'
                    tk.Label(row,text=t_lbl,bg='#21262d',fg='#ff7b72',font=('Segoe UI',9,'bold')).pack(side='left')
                    
                    sub=''
                    if getattr(op,'brake_delta_m',0)>15: sub=f'Braked {op.brake_delta_m:.0f}m early'
                    elif getattr(op,'speed_delta',0)>6: sub=f'Apex {op.speed_delta*sc:.0f} {ulbl} slow'
                    elif getattr(op,'line_error_m',0)>2: sub=f'Line {op.line_error_m:.1f}m wide'
                    else: sub=f'Pace delta'
                    tk.Label(row,text=sub,bg='#21262d',fg='#8b949e',font=('Segoe UI',8)).pack(side='left',padx=6)
                    
                    def make_click(turn_num=op.number):
                        return lambda: self._jump_to_turn_number(turn_num)
                    tk.Button(row,text='INSPECT',command=make_click(),bg='#1f6feb',fg='white',relief='flat',font=('Segoe UI',7,'bold'),padx=6,pady=1).pack(side='right')

            # Active Corner Stats Card
            card=tk.Frame(sb,bg='#1c2333',padx=12,pady=8)
            card.pack(fill='x',padx=8,pady=4)

            c_top=tk.Frame(card,bg='#1c2333')
            c_top.pack(fill='x')
            tk.Label(c_top,text=f'TURN {cur_turn.number} ({cur_turn.direction.upper()})',bg='#1c2333',fg='white',font=('Segoe UI',12,'bold')).pack(side='left')
            strat=getattr(cur_turn,'strategy','BALANCED')
            strat_col='#238636' if strat=='EXIT_PRIORITY' else '#d29922' if strat=='SACRIFICE' else '#1f6feb'
            tk.Label(c_top,text=f' {strat.replace("_"," ")} ',bg=strat_col,fg='white',font=('Segoe UI',8,'bold')).pack(side='right')

            # Quick metrics 2x2 grid
            grid=tk.Frame(card,bg='#1c2333',pady=6)
            grid.pack(fill='x')
            
            # Row 1: Speeds
            r1=tk.Frame(grid,bg='#1c2333')
            r1.pack(fill='x',pady=2)
            tk.Label(r1,text=f'Target Apex: {cur_turn.target_speed*sc:.0f} {ulbl}',bg='#1c2333',fg='#3fb950',font=('Segoe UI',9,'bold')).pack(side='left')
            sp_col='#3fb950' if abs(cur_turn.speed_delta)<=4 else '#ff7b72'
            tk.Label(r1,text=f'Your Apex: {cur_turn.min_speed*sc:.0f} {ulbl} (Δ {(-cur_turn.speed_delta)*sc:+.0f})',bg='#1c2333',fg=sp_col,font=('Segoe UI',9,'bold')).pack(side='right')

            # Row 2: Braking & Line
            r2=tk.Frame(grid,bg='#1c2333')
            r2.pack(fill='x',pady=2)
            ref_b=getattr(cur_turn,'ref_brake_start_m',0.0)
            b_txt=f'Brake: {cur_turn.brake_start_m:.0f}m' if not ref_b else f'Brake: {cur_turn.brake_start_m:.0f}m (Ref: {ref_b:.0f}m)'
            tk.Label(r2,text=b_txt,bg='#1c2333',fg='#c9d1d9',font=('Segoe UI',8)).pack(side='left')
            tk.Label(r2,text=f'Line Error: {cur_turn.line_error_m:.1f}m',bg='#1c2333',fg='#ffa657' if cur_turn.line_error_m>1.5 else '#3fb950',font=('Segoe UI',8,'bold')).pack(side='right')

            # Actionable Lesson Box
            lbox=tk.Frame(sb,bg='#161b22',padx=10,pady=8)
            lbox.pack(fill='x',padx=8,pady=4)
            tk.Label(lbox,text='🎯 INSTRUCTOR COACHING LESSON',bg='#161b22',fg='#58a6ff',font=('Segoe UI',9,'bold')).pack(anchor='w')
            tk.Label(lbox,text=cur_turn.lesson,bg='#161b22',fg='#f0f6fc',font=('Segoe UI',9),wraplength=390,justify='left').pack(anchor='w',pady=(4,6))
            
            # Hazard or trap alert
            haz=getattr(cur_turn,'hazard_warning','')
            if haz:
                tk.Label(lbox,text=f'⚠️ Caution: {haz}',bg='#161b22',fg='#ffa657',font=('Segoe UI',8,'italic'),wraplength=390,justify='left').pack(anchor='w',pady=(2,0))

            tk.Button(lbox,text='🔊 HEAR COACHING ADVICE',command=self.play_review_audio,bg='#1f6feb',fg='white',relief='flat',font=('Segoe UI',8,'bold'),padx=10,pady=4).pack(anchor='w',pady=(8,2))

            # Telemetry Trace Graph: Speed & Load Cell Trail-Braking Decay
            tbox = tk.Frame(sb, bg='#161b22', padx=10, pady=6)
            tbox.pack(fill='x', padx=8, pady=4)
            tk.Label(tbox, text='📊 TELEMETRY TRACE: SPEED & LOAD CELL TRAIL-OFF', bg='#161b22', fg='#58a6ff', font=('Segoe UI', 8, 'bold')).pack(anchor='w')
            tk.Label(tbox, text='Top: Speed (Ref Green, You Red)  •  Bottom: Brake Fill & Throttle', bg='#161b22', fg='#8b949e', font=('Segoe UI', 7)).pack(anchor='w', pady=(0, 2))
            
            trace_cv = tk.Canvas(tbox, bg='#081018', height=85, highlightthickness=1, highlightbackground='#273444')
            trace_cv.pack(fill='x', expand=True, pady=2)
            self._draw_corner_trace(trace_cv, m, driver, target, cur_turn)

            # Automated Pit Debrief Card
            self.last_debrief=generate_pit_debrief(lessons,m,target,speed_unit=su)
            deb=self.last_debrief
            dbox=tk.Frame(sb,bg='#161b22',padx=10,pady=6)
            dbox.pack(fill='x',padx=8,pady=4)
            d_hdr=tk.Frame(dbox,bg='#161b22')
            d_hdr.pack(fill='x')
            tk.Label(d_hdr,text='📋 PIT DEBRIEF & HOMEWORK',bg='#161b22',fg='#39d353',font=('Segoe UI',9,'bold')).pack(side='left')
            tk.Button(d_hdr,text='🔊 DEBRIEF AUDIO',command=self.play_pit_debrief_audio,bg='#238636',fg='white',relief='flat',font=('Segoe UI',7,'bold'),padx=6,pady=1).pack(side='right')

            if deb.get('positives'):
                tk.Label(dbox,text='[+] WHAT WENT WELL:',bg='#161b22',fg='#3fb950',font=('Segoe UI',8,'bold')).pack(anchor='w',pady=(3,1))
                for pos in deb['positives'][:2]:
                    tk.Label(dbox,text=f"• {pos['title']}",bg='#161b22',fg='#c9d1d9',font=('Segoe UI',8),wraplength=390,justify='left').pack(anchor='w')

            if deb.get('opportunities'):
                tk.Label(dbox,text='[-] WHAT NEEDS WORK:',bg='#161b22',fg='#ff7b72',font=('Segoe UI',8,'bold')).pack(anchor='w',pady=(3,1))
                for opp in deb['opportunities'][:2]:
                    tk.Label(dbox,text=f"• {opp['title']}: {opp['telemetry_fault']} {opp['domino_effect']}",bg='#161b22',fg='#ffa657',font=('Segoe UI',8),wraplength=390,justify='left').pack(anchor='w')

            hw=deb.get('homework',{})
            if hw:
                tk.Label(dbox,text='🎯 NEXT STINT HOMEWORK:',bg='#161b22',fg='#58a6ff',font=('Segoe UI',8,'bold')).pack(anchor='w',pady=(3,1))
                tk.Label(dbox,text=f"{hw.get('drill','')}",bg='#161b22',fg='#f0f6fc',font=('Segoe UI',8,'italic'),wraplength=390,justify='left').pack(anchor='w')

    def _jump_to_turn_number(self,turn_num):
        m=None
        if self.review: m=self.review[0]
        elif self.model and self.model.ready: m=self.model
        if not m: return
        for idx,c in enumerate(m.corners):
            if c.number==turn_num:
                self.ri=idx
                self.focus_corner(idx,target_zoom=5.5)
                self.update_review_sidebar()
                break

    def _draw_corner_trace(self, cv, m, driver, target, cur_turn):
        try:
            cw = 380
            ch = 85
            c_apex = cur_turn.progress
            L = max(50.0, getattr(m, 'length', 1000.0))
            is_closed = bool(getattr(m, 'is_closed', True))
            
            def rel_dist(prog):
                if not is_closed:
                    return (prog - c_apex) * L
                dp = (prog - c_apex + 0.5) % 1.0 - 0.5
                return dp * L

            stu_pts = sorted([r for r in driver if -140.0 <= rel_dist(r.progress) <= 60.0], key=lambda r: rel_dist(r.progress))
            ref_pts = sorted([r for r in (target or []) if -140.0 <= rel_dist(r.progress) <= 60.0], key=lambda r: rel_dist(r.progress))

            def to_x(dist_m):
                return max(0.0, min(cw, (dist_m + 140.0) / 200.0 * cw))

            apex_x = to_x(0.0)
            cv.create_line(apex_x, 0, apex_x, ch, fill='#ffd700', dash=(2, 2))
            cv.create_text(apex_x + 3, 3, text='APEX', fill='#ffd700', font=('Segoe UI', 7, 'bold'), anchor='nw')

            speeds = [r.speed for r in stu_pts + ref_pts if getattr(r, 'speed', 0) > 10]
            max_v = max(speeds, default=120.0) + 10.0
            min_v = max(0.0, min(speeds, default=40.0) - 10.0)
            v_range = max(20.0, max_v - min_v)

            def to_y_spd(spd):
                return 45.0 - ((spd - min_v) / v_range) * 38.0

            if ref_pts:
                q_ref = []
                for r in ref_pts:
                    q_ref += [to_x(rel_dist(r.progress)), to_y_spd(r.speed)]
                if len(q_ref) >= 4:
                    cv.create_line(*q_ref, fill='#00ff88', width=2, smooth=True)

            if stu_pts:
                q_stu = []
                for r in stu_pts:
                    q_stu += [to_x(rel_dist(r.progress)), to_y_spd(r.speed)]
                if len(q_stu) >= 4:
                    cv.create_line(*q_stu, fill='#ff5555', width=2, smooth=True)

            cv.create_line(0, 82, cw, 82, fill='#30363d')
            if stu_pts:
                b_poly = [0, 82]
                for r in stu_pts:
                    bx = to_x(rel_dist(r.progress))
                    by = 82.0 - min(1.0, max(0.0, getattr(r, 'brake', 0.0))) * 30.0
                    b_poly += [bx, by]
                b_poly += [cw, 82]
                if len(b_poly) >= 6:
                    cv.create_polygon(*b_poly, fill='#3d1d24', outline='#ff5555')

                thr_line = []
                for r in stu_pts:
                    tx = to_x(rel_dist(r.progress))
                    ty = 82.0 - min(1.0, max(0.0, getattr(r, 'throttle', 0.0))) * 30.0
                    thr_line += [tx, ty]
                if len(thr_line) >= 4:
                    cv.create_line(*thr_line, fill='#3fb950', width=2)
        except Exception:
            pass

    def draw_review(self):
        c=self.canvas
        c.delete('all')
        self._corner_screen_points=[]
        cw=max(100,c.winfo_width())
        ch=max(100,c.winfo_height())

        m=None; d=[]; t=[]; l=[]
        if getattr(self,'review',None):
            m,d,t,l,src=self.review
        elif getattr(self,'model',None) and self.model.ready:
            m=self.model

        if not m or not m.ready:
            c.create_text(cw/2,ch/2,text='No Track Loaded.\n\nClick "LOAD LATEST LAP" or drive in Assetto Corsa\nto generate track geometry and review telemetry.',fill='#8b949e',font=('Segoe UI',12,'bold'),justify='center')
            return

        pts=[(r.x,r.z) for r in t]+[(r.x,r.z) for r in d]
        if not pts and getattr(m,'points',None):
            pts=[(p[0],p[2]) for p in m.points]
        if not pts: return

        xs=[p[0] for p in pts]; zs=[p[1] for p in pts]
        min_x,max_x=min(xs),max(xs)
        min_z,max_z=min(zs),max(zs)
        sx=max(1.0,max_x-min_x); sz=max(1.0,max_z-min_z)

        margin=40.0
        sc0=min((cw-margin*2)/sx,(ch-margin*2)/sz)
        scale=sc0*self.review_zoom

        cx=(min_x+max_x)/2.0
        cz=(min_z+max_z)/2.0

        center_screen_x=cw/2.0+self.review_pan_x
        center_screen_y=ch/2.0+self.review_pan_y

        def xy(pt):
            return center_screen_x+(pt[0]-cx)*scale, center_screen_y+(pt[1]-cz)*scale

        # 1. DRAW RACING LINES
        if self.review_mode=='walkthrough':
            # Base track in muted slate
            q=[]
            for pt in m.points: q+=list(xy((pt[0],pt[2])))
            if len(q)>3: c.create_line(*q,fill='#2b3a4a',width=3,smooth=True)

            # Highlight active walkthrough turn sectors
            active_idx=self.walkthrough_idx%len(m.corners)
            cr=m.corners[active_idx]
            
            # Braking zone: approach to turn_in (Red)
            b_pts=[]
            p_curr=cr.brake
            step=10.0/m.length
            while circular(p_curr,cr.turn_in)>step:
                tgt_p=m.target_at(p_curr)
                if tgt_p: b_pts+=list(xy((tgt_p[0],tgt_p[2])))
                p_curr=(p_curr+step)%1.0
            if len(b_pts)>3: c.create_line(*b_pts,fill='#ff3344',width=6,smooth=True)

            # Rotation zone: turn_in to apex (Yellow)
            r_pts=[]
            while circular(p_curr,cr.apex)>step:
                tgt_p=m.target_at(p_curr)
                if tgt_p: r_pts+=list(xy((tgt_p[0],tgt_p[2])))
                p_curr=(p_curr+step)%1.0
            if len(r_pts)>3: c.create_line(*r_pts,fill='#ffbb00',width=6,smooth=True)

            # Acceleration zone: apex to exit (Green)
            a_pts=[]
            while circular(p_curr,cr.exit)>step:
                tgt_p=m.target_at(p_curr)
                if tgt_p: a_pts+=list(xy((tgt_p[0],tgt_p[2])))
                p_curr=(p_curr+step)%1.0
            if len(a_pts)>3: c.create_line(*a_pts,fill='#00ff88',width=6,smooth=True)

        else:
            # Optimal Target Line in Neon Green
            t_pts=t if t else [type('R',(),{'x':p[0],'z':p[2]})() for p in m.points]
            q=[]
            for r in t_pts: q+=list(xy((r.x,r.z)))
            if len(q)>3: c.create_line(*q,fill='#00ff88',width=4,smooth=True)

            # Student Actual Line in Vibrant Coral/Red
            if d:
                q=[]
                for r in d: q+=list(xy((r.x,r.z)))
                if len(q)>3: c.create_line(*q,fill='#ff5555',width=3,smooth=True)

        # 2. DRAW CORNER PINS AND LARGE NUMBERED BADGES
        n_corners=len(m.corners)
        cur_active_idx=(self.walkthrough_idx if self.review_mode=='walkthrough' else self.ri)%n_corners if n_corners else -1
        placed_badges=[]

        def _place_corner_badge(ax,ay,rad=16):
            dx=ax-center_screen_x
            dy=ay-center_screen_y
            mag=math.hypot(dx,dy)
            ux,uy=(0.707,-0.707) if mag<1.0 else (dx/mag,dy/mag)
            off=22.0+rad*0.35
            bx=ax+ux*off
            by=ay+uy*off
            min_sep=rad*2.1+4.0
            px,py=-uy,ux
            for step_k in range(1,9):
                if all(math.hypot(bx-obx,by-oby)>=min_sep for obx,oby in placed_badges):
                    break
                side=1 if (step_k%2==1) else -1
                ring=(step_k+1)//2
                bx=ax+ux*off+px*side*ring*18.0
                by=ay+uy*off+py*side*ring*18.0
            bx=max(rad+8.0,min(cw-rad-8.0,bx))
            by=max(rad+36.0,min(ch-rad-8.0,by))
            placed_badges.append((bx,by))
            return bx,by

        corner_draw_list=[]
        active_item=None
        for idx,cr in enumerate(m.corners):
            q=m.target_at(cr.apex)
            if not q: continue
            ax,ay=xy((q[0],q[2]))
            if idx==cur_active_idx:
                active_item=(idx,cr,ax,ay)
            else:
                corner_draw_list.append((idx,cr,ax,ay))

        if active_item is not None:
            idx,cr,ax,ay=active_item
            a_bx,a_by=_place_corner_badge(ax,ay,rad=20)
        else:
            a_bx,a_by=0.0,0.0

        # Draw inactive corners first with large clickable numbered badges
        for idx,cr,ax,ay in corner_draw_list:
            bx,by=_place_corner_badge(ax,ay,rad=16)
            self._corner_screen_points.append((ax,ay,cr.number,idx))
            self._corner_screen_points.append((bx,by,cr.number,idx))
            c.create_line(ax,ay,bx,by,fill='#58a6ff',width=1.5)
            c.create_oval(ax-5,ay-5,ax+5,ay+5,fill='#ffffff',outline='#58a6ff',width=1.5)
            rx=15 if cr.number<10 else 19
            ry=14
            c.create_oval(bx-rx,by-ry,bx+rx,by+ry,fill='#161b22',outline='#58a6ff',width=2)
            c.create_text(bx,by,text=str(cr.number),fill='#f0f6fc',anchor='center',font=('Segoe UI',13,'bold'))

        # Draw active corner on top with glowing halo, oversized gold badge, and brake markers
        if active_item is not None:
            idx,cr,ax,ay=active_item
            self._corner_screen_points.append((ax,ay,cr.number,idx))
            self._corner_screen_points.append((a_bx,a_by,cr.number,idx))
            c.create_line(ax,ay,a_bx,a_by,fill='#ffd700',width=2.5)
            c.create_oval(ax-14,ay-14,ax+14,ay+14,outline='#ffd700',width=3)
            c.create_oval(ax-7,ay-7,ax+7,ay+7,fill='#ffffff',outline='#ffd700',width=2)
            rx=19 if cr.number<10 else 23
            ry=18
            c.create_oval(a_bx-rx,a_by-ry,a_bx+rx,a_by+ry,fill='#ffd700',outline='#ffffff',width=2.5)
            c.create_text(a_bx,a_by,text=str(cr.number),fill='#081018',anchor='center',font=('Segoe UI',16,'bold'))
            lbl_on_right=a_bx<cw-130
            lbl_x=(a_bx+rx+8) if lbl_on_right else (a_bx-rx-8)
            c.create_text(lbl_x,a_by,text=f'TURN {cr.number} APEX',fill='#ffd700',anchor='w' if lbl_on_right else 'e',font=('Segoe UI',11,'bold'))

            # In review mode, show brake points if available
            if self.review_mode=='review' and l:
                cur_cr_rev=l[idx%len(l)]
                # Ref brake marker
                ref_b_m=getattr(cur_cr_rev,'ref_brake_start_m',0.0)
                if ref_b_m>10.0:
                    bp_ref=m.target_at((cr.apex-ref_b_m/m.length)%1.0)
                    if bp_ref:
                        bx,by=xy((bp_ref[0],bp_ref[2]))
                        c.create_rectangle(bx-5,by-5,bx+5,by+5,fill='#00ff88',outline='#ffffff')
                        c.create_text(bx,by-10,text=f'BRAKE (REF -{ref_b_m:.0f}m)',fill='#00ff88',font=('Segoe UI',8,'bold'),anchor='s')
                # Student brake marker
                stu_b_m=getattr(cur_cr_rev,'brake_start_m',0.0)
                if stu_b_m>10.0:
                    bp_stu=m.target_at((cr.apex-stu_b_m/m.length)%1.0)
                    if bp_stu:
                        sbx,sby=xy((bp_stu[0],bp_stu[2]))
                        c.create_oval(sbx-5,sby-5,sbx+5,sby+5,fill='#ff5555',outline='#ffffff')
                        c.create_text(sbx,sby+10,text=f'BRAKE (YOU -{stu_b_m:.0f}m)',fill='#ff5555',font=('Segoe UI',8,'bold'),anchor='n')

                # Line error callout when zoomed in
                err=getattr(cur_cr_rev,'line_error_m',0.0)
                if self.review_zoom>=2.0 and err>0.6:
                    c.create_text(ax,ay+18,text=f'Δ {err:.1f}m wide',fill='#ffa657',font=('Segoe UI',8,'bold'),anchor='n')

        # 3. CANVAS HUD LEGEND
        if self.review_mode=='walkthrough':
            c.create_text(12,12,anchor='nw',text='🔴 BRAKING ZONE    🟡 TURN-IN & ROTATION    🟢 APEX & ACCELERATION',fill='white',font=('Segoe UI',9,'bold'))
            active_num=m.corners[self.walkthrough_idx%len(m.corners)].number
            c.create_text(cw-12,12,anchor='ne',text=f'PRE-RUN WALKTHROUGH: TURN {active_num} of {len(m.corners)}',fill='#58a6ff',font=('Segoe UI',11,'bold'))
        else:
            c.create_text(12,12,anchor='nw',text='■ NEON GREEN: OPTIMAL LINE    ■ RED: YOUR ACTUAL LINE    ★ WHITE: APEX',fill='white',font=('Segoe UI',9,'bold'))
            active_num=m.corners[self.ri%len(m.corners)].number if m.corners else 1
            c.create_text(cw-12,12,anchor='ne',text=f'INSPECTING TURN {active_num}  •  ZOOM: {int(self.review_zoom*100)}%',fill='#58a6ff',font=('Segoe UI',11,'bold'))
    def _cache_path(self, track_key):
        return os.path.join(self.cache_dir, _safe_slug(str(track_key or '').lower()) + '.json')

    def _state_search_dirs(self):
        act = getattr(self, '_active_state_dir', '')
        dirs = list(STATE_DIRS)
        if act and act in dirs:
            return [act] + [d for d in dirs if d != act]
        return dirs

    def _invalidate_ref_caches(self):
        for attr in (
            '_ref_sorted', '_ref_progs', '_ref_source_len', '_ref_source_id',
            '_ghost_by_prog', '_ghost_progs', '_ghost_by_time', '_ghost_times',
            '_ghost_src_len', '_ghost_src_id',
            '_last_sector', '_sector_enter_ms', '_sector_progs',
        ):
            if hasattr(self, attr):
                delattr(self, attr)

    def _reset_session_benchmarks(self):
        self.reference = []
        self.fastest_lap_ms = None
        self.fastest_lap_time_str = '--:--.---'
        self.fastest_lap_rows = []
        self.coach_online_announced = False
        self._last_prewarm_corner = None
        self._last_cue_anchor_progress = 0.0
        self._ffb_active_samples = 0
        self._ffb_clip_samples = 0
        self._brake_low_samples = 0
        self._brake_mid_samples = 0
        self._brake_gamma_warning = False
        self._habit_study_pair = ''
        self._cached_max_rpm = 0
        self._invalidate_ref_caches()

    def _find_candidate_lap_files(self, track, track_key, car=''):
        slugs = []
        for s in (_safe_slug(track_key), _safe_slug(track)):
            if s and s not in slugs:
                slugs.append(s)
        found = []
        seen = set()
        for sl in slugs:
            for p in glob.glob(os.path.join(LOGS, f'{sl}*_lap*.csv')):
                low = os.path.basename(p).lower()
                if '_partial' in low:
                    continue
                norm = os.path.normcase(os.path.normpath(p))
                if norm not in seen:
                    seen.add(norm)
                    found.append(p)
        found.sort(key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0.0, reverse=True)
        return found

    @staticmethod
    def _meta_matches_context(meta, track, track_key, car='', require_car=False):
        if not isinstance(meta, dict):
            return False
        m_track = str(meta.get('track', '') or '').strip().lower()
        m_tkey = str(meta.get('track_key', '') or '').strip().lower()
        t_low = str(track or '').strip().lower()
        tk_low = str(track_key or track or '').strip().lower()
        if m_tkey:
            if m_tkey != tk_low:
                return False
        elif m_track:
            if m_track != t_low or ('__' in tk_low):
                return False
        else:
            return False
        if require_car and car:
            m_car = str(meta.get('car', '') or '').strip().lower()
            if m_car and m_car != str(car).strip().lower():
                return False
        return True

    def _expected_track_length_m(self) -> float:
        return float(getattr(getattr(self, 'ac', None), 'last_spline_length', 0.0) or 0.0)

    @staticmethod
    def _track_length_matches(cand_len, expected_len, tol: float = 0.08) -> bool:
        try:
            exp = float(expected_len or 0.0)
            cand = float(cand_len or 0.0)
        except (TypeError, ValueError):
            return True
        if exp <= 100.0 or cand <= 100.0:
            return True
        return (abs(cand - exp) / exp) <= tol

    def _load_spline_payload(self, expected_track='', expected_track_key='', expected_length_m=0.0):
        exp_t = str(expected_track or '').strip().lower()
        exp_k = str(expected_track_key or '').strip().lower()
        for sdir in self._state_search_dirs():
            sp_path = os.path.join(sdir, 'track_spline.json')
            if not os.path.isfile(sp_path):
                continue
            try:
                with open(sp_path, 'r', encoding='utf-8') as f:
                    d = json.load(f)
                if not isinstance(d, dict):
                    continue
                pts = d.get('points') or []
                if len(pts) < 10:
                    continue
                sp_len = float(d.get('length_m', d.get('track_length_m', d.get('length', 0.0))) or 0.0)
                if not self._track_length_matches(sp_len, expected_length_m):
                    continue
                sp_track = str(d.get('track_id', d.get('track', '')) or '').strip()
                sp_lay = _norm_layout(d.get('layout_id', d.get('layout', '')))
                sp_key = str(d.get('track_key', '') or _make_track_key(sp_track, sp_lay)).strip()
                if exp_t and sp_track and sp_track.lower() != exp_t:
                    continue
                if exp_k and sp_key and sp_key.lower() != exp_k:
                    if '__' in exp_k:
                        continue
                    st = getattr(self, '_csp_status', None)
                    if isinstance(st, dict):
                        st_track = str(st.get('track_id', '') or '').strip().lower()
                        st_lay = _norm_layout(st.get('layout_id', ''))
                        if st_track and st_track == (exp_t or exp_k) and not st_lay:
                            continue
                return d, sp_path
            except Exception:
                continue
        return None, ''

    @staticmethod
    def _car_spec_signature(car_id: str, cspec: dict):
        if not isinstance(cspec, dict):
            return None
        def _cs_num(k1, k2=None, nd=2):
            val = cspec.get(k1)
            if val is None and k2:
                val = cspec.get(k2)
            try:
                return round(float(val or 0.0), nd)
            except Exception:
                return 0.0
        return (
            str(car_id or '').strip(),
            _cs_num('max_power', nd=1),
            int(cspec.get('gear_count', 0) or 0),
            _cs_num('mass_kg', 'mass', nd=1),
            _cs_num('steer_lock_deg', 'steer_lock', nd=1),
            bool(cspec.get('is_racing_car', cspec.get('is_racing', False))),
            bool(cspec.get('is_open_wheeler', False)),
            int(cspec.get('abs_modes', 0) or 0),
            int(cspec.get('tc_modes', 0) or 0),
            _cs_num('tyre_opt_temp', nd=1),
            str(cspec.get('tyre_compound', '') or ''),
        )

    def _apply_model_if_current(self, cand, seq, tkey, car_spec=None, source_label=''):
        if seq is not None and seq != getattr(self, '_track_init_seq', 0):
            return False
        if car_spec and hasattr(self.coach, 'set_car'):
            try:
                sig = self._car_spec_signature(self.active_car, car_spec)
                cur_cid = getattr(getattr(self.coach, 'car_profile', None), 'car_id', '')
                if sig != getattr(self, '_last_car_spec_sig', None) or (self.active_car and cur_cid != self.active_car):
                    self._last_car_spec_sig = sig
                    self.coach.set_car(self.active_car, car_spec)
            except Exception:
                pass
        if hasattr(self.coach, 'car_profile'):
            try:
                cand.car_profile = self.coach.car_profile
                if hasattr(self.coach, 'solve_lap'):
                    self.coach.solve_lap(cand, self.coach.car_profile)
            except Exception:
                pass
        self.model = cand
        if source_label == 'spline':
            self._spline_track_key = tkey
        self._invalidate_ref_caches()
        if hasattr(self, '_run_pre_race_habit_study') and getattr(self, 'interactive_coach', None) is not None:
            self._run_pre_race_habit_study(speak_briefing=False)
        return True

    def _poll_csp_bridge(self):
        now = time.time()
        if now - getattr(self, '_last_csp_poll', 0.0) < 0.5:
            return
        self._last_csp_poll = now
        for sdir in self._state_search_dirs():
            st_path = os.path.join(sdir, 'csp_status.json')
            if not os.path.isfile(st_path):
                continue
            try:
                mtime = os.path.getmtime(st_path)
                with open(st_path, 'r', encoding='utf-8') as f:
                    d = json.load(f)
                if not isinstance(d, dict):
                    continue
                ts_val = float(d.get('timestamp', 0.0) or 0.0)
                is_fresh = (ts_val > 0 and abs(now - ts_val) < 10.0) or abs(now - mtime) < 10.0
                if not is_fresh and not (self._active_state_dir == sdir):
                    continue
                self._active_state_dir = sdir
                self._csp_status = d
                if is_fresh:
                    self._csp_last_seen_ts = now
                sp_track = str(d.get('track_id', '') or '').strip()
                sp_lay = _norm_layout(d.get('layout_id', ''))
                sp_car = str(d.get('car_id', '') or '').strip()
                cspec = d.get('car_spec') if isinstance(d.get('car_spec'), dict) else None
                if is_fresh and cspec and hasattr(self.coach, 'set_car'):
                    target_car = sp_car or self.active_car
                    sig = self._car_spec_signature(target_car, cspec)
                    if sig != getattr(self, '_last_car_spec_sig', None):
                        self._last_car_spec_sig = sig
                        if target_car and (not self.active_car or target_car == self.active_car):
                            self.coach.set_car(target_car, cspec)
                            if self.model.ready and hasattr(self.coach, 'solve_lap'):
                                self.coach.solve_lap(self.model, self.coach.car_profile)
                # Re-init if CSP reveals a specific layout for the active track
                if is_fresh and sp_track and self.active_track and sp_track.lower() == self.active_track.lower():
                    if sp_lay and sp_lay != self.active_layout:
                        self.initialize_track_once(self.active_track, car=(sp_car or self.active_car), layout=sp_lay, async_load=True)
                        return
                # Async upgrade to 3D spline once track_spline.json finishes saving
                if self.active_track and self.track_init_done and self._spline_track_key != self.active_track_key:
                    if d.get('has_spline', True) and getattr(self, '_spline_upgrade_inflight', '') != self.active_track_key:
                        exp_len = self._expected_track_length_m()
                        sp_data, _ = self._load_spline_payload(self.active_track, self.active_track_key, expected_length_m=exp_len)
                        if sp_data:
                            sp_lay = _norm_layout(sp_data.get('layout_id', sp_data.get('layout', '')))
                            if sp_lay and not self.active_layout:
                                self.initialize_track_once(self.active_track, car=self.active_car, layout=sp_lay, async_load=True)
                                return
                            tkey = self.active_track_key
                            tr_name = self.active_track
                            lay_name = sp_lay or self.active_layout
                            save_key = _make_track_key(tr_name, lay_name)
                            seq = self._track_init_seq
                            self._spline_upgrade_inflight = tkey
                            def _upgrade_spline():
                                try:
                                    if seq != getattr(self, '_track_init_seq', 0):
                                        return
                                    cand = TrackModel(tr_name, lay_name)
                                    pts = sp_data.get('points') or []
                                    ok = cand.build_from_spline(
                                        pts,
                                        length_m=sp_data.get('length_m', sp_data.get('track_length_m', sp_data.get('length'))),
                                        track=tr_name,
                                        layout=lay_name,
                                        is_closed=sp_data.get('is_closed', None),
                                        sector_names=sp_data.get('sector_names'),
                                    )
                                    if not ok or seq != getattr(self, '_track_init_seq', 0):
                                        return
                                    splits = sp_data.get('lap_splits') or []
                                    if isinstance(splits, list) and len(splits) >= 1:
                                        self._track_lap_splits = [float(x) for x in splits if 0.01 < float(x) < 0.99]
                                    self._apply_model_if_current(cand, seq, tkey, cspec, source_label='spline')
                                    try:
                                        cand.save(self._cache_path(save_key))
                                    except Exception:
                                        pass
                                    self.log('MODEL_READY', f'CSP 3D spline upgraded ({tkey}); {len(cand.corners)} corners; {cand.length:.0f}m; closed={cand.is_closed}')
                                    self.prewarm_voice_for_model(len(cand.corners))
                                except Exception as e:
                                    self.log('MODEL_WARN', f'spline upgrade: {e}')
                                finally:
                                    if getattr(self, '_spline_upgrade_inflight', '') == tkey:
                                        self._spline_upgrade_inflight = ''
                            threading.Thread(target=_upgrade_spline, daemon=True, name='SplineUpgrade').start()
                break
            except Exception:
                continue
    def initialize_track_once(self, track, car='', layout='', async_load=False):
        track = str(track or '').strip()
        car = str(car or '').strip()
        lay = _norm_layout(layout)
        tkey = _make_track_key(track, lay)
        pair = (tkey, car)
        if not track:
            return
        if self.track_init_done and self.active_session_pair == pair:
            return

        same_track_key = (self.track_init_done and self.active_track_key == tkey and self.model.ready)
        self._track_init_seq = getattr(self, '_track_init_seq', 0) + 1
        seq = self._track_init_seq

        self.active_track = track
        self.active_layout = lay
        self.active_track_key = tkey
        self.active_car = car
        self.active_session_pair = pair
        self.track_init_done = True
        self.track_init_attempts += 1
        self._track_lap_splits = []
        if not same_track_key:
            self._spline_track_key = ''
            self.model = TrackModel(track, lay)
        self._reset_session_benchmarks()
        self.coach.reset()
        ic_init = getattr(self, 'interactive_coach', None)
        if ic_init is not None:
            try:
                ic_init.set_context_key(f'{tkey}__{car}' if (tkey and car) else (tkey or car))
            except Exception:
                pass
        if hasattr(self, '_apply_focus_profile_to_engine'):
            try:
                self._apply_focus_profile_to_engine()
            except Exception:
                pass
        cspec = self._csp_status.get('car_spec') if isinstance(getattr(self, '_csp_status', None), dict) else None
        self._last_car_spec_sig = self._car_spec_signature(car, cspec) if (car and cspec) else None
        if hasattr(self.coach, 'set_car'):
            try:
                self.coach.set_car(car, cspec)
            except Exception:
                pass
        if same_track_key and hasattr(self.coach, 'car_profile'):
            try:
                self.model.car_profile = self.coach.car_profile
                if hasattr(self.coach, 'solve_lap'):
                    self.coach.solve_lap(self.model, self.coach.car_profile)
            except Exception:
                pass
        self.voice.reset_prewarm()
        self.log('TRACK_INIT', f'initializing track={tkey} car={car or "default"} (same_track={same_track_key})')

        expected_len = self._expected_track_length_m()

        def _do_init():
            try:
                if seq != getattr(self, '_track_init_seq', 0):
                    return
                cand_files = self._find_candidate_lap_files(track, tkey, car=car)
                best_ms = float('inf')
                best_rows = None
                best_path = None
                model_fallback_files = []
                for p in cand_files:
                    if seq != getattr(self, '_track_init_seq', 0):
                        return
                    try:
                        meta_p = p.replace('.csv', '.meta.json')
                        meta = None
                        rows_loaded = None
                        if os.path.isfile(meta_p):
                            try:
                                with open(meta_p, 'r', encoding='utf-8') as mf:
                                    meta = json.load(mf)
                            except Exception:
                                meta = None
                        if not meta:
                            rows_loaded = load_csv(p)
                            meta = generate_lap_metadata(rows_loaded, p, layout=lay)
                            try:
                                tmp_m = meta_p + '.tmp'
                                with open(tmp_m, 'w', encoding='utf-8') as mf:
                                    json.dump(meta, mf, indent=2)
                                os.replace(tmp_m, meta_p)
                            except Exception:
                                pass
                        if self._meta_matches_context(meta, track, tkey, car='', require_car=False):
                            model_fallback_files.append(p)
                        if self._meta_matches_context(meta, track, tkey, car=car, require_car=bool(car)):
                            if meta.get('valid') and meta.get('coverage', 0) >= 0.90:
                                ms = meta.get('lap_time_ms') or (compute_lap_time_ms(rows_loaded) if rows_loaded else None)
                                if ms and ms < best_ms:
                                    best_ms = ms
                                    best_path = p
                                    best_rows = rows_loaded
                    except Exception:
                        pass

                if best_path and best_rows is None:
                    try:
                        best_rows = load_csv(best_path)
                    except Exception:
                        best_rows = None
                if seq != getattr(self, '_track_init_seq', 0):
                    return
                if best_rows:
                    self.fastest_lap_ms = best_ms
                    self.fastest_lap_time_str = format_lap_time(best_ms)
                    self.fastest_lap_rows = best_rows
                    self.reference = best_rows
                    self._invalidate_ref_caches()
                    self.log(
                        'FASTEST_LAP_LOADED',
                        f'fastest prior lap ({car or "any"} @ {tkey}): {self.fastest_lap_time_str} ({len(best_rows)} samples)'
                    )

                if same_track_key and self.model.ready and self._track_length_matches(self.model.length, expected_len):
                    self.log(
                        'MODEL_READY',
                        f'car switched cleanly on loaded track ({tkey}); {len(self.model.corners)} corners; source={self.model.source}'
                    )
                    self.prewarm_voice_for_model(len(self.model.corners))
                    if hasattr(self, '_run_pre_race_habit_study'):
                        self._run_pre_race_habit_study(speak_briefing=False)
                    return

                sp_data, _ = self._load_spline_payload(track, tkey, expected_length_m=expected_len)
                if sp_data:
                    sp_lay = _norm_layout(sp_data.get('layout_id', sp_data.get('layout', '')))
                    eff_lay = lay or sp_lay
                    save_key = _make_track_key(track, eff_lay)
                    cand = TrackModel(track, eff_lay)
                    if cand.build_from_spline(
                        sp_data.get('points') or [],
                        length_m=sp_data.get('length_m', sp_data.get('track_length_m', sp_data.get('length'))),
                        track=track,
                        layout=eff_lay,
                        is_closed=sp_data.get('is_closed', None),
                        sector_names=sp_data.get('sector_names'),
                    ) and self._track_length_matches(cand.length, expected_len) and self._apply_model_if_current(cand, seq, tkey, cspec, source_label='spline'):
                        splits = sp_data.get('lap_splits') or []
                        if isinstance(splits, list) and len(splits) >= 1:
                            self._track_lap_splits = [float(x) for x in splits if 0.01 < float(x) < 0.99]
                        try:
                            cand.save(self._cache_path(save_key))
                        except Exception:
                            pass
                        self.log('MODEL_READY', f'CSP spline model loaded ({tkey}); {len(cand.corners)} corners; closed={cand.is_closed}')
                        self.prewarm_voice_for_model(len(cand.corners))
                        return

                cand = TrackModel(track, lay)
                if (lay and cand.load(tkey)) or ((not lay) and cand.load(track)):
                    if not self._track_length_matches(cand.length, expected_len):
                        self.log('MODEL_WARN', f'rejected AI model ({tkey}): length {cand.length:.0f}m != expected {expected_len:.0f}m')
                    elif self._apply_model_if_current(cand, seq, tkey, cspec, source_label='file'):
                        self.log('MODEL_READY', f'AI model loaded ({tkey}); {len(cand.corners)} corners; source={cand.source}')
                        self.prewarm_voice_for_model(len(cand.corners))
                        return

                cp = self._cache_path(tkey)
                cand = TrackModel(track, lay)
                if cand.load_cache(cp) and len(cand.corners) >= 1:
                    if not self._track_length_matches(cand.length, expected_len):
                        self.log('MODEL_WARN', f'rejected cached model ({tkey}): length {cand.length:.0f}m != expected {expected_len:.0f}m')
                    elif self._apply_model_if_current(cand, seq, tkey, cspec, source_label='cache'):
                        self.log('MODEL_READY', f'cached model loaded ({tkey}); {len(cand.corners)} corners')
                        self.prewarm_voice_for_model(len(cand.corners))
                        return

                for path in model_fallback_files:
                    if seq != getattr(self, '_track_init_seq', 0):
                        return
                    try:
                        cand = TrackModel(track, lay)
                        rows = best_rows if (path == best_path and best_rows is not None) else load_csv(path)
                        if cand.build_from_rows(rows, track) and len(cand.corners) >= 1:
                            if not self._track_length_matches(cand.length, expected_len):
                                self.log('MODEL_WARN', f'rejected prior lap model ({tkey}): length {cand.length:.0f}m != expected {expected_len:.0f}m')
                                continue
                            cand.layout = lay
                            cand.track_key = tkey
                            if self._apply_model_if_current(cand, seq, tkey, cspec, source_label='recorded'):
                                if not self.reference and is_valid_lap(rows):
                                    self.reference = rows
                                    self.fastest_lap_rows = rows
                                    ms_fb = compute_lap_time_ms(rows)
                                    if ms_fb:
                                        self.fastest_lap_ms = ms_fb
                                        self.fastest_lap_time_str = format_lap_time(ms_fb)
                                try:
                                    cand.save(cp)
                                except Exception:
                                    pass
                                self.log('MODEL_READY', f'prior lap model loaded ({tkey}); {len(cand.corners)} corners')
                                self.prewarm_voice_for_model(len(cand.corners))
                                return
                    except Exception as e:
                        self.log('MODEL_WARN', str(e))
                self.log('MODEL_WAIT', f'no AI/spline/cache model yet for {tkey}; waiting for CSP spline or first lap')
            except Exception as e:
                self.log('MODEL_WARN', f'init error: {e!r}')

        if async_load:
            threading.Thread(target=_do_init, daemon=True, name='TrackInitWorker').start()
        else:
            _do_init()
    def _current_corner_index(self):
        corners = getattr(self.model, 'corners', None) or []
        if not corners:
            return 0
        lt = getattr(self, 'latest_telemetry', None)
        if lt and getattr(self.model, 'ready', False):
            try:
                c, _ = self.model.next_corner(lt.progress)
                if c is not None:
                    for idx, item in enumerate(corners):
                        if item.number == c.number:
                            return idx
            except Exception:
                pass
        return 0

    def _corner_warm_texts(self, c, corners, pack=None):
        total = max(1, len(corners))
        is_closed = bool(getattr(self.model, 'is_closed', True))
        nxt_c = self.model.next_corner_after(c) if hasattr(self.model, 'next_corner_after') else None
        nxt = nxt_c.number if nxt_c is not None else ((c.number % total) + 1)
        texts = [
            f'Turn {c.number}: brake now.',
            f'Turn {c.number}: carry speed.',
            'Turn in.',
            f'Turn {c.number}: turn in now.',
            'Turn in, carry speed.',
            f'Turn {c.number}: turn in, carry speed.',
            f'Turn {c.number}: set up wide.',
            f'Turn {c.number}: stay wide. Brake point ahead.',
            f'Turn {c.number}: stay wide and look to the apex.',
            f'Turn {c.number}: Exit priority. Square entry, early power.',
            f'Turn {c.number}: Sacrifice exit. Stay right for Turn {nxt}.',
            f'Turn {c.number}: Sacrifice exit. Stay left for Turn {nxt}.',
            f'Turn {c.number}: trail the brake in, do not dump it.',
            'Bleed off the brake, weight is on the nose.',
            'Unwind the wheel, then squeeze power.',
            f'Brake now for Turn {c.number}.',
            f'Apex Turn {c.number}: release the brake and let it run.',
            f'Apex Turn {c.number}: release the brake.',
            f'Exit Turn {c.number}: unwind and build throttle now.',
            f'Turn {c.number}: missed apex. Brake earlier next time.',
            f'Turn {c.number}: missed apex wide. Overcarried speed—brake earlier next time.',
            f'Turn {c.number}: missed apex wide. Trail brake and tighten your line.',
            f'Turn {c.number}: turned in too early. Be patient with turn-in.',
            f'Turn {c.number}: overslowed at apex. Carry more roll speed.',
            f'Turn {c.number}: late on throttle. Get back to power earlier.',
            f'Turn {c.number}: great apex and exit. Clean line.',
            f'Build speed toward Turn {nxt}.',
            f'Lap complete. Focus on Turn {c.number} this lap.',
        ]
        # Track-pack / AMP landmarks (only for the matching track)
        lm = None
        if _is_amp_track(getattr(self.model, 'track', '') or ''):
            lm = getattr(Instructor, 'AMP_LANDMARKS', {}).get(c.number)
        if not lm and isinstance(pack, dict):
            lms = pack.get('landmarks') or {}
            lm = lms.get(str(c.number)) or lms.get(c.number)
        if isinstance(lm, dict):
            if lm.get('brake'):
                texts.append(f"Turn {c.number}: brake {lm['brake']}.")
                texts.append(f"Turn {c.number}: stay wide. Brake {lm['brake']} ahead.")
            if lm.get('concise'):
                texts.append(f"Turn {c.number}: {lm['concise']}.")
                texts.append(f"{lm['concise']}.")

        profile = {}
        try:
            profile = self.coach._reference_profile(c, self.model, self.reference if self.reference else None)
        except Exception:
            profile = {}
        target_v = 0.0
        try:
            target_v = self.coach._corner_speed(c, self.model, self.reference if self.reference else None)
        except Exception:
            target_v = 0.0
        pred_g = int(profile.get('target_gear', 0) or 0)
        if pred_g <= 0 and target_v > 0.0:
            try:
                if hasattr(self.coach, 'car_profile'):
                    pred_g = int(self.coach.car_profile.predict_gear(target_v) or 0)
            except Exception:
                pred_g = 0
        cspec = self._csp_status.get('car_spec') if isinstance(getattr(self, '_csp_status', None), dict) else None
        max_gears = min(10, max(6, int((cspec or {}).get('gear_count') or 8)))
        if pred_g >= 1:
            gears = sorted({max(1, pred_g - 1), min(max_gears, pred_g), min(max_gears, pred_g + 1)})
        else:
            gears = list(range(1, min(max_gears, 8) + 1))

        speed_phrases = []
        if hasattr(self.coach, '_format_target_speed_phrase'):
            for v_cand in (target_v, float(profile.get('target_speed', 0.0) or 0.0)):
                if v_cand > 10.0:
                    p_str = self.coach._format_target_speed_phrase(v_cand)
                    if p_str not in speed_phrases:
                        speed_phrases.append(p_str)
        if speed_phrases:
            spd_val = speed_phrases[0]
            texts.extend([
                f'Turn {c.number}: target {spd_val}.',
                f'Turn {c.number}: target {spd_val}. Set up wide.',
                f'Turn {c.number}: target {spd_val}, Exit priority.',
                f'Turn {c.number}: target {spd_val}, Exit priority. Square entry, early power.',
                f'Turn {c.number}: target {spd_val}. Sacrifice exit, stay right for Turn {nxt}.',
                f'Turn {c.number}: target {spd_val}. Sacrifice exit, stay left for Turn {nxt}.',
                f'Turn {c.number}: target {spd_val}, stay wide.',
                f'Turn {c.number}: brake to {spd_val}.',
            ])
            if isinstance(lm, dict) and lm.get('brake'):
                texts.append(f"Turn {c.number}: target {spd_val}, brake {lm['brake']} ahead.")
            for sv in speed_phrases:
                texts.extend([
                    f'Turn {c.number}: {sv}.',
                    f'Target {sv}.',
                    f'Turn {c.number}: carry {sv}.',
                    f'Carry {sv}.',
                    f'Turn {c.number}: brake to {sv}.',
                    f'Watch Turn {c.number} — slow early to {sv}.',
                    f'Coming in fast for Turn {c.number}, slow to {sv}.',
                    f'Coming in fast for Turn {c.number} — slow to {sv}.',
                    f'Coming in fast — slow to {sv}.',
                    f'Approaching Turn {c.number} too fast! Brake early to {sv}!',
                    f'Too fast! Brake hard to {sv}!',
                    f'Still too fast for Turn {c.number} — brake harder to {sv}!',
                    f'Coming in fast for Turn {c.number}, slow to {sv}, Exit priority.',
                ])
                for g in gears:
                    texts.append(f'Turn {c.number}: {sv}, Gear {g}.')
                    texts.append(f'Coming in fast for Turn {c.number}, slow to {sv}, Gear {g}.')
            texts.extend([
                f'Still too fast for Turn {c.number} — brake harder!',
                f'Too fast for Turn {c.number}! Brake hard!',
                f'Approaching Turn {c.number} too fast! Brake early!',
            ])
            for g in gears:
                texts.append(f'Turn {c.number}: target {spd_val}, Gear {g}.')
                texts.append(f'Turn {c.number}: target {spd_val}, Gear {g}. Set up wide.')
                texts.append(f'Turn {c.number}: target {spd_val}, Gear {g}, Exit priority.')
                texts.append(f'Turn {c.number}: target {spd_val}, Gear {g}. Sacrifice exit, stay right for Turn {nxt}.')
                texts.append(f'Turn {c.number}: target {spd_val}, Gear {g}. Sacrifice exit, stay left for Turn {nxt}.')
                texts.append(f'Turn {c.number}: brake to {spd_val}, Gear {g}.')

        for g in gears:
            texts.append(f'Turn {c.number}: brake, Gear {g}.')
            texts.append(f'Turn {c.number}: brake, gear {g}.')
            texts.append(f'Turn {c.number}: Gear {g}. Set up wide.')
            texts.append(f'Turn {c.number}: gear {g}. Set up wide.')
            texts.append(f'Turn {c.number}: Gear {g}. Exit priority. Square entry, early power.')
            texts.append(f'Turn {c.number}: Gear {g}. Sacrifice exit. Stay right for Turn {nxt}.')
            texts.append(f'Turn {c.number}: Gear {g}. Sacrifice exit. Stay left for Turn {nxt}.')
        if (not is_closed) and nxt_c is None:
            texts.append('Final sector: stay committed through the finish.')
        return texts

    def _prewarm_corner_window(self, start_idx=0, count=14, gen=None, voices=None, pack=None):
        if not self.voice.edge_available() or not self.voice.mode.startswith('Natural'):
            return 0
        corners = list(getattr(self.model, 'corners', None) or [])
        n = len(corners)
        if n == 0:
            return 0
        is_closed = bool(getattr(self.model, 'is_closed', True))
        voices_to_warm = voices or [self.voice.edge_voice]
        if gen is None:
            gen = getattr(self, '_prewarm_gen', None)
        if not hasattr(self, '_prewarmed_corners'):
            self._prewarmed_corners = set()
        warmed_now = 0
        steps = min(n, max(1, int(count)))
        for offset in range(steps):
            raw_idx = start_idx + offset
            if not is_closed and raw_idx >= n:
                break
            idx = raw_idx % n
            c = corners[idx]
            if c.number in self._prewarmed_corners:
                continue
            self._prewarmed_corners.add(c.number)
            texts = self._corner_warm_texts(c, corners, pack=pack)
            for v in voices_to_warm:
                for text in texts:
                    self.voice.prepare_for_voice(text, voice=v, gen=gen)
            warmed_now += 1
        return warmed_now

    def prewarm_voice_for_model(self, limit=3):
        """Pre-generate neural TTS cues (full track <=22 corners, sliding 14-corner window on huge tracks)."""
        if not self.voice.edge_available() or not self.voice.mode.startswith('Natural'):
            return
        try:
            corners = list(getattr(self.model, 'corners', None) or [])
            voices_to_warm = [self.voice.edge_voice]
            gen = self.voice.reset_prewarm()
            self._prewarm_gen = gen
            self._prewarmed_corners = set()
            high_priority_globals = [
                'Turn in.',
                'Turn in, carry speed.',
                'Brake now!',
                'Brake hard!',
                'Too fast! Brake hard!',
                'Approaching too fast! Brake early!',
                'Hit harder.',
                'Bleed slow.',
                'Bleed brake.',
                'Unwind.',
                'Bleed off the brake, weight is on the nose.',
                'Unwind the wheel, then squeeze power.',
                'Front lock!',
                'Front lock! Ease brake!',
                'Front lock! Release brake slightly.',
                'Front lock. Ease the brake slightly and keep the steering calm.',
                'Rear lock! Ease brake!',
                'Rear lock! Ease off the brake!',
                'Spinning! Both feet in!',
                'Track limits. Settle the car before the next input.',
                'Yellow flag! Slow down, no overtaking.',
                'Blue flag. Let faster traffic pass.',
                'No coasting — brake earlier or stay on gas.',
                'Instructor active. I will call braking points, gear targets, and apex timing.',
                'Lap complete. Clean lap, keep pushing.',
            ]
            for v in voices_to_warm:
                for text in high_priority_globals:
                    self.voice.prepare_for_voice(text, voice=v, gen=gen)
                for s in (1, 2, 3):
                    self.voice.prepare_for_voice(f'Sector {s}: green, up 0.1s.', voice=v, gen=gen)
                    self.voice.prepare_for_voice(f'Sector {s}: green, up 0.2s.', voice=v, gen=gen)
                    self.voice.prepare_for_voice(f'Sector {s}: down 0.4s.', voice=v, gen=gen)
                    self.voice.prepare_for_voice(f'Sector {s}: down 0.5s.', voice=v, gen=gen)

            from review_engine import load_track_pack
            pack = load_track_pack(getattr(self.model, 'track', ''), getattr(self.model, 'layout', ''))
            upfront = len(corners) if len(corners) <= 22 else 14
            start_idx = self._current_corner_index() if len(corners) > 22 else 0
            warmed = self._prewarm_corner_window(start_idx=start_idx, count=upfront, gen=gen, voices=voices_to_warm, pack=pack)
            self.log('VOICE_PREWARM', f'queued {warmed}/{len(corners)} corners across {len(voices_to_warm)} voices (gen={gen})')
        except Exception as e:
            self.log('VOICE_PREP_ERROR', repr(e))

    def drain_voice_events(self):
        while True:
            try:
                text = self.voice_done.get_nowait()
            except queue.Empty:
                break
            self.log('VOICE_COMPLETED', text)

    def drain_diag_queue(self):
        dq = getattr(self, '_diag_q', None)
        if dq is None or not hasattr(self, 'diagbox'):
            return
        lines = []
        for _ in range(250):
            try:
                lines.append(dq.get_nowait())
            except queue.Empty:
                break
        if lines:
            try:
                self.diagbox.insert('end', ''.join(lines))
                self.diagbox.see('end')
            except Exception:
                pass

    def log_coach_events(self):
        evs = self.coach.events
        ai = getattr(self, 'live_ai', None)
        now = time.time()
        for _, stage, msg in evs[self.last_coach_event:]:
            self.log(stage, msg)
            st_u = str(stage or '').upper()
            if ai is not None and ai.get_status().get('connected') and st_u in (
                'DEBRIEF', 'ACCELERATION', 'GOOD', 'HABIT', 'LAP_SUMMARY',
                'OVERSPEED', 'WIDE', 'COAST', 'COASTING_GAP', 'TRAIL_BRAKE',
                'LOAD_CELL', 'STEERING_SCRUB', 'STRING_THEORY', 'BRAKE_INCONSISTENCY',
            ):
                ai.push_telemetry_context(f'[LIVE TELEMETRY] {st_u}: {msg}')
                if (
                    ai.get_status().get('mic_enabled')
                    and not getattr(self, '_pending_ai_checkin', None)
                    and (now - float(getattr(self, '_last_ai_checkin_ts', 0.0) or 0.0)) >= 20.0
                ):
                    self._pending_ai_checkin = (
                        f"[SAFE STRAIGHT TEACHER CHECK-IN] Telemetry event ({st_u}): {msg}. "
                        "Give 1 short, natural coaching sentence (or quick question if it's a repeated fault)."
                    )
            if stage.startswith('CORNER_') and stage.endswith('_LOCKED') and self.model.ready:
                try:
                    n = int(stage.split('_')[1])
                    if n != getattr(self, '_last_prewarm_corner', None):
                        self._last_prewarm_corner = n
                        corners = self.model.corners or []
                        idx = next((i for i, x in enumerate(corners) if x.number == n), -1)
                        if idx >= 0 and len(corners) > 22:
                            self._prewarm_corner_window(start_idx=idx + 1, count=10, gen=getattr(self, '_prewarm_gen', None))
                except Exception as e:
                    self.log('VOICE_PREP_ERROR', repr(e))
        self.last_coach_event = len(evs)
    def export_diag(self):
        p = os.path.join(LOGS, f'diagnostics_{datetime.now():%Y%m%d_%H%M%S}.json')
        lock = getattr(self, '_diag_lock', None)
        if lock:
            with lock:
                ev_snapshot = list(self.diag)
        else:
            ev_snapshot = list(getattr(self, 'diag', []))
        payload = {
            'version': VERSION,
            'track_key': getattr(self, 'active_track_key', ''),
            'layout': getattr(self, 'active_layout', ''),
            'car': getattr(self, 'active_car', ''),
            'events': ev_snapshot,
            'model': {
                'track': self.model.track,
                'track_key': getattr(self.model, 'track_key', ''),
                'is_closed': bool(getattr(self.model, 'is_closed', True)),
                'length_m': round(float(getattr(self.model, 'length', 0.0) or 0.0), 1),
                'source': self.model.source,
                'ready': self.model.ready,
                'corners': len(self.model.corners),
            },
            'coaching_enabled': self.coach.enabled,
            'voice_mode': self.voice.mode,
            'voice': self.voice.edge_voice if self.voice.edge_available() else 'Windows default',
            'csp_status': getattr(self, '_csp_status', {}),
            'session': {'file': self.session.path, 'completed': list(getattr(self.session, 'completed', []) or [])},
        }
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(payload, f, indent=2)
        if getattr(self, 'coach', None):
            self.coach.last_message = f'Diagnostics saved to {os.path.basename(p)}'
        if not getattr(self, 'cockpit_web', None):
            messagebox.showinfo('Diagnostics saved', p)

    def reference_speed_at(self, progress):
        if not self.reference:
            return None
        ref_id = id(self.reference)
        if (
            not hasattr(self, '_ref_progs')
            or getattr(self, '_ref_source_len', 0) != len(self.reference)
            or getattr(self, '_ref_source_id', None) != ref_id
        ):
            valid = [r for r in self.reference if getattr(r, 'speed', 0) > 5]
            if not valid:
                return None
            self._ref_sorted = sorted(valid, key=lambda r: r.progress)
            self._ref_progs = [r.progress for r in self._ref_sorted]
            self._ref_source_len = len(self.reference)
            self._ref_source_id = ref_id
        is_closed = bool(getattr(self.model, 'is_closed', True))
        p = (progress % 1.0) if is_closed else max(0.0, min(1.0, float(progress)))
        i = bisect.bisect_left(self._ref_progs, p)
        n = len(self._ref_progs)
        if is_closed:
            cand = [self._ref_sorted[(i - 1) % n], self._ref_sorted[i % n]]
            best = min(cand, key=lambda r: abs((r.progress - p + 0.5) % 1.0 - 0.5))
        else:
            cand = [self._ref_sorted[max(0, i - 1)], self._ref_sorted[min(n - 1, i)]]
            best = min(cand, key=lambda r: abs(r.progress - p))
        return float(best.speed)

    def _effective_corner_target(self, c):
        if not c:
            return 0.0, 0, {}
        ref = self.reference if getattr(self, 'reference', None) else None
        profile = self.coach._reference_profile(c, self.model, ref)
        target = profile.get('target_speed', self.coach._corner_speed(c, self.model, ref))
        car_prof = getattr(self.coach, 'car_profile', None)
        target_gear = profile.get('target_gear', 0)
        if not target_gear and target and car_prof and hasattr(car_prof, 'predict_gear'):
            try:
                target_gear = int(car_prof.predict_gear(target) or 0)
            except Exception:
                target_gear = 0
        return float(target or 0.0), int(target_gear or 0), profile

    def speed_status(self, t):
        if not self.model.ready:
            return 'LEARNING', 0, 0, 'green'
        c, dist = self.model.next_corner(t.progress)
        if not c:
            return 'GREEN', 0, 0, 'green'
        if hasattr(self.coach, '_is_flat_override') and self.coach._is_flat_override(c.number):
            target_f, _, _ = self._effective_corner_target(c)
            return 'GREEN', target_f, dist, 'green'
        target, _, _ = self._effective_corner_target(c)
        speed_mps = max(5.0, t.speed / 3.6)
        grade = self.model.grade_at(t.progress) if hasattr(self.model, 'grade_at') else 0.0
        car_prof = getattr(self.coach, 'car_profile', None)
        brake_dist = self.coach.effective_brake_distance(c, t.speed, target, grade=grade, car_profile=car_prof)
        warn_dist = brake_dist + max(15.0, min(35.0, speed_mps * 0.8))

        expected_ref = self.reference_speed_at(t.progress)
        if expected_ref is not None:
            delta_ref = t.speed - expected_ref
            if dist < -10:
                if delta_ref >= 14:
                    return 'EXIT OVERPUSH', expected_ref, dist, 'yellow'
                if delta_ref <= -14:
                    return 'EXIT OVERSLOW', expected_ref, dist, 'yellow'
                return 'EXIT OPTIMAL', expected_ref, dist, 'green'
            if delta_ref >= 12 and (dist <= brake_dist + 20 or dist <= 180):
                return 'RED - OVERSHOOT', expected_ref, dist, 'red'
            if delta_ref >= 5 and (dist <= warn_dist + 40 or dist <= 260):
                return 'YELLOW - LIFT', expected_ref, dist, 'yellow'
            return 'GREEN', expected_ref, dist, 'green'

        delta = t.speed - target
        if dist < -10:
            if delta > 15:
                return 'EXIT OVERPUSH', target, dist, 'yellow'
            return 'EXIT OPTIMAL', target, dist, 'green'
        if dist <= brake_dist and delta > 5:
            return 'OVERSHOOT - BRAKE', target, dist, 'red'
        if dist <= warn_dist and delta > 2:
            return 'YELLOW - LIFT', target, dist, 'yellow'
        return 'GREEN', target, dist, 'green'

    def overlay_segments(self, t):
        if not self.model.ready:
            return []
        c, dist = self.model.next_corner(t.progress)
        if not c:
            return []
        flat_cur = bool(hasattr(self.coach, '_is_flat_override') and self.coach._is_flat_override(c.number))
        target, _, _ = self._effective_corner_target(c)
        speed_mps = max(5.0, t.speed / 3.6)
        grade = self.model.grade_at(t.progress) if hasattr(self.model, 'grade_at') else 0.0
        car_prof = getattr(self.coach, 'car_profile', None)
        need_slow = (not flat_cur) and (t.speed > target + 2.0)
        brake_dist = self.coach.effective_brake_distance(c, t.speed, target, grade=grade, car_profile=car_prof) if need_slow else 0.0
        warn_dist = (brake_dist + max(15.0, min(35.0, speed_mps * 0.8))) if need_slow else 0.0
        track_len = getattr(self.model, 'length', 1000.0) or 1000.0
        is_closed = bool(getattr(self.model, 'is_closed', True))

        # Precompute lookahead for the corner AFTER c so 360m ribbon never snaps from green to red after apex
        c2 = self.model.next_corner_after(c) if hasattr(self.model, 'next_corner_after') else None
        dist2 = None
        target2 = 0.0
        brake_dist2 = 0.0
        warn_dist2 = 0.0
        if c2 is not None and c2 is not c:
            flat_next = bool(hasattr(self.coach, '_is_flat_override') and self.coach._is_flat_override(c2.number))
            gap12 = self.model.dist_between(c.progress, c2.progress) if hasattr(self.model, 'dist_between') else 999.0
            if (not flat_next) and 10.0 <= gap12 <= 360.0:
                dist2 = dist + gap12
                target2, _, _ = self._effective_corner_target(c2)
                # Use max of current speed and Corner 1 exit speed as projected speed into Corner 2
                proj_v2 = max(t.speed, min(t.speed, target) + min(45.0, gap12 * 0.25))
                if proj_v2 > target2 + 2.0:
                    g2 = self.model.grade_at(c2.brake) if hasattr(self.model, 'grade_at') else 0.0
                    brake_dist2 = self.coach._brake_distance(proj_v2, target2, grade=g2, car_profile=car_prof)
                    warn_dist2 = brake_dist2 + max(15.0, min(32.0, (proj_v2 / 3.6) * 0.7))

        is_overshoot = (dist > 0 and brake_dist > 0.0 and dist <= brake_dist and t.speed > target + 5.0)
        heavy_over = (t.speed > target + 8.0)

        out = []
        for meters in range(0, 361, 4):
            rem = dist - meters
            p_raw = t.progress + meters / max(1.0, track_len)
            if not is_closed and p_raw > 1.0:
                break
            p_seg = (p_raw % 1.0) if is_closed else p_raw
            ref_seg_v = self.reference_speed_at(p_seg)

            if is_overshoot and meters <= min(60, dist + 20):
                color = 'red'
            elif rem < -8:
                if dist2 is not None and brake_dist2 > 0.0:
                    rem2 = dist2 - meters
                    if 0.0 <= rem2 <= brake_dist2:
                        color = 'red' if (max(t.speed, target) > target2 + 8.0) else 'yellow'
                    elif brake_dist2 < rem2 <= warn_dist2:
                        color = 'yellow'
                    else:
                        color = 'green'
                elif (not flat_cur) and dist < 0 and dist > -60:
                    if ref_seg_v is not None and t.speed > ref_seg_v + 14:
                        color = 'red'
                    elif ref_seg_v is not None and t.speed < target - 12 and meters <= 20:
                        color = 'yellow'
                    else:
                        color = 'green'
                else:
                    color = 'green'
            elif rem < 0:
                if flat_cur:
                    color = 'green'
                elif t.speed > target + 12 and dist <= 4:
                    color = 'red'
                elif t.speed > target + 5 and dist <= 8:
                    color = 'yellow'
                else:
                    color = 'green'
            elif not need_slow:
                color = 'green'
            elif rem <= brake_dist:
                if dist <= brake_dist:
                    if t.speed > target + 5:
                        color = 'red'
                    elif t.speed > target + 2:
                        color = 'yellow'
                    else:
                        color = 'green'
                else:
                    color = 'red' if heavy_over else 'yellow'
            elif rem <= warn_dist:
                color = 'yellow'
            else:
                color = 'green'

            out.append({'distance': meters, 'color': color})
        return out

    def get_ghost_state(self, t):
        fastest_str = getattr(self, 'fastest_lap_time_str', '--:--.---')
        if getattr(t, 'speed', 0.0) < 8.0:
            return {'active': False, 'x': 0.0, 'y': 0.0, 'z': 0.0, 'dir_x': 0.0, 'dir_z': 1.0, 'speed': 0.0, 'progress': 0.0, 'delta_s': 0.0, 'dist_m': 0.0, 'time_str': fastest_str}
        fl_rows = getattr(self, 'fastest_lap_rows', None)
        if not fl_rows or len(fl_rows) < 50:
            return {'active': False, 'x': 0.0, 'y': 0.0, 'z': 0.0, 'dir_x': 0.0, 'dir_z': 1.0, 'speed': 0.0, 'progress': 0.0, 'delta_s': 0.0, 'dist_m': 0.0, 'time_str': fastest_str}
        fl_id = id(fl_rows)
        if (
            not hasattr(self, '_ghost_src_len')
            or self._ghost_src_len != len(fl_rows)
            or getattr(self, '_ghost_src_id', None) != fl_id
        ):
            valid = [r for r in fl_rows if getattr(r, 'speed', 0) > 5 and getattr(r, 'lap_ms', 0) > 0]
            if not valid:
                valid = [r for r in fl_rows if getattr(r, 'speed', 0) > 5]
            if len(valid) < 30:
                return {'active': False, 'x': 0.0, 'y': 0.0, 'z': 0.0, 'dir_x': 0.0, 'dir_z': 1.0, 'speed': 0.0, 'progress': 0.0, 'delta_s': 0.0, 'dist_m': 0.0, 'time_str': fastest_str}
            self._ghost_by_prog = sorted(valid, key=lambda r: r.progress)
            self._ghost_progs = [r.progress for r in self._ghost_by_prog]
            self._ghost_by_time = sorted(valid, key=lambda r: r.lap_ms)
            self._ghost_times = [r.lap_ms for r in self._ghost_by_time]
            self._ghost_src_len = len(fl_rows)
            self._ghost_src_id = fl_id
        is_closed = bool(getattr(self.model, 'is_closed', True))
        p = max(0.0, min(0.9999 if is_closed else 1.0, float(t.progress)))
        np_len = len(self._ghost_progs)
        ip = bisect.bisect_left(self._ghost_progs, p)
        if is_closed:
            r0_p = self._ghost_by_prog[(ip - 1) % np_len]
            r1_p = self._ghost_by_prog[ip % np_len]
            dp = (r1_p.progress - r0_p.progress) % 1.0
            up = ((p - r0_p.progress) % 1.0) / max(1e-6, dp) if dp > 1e-6 else 0.0
        else:
            r0_p = self._ghost_by_prog[max(0, min(np_len - 1, ip - 1))]
            r1_p = self._ghost_by_prog[min(np_len - 1, ip)]
            dp = r1_p.progress - r0_p.progress
            up = (p - r0_p.progress) / max(1e-6, dp) if dp > 1e-6 else 0.0
        up = max(0.0, min(1.0, up))
        ghost_time_at_p = r0_p.lap_ms + up * (r1_p.lap_ms - r0_p.lap_ms)
        delta_s = (t.lap_ms - ghost_time_at_p) / 1000.0 if (t.lap_ms > 0 and ghost_time_at_p > 0) else 0.0

        nt_len = len(self._ghost_times)
        target_ms = t.lap_ms
        if target_ms <= 0 or target_ms > self._ghost_times[-1] + 5000:
            gx, gy, gz = r0_p.x, r0_p.y, r0_p.z
            g_speed = r0_p.speed
            g_prog = r0_p.progress
            dx = r1_p.x - r0_p.x
            dz = r1_p.z - r0_p.z
        else:
            it = bisect.bisect_left(self._ghost_times, target_ms)
            if it <= 0:
                r0_t, r1_t = self._ghost_by_time[0], self._ghost_by_time[min(1, nt_len - 1)]
                ut = 0.0
            elif it >= nt_len:
                r0_t, r1_t = self._ghost_by_time[-2], self._ghost_by_time[-1]
                ut = 1.0
            else:
                r0_t, r1_t = self._ghost_by_time[it - 1], self._ghost_by_time[it]
                dt_span = max(1e-6, r1_t.lap_ms - r0_t.lap_ms)
                ut = max(0.0, min(1.0, (target_ms - r0_t.lap_ms) / dt_span))
            gx = r0_t.x + ut * (r1_t.x - r0_t.x)
            gy = r0_t.y + ut * (r1_t.y - r0_t.y)
            gz = r0_t.z + ut * (r1_t.z - r0_t.z)
            g_speed = r0_t.speed + ut * (r1_t.speed - r0_t.speed)
            if is_closed:
                g_prog = (r0_t.progress + ut * (r1_t.progress - r0_t.progress)) % 1.0
            else:
                g_prog = max(0.0, min(1.0, r0_t.progress + ut * (r1_t.progress - r0_t.progress)))
            dx = r1_t.x - r0_t.x
            dz = r1_t.z - r0_t.z
        mag = math.hypot(dx, dz)
        dir_x = dx / max(1e-6, mag)
        dir_z = dz / max(1e-6, mag)
        track_len = getattr(self.model, 'length', 1000.0) or 1000.0
        if is_closed:
            dist_m = ((g_prog - t.progress + 0.5) % 1.0 - 0.5) * track_len
        else:
            dist_m = (g_prog - t.progress) * track_len
        return {
            'active': True,
            'x': round(gx, 3), 'y': round(gy, 3), 'z': round(gz, 3),
            'dir_x': round(dir_x, 3), 'dir_z': round(dir_z, 3),
            'speed': round(g_speed, 1), 'progress': round(g_prog, 4),
            'delta_s': round(delta_s, 3), 'dist_m': round(dist_m, 1),
            'time_str': fastest_str,
        }

    def check_sector_splits(self, t):
        fl_rows = getattr(self, 'fastest_lap_rows', None)
        fl_ms = getattr(self, 'fastest_lap_ms', None)
        if not fl_rows or not fl_ms or t.speed < 25.0:
            return
        splits = getattr(self, '_track_lap_splits', None)
        if not splits:
            splits = [1.0 / 3.0, 2.0 / 3.0]
        p = clamp(float(getattr(t, 'progress', 0.0) or 0.0), 0.0, 0.9999)
        sec = bisect.bisect_right(splits, p)
        if not hasattr(self, 'current_sector'):
            self.current_sector = 0
            self.last_sector_split_time = 0.0
        if sec != self.current_sector:
            prev_sec = self.current_sector
            self.current_sector = sec
            if sec == 0 and prev_sec >= len(splits):
                return
            now = time.time()
            if now - self.last_sector_split_time < 9.0:
                return
            self.last_sector_split_time = now
            target_p = splits[prev_sec] if prev_sec < len(splits) else ((prev_sec + 1) / (len(splits) + 1.0))
            ref_candidates = [r for r in fl_rows if getattr(r, 'lap_ms', 0) > 0]
            if not ref_candidates:
                return
            is_closed = bool(getattr(self.model, 'is_closed', True))
            if is_closed:
                best_ref = min(ref_candidates, key=lambda r: abs((r.progress - target_p + 0.5) % 1.0 - 0.5))
            else:
                best_ref = min(ref_candidates, key=lambda r: abs(r.progress - target_p))
            ref_sec_ms = getattr(best_ref, 'lap_ms', 0)
            curr_ms = getattr(t, 'lap_ms', 0)
            if curr_ms > 2000 and ref_sec_ms > 2000:
                delta_s = (curr_ms - ref_sec_ms) / 1000.0
                is_green = (delta_s <= 0.02)
                play_split_chime(is_green)
                s_num = prev_sec + 1
                if self._is_live_ai_primary_voice():
                    self.live_ai.push_telemetry_context(f'[SECTOR {s_num}] {delta_s:+.2f}s vs best lap.')
                elif is_green and delta_s <= -0.06:
                    self.voice.say(f'Sector {s_num}: green, up {abs(delta_s):.1f}s.', priority=False, level=0)
                elif delta_s > 0.40:
                    self.voice.say(f'Sector {s_num}: down {delta_s:.1f}s.', priority=False, level=0)

    def _build_state_payload(self, t):
        m_ready = bool(getattr(self.model, 'ready', False)) if getattr(self, 'model', None) else False
        c, dist = self.model.next_corner(t.progress) if m_ready else (None, 0)
        label, target, _, color = self.speed_status(t)
        _, target_gear, _ = self._effective_corner_target(c)
        ghost = self.get_ghost_state(t)
        grade = self.model.grade_at(t.progress) if (m_ready and hasattr(self.model, 'grade_at')) else 0.0
        car_prof = getattr(self.coach, 'car_profile', None)
        brake_dist = self.coach.effective_brake_distance(c, t.speed, target, grade=grade, car_profile=car_prof) if target else 0
        max_g = round(float(getattr(car_prof, 'max_g', 1.25) or 1.25), 2)
        tire_temp_range = list(getattr(car_prof, 'tire_temp_range', [65.0, 75.0, 95.0, 103.0]))
        g_lat = float(getattr(t, 'latg', 0.0))
        g_long = float(getattr(t, 'longg', 0.0))
        g_sum = math.hypot(g_lat, g_long)
        g_pct = min(1.0, round(g_sum / max(0.4, max_g), 2))
        tyres = [
            round(float(getattr(t, 'tyre_temp_fl', 0.0) or 0.0), 1),
            round(float(getattr(t, 'tyre_temp_fr', 0.0) or 0.0), 1),
            round(float(getattr(t, 'tyre_temp_rl', 0.0) or 0.0), 1),
            round(float(getattr(t, 'tyre_temp_rr', 0.0) or 0.0), 1),
        ]
        strat = getattr(c, 'strategy', 'BALANCED') if c else 'BALANCED'
        rem_to_brake = round(dist - brake_dist, 1) if (c and dist > 0 and brake_dist > 0) else 0.0
        tc = getattr(self.coach, 'telemetry_coach', None)
        hit_rate = round(getattr(tc, 'last_hit_rate', 0.0), 2) if tc else 0.0
        decay_rate = round(getattr(tc, 'last_decay_rate', 0.0), 2) if tc else 0.0
        load_cell = {'pressure': round(float(getattr(t, 'brake', 0.0) or 0.0), 3), 'hit_rate': hit_rate, 'decay_rate': decay_rate}
        traction_circle = {'lat': round(g_lat, 2), 'long': round(g_long, 2), 'combined': round(g_sum, 2), 'grip_pct': g_pct}
        self._state_seq = getattr(self, '_state_seq', 0) + 1
        lay = getattr(self, 'active_layout', '') or _norm_layout(getattr(t, 'layout', ''))
        tkey = getattr(self, 'active_track_key', '') or _make_track_key(getattr(t, 'track', ''), lay)
        car_id = getattr(t, 'car', '') or getattr(self, 'active_car', '')
        m_len = float(getattr(self.model, 'length', 0.0) or 0.0) if getattr(self, 'model', None) else 0.0
        if m_len <= 10.0:
            csp_s = getattr(self, '_csp_status', None)
            if isinstance(csp_s, dict):
                m_len = float(csp_s.get('length_m', csp_s.get('track_length_m', 0.0)) or 0.0)
        return {
            'seq': self._state_seq,
            'session_uid': getattr(self, 'session_uid', ''),
            'version': VERSION,
            'track': getattr(t, 'track', ''),
            'layout': lay,
            'layout_id': lay,
            'track_key': tkey,
            'car': car_id,
            'car_id': car_id,
            'speed': t.speed,
            'speed_unit': self._speed_unit(),
            'progress': t.progress,
            'lap': t.lap + 1,
            'message': self.coach.last_message,
            'track_ready': m_ready,
            'track_length_m': round(m_len, 1),
            'is_closed': bool(getattr(self.model, 'is_closed', True)) if getattr(self, 'model', None) else True,
            'grade': round(float(grade), 4),
            'corners': len(self.model.corners) if getattr(self, 'model', None) else 0,
            'track_corners': [
                {
                    'n': int(cn.number),
                    'name': str(getattr(cn, 'name', '') or ''),
                    'dir': str(getattr(cn, 'direction', '') or ''),
                    'apex': round(float(getattr(cn, 'apex', cn.progress) or 0.0), 5),
                    'turn_in': round(float(getattr(cn, 'turn_in', cn.progress) or 0.0), 5),
                    'exit': round(float(getattr(cn, 'exit', cn.progress) or 0.0), 5),
                }
                for cn in (getattr(self.model, 'corners', None) or [])
            ],
            'corner': c.__dict__ if c else None,
            'corner_distance': dist,
            'anchor_progress': round(float(getattr(t, 'progress', 0.0) or 0.0), 5),
            'target_gear': target_gear,
            'brake_distance': brake_dist,
            'brake_marker_dist': rem_to_brake,
            'model_source': getattr(self.model, 'source', '') if getattr(self, 'model', None) else '',
            'coaching_enabled': self.coach.enabled,
            'show_racing_line': getattr(self, 'show_racing_line', True),
            'last_cmd_id': getattr(self, 'last_cmd_id', ''),
            'speed_status': label,
            'target_speed': target,
            'speed_delta': (t.speed - target if target else 0),
            'line_error_m': getattr(self.coach, 'last_line_error', 0.0),
            'color': color,
            'line_segments': self.overlay_segments(t),
            'fastest_lap_time': getattr(self, 'fastest_lap_time_str', '--:--.---'),
            'fastest_lap_ms': getattr(self, 'fastest_lap_ms', None),
            'lap_delta_s': ghost.get('delta_s', 0.0),
            'ghost_car': ghost,
            'max_g': max_g,
            'tire_temp_range': tire_temp_range,
            'timestamp': time.time(),
            'g_lat': round(g_lat, 2),
            'g_long': round(g_long, 2),
            'g_sum': round(g_sum, 2),
            'g_pct': g_pct,
            'tyre_temps': tyres,
            'corner_strategy': strat,
            'load_cell': load_cell,
            'traction_circle': traction_circle,
            'steer_deg': round(float(self.coach._steer_deg(t)), 1),
            'throttle': round(float(getattr(t, 'throttle', 0.0) or 0.0), 3),
            'brake': round(float(getattr(t, 'brake', 0.0) or 0.0), 3),
            'ffb_pct': round(min(1.5, abs(float(getattr(t, 'final_ff', 0.0) or 0.0))), 3),
            'ffb_clipping': abs(float(getattr(t, 'final_ff', 0.0) or 0.0)) >= 0.96,
            'focus_label': (badges[0]['label'] if (badges := self._combined_focus_badges()) else ''),
            'target_brake_pct': round(clamp((max(0.0, dist - 8.0) / max(12.0, brake_dist - 8.0)) * 0.88, 0.0, 0.95) if (c and brake_dist > 10.0 and 8.0 < dist <= brake_dist + 4.0 and t.speed > (target or 0) + 5.0) else 0.0, 2),
        }

    def write_state(self, t):
        raw = json.dumps(self._build_state_payload(t))
        for sdir in self._state_search_dirs() if hasattr(self, '_state_search_dirs') else STATE_DIRS:
            try:
                tmp = os.path.join(sdir, 'state.tmp')
                with open(tmp, 'w', encoding='utf-8') as f:
                    f.write(raw)
                os.replace(tmp, os.path.join(sdir, 'state.json'))
            except Exception:
                pass

    def _write_state_for_telemetry(self, t):
        self.write_state(t)

    def _dispatch_state_write(self, t):
        sw = getattr(self, 'state_writer', None)
        if sw is not None:
            sw.submit(t)
        else:
            self.write_state(t)
    def _promote_fastest_lap(self, rows, ms, track_key='', car=''):
        if track_key and self.active_track_key and track_key.lower() != self.active_track_key.lower():
            return
        if car and self.active_car and car.lower() != self.active_car.lower():
            return
        if self.fastest_lap_ms is None or ms < self.fastest_lap_ms:
            self.fastest_lap_ms = ms
            self.fastest_lap_time_str = format_lap_time(ms)
            self.fastest_lap_rows = rows
            self.reference = rows
            self._invalidate_ref_caches()
            self.log('NEW_FASTEST_LAP', f'new fastest lap set: {self.fastest_lap_time_str}')
            if self._is_live_ai_primary_voice():
                self._pending_ai_checkin = (
                    f"[SAFE STRAIGHT TEACHER CHECK-IN] Driver just set a NEW FASTEST LAP: {self.fastest_lap_time_str}! "
                    "Celebrate it warmly in 1 quick energetic sentence."
                )
            else:
                self.voice.say(f'New fastest lap: {self.fastest_lap_time_str}.', priority=True, level=2)
            self.prewarm_voice_for_model(len(self.model.corners))

    def _on_lap_saved_callback(self, lap_path, new_rows, meta):
        try:
            if not self.running or not new_rows:
                return
            tkey = str((meta or {}).get('track_key', '') or '').strip()
            car = str((meta or {}).get('car', '') or '').strip()
            new_ms = (meta or {}).get('lap_time_ms') or compute_lap_time_ms(new_rows)
            if not self.model.ready and coverage(new_rows) >= 0.75:
                tr_name = getattr(new_rows[0], 'track', self.active_track)
                lay_name = _norm_layout((meta or {}).get('layout', '') or self.active_layout)
                cand = TrackModel(tr_name, lay_name)
                if cand.build_from_rows(new_rows, tr_name) and len(cand.corners) >= 1:
                    cand.layout = lay_name
                    cand.track_key = tkey or _make_track_key(tr_name, lay_name)
                    if self._apply_model_if_current(cand, self._track_init_seq, cand.track_key, source_label='recorded'):
                        try:
                            cand.save(self._cache_path(cand.track_key))
                        except Exception:
                            pass
                        self.log('MODEL_READY', f'first lap model learned ({cand.track_key}); {len(cand.corners)} corners')
                        self.prewarm_voice_for_model(len(cand.corners))
            if new_ms and (meta or {}).get('valid', False):
                self._promote_fastest_lap(new_rows, new_ms, track_key=tkey, car=car)
            elif new_ms:
                self.log('LAP_INVALID', f'Lap completed in {format_lap_time(new_ms)} had track limits or cuts; retained reference pace.')
            if hasattr(self, 'get_coach_stint_payload'):
                try:
                    stint_res = self.get_coach_stint_payload(apply_auto_study=True)
                except Exception:
                    stint_res = None
            ai = getattr(self, 'live_ai', None)
            if ai is not None and getattr(self, 'model', None) and self.model.ready:
                try:
                    sc = self._speed_scale() if hasattr(self, '_speed_scale') else KMH_TO_MPH
                    ulbl = self._speed_label() if hasattr(self, '_speed_label') else 'MPH'
                    lap_lessons = analyze_with_unit(
                        new_rows,
                        self.model,
                        reference=(self.reference if self.reference else None),
                        speed_unit=self._speed_unit(),
                    )
                    cur_map = {}
                    improved = []
                    repeated = []
                    prev_map = getattr(self, '_prev_lap_corner_map', {}) or {}
                    for lr in (lap_lessons or []):
                        cn = int(lr.number)
                        loss = round(float(getattr(lr, 'time_loss_est', 0.0) or 0.0), 2)
                        line_err = round(float(getattr(lr, 'line_error_m', 0.0) or 0.0), 1)
                        coast = int(round(float(getattr(lr, 'coasting_ms', 0.0) or 0.0)))
                        spd_d = round(float(getattr(lr, 'speed_delta', 0.0) or 0.0) * sc, 1)
                        cur_map[cn] = {
                            'turn': cn,
                            'time_loss_s': loss,
                            'line_error_m': line_err,
                            'coasting_ms': coast,
                            'speed_delta': spd_d,
                            'skill_score': int(getattr(lr, 'skill_score', 0) or 0),
                            'lesson': str(getattr(lr, 'lesson', '') or ''),
                        }
                        prev = prev_map.get(cn)
                        if prev:
                            gain_s = float(prev.get('time_loss_s', 0.0)) - loss
                            if gain_s >= 0.35 or (float(prev.get('line_error_m', 0.0)) - line_err >= 1.2 and loss <= 0.25):
                                improved.append((gain_s, cn, loss, line_err))
                            elif loss >= 0.30 and float(prev.get('time_loss_s', 0.0)) >= 0.30:
                                repeated.append((loss, cn, line_err, spd_d, coast))
                        elif loss >= 0.45:
                            repeated.append((loss, cn, line_err, spd_d, coast))
                    self._prev_lap_corner_map = cur_map
                    top_str = ', '.join(
                        f"T{x.number} (-{x.time_loss_est:.2f}s)"
                        for x in sorted(lap_lessons or [], key=lambda z: z.time_loss_est, reverse=True)[:3]
                    ) or 'clean lap'
                    lap_s_str = format_lap_time(new_ms) if new_ms else 'partial'
                    ctx_msg = (
                        f"[TELEMETRY UPDATE] Driver just completed Lap {getattr(new_rows[-1], 'lap', '?')} "
                        f"in {lap_s_str} ({ulbl}). Top time losses: {top_str}."
                    )
                    if improved:
                        best_i = max(improved)
                        ctx_msg += f" Improved Turn {best_i[1]} by {best_i[0]:.2f}s!"
                    if repeated:
                        worst_r = max(repeated)
                        ctx_msg += f" Repeated issue on Turn {worst_r[1]} (losing {worst_r[0]:.2f}s, {worst_r[2]:.1f}m off apex)."
                    ai.push_telemetry_context(ctx_msg)
                    if improved and (not repeated or max(improved)[0] >= 0.45):
                        bi = max(improved)
                        self._pending_ai_checkin = (
                            f"[SAFE STRAIGHT TEACHER CHECK-IN] Driver just improved Turn {bi[1]} by {bi[0]:.2f}s "
                            f"(now {bi[2]:.2f}s loss, {bi[3]:.1f}m apex error). Give 1 short encouraging praise sentence."
                        )
                    elif repeated:
                        wr = max(repeated)
                        self._pending_ai_checkin = (
                            f"[SAFE STRAIGHT TEACHER CHECK-IN] Driver lost {wr[0]:.2f}s on Turn {wr[1]} again "
                            f"({wr[2]:.1f}m off apex, {wr[3]:+.0f} {ulbl} delta, {wr[4]}ms coast). "
                            "Ask ONE short diagnostic question to help them feel why, or suggest a 1-turn drill."
                        )
                except Exception as exc:
                    self.log('GEMINI_LIVE_LAP_ERR', repr(exc))
        except Exception as e:
            self.log('LAP_ERROR', repr(e))

    def _on_telemetry_sample(self, t):
        self.latest_telemetry = t
        if not self.running:
            return

        # Track Fanatec 8Nm FFB clipping & Load Cell Brake Gamma linearity
        if getattr(t, 'speed', 0.0) > 35.0:
            ff_abs = abs(float(getattr(t, 'final_ff', 0.0) or 0.0))
            self._ffb_active_samples = getattr(self, '_ffb_active_samples', 0) + 1
            if ff_abs >= 0.96:
                self._ffb_clip_samples = getattr(self, '_ffb_clip_samples', 0) + 1
            brk_val = float(getattr(t, 'brake', 0.0) or 0.0)
            if brk_val > 0.05:
                if brk_val < 0.30:
                    self._brake_low_samples = getattr(self, '_brake_low_samples', 0) + 1
                else:
                    self._brake_mid_samples = getattr(self, '_brake_mid_samples', 0) + 1
                tot_b = self._brake_low_samples + self._brake_mid_samples
                if tot_b >= 180:
                    self._brake_gamma_warning = (self._brake_low_samples / float(tot_b)) > 0.78

        # 1. Check if race session canceled/ended in Assetto Corsa (thread-safe flags only; Tk sync runs in tick())
        ac_st = getattr(t, 'status', 2)
        if ac_st == 0 and getattr(self, 'session_active', False):
            self.session_active = False
            self._race_canceled = True
            self.session.current = []
            self.log('RACE_CANCELED', 'AC returned status 0 (session ended/canceled); session paused and current lap cleared')

        # 2. Rolling launch auto-detect (> 15 km/h while in live session)
        if not getattr(self, 'session_active', False) and getattr(t, 'speed', 0.0) >= 15.0 and ac_st == 2:
            self.session_active = True
            self._race_canceled = False
            if hasattr(self.session, 'fsm'):
                self.session.fsm.launched = True
            self.log('SESSION_AUTO_START', 'Rolling launch detected (> 15 km/h); session auto-started')
            ai = getattr(self, 'live_ai', None)
            if ai is not None and ai.has_key and not getattr(self, '_user_muted_live_mic', False):
                ai.set_mic_enabled(True)

        # 3. Track/layout/car initialization runs even while staged in pits/grid
        cur_track = str(getattr(t, 'track', '') or '').strip()
        cur_car = str(getattr(t, 'car', '') or '').strip()
        csp = getattr(self, '_csp_status', {}) if isinstance(getattr(self, '_csp_status', None), dict) else {}
        csp_age_s = time.time() - float(getattr(self, '_csp_last_seen_ts', 0.0) or 0.0)
        if isinstance(csp, dict) and csp_age_s < 2.0:
            if 'abs_in_action' in csp and csp.get('abs_in_action') is not None:
                try:
                    t.abs_active = 1.0 if bool(csp.get('abs_in_action')) else 0.0
                except Exception:
                    pass
            if 'tc_in_action' in csp and csp.get('tc_in_action') is not None:
                try:
                    t.tc_active = 1.0 if bool(csp.get('tc_in_action')) else 0.0
                except Exception:
                    pass
        csp_track = str(csp.get('track_id', '') or '').strip()
        csp_fresh = isinstance(csp, dict) and csp_age_s < 10.0
        csp_lay = _norm_layout(csp.get('layout_id', '')) if (csp_fresh and csp_track and csp_track.lower() == cur_track.lower()) else ''
        cur_lay = _norm_layout(getattr(t, 'layout', '') or csp_lay or (self.active_layout if cur_track == self.active_track else ''))
        cur_tkey = _make_track_key(cur_track, cur_lay)
        if cur_track and (not self.track_init_done or self.active_session_pair != (cur_tkey, cur_car)):
            if cur_car and hasattr(self.coach, 'set_car'):
                try:
                    ac_spec = self.ac.read_car_spec()
                    if ac_spec and ac_spec.get('car_id') == cur_car:
                        self.coach.set_car(cur_car, ac_spec)
                except Exception:
                    pass
            self.initialize_track_once(cur_track, car=cur_car, layout=cur_lay, async_load=True)

        now = time.time()
        if not getattr(self, 'session_active', False):
            if hasattr(self.session, 'fsm'):
                self.session.fsm.update(t)
            if now - getattr(self, '_last_state_write', 0.0) >= 0.05:
                self._last_state_write = now
                self._dispatch_state_write(t)
            return

        # 4. Update session & async lap recording
        is_closed = bool(getattr(self.model, 'is_closed', True)) if getattr(self, 'model', None) else True
        completed_lap = self.session.add(t, is_closed=is_closed, layout=cur_lay, on_lap_saved=self._on_lap_saved_callback)
        if completed_lap and self.session.writer is None:
            self._handle_completed_lap_async(completed_lap)

        # 5. Driving coaching at 60 Hz if on active track
        state = self.session.fsm.state
        if state in ('FLYING', 'OUT_LAP') and self.model.ready and self.coach.enabled:
            if self.coach.corner_no is None:
                self.log('COACH_READY', f'finite-state instructor active; {len(self.model.corners)} corners; proactive distance cues')
            if not self.coach_online_announced:
                self.log('COACH_ONLINE', 'voice instructor active and ready for proactive corner coaching')
                ai = getattr(self, 'live_ai', None)
                ai_st = ai.get_status() if ai is not None else {}
                if ai_st.get('connected') and ai_st.get('mic_enabled'):
                    drill = ai_st.get('current_drill') or 'clean braking and apex precision'
                    ai.trigger_proactive_checkin(
                        f"[SAFE STRAIGHT TEACHER CHECK-IN] Driver just rolled out onto {self.active_track or 'track'} "
                        f"in {self.active_car or 'the car'}. Active focus: {drill}. Give 1 crisp welcome sentence."
                    )
                else:
                    self.voice.say('Instructor active. I will call braking points, gear targets, and apex timing.', True)
                self.coach_online_announced = True
            msgs = self.coach.update(t, self.model, self.reference if self.reference else None, now)
            cues_meta = list(getattr(self.coach, 'last_cues_meta', None) or [])
            track_len = float(getattr(self.model, 'length', 0.0) or 0.0) or None
            prio_map = {'HIGH': 2, 'CRITICAL': 2, 'MED': 1, 'MEDIUM': 1, 'LOW': 0}
            ai_live_active = self._is_live_ai_primary_voice()
            for idx, m in enumerate(msgs):
                try:
                    meta = cues_meta[idx] if idx < len(cues_meta) else {}
                    self.log('VOICE_SENT', m)
                    stage_u = str(meta.get('stage', '') or '').upper()
                    m_low = m.lower()
                    default_lvl = 2 if any(w in m_low for w in ('brake', 'lock', 'track limits', 'new fastest lap', 'hit harder', 'bleed')) else (
                        1 if any(w in m_low for w in ('turn in', 'carry speed', 'unwind')) else 0
                    )
                    raw_prio = meta.get('priority', default_lvl)
                    if isinstance(raw_prio, str):
                        lvl = prio_map.get(raw_prio.strip().upper(), default_lvl)
                    else:
                        try:
                            lvl = int(raw_prio)
                        except (TypeError, ValueError):
                            lvl = default_lvl

                    is_critical_safety = stage_u in ('OVERSPEED', 'SAFETY')
                    if ai_live_active:
                        if stage_u in ('BRAKE', 'OVERSPEED', 'SAFETY', 'DEBRIEF', 'WIDE', 'COAST', 'TURN_IN') and getattr(self, 'live_ai', None) is not None:
                            self.live_ai.push_telemetry_context(f'[LIVE CUE] {stage_u}: {m}')
                        if (not is_critical_safety) and getattr(getattr(self, 'live_ai', None), 'is_conversing', False):
                            self.coach.last_message = m
                            continue
                        is_urgent_reflex = (
                            stage_u in ('SAFETY', 'OVERSPEED', 'BRAKE', 'TURN_IN', 'LOAD_CELL', 'STEERING_SCRUB')
                            or (stage_u == 'APPROACH' and 'coming in fast' in m_low)
                            or lvl >= 2
                        )
                        if not is_urgent_reflex:
                            self.coach.last_message = m
                            continue

                    default_ttl = 1200.0 if 'turn in' in m_low else (1600.0 if 'brake' in m_low else 2500.0)
                    ttl = float(meta.get('ttl_ms', default_ttl))
                    action_p = meta.get('action_progress')
                    self._last_cue_anchor_progress = action_p if action_p is not None else t.progress
                    cue_prio = 3 if is_critical_safety else lvl
                    cue = StructuredCue(
                        text=m,
                        priority=cue_prio,
                        ttl_ms=ttl,
                        created_at=now,
                        trigger_progress=t.progress,
                        action_progress=action_p,
                        track_length_m=track_len,
                        is_closed=is_closed,
                    )
                    if is_critical_safety or (lvl >= 1 and not getattr(getattr(self, 'live_ai', None), 'is_conversing', False)):
                        if getattr(self, 'live_ai', None) is not None:
                            self.live_ai.interrupt_for_urgent_cue()
                    self.voice.say(cue, priority=(lvl > 0 or is_critical_safety), level=max(lvl, 2 if is_critical_safety else 0))
                except Exception as e:
                    self.log('VOICE_DISPATCH_ERR', repr(e))

        if state in ('FLYING', 'OUT_LAP') and self.model.ready:
            if getattr(self, 'brake_tones_enabled', True) and hasattr(self, 'brake_tone_player') and hasattr(self.coach, 'get_brake_tone_tte'):
                try:
                    bt_c, bt_tte = self.coach.get_brake_tone_tte(t, self.model, self.reference if self.reference else None)
                    voice_busy = bool(getattr(getattr(self, 'voice', None), 'is_playing', False))
                    self.brake_tone_player.update(t.lap, bt_c, bt_tte, getattr(t, 'brake', 0.0), voice_busy=voice_busy)
                except Exception:
                    pass

        # 6. Periodically push state snapshot to StateWriterWorker (~20 Hz)
        if now - getattr(self, '_last_state_write', 0.0) >= 0.05:
            self._last_state_write = now
            self._dispatch_state_write(t)

    def _handle_completed_lap_async(self, completed_lap):
        def _process():
            try:
                new_rows = load_csv(completed_lap)
                meta = generate_lap_metadata(new_rows, completed_lap, layout=getattr(self, 'active_layout', ''))
                self._on_lap_saved_callback(completed_lap, new_rows, meta)
            except Exception as e:
                self.log('LAP_ERROR', repr(e))
        threading.Thread(target=_process, daemon=True, name='LapProcessor').start()

    def _sync_session_buttons_ui(self):
        active = bool(getattr(self, 'session_active', False))
        canceled = bool(getattr(self, '_race_canceled', False))
        desired = 'ACTIVE' if active else ('CANCELED' if canceled else 'STANDBY')
        if desired == getattr(self, '_last_session_ui_state', None):
            return
        self._last_session_ui_state = desired
        if desired == 'ACTIVE':
            if hasattr(self, 'session_btn'):
                self.session_btn.config(text='⏹ STOP SESSION', bg='#da3633')
            if hasattr(self, 'session_status_lbl'):
                self.session_status_lbl.config(text='● RECORDING ACTIVE', fg='#3fb950')
        elif desired == 'CANCELED':
            if hasattr(self, 'session_btn'):
                self.session_btn.config(text='▶ START SESSION', bg='#238636')
            if hasattr(self, 'session_status_lbl'):
                self.session_status_lbl.config(text='○ RACE CANCELED', fg='#d29922')
        else:
            if hasattr(self, 'session_btn'):
                self.session_btn.config(text='▶ START SESSION', bg='#238636')
            if hasattr(self, 'session_status_lbl'):
                self.session_status_lbl.config(text='○ STANDBY', fg='#d29922')

    def _voice_badge_label(self):
        if not self.voice.edge_available() or not self.voice.mode.startswith('Natural'):
            return 'WINDOWS SAPI', '#d29922'
        ev = str(self.voice.edge_voice or 'en-US-AvaNeural')
        short = ev.split('-')[-1].replace('Multilingual', '').replace('Neural', '').upper() or 'EDGE'
        is_hd = short in ('AVA', 'ANDREW', 'BRIAN', 'EMMA')
        return (f'{short} HD' if is_hd else f'{short} NEURAL'), '#3fb950'

    def _current_voice_label(self):
        if not self.voice.mode.startswith('Natural'):
            return 'Windows default voice'
        for lbl, vid in Voice.VOICE_LABELS.items():
            if vid == self.voice.edge_voice:
                return lbl
        return list(Voice.VOICE_LABELS.keys())[0]

    def tick(self):
        if not self.running:
            return
        self.drain_diag_queue()
        self.check_inputs()
        self.drain_voice_events()
        self._poll_csp_bridge()
        self.log_coach_events()
        self._sync_session_buttons_ui()

        t = self.telemetry_worker.get_latest(max_age_s=1.2) if hasattr(self, 'telemetry_worker') else self.ac.sample()
        now = time.time()
        csp_live = (now - getattr(self, '_csp_last_seen_ts', 0.0)) < 5.0
        csp = getattr(self, '_csp_status', {}) if isinstance(getattr(self, '_csp_status', None), dict) else {}
        if csp_live:
            draw_ok = csp.get('draw3d_ok', True)
            ov_text = '● CSP SYNCED' if draw_ok else '! CSP DRAW ERR'
            ov_fg = '#3fb950' if draw_ok else '#d29922'
        else:
            ov_text = '○ LUA WAITING' if t else '○ WAITING AC'
            ov_fg = '#8b949e'
        v_name, v_fg = self._voice_badge_label()

        if not t:
            if getattr(self, 'connected', False):
                self.connected = False
                self.latest_telemetry = None
                self._cached_max_rpm = 0
            self.status.config(text='WAITING FOR ASSETTO CORSA', fg='#d29922')
            self.dstatus.config(text='AC: DISCONNECTED')
            if hasattr(self, 'chk_labels'):
                self.chk_labels['ac'].config(text='○ STANDBY', fg='#8b949e')
                self.chk_labels['hardware'].config(text='○ READY', fg='#8b949e')
                self.chk_labels['overlay'].config(text=ov_text, fg=ov_fg)
                if getattr(self, 'model', None) and self.model.ready:
                    self.chk_labels['track'].config(text=f'● READY ({len(self.model.corners)} Turns)', fg='#3fb950')
                else:
                    self.chk_labels['track'].config(text='○ STANDBY', fg='#8b949e')
                self.chk_labels['voice'].config(text=f'● {v_name}', fg=v_fg)
            if getattr(self, 'cockpit_web', None):
                self.cockpit_web.push_state({
                    'connected': False,
                    'status_text': 'WAITING FOR ASSETTO CORSA',
                    'status_color': 'yellow',
                    'speed_unit': self._speed_unit(),
                    'unit_label': self._speed_label(),
                    'session_active': bool(getattr(self, 'session_active', False)),
                    'voice_enabled': bool(getattr(self.coach, 'enabled', True)),
                    'voice_speaking': bool(getattr(getattr(self, 'voice', None), 'is_playing', False)),
                    'voice_volume_pct': int(getattr(self, 'voice_volume_pct', 140)),
                    'adaptive_volume_mode': str(getattr(self, 'adaptive_volume_mode', 'strong')),
                    'voice_effective_pct': int(round(self.compute_live_voice_gain() * 100.0)),
                    'racing_line_on': bool(getattr(self, 'show_racing_line', True)),
                    'call_corner_speed': bool(getattr(self, 'announce_corner_speed', True)),
                    'verbosity': str(getattr(self.coach, 'verbosity', 'adaptive')),
                    'voice_label': self._current_voice_label() if hasattr(self, 'voice') else 'Natural HD - Ava (Lifelike)',
                    'brake_tones_enabled': bool(getattr(self, 'brake_tones_enabled', True)),
                    'ffb_pct': 0.0,
                    'ffb_nm': 0.0,
                    'ffb_clipping': False,
                    'ffb_clip_pct': self._hw_stats_snapshot().get('ffb_clip_pct', 0.0) if hasattr(self, '_hw_stats_snapshot') else 0.0,
                    'brake_gamma_warning': bool(getattr(self, '_brake_gamma_warning', False)),
                    'instructor_msg': str(getattr(self.coach, 'last_message', '') or 'Waiting for Assetto Corsa session...'),
                    'review_version': int(getattr(self, '_review_version', 0) or 0),
                    'focus_profile': self.interactive_coach.profile.to_dict() if getattr(self, 'interactive_coach', None) else {},
                    'focus_badges': self._combined_focus_badges(),
                    'coach_prompt': getattr(self, '_coach_prompt_cache', {}),
                    'coach_chat_history': list(self.interactive_coach.history[-10:]) if getattr(self, 'interactive_coach', None) else [],
                    'live_ai': self.live_ai.get_status() if getattr(self, 'live_ai', None) else {'connected': False, 'has_key': False, 'mic_enabled': False, 'mic_level': 0.0, 'state': 'STANDBY', 'current_drill': '', 'last_error': '', 'model': 'gemini-3.8-live'},
                    'checks': {
                        'ac': {'text': 'STANDBY', 'state': 'muted'},
                        'overlay': {'text': ov_text, 'state': 'ok' if csp_live else 'muted'},
                        'track': {'text': f'READY ({len(self.model.corners)}T)' if (getattr(self, 'model', None) and self.model.ready) else 'STANDBY', 'state': 'ok' if (getattr(self, 'model', None) and self.model.ready) else 'muted'},
                        'voice': {'text': v_name, 'state': 'ok' if v_fg == '#3fb950' else 'warn'},
                        'hardware': {'text': 'READY', 'state': 'muted'},
                    },
                })
            self.root.after(100, self.tick)
            return

        if not self.connected:
            self.connected = True
            self.status.config(text='CONNECTED — INSTRUCTOR INITIALIZING', fg='#3fb950')
            self.log('AC', 'shared memory connected')

        if hasattr(self, 'chk_labels'):
            health = self.telemetry_worker.get_health() if hasattr(self, 'telemetry_worker') else {'sample_rate_hz': 60.0}
            hz = health.get('sample_rate_hz', 60.0)
            self.chk_labels['ac'].config(text=f'● {hz:.0f} Hz READY', fg='#3fb950')
            self.chk_labels['overlay'].config(text=ov_text, fg=ov_fg)
            if getattr(self, 'model', None) and self.model.ready:
                t_name = 'AMP' if _is_amp_track(t.track or '') else (self.active_track_key or t.track or 'TRACK')[:14]
                self.chk_labels['track'].config(text=f'● {len(self.model.corners)}T ({t_name})', fg='#3fb950')
            else:
                self.chk_labels['track'].config(text='○ LEARNING...', fg='#d29922')
            self.chk_labels['voice'].config(text=f'● {v_name}', fg=v_fg)
            pedal_status = 'LOAD CELL' if getattr(t, 'brake', 0.0) > 0.02 or getattr(t, 'throttle', 0.0) > 0.02 else 'CALIBRATED'
            self.chk_labels['hardware'].config(text=f'● {pedal_status}', fg='#3fb950')

        # Trigger queued Gemini 3.8 Live proactive teacher check-in only when safe (straight or pits)
        ai = getattr(self, 'live_ai', None)
        pending_prompt = getattr(self, '_pending_ai_checkin', None)
        if ai is not None and pending_prompt:
            st_ai = ai.get_status()
            voice_busy = bool(getattr(getattr(self, 'voice', None), 'is_playing', False))
            if st_ai.get('connected') and st_ai.get('mic_enabled') and not voice_busy and (now - float(getattr(self, '_last_ai_checkin_ts', 0.0) or 0.0)) >= 20.0:
                c_next, c_dist = self.model.next_corner(t.progress) if (getattr(self, 'model', None) and self.model.ready) else (None, 0.0)
                st_deg = float(self.coach._steer_deg(t)) if hasattr(self.coach, '_steer_deg') else float(getattr(t, 'steer', 0.0) or 0.0)
                s_state = self.session.fsm.state if hasattr(self.session, 'fsm') else 'LIVE'
                if is_safe_for_proactive_checkin(t.speed, c_dist if c_next else 400.0, st_deg, getattr(t, 'brake', 0.0), s_state):
                    self._pending_ai_checkin = None
                    self._last_ai_checkin_ts = now
                    ai.trigger_proactive_checkin(pending_prompt)

        self.check_sector_splits(t)
        self.update_ui(t)
        self.root.after(66, self.tick)

    def update_ui(self, t):
        sc = self._speed_scale()
        ulbl = self._speed_label()
        steer_deg = float(self.coach._steer_deg(t)) if hasattr(self.coach, '_steer_deg') else float(t.steer)
        tr_disp = f'{t.track} ({self.active_layout})' if (t.track and getattr(self, 'active_layout', '')) else (t.track or '—')
        for k, v in [
            ('Speed', f'{t.speed * sc:.0f} {ulbl}'),
            ('Brake', f'{t.brake * 100:.0f}%'),
            ('Throttle', f'{t.throttle * 100:.0f}%'),
            ('Steering', f'{steer_deg:+.1f}°'),
            ('Lap', str(t.lap + 1)),
            ('Progress', f'{t.progress * 100:.1f}%'),
            ('Track', tr_disp),
        ]:
            self.vars[k].config(text=v)
        c, dist = self.model.next_corner(t.progress) if self.model.ready else (None, 0)
        label, target, _, color = self.speed_status(t)
        _, target_gear, _ = self._effective_corner_target(c)
        if c:
            corner_lbl = f'T{c.number} {c.direction} • {dist:.0f} m'
        elif self.model.ready and not getattr(self.model, 'is_closed', True):
            corner_lbl = 'Finish stretch'
        else:
            corner_lbl = 'Learning track…'
        self.vars['Next Corner'].config(text=corner_lbl)
        tgt_disp = (target * sc) if target else 0.0
        app_fg = {'green': '#3fb950', 'yellow': '#e5b94c', 'red': '#ff6b6b'}.get(color, 'white')
        if 'Target Speed' in self.vars:
            self.vars['Target Speed'].config(
                text=f'{tgt_disp:.0f} {ulbl}' if tgt_disp > 0.5 else '—',
                fg=app_fg if tgt_disp > 0.5 else '#8b949e',
            )
        self.vars['Target Gear'].config(
            text=f'GEAR {target_gear}' if target_gear > 0 else '—',
            fg='#58a6ff' if target_gear > 0 else '#8b949e',
        )
        self.vars['Track Model'].config(text=f'READY ({len(self.model.corners)} corners)' if self.model.ready else 'LEARNING')
        self.vars['Approach Speed'].config(text=f'{label} • target {tgt_disp:.0f} {ulbl}' if target else label)
        self.vars['Approach Speed'].config(fg=app_fg)
        self.vars['Line Error'].config(text=f'{getattr(self.coach, "last_line_error", 0.0):.1f} m from target')
        self.vars['Fastest Lap'].config(text=self.fastest_lap_time_str, fg='#f1e05a' if self.fastest_lap_ms else 'white')
        ghost = self.get_ghost_state(t)
        if ghost['active']:
            d = ghost['delta_s']
            self.vars['Lap Delta'].config(text=f'{d:+.2f} s', fg='#3fb950' if d <= 0 else '#ff7b72')
        else:
            self.vars['Lap Delta'].config(text='—', fg='#8b949e')

        health = self.telemetry_worker.get_health() if hasattr(self, 'telemetry_worker') else {'sample_rate_hz': 60.0, 'p50_gap_ms': 16.6, 'p99_gap_ms': 16.6}
        state = self.session.fsm.state if hasattr(self.session, 'fsm') else 'LIVE'
        is_staged = (not getattr(self, 'session_active', False)) or (state in ('STAGING', 'GARAGE')) or (t.speed < 5.0 and getattr(t, 'lap', 0) == 0)

        if is_staged:
            self.vars['Next Corner'].config(text='GRID / STAGING')
            self.vars['Approach Speed'].config(text='READY', fg='#3fb950')
            self.vars['Line Error'].config(text='—')
            self.vars['Lap Delta'].config(text='—', fg='#8b949e')
            if self.coach.last_message in ('', 'Instructor ready.', 'Start Assetto Corsa and enter a track session.'):
                self.msg.config(text='Staged on grid. Click START SESSION or launch car to begin.')
            sess_state = 'STAGING (STANDBY)' if not getattr(self, 'session_active', False) else state
        else:
            self.msg.config(text=self.coach.last_message)
            sess_state = state

        if hasattr(self, 'cockpit_gauges') and self.cockpit_gauges is not None:
            self.cockpit_gauges.update_values(
                speed=t.speed * sc,
                target_speed=tgt_disp,
                brake=t.brake,
                throttle=t.throttle,
                steer=steer_deg,
                target_gear=target_gear,
                approach_label='READY' if is_staged else label,
                approach_color='green' if is_staged else color,
                corner_label='GRID / STAGING' if is_staged else corner_lbl,
                is_staged=is_staged,
            )

        sess_name = os.path.basename(self.session.path) if self.session.path else '—'
        coach_state = 'ON' if self.coach.enabled else 'OFF'
        self.session_lbl.config(
            text=(
                f'Session: {sess_name}   State: {sess_state}   Rate: {health["sample_rate_hz"]} Hz\n'
                f'Samples: {len(self.session.rows)}  Completed laps: {len(self.session.completed)}  '
                f'Current lap samples: {len(self.session.current)}\n'
                f'Coaching: {coach_state}   Fastest Lap: {self.fastest_lap_time_str}'
            )
        )
        car_disp = t.car or getattr(self, 'active_car', '') or '—'
        self.dstatus.config(
            text=(
                f'AC: CONNECTED | State: {sess_state} | Rate: {health["sample_rate_hz"]} Hz '
                f'(p50: {health["p50_gap_ms"]}ms, p99: {health["p99_gap_ms"]}ms) | '
                f'Track: {tr_disp} | Car: {car_disp} | Model: {"READY" if self.model.ready else "NOT READY"}'
            )
        )
        if getattr(self, 'cockpit_web', None):
            v_name, v_fg = self._voice_badge_label() if hasattr(self, '_voice_badge_label') else ('READY', '#3fb950')
            csp_live = (time.time() - getattr(self, '_csp_last_seen_ts', 0.0)) < 5.0
            t_short = 'AMP' if _is_amp_track(t.track or '') else (getattr(self, 'active_track_key', '') or t.track or 'TRACK')[:14]
            pedal_st = 'LOAD CELL' if getattr(t, 'brake', 0.0) > 0.02 or getattr(t, 'throttle', 0.0) > 0.02 else 'CALIBRATED'
            msg_txt = (
                'Staged on grid. Click START SESSION or launch car to begin.'
                if (is_staged and self.coach.last_message in ('', 'Instructor ready.', 'Start Assetto Corsa and enter a track session.'))
                else (self.coach.last_message or 'Instructor ready.')
            )
            delta_str = f'{ghost["delta_s"]:+.2f} s' if (ghost['active'] and not is_staged) else '—'
            delta_col = ('green' if ghost['delta_s'] <= 0 else 'red') if (ghost['active'] and not is_staged) else 'muted'
            static_max_rpm = int(getattr(getattr(getattr(self, 'ac', None), 's', None), 'maxRpm', 0) or 0)
            if static_max_rpm >= 3000:
                self._cached_max_rpm = static_max_rpm
            max_rpm_val = int(self._cached_max_rpm or max(6500, ((int(getattr(t, 'rpm', 0.0) or 0) + 1499) // 1000) * 1000))
            self.cockpit_web.push_state({
                'connected': True,
                'status_text': f'CONNECTED — {sess_state}',
                'status_color': 'green',
                'speed': round(t.speed * sc, 1),
                'target_speed': round(tgt_disp, 1),
                'rpm': int(round(float(getattr(t, 'rpm', 0.0) or 0.0))),
                'max_rpm': max_rpm_val,
                'gear': int(getattr(t, 'gear', 0) or 0),
                'speed_unit': self._speed_unit(),
                'unit_label': ulbl,
                'brake': round(float(t.brake), 3),
                'throttle': round(float(t.throttle), 3),
                'steer': round(steer_deg, 1),
                'target_gear': int(target_gear or 0),
                'lap': int(t.lap + 1),
                'progress': round(float(t.progress) * 100.0, 1),
                'track': tr_disp,
                'car': car_disp,
                'next_corner': 'GRID / STAGING' if is_staged else corner_lbl,
                'approach_label': 'READY' if is_staged else (f'{label} • {tgt_disp:.0f} {ulbl}' if target else label),
                'approach_color': 'green' if is_staged else color,
                'line_error': '—' if is_staged else f'{getattr(self.coach, "last_line_error", 0.0):.1f} m from target',
                'track_model': f'READY ({len(self.model.corners)} corners)' if self.model.ready else 'LEARNING',
                'fastest_lap': self.fastest_lap_time_str,
                'lap_delta': delta_str,
                'lap_delta_color': delta_col,
                'instructor_msg': msg_txt,
                'is_staged': bool(is_staged),
                'session_active': bool(getattr(self, 'session_active', False)),
                'voice_enabled': bool(getattr(self.coach, 'enabled', True)),
                'voice_speaking': bool(getattr(getattr(self, 'voice', None), 'is_playing', False)),
                'voice_volume_pct': int(getattr(self, 'voice_volume_pct', 140)),
                'adaptive_volume_mode': str(getattr(self, 'adaptive_volume_mode', 'strong')),
                'voice_effective_pct': int(round(self.compute_live_voice_gain() * 100.0)),
                'racing_line_on': bool(getattr(self, 'show_racing_line', True)),
                'call_corner_speed': bool(getattr(self, 'announce_corner_speed', True)),
                'verbosity': str(getattr(self.coach, 'verbosity', 'adaptive')),
                'voice_label': self._current_voice_label() if hasattr(self, 'voice') else 'Natural HD - Ava (Lifelike)',
                'brake_tones_enabled': bool(getattr(self, 'brake_tones_enabled', True)),
                'ffb_pct': round(min(1.5, abs(float(getattr(t, 'final_ff', 0.0) or 0.0))), 3),
                'ffb_nm': round(min(1.0, abs(float(getattr(t, 'final_ff', 0.0) or 0.0))) * 8.0, 2),
                'ffb_clipping': abs(float(getattr(t, 'final_ff', 0.0) or 0.0)) >= 0.96,
                'ffb_clip_pct': self._hw_stats_snapshot().get('ffb_clip_pct', 0.0) if hasattr(self, '_hw_stats_snapshot') else 0.0,
                'brake_gamma_warning': bool(getattr(self, '_brake_gamma_warning', False)),
                'review_version': int(getattr(self, '_review_version', 0) or 0),
                'focus_profile': self.interactive_coach.profile.to_dict() if getattr(self, 'interactive_coach', None) else {},
                'focus_badges': self._combined_focus_badges(),
                'coach_prompt': getattr(self, '_coach_prompt_cache', {}),
                'coach_chat_history': list(self.interactive_coach.history[-10:]) if getattr(self, 'interactive_coach', None) else [],
                'live_ai': self.live_ai.get_status() if getattr(self, 'live_ai', None) else {'connected': False, 'has_key': False, 'mic_enabled': False, 'mic_level': 0.0, 'state': 'STANDBY', 'current_drill': '', 'last_error': '', 'model': 'gemini-3.8-live'},
                'checks': {
                    'ac': {'text': f'{health["sample_rate_hz"]:.0f} Hz READY', 'state': 'ok'},
                    'overlay': {'text': 'CSP SYNCED' if csp_live else 'LUA WAITING', 'state': 'ok' if csp_live else 'muted'},
                    'track': {'text': f'{len(self.model.corners)}T ({t_short})' if self.model.ready else 'LEARNING...', 'state': 'ok' if self.model.ready else 'warn'},
                    'voice': {'text': v_name, 'state': 'ok' if v_fg == '#3fb950' else 'warn'},
                    'hardware': {'text': pedal_st, 'state': 'ok'},
                },
            })

    def close(self):
        self.running = False
        if getattr(self, 'live_ai', None):
            self.live_ai.stop()
        if getattr(self, 'cockpit_web', None):
            self.cockpit_web.stop()
        if hasattr(self, 'telemetry_worker'):
            self.telemetry_worker.stop()
        if hasattr(self, 'state_writer'):
            self.state_writer.stop()
        if hasattr(self, 'disk_writer'):
            self.disk_writer.stop()
        try:
            cp = getattr(self.coach, 'car_profile', None)
            if cp is not None and getattr(cp, '_dirty_updates', 0) > 0:
                cp.save()
        except Exception:
            pass
        self.session.flush()
        self.voice.stop()
        self.ac.close()
        self.root.destroy()

if __name__=='__main__':
    root=tk.Tk();App(root);root.mainloop()
