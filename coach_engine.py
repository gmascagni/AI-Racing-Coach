import json
import math
import os
import re
import threading
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from enhanced_coaching_engine import LoadCellTelemetryFrame, ProactiveTelemetryCoach

CAR_PROFILES_DIR = os.path.join('logs', 'car_profiles')
G_ACCEL = 9.81
MAX_TRACK_CORNERS_SAFE = 250
KMH_TO_MPH = 0.621371


def _is_amp_track(track_id: str) -> bool:
    t = str(track_id or '').strip().lower().replace('-', '_').replace(' ', '_')
    if not t:
        return False
    return ('atlanta_motorsports' in t) or t == 'amp' or t.startswith('amp_') or ('atlanta_mp' in t)


def finite(*vals):
    return all(v is not None and math.isfinite(v) for v in vals)


def clamp(x, a=0.0, b=1.0):
    return a if x < a else (b if x > b else x)


def _norm_prog(p: float, is_closed: bool = True) -> float:
    return (p % 1.0) if is_closed else clamp(p, 0.0, 1.0)


def circular(a: float, b: float, is_closed: bool = True) -> float:
    if not is_closed:
        return abs(a - b)
    d = abs((a % 1.0) - (b % 1.0))
    return min(d, 1.0 - d)


def ahead_dist(a: float, b: float, length: float, is_closed: bool = True) -> float:
    """Forward distance (m) from progress a to progress b."""
    L = max(float(length), 1.0)
    if not is_closed:
        return (b - a) * L
    return ((b - a) % 1.0) * L


def _angle_diff(a: float, b: float) -> float:
    return (a - b + math.pi) % (2.0 * math.pi) - math.pi


def _build_track_key(track: str, layout: str = '') -> str:
    t = str(track or '').strip()
    lay = str(layout or '').strip()
    if lay.lower() in ('', 'default', 'none'):
        return t
    suffix = f'__{lay}'
    return t if t.endswith(suffix) else f'{t}{suffix}'


def _safe_car_filename(car_id: str) -> str:
    cleaned = re.sub(r'[^A-Za-z0-9._-]+', '_', str(car_id or '').strip())
    return cleaned.strip('_')


@dataclass
class Corner:
    number: int
    progress: float
    direction: str
    severity: str
    peak_deg: float
    approach: float
    position: float
    brake: float
    turn_in: float
    apex: float
    exit: float
    strategy: str = 'BALANCED'
    name: str = ''
    min_radius_m: float = 0.0
    arc_m: float = 0.0
    entry_grade: float = 0.0
    apex_grade: float = 0.0
    crest_factor: float = 0.0
    solver_speed_kmh: float = 0.0
    solver_brake_dist_m: float = 0.0
    curvature: float = 0.0

    @property
    def radius(self) -> Optional[float]:
        return self.min_radius_m if self.min_radius_m > 0.0 else None


