"""
Enhanced AI Race Coach: Universal Load Cell, Pedal & Direct Drive Telemetry Engine
Supports any car class (kart, street, GT3, prototype, open-wheeler) and track scale.
"""

import math
from dataclasses import dataclass
from typing import Optional, List, Dict, Tuple


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


@dataclass
class LoadCellTelemetryFrame:
    timestamp: float
    speed_kmh: float
    brake_pressure: float     # [0.0, 1.0] from load cell / brake axis
    throttle: float           # [0.0, 1.0]
    steer_angle_deg: float    # Scaled steering angle (degrees)
    gear: int
    latg: float               # Lateral G-force
    longg: float              # Longitudinal G-force
    slip_f: float             # Front mean wheel slip
    slip_r: float             # Rear mean wheel slip
    ffb_torque_nm: float      # Self-aligning torque / estimated steering load
    progress: float           # [0.0, 1.0] spline progress
    lap: int
    abs_active: float = 0.0
    tc_active: float = 0.0
    expected_brake_demand: Optional[float] = None
    car_max_g: Optional[float] = None
    ffb_max_torque_nm: Optional[float] = None
    scrub_slip_ratio: Optional[float] = None
    steer_threshold_deg: Optional[float] = None


class ProactiveTelemetryCoach:
    """High-frequency (60 Hz) brake attack, trail-off, and steering scrub evaluator."""

    def __init__(self, tts_lead_sec: float = 0.72):
        self.tts_lead_sec = tts_lead_sec
        self.history: List[LoadCellTelemetryFrame] = []
        self.max_history = 120  # 2.0 seconds at 60 Hz

        # Baseline calibration thresholds (scaled dynamically per corner demand & CarProfile)
        self.MIN_HIT_RATE = 2.50       # 250%/s normalized pressure rise minimum
        self.OPT_HIT_RATE = 5.00       # 500%/s optimal threshold attack
        self.MAX_DUMP_RATE = -4.00     # -400%/s abrupt brake release threshold
        self.TARGET_TRAIL_PRESSURE = 0.15

        # Steering / FFB scrub baseline constants (overridden when CarProfile supplied)
        self.DD_MAX_TORQUE_NM = 8.0
        self.FFB_SCRUB_RATIO = 1.25

        # State tracking
        self.current_state = "PADDOCK_BRIEF"
        self.active_corner_index = -1
        self.corner_brake_analyzed = False
        self.last_audio_emit_time = 0.0
        self.hit_rate_history: Dict[int, float] = {}
        self.trail_decay_history: Dict[int, float] = {}
        self.last_hit_rate = 0.0
        self.last_decay_rate = 0.0
        self.last_coasting_s = 0.0
        self._coasting_start_ts: Optional[float] = None
        self._coasting_corner_idx = -1

    def compute_derivatives(self) -> Tuple[float, float]:
        """Compute d(Brake)/dt and d(|Steer|)/dt over a ~50-150 ms sliding window."""
        if len(self.history) < 4:
            return 0.0, 0.0

        # Find a recent anchor sample ~50-150 ms back; ignore telemetry stalls (>0.6 s).
        latest = self.history[-1]
        ref = self.history[-4]
        for cand in reversed(self.history[:-1]):
            dt_c = latest.timestamp - cand.timestamp
            if 0.04 <= dt_c <= 0.25:
                ref = cand
                break

        dt = latest.timestamp - ref.timestamp
        if dt <= 1e-4 or dt > 0.6:
            return 0.0, 0.0

        dbrake_dt = (latest.brake_pressure - ref.brake_pressure) / dt
        dsteer_dt = (abs(latest.steer_angle_deg) - abs(ref.steer_angle_deg)) / dt
        if dbrake_dt > 0:
            self.last_hit_rate = dbrake_dt
        elif dbrake_dt < 0:
            self.last_decay_rate = dbrake_dt
        return dbrake_dt, dsteer_dt

    def evaluate_tte_trigger(
        self,
        car_progress: float,
        target_progress: float,
        speed_mps: float,
        track_length_m: float,
        is_closed: bool = True,
    ) -> Tuple[bool, float]:
        """Calculate velocity-compensated Time-To-Event (TTE), open or closed track."""
        if speed_mps <= 1.0 or track_length_m <= 1.0:
            return False, 999.0

        if is_closed:
            dist_ahead = ((target_progress - car_progress) % 1.0) * track_length_m
        else:
            dist_ahead = (target_progress - car_progress) * track_length_m
            if dist_ahead < 0.0:
                return False, 999.0

        tte = dist_ahead / speed_mps
        should_trigger = (0.0 < tte <= self.tts_lead_sec)
        return should_trigger, tte

    def compute_traction_index(
        self,
        latg: float,
        longg: float,
        mu_max: float = 1.30,
        car_profile=None,
    ) -> float:
        """Compute combined friction-circle grip percentage relative to car capability."""
        limit = getattr(car_profile, "max_g", mu_max) if car_profile is not None else mu_max
        combined_g = math.hypot(latg, longg)
        return min(1.0, round(combined_g / max(0.4, float(limit)), 3))

    def _resolve_brake_demand(
        self,
        frame: LoadCellTelemetryFrame,
        corner_info: Optional[Dict],
        car_profile=None,
    ) -> Optional[float]:
        """Estimate [0, 1] braking demand of the upcoming corner relative to car decel."""
        if frame.expected_brake_demand is not None:
            return _clamp(float(frame.expected_brake_demand), 0.0, 1.5)
        if not corner_info:
            return None
        if "brake_demand" in corner_info and corner_info["brake_demand"] is not None:
            return _clamp(float(corner_info["brake_demand"]), 0.0, 1.5)
        if "entry_speed_kmh" in corner_info and "target_speed_kmh" in corner_info:
            v_in = float(corner_info["entry_speed_kmh"]) / 3.6
            v_tgt = float(corner_info["target_speed_kmh"]) / 3.6
            if v_in <= v_tgt + 1.0:
                return 0.0
            max_decel = (
                car_profile.brake_decel_at(frame.speed_kmh)
                if car_profile is not None
                else 9.81 * 1.25
            )
            dist = max(12.0, float(corner_info.get("brake_dist_m", 60.0) or 60.0))
            req_decel = (v_in * v_in - v_tgt * v_tgt) / (2.0 * dist)
            return _clamp(req_decel / max(3.5, max_decel), 0.0, 1.5)
        # Preserve legacy behavior when callers omit demand metadata (e.g. unit tests)
        return None

    def evaluate_telemetry(
        self,
        frame: LoadCellTelemetryFrame,
        corner_info: Optional[Dict] = None,
        car_profile=None,
        focus_goal: str = 'auto',
    ) -> Optional[Dict]:
        """Evaluate brake attack rate, trail-off decay, and front understeer scrub."""
        self.history.append(frame)
        if len(self.history) > self.max_history:
            self.history.pop(0)

        now = frame.timestamp
        dbrake_dt, _ = self.compute_derivatives()

        if corner_info:
            c_num = corner_info.get("number", 0)
            if c_num != self.active_corner_index:
                self.active_corner_index = c_num
                self.corner_brake_analyzed = False
        if frame.brake_pressure < 0.05:
            self.corner_brake_analyzed = False

        # Reject extreme sensor spikes cleanly
        if abs(frame.latg) > 6.5 or abs(frame.longg) > 6.5 or frame.slip_f > 15.0 or frame.slip_r > 15.0:
            return None

        # 1. Front Understeer Scrub Detection (suppressed during ABS modulation)
        scrub_thresh = (
            float(frame.scrub_slip_ratio)
            if frame.scrub_slip_ratio is not None
            else (
                min(1.40, float(getattr(car_profile, "scrub_slip_threshold", self.FFB_SCRUB_RATIO)))
                if car_profile is not None
                else self.FFB_SCRUB_RATIO
            )
        )
        steer_thresh = (
            float(frame.steer_threshold_deg)
            if frame.steer_threshold_deg is not None
            else (
                float(getattr(car_profile, "steer_scrub_deg", 16.0))
                if car_profile is not None
                else 16.0
            )
        )
        scrub_frames = sum(
            1 for h in self.history[-3:]
            if h.slip_f > scrub_thresh and abs(h.steer_angle_deg) > steer_thresh
        )
        if (
            frame.speed_kmh > 40.0
            and frame.abs_active < 0.5
            and abs(frame.steer_angle_deg) > steer_thresh
            and frame.slip_f > scrub_thresh
            and scrub_frames >= 2
            and now - self.last_audio_emit_time >= 1.2
        ):
            self.last_audio_emit_time = now
            return {
                "type": "DIRECT_DRIVE_SCRUB",
                "cue": "Unwind.",
                "detail": "Front tires saturated; reduce steering lock to regain authority.",
                "metric": frame.slip_f,
            }

        demand = self._resolve_brake_demand(frame, corner_info, car_profile)

        # 2. Brake Initial Hit Rate Analysis (only on heavy braking corners when demand known)
        if frame.brake_pressure > 0.35 and not self.corner_brake_analyzed and frame.speed_kmh > 40.0:
            if dbrake_dt > 0.1:
                self.last_hit_rate = dbrake_dt
                if corner_info:
                    c_num = corner_info.get("number", 0)
                    self.hit_rate_history[c_num] = dbrake_dt
                # If demand is known and corner only calls for light brush/trail (<55%), don't yell "Hit harder."
                if demand is not None and demand < 0.55:
                    self.corner_brake_analyzed = True
                else:
                    eff_min_hit = (
                        self.MIN_HIT_RATE * _clamp(demand, 0.65, 1.25)
                        if demand is not None
                        else self.MIN_HIT_RATE
                    )
                    if dbrake_dt < eff_min_hit and now - self.last_audio_emit_time >= 1.2:
                        self.corner_brake_analyzed = True
                        self.last_audio_emit_time = now
                        return {
                            "type": "LOAD_CELL_HESITATION",
                            "cue": "Hit harder.",
                            "detail": (
                                f"Hesitant brake application ({dbrake_dt * 100:.0f}%/s). "
                                "Hit threshold pedal pressure immediately."
                            ),
                            "metric": dbrake_dt,
                        }
                    if dbrake_dt >= self.OPT_HIT_RATE or frame.brake_pressure >= 0.55 or (self.last_hit_rate >= eff_min_hit and dbrake_dt < 0.8):
                        self.corner_brake_analyzed = True

        # 3. Trail-Off Decay Analysis ("Cliff Fall" Dump Detection)
        if corner_info and frame.speed_kmh > 35.0:
            apex_prog = float(corner_info.get("apex_progress", 0.0))
            track_len = float(corner_info.get("track_length_m", 2900.0) or 2900.0)
            is_closed = bool(corner_info.get("is_closed", True))
            c_num = corner_info.get("number", 0)
            if is_closed:
                dist_to_apex = ((apex_prog - frame.progress) % 1.0) * track_len
            else:
                dist_to_apex = (apex_prog - frame.progress) * track_len

            steer_trail = steer_thresh * 0.5
            if 8.0 < dist_to_apex < 55.0:
                if (
                    (demand is None or demand >= 0.35)
                    and dbrake_dt < self.MAX_DUMP_RATE
                    and abs(frame.steer_angle_deg) > steer_trail
                    and now - self.last_audio_emit_time >= 1.2
                ):
                    self.trail_decay_history[c_num] = dbrake_dt
                    self.last_audio_emit_time = now
                    return {
                        "type": "LOAD_CELL_DUMP",
                        "cue": "Bleed slow.",
                        "detail": (
                            f"Brake dumped abruptly ({dbrake_dt * 100:.0f}%/s) "
                            "while steering into apex. Bleed off smoothly."
                        ),
                        "metric": dbrake_dt,
                    }

            # 4. Coasting Dead-Zone Detection (off gas AND off brake approaching braking corner)
            if 10.0 <= dist_to_apex <= 140.0 and frame.speed_kmh > 45.0 and (demand is None or demand >= 0.25):
                if frame.throttle < 0.05 and frame.brake_pressure < 0.05:
                    if self._coasting_start_ts is None or self._coasting_corner_idx != c_num:
                        self._coasting_start_ts = now
                        self._coasting_corner_idx = c_num
                    coast_s = max(0.0, now - self._coasting_start_ts)
                    self.last_coasting_s = coast_s
                    coast_thresh = 0.32 if str(focus_goal or '').lower() == 'coasting' else 0.48
                    if coast_s >= coast_thresh and now - self.last_audio_emit_time >= 1.4:
                        self._coasting_start_ts = None
                        self.last_audio_emit_time = now
                        mid_zone = dist_to_apex < 45.0
                        return {
                            "type": "COASTING_GAP",
                            "cue": "Trail brake smoothly to apex." if mid_zone else "No coasting — brake earlier or stay on gas.",
                            "detail": (
                                f"Coasted {coast_s * 1000:.0f} ms off both pedals "
                                + ("mid-corner before apex." if mid_zone else "before braking.")
                            ),
                            "metric": coast_s,
                        }
                else:
                    self._coasting_start_ts = None
                    if frame.brake_pressure >= 0.05:
                        self.last_coasting_s = 0.0
            else:
                self._coasting_start_ts = None

        return None


def evaluate_corner_pedal_shape(rows: List, steer_scale: float = 1.0) -> Dict:
    """Analyze a corner's telemetry window for load-cell shark-fin shape, coasting, ABS, sawing & FFB clipping."""
    if not rows or len(rows) < 3:
        return {
            'peak_brake_pct': 0.0,
            'coasting_ms': 0,
            'pre_brake_coast_ms': 0,
            'mid_corner_coast_ms': 0,
            'abs_pct': 0.0,
            'attack_score': 80,
            'trail_brake_score': 80,
            'steer_sawing': 0.0,
            'ffb_clip_pct': 0.0,
            'brake_shape': 'LIGHT',
        }

    def _gf(r, key, default=0.0):
        val = r.get(key, default) if isinstance(r, dict) else getattr(r, key, default)
        return float(val or 0.0)

    brakes = [_clamp(_gf(r, 'brake', 0.0), 0.0, 1.0) for r in rows]
    throttles = [_clamp(_gf(r, 'throttle', 0.0), 0.0, 1.0) for r in rows]
    speeds = [_gf(r, 'speed', 0.0) for r in rows]
    abs_vals = [_gf(r, 'abs_active', 0.0) for r in rows]
    slips = [max(abs(_gf(r, 'slip_f', 0.0)), abs(_gf(r, 'slip_r', 0.0)), abs(_gf(r, 'slip', 0.0))) for r in rows]
    ff_vals = [_gf(r, 'final_ff', 0.0) for r in rows]
    steers = []
    for r in rows:
        st = _gf(r, 'steer', 0.0)
        steers.append(st * (90.0 * steer_scale) if abs(st) <= 1.0 else st)

    # Estimate sample dt timestamps
    ts_list = [_gf(r, 'ts', 0.0) for r in rows]
    dts = []
    for i in range(len(rows)):
        if i == 0:
            dt = (ts_list[1] - ts_list[0]) if len(rows) > 1 else 0.016
        else:
            dt = ts_list[i] - ts_list[i - 1]
        if dt <= 0.0005 or dt > 0.5:
            dt = 0.0167
        dts.append(dt)
    total_dur = max(0.05, sum(dts))

    peak_brk = max(brakes)
    peak_brake_pct = round(peak_brk * 100.0, 1)

    # Coasting dead-zone: measure pre-brake & entry coasting off both pedals before exit throttle pickup
    peak_idx_raw = brakes.index(peak_brk) if peak_brk >= 0.15 else len(rows) - 1
    if peak_brk >= 0.15:
        # Ignore tail bleed from a previous corner if driver immediately returns to gas >35% before braking again
        first_brk_idx = peak_idx_raw
        for i, b in enumerate(brakes[:peak_idx_raw + 1]):
            if b >= 0.10:
                if i == 0 and i + 2 < len(throttles) and any(throttles[k] > 0.35 and brakes[k] < 0.05 for k in range(1, peak_idx_raw)):
                    continue
                first_brk_idx = i
                break
    else:
        first_brk_idx = 0
    coast_s = 0.0
    pre_coast_s = 0.0
    for i_c, (b, th, spd, dt) in enumerate(zip(brakes, throttles, speeds, dts)):
        if i_c > peak_idx_raw and b < 0.05 and th > 0.30:
            break
        if spd > 22.0 and b < 0.05 and th < 0.05:
            coast_s += dt
            if peak_brk >= 0.15 and i_c < first_brk_idx:
                pre_coast_s += dt
    coasting_ms = int(round(coast_s * 1000.0))
    pre_brake_coast_ms = int(round(pre_coast_s * 1000.0))
    mid_corner_coast_ms = max(0, coasting_ms - pre_brake_coast_ms)

    # ABS saturation % (detect AC1 static ABS setting e.g. constant 0.12 on unbraked rows vs live intervention)
    nz_abs = [v for v in abs_vals if v > 0.005]
    is_static_abs = (
        len(nz_abs) >= 4
        and all(v < 0.5 for v in nz_abs)
        and any(b < 0.02 and av > 0.005 for b, av in zip(brakes, abs_vals))
    )
    brk_indices = [i for i, b in enumerate(brakes) if b > 0.12]
    abs_pct = 0.0
    if brk_indices:
        if is_static_abs:
            abs_hits = sum(1 for i in brk_indices if abs_vals[i] > 0.005 and brakes[i] > 0.20 and slips[i] >= 0.85)
        else:
            abs_hits = sum(1 for i in brk_indices if abs_vals[i] > 0.05)
        abs_pct = round(100.0 * abs_hits / len(brk_indices), 1)

    # FFB Clipping % (active driving > 30 km/h)
    drv_ff = [abs(ff) for ff, spd in zip(ff_vals, speeds) if spd > 30.0]
    ffb_clip_pct = round(100.0 * sum(1 for v in drv_ff if v >= 0.96) / len(drv_ff), 1) if drv_ff else 0.0

    # Steering sawing (sign reversals of dSteer/dt while steering > 6 deg)
    reversals = 0
    prev_ds = 0.0
    for i in range(1, len(steers)):
        ds = steers[i] - steers[i - 1]
        if abs(steers[i]) > 6.0 and abs(ds) > 0.45:
            if prev_ds != 0.0 and (ds * prev_ds) < 0.0:
                reversals += 1
            prev_ds = ds
    steer_sawing = round(reversals / total_dur, 2)

    # Brake Attack & Trail-Brake Shape Scoring
    if peak_brk < 0.15:
        return {
            'peak_brake_pct': peak_brake_pct,
            'coasting_ms': coasting_ms,
            'pre_brake_coast_ms': pre_brake_coast_ms,
            'mid_corner_coast_ms': mid_corner_coast_ms,
            'abs_pct': abs_pct,
            'attack_score': 85,
            'trail_brake_score': 85,
            'steer_sawing': steer_sawing,
            'ffb_clip_pct': ffb_clip_pct,
            'brake_shape': 'COAST-GAP' if coasting_ms > 450 else 'LIGHT',
        }

    # Separate initial threshold plateau entry (attack) from plateau exit (trail-off) so smooth threshold plateaus aren't flagged as CLIFF-DUMP
    rise_peak_idx = next((i for i, b in enumerate(brakes) if b >= 0.88 * peak_brk), brakes.index(peak_brk))
    release_peak_idx = brakes.index(peak_brk)
    for i in range(rise_peak_idx, len(brakes)):
        if brakes[i] >= 0.85 * peak_brk:
            release_peak_idx = i
        elif brakes[i] < 0.72 * peak_brk:
            break
    # Find onset (>= 10% of peak)
    onset_idx = rise_peak_idx
    for i in range(rise_peak_idx, -1, -1):
        if brakes[i] >= 0.10 * peak_brk:
            onset_idx = i
        else:
            break
    rise_t = max(0.016, sum(dts[onset_idx:rise_peak_idx + 1]))
    # Optimal attack builds to peak within <= 0.22s; slow > 0.55s scores lower
    if rise_t <= 0.22:
        attack_score = 98
    else:
        attack_score = int(round(_clamp(100.0 - (rise_t - 0.22) * 120.0, 25.0, 98.0)))

    # Trail-off analysis from release_peak_idx until brake < 0.05
    end_idx = release_peak_idx
    for i in range(release_peak_idx, len(brakes)):
        if brakes[i] >= 0.05:
            end_idx = i
        else:
            break
    trail_seg = brakes[release_peak_idx:end_idx + 1]
    trail_t = sum(dts[release_peak_idx:end_idx + 1])

    # Detect double-pump / stair-step rises during release and sudden cliff-dumps
    re_pumps = 0
    max_drop_rate = 0.0
    for k in range(1, len(trail_seg)):
        diff = trail_seg[k] - trail_seg[k - 1]
        if diff > 0.08:
            re_pumps += 1
        dt_k = dts[release_peak_idx + k]
        rate = diff / max(0.008, dt_k)
        if rate < max_drop_rate:
            max_drop_rate = rate

    trail_score = 92.0
    if trail_t < 0.14 and peak_brk > 0.45:
        # Very short release = cliff dump
        trail_score -= 32.0
    if max_drop_rate < -4.5:
        trail_score -= min(28.0, (abs(max_drop_rate) - 4.5) * 6.0)
    if re_pumps > 0:
        trail_score -= min(30.0, re_pumps * 14.0)
    if abs_pct > 45.0:
        trail_score -= min(22.0, (abs_pct - 45.0) * 0.45)
    if coasting_ms > 350:
        trail_score -= min(18.0, (coasting_ms - 350) * 0.03)
    trail_brake_score = int(round(_clamp(trail_score, 20.0, 100.0)))

    # Classify shape
    if abs_pct > 50.0:
        shape = 'ABS-MASH'
    elif re_pumps >= 1:
        shape = 'STAIR-STEP'
    elif (trail_t < 0.14 or max_drop_rate < -5.2) and peak_brk > 0.45:
        shape = 'CLIFF-DUMP'
    elif coasting_ms > 450:
        shape = 'COAST-GAP'
    else:
        shape = 'SHARK-FIN'

    return {
        'peak_brake_pct': peak_brake_pct,
        'coasting_ms': coasting_ms,
        'pre_brake_coast_ms': pre_brake_coast_ms,
        'mid_corner_coast_ms': mid_corner_coast_ms,
        'abs_pct': abs_pct,
        'attack_score': attack_score,
        'trail_brake_score': trail_brake_score,
        'steer_sawing': steer_sawing,
        'ffb_clip_pct': ffb_clip_pct,
        'brake_shape': shape,
    }