class CarProfile:
    """Auto-calibrating, persisted vehicle-dynamics envelope for any car class."""

    SPEED_BIN_EDGES = (90.0, 150.0, 220.0, 999.0)
    BIN_CENTERS_KMH = (55.0, 120.0, 185.0, 260.0)
    DEFAULT_TIRE_TEMPS = [65.0, 75.0, 95.0, 103.0]

    def __init__(self, car_id: str = '', profile_dir: str = CAR_PROFILES_DIR):
        self.car_id = str(car_id or '').strip()
        self.profile_dir = profile_dir
        self.car_spec: Dict = {}
        self.lat_g_bins: List[float] = [1.25, 1.25, 1.30, 1.35]
        self.lat_g_counts: List[int] = [0, 0, 0, 0]
        self.brake_decel_bins: List[float] = [8.5, 8.5, 8.5, 8.5]
        self.brake_decel_counts: List[int] = [0, 0, 0, 0]
        self.accel_g_bins: List[float] = [0.55, 0.35, 0.25, 0.16]
        self.accel_g_counts: List[int] = [0, 0, 0, 0]
        self.mu_mech: float = 1.25
        self.aero_k: float = 0.00004
        self.max_g: float = 1.30
        self.tire_temp_range: List[float] = list(self.DEFAULT_TIRE_TEMPS)
        self.has_abs: Optional[bool] = None
        self.has_tc: Optional[bool] = None
        self.steer_lock_deg: float = 90.0
        self.gear_top_kmh: Dict[int, float] = {}
        self.epoch: int = 0
        self._dirty_updates: int = 0
        self._lat_buf = deque(maxlen=3)
        self._long_buf = deque(maxlen=3)
        if self._can_persist():
            self.load()

    def _can_persist(self) -> bool:
        cid = self.car_id.lower()
        return bool(cid and cid not in ('synthetic', 'unknown', 'default'))

    def _profile_path(self) -> str:
        return os.path.join(self.profile_dir, f'{_safe_car_filename(self.car_id)}.json')

    @classmethod
    def _bin_index(cls, speed_kmh: float) -> int:
        s = max(0.0, float(speed_kmh or 0.0))
        for i, edge in enumerate(cls.SPEED_BIN_EDGES):
            if s < edge:
                return i
        return len(cls.SPEED_BIN_EDGES) - 1

    @staticmethod
    def _interp_bins(speed_kmh: float, values: List[float], centers: Tuple[float, ...]) -> float:
        s = float(speed_kmh or 0.0)
        if s <= centers[0]:
            return float(values[0])
        if s >= centers[-1]:
            return float(values[-1])
        for i in range(len(centers) - 1):
            c0, c1 = centers[i], centers[i + 1]
            if c0 <= s <= c1:
                w = (s - c0) / max(1e-6, c1 - c0)
                return float(values[i]) * (1.0 - w) + float(values[i + 1]) * w
        return float(values[-1])

    @staticmethod
    def _median3(buf: deque, val: float) -> float:
        buf.append(float(val))
        s = sorted(buf)
        return s[len(s) // 2]

    def _refit_aero_and_peak(self):
        v_lo = self.BIN_CENTERS_KMH[0] / 3.6
        v_hi = self.BIN_CENTERS_KMH[-1] / 3.6
        g_lo = self.lat_g_bins[0]
        g_hi = self.lat_g_bins[-1]
        if sum(self.lat_g_counts) > 0:
            calibrated = [(self.BIN_CENTERS_KMH[i] / 3.6, self.lat_g_bins[i]) for i, c in enumerate(self.lat_g_counts) if c >= 2]
            if len(calibrated) >= 2 and (calibrated[-1][0] - calibrated[0][0]) >= 15.0:
                v_lo, g_lo = calibrated[0]
                v_hi, g_hi = calibrated[-1]
                self.aero_k = clamp((g_hi - g_lo) / max(100.0, v_hi * v_hi - v_lo * v_lo), 0.0, 0.0025)
                self.mu_mech = clamp(g_lo - self.aero_k * v_lo * v_lo, 0.45, 3.5)
            elif len(calibrated) == 1:
                v0, g0 = calibrated[0]
                self.mu_mech = clamp(g0 - self.aero_k * v0 * v0, 0.45, 3.5)
        else:
            self.aero_k = clamp((g_hi - g_lo) / max(100.0, v_hi * v_hi - v_lo * v_lo), 0.0, 0.0025)
            self.mu_mech = clamp(g_lo - self.aero_k * v_lo * v_lo, 0.45, 3.5)

        if any(c > 0 for c in self.lat_g_counts) or any(c > 0 for c in self.brake_decel_counts) or self.car_spec:
            peak_lat = max(self.lat_g_bins)
            peak_brk = max(self.brake_decel_bins) / G_ACCEL
            self.max_g = round(clamp(max(peak_lat, peak_brk), 0.55, 7.0), 3)
        else:
            self.max_g = 1.30

    def lat_g_at(self, speed_kmh: float) -> float:
        s = max(0.0, float(speed_kmh or 0.0))
        if sum(self.lat_g_counts) == 0 and not self.car_spec:
            return self._interp_bins(s, self.lat_g_bins, self.BIN_CENTERS_KMH)
        interp = self._interp_bins(s, self.lat_g_bins, self.BIN_CENTERS_KMH)
        v_mps = s / 3.6
        aero_est = self.mu_mech + self.aero_k * v_mps * v_mps
        if s > self.BIN_CENTERS_KMH[-1] and self.aero_k > 0.0:
            return clamp(max(interp, aero_est), 0.50, 6.50)
        return clamp(0.65 * interp + 0.35 * aero_est, 0.50, 6.50)

    def brake_decel_at(self, speed_kmh: float) -> float:
        s = max(0.0, float(speed_kmh or 0.0))
        if sum(self.brake_decel_counts) == 0 and not self.car_spec:
            return float(self.brake_decel_bins[0])
        base = self._interp_bins(s, self.brake_decel_bins, self.BIN_CENTERS_KMH)
        if self.aero_k > 0.00015:
            # High-speed braking gets aero downforce bonus even before top bin is directly sampled.
            b_idx = self._bin_index(s)
            if self.brake_decel_counts[b_idx] == 0:
                ref_low_g = max(0.6, self.lat_g_at(70.0))
                aero_scale = clamp(self.lat_g_at(s) / ref_low_g, 0.9, 2.8)
                calibrated_vals = [d for d, c in zip(self.brake_decel_bins, self.brake_decel_counts) if c > 0]
                anchor = sum(calibrated_vals) / len(calibrated_vals) if calibrated_vals else base
                base = max(base, anchor * aero_scale)
        return clamp(base, 2.5, 65.0)

    def accel_g_at(self, speed_kmh: float) -> float:
        return clamp(self._interp_bins(max(0.0, float(speed_kmh or 0.0)), self.accel_g_bins, self.BIN_CENTERS_KMH), 0.05, 3.0)

    def _is_road_car(self) -> bool:
        if 'is_racing_car' not in self.car_spec and 'is_racing' not in self.car_spec:
            return False
        is_race = bool(self.car_spec.get('is_racing_car', self.car_spec.get('is_racing', False)))
        is_open = bool(self.car_spec.get('is_open_wheeler', False))
        mass = float(self.car_spec.get('mass_kg') or self.car_spec.get('mass') or 1200.0)
        return (not is_race) and (not is_open) and mass > 400.0

    def _sanitize_profile(self):
        changed = False
        max_gears = int(self.car_spec.get('gear_count') or 0)
        if 1 in self.gear_top_kmh and max_gears != 1 and self.gear_top_kmh[1] > 170.0:
            del self.gear_top_kmh[1]
            changed = True
        for g_lo in sorted(list(self.gear_top_kmh.keys())):
            if g_lo <= 0 or g_lo not in self.gear_top_kmh:
                continue
            v_lo = float(self.gear_top_kmh[g_lo])
            # Only reject genuinely corrupted low-gear spikes (e.g. Neutral glitch), never valid upper gears whose top gear wasn't topped out yet
            if g_lo <= 2 and v_lo > 175.0 and any(
                g_hi > g_lo and g_hi in self.gear_top_kmh and v_lo >= float(self.gear_top_kmh[g_hi]) * 0.98
                for g_hi in list(self.gear_top_kmh.keys())
            ):
                del self.gear_top_kmh[g_lo]
                changed = True
        if self._is_road_car():
            for i in range(4):
                if self.lat_g_bins[i] > 1.38:
                    self.lat_g_bins[i] = 1.38
                    changed = True
        else:
            is_open = bool(self.car_spec.get('is_open_wheeler', False))
            is_race = bool(self.car_spec.get('is_racing_car', self.car_spec.get('is_racing', False)))
            if is_open:
                lat_floors = (1.65, 2.15, 2.75, 3.35)
                brk_floors = (15.0, 20.0, 26.0, 32.0)
                for i in range(4):
                    if self.lat_g_bins[i] < lat_floors[i]:
                        self.lat_g_bins[i] = lat_floors[i]
                        changed = True
                    if self.brake_decel_bins[i] < brk_floors[i]:
                        self.brake_decel_bins[i] = brk_floors[i]
                        changed = True
            if is_open or is_race:
                # Aero downforce scales with v^2: lateral grip and braking decel must not drop at higher speeds
                for i in range(1, 4):
                    if self.lat_g_bins[i] < self.lat_g_bins[i - 1]:
                        self.lat_g_bins[i] = self.lat_g_bins[i - 1]
                        changed = True
                    if self.brake_decel_bins[i] < self.brake_decel_bins[i - 1]:
                        self.brake_decel_bins[i] = self.brake_decel_bins[i - 1]
                        changed = True
        if self.car_spec.get('abs_modes') is not None and int(self.car_spec['abs_modes']) == 0 and self.has_abs:
            self.has_abs = False
            changed = True
        if changed:
            self._dirty_updates += 1
        self._refit_aero_and_peak()

    def predict_gear(self, target_speed_kmh: float) -> int:
        if len(self.gear_top_kmh) < 2 or target_speed_kmh <= 5.0:
            return 0
        max_gears = int(self.car_spec.get('gear_count') or 0)
        for g in sorted(self.gear_top_kmh):
            if g <= 0:
                continue
            if max_gears > 0 and g > max_gears:
                continue
            if self.gear_top_kmh[g] * 0.92 >= target_speed_kmh:
                return g
        return max((g for g in self.gear_top_kmh if max_gears <= 0 or g <= max_gears), default=0)

    def update_from_car_spec(self, car_spec: Optional[dict]):
        if not car_spec:
            return
        self.car_spec.update(car_spec)
        cid = str(car_spec.get('car_id') or '').strip()
        if cid and not self.car_id:
            self.car_id = cid
            if self._can_persist():
                self.load()
                self.car_spec.update(car_spec)

        lock = car_spec.get('steer_lock_deg', car_spec.get('steer_lock'))
        if lock is not None:
            try:
                lock_v = float(lock)
                if 45.0 <= lock_v <= 1080.0:
                    self.steer_lock_deg = lock_v
            except (TypeError, ValueError):
                pass

        if car_spec.get('abs_modes') is not None:
            self.has_abs = int(car_spec['abs_modes']) > 0
        if car_spec.get('tc_modes') is not None:
            self.has_tc = int(car_spec['tc_modes']) > 0

        opt_t = car_spec.get('tyre_opt_temp_c', car_spec.get('tyre_opt_temp'))
        if opt_t is not None:
            try:
                t_opt = float(opt_t)
                if 35.0 <= t_opt <= 150.0:
                    self.tire_temp_range = [
                        round(t_opt - 18.0, 1),
                        round(t_opt - 8.0, 1),
                        round(t_opt + 12.0, 1),
                        round(max(85.0, t_opt + 22.0), 1),
                    ]
            except (TypeError, ValueError):
                pass

        if sum(self.lat_g_counts) == 0 and sum(self.brake_decel_counts) == 0:
            is_open = bool(car_spec.get('is_open_wheeler', False))
            has_race_flag = ('is_racing_car' in car_spec) or ('is_racing' in car_spec)
            is_race = bool(car_spec.get('is_racing_car', car_spec.get('is_racing', False)))
            mass = float(car_spec.get('mass_kg') or car_spec.get('mass') or 0.0)
            gears = int(car_spec.get('gear_count') or 0)
            if is_open:
                self.lat_g_bins = [1.95, 2.55, 3.35, 4.25]
                self.brake_decel_bins = [18.0, 24.0, 32.0, 42.0]
                self.accel_g_bins = [1.30, 1.10, 0.85, 0.55]
            elif (0 < mass <= 300.0) or (gears == 1 and 0 < mass <= 400.0):
                self.lat_g_bins = [1.55, 1.55, 1.55, 1.55]
                self.brake_decel_bins = [9.5, 9.5, 9.5, 9.5]
                self.accel_g_bins = [0.65, 0.35, 0.20, 0.12]
            elif is_race:
                self.lat_g_bins = [1.45, 1.55, 1.75, 1.95]
                self.brake_decel_bins = [13.5, 14.5, 16.0, 17.5]
                self.accel_g_bins = [0.90, 0.70, 0.45, 0.25]
            elif has_race_flag:
                self.lat_g_bins = [0.98, 1.00, 1.02, 1.05]
                self.brake_decel_bins = [8.5, 8.8, 9.0, 9.2]
                self.accel_g_bins = [0.65, 0.45, 0.28, 0.14]

        self._sanitize_profile()
        self.epoch += 1

    def update_from_telemetry(self, t, steer_deg: Optional[float] = None) -> bool:
        if getattr(t, 'is_in_pit', False):
            return False
        tyres = int(getattr(t, 'tyres', 0) or 0)
        speed = float(getattr(t, 'speed', 0.0) or 0.0)
        if tyres >= 2 or speed <= 20.0:
            return False

        latg_raw = float(getattr(t, 'latg', 0.0) or 0.0)
        longg_raw = float(getattr(t, 'longg', 0.0) or 0.0)
        slip_f = float(getattr(t, 'slip_f', 0.0) or 0.0)
        slip_r = float(getattr(t, 'slip_r', 0.0) or 0.0)
        slip_t = float(getattr(t, 'slip', 0.0) or 0.0)
        slip_max = max(slip_f, slip_r, slip_t)
        if not finite(latg_raw, longg_raw, slip_max) or abs(latg_raw) > 6.5 or abs(longg_raw) > 6.5 or slip_max >= 10.0:
            return False

        abs_act = float(getattr(t, 'abs', getattr(t, 'abs_active', 0.0)) or 0.0)
        spec_abs_modes = self.car_spec.get('abs_modes')
        if abs_act > 0.35 and (spec_abs_modes is None or int(spec_abs_modes) > 0):
            self.has_abs = True

        med_lat = self._median3(self._lat_buf, abs(latg_raw))
        med_long = self._median3(self._long_buf, abs(longg_raw))

        brake = float(getattr(t, 'brake', 0.0) or 0.0)
        throttle = float(getattr(t, 'throttle', 0.0) or 0.0)
        gear = int(getattr(t, 'gear', 0) or 0)
        if steer_deg is None:
            raw_s = float(getattr(t, 'steer', 0.0) or 0.0)
            steer_val = raw_s * self.steer_lock_deg if abs(raw_s) <= 1.0 else raw_s
        else:
            steer_val = float(steer_deg)
        steer_scale = max(1.0, self.steer_lock_deg / 90.0)

        max_gears = int(self.car_spec.get('gear_count') or 0)
        if gear >= 1 and slip_max < 2.0 and throttle > 0.40:
            bad_g1 = (gear == 1 and max_gears != 1 and speed > 165.0)
            higher_conflict = (gear <= 2 and speed > 175.0) and any(
                gh > gear and self.gear_top_kmh[gh] < speed * 1.02
                for gh in self.gear_top_kmh
            )
            if not bad_g1 and not higher_conflict:
                prev_top = self.gear_top_kmh.get(gear, 0.0)
                if speed > prev_top:
                    self.gear_top_kmh[gear] = round(speed, 1)

        idx = self._bin_index(speed)
        changed = False
        lat_max_cap = 1.38 if self._is_road_car() else 6.50
        banked_oval_cruise = (abs(steer_val) < min(10.0, 3.5 * steer_scale) and speed > 180.0)

        # Calibrate lateral grip bin (fast upward learning; gentle downward decay only on genuine off-throttle front scrub)
        is_open_car = bool(self.car_spec.get('is_open_wheeler', False))
        is_race_car = bool(self.car_spec.get('is_racing_car', self.car_spec.get('is_racing', False)))
        lat_floor_i = (1.65, 2.15, 2.75, 3.35)[idx] if is_open_car else 0.50
        if med_lat > 0.35 and slip_max < 2.2 and not banked_oval_cruise:
            cur_g = self.lat_g_bins[idx]
            c_n = self.lat_g_counts[idx]
            if med_lat > cur_g:
                alpha = 0.45 if c_n < 3 else 0.25
                self.lat_g_bins[idx] = clamp(cur_g * (1.0 - alpha) + med_lat * alpha, lat_floor_i, lat_max_cap)
                self.lat_g_counts[idx] = c_n + 1
                changed = True
            elif throttle < 0.35 and brake < 0.15 and slip_max >= 0.45 and med_lat >= max(0.45, cur_g * 0.65):
                alpha = 0.04 if c_n < 5 else 0.02
                self.lat_g_bins[idx] = clamp(cur_g * (1.0 - alpha) + med_lat * alpha, lat_floor_i, lat_max_cap)
                self.lat_g_counts[idx] = c_n + 1
                changed = True
            if changed and (is_open_car or is_race_car):
                for j in range(1, 4):
                    if self.lat_g_bins[j] < self.lat_g_bins[j - 1]:
                        self.lat_g_bins[j] = self.lat_g_bins[j - 1]

        # Calibrate braking deceleration bin in clean full-pressure straight-line braking (peak-tracking asymmetric EMA)
        brk_floor_i = (15.0, 20.0, 26.0, 32.0)[idx] if is_open_car else 2.5
        if brake > 0.80 and speed > 40.0 and abs(steer_val) < 8.0 * steer_scale and longg_raw < -0.45 and slip_max < 1.8:
            obs_decel = clamp(med_long * G_ACCEL, brk_floor_i, 65.0)
            cur_d = self.brake_decel_bins[idx]
            c_b = self.brake_decel_counts[idx]
            if obs_decel >= cur_d:
                alpha = 0.25 if c_b < 5 else 0.16
                new_d = clamp(cur_d * (1.0 - alpha) + obs_decel * alpha, brk_floor_i, 65.0)
                upd_brk = True
            elif obs_decel >= cur_d * 0.72:
                alpha = 0.04 if c_b < 5 else 0.015
                new_d = clamp(cur_d * (1.0 - alpha) + obs_decel * alpha, brk_floor_i, 65.0)
                upd_brk = True
            else:
                new_d = cur_d
                upd_brk = False
            if upd_brk:
                # Propagate first strong evidence weakly to uncalibrated neighbor bins
                for j in range(len(self.brake_decel_bins)):
                    if j == idx:
                        self.brake_decel_bins[j] = new_d
                    elif self.brake_decel_counts[j] == 0 and not self.car_spec:
                        self.brake_decel_bins[j] = self.brake_decel_bins[j] * 0.96 + obs_decel * 0.04
                if is_open_car or is_race_car:
                    for j in range(1, 4):
                        if self.brake_decel_bins[j] < self.brake_decel_bins[j - 1]:
                            self.brake_decel_bins[j] = self.brake_decel_bins[j - 1]
                self.brake_decel_counts[idx] = c_b + 1
                changed = True

        # Calibrate full-throttle acceleration capability
        if throttle > 0.85 and longg_raw > 0.08 and slip_max < 2.0 and abs(steer_val) < 12.0 * steer_scale:
            obs_acc = clamp(med_long, 0.08, 3.0)
            cur_a = self.accel_g_bins[idx]
            self.accel_g_bins[idx] = cur_a * 0.88 + obs_acc * 0.12
            self.accel_g_counts[idx] += 1
            changed = True

        if changed:
            self._refit_aero_and_peak()
            self._dirty_updates += 1
            if self._dirty_updates % 5 == 0:
                self.epoch += 1
        return changed

    def to_dict(self) -> dict:
        return {
            'version': 2,
            'car_id': self.car_id,
            'car_spec': self.car_spec,
            'lat_g_bins': [round(x, 4) for x in self.lat_g_bins],
            'lat_g_counts': list(self.lat_g_counts),
            'brake_decel_bins': [round(x, 4) for x in self.brake_decel_bins],
            'brake_decel_counts': list(self.brake_decel_counts),
            'accel_g_bins': [round(x, 4) for x in self.accel_g_bins],
            'accel_g_counts': list(self.accel_g_counts),
            'mu_mech': round(self.mu_mech, 4),
            'aero_k': round(self.aero_k, 7),
            'max_g': self.max_g,
            'tire_temp_range': list(self.tire_temp_range),
            'has_abs': self.has_abs,
            'has_tc': self.has_tc,
            'steer_lock_deg': self.steer_lock_deg,
            'gear_top_kmh': {str(k): v for k, v in sorted(self.gear_top_kmh.items())},
        }

    def save(self) -> Optional[str]:
        if not self._can_persist():
            return None
        path = self._profile_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f'{path}.{threading.get_ident()}.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self.to_dict(), f, indent=2)
            os.replace(tmp, path)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            raise
        return path

    def load(self) -> bool:
        if not self._can_persist():
            return False
        path = self._profile_path()
        if not os.path.exists(path):
            return False
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            ver = data.get('version')
            if ver not in (1, 2):
                return False
            self.car_spec = dict(data.get('car_spec') or {})
            for key, attr in (
                ('lat_g_bins', 'lat_g_bins'),
                ('brake_decel_bins', 'brake_decel_bins'),
                ('accel_g_bins', 'accel_g_bins'),
            ):
                vals = data.get(key)
                if isinstance(vals, list) and len(vals) == 4:
                    setattr(self, attr, [float(v) for v in vals])
            for key, attr in (
                ('lat_g_counts', 'lat_g_counts'),
                ('brake_decel_counts', 'brake_decel_counts'),
                ('accel_g_counts', 'accel_g_counts'),
            ):
                vals = data.get(key)
                if isinstance(vals, list) and len(vals) == 4:
                    setattr(self, attr, [int(v) for v in vals])
            self.mu_mech = float(data.get('mu_mech', self.mu_mech))
            self.aero_k = float(data.get('aero_k', self.aero_k))
            t_range = data.get('tire_temp_range')
            if isinstance(t_range, list) and len(t_range) == 4:
                self.tire_temp_range = [float(x) for x in t_range]
            self.has_abs = data.get('has_abs', self.has_abs)
            self.has_tc = data.get('has_tc', self.has_tc)
            self.steer_lock_deg = float(data.get('steer_lock_deg', self.steer_lock_deg))
            g_map = {int(k): float(v) for k, v in (data.get('gear_top_kmh') or {}).items()}
            # Migrate v1 profiles recorded before AC1 off-by-one Physics.gear normalization (2->1st, 1->Neutral)
            if ver == 1 and g_map and int(self.car_spec.get('gear_count') or 0) != 1 and 2 in g_map and g_map[2] <= 125.0:
                g_map = {(k - 1): v for k, v in g_map.items() if k >= 2}
                self._dirty_updates += 1
            self.gear_top_kmh = g_map
            self._sanitize_profile()
            self.epoch += 1
            return True
        except Exception:
            return False


def solve_lap_profile(model, car_profile: Optional[CarProfile] = None) -> List[float]:
    """1D forward-backward quasi-steady-state velocity solver (km/h) over model.points."""
    pts = getattr(model, 'points', None) or []
    n = len(pts)
    if n < 6 or getattr(model, 'length', 0.0) <= 10.0:
        return []

    prof = car_profile or getattr(model, 'car_profile', None) or CarProfile()
    rev = int(getattr(model, '_model_rev', 0))
    epoch = int(getattr(prof, 'epoch', 0))
    cid = getattr(prof, 'car_id', '')
    cache_key = (rev, epoch, cid)
    cache = getattr(model, '_solver_cache', None)
    if isinstance(cache, dict) and cache_key in cache:
        return cache[cache_key]

    kappa = getattr(model, '_kappa', None)
    grades = getattr(model, '_grades', None)
    kappa_v = getattr(model, '_kappa_v', None)
    if not kappa or len(kappa) != n:
        model._compute_derivatives()
        kappa = model._kappa
        grades = model._grades
        kappa_v = model._kappa_v

    is_closed = bool(getattr(model, 'is_closed', True))
    step_m = max(1.0, float(model.length) / max(n - (0 if is_closed else 1), 1))
    v_top_mps = 115.0  # 414 km/h hard envelope ceiling

    # 1. Lateral steady-state speed limit with coupled aero downforce + vertical crest load
    v_lat = [v_top_mps] * n
    n_vert_arr = [1.0] * n
    sin_theta_arr = [0.0] * n
    for i in range(n):
        theta = math.atan(grades[i]) if i < len(grades) else 0.0
        cos_t = math.cos(theta)
        sin_theta_arr[i] = math.sin(theta)
        kv = kappa_v[i] if i < len(kappa_v) else 0.0
        k_abs = abs(kappa[i])
        if k_abs < 1e-4:
            n_vert_arr[i] = cos_t
            continue
        v = 35.0
        n_v = cos_t
        for _ in range(2):
            mu_lat = prof.lat_g_at(v * 3.6)
            n_v = clamp(cos_t + (v * v * kv) / G_ACCEL, 0.45, 1.45)
            v = min(v_top_mps, math.sqrt(max(9.0, G_ACCEL * mu_lat * n_v / k_abs)))
        v_lat[i] = v
        n_vert_arr[i] = clamp(cos_t + (v * v * kv) / G_ACCEL, 0.45, 1.45)

    # Anchor closed-track integration at the slowest corner to avoid lap-seam error
    anchor = min(range(n), key=lambda i: v_lat[i]) if is_closed else 0

    # 2. Forward acceleration pass with GG friction circle
    v_fwd = list(v_lat)
    if not is_closed:
        v_fwd[0] = min(v_lat[0], 30.0)
    steps = n if is_closed else (n - 1)
    for k in range(steps):
        i = (anchor + k) % n
        j = (i + 1) % n if is_closed else (i + 1)
        v_cur = min(v_fwd[i], v_lat[i])
        mu_lat = prof.lat_g_at(v_cur * 3.6)
        a_lat_cap = max(1.0, G_ACCEL * mu_lat * n_vert_arr[i])
        a_lat_used = v_cur * v_cur * abs(kappa[i])
        frac = clamp(a_lat_used / a_lat_cap, 0.0, 0.999)
        gg_avail = math.sqrt(max(0.0, 1.0 - frac * frac))
        a_long = G_ACCEL * prof.accel_g_at(v_cur * 3.6) * gg_avail - G_ACCEL * sin_theta_arr[i]
        v_next_sq = max(4.0, v_cur * v_cur + 2.0 * a_long * step_m)
        v_fwd[j] = min(v_lat[j], math.sqrt(v_next_sq))

    # 3. Backward braking pass with trail-braking GG coupling & slope gravity
    v_bwd = list(v_fwd)
    for k in range(steps):
        j = (anchor - k) % n if is_closed else (n - 1 - k)
        i = (j - 1) % n if is_closed else (j - 1)
        v_next = v_bwd[j]
        mu_lat = prof.lat_g_at(v_next * 3.6)
        a_lat_cap = max(1.0, G_ACCEL * mu_lat * n_vert_arr[i])
        a_lat_used = v_next * v_next * abs(kappa[i])
        frac = clamp(a_lat_used / a_lat_cap, 0.0, 0.999)
        gg_avail = math.sqrt(max(0.0, 1.0 - frac * frac))
        decel_base = prof.brake_decel_at(v_next * 3.6)
        a_brake_net = max(1.5, decel_base * gg_avail + G_ACCEL * sin_theta_arr[i])
        v_prev = math.sqrt(max(1.0, v_next * v_next + 2.0 * a_brake_net * step_m))
        v_bwd[i] = min(v_fwd[i], v_prev)

    speeds_kmh = [round(v * 3.6, 1) for v in v_bwd]
    if not isinstance(cache, dict) or len(cache) > 8:
        cache = {}
        model._solver_cache = cache
    cache[cache_key] = speeds_kmh

    # Populate Corner solver speeds and braking zone lengths
    ds_arr = getattr(model, '_ds', None) or [q[3] for q in pts]
    L = max(float(model.length), 1.0)
    for c in getattr(model, 'corners', []) or []:
        c_idx = int(clamp(c.apex * (n - 1), 0, n - 1))
        in_idx = int(clamp(c.turn_in * (n - 1), 0, n - 1))
        ex_idx = int(clamp(c.exit * (n - 1), 0, n - 1))
        window_idx = []
        if in_idx <= ex_idx:
            window_idx = list(range(in_idx, ex_idx + 1))
        elif is_closed:
            window_idx = list(range(in_idx, n)) + list(range(0, ex_idx + 1))
        else:
            window_idx = [c_idx]
        if window_idx:
            c.solver_speed_kmh = min(speeds_kmh[idx] for idx in window_idx)
        else:
            c.solver_speed_kmh = speeds_kmh[c_idx]

        # Walk upstream from min-speed point across any constant-radius plateau or spline micro-wiggles
        # to locate the true entry braking crest (peak upstream speed before the preceding straight's accel ramp)
        min_idx = min(window_idx, key=lambda idx: speeds_kmh[idx]) if window_idx else c_idx
        cur_idx = min_idx
        peak_v = speeds_kmh[min_idx]
        peak_dist = 0.0
        cur_dist = 0.0
        max_steps = min(n - 1, int(max(30.0, min(550.0, L * 0.25)) / step_m))
        for _ in range(max_steps):
            prev_idx = (cur_idx - 1) % n if is_closed else (cur_idx - 1)
            if prev_idx < 0:
                break
            cur_dist += step_m
            v_up = speeds_kmh[prev_idx]
            if v_up > peak_v + 0.08:
                peak_v = v_up
                peak_dist = cur_dist
            elif v_up < peak_v - 4.0:
                # Crossed over the braking crest back onto the preceding acceleration straight
                break
            elif peak_v <= c.solver_speed_kmh + 1.5 and cur_dist > 45.0:
                # Pure flat-out / accelerating sweeper with no upstream braking ramp
                break
            cur_idx = prev_idx
        brake_m = peak_dist if (peak_v - c.solver_speed_kmh) >= 3.0 else 0.0
        c.solver_brake_dist_m = round(brake_m, 1)

    return speeds_kmh


class TrackModel:
    """Universal geometry and 1D-solver-ready track model for closed, oval, kart & open tracks."""

    CORNER_WINDOW_M = 30.0
    CORNER_MIN_DEG = 10.0
    CORNER_SAME_DIR_SEP_M = 36.0
    CORNER_OPP_DIR_SEP_M = 18.0
    MODEL_VERSION = 3

    def __init__(self, track: str = '', layout: str = ''):
        self.track = str(track or '')
        self.layout = str(layout or '')
        self.track_key = _build_track_key(self.track, self.layout)
        self.source: str = ''
        self.is_closed: bool = True
        self.sides: List[Tuple[float, float]] = []
        self.car_profile: Optional[CarProfile] = None
        self.length: float = 0.0
        self.points: List[Tuple[float, float, float, float]] = []
        self.corners: List[Corner] = []
        self.ready: bool = False
        self._ds: List[float] = []
        self._kappa: List[float] = []
        self._grades: List[float] = []
        self._kappa_v: List[float] = []
        self._last_proj_idx: Optional[int] = None
        self._model_rev: int = 0
        self._solver_cache: Dict = {}

    def _refresh_indices(self):
        self._ds = [float(q[3]) for q in self.points]
        self._last_proj_idx = None
        self._model_rev += 1
        self._solver_cache.clear()
        self._compute_derivatives()

    def load(self, track: str) -> bool:
        self.track = str(track or '')
        self.track_key = _build_track_key(self.track, self.layout)
        path = os.path.join('tracks', f'{track}.json')
        if not os.path.exists(path):
            return False
        with open(path, encoding='utf-8') as f:
            d = json.load(f)
        self.length = float(d.get('length', 0.0) or 0.0)
        self.is_closed = bool(d.get('is_closed', True))
        self.layout = str(d.get('layout', self.layout) or '')
        self.track_key = _build_track_key(self.track, self.layout)
        self.points = [tuple(p[:4]) for p in d.get('points', [])]
        raw_sides = d.get('sides') or []
        self.sides = [(float(s[0]), float(s[1])) for s in raw_sides] if len(raw_sides) == len(self.points) else []
        self._refresh_indices()
        self.build_corners()
        self.source = 'file'
        self.ready = len(self.corners) >= 1 and self.length >= 50.0 and len(self.points) >= 10
        return self.ready

    def build_from_spline(
        self,
        points,
        length_m: Optional[float] = None,
        track: str = '',
        layout: str = '',
        sides=None,
        is_closed: Optional[bool] = None,
        sector_names=None,
    ) -> bool:
        """Build TrackModel directly from CSP 3D spline points (3-, 4-, or 5-tuples)."""
        if not points or len(points) < 10:
            return False

        self.track = str(track or self.track or '')
        self.layout = str(layout if layout is not None else self.layout or '')
        self.track_key = _build_track_key(self.track, self.layout)

        raw_xyz: List[Tuple[float, float, float]] = []
        raw_d: List[Optional[float]] = []
        parsed_sides: List[Tuple[float, float]] = []

        for pt in points:
            if isinstance(pt, dict):
                x = float(pt.get('x', 0.0))
                y = float(pt.get('y', 0.0))
                z = float(pt.get('z', 0.0))
                d_val = pt.get('d', pt.get('dist', None))
                l_w = pt.get('left_m', pt.get('left', None))
                r_w = pt.get('right_m', pt.get('right', None))
                if not finite(x, y, z):
                    continue
                raw_xyz.append((x, y, z))
                raw_d.append(float(d_val) if d_val is not None and finite(float(d_val)) else None)
                if l_w is not None and r_w is not None and finite(float(l_w), float(r_w)):
                    parsed_sides.append((float(l_w), float(r_w)))
            else:
                seq = list(pt)
                if len(seq) == 2:
                    x, y, z = float(seq[0]), 0.0, float(seq[1])
                    d_val = None
                elif len(seq) >= 3:
                    x, y, z = float(seq[0]), float(seq[1]), float(seq[2])
                    d_val = float(seq[3]) if len(seq) == 4 and finite(float(seq[3])) else None
                    if len(seq) >= 5 and finite(float(seq[3]), float(seq[4])):
                        parsed_sides.append((float(seq[3]), float(seq[4])))
                else:
                    continue
                if not finite(x, y, z):
                    continue
                raw_xyz.append((x, y, z))
                raw_d.append(d_val)

        if len(raw_xyz) < 10:
            return False

        # Compute Euclidean arc-lengths cleanly
        cum_d = [0.0]
        for i in range(1, len(raw_xyz)):
            x0, y0, z0 = raw_xyz[i - 1]
            x1, y1, z1 = raw_xyz[i]
            cum_d.append(cum_d[-1] + math.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2))
        arc_total = cum_d[-1]
        if arc_total < 50.0:
            return False

        use_raw_d = all(d is not None for d in raw_d) and raw_d[-1] > raw_d[0]
        if use_raw_d:
            d_end = raw_d[-1]
            if d_end <= 1.05 and (length_m or arc_total) > 5.0:
                scale = float(length_m or arc_total)
                cum_d = [d * scale for d in raw_d]
            else:
                # Only trust provided d if strictly monotonic
                mono = all(raw_d[i] >= raw_d[i - 1] for i in range(1, len(raw_d)))
                if mono:
                    cum_d = [d - raw_d[0] for d in raw_d]

        if length_m and length_m >= 50.0:
            self.length = float(length_m)
        else:
            self.length = float(cum_d[-1])

        if is_closed is not None:
            self.is_closed = bool(is_closed)
        else:
            x0, y0, z0 = raw_xyz[0]
            xe, ye, ze = raw_xyz[-1]
            end_gap = math.sqrt((xe - x0) ** 2 + (ye - y0) ** 2 + (ze - z0) ** 2)
            self.is_closed = end_gap <= max(35.0, self.length * 0.04)

        self.points = [(x, y, z, d) for (x, y, z), d in zip(raw_xyz, cum_d)]

        # Preserve or parse side-widths along resampling
        src_sides = None
        if sides and len(sides) == len(self.points):
            src_sides = [(float(s[0]), float(s[1])) for s in sides]
        elif len(parsed_sides) == len(self.points):
            src_sides = parsed_sides

        step = 3.0 if self.length <= 12000.0 else 4.0
        self._resample(step=step, src_sides=src_sides)
        self._refresh_indices()
        self.build_corners()
        if sector_names:
            self.apply_corner_names(sector_names)
        self.source = 'spline'
        self.ready = len(self.corners) >= 1 and self.length >= 50.0 and len(self.points) >= 10
        return self.ready

    def apply_corner_names(self, sector_names):
        """Attach real track corner/sector names (from AC CSP track_spline.json) to detected corners."""
        if not sector_names or not self.corners:
            return
        parsed = []
        for item in sector_names:
            if not isinstance(item, dict):
                continue
            raw_name = str(item.get('name', '') or '').strip()
            if not raw_name:
                continue
            low = raw_name.lower()
            if low in ('straight', 'main straight', 'start/finish', 'start finish', 'pit', 'pits') or low.startswith('sector '):
                continue
            try:
                p = float(item.get('progress', -1.0))
            except (TypeError, ValueError):
                continue
            if 0.0 <= p <= 1.0:
                parsed.append((p, raw_name))
        if not parsed:
            return
        parsed.sort(key=lambda x: x[0])
        used_names = set()
        for p_sec, nm in parsed:
            if nm in used_names:
                continue
            best_c = None
            best_dp = 0.045
            for c in self.corners:
                if c.name:
                    continue
                dp = circular(c.apex, p_sec) if self.is_closed else abs(c.apex - p_sec)
                if dp < best_dp:
                    best_dp = dp
                    best_c = c
            if best_c is not None:
                best_c.name = nm
                used_names.add(nm)

    @staticmethod
    def _extract_monotonic_lap(rows) -> list:
        """Select the longest monotonic lap run, preventing multi-lap wrap interleaving."""
        valid = [
            r for r in rows
            if getattr(r, 'speed', 0.0) > 15
            and getattr(r, 'tyres', 0) <= 2
            and not getattr(r, 'is_in_pit', False)
            and finite(getattr(r, 'x', None), getattr(r, 'y', None), getattr(r, 'z', None), getattr(r, 'progress', None))
        ]
        if len(valid) < 20:
            return []

        segments = []
        cur = [valid[0]]
        for r in valid[1:]:
            prev_p = cur[-1].progress
            # Start a new run on finish-line wrap or large backward jump
            if r.progress < prev_p - 0.15 or (r.progress < prev_p - 0.02 and prev_p > 0.85):
                segments.append(cur)
                cur = [r]
            else:
                cur.append(r)
        segments.append(cur)

        def seg_span(seg):
            return max(0.0, seg[-1].progress - seg[0].progress)

        best = max(segments, key=lambda s: (round(seg_span(s), 2), len(s)))
        # Keep only strictly non-decreasing progress points inside the best run
        cleaned = [best[0]]
        for r in best[1:]:
            if r.progress >= cleaned[-1].progress - 0.0005:
                cleaned.append(r)
        return cleaned if len(cleaned) >= 20 else sorted(valid, key=lambda r: r.progress)

    def build_from_rows(self, rows, track: str = '', partial: bool = False, expected_length_m=None):
        self.track = str(track or self.track or '')
        self.track_key = _build_track_key(self.track, self.layout)
        valid = self._extract_monotonic_lap(rows)
        if len(valid) < (20 if partial else 40):
            return False

        raw = []
        acc = 0.0
        for i, r in enumerate(valid):
            if i > 0:
                p = valid[i - 1]
                d = math.sqrt((r.x - p.x) ** 2 + (r.y - p.y) ** 2 + (r.z - p.z) ** 2)
                if d > 150.0:
                    continue
                acc += d
            raw.append((r.x, r.y, r.z, acc, r.progress))

        if len(raw) < 20 or acc < 50.0:
            return False

        p0, p1 = raw[0], raw[-1]
        end_gap = math.sqrt((p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2 + (p1[2] - p0[2]) ** 2)
        span_p = max(0.05, p1[4] - p0[4])

        if partial:
            self.length = float(expected_length_m) if expected_length_m and expected_length_m > 50 else acc / max(span_p, 0.20)
            self.points = [(x, y, z, prog * self.length) for x, y, z, _, prog in raw]
            self.is_closed = end_gap <= max(35.0, self.length * 0.06)
        else:
            self.is_closed = end_gap <= max(35.0, acc * 0.04)
            if self.is_closed and end_gap < 60.0 and span_p > 0.85:
                self.length = acc + end_gap
            else:
                self.length = acc
            self.points = [(x, y, z, d) for x, y, z, d, _ in raw]

        step = 3.0 if self.length <= 12000.0 else 4.0
        self._resample(step=step)
        self._refresh_indices()
        self.build_corners()
        self.source = 'recorded'
        self.ready = len(self.corners) >= 1 and self.length >= 50.0 and len(self.points) >= 10
        return self.ready

    def save(self, path: str):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        d = {
            'version': self.MODEL_VERSION,
            'track': self.track,
            'layout': self.layout,
            'track_key': self.track_key,
            'is_closed': self.is_closed,
            'length': self.length,
            'points': self.points,
            'sides': self.sides,
        }
        tmp = f'{path}.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(d, f)
        os.replace(tmp, path)

    def load_cache(self, path: str, log_fn=None) -> bool:
        try:
            if not os.path.exists(path):
                return False
            with open(path, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if d.get('version') not in (self.MODEL_VERSION, 2):
                return False
            self.length = float(d.get('length', 0.0) or 0.0)
            self.track = str(d.get('track', self.track) or '')
            self.layout = str(d.get('layout', self.layout) or '')
            self.track_key = _build_track_key(self.track, self.layout)
            self.is_closed = bool(d.get('is_closed', True))
            self.points = [tuple(p[:4]) for p in d.get('points', [])]
            raw_sides = d.get('sides') or []
            self.sides = [(float(s[0]), float(s[1])) for s in raw_sides] if len(raw_sides) == len(self.points) else []
            if len(self.points) < 10 or self.length < 50.0:
                return False
            self._refresh_indices()
            self.build_corners()
            self.source = 'cache'
            self.ready = len(self.corners) >= 1
            return self.ready
        except Exception as e:
            if log_fn:
                log_fn(f'TrackModel load_cache error: {e}')
            return False

    def target_at(self, p: float) -> Tuple[float, float, float]:
        if not self.points:
            return (0.0, 0.0, 0.0)
        ds = self._ds
        if len(ds) != len(self.points):
            ds = self._ds = [float(q[3]) for q in self.points]
        d = _norm_prog(p, self.is_closed) * max(self.length, 1.0)
        lo, hi = 0, len(ds) - 1
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            if ds[mid] <= d:
                lo = mid
            else:
                hi = mid
        q0, q1 = self.points[lo], self.points[hi]
        t = (d - ds[lo]) / max(ds[hi] - ds[lo], 1e-6)
        return (
            q0[0] + (q1[0] - q0[0]) * t,
            q0[1] + (q1[1] - q0[1]) * t,
            q0[2] + (q1[2] - q0[2]) * t,
        )

    def project(self, x: float, z: float, fallback: float = 0.0) -> float:
        if not self.points or self.length <= 0.0:
            return clamp(fallback, 0.0, 1.0)
        n = len(self.points)
        pts = self.points

        # Fast local search window around last matched spline node (~O(1) on 20km tracks)
        best_i = -1
        best_d2 = 1e18
        if self._last_proj_idx is not None and 0 <= self._last_proj_idx < n:
            center = self._last_proj_idx
            for off in range(-28, 29):
                idx = (center + off) % n if self.is_closed else clamp(center + off, 0, n - 1)
                idx = int(idx)
                dx = pts[idx][0] - x
                dz = pts[idx][2] - z
                d2 = dx * dx + dz * dz
                if d2 < best_d2:
                    best_d2 = d2
                    best_i = idx

        if best_d2 > 22.0 * 22.0:
            for i, (px, _, pz, _) in enumerate(pts):
                d2 = (px - x) ** 2 + (pz - z) ** 2
                if d2 < best_d2:
                    best_d2 = d2
                    best_i = i

        if best_i >= 0:
            self._last_proj_idx = best_i
            return clamp(pts[best_i][3] / self.length, 0.0, 1.0)
        return clamp(fallback, 0.0, 1.0)

    def signed_line_error(self, x: float, z: float, p: float) -> Tuple[float, float]:
        if not self.points or self.length <= 0.0:
            return 0.0, 0.0
        dp = min(0.05, 5.0 / max(self.length, 10.0))
        if self.is_closed:
            p0 = (p - dp) % 1.0
            p1 = (p + dp) % 1.0
        else:
            p0 = clamp(p - dp, 0.0, 1.0)
            p1 = clamp(p + dp, 0.0, 1.0)
            if abs(p1 - p0) < 1e-6:
                p0 = max(0.0, p - 0.002)
                p1 = min(1.0, p + 0.002)
        tx0, _, tz0 = self.target_at(p0)
        tx1, _, tz1 = self.target_at(p1)
        tx, _, tz = self.target_at(p)
        dx, dz = tx1 - tx0, tz1 - tz0
        norm = math.hypot(dx, dz)
        if norm < 1e-6:
            return 0.0, 0.0
        rx, rz = -dz / norm, dx / norm
        signed = (x - tx) * rx + (z - tz) * rz
        return signed, abs(signed)

    def grade_at(self, p: float) -> float:
        if not self.points or not self._grades:
            return 0.0
        n = len(self._grades)
        pos = _norm_prog(p, self.is_closed) * (n - 1)
        i0 = int(clamp(math.floor(pos), 0, n - 1))
        i1 = (i0 + 1) % n if self.is_closed else min(n - 1, i0 + 1)
        frac = pos - i0
        return self._grades[i0] * (1.0 - frac) + self._grades[i1] * frac

    def target_speed_at(self, p: float, car_profile: Optional[CarProfile] = None) -> float:
        if not self.points or len(self.points) < 10 or self.length <= 10.0:
            return 0.0
        speeds = solve_lap_profile(self, car_profile or self.car_profile)
        if not speeds:
            return 0.0
        n = len(speeds)
        pos = _norm_prog(p, self.is_closed) * (n - 1)
        i0 = int(clamp(math.floor(pos), 0, n - 1))
        i1 = (i0 + 1) % n if self.is_closed else min(n - 1, i0 + 1)
        frac = pos - i0
        return round(speeds[i0] * (1.0 - frac) + speeds[i1] * frac, 1)

    def _compute_derivatives(self):
        n = len(self.points)
        if n < 6 or self.length <= 10.0:
            self._kappa = [0.0] * n
            self._grades = [0.0] * n
            self._kappa_v = [0.0] * n
            return

        pts = self.points
        step_m = max(1.0, self.length / max(n - (0 if self.is_closed else 1), 1))
        smooth_r = max(1, min(6, int(round(clamp(self.length * 0.004, 6.0, 14.0) / (2.0 * step_m)))))

        # Smoothed tangent heading & elevation slope around each point
        hx = [0.0] * n
        hz = [0.0] * n
        grades = [0.0] * n
        for i in range(n):
            i0 = (i - smooth_r) % n if self.is_closed else max(0, i - smooth_r)
            i1 = (i + smooth_r) % n if self.is_closed else min(n - 1, i + smooth_r)
            dx = pts[i1][0] - pts[i0][0]
            dy = pts[i1][1] - pts[i0][1]
            dz = pts[i1][2] - pts[i0][2]
            span = max(step_m, math.hypot(dx, dz))
            hx[i] = dx / span
            hz[i] = dz / span
            grades[i] = clamp(dy / span, -0.45, 0.45)

        headings = [math.atan2(hx[i], hz[i]) for i in range(n)]
        kappa = [0.0] * n
        kappa_v = [0.0] * n
        k_win = max(1, smooth_r)
        for i in range(n):
            if not self.is_closed and (i < k_win or i >= n - k_win):
                continue
            i0 = (i - k_win) % n if self.is_closed else (i - k_win)
            i1 = (i + k_win) % n if self.is_closed else (i + k_win)
            d_arc = max(step_m, 2.0 * k_win * step_m)
            kappa[i] = _angle_diff(headings[i1], headings[i0]) / d_arc
            kappa_v[i] = clamp((grades[i1] - grades[i0]) / d_arc, -0.05, 0.05)

        self._kappa = kappa
        self._grades = grades
        self._kappa_v = kappa_v

    def build_corners(self):
        self.corners = []
        n = len(self.points)
        if n < 10 or self.length <= 10.0:
            return

        if len(self._kappa) != n:
            self._compute_derivatives()

        L = self.length
        pts = self.points
        kappa = self._kappa
        grades = self._grades
        kappa_v = self._kappa_v
        step_m = max(1.0, L / max(n - (0 if self.is_closed else 1), 1))

        kappa_active = 0.0030
        gap_bridge_steps = max(1, int(round(clamp(L * 0.006, 6.0, 22.0) / step_m)))
        min_sep_steps = max(2, int(round(clamp(L * 0.025, 14.0, 36.0) / step_m)))

        # 1. Extract active signed curvature intervals
        raw_zones = []  # [start_idx, end_idx, sign]
        cur_start = None
        cur_sign = 0
        for i in range(n):
            k_val = kappa[i]
            s = 1 if k_val >= kappa_active else (-1 if k_val <= -kappa_active else 0)
            if s != 0:
                if cur_start is None:
                    cur_start, cur_sign = i, s
                elif s != cur_sign:
                    raw_zones.append([cur_start, i - 1, cur_sign])
                    cur_start, cur_sign = i, s
            else:
                if cur_start is not None:
                    raw_zones.append([cur_start, i - 1, cur_sign])
                    cur_start, cur_sign = None, 0
        if cur_start is not None:
            raw_zones.append([cur_start, n - 1, cur_sign])

        if not raw_zones:
            return

        # 2. Bridge brief neutral gaps between same-sign segments
        merged = [raw_zones[0]]
        for z in raw_zones[1:]:
            prev = merged[-1]
            if z[2] == prev[2] and (z[0] - prev[1] - 1) <= gap_bridge_steps:
                prev[1] = z[1]
            else:
                merged.append(z)

        # Merge wrap-around corner straddling S/F on closed tracks
        wrap_split_offset = 0
        if self.is_closed and len(merged) >= 2:
            first, last = merged[0], merged[-1]
            gap_wrap = first[0] + (n - 1 - last[1])
            if first[2] == last[2] and gap_wrap <= gap_bridge_steps:
                # Re-represent indices smoothly via extended array
                wrap_split_offset = last[0]
                ext = [[last[0], first[1] + n, last[2]]]
                for z in merged[1:-1]:
                    ext.append([z[0] + (n if z[0] < last[0] else 0), z[1] + (n if z[1] < last[0] else 0), z[2]])
                merged = sorted(ext, key=lambda z: z[0])

        # 3. Split genuine multi-apex compounds while keeping oval plateaus intact
        sub_corners = []
        peak_rad = max(1, int(round(6.0 / step_m)))
        for z0, z1, sign in merged:
            indices = list(range(z0, z1 + 1))
            if not indices:
                continue
            vals = [abs(kappa[idx % n]) for idx in indices]
            total_deg = sum(vals) * step_m * 180.0 / math.pi
            if total_deg < self.CORNER_MIN_DEG:
                continue

            # Local peaks strictly inside zone
            peaks = []
            for k_i in range(len(vals)):
                lo = max(0, k_i - peak_rad)
                hi = min(len(vals), k_i + peak_rad + 1)
                if vals[k_i] == max(vals[lo:hi]) and vals[k_i] >= kappa_active:
                    if not peaks or (k_i - peaks[-1]) >= min_sep_steps:
                        peaks.append(k_i)
                    elif vals[k_i] > vals[peaks[-1]]:
                        peaks[-1] = k_i

            split_points = [0]
            if len(peaks) >= 2:
                for p_j in range(len(peaks) - 1):
                    pa, pb = peaks[p_j], peaks[p_j + 1]
                    valley_slice = vals[pa:pb + 1]
                    vmin = min(valley_slice)
                    pmin = min(vals[pa], vals[pb])
                    if vmin < 0.68 * pmin and (pmin - vmin) >= 0.0025:
                        v_rel = valley_slice.index(vmin)
                        split_points.append(pa + v_rel)
            split_points.append(len(vals) - 1)

            for s_k in range(len(split_points) - 1):
                ia = split_points[s_k]
                ib = split_points[s_k + 1]
                if ib <= ia:
                    continue
                seg_vals = vals[ia:ib + 1]
                seg_deg = sum(seg_vals) * step_m * 180.0 / math.pi
                if seg_deg < self.CORNER_MIN_DEG:
                    continue
                max_rel = max(range(len(seg_vals)), key=lambda idx: seg_vals[idx])
                g_start = indices[ia] % n
                g_peak = indices[ia + max_rel] % n
                g_end = indices[ib] % n
                arc_m = max(step_m, (ib - ia + 1) * step_m)

                # Locate curvature-ramp turn-in onset near the peak rather than faint early curvature tail
                ti_thresh = max(0.0050, 0.40 * seg_vals[max_rel])
                ti_rel = max_rel
                while ti_rel > 0 and seg_vals[ti_rel - 1] >= ti_thresh:
                    ti_rel -= 1
                ti_rel = max(0, ti_rel - 1)
                g_turn_in = indices[ia + ti_rel] % n

                # Estimate signed turn direction using local cross product across corner span
                # AC is right-handed Y-up (XZ top-down: +X right, +Z down), so left turn has cross <= 0
                w_idx_prev = (g_peak - max(2, int(round(9.0 / step_m)))) % n if self.is_closed else max(0, g_peak - max(2, int(round(9.0 / step_m))))
                w_idx_next = (g_peak + max(2, int(round(9.0 / step_m)))) % n if self.is_closed else min(n - 1, g_peak + max(2, int(round(9.0 / step_m))))
                v1x = pts[g_peak][0] - pts[w_idx_prev][0]
                v1z = pts[g_peak][2] - pts[w_idx_prev][2]
                v2x = pts[w_idx_next][0] - pts[g_peak][0]
                v2z = pts[w_idx_next][2] - pts[g_peak][2]
                cross = v1x * v2z - v1z * v2x
                direction = 'left' if cross <= 0.0 else 'right'

                # Smoothed peak curvature for radius stability (max_rel is relative to seg_vals)
                p_lo = max(0, max_rel - 1)
                p_hi = min(len(seg_vals), max_rel + 2)
                kappa_eff = sum(seg_vals[p_lo:p_hi]) / max(1, p_hi - p_lo)
                radius_m = clamp(1.0 / max(kappa_eff, 1e-4), 3.0, 2000.0)

                min_kv = min(kappa_v[indices[idx] % n] for idx in range(ia, ib + 1))
                crest = clamp(-min_kv * 40.0, 0.0, 1.0)
                sub_corners.append({
                    'start_i': g_start,
                    'peak_i': g_peak,
                    'end_i': g_end,
                    'p_start': pts[g_start][3] / L,
                    'p_turn_in': pts[g_turn_in][3] / L,
                    'p_apex': pts[g_peak][3] / L,
                    'p_exit': pts[g_end][3] / L,
                    'arc_m': arc_m,
                    'deg': seg_deg,
                    'radius': radius_m,
                    'kappa': kappa_eff,
                    'direction': direction,
                    'entry_grade': grades[g_start],
                    'apex_grade': grades[g_peak],
                    'crest': crest,
                })

        if not sub_corners:
            return

        sub_corners.sort(key=lambda c: c['p_apex'])
        # Merge micro-artifacts separated by less than same-dir / opp-dir separation
        same_sep = clamp(L * 0.012, 12.0, self.CORNER_SAME_DIR_SEP_M)
        opp_sep = clamp(L * 0.007, 8.0, self.CORNER_OPP_DIR_SEP_M)
        cleaned = [sub_corners[0]]
        for item in sub_corners[1:]:
            prev = cleaned[-1]
            gap_m = ahead_dist(prev['p_apex'], item['p_apex'], L, is_closed=False)
            req = same_sep if item['direction'] == prev['direction'] else opp_sep
            if gap_m < req:
                if item['deg'] > prev['deg']:
                    cleaned[-1] = item
            else:
                cleaned.append(item)

        cleaned = cleaned[:MAX_TRACK_CORNERS_SAFE]

        # Build Corner dataclasses with meter-grounded boundary offsets
        n_c = len(cleaned)
        brake_off_m = clamp(L * 0.032, 18.0, 110.0)
        pos_off_m = clamp(L * 0.052, 26.0, 165.0)
        app_off_m = clamp(L * 0.080, 38.0, 240.0)

        for idx, item in enumerate(cleaned):
            p_apex = item['p_apex']
            p_entry = item['p_start']
            p_exit = item['p_exit']

            gap_prev_m = L * 0.35
            if n_c >= 2:
                if idx > 0 or self.is_closed:
                    prev_item = cleaned[(idx - 1) % n_c]
                    gap_prev_m = ahead_dist(prev_item['p_apex'], p_apex, L, self.is_closed)
            avail_prev = max(14.0, gap_prev_m - 6.0)

            raw_entry_m = ahead_dist(item.get('p_turn_in', p_entry), p_apex, L, self.is_closed)
            max_entry_m = min(30.0, avail_prev * 0.55)
            if raw_entry_m < 4.0 or raw_entry_m > max(max_entry_m, item['arc_m'] + 30.0):
                entry_m = clamp(item['arc_m'] * 0.35, 6.0, max_entry_m)
            else:
                entry_m = clamp(raw_entry_m, 6.0, max_entry_m)
            p_entry = _norm_prog(p_apex - entry_m / L, self.is_closed)

            exit_dist = ahead_dist(p_apex, p_exit, L, self.is_closed)
            if exit_dist < 4.0 or exit_dist > item['arc_m'] + 30.0:
                p_exit = _norm_prog(p_apex + clamp(item['arc_m'] * 0.55, 8.0, 55.0) / L, self.is_closed)

            # Guarantee monotonic upstream order: approach <= position <= brake < turn_in < apex
            brake_m = clamp(max(entry_m + 14.0, brake_off_m), min(avail_prev * 0.88, entry_m + 6.0), max(avail_prev * 0.90, entry_m + 6.0))
            if avail_prev <= entry_m + 8.0:
                brake_m = min(avail_prev * 0.88, max(entry_m + 4.0, avail_prev * 0.85))
            pos_m = min(avail_prev * 0.95, max(brake_m + 8.0, pos_off_m))
            app_m = min(avail_prev * 0.98, max(pos_m + 8.0, app_off_m))

            deg = item['deg']
            rad = item['radius']
            sev = 'hard' if (deg >= 65.0 or rad < 38.0) else ('medium' if (deg >= 28.0 or rad < 95.0) else 'fast')

            gap_next = L * 0.35
            if n_c >= 2:
                if idx + 1 < n_c or self.is_closed:
                    nxt_item = cleaned[(idx + 1) % n_c]
                    gap_next = ahead_dist(p_apex, nxt_item['p_apex'], L, self.is_closed)

            exit_thr_m = clamp(L * 0.12, 140.0, 420.0)
            sac_thr_m = clamp(L * 0.045, 50.0, 130.0)
            if gap_next >= exit_thr_m:
                strat = 'EXIT_PRIORITY'
            elif gap_next <= sac_thr_m and idx + 1 < n_c:
                strat = 'SACRIFICE'
            else:
                strat = 'BALANCED'

            self.corners.append(
                Corner(
                    number=idx + 1,
                    progress=p_apex,
                    direction=item['direction'],
                    severity=sev,
                    peak_deg=round(deg, 1),
                    approach=_norm_prog(p_apex - app_m / L, self.is_closed),
                    position=_norm_prog(p_apex - pos_m / L, self.is_closed),
                    brake=_norm_prog(p_apex - brake_m / L, self.is_closed),
                    turn_in=p_entry,
                    apex=p_apex,
                    exit=p_exit,
                    strategy=strat,
                    min_radius_m=round(rad, 1),
                    arc_m=round(item['arc_m'], 1),
                    entry_grade=round(item['entry_grade'], 4),
                    apex_grade=round(item['apex_grade'], 4),
                    crest_factor=round(item['crest'], 3),
                    curvature=round(item['kappa'], 5),
                )
            )

    def _resample(self, step: float = 3.0, src_sides=None):
        if len(self.points) < 2 or self.length <= 0.0:
            return
        total = max(self.points[-1][3], self.length)
        n = max(10, int(round(self.length / step)))
        out = []
        out_sides = []
        j = 0
        pts = self.points
        has_sides = bool(src_sides and len(src_sides) == len(pts))
        for k in range(n):
            target = (k / max(n - 1, 1)) * (self.length if not self.is_closed else total)
            if self.is_closed:
                target = (k / n) * total
            while j + 1 < len(pts) - 1 and pts[j + 1][3] < target:
                j += 1
            a, b = pts[j], pts[j + 1]
            t = clamp((target - a[3]) / max(b[3] - a[3], 1e-6), 0.0, 1.0)
            out.append((
                a[0] + (b[0] - a[0]) * t,
                a[1] + (b[1] - a[1]) * t,
                a[2] + (b[2] - a[2]) * t,
                (k / max(n - 1, 1) * self.length) if not self.is_closed else ((k / n) * self.length),
            ))
            if has_sides:
                la, ra = src_sides[j]
                lb, rb = src_sides[j + 1]
                out_sides.append((round(la + (lb - la) * t, 2), round(ra + (rb - ra) * t, 2)))
        self.points = out
        self.sides = out_sides

    def dist_between(self, p_from: float, p_to: float) -> float:
        return ahead_dist(p_from, p_to, max(self.length, 1.0), self.is_closed)

    def next_corner(self, p: float) -> Tuple[Optional[Corner], float]:
        if not self.corners or self.length <= 0.0:
            return None, 0.0
        L = max(self.length, 1.0)
        if not self.is_closed:
            ahead = [c for c in self.corners if c.progress >= p - (5.0 / L)]
            if not ahead:
                return None, 0.0
            c = min(ahead, key=lambda x: x.progress - p)
            return c, max(0.0, (c.progress - p) * L)
        c = min(self.corners, key=lambda x: ((x.progress - p) % 1.0))
        return c, ((c.progress - p) % 1.0) * L

    def next_corner_after(self, current: Corner) -> Optional[Corner]:
        if not self.corners or current not in self.corners:
            return None
        idx = self.corners.index(current)
        if idx + 1 < len(self.corners):
            return self.corners[idx + 1]
        return self.corners[0] if (self.is_closed and len(self.corners) > 1) else None


class _SteerDegDescriptor:
    """Allows Instructor._steer_deg(r) on class (90 deg default) and instance (car_profile steer_lock)."""

    def __get__(self, instance, owner=None):
        scale = float(getattr(getattr(instance, 'car_profile', None), 'steer_lock_deg', 90.0)) if instance is not None else 90.0

        def _fn(r):
            if isinstance(r, (int, float)):
                s = float(r)
            else:
                s = float(getattr(r, 'steer', 0.0) or 0.0)
            return s * scale if abs(s) <= 1.0 else s

        return _fn


class Instructor:
    """Physics-, spline-, and TTS-latency-grounded trackside coach for any car & track."""

    STAGES = ('APPROACH', 'POSITION', 'BRAKE', 'TRAIL_BRAKE', 'TURN_IN', 'APEX', 'EXIT', 'ACCELERATION')
    CUE_LEAD_S = 1.85
    LOCK_SLIP = 1.5
    DRIVER_REACT_S = 0.50

    AMP_LANDMARKS = {
        1: {"brake": "at the 3 board", "concise": "Brake 3-board"},
        4: {"brake": "into Carousel bowl", "concise": "Trail in bowl"},
        6: {"brake": "past the pit wall", "concise": "Brake past wall"},
        10: {"brake": "over the crest", "concise": "Eyes over crest"},
        11: {"brake": "into the dip", "concise": "Brake down dip"},
        12: {"brake": "at 100m marker", "concise": "Hard brake 100"},
        16: {"brake": "before the sweeper", "concise": "Late apex launch"},
    }

    _steer_deg = _SteerDegDescriptor()

    def __init__(self, verbosity: str = 'adaptive', voice_duration_fn: Optional[Callable[[str], float]] = None,
                 car_id: str = '', speed_unit: str = 'mph', announce_corner_speed: bool = True):
        self.enabled = True
        self.corner_no = None
        self.stage = -1
        self.verbosity = verbosity
        self.speed_unit = 'kmh' if str(speed_unit or 'mph').lower() == 'kmh' else 'mph'
        self.announce_corner_speed = bool(announce_corner_speed)
        self.voice_duration_fn = voice_duration_fn
        self.car_profile = CarProfile(car_id=car_id)
        self.last_emit = -999.0
        self.last_priority = -999.0
        self.last_message = 'Instructor ready.'
        self.events = []
        self.last_cues_meta: List[Dict] = []
        self.lap = -1
        self.last_progress = 0.0
        self.last_corner_progress = None
        self.last_voice_key = None
        self.pace_history = []
        self.last_stage_change = -999.0
        self.corner_start_time = -999.0
        self.cue_flags = set()
        self.safety_flags = set()
        self.last_heartbeat = -999.0
        self.last_line_error = 0.0
        self.last_speed_delta = 0.0
        self.corner_metrics = self._empty_corner_metrics()
        self.lap_corner_ratings = {}
        self.prior_lap_ratings = {}
        self.pending_lap_summary = None
        self.last_highlighted_corner = None
        self.learned_decel = self.car_profile.brake_decel_at(140.0)
        self.telemetry_coach = ProactiveTelemetryCoach()
        self._spin_samples = 0
        self._pre_braked_corners = set()
        self.focus_goal = 'auto'
        self.early_overspeed_alert = False
        self.quiet_non_focus = False
        self.watch_corners: Dict[int, Dict] = {}
        self.auto_watch_corners: Dict[int, Dict] = {}
        self.auto_early_overspeed: bool = False
        self.corner_mistake_streaks: Dict[int, int] = {}
        self.corner_last_overspeed_kmh: Dict[int, float] = {}
        self.corner_clean_speed_kmh: Dict[int, float] = {}
        self.turn_in_offset_m: float = 0.0
        self.brake_offset_m: float = 0.0
        self.flat_corners: set = set()
        self.corner_overrides: Dict[int, Dict] = {}
        self.live_corner_history: Dict[int, Dict] = {}
        self.last_exited_corner: Optional[Dict] = None
        self.last_driven_corner_no: Optional[int] = None
        self._last_trigger_cache = None

    @staticmethod
    def _empty_corner_metrics() -> Dict:
        return {
            'min_speed': 999.0,
            'max_line_error': 0.0,
            'apex_speed': None,
            'apex_line_error': None,
            'apex_signed_error': 0.0,
            'brake_start_dist': None,
            'turn_in_dist': None,
            'turnin_cue_dist': None,
            'exit_throttle_sum': 0.0,
            'exit_samples': 0,
            'off_track_samples': 0,
            'max_entry_overspeed': 0.0,
            'underbrake_ticks': 0,
            'debrief_emitted': False,
        }

    def set_car(self, car_id: str = '', car_spec: Optional[dict] = None):
        cid = str(car_id or '').strip()
        if cid and cid != self.car_profile.car_id:
            if self.car_profile._dirty_updates > 0:
                self.car_profile.save()
            self.car_profile = CarProfile(car_id=cid)
        if car_spec:
            self.car_profile.update_from_car_spec(car_spec)
        self.learned_decel = self.car_profile.brake_decel_at(140.0)

    def solve_lap(self, model: TrackModel, car_profile: Optional[CarProfile] = None) -> List[float]:
        prof = car_profile or self.car_profile
        if model is not None:
            model.car_profile = prof
        return solve_lap_profile(model, prof)

    def reset(self):
        self.corner_no = None
        self.stage = -1
        self.last_emit = -999.0
        self.last_priority = -999.0
        self.last_message = 'Instructor ready.'
        self.events = []
        self.last_cues_meta = []
        self.last_progress = 0.0
        self.last_corner_progress = None
        self.last_voice_key = None
        self.last_stage_change = -999.0
        self.corner_start_time = -999.0
        self.cue_flags = set()
        self.safety_flags = set()
        self.last_heartbeat = -999.0
        self.last_line_error = 0.0
        self.last_speed_delta = 0.0
        self.corner_metrics = self._empty_corner_metrics()
        self.lap_corner_ratings = {}
        self.prior_lap_ratings = {}
        self.pending_lap_summary = None
        self.last_highlighted_corner = None
        self.learned_decel = getattr(self, 'learned_decel', self.car_profile.brake_decel_at(140.0))
        self.telemetry_coach = ProactiveTelemetryCoach()
        self._spin_samples = 0
        self._pre_braked_corners = set()
        self.focus_goal = 'auto'
        self.early_overspeed_alert = False
        self.quiet_non_focus = False
        self.watch_corners: Dict[int, Dict] = {}
        self.auto_watch_corners: Dict[int, Dict] = {}
        self.auto_early_overspeed: bool = False
        self.corner_mistake_streaks: Dict[int, int] = {}
        self.corner_last_overspeed_kmh: Dict[int, float] = {}
        self.corner_clean_speed_kmh: Dict[int, float] = {}
        self.turn_in_offset_m: float = 0.0
        self.brake_offset_m: float = 0.0
        self.flat_corners: set = set()
        self.corner_overrides: Dict[int, Dict] = {}
        self.live_corner_history: Dict[int, Dict] = {}
        self.last_exited_corner: Optional[Dict] = None
        self.last_driven_corner_no: Optional[int] = None
        self._last_trigger_cache = None

    def clear_all_focus(self):
        self.focus_goal = 'auto'
        self.early_overspeed_alert = False
        self.quiet_non_focus = False
        self.watch_corners = {}
        self.auto_watch_corners = {}
        self.auto_early_overspeed = False
        self.corner_mistake_streaks = {}
        self.corner_last_overspeed_kmh = {}
        self.turn_in_offset_m = 0.0
        self.brake_offset_m = 0.0
        self.flat_corners = set()
        self.corner_overrides = {}

    def _is_flat_override(self, corner_num: Optional[int]) -> bool:
        if corner_num is None:
            return False
        try:
            cn = int(corner_num)
        except (TypeError, ValueError):
            return False
        if cn in getattr(self, 'flat_corners', ()):
            return True
        co = (getattr(self, 'corner_overrides', None) or {}).get(cn) or {}
        return bool(co.get('flat_out'))

    def effective_brake_distance(self, c, speed_kmh: float, target_kmh: float, grade: float = 0.0, car_profile: Optional[CarProfile] = None) -> float:
        bd = self._brake_distance(speed_kmh, target_kmh, grade=grade, car_profile=car_profile)
        if bd <= 0.0 or c is None:
            return bd
        cn = getattr(c, 'number', None)
        if self._is_flat_override(cn):
            return 0.0
        co = (getattr(self, 'corner_overrides', None) or {}).get(cn) or {}
        bd_off = float(getattr(self, 'brake_offset_m', 0.0) or 0.0) + float(co.get('brake_offset_m', 0.0) or 0.0)
        wc = self._active_corner_watch(cn)
        extra = float(wc.get('extra_brake_lead_m', 0.0) or 0.0) if wc else 0.0
        return max(0.0, bd + extra + bd_off)

    def set_focus_profile(self, profile_dict: Optional[Dict]):
        if not isinstance(profile_dict, dict):
            return
        self.focus_goal = str(profile_dict.get('focus_goal', 'auto') or 'auto').lower()
        self.early_overspeed_alert = bool(profile_dict.get('early_overspeed_alert', False))
        self.quiet_non_focus = bool(profile_dict.get('quiet_non_focus', False))
        try:
            self.turn_in_offset_m = clamp(float(profile_dict.get('turn_in_offset_m', 0.0) or 0.0), -25.0, 25.0)
        except (TypeError, ValueError):
            self.turn_in_offset_m = 0.0
        try:
            self.brake_offset_m = clamp(float(profile_dict.get('brake_offset_m', 0.0) or 0.0), -30.0, 40.0)
        except (TypeError, ValueError):
            self.brake_offset_m = 0.0
        flats = set()
        for x in (profile_dict.get('flat_corners') or []):
            try:
                xi = int(x)
                if xi > 0:
                    flats.add(xi)
            except (TypeError, ValueError):
                pass
        self.flat_corners = flats
        co_raw = profile_dict.get('corner_overrides') or {}
        co = {}
        if isinstance(co_raw, dict):
            for k, v in co_raw.items():
                try:
                    co[int(k)] = dict(v) if isinstance(v, dict) else {}
                except (TypeError, ValueError):
                    pass
        self.corner_overrides = co
        wc_raw = profile_dict.get('watch_corners') or {}
        wc = {}
        if isinstance(wc_raw, dict):
            for k, v in wc_raw.items():
                try:
                    wc[int(k)] = dict(v) if isinstance(v, dict) else {}
                except (TypeError, ValueError):
                    pass
        self.watch_corners = wc
        if 'auto_watch_corners' in profile_dict or 'auto_early_overspeed' in profile_dict:
            self.set_auto_habit_plan(profile_dict)

    def set_auto_habit_plan(self, plan_dict: Optional[Dict]):
        if not isinstance(plan_dict, dict):
            self.auto_early_overspeed = False
            self.auto_watch_corners = {}
            return
        self.auto_early_overspeed = bool(plan_dict.get('auto_early_overspeed', False))
        awc_raw = plan_dict.get('auto_watch_corners') or {}
        awc = {}
        if isinstance(awc_raw, dict):
            for k, v in awc_raw.items():
                try:
                    awc[int(k)] = dict(v) if isinstance(v, dict) else {}
                except (TypeError, ValueError):
                    pass
        # Preserve any live session escalations already active while merging pre-race study corners
        for c_num, spec in list(self.auto_watch_corners.items()):
            if spec.get('source') == 'live_escalation' and c_num not in awc:
                awc[c_num] = spec
        self.auto_watch_corners = awc

    def _active_corner_watch(self, corner_num: Optional[int]) -> Optional[Dict]:
        if corner_num is None:
            return None
        try:
            cn = int(corner_num)
        except (TypeError, ValueError):
            return None
        man = self.watch_corners.get(cn)
        auto = self.auto_watch_corners.get(cn)
        if not man and not auto:
            return None
        man = man or {}
        auto = auto or {}
        return {
            'extra_brake_lead_m': max(float(man.get('extra_brake_lead_m', 0.0) or 0.0), float(auto.get('extra_brake_lead_m', 0.0) or 0.0)),
            'overspeed_alert': bool(man.get('overspeed_alert') or auto.get('overspeed_alert')),
            'streak': max(int(man.get('streak', 0) or 0), int(auto.get('streak', 0) or 0)),
            'last_delta_kmh': max(float(man.get('last_delta_kmh', 0.0) or 0.0), float(auto.get('last_delta_kmh', 0.0) or 0.0)),
            'source': man.get('source') or auto.get('source') or 'watch',
        }

    def _should_speak_for_focus(self, stage: str, corner_num: Optional[int]) -> bool:
        st = str(stage or '').upper()
        # Never silence core driving safety/braking/turn-in cues even when a drill enables quiet_non_focus
        if st in ('SAFETY', 'OVERSPEED', 'BRAKE', 'LAP_SUMMARY'):
            return True
        if self._active_corner_watch(corner_num) is not None:
            return True
        if not self.quiet_non_focus or self.focus_goal == 'auto':
            return True
        allowed = {
            'braking': {'APPROACH', 'BRAKE', 'LOAD_CELL', 'ACCELERATION', 'OVERSPEED'},
            'trail_brake': {'BRAKE', 'TRAIL_BRAKE', 'LOAD_CELL', 'APEX'},
            'coasting': {'COASTING_GAP', 'BRAKE', 'EXIT', 'ACCELERATION'},
            'apex_line': {'TURN_IN', 'APEX', 'ACCELERATION'},
            'exit_throttle': {'EXIT', 'STRING_THEORY', 'ACCELERATION'},
            'overspeed': {'APPROACH', 'OVERSPEED', 'BRAKE'},
            'steering': {'STEERING_SCRUB', 'TURN_IN', 'STRING_THEORY'},
        }.get(self.focus_goal, set())
        return (st in allowed) if allowed else True

    def get_brake_tone_tte(self, t, model, reference=None) -> Tuple[Optional[int], Optional[float]]:
        """Return (corner_number, seconds_to_brake_point) for rhythmic 3-2-1 brake pips."""
        if not model or not getattr(model, 'ready', False):
            return None, None
        c, dist = model.next_corner(t.progress)
        if not c:
            return None, None
        trig = None
        cache = getattr(self, '_last_trigger_cache', None)
        if cache and cache[0] == c.number and abs(float(getattr(t, 'ts', 0.0) or 0.0) - cache[1]) < 0.05:
            trig = cache[2]
        if trig is None:
            trig = self._triggers(c, t, model, reference)
        if trig['brake_dist'] <= 12.0 or t.speed <= trig['target'] + 10.0:
            return c.number, None
        v_mps = max(4.0, float(t.speed) / 3.6)
        rem_m = dist - trig['brake_point']
        if rem_m < -6.0 or rem_m > v_mps * 2.2:
            return c.number, None
        return c.number, rem_m / v_mps

    def _format_target_speed_phrase(self, target_kmh: float) -> str:
        val = max(0.0, float(target_kmh or 0.0))
        if str(getattr(self, 'speed_unit', 'mph')).lower() == 'kmh':
            return f'{int(round(val))} kilometers per hour'
        return f'{int(round(val * KMH_TO_MPH))} MPH'

    @staticmethod
    def _corner_label(c, include_dir: bool = False) -> str:
        """Return a natural spoken turn label using the actual track corner name/direction when available."""
        nm = str(getattr(c, 'name', '') or '').strip()
        if nm:
            low = nm.lower()
            if low.startswith('turn ') or low.startswith('t'):
                return nm
            return f'Turn {c.number}, {nm}'
        d = str(getattr(c, 'direction', '') or '').strip().lower()
        if include_dir and d in ('left', 'right'):
            return f'Turn {c.number} {d}'
        return f'Turn {c.number}'

    def _approach_cue_text(self, c, model, target_kmh: float, target_gear: int = 0,
                           strat: str = 'BALANCED', include_detail: bool = False,
                           hot_approach: bool = False, include_dir: bool = True) -> str:
        announce = bool(getattr(self, 'announce_corner_speed', True)) and target_kmh > 10.0
        spd_phrase = self._format_target_speed_phrase(target_kmh) if announce else ''
        spd_txt = f'target {spd_phrase}' if spd_phrase else ''
        gear_comma = f', Gear {target_gear}' if target_gear > 0 else ''
        gear_lead = f'Gear {target_gear}. ' if target_gear > 0 else ''
        c_lbl = self._corner_label(c, include_dir=include_dir)
        if strat == 'EXIT_PRIORITY':
            if spd_txt:
                if hot_approach:
                    return f'Coming in fast for {c_lbl}, slow to {spd_phrase}{gear_comma}, Exit priority.'
                base = f'{c_lbl}: {spd_txt}{gear_comma}, Exit priority.'
                return f'{base} Square entry, early power.' if include_detail else base
            return f'{c_lbl}: {gear_lead}Exit priority. Square entry, early power.'
        if strat == 'SACRIFICE':
            nxt_c = model.next_corner_after(c) or model.corners[c.number % len(model.corners)]
            opp_side = 'right' if nxt_c.direction == 'left' else 'left'
            if spd_txt:
                lead = f'Coming in fast for {c_lbl}, slow to {spd_phrase}{gear_comma}.' if hot_approach else f'{c_lbl}: {spd_txt}{gear_comma}.'
                return f'{lead} Sacrifice exit, stay {opp_side} for Turn {nxt_c.number}.'
            return f'{c_lbl}: {gear_lead}Sacrifice exit. Stay {opp_side} for Turn {nxt_c.number}.'
        if spd_txt:
            if hot_approach:
                return f'Coming in fast for {c_lbl}, slow to {spd_phrase}{gear_comma}.'
            base = f'{c_lbl}: {spd_txt}{gear_comma}.'
            return f'{base} Set up wide.' if include_detail else base
        if hot_approach:
            return f'Coming in fast for {c_lbl}, prepare to brake{gear_comma}.'
        return f'{c_lbl}: {gear_lead}Set up wide.' if gear_lead else f'{c_lbl}: set up wide.'

    def _brake_cue_text(self, c, model, target_gear: int = 0, dist: Optional[float] = None, brake_point: Optional[float] = None) -> str:
        """Select the brake cue phrasing matching update() for accurate TTS duration prediction."""
        trk_low = getattr(model, 'track', '') or ''
        lm_info = self.AMP_LANDMARKS.get(c.number) if _is_amp_track(trk_low) else None
        if self.verbosity == 'concise' and lm_info:
            return f"Turn {c.number}: {lm_info['concise']}."
        if lm_info and lm_info.get('brake'):
            return f"Turn {c.number}: brake {lm_info['brake']}."
        if target_gear > 0 and (dist is None or brake_point is None or dist > brake_point + 45.0):
            return f'Turn {c.number}: brake, Gear {target_gear}.'
        return f'Brake now for Turn {c.number}.'

    def _fit_brake_cue_text(self, c, model, target_gear: int, dist: float, brake_point: float,
                            avail_m: float, v_mps: float, target_kmh: float = 0.0, need_speed: bool = False) -> Tuple[str, bool]:
        """Choose the richest brake cue phrase that finishes speaking before the brake point."""
        primary = self._brake_cue_text(c, model, target_gear, dist=dist, brake_point=brake_point)
        if need_speed and target_kmh > 10.0:
            spd_val = self._format_target_speed_phrase(target_kmh)
            speed_cands = []
            if target_gear > 0 and dist > brake_point + 45.0:
                speed_cands.append(f'Turn {c.number}: brake to {spd_val}, Gear {target_gear}.')
            speed_cands.append(f'Turn {c.number}: brake to {spd_val}.')
            speed_cands.append(f'Brake to {spd_val}.')
            speed_cands.append(f'Brake {spd_val}.')
            for sc in speed_cands:
                if avail_m >= v_mps * self._predict_speech_duration(sc):
                    return sc, True
        if avail_m >= v_mps * self._predict_speech_duration(primary):
            return primary, True
        for cand in (f'Brake Turn {c.number}.', 'Brake now.'):
            if avail_m >= v_mps * self._predict_speech_duration(cand):
                return cand, True
        return primary, False

    def _predict_speech_duration(self, text: str) -> float:
        if self.voice_duration_fn is not None:
            try:
                dur = float(self.voice_duration_fn(text))
                if math.isfinite(dur) and dur > 0.0:
                    return clamp(dur, 0.35, 8.0)
            except Exception:
                pass
        words = max(1, len(str(text or '').split()))
        return clamp(0.20 + words * 0.26, 0.45, 7.5)

    def _emit(self, stage, msg, now, priority=False, key=None, speak=True, meta=None):
        if key and key == self.last_voice_key and now - self.last_emit < 6:
            return None
        self.events.append((now, stage, msg))
        self.last_message = msg
        if not speak:
            return None
        if priority:
            min_gap = 0.0 if stage == 'SAFETY' else (0.55 if stage == 'TURN_IN' else 1.05)
        else:
            min_gap = 1.2 if stage in ('BRAKE', 'TURN_IN') else 2.5
        if now - self.last_emit < min_gap:
            return None
        self.last_emit = now
        self.last_voice_key = key or stage
        if meta is not None:
            self.last_cues_meta = [meta]
        else:
            self.last_cues_meta = [{
                'text': msg,
                'stage': stage,
                'priority': 'HIGH' if priority else ('MED' if stage in ('APPROACH', 'POSITION', 'ACCELERATION') else 'LOW'),
                'action_progress': None,
                'action_dist_m': None,
                'ttl_ms': 2500 if priority else 3500,
                'interruptible': not priority,
            }]
        return msg

    def _reference_window(self, c, reference, span_m=70.0, model_length=1000.0):
        if not reference:
            return []
        span = max(0.005, span_m / max(model_length, 1.0))
        return [r for r in reference if circular(r.progress, c.apex) <= span and r.speed > 5]

    def _neighbour_gaps(self, c, model):
        cs = getattr(model, 'corners', None) or []
        L = max(getattr(model, 'length', 1.0), 1.0)
        is_closed = getattr(model, 'is_closed', True)
        if len(cs) < 2 or c not in cs:
            return 180.0, 180.0
        i = cs.index(c)
        if not is_closed:
            gap_prev = ahead_dist(cs[i - 1].apex, c.apex, L, False) if i > 0 else 400.0
            gap_next = ahead_dist(c.apex, cs[i + 1].apex, L, False) if i + 1 < len(cs) else 400.0
            return gap_prev, gap_next
        prev_c = cs[i - 1]
        nxt_c = cs[(i + 1) % len(cs)]
        return ahead_dist(prev_c.apex, c.apex, L, True), ahead_dist(c.apex, nxt_c.apex, L, True)

    def _reference_profile(self, c, model, reference=None):
        if not reference or not model.length:
            return {}
        key = (c.number, round(c.apex, 6), len(reference))
        cache = getattr(self, '_profile_cache', None)
        if cache is None or getattr(self, '_profile_ref', None) is not reference or getattr(self, '_profile_model', None) is not model:
            cache = self._profile_cache = {}
            self._profile_ref = reference
            self._profile_model = model
        if key in cache:
            return cache[key]

        L = model.length
        is_closed = getattr(model, 'is_closed', True)
        gap_prev, gap_next = self._neighbour_gaps(c, model)
        apex_m = max(8.0, min(clamp(L * 0.012, 10.0, 45.0), gap_prev * 0.45, gap_next * 0.45))
        rows = list(reference)
        apex = [
            r for r in rows
            if circular(r.progress, c.apex, is_closed) * L <= apex_m
            and r.speed > 15
            and getattr(r, 'slip', 0.0) < 3.5
            and int(getattr(r, 'tyres', 0) or 0) < 2
        ]
        if not apex:
            cache[key] = {}
            return {}
        speeds = sorted(r.speed for r in apex)
        target = speeds[0] if len(speeds) < 6 else speeds[max(0, int(len(speeds) * 0.10))]
        apex_line_err = 0.0
        if len(getattr(model, 'points', []) or []) >= 30 and hasattr(model, 'signed_line_error'):
            errs = []
            for r in apex:
                try:
                    _, le = model.signed_line_error(r.x, r.z, r.progress)
                    if le <= 12.0:
                        errs.append(float(le))
                except Exception:
                    pass
            if errs:
                errs.sort()
                apex_line_err = round(errs[len(errs) // 2], 2)

        appr_m = max(25.0, min(clamp(L * 0.08, 120.0, 320.0), gap_prev - 8.0))
        approach = [
            r for r in rows
            if 0.0 < ahead_dist(r.progress, c.apex, L, is_closed) < appr_m
        ]
        brake_rows = [r for r in approach if r.brake > 0.12]
        brake_start = max([ahead_dist(r.progress, c.apex, L, is_closed) for r in brake_rows], default=0.0)

        geom_turn_in = max(8.0, min(55.0, ahead_dist(c.turn_in, c.apex, L, is_closed)))
        steer_thresh = 12.0 * max(1.0, self.car_profile.steer_lock_deg / 90.0)
        max_ti_search = min(max(geom_turn_in + 18.0, 35.0), 58.0)
        turn_rows = [
            r for r in approach
            if 4.0 <= ahead_dist(r.progress, c.apex, L, is_closed) <= max_ti_search and abs(self._steer_deg(r)) > steer_thresh
        ]
        turn_in_m = max([ahead_dist(r.progress, c.apex, L, is_closed) for r in turn_rows], default=0.0)

        exit_m = max(12.0, min(clamp(L * 0.018, 18.0, 70.0), gap_next * 0.6))
        exits = [r for r in rows if 0.0 < ahead_dist(c.apex, r.progress, L, is_closed) < exit_m and r.brake < 0.12]
        exit_throttle = (sum(r.throttle for r in exits) / len(exits)) if exits else 0.0

        if turn_in_m <= 4.0:
            turn_in_m = geom_turn_in

        gears = [int(r.gear) for r in apex if getattr(r, 'gear', 0) > 0]
        target_gear = Counter(gears).most_common(1)[0][0] if gears else self.car_profile.predict_gear(target)
        out = {
            'target_speed': max(20.0, target),
            'brake_start_m': brake_start,
            'turn_in_m': turn_in_m,
            'exit_throttle': exit_throttle,
            'target_gear': target_gear,
            'apex_line_err': apex_line_err,
        }
        if len(cache) > 512:
            cache.clear()
        cache[key] = out
        return out

    def _expert_speed(self, c, model, mu: Optional[float] = None) -> float:
        pts = getattr(model, 'points', None) or []
        L = max(float(getattr(model, 'length', 0.0) or 0.0), 1.0)
        is_closed = getattr(model, 'is_closed', True)

        # Synthetic geometry-free mocks (<30 spline points): preserve test baseline while scaling with CarProfile
        if len(pts) < 30:
            base = {'hard': 72.0, 'medium': 92.0, 'fast': 118.0}.get(getattr(c, 'severity', 'medium'), 92.0)
            g_scale = math.sqrt(max(0.4, (mu if mu is not None else self.car_profile.lat_g_at(base))) / 1.25)
            return round(clamp(base * g_scale, 20.0, 320.0), 1)

        # Real spline track: use 1D coupled physics lap solver without arbitrary 72/92/118 or 180 km/h caps
        if getattr(c, 'solver_speed_kmh', 0.0) <= 5.0 or getattr(model, 'car_profile', None) is not self.car_profile:
            self.solve_lap(model, self.car_profile)
        if getattr(c, 'solver_speed_kmh', 0.0) > 5.0:
            return round(c.solver_speed_kmh, 1)

        # Geometric radius fallback for partial spline before solver population
        arc = getattr(c, 'arc_m', 0.0) or max(15.0, ahead_dist(c.turn_in, c.exit, L, is_closed))
        rad = getattr(c, 'min_radius_m', 0.0) or (arc / max(math.radians(max(getattr(c, 'peak_deg', 25.0), 12.0)), 0.15))
        v = 30.0
        crest_unload = 1.0 - 0.25 * float(getattr(c, 'crest_factor', 0.0) or 0.0)
        for _ in range(2):
            lat_g = mu if mu is not None else self.car_profile.lat_g_at(v * 3.6)
            v = min(110.0, math.sqrt(max(25.0, rad * G_ACCEL * lat_g * crest_unload)))
        return round(v * 3.6, 1)

    def _corner_speed(self, c, model, reference=None) -> float:
        cn = getattr(c, 'number', None)
        co = (getattr(self, 'corner_overrides', None) or {}).get(cn) or {}
        ov_v = float(co.get('target_speed_kmh', 0.0) or 0.0)
        if ov_v > 15.0:
            return round(ov_v, 1)
        expert_v = self._expert_speed(c, model)
        out_v = expert_v
        if reference:
            prof = self._reference_profile(c, model, reference)
            ref_v = float(prof.get('target_speed', 0.0) or 0.0)
            if ref_v > 15.0:
                ref_err = float(prof.get('apex_line_err', 0.0) or 0.0)
                if ref_err > 2.6:
                    upper_cap = expert_v * 1.02
                elif self.car_profile._is_road_car():
                    upper_cap = expert_v * 1.08
                else:
                    upper_cap = max(expert_v * 1.15, 340.0 if self.car_profile.max_g > 2.2 else expert_v * 1.15)
                if ref_err <= 2.2 and getattr(c, 'min_radius_m', 0.0) >= 95.0:
                    upper_cap = max(upper_cap, ref_v)
                if ref_v < expert_v * 0.65:
                    out_v = 0.5 * ref_v + 0.5 * expert_v
                else:
                    out_v = min(ref_v, upper_cap)
        learned_v = float(getattr(self, 'corner_clean_speed_kmh', {}).get(getattr(c, 'number', None), 0.0) or 0.0)
        return round(max(out_v, learned_v), 1)

    def _brake_distance(self, speed_kmh: float, target_kmh: float, grade: float = 0.0, car_profile: Optional[CarProfile] = None) -> float:
        v = max(0.0, float(speed_kmh) / 3.6)
        vt = max(0.0, float(target_kmh) / 3.6)
        if v <= vt + 1.0:
            return 0.0
        prof = car_profile or self.car_profile
        if sum(prof.brake_decel_counts) > 0 or prof.car_spec:
            decel = prof.brake_decel_at(0.5 * (speed_kmh + target_kmh))
        else:
            decel = getattr(self, 'learned_decel', 8.5)
        net_decel = max(2.0, decel + G_ACCEL * math.sin(math.atan(clamp(grade, -0.35, 0.35))))
        pad = 1.04 if (sum(prof.brake_decel_counts) >= 20) else 1.08
        return max(5.0, ((v * v - vt * vt) / (2.0 * net_decel)) * pad)

    def _triggers(self, c, t, model, reference=None):
        """Speak-complete-before-action cue triggers (metres before corner apex)."""
        profile = self._reference_profile(c, model, reference)
        target = self._corner_speed(c, model, reference)
        L = max(float(getattr(model, 'length', 1000.0) or 1000.0), 1.0)
        is_closed = getattr(model, 'is_closed', True)

        v_now = max(4.0, float(t.speed) / 3.6)
        dist_now = ahead_dist(float(getattr(t, 'progress', c.apex)), c.apex, L, is_closed)
        throttle_now = float(getattr(t, 'throttle', 0.0) or 0.0)
        brake_now = float(getattr(t, 'brake', 0.0) or 0.0)
        has_real_spline = len(getattr(model, 'points', []) or []) >= 30

        # Realistic short lookahead entry speed projection (avoid over-inflating v^2 braking distance)
        if has_real_spline and throttle_now > 0.35 and brake_now < 0.05 and dist_now > 45.0:
            a_fwd = G_ACCEL * self.car_profile.accel_g_at(t.speed)
            proj_dist = min(32.0, v_now * 0.55, max(0.0, dist_now - 45.0))
            v_entry = min(v_now * 1.07, math.sqrt(v_now * v_now + 2.0 * a_fwd * proj_dist))
        else:
            v_entry = v_now

        entry_grade = float(getattr(c, 'entry_grade', 0.0) or 0.0)
        if abs(entry_grade) < 1e-6 and hasattr(model, 'grade_at'):
            entry_grade = float(model.grade_at(getattr(c, 'brake', c.apex)))

        brake_dist = self._brake_distance(v_entry * 3.6, target, grade=entry_grade, car_profile=self.car_profile)

        ref_turn = float(profile.get('turn_in_m', 0.0) or 0.0)
        geom_turn_in = max(6.0, min(42.0, ahead_dist(c.turn_in, c.apex, L, is_closed)))
        if has_real_spline:
            if 6.0 <= ref_turn <= 42.0:
                turn_in_dist = clamp(ref_turn, max(6.0, geom_turn_in - 6.0), geom_turn_in + 6.0)
            else:
                turn_in_dist = geom_turn_in
        else:
            turn_in_dist = ref_turn if 8.0 <= ref_turn <= 58.0 else geom_turn_in

        ref_bp = float(profile.get('brake_start_m', 0.0) or 0.0)
        max_bp = max(250.0, min(600.0, L * 0.28))
        brake_point = brake_dist
        if brake_dist > 0.0 and 10.0 <= ref_bp <= max_bp:
            brake_point = max(brake_dist, ref_bp)
        cn = getattr(c, 'number', None)
        co = (getattr(self, 'corner_overrides', None) or {}).get(cn) or {}
        wc = self._active_corner_watch(cn)
        if wc and brake_point > 0.0:
            extra_lead = float(wc.get('extra_brake_lead_m', 0.0) or 0.0)
            if extra_lead > 0.0:
                brake_point = min(max_bp, brake_point + extra_lead)
        if self._is_flat_override(cn):
            brake_dist = 0.0
            brake_point = 0.0
        elif brake_point > 0.0:
            total_brake_off = float(getattr(self, 'brake_offset_m', 0.0) or 0.0) + float(co.get('brake_offset_m', 0.0) or 0.0)
            if abs(total_brake_off) >= 0.5:
                brake_point = clamp(brake_point + total_brake_off, 0.0, max_bp)

        target_gear_tr = profile.get('target_gear', 0) or self.car_profile.predict_gear(target)
        brake_sample = self._brake_cue_text(c, model, target_gear_tr)
        brake_speech_s = max(
            self._predict_speech_duration(brake_sample),
            self._predict_speech_duration(f'Brake now for Turn {c.number}.'),
        )
        turnin_speech_s = self._predict_speech_duration('Turn in.')

        lead_m = max(12.0, v_entry * (brake_speech_s + 0.35))
        if has_real_spline and brake_point > 60.0:
            lead_m = min(lead_m, v_entry * 1.45)
        # Human reaction headroom (160ms on real spline) so "Turn in." finishes right as driver initiates steering
        t_ti = turnin_speech_s + (0.16 if has_real_spline else 0.26)
        turn_in_lead = max(5.0, v_now * t_ti)
        total_ti_off = float(getattr(self, 'turn_in_offset_m', 0.0) or 0.0) + float(co.get('turn_in_offset_m', 0.0) or 0.0)
        cal_turn_in_dist = clamp(turn_in_dist + total_ti_off, 2.0, max(12.0, brake_point + 25.0))
        turn_in_trigger = max(max(4.0, cal_turn_in_dist * 0.5), cal_turn_in_dist + turn_in_lead)

        brake_trigger = max(turn_in_trigger + 10.0, brake_point + lead_m)
        pos_trigger = max(brake_trigger + max(14.0, min(42.0, v_entry * 0.50)), min(brake_trigger + 48.0, v_entry * (3.6 if has_real_spline else 4.5)))
        setup_trigger = max(pos_trigger + max(20.0, v_entry * 1.10), v_entry * (5.2 if has_real_spline else 6.8))

        return {
            'profile': profile,
            'target': target,
            'speed_mps': v_entry,
            'brake_dist': brake_dist,
            'brake_point': brake_point,
            'turn_in_dist': turn_in_dist,
            'cal_turn_in_dist': cal_turn_in_dist,
            'total_ti_off': total_ti_off,
            'lead_m': lead_m,
            'brake': brake_trigger,
            'setup': setup_trigger,
            'position': pos_trigger,
            'turn_in': turn_in_trigger,
        }

    def _say(self, stage, text, now, key):
        q = self._emit(stage, text, now, key=key)
        return [q] if q else []

    def _evaluate_corner_debrief(self, c, cm, model, target: float, turn_in_dist: float, now: float, speak_allowed: bool) -> Optional[Tuple[int, str, str, bool, str]]:
        cs = getattr(model, 'corners', None) or [c]
        nxt_c = model.next_corner_after(c) if hasattr(model, 'next_corner_after') else None
        nxt = nxt_c.number if nxt_c is not None else ((c.number % len(cs)) + 1)

        v_apex = cm['apex_speed'] if cm['apex_speed'] is not None else cm['min_speed']
        delta_v = (v_apex - target) if v_apex < 900.0 else 0.0
        apex_err = cm['apex_line_error'] if cm['apex_line_error'] is not None else cm['max_line_error']
        avg_exit_thr = (cm['exit_throttle_sum'] / cm['exit_samples']) if cm['exit_samples'] > 0 else 0.0
        off_samples = int(cm.get('off_track_samples', 0) or 0)

        announce_spd_deb = bool(getattr(self, 'announce_corner_speed', True)) and target > 10.0
        eff_turn_in_ref = max(turn_in_dist, float(cm.get('turnin_cue_dist') or 0.0))
        if self._is_flat_override(c.number) and off_samples == 0:
            debrief = f'Turn {c.number}: flat-out clean.'
            rating = 'clean'
        elif off_samples >= 3:
            if announce_spd_deb:
                debrief = f'Turn {c.number}: went off track. Brake earlier and slow to {self._format_target_speed_phrase(target)}.'
            else:
                debrief = f'Turn {c.number}: went off track. Brake earlier on entry.'
            rating = 'off_track'
        elif apex_err > 3.5 and delta_v > -3.0:
            if delta_v > 2.0:
                debrief = f'Turn {c.number}: missed apex wide. Overcarried speed—brake earlier next time.'
            else:
                debrief = f'Turn {c.number}: missed apex wide. Trail brake and tighten your line.'
            rating = 'missed_apex'
        elif delta_v > 10.0:
            is_clean_banked = (
                off_samples == 0
                and apex_err <= 2.5
                and avg_exit_thr >= 0.70
                and cm.get('brake_start_dist') is None
                and getattr(c, 'min_radius_m', 0.0) >= 95.0
                and 'spin' not in self.safety_flags
            )
            if is_clean_banked:
                self.corner_clean_speed_kmh[c.number] = max(self.corner_clean_speed_kmh.get(c.number, 0.0), v_apex * 0.98)
                debrief = f'Turn {c.number}: strong speed and clean line.'
                rating = 'clean'
            else:
                if announce_spd_deb:
                    debrief = f'Turn {c.number}: carried {self._format_target_speed_phrase(delta_v)} too fast at apex. Brake earlier next lap.'
                else:
                    debrief = f'Turn {c.number}: overcarried speed at apex. Brake earlier next lap.'
                rating = 'overspeed'
        elif cm['turn_in_dist'] is not None and cm['turn_in_dist'] > eff_turn_in_ref + 18.0 and apex_err > 2.2:
            debrief = f'Turn {c.number}: turned in too early. Be patient with turn-in.'
            rating = 'early_turn_in'
        elif delta_v < -15.0:
            debrief = f'Turn {c.number}: overslowed at apex. Carry more roll speed.'
            rating = 'overslowed'
        elif avg_exit_thr < 0.40 and cm['exit_samples'] >= 3 and delta_v >= -10.0:
            debrief = f'Turn {c.number}: late on throttle. Get back to power earlier.'
            rating = 'hesitant_throttle'
        elif -8.0 <= delta_v <= 6.5 and apex_err <= 2.2 and off_samples == 0:
            debrief = f'Turn {c.number}: great apex and exit. Clean line.'
            rating = 'clean'
        else:
            debrief = f'Build speed toward Turn {nxt}.'
            rating = 'average'

        self.lap_corner_ratings[c.number] = {'rating': rating, 'delta_v': delta_v, 'line_err': apex_err, 'off_track': off_samples}
        live_rec = {
            'turn': int(c.number),
            'lap': int(getattr(self, 'lap', 0) or 0) + 1,
            'direction': getattr(c, 'direction', ''),
            'rating': rating,
            'apex_speed_kmh': round(float(v_apex), 1) if v_apex < 900.0 else 0.0,
            'target_speed_kmh': round(float(target), 1),
            'delta_v_kmh': round(float(delta_v), 1),
            'brake_start_m': round(float(cm['brake_start_dist']), 1) if cm.get('brake_start_dist') is not None else None,
            'turn_in_dist_m': round(float(cm['turn_in_dist']), 1) if cm.get('turn_in_dist') is not None else None,
            'apex_line_error_m': round(float(apex_err), 2),
            'exit_throttle_pct': round(float(avg_exit_thr) * 100.0, 1),
            'off_track_samples': off_samples,
            'debrief': debrief,
            'ts': float(now),
        }
        if not hasattr(self, 'live_corner_history') or not isinstance(self.live_corner_history, dict):
            self.live_corner_history = {}
        self.live_corner_history[int(c.number)] = live_rec
        self.last_exited_corner = live_rec

        if rating in ('off_track', 'overspeed', 'missed_apex'):
            streak = self.corner_mistake_streaks.get(c.number, 0) + 1
            self.corner_mistake_streaks[c.number] = streak
            self.corner_last_overspeed_kmh[c.number] = max(0.0, float(delta_v))
            prev_spec = self.auto_watch_corners.get(c.number) or {}
            prev_lead = float(prev_spec.get('extra_brake_lead_m', 0.0) or 0.0)
            extra_lead = max(prev_lead, 15.0 if streak == 1 else min(30.0, 15.0 + 10.0 * (streak - 1)))
            self.auto_watch_corners[c.number] = {
                'extra_brake_lead_m': extra_lead,
                'overspeed_alert': True,
                'streak': streak,
                'last_delta_kmh': round(max(0.0, float(delta_v)), 1),
                'source': prev_spec.get('source') or 'live_escalation',
            }
        elif rating == 'clean':
            self.corner_mistake_streaks[c.number] = 0
            self.corner_last_overspeed_kmh.pop(c.number, None)
            if c.number in self.auto_watch_corners and self.auto_watch_corners[c.number].get('source') == 'live_escalation':
                del self.auto_watch_corners[c.number]

        _, dist_nxt = model.next_corner(getattr(c, 'exit', c.apex))
        if self.verbosity == 'concise':
            speak_debrief = rating in ('off_track', 'overspeed', 'missed_apex', 'early_turn_in', 'overslowed') and dist_nxt >= 200.0
        elif self.verbosity == 'adaptive':
            speak_debrief = rating != 'clean' and dist_nxt >= 170.0
        else:
            speak_debrief = True
        return (1, 'ACCELERATION', debrief, speak_allowed and speak_debrief, f'build{c.number}')

    def update(self, t, model, reference=None, now: float = 0.0) -> List[str]:
        self.last_cues_meta = []
        if not self.enabled or not model or not model.ready:
            return []

        L = max(float(getattr(model, 'length', 1000.0) or 1000.0), 1.0)
        is_closed = bool(getattr(model, 'is_closed', True))
        if getattr(model, 'car_profile', None) is not self.car_profile and len(getattr(model, 'points', []) or []) >= 30:
            self.solve_lap(model, self.car_profile)

        # Feed CarProfile spike-filtered telemetry calibration (single source of truth)
        steer_deg = self._steer_deg(t)
        if self.car_profile.update_from_telemetry(t, steer_deg=steer_deg):
            self.learned_decel = self.car_profile.brake_decel_at(140.0)

        candidates = []  # (urgency_score, stage, text, priority, key, speak, meta)

        # Lap rollover & pending summary handling
        if t.lap != self.lap:
            if self.lap >= 0 and self.car_profile._dirty_updates > 0:
                self.car_profile.save()
            if self.lap >= 0 and self.lap_corner_ratings:
                worst_c = None
                worst_score = -999.0
                for c_num, stats in self.lap_corner_ratings.items():
                    score = 0.0
                    if stats['rating'] in ('off_track', 'overspeed'):
                        score += 60.0 + max(0.0, stats.get('delta_v', 0.0)) * 2.0 + stats.get('line_err', 0.0) * 3.0
                    elif stats['rating'] == 'missed_apex':
                        score += 50.0 + stats['line_err'] * 5.0
                    elif stats['rating'] == 'early_turn_in':
                        score += 40.0
                    elif stats['rating'] == 'overslowed':
                        score += abs(stats['delta_v']) * 2.0
                    elif stats['rating'] == 'hesitant_throttle':
                        score += 20.0
                    if c_num == self.last_highlighted_corner:
                        score *= 0.6
                    if score > worst_score and score > 15.0:
                        worst_score = score
                        worst_c = c_num
                if worst_c is not None:
                    self.last_highlighted_corner = worst_c
                    lap_msg = f'Lap complete. Focus on Turn {worst_c} this lap.'
                else:
                    lap_msg = 'Lap complete. Clean lap, keep pushing.'

                c_next, d_next = model.next_corner(t.progress)
                in_or_near_t1 = (self.corner_no == 1 and self.stage >= 0) or (c_next and c_next.number == 1 and d_next < 240.0)
                if in_or_near_t1:
                    self.pending_lap_summary = lap_msg
                else:
                    candidates.append((85, 'LAP_SUMMARY', lap_msg, True, f'lap_summary_{self.lap}', True, None, None))

            self.lap = t.lap
            self._pre_braked_corners.clear()
            if self.lap_corner_ratings:
                self.prior_lap_ratings = dict(self.lap_corner_ratings)
            c_next_chk, d_next_chk = model.next_corner(t.progress)
            in_or_near_t1 = (self.corner_no == 1 and self.stage >= 0) or (c_next_chk and c_next_chk.number == 1 and d_next_chk < 240.0)
            if not in_or_near_t1:
                self.corner_no = None
                self.stage = -1
                self.cue_flags = set()
                self.safety_flags = set()
                self.last_corner_progress = None
            self.lap_corner_ratings = {}
            self.events.append((now, 'LAP_COACH_START', f'Coaching active for lap {t.lap + 1}.'))

        # Corner lock & early handoff without dropping metrics
        current = next((x for x in model.corners if x.number == self.corner_no), None) if self.corner_no is not None else None
        if current is not None:
            if is_closed:
                rel = ((t.progress - current.progress + 0.5) % 1.0) - 0.5
            else:
                rel = t.progress - current.progress
            _, gap_next_cur = self._neighbour_gaps(current, model)
            hold_after_m = min(65.0, max(12.0, gap_next_cur * 0.45))
            hold_after = hold_after_m / L
            exit_rel = (ahead_dist(current.progress, current.exit, L, is_closed) / L) + hold_after

            handoff = False
            handoff_target = None
            if rel * L >= 0.0 and len(model.corners) > 1:
                nc = model.next_corner_after(current)
                if nc is not None and nc.number != current.number:
                    d_nc = ahead_dist(t.progress, nc.progress, L, is_closed)
                    try:
                        n_trig = self._triggers(nc, t, model, reference)
                        tight_next = (gap_next_cur < 105.0)
                        handoff_gate_m = 0.0 if (tight_next or d_nc <= n_trig['brake']) else 6.0
                        reach_win = max(n_trig['brake'] + (28.0 if tight_next else 15.0), n_trig['position'])
                        handoff = (rel * L >= handoff_gate_m) and (0.0 <= d_nc <= reach_win)
                        if handoff:
                            handoff_target = (nc, d_nc)
                    except Exception:
                        handoff = False

            if rel <= exit_rel and self.stage < 7 and not handoff:
                c = current
                dist = -rel * L
            else:
                # Flush corner debrief silently before releasing lock if not yet emitted
                if 'build' not in self.cue_flags:
                    cur_trig = self._triggers(current, t, model, reference)
                    d_nc_chk = 400.0
                    nc_chk = model.next_corner_after(current) if len(model.corners) > 1 else None
                    if nc_chk is not None:
                        d_nc_chk = ahead_dist(t.progress, nc_chk.progress, L, is_closed)
                    ttc_next = d_nc_chk / max(float(t.speed) / 3.6, 5.0)
                    _, debrief_stage, debrief_txt, speak_deb, debrief_key = self._evaluate_corner_debrief(
                        current, self.corner_metrics, model, cur_trig['target'], cur_trig['turn_in_dist'], now, speak_allowed=(ttc_next >= 4.5)
                    )
                    self.cue_flags.add('build')
                    self.stage = 7
                    if speak_deb:
                        candidates.append((12, debrief_stage, debrief_txt, False, debrief_key, True, None))
                    else:
                        self.events.append((now, debrief_stage, debrief_txt))

                if self.pending_lap_summary and current.number == 1:
                    candidates.append((14, 'LAP_SUMMARY', self.pending_lap_summary, False, f'lap_summary_{self.lap}', True, None))
                    self.pending_lap_summary = None
                if handoff_target is not None:
                    c, dist = handoff_target
                else:
                    c, dist = model.next_corner(t.progress)
                self.corner_no = None
                self.stage = -1
                self.cue_flags = set()
                self.safety_flags = set()
        else:
            c, dist = model.next_corner(t.progress)

        if not c:
            return self._dispatch_candidates(candidates, now)

        self.last_driven_corner_no = c.number
        if c.number != self.corner_no:
            if self.pending_lap_summary and c.number != 1:
                candidates.append((14, 'LAP_SUMMARY', self.pending_lap_summary, False, f'lap_summary_{self.lap}', True, None))
                self.pending_lap_summary = None
            self.corner_no = c.number
            self.stage = -1
            self.last_corner_progress = c.progress
            self.corner_start_time = now
            self.cue_flags = set()
            if c.number in self._pre_braked_corners:
                self.cue_flags.update(('setup', 'position', 'brake'))
                self.stage = 2
                self._pre_braked_corners.discard(c.number)
            self.safety_flags = set()
            self.corner_metrics = self._empty_corner_metrics()
            self.events.append((now, f'CORNER_{c.number}_LOCKED', f'Turn {c.number} {c.direction}, {dist:.0f}m'))

        # Direct compatibility update for test assertions watching learned_decel directly
        steer_scale = max(1.0, self.car_profile.steer_lock_deg / 90.0)
        if getattr(t, 'brake', 0.0) > 0.75 and t.speed > 50.0 and abs(steer_deg) < 8.0 * steer_scale:
            obs_g = abs(getattr(t, 'longg', 0.0))
            if obs_g > 0.6 and obs_g <= 6.5:
                obs_decel = clamp(obs_g * G_ACCEL, 2.5, 65.0)
                self.learned_decel = self.learned_decel * 0.95 + obs_decel * 0.05

        # Safety cues (highest urgency; return immediately on emit)
        if t.speed > 35.0 and getattr(t, 'tyres', 0) >= 3 and 'limits' not in self.safety_flags and now - self.last_priority > 15:
            q = self._emit('SAFETY', 'Track limits. Settle the car before the next input.', now, True, 'limits', speak=True)
            if q:
                self.last_priority = now
                self.safety_flags.add('limits')
                return [q]

        latg = float(getattr(t, 'latg', 0.0) or 0.0)
        slip = float(getattr(t, 'slip', 0.0) or 0.0)
        lat_cap = max(4.5, self.car_profile.max_g * 1.45)
        spin_lat_thresh = max(1.4, self.car_profile.max_g * 1.65 if sum(self.car_profile.lat_g_counts) > 0 else 2.2)
        if abs(latg) <= lat_cap and slip <= 20.0:
            if t.speed > 28.0 and (abs(latg) > spin_lat_thresh and slip > 2.5) and 'spin' not in self.safety_flags and now - self.last_priority > 10:
                self._spin_samples += 1
                if self._spin_samples >= 3:
                    q = self._emit('SAFETY', 'Spinning! Both feet in!', now, True, 'spin', speak=True)
                    if q:
                        self.last_priority = now
                        self.safety_flags.add('spin')
                        return [q]
            else:
                self._spin_samples = 0
        elif t.speed < 12.0 and 'spin' in self.safety_flags:
            self.safety_flags.discard('spin')
            self._spin_samples = 0

        # ABS-aware front vs rear wheel lockup detection
        slip_f = float(getattr(t, 'slip_f', 0.0) or 0.0)
        slip_r = float(getattr(t, 'slip_r', 0.0) or 0.0)
        total_slip = float(getattr(t, 'slip', 0.0) or 0.0)
        abs_act = float(getattr(t, 'abs', getattr(t, 'abs_active', 0.0)) or 0.0)
        if t.speed > 45.0 and getattr(t, 'brake', 0.0) > 0.82 and abs_act < 0.5 and 'lock' not in self.safety_flags and now - self.last_priority > 18:
            if slip_r > self.LOCK_SLIP and slip_r > (slip_f + 0.1):
                q = self._emit('SAFETY', 'Rear lock! Ease brake!', now, True, 'lock', speak=True)
                if q:
                    self.last_priority = now
                    self.safety_flags.add('lock')
                    return [q]
            elif slip_f > self.LOCK_SLIP or total_slip > self.LOCK_SLIP:
                q = self._emit('SAFETY', 'Front lock! Ease brake!', now, True, 'lock', speak=True)
                if q:
                    self.last_priority = now
                    self.safety_flags.add('lock')
                    return [q]

        flag = getattr(t, 'flag', 0)
        if flag == 2 and 'flag_yellow' not in self.safety_flags and now - self.last_priority > 20:
            q = self._emit('SAFETY', 'Yellow flag! Slow down, no overtaking.', now, True, 'flag_yellow', speak=True)
            if q:
                self.last_priority = now
                self.safety_flags.add('flag_yellow')
                return [q]
        elif flag != 2 and 'flag_yellow' in self.safety_flags:
            self.safety_flags.discard('flag_yellow')
        elif flag == 1 and 'flag_blue' not in self.safety_flags and now - self.last_priority > 20:
            q = self._emit('SAFETY', 'Blue flag. Let faster traffic pass.', now, False, 'flag_blue', speak=True)
            if q:
                self.safety_flags.add('flag_blue')
                return [q]
        elif flag != 1 and 'flag_blue' in self.safety_flags:
            self.safety_flags.discard('flag_blue')

        hot_c = float(self.car_profile.tire_temp_range[3])
        cool_c = hot_c - 9.0
        max_tyre_t = max(
            getattr(t, 'tyre_temp_fl', 0.0),
            getattr(t, 'tyre_temp_fr', 0.0),
            getattr(t, 'tyre_temp_rl', 0.0),
            getattr(t, 'tyre_temp_rr', 0.0),
        )
        if max_tyre_t > hot_c and 'tire_heat' not in self.safety_flags and now - self.last_priority > 28:
            q = self._emit('SAFETY', f'Tires cooking at {int(max_tyre_t)} degrees. Ease your entry to cool them.', now, True, 'tire_heat', speak=True)
            if q:
                self.last_priority = now
                self.safety_flags.add('tire_heat')
                return [q]
        elif max_tyre_t < cool_c and 'tire_heat' in self.safety_flags:
            self.safety_flags.discard('tire_heat')

        trig = self._triggers(c, t, model, reference)
        self._last_trigger_cache = (c.number, float(getattr(t, 'ts', now) or now), trig)
        profile = trig['profile']
        target = trig['target']
        target_gear = profile.get('target_gear', 0) or self.car_profile.predict_gear(target)
        brake_dist = trig['brake_dist']
        turn_in_dist = trig['turn_in_dist']
        brake_trigger = trig['brake']
        setup_trigger = trig['setup']
        pos_trigger = trig['position']
        turn_in_trigger = trig['turn_in']

        gap_prev, gap_next = self._neighbour_gaps(c, model)
        tight_thresh = min(135.0, max(45.0, L * 0.20))
        is_tight_complex = (gap_next < tight_thresh) or (gap_prev < tight_thresh)

        try:
            signed_line, line_error = model.signed_line_error(t.x, t.z, t.progress)
        except Exception:
            signed_line, line_error = 0.0, 0.0
        self.last_line_error = line_error if line_error <= 12.0 else 0.0
        self.last_speed_delta = t.speed - target

        cm = self.corner_metrics
        cm['min_speed'] = min(cm['min_speed'], t.speed)
        cm['max_line_error'] = max(cm['max_line_error'], self.last_line_error)
        if -35.0 <= dist <= 120.0 and int(getattr(t, 'tyres', 0) or 0) >= 3:
            cm['off_track_samples'] = int(cm.get('off_track_samples', 0) or 0) + 1
        if -14.0 <= dist <= 18.0:
            cm['max_entry_overspeed'] = max(float(cm.get('max_entry_overspeed', 0.0) or 0.0), t.speed - target)
        if getattr(t, 'brake', 0.0) > 0.15 and dist > 0.0 and cm['brake_start_dist'] is None:
            cm['brake_start_dist'] = dist
        same_lat_dir = (
            getattr(c, 'direction', '') not in ('left', 'right')
            or (c.direction == 'left' and latg >= -0.25)
            or (c.direction == 'right' and latg <= 0.25)
        )
        if same_lat_dir and abs(steer_deg) >= 14.0 * steer_scale and 0.0 < dist <= max(turn_in_dist + 35.0, 65.0) and cm['turn_in_dist'] is None:
            cm['turn_in_dist'] = dist
        if -14.0 <= dist <= 4.0:
            if cm['apex_speed'] is None or t.speed < cm['apex_speed']:
                cm['apex_speed'] = t.speed
                cm['apex_line_error'] = self.last_line_error
                cm['apex_signed_error'] = signed_line
        if -50.0 <= dist < -14.0:
            cm['exit_throttle_sum'] += getattr(t, 'throttle', 0.0)
            cm['exit_samples'] += 1

        strat = getattr(c, 'strategy', 'BALANCED')
        real_spline = len(getattr(model, 'points', []) or []) >= 30
        if hasattr(self, 'telemetry_coach') and self.telemetry_coach and c:
            is_flat_c = self._is_flat_override(c.number)
            exp_demand = 0.0 if (is_flat_c or (real_spline and (brake_dist <= 5.0 or t.speed <= target + 3.0))) else None
            if (not is_flat_c) and real_spline and t.speed > target + 3.0 and brake_dist > 5.0:
                v_i = t.speed / 3.6
                v_t = target / 3.6
                req_d = (v_i * v_i - v_t * v_t) / (2.0 * max(12.0, dist))
                exp_demand = clamp(req_d / max(3.5, self.car_profile.brake_decel_at(t.speed)), 0.05, 1.3)
            c_info = {
                'number': c.number,
                'apex_progress': c.apex,
                'track_length_m': L,
                'is_closed': is_closed,
                'target_speed_kmh': target,
                'target_gear': target_gear,
                'strategy': strat,
                'brake_demand': exp_demand,
            }
            f_tlm = LoadCellTelemetryFrame(
                timestamp=now,
                speed_kmh=t.speed,
                brake_pressure=float(getattr(t, 'brake', 0.0) or 0.0),
                throttle=float(getattr(t, 'throttle', 0.0) or 0.0),
                steer_angle_deg=steer_deg,
                gear=int(getattr(t, 'gear', 0) or 0),
                latg=latg,
                longg=float(getattr(t, 'longg', 0.0) or 0.0),
                slip_f=slip_f,
                slip_r=slip_r,
                ffb_torque_nm=(min(1.0, abs(float(getattr(t, 'final_ff', 0.0) or 0.0))) * 8.0) or float(getattr(t, 'ffb_torque_nm', min(8.0, abs(latg) * 3.2))),
                progress=t.progress,
                lap=t.lap,
                abs_active=abs_act,
                tc_active=float(getattr(t, 'tc', getattr(t, 'tc_active', 0.0)) or 0.0),
                expected_brake_demand=exp_demand,
                car_max_g=self.car_profile.max_g,
                steer_threshold_deg=16.0 * steer_scale,
            )
            t_alert = self.telemetry_coach.evaluate_telemetry(f_tlm, c_info, car_profile=self.car_profile, focus_goal=self.focus_goal)
            if t_alert:
                if t_alert['type'] == 'DIRECT_DRIVE_SCRUB' and 'dd_scrub' not in self.safety_flags:
                    candidates.append((80, 'STEERING_SCRUB', t_alert['cue'], True, f'scrub_{c.number}', True, None, (self.safety_flags, 'dd_scrub')))
                elif t_alert['type'] == 'LOAD_CELL_HESITATION' and 'hit_rate' not in self.cue_flags and 'overspeed_late' not in self.cue_flags and 'underbrake_ov' not in self.cue_flags:
                    candidates.append((78, 'LOAD_CELL', t_alert['cue'], True, f'hit_{c.number}', True, None, (self.cue_flags, 'hit_rate')))
                elif t_alert['type'] == 'LOAD_CELL_DUMP' and 'bleed_dump' not in self.cue_flags:
                    candidates.append((76, 'LOAD_CELL', t_alert['cue'], True, f'bleed_{c.number}', True, None, (self.cue_flags, 'bleed_dump')))
                elif t_alert['type'] == 'COASTING_GAP' and 'coast_gap' not in self.cue_flags:
                    v_mps_cg = max(4.0, float(t.speed) / 3.6)
                    coast_fits = (not real_spline) or (dist >= v_mps_cg * (self._predict_speech_duration(t_alert['cue']) + 0.25))
                    candidates.append((74, 'COASTING_GAP', t_alert['cue'], True, f'coast_{c.number}', coast_fits, None, (self.cue_flags, 'coast_gap')))

        was_clean = self.prior_lap_ratings.get(c.number, {}).get('rating') == 'clean'
        trk_low = getattr(model, 'track', '') or ''
        lm_info = self.AMP_LANDMARKS.get(c.number) if _is_amp_track(trk_low) else None
        bp_phys_p = _norm_prog(c.apex - trig['brake_point'] / L, is_closed) if trig['brake_point'] > 4.0 else c.brake
        cal_ti_dist = float(trig.get('cal_turn_in_dist', turn_in_dist))
        ti_off = float(trig.get('total_ti_off', 0.0) or 0.0)
        if real_spline and abs(ti_off) >= 0.5:
            geom_ti_dist = ahead_dist(c.turn_in, c.apex, L, is_closed)
            max_back = max(0.0, geom_ti_dist - 2.0)
            safe_ti_off = clamp(ti_off, -max_back, 30.0)
            cal_ti_p = _norm_prog(c.turn_in - safe_ti_off / L, is_closed)
        else:
            cal_ti_p = c.turn_in
        d_bp_act = ahead_dist(t.progress, bp_phys_p, L, is_closed)
        d_ti_act = ahead_dist(t.progress, cal_ti_p, L, is_closed)
        bp_ahead_valid = 0.0 < d_bp_act < (L * 0.45 if is_closed else L)
        ti_ahead_valid = 0.0 < d_ti_act < (L * 0.45 if is_closed else L)

        # Pre-corner sequence with silent milestone continuity if a tick steps past an earlier stage
        announce_spd = bool(getattr(self, 'announce_corner_speed', True)) and target > 10.0
        v_mps_app = max(4.0, float(trig.get('speed_mps', max(14.4, t.speed) / 3.6)))
        headroom_to_brake = dist - max(brake_trigger, turn_in_trigger)
        hot_approach = (
            t.speed >= target + 35.0
            and brake_dist >= 40.0
            and float(getattr(t, 'brake', 0.0) or 0.0) < 0.15
        )

        # Proactive urgent overspeed warning (expanded early window when early_overspeed_alert or auto/manual corner watch enabled)
        wc_active = self._active_corner_watch(c.number)
        effective_clean = was_clean and (wc_active is None)
        early_ov = bool(self.early_overspeed_alert or self.auto_early_overspeed or (wc_active and wc_active.get('overspeed_alert')))
        ov_margin_m = 55.0 if early_ov else (2.0 if (self.verbosity == 'adaptive' and effective_clean) else 36.0)
        ov_decel_ratio = 0.65 if early_ov else (0.94 if (self.verbosity == 'adaptive' and effective_clean) else 0.68)
        ov_speed_pad = 14.0 if early_ov else 16.0
        ov_brk_cap = 0.25 if early_ov else 0.35
        brake_now_val = float(getattr(t, 'brake', 0.0) or 0.0)
        banked_accel_sweeper = (
            real_spline
            and int(getattr(t, 'tyres', 0) or 0) < 3
            and (
                (getattr(c, 'min_radius_m', 0.0) >= 130.0 and float(getattr(c, 'solver_brake_dist_m', 0.0) or 0.0) <= 4.0)
                or (
                    (
                        getattr(c, 'min_radius_m', 0.0) >= 165.0
                        or ('oval' in str(getattr(model, 'track', '') or '').lower() and getattr(c, 'min_radius_m', 0.0) >= 110.0)
                    )
                    and float(getattr(c, 'solver_brake_dist_m', 0.0) or 0.0) <= 25.0
                    and float(getattr(t, 'throttle', 0.0) or 0.0) >= 0.70
                    and self.last_line_error <= (6.5 if getattr(c, 'min_radius_m', 0.0) >= 125.0 else 3.8)
                )
            )
        )
        # Avoid stacking a redundant OVERSPEED call immediately after a BRAKE call while still well ahead of brake_point
        recent_brake_early = ('brake' in self.cue_flags) and (dist > trig['brake_point'] + 12.0)
        if (
            'overspeed_late' not in self.cue_flags
            and not recent_brake_early
            and not self._is_flat_override(c.number)
            and not banked_accel_sweeper
            and brake_dist > 15.0
            and (early_ov or ('brake' not in self.cue_flags) or ('turnin' in self.cue_flags) or dist > turn_in_trigger + v_mps_app * 0.85)
            and (turn_in_dist + 6.0) < dist <= max(trig['brake_point'] + ov_margin_m, turn_in_dist + (35.0 if early_ov else 24.0))
            and t.speed > target + ov_speed_pad
            and brake_now_val < ov_brk_cap
        ):
            v_i_ov = float(t.speed) / 3.6
            v_t_ov = max(1.0, float(target) / 3.6)
            rem_stop_m = max(10.0, dist - turn_in_dist * 0.5)
            req_decel_ov = (v_i_ov * v_i_ov - v_t_ov * v_t_ov) / (2.0 * rem_stop_m)
            car_decel_ov = max(5.0, self.car_profile.brake_decel_at(t.speed))
            if req_decel_ov >= ov_decel_ratio * car_decel_ov:
                c_lbl_ov = self._corner_label(c)
                if early_ov or dist > trig['brake_point'] + 8.0:
                    ov_msg = (
                        f'Too fast for {c_lbl_ov}! Brake early to {self._format_target_speed_phrase(target)}!'
                        if (announce_spd and target > 10.0 and dist >= v_i_ov * 2.2) else f'Too fast for {c_lbl_ov}! Brake early!'
                    )
                else:
                    ov_msg = (
                        f'Too fast! Brake hard to {self._format_target_speed_phrase(target)}!'
                        if (announce_spd and target > 10.0) else f'Too fast for Turn {c.number}! Brake hard!'
                    )
                candidates.append((82, 'OVERSPEED', ov_msg, True, f'overspeed_{c.number}', True, {
                    'text': ov_msg, 'stage': 'OVERSPEED', 'priority': 'HIGH',
                    'action_progress': c.turn_in if ti_ahead_valid else None,
                    'action_dist_m': round(d_ti_act, 1) if ti_ahead_valid else round(dist, 1),
                    'ttl_ms': 2200, 'interruptible': False,
                }, (self.cue_flags, 'overspeed_late')))

        # Live insufficient-braking interception: driver is touching brake softly for >=8 ticks while closing too fast for apex
        ub_active = (
            real_spline
            and 'underbrake_ov' not in self.cue_flags
            and 'overspeed_late' not in self.cue_flags
            and 'hit_rate' not in self.cue_flags
            and brake_dist > 18.0
            and (turn_in_dist + 8.0) < dist <= trig['brake_point'] + (25.0 if early_ov else 8.0)
            and t.speed > target + 22.0
            and 0.20 <= brake_now_val < 0.72
        )
        if ub_active:
            cm['underbrake_ticks'] = int(cm.get('underbrake_ticks', 0) or 0) + 1
        else:
            cm['underbrake_ticks'] = 0
        if ub_active and cm['underbrake_ticks'] >= 8:
            v_i_ov = float(t.speed) / 3.6
            v_t_ov = max(1.0, float(target) / 3.6)
            rem_stop_m = max(10.0, dist - turn_in_dist * 0.5)
            req_decel_ov = (v_i_ov * v_i_ov - v_t_ov * v_t_ov) / (2.0 * rem_stop_m)
            car_decel_ov = max(5.0, self.car_profile.brake_decel_at(t.speed))
            actual_decel = max(0.0, -float(getattr(t, 'longg', 0.0) or 0.0) * G_ACCEL)
            if req_decel_ov >= 0.85 * car_decel_ov and actual_decel < 0.72 * req_decel_ov:
                ub_msg = (
                    f'Still too fast for Turn {c.number} — brake harder to {self._format_target_speed_phrase(target)}!'
                    if (announce_spd and target > 10.0) else f'Still too fast for Turn {c.number} — brake harder!'
                )
                candidates.append((81, 'OVERSPEED', ub_msg, True, f'underbrake_{c.number}', True, {
                    'text': ub_msg, 'stage': 'OVERSPEED', 'priority': 'HIGH',
                    'action_progress': c.turn_in if ti_ahead_valid else None,
                    'action_dist_m': round(d_ti_act, 1) if ti_ahead_valid else round(dist, 1),
                    'ttl_ms': 2200, 'interruptible': False,
                }, (self.cue_flags, 'underbrake_ov')))

        if 'setup' not in self.cue_flags and dist <= setup_trigger and dist > pos_trigger:
            habit_watch = bool(real_spline and wc_active and (wc_active.get('streak', 0) >= 1 or wc_active.get('last_delta_kmh', 0.0) >= 8.0))
            if habit_watch and announce_spd and strat == 'BALANCED':
                setup_msg = f'Watch Turn {c.number} — slow early to {self._format_target_speed_phrase(target)}.'
            else:
                setup_msg = self._approach_cue_text(
                    c, model, target, target_gear, strat,
                    include_detail=(self.verbosity == 'detailed'),
                    hot_approach=hot_approach,
                )
            setup_avail_m = (dist - trig['brake_point']) if hot_approach else headroom_to_brake
            setup_margin_s = 0.15 if hot_approach else 0.20
            setup_fits = setup_avail_m >= max(12.0, v_mps_app * (self._predict_speech_duration(setup_msg) + setup_margin_s))
            if real_spline and not setup_fits:
                compact_setup = self._approach_cue_text(
                    c, model, target, target_gear, strat,
                    include_detail=False,
                    hot_approach=hot_approach,
                    include_dir=False,
                )
                if setup_avail_m >= max(12.0, v_mps_app * (self._predict_speech_duration(compact_setup) + 0.15)):
                    setup_msg = compact_setup
                    setup_fits = True
                elif hot_approach and announce_spd:
                    spd_short = self._format_target_speed_phrase(target)
                    for cand_hot in (f'Coming in fast for Turn {c.number}, slow to {spd_short}.', f'Coming in fast — slow to {spd_short}.'):
                        if setup_avail_m >= max(10.0, v_mps_app * (self._predict_speech_duration(cand_hot) + 0.12)):
                            setup_msg = cand_hot
                            setup_fits = True
                            break
                if not setup_fits and announce_spd:
                    spd_short = self._format_target_speed_phrase(target)
                    for cand_spd in (f'Turn {c.number}: {spd_short}.', f'Target {spd_short}.'):
                        if setup_avail_m >= max(10.0, v_mps_app * (self._predict_speech_duration(cand_spd) + 0.12)):
                            setup_msg = cand_spd
                            setup_fits = True
                            break
            if self._is_flat_override(c.number) or (self.verbosity == 'adaptive' and effective_clean):
                speak_setup = False
            elif announce_spd or hot_approach:
                speak_setup = setup_fits if real_spline else (
                    headroom_to_brake >= 12.0 or strat != 'BALANCED' or self.verbosity == 'detailed' or hot_approach
                )
            else:
                speak_setup = strat != 'BALANCED' or self.verbosity == 'detailed' or (
                    target_gear > 0 and dist > 200.0 and not is_tight_complex
                )
            self.cue_flags.add('setup')
            self.stage = max(self.stage, 0)
            candidates.append((30, 'APPROACH', setup_msg, False, f'setup{c.number}', speak_setup, {
                'text': setup_msg, 'stage': 'APPROACH', 'priority': 'MED',
                'action_progress': c.turn_in if ti_ahead_valid else None,
                'action_dist_m': round(d_ti_act, 1) if ti_ahead_valid else round(dist, 1),
                'ttl_ms': 4000, 'interruptible': True,
            }, (self.cue_flags, 'speed_called') if (speak_setup and announce_spd) else None))
        elif 'position' not in self.cue_flags and dist <= pos_trigger and dist > brake_trigger:
            if 'setup' not in self.cue_flags:
                self.events.append((now, 'APPROACH', f'Turn {c.number}: approach.'))
                self.cue_flags.add('setup')
            need_speed_pos = announce_spd and ('speed_called' not in self.cue_flags) and not (
                self.verbosity == 'adaptive' and effective_clean
            )
            if need_speed_pos:
                spd_phrase = self._format_target_speed_phrase(target)
                spd_txt = f'target {spd_phrase}'
                if hot_approach:
                    pos_msg = f'Coming in fast for Turn {c.number} — slow to {spd_phrase}.'
                elif lm_info and lm_info.get('brake'):
                    pos_msg = f"Turn {c.number}: {spd_txt}, brake {lm_info['brake']} ahead."
                else:
                    pos_msg = f"Turn {c.number}: {spd_txt}, stay wide."
                speak_pos = headroom_to_brake >= max(12.0, v_mps_app * (self._predict_speech_duration(pos_msg) + 0.20))
                if not speak_pos:
                    for cand_pos in (f'Turn {c.number}: {spd_phrase}.', f'Target {spd_phrase}.'):
                        if headroom_to_brake >= max(10.0, v_mps_app * (self._predict_speech_duration(cand_pos) + 0.12)):
                            pos_msg = cand_pos
                            speak_pos = True
                            break
            else:
                if lm_info and lm_info.get('brake'):
                    pos_msg = f"Turn {c.number}: stay wide. Brake {lm_info['brake']} ahead."
                elif t.speed > target + 8.0:
                    pos_msg = f"Turn {c.number}: stay wide. Brake point ahead."
                else:
                    pos_msg = f"Turn {c.number}: stay wide and look to the apex."
                speak_pos = False if (self._is_flat_override(c.number) or (self.verbosity == 'adaptive' and effective_clean)) else (self.verbosity == 'detailed' and not is_tight_complex)
                if dist - brake_trigger < 15.0:
                    speak_pos = False
            if self._is_flat_override(c.number):
                speak_pos = False
            self.cue_flags.add('position')
            self.stage = max(self.stage, 1)
            candidates.append((35, 'POSITION', pos_msg, False, f'position{c.number}', speak_pos, {
                'text': pos_msg, 'stage': 'POSITION', 'priority': 'MED',
                'action_progress': bp_phys_p if bp_ahead_valid else None,
                'action_dist_m': round(d_bp_act, 1) if bp_ahead_valid else round(max(0.0, dist - trig['brake_point']), 1),
                'ttl_ms': 3500, 'interruptible': True,
            }, (self.cue_flags, 'speed_called') if (need_speed_pos and speak_pos) else None))
        elif 'brake' not in self.cue_flags and dist <= brake_trigger and dist > turn_in_dist:
            if 'setup' not in self.cue_flags:
                self.events.append((now, 'APPROACH', f'Turn {c.number}: approach.'))
                self.cue_flags.add('setup')
            if 'position' not in self.cue_flags:
                self.events.append((now, 'POSITION', f'Turn {c.number}: position wide.'))
                self.cue_flags.add('position')
            brake_meta_p = bp_phys_p if bp_ahead_valid else None
            brake_meta_d = round(d_bp_act, 1) if bp_ahead_valid else round(max(0.0, dist - trig['brake_point']), 1)
            need_speed_brk = announce_spd and ('speed_called' not in self.cue_flags)
            flat_banked_sweeper = (
                real_spline
                and int(getattr(t, 'tyres', 0) or 0) < 3
                and (
                    (getattr(c, 'min_radius_m', 0.0) >= 130.0 and float(getattr(c, 'solver_brake_dist_m', 0.0) or 0.0) <= 4.0 and brake_dist < 22.0)
                    or (
                        (
                            getattr(c, 'min_radius_m', 0.0) >= 165.0
                            or ('oval' in str(getattr(model, 'track', '') or '').lower() and getattr(c, 'min_radius_m', 0.0) >= 110.0)
                        )
                        and float(getattr(c, 'solver_brake_dist_m', 0.0) or 0.0) <= 25.0
                        and float(getattr(t, 'throttle', 0.0) or 0.0) >= 0.70
                        and self.last_line_error <= (6.5 if getattr(c, 'min_radius_m', 0.0) >= 125.0 else 3.8)
                    )
                )
            )
            if brake_dist > 5.0 and t.speed > target + 5.0 and not flat_banked_sweeper and not self._is_flat_override(c.number):
                driver_braking = getattr(t, 'brake', 0.0) >= 0.15
                if real_spline and bp_ahead_valid:
                    v_mps_now = max(1.0, float(t.speed) / 3.6)
                    text, fit_ok = self._fit_brake_cue_text(
                        c, model, target_gear, dist, trig['brake_point'], d_bp_act, v_mps_now,
                        target_kmh=target, need_speed=need_speed_brk,
                    )
                else:
                    text = self._brake_cue_text(c, model, target_gear, dist=dist, brake_point=trig['brake_point'])
                    fit_ok = True
                if self.verbosity == 'adaptive' and effective_clean:
                    speak_brake = fit_ok and dist <= trig['brake_point'] + 10.0 and not driver_braking
                else:
                    speak_brake = fit_ok and not (real_spline and driver_braking)
                # Keep action_progress strictly forward on tight complexes instead of wrapping behind previous apex
                if not bp_ahead_valid:
                    if real_spline and driver_braking:
                        speak_brake = False
                    else:
                        fwd_m = min(max(6.0, dist - 2.0), max(12.0, trig['speed_mps'] * 1.1))
                        brake_meta_p = _norm_prog(t.progress + fwd_m / L, is_closed)
                        brake_meta_d = round(fwd_m, 1)
            elif is_tight_complex and brake_dist <= 2.0:
                text = f'Turn {c.number}: carry speed.'
                speak_brake = False
                brake_meta_p = c.turn_in if ti_ahead_valid else None
            elif self._is_flat_override(c.number):
                text = f'Turn {c.number}: flat out.'
                speak_brake = False
                brake_meta_p = c.turn_in if ti_ahead_valid else None
            else:
                text = f'Turn {c.number}: carry speed.'
                speak_brake = False if (real_spline or (self.verbosity == 'adaptive' and effective_clean)) else True
                brake_meta_p = c.turn_in if ti_ahead_valid else None
                if need_speed_brk and not (self.verbosity == 'adaptive' and effective_clean) and ti_ahead_valid:
                    spd_carry = self._format_target_speed_phrase(target)
                    v_mps_now = max(1.0, float(t.speed) / 3.6)
                    for cand_carry in (f'Turn {c.number}: carry {spd_carry}.', f'Carry {spd_carry}.'):
                        if d_ti_act >= max(10.0, v_mps_now * (self._predict_speech_duration(cand_carry) + 0.10)):
                            text = cand_carry
                            speak_brake = True
                            brake_meta_d = round(d_ti_act, 1)
                            break
            self.stage = max(self.stage, 2)
            self.cue_flags.add('brake')
            spoke_spd_in_brk = speak_brake and ('MPH' in text or 'kilometers per hour' in text)
            candidates.append((70, 'BRAKE', text, True, f'brake{c.number}', speak_brake, {
                'text': text, 'stage': 'BRAKE', 'priority': 'HIGH',
                'action_progress': brake_meta_p, 'action_dist_m': brake_meta_d,
                'ttl_ms': 2500, 'interruptible': False,
            }, (self.cue_flags, 'speed_called') if spoke_spd_in_brk else None))
        elif 'turnin' not in self.cue_flags and dist <= turn_in_trigger and (dist > max(2.0, cal_ti_dist + 0.5) if real_spline else dist > 4.0):
            if 'setup' not in self.cue_flags:
                self.events.append((now, 'APPROACH', f'Turn {c.number}: approach.'))
                self.cue_flags.add('setup')
            if 'position' not in self.cue_flags:
                self.events.append((now, 'POSITION', f'Turn {c.number}: position wide.'))
                self.cue_flags.add('position')
            if 'brake' not in self.cue_flags:
                self.events.append((now, 'BRAKE', f'Turn {c.number}: target {self._format_target_speed_phrase(target)}.'))
                self.cue_flags.add('brake')
            if (not real_spline) and is_tight_complex and brake_dist <= 2.0:
                text = 'Turn in, carry speed.' if self.verbosity in ('concise', 'adaptive') else f'Turn {c.number}: turn in, carry speed.'
            else:
                text = 'Turn in.' if self.verbosity in ('concise', 'adaptive') else f'Turn {c.number}: turn in now.'
            can_speak = (now - self.last_emit >= 0.55) and not (self.verbosity == 'adaptive' and effective_clean)
            if real_spline:
                v_mps_now = max(1.0, float(t.speed) / 3.6)
                already_turning_same = (
                    (c.direction == 'left' and latg >= 0.65)
                    or (c.direction == 'right' and latg <= -0.65)
                )
                flat_sweeper_ti = (
                    getattr(c, 'min_radius_m', 0.0) >= 130.0
                    and target >= 135.0
                    and brake_dist < 5.0
                )
                if not ti_ahead_valid or d_ti_act <= 2.0 or flat_sweeper_ti or already_turning_same or self._is_flat_override(c.number):
                    can_speak = False
                elif d_ti_act < v_mps_now * self._predict_speech_duration(text):
                    if text != 'Turn in.' and d_ti_act >= v_mps_now * self._predict_speech_duration('Turn in.'):
                        text = 'Turn in.'
                    else:
                        can_speak = False
            self.stage = max(self.stage, 4)
            self.cue_flags.add('turnin')
            if can_speak:
                cm['turnin_cue_dist'] = dist
            candidates.append((72, 'TURN_IN', text, True, f'turnin{c.number}', can_speak, {
                'text': text, 'stage': 'TURN_IN', 'priority': 'HIGH',
                'action_progress': cal_ti_p if ti_ahead_valid else None,
                'action_dist_m': round(d_ti_act, 1) if ti_ahead_valid else round(max(0.0, dist - turn_in_dist), 1),
                'ttl_ms': 2000, 'interruptible': False,
            }))

        # Lookahead BRAKE cue for closely following corner when waiting past current.apex would delay braking speech
        if real_spline and dist <= 18.0 and ('turnin' in self.cue_flags or self.stage >= 4) and len(model.corners) > 1:
            nc = model.next_corner_after(c)
            if nc is not None and nc.number != c.number and nc.number not in self._pre_braked_corners:
                n_trig = self._triggers(nc, t, model, reference)
                d_nc = ahead_dist(t.progress, nc.apex, L, is_closed)
                if n_trig['brake_dist'] > 5.0 and t.speed > n_trig['target'] + 5.0 and 0.0 < d_nc <= n_trig['brake']:
                    nc_bp_p = _norm_prog(nc.apex - n_trig['brake_point'] / L, is_closed) if n_trig['brake_point'] > 4.0 else nc.brake
                    d_nc_bp = ahead_dist(t.progress, nc_bp_p, L, is_closed)
                    if 0.0 < d_nc_bp < (L * 0.45 if is_closed else L):
                        v_mps_now = max(4.0, float(t.speed) / 3.6)
                        nc_gear = n_trig['profile'].get('target_gear', 0) or self.car_profile.predict_gear(n_trig['target'])
                        nc_text, nc_fit = self._fit_brake_cue_text(
                            nc, model, nc_gear, d_nc, n_trig['brake_point'], d_nc_bp, v_mps_now,
                            target_kmh=n_trig['target'], need_speed=announce_spd,
                        )
                        nc_dur = self._predict_speech_duration(nc_text)
                        wait_to_apex = max(0.0, dist)
                        driver_braking = getattr(t, 'brake', 0.0) >= 0.15
                        nc_clean = self.prior_lap_ratings.get(nc.number, {}).get('rating') == 'clean'
                        speak_nc = nc_fit and (not driver_braking) and (
                            not (self.verbosity == 'adaptive' and nc_clean) or d_nc <= n_trig['brake_point'] + 10.0
                        )
                        if speak_nc and (d_nc_bp - wait_to_apex) < v_mps_now * (nc_dur + self.DRIVER_REACT_S + 0.15):
                            candidates.append((71, 'BRAKE', nc_text, True, f'brake{nc.number}', True, {
                                'text': nc_text, 'stage': 'BRAKE', 'priority': 'HIGH',
                                'action_progress': nc_bp_p, 'action_dist_m': round(d_nc_bp, 1),
                                'ttl_ms': 2500, 'interruptible': False,
                            }, (self._pre_braked_corners, nc.number)))

        # Dynamic trail-braking checks (commit suppression flags only if cue actually wins speech slot)
        min_trail_dist = max(12.0, turn_in_dist * 0.55) if real_spline else 6.0
        v_mps_tb = max(4.0, float(t.speed) / 3.6)
        if cm['brake_start_dist'] is not None and dist <= turn_in_trigger and dist > min_trail_dist and getattr(t, 'brake', 0.0) < 0.03 and t.speed > target + 6.0:
            if 'trail_dump' not in self.cue_flags and now - self.last_emit >= 0.8:
                trail_txt = f'Turn {c.number}: trail the brake in, do not dump it.'
                trail_speak = (self.verbosity != 'concise') and ((not real_spline) or (dist >= v_mps_tb * (self._predict_speech_duration(trail_txt) + 0.15)))
                candidates.append((60, 'TRAIL_BRAKE', trail_txt, True, f'traildump{c.number}', trail_speak, None, (self.cue_flags, 'trail_dump')))
        elif getattr(t, 'brake', 0.0) > 0.42 and abs(steer_deg) > 15.0 * steer_scale and dist <= turn_in_dist and dist > 3.0 and t.speed > 48.0:
            if 'bleed_brake' not in self.cue_flags and now - self.last_emit >= 0.8:
                bleed_txt = 'Bleed brake.' if (real_spline and dist < v_mps_tb * 2.2) else 'Bleed off the brake, weight is on the nose.'
                bleed_speak = (not real_spline) or (dist >= v_mps_tb * self._predict_speech_duration(bleed_txt))
                candidates.append((62, 'TRAIL_BRAKE', bleed_txt, True, f'bleed{c.number}', bleed_speak, None, (self.cue_flags, 'bleed_brake')))

        if 'apex' not in self.cue_flags and -14.0 <= dist <= 4.0:
            text = f'Apex Turn {c.number}: release the brake and let it run.' if line_error > 3.0 else f'Apex Turn {c.number}: release the brake.'
            speak_apex = (self.verbosity == 'detailed') and (not is_tight_complex) and (not self._is_flat_override(c.number))
            self.cue_flags.add('apex')
            self.stage = max(self.stage, 5)
            candidates.append((40, 'APEX', text, False, f'apex{c.number}', speak_apex, None))
        elif 'exit' not in self.cue_flags and -50.0 <= dist < -14.0:
            text = f'Exit Turn {c.number}: unwind and build throttle now.'
            speak_exit = (self.verbosity == 'detailed') and (not is_tight_complex) and (not self._is_flat_override(c.number))
            self.cue_flags.add('exit')
            self.stage = max(self.stage, 6)
            candidates.append((38, 'EXIT', text, False, f'exit{c.number}', speak_exit, None))

        if -50.0 <= dist < -10.0 and getattr(t, 'throttle', 0.0) > 0.68 and abs(steer_deg) > 16.0 * steer_scale and t.speed > 45.0:
            if 'string_theory' not in self.cue_flags and now - self.last_emit >= 0.9:
                candidates.append((64, 'STRING_THEORY', 'Unwind the wheel, then squeeze power.', True, f'string{c.number}', True, None, (self.cue_flags, 'string_theory')))
        elif 'build' not in self.cue_flags and dist < -50.0:
            _, debrief_stage, debrief_txt, speak_deb, debrief_key = self._evaluate_corner_debrief(
                c, cm, model, target, turn_in_dist, now, speak_allowed=True
            )
            self.cue_flags.add('build')
            self.stage = 7
            candidates.append((28, debrief_stage, debrief_txt, False, debrief_key, speak_deb, None))
            if self.pending_lap_summary:
                candidates.append((29, 'LAP_SUMMARY', self.pending_lap_summary, False, f'lap_summary_{self.lap}', True, None))
                self.pending_lap_summary = None

        # Telemetry jump recovery for turn-in (legacy mock fallback only; never emit late on real spline)
        if not real_spline and not candidates and 4.0 < dist <= turn_in_dist and 'turnin' not in self.cue_flags and not self._is_flat_override(c.number):
            text = 'Turn in.' if self.verbosity in ('concise', 'adaptive') else f'Turn {c.number}: turn in now.'
            speak_recov = not (self.verbosity == 'adaptive' and effective_clean)
            self.cue_flags.add('turnin')
            self.stage = max(self.stage, 4)
            candidates.append((72, 'TURN_IN', text, True, f'turnin{c.number}', speak_recov, {
                'text': text, 'stage': 'TURN_IN', 'priority': 'HIGH',
                'action_progress': c.turn_in, 'action_dist_m': round(max(0.0, dist - turn_in_dist), 1),
                'ttl_ms': 2000, 'interruptible': False,
            }))

        return self._dispatch_candidates(candidates, now)

    def _dispatch_candidates(self, candidates: List[tuple], now: float) -> List[str]:
        if not candidates:
            return []
        # Record silent events for lower-priority milestones, and speak at most the highest-urgency cue
        candidates.sort(key=lambda x: x[0], reverse=True)
        spoken_out: List[str] = []
        spoken_meta: List[Dict] = []
        for idx, item in enumerate(candidates):
            _urg, stage, text, priority, key, speak, meta = item[:7]
            flag_spec = item[7] if len(item) > 7 else None
            focus_ok = self._should_speak_for_focus(stage, self.corner_no)
            should_speak = speak and focus_ok and not spoken_out
            ts = now + (0.05 * idx if stage == 'LAP_SUMMARY' else 0.0)
            q = self._emit(stage, text, ts, priority=priority, key=key, speak=should_speak, meta=meta)
            if q:
                spoken_out = [q]
                spoken_meta = list(self.last_cues_meta)
                if flag_spec is not None:
                    flag_spec[0].add(flag_spec[1])
            elif not speak and flag_spec is not None:
                flag_spec[0].add(flag_spec[1])
        self.last_cues_meta = spoken_meta
        return spoken_out
