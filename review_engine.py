import json
import math
import os
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from coach_engine import TrackModel, circular, _is_amp_track
from enhanced_coaching_engine import evaluate_corner_pedal_shape

_TRACKS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tracks')
_KMH_TO_MPH = 0.621371


def _spd_val(kmh: float, speed_unit: str = 'mph') -> float:
    v = float(kmh or 0.0)
    return v * _KMH_TO_MPH if str(speed_unit or 'mph').lower() != 'kmh' else v


def _spd_lbl(speed_unit: str = 'mph') -> str:
    return 'km/h' if str(speed_unit or 'mph').lower() == 'kmh' else 'MPH'


@dataclass
class CornerReview:
    number: int
    progress: float
    direction: str
    target_speed: float
    min_speed: float
    speed_delta: float
    brake_start_m: float
    line_error_m: float
    exit_throttle: float
    lesson: str
    ref_brake_start_m: float = 0.0
    time_loss_est: float = 0.0
    impact_score: float = 0.0
    strategy: str = 'BALANCED'
    hazard_warning: str = ''
    brake_delta_m: float = 0.0
    skill_score: int = 80
    sub_scores: Dict[str, int] = field(default_factory=dict)
    brake_shape: str = 'SHARK-FIN'
    coasting_ms: int = 0
    peak_brake_pct: float = 0.0
    abs_pct: float = 0.0
    steer_sawing: float = 0.0
    ffb_clip_pct: float = 0.0
    pre_brake_coast_ms: int = 0
    mid_corner_coast_ms: int = 0
    off_track_samples: int = 0
    ideal_apex_type: str = 'GEOMETRIC APEX'
    ideal_apex_side: str = ''
    ideal_apex_offset_m: float = 0.0
    ideal_apex_progress: float = 0.0
    apex_timing_m: float = 0.0
    apex_miss_m: float = 0.0
    ideal_apex_note: str = ''


def _norm_track_key(model) -> Tuple[str, str, str]:
    track = (getattr(model, 'track', '') or '').strip()
    layout = (getattr(model, 'layout', '') or '').strip()
    if layout.lower() in ('', 'default', 'none', 'nil'):
        layout = ''
    tkey = getattr(model, 'track_key', '') or (f'{track}__{layout}' if layout else track)
    return track, layout, tkey


def load_track_pack(track_id: str, layout_id: str = '') -> Dict:
    """Load optional JSON track pack from tracks/<track_key>.json or tracks/<track_id>.json."""
    if not track_id or not os.path.isdir(_TRACKS_DIR):
        return {}
    lay = '' if (layout_id or '').strip().lower() in ('', 'default', 'none', 'nil') else layout_id.strip()
    candidates = []
    if lay:
        candidates.append(os.path.join(_TRACKS_DIR, f'{track_id}__{lay}.json'))
    candidates.append(os.path.join(_TRACKS_DIR, f'{track_id}.json'))
    for path in candidates:
        if os.path.isfile(path):
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return {}


def _is_closed_model(model) -> bool:
    return bool(getattr(model, 'is_closed', True))


def _forward_dist_m(p_from: float, p_to: float, length_m: float, is_closed: bool) -> float:
    if is_closed:
        return ((p_to - p_from) % 1.0) * length_m
    d = (p_to - p_from) * length_m
    return d if d >= 0.0 else float('inf')


def _corner_neighbor_gaps_m(model) -> List[Tuple[float, float]]:
    """Return (prev_gap_m, next_gap_m) between adjacent corner apexes in meters."""
    corners = getattr(model, 'corners', None) or []
    n = len(corners)
    L = max(50.0, float(getattr(model, 'length', 0.0) or 1000.0))
    is_closed = _is_closed_model(model)
    if n <= 1:
        half = min(250.0, L * 0.48)
        return [(half, half)] * n
    gaps = []
    for i, c in enumerate(corners):
        if i > 0:
            prev_gap = _forward_dist_m(corners[i - 1].apex, c.apex, L, is_closed)
        elif is_closed:
            prev_gap = _forward_dist_m(corners[-1].apex, c.apex, L, True)
        else:
            prev_gap = max(10.0, c.apex * L)

        if i + 1 < n:
            next_gap = _forward_dist_m(c.apex, corners[i + 1].apex, L, is_closed)
        elif is_closed:
            next_gap = _forward_dist_m(c.apex, corners[0].apex, L, True)
        else:
            next_gap = max(10.0, (1.0 - c.apex) * L)

        gaps.append((max(6.0, prev_gap), max(6.0, next_gap)))
    return gaps


def _index_rows(rows, is_closed: bool):
    if not rows:
        return [], []
    items = []
    for r in rows:
        p = float(getattr(r, 'progress', 0.0) or 0.0)
        if is_closed:
            p = p % 1.0
        items.append((p, r))
    items.sort(key=lambda it: it[0])
    ps = [it[0] for it in items]
    rs = [it[1] for it in items]
    return ps, rs


def _slice_meter_window(ps: List[float], rs: List, center_p: float, before_m: float, after_m: float,
                        length_m: float, is_closed: bool) -> List:
    if not ps:
        return []
    if is_closed and (before_m + after_m) >= length_m * 0.99:
        return list(rs)
    before_p = max(0.0, before_m / length_m)
    after_p = max(0.0, after_m / length_m)
    cp = (center_p % 1.0) if is_closed else center_p
    a = cp - before_p
    b = cp + after_p
    if not is_closed:
        lo = bisect_left(ps, max(0.0, a))
        hi = bisect_right(ps, min(1.0, b))
        return rs[lo:hi]
    if a >= 0.0 and b <= 1.0:
        return rs[bisect_left(ps, a):bisect_right(ps, b)]
    if a < 0.0:
        lo = bisect_left(ps, a % 1.0)
        hi = bisect_right(ps, min(1.0, b))
        return rs[lo:] + rs[:hi]
    lo = bisect_left(ps, max(0.0, a))
    hi = bisect_right(ps, b % 1.0)
    return rs[lo:] + rs[:hi]


def _corner_span_m(c, length_m: float, is_closed: bool) -> float:
    entry = getattr(c, 'entry', None)
    exit_p = getattr(c, 'exit', None)
    if entry is not None and exit_p is not None:
        span = _forward_dist_m(entry, exit_p, length_m, is_closed)
        if 5.0 <= span <= length_m * 0.6:
            return span
    return max(20.0, min(120.0, length_m * 0.025))


def _corner_target_speed(c, model, ref_win=None, car_profile=None) -> float:
    if ref_win:
        vals = sorted(r.speed for r in ref_win if getattr(r, 'speed', 0.0) > 10.0)
        if vals:
            return max(18.0, vals[max(0, int(len(vals) * 0.15))])
    prof = car_profile or getattr(model, 'car_profile', None)
    if hasattr(model, 'target_speed_at'):
        try:
            spd = model.target_speed_at(c.apex, car_profile=prof)
            if spd and spd > 10.0:
                return float(spd)
        except Exception:
            pass
    tgt_attr = getattr(c, 'target_speed', None)
    if tgt_attr and tgt_attr > 10.0:
        return float(tgt_attr)
    rad = getattr(c, 'radius', None) or getattr(c, 'min_radius_m', None)
    if rad and rad > 2.0:
        max_g = float(getattr(prof, 'max_g', 1.25) or 1.25)
        return min(260.0, max(18.0, math.sqrt(rad * max_g * 9.81) * 3.6))
    return {'fast': 105.0, 'medium': 82.0, 'hard': 62.0}.get(getattr(c, 'severity', 'medium'), 80.0)


def _target_speed(c, ref):
    vals = [r.speed for r in ref if circular(r.progress, c.apex) < 0.018 and r.speed > 10]
    return max(20., sorted(vals)[max(0, int(len(vals) * .15))]) if vals else {'fast': 105., 'medium': 82., 'hard': 62.}.get(c.severity, 80.)


def _extract_brake_start_m(approach_rows, apex_p: float, length_m: float, is_closed: bool) -> float:
    """Measure furthest brake onset in approach leading to corner, filtering separate earlier zones."""
    if not approach_rows:
        return 0.0
    pairs = []
    for r in approach_rows:
        rp = float(getattr(r, 'progress', 0.0) or 0.0)
        d = _forward_dist_m(rp, apex_p, length_m, is_closed)
        if 0.0 < d < float('inf'):
            pairs.append((d, r))
    if not pairs:
        return 0.0
    pairs.sort(key=lambda item: item[0])  # Closest to apex first

    brake_start = 0.0
    full_throttle_run_m = 0.0
    unbraked_throttle_m = 0.0
    last_d = 0.0
    saw_braking = False
    for d, r in pairs:
        br = float(getattr(r, 'brake', 0.0) or 0.0)
        thr = float(getattr(r, 'throttle', 0.0) or 0.0)
        if br > 0.08:
            brake_start = d
            saw_braking = True
            full_throttle_run_m = 0.0
            unbraked_throttle_m = 0.0
        elif saw_braking and thr > 0.65 and br < 0.03:
            full_throttle_run_m += max(0.0, d - last_d)
            if full_throttle_run_m > 25.0:
                break
        elif not saw_braking and thr > 0.65 and br < 0.03:
            unbraked_throttle_m += max(0.0, d - last_d)
            if unbraked_throttle_m > 32.0 and d > 45.0:
                break
        elif thr <= 0.65:
            full_throttle_run_m = 0.0
            unbraked_throttle_m = 0.0
        last_d = d
    return brake_start


def _corner_elevation_features(model, c, length_m: float, is_closed: bool) -> Dict[str, float]:
    """Inspect 3D spline elevation / grade around corner entry, apex, and exit."""
    feats = {'entry_grade': 0.0, 'apex_grade': 0.0, 'exit_grade': 0.0, 'crest': 0.0, 'dip': 0.0}
    step_p = min(0.15, 35.0 / max(50.0, length_m))
    p_pre = (c.apex - step_p) % 1.0 if is_closed else max(0.0, c.apex - step_p)
    p_post = (c.apex + step_p) % 1.0 if is_closed else min(1.0, c.apex + step_p)

    if hasattr(model, 'grade_at'):
        try:
            g_pre = float(model.grade_at(p_pre) or 0.0)
            g_apx = float(model.grade_at(c.apex) or 0.0)
            g_post = float(model.grade_at(p_post) or 0.0)
            feats['entry_grade'] = g_pre
            feats['apex_grade'] = g_apx
            feats['exit_grade'] = g_post
            feats['crest'] = max(0.0, g_pre - g_post)
            feats['dip'] = max(0.0, g_post - g_pre)
            return feats
        except Exception:
            pass

    pts = getattr(model, 'points', None) or getattr(model, 'pts', None)
    if pts and len(pts) >= 12 and len(pts[0]) >= 3:
        n = len(pts)

        def _y_at(p):
            idx = int(((p % 1.0) if is_closed else max(0.0, min(1.0, p))) * (n - 1)) % n
            return float(pts[idx][1])

        try:
            ds = max(10.0, step_p * length_m)
            y_pre = _y_at(p_pre)
            y_apx = _y_at(c.apex)
            y_post = _y_at(p_post)
            g_pre = (y_apx - y_pre) / ds
            g_post = (y_post - y_apx) / ds
            feats['entry_grade'] = g_pre
            feats['apex_grade'] = 0.5 * (g_pre + g_post)
            feats['exit_grade'] = g_post
            feats['crest'] = max(0.0, g_pre - g_post)
            feats['dip'] = max(0.0, g_post - g_pre)
        except Exception:
            pass
    return feats


def _corner_hazard(c, model, idx: int, gaps: List[Tuple[float, float]], elev: Dict[str, float],
                   track_pack: Optional[Dict] = None) -> str:
    if track_pack:
        pack_haz = track_pack.get('hazards') or {}
        h = pack_haz.get(str(c.number)) or pack_haz.get(c.number)
        if h:
            return str(h)

    tname = getattr(model, 'track', '') or ''
    if _is_amp_track(tname):
        amp_hazards = {
            1: 'Uphill compression creates heavy braking grip — do not overslow.',
            4: 'Banked Carousel bowl — premature throttle causes severe understeer off the banking.',
            6: 'CRITICAL HAZARD: Blind uphill crest unloads rear suspension — high snap-spin risk on power.',
            10: 'Blind crest — front tires lighten at apex; wait for grip before full power.',
            11: 'Steep downhill braking zone — high risk of front tire lockup.',
            16: 'Launch onto main front straight — never sacrifice exit speed here.'
        }
        if c.number in amp_hazards:
            return amp_hazards[c.number]

    # Universal 3D spline elevation / curvature / complex hazards
    if elev['crest'] > 0.065 and elev['entry_grade'] > 0.025:
        return 'Crest unloads suspension over apex — wait for grip to settle before full throttle.'
    if elev['entry_grade'] < -0.055 and getattr(c, 'severity', '') == 'hard':
        return 'Steep downhill braking zone — longer stopping distance and front lockup risk.'
    if elev['entry_grade'] > 0.055 and getattr(c, 'severity', '') in ('hard', 'medium'):
        return 'Uphill compression braking zone — extra mechanical grip lets you brake deeper.'
    if elev['dip'] > 0.065:
        return 'Compression dip at apex — progressive steering and throttle through bottoming load.'

    corners = getattr(model, 'corners', None) or []
    prev_gap, next_gap = gaps[idx] if idx < len(gaps) else (999.0, 999.0)
    if idx + 1 < len(corners) and next_gap < 75.0 and corners[idx + 1].direction != c.direction:
        return f'Quick chicane transition to Turn {corners[idx + 1].number} ({next_gap:.0f}m) — prioritize exit position.'

    strat = getattr(c, 'strategy', 'BALANCED')
    if getattr(c, 'severity', '') == 'hard':
        return 'Heavy straight-line braking zone.'
    if strat == 'EXIT_PRIORITY':
        return 'Crucial exit corner onto long straightaway.'
    if strat == 'SACRIFICE':
        return 'Sacrifice exit to set up following corner.'
    return ''


def _compute_ideal_apex_analysis(c, model, stu_win, ref_win, L: float, is_closed: bool, span_m: float, line_err_fallback: float) -> Dict:
    """Compute ideal inside-curb apex type/offset and measure driver apex timing & lateral miss."""
    strat = str(getattr(c, 'strategy', 'BALANCED') or 'BALANCED').upper()
    direction = str(getattr(c, 'direction', '') or '').lower()
    side_lbl = 'inside left curb' if direction == 'left' else ('inside right curb' if direction == 'right' else 'inside curb')
    if strat in ('EXIT_PRIORITY', 'LATE APEX', 'LATE_APEX'):
        apex_type = 'LATE APEX'
        ideal_off_m = round(max(5.0, min(14.0, span_m * 0.14)), 1)
        why = f"a late apex on the {side_lbl} (+{ideal_off_m:.0f}m past midpoint) to straighten your exit onto the straight"
    elif strat in ('SACRIFICE', 'EARLY APEX', 'EARLY_APEX'):
        apex_type = 'EARLY APEX'
        ideal_off_m = -round(max(3.0, min(8.0, span_m * 0.10)), 1)
        why = f"an early setup apex on the {side_lbl} ({ideal_off_m:.0f}m) to open your entry for the next turn"
    else:
        apex_type = 'GEOMETRIC APEX'
        ideal_off_m = 0.0
        why = f"a geometric apex right on the {side_lbl} at mid-corner"

    raw_p = float(getattr(c, 'apex', getattr(c, 'progress', 0.0)) or 0.0) + (ideal_off_m / max(100.0, L))
    ideal_p = (raw_p % 1.0) if is_closed else max(0.0, min(1.0, raw_p))

    def _signed_fwd_m(p_from: float, p_to: float) -> float:
        if is_closed:
            dp = ((p_to - p_from + 0.5) % 1.0) - 0.5
        else:
            dp = p_to - p_from
        return dp * L

    pts = getattr(model, 'points', None) or []
    sides = getattr(model, 'sides', None) or []
    ideal_xz = None
    if pts and len(pts) >= 6:
        n_pts = len(pts)
        idx = int(round(ideal_p * (n_pts - 1)))
        idx = max(0, min(n_pts - 1, idx))
        prev_i = (idx - 1) % n_pts if is_closed else max(0, idx - 1)
        next_i = (idx + 1) % n_pts if is_closed else min(n_pts - 1, idx + 1)
        p0, pc, p2 = pts[prev_i], pts[idx], pts[next_i]
        cx = float(pc[0])
        cz = float(pc[2]) if len(pc) >= 3 else float(pc[1])
        fx = float(p2[0]) - float(p0[0])
        fz = (float(p2[2]) if len(p2) >= 3 else float(p2[1])) - (float(p0[2]) if len(p0) >= 3 else float(p0[1]))
        fl = math.hypot(fx, fz) or 1.0
        fx /= fl
        fz /= fl
        rx, rz = -fz, fx
        if len(sides) == n_pts:
            lw = max(3.5, min(14.0, float(sides[idx][0])))
            rw = max(3.5, min(14.0, float(sides[idx][1])))
        else:
            lw, rw = 6.0, 6.0
        if direction == 'left':
            ix, iz = cx - rx * (lw * 0.78), cz - rz * (lw * 0.78)
        elif direction == 'right':
            ix, iz = cx + rx * (rw * 0.78), cz + rz * (rw * 0.78)
        else:
            ix, iz = cx, cz
        ideal_xz = (ix, iz)

    if ref_win:
        ref_xyz = [
            r for r in ref_win
            if abs(float(getattr(r, 'x', 0.0) or 0.0)) > 1e-3 or abs(float(getattr(r, 'z', 0.0) or 0.0)) > 1e-3
        ]
        if ref_xyz and ideal_xz is not None:
            best_r = min(ref_xyz, key=lambda r: math.hypot(float(r.x) - ideal_xz[0], float(r.z) - ideal_xz[1]))
            ideal_xz = (float(best_r.x), float(best_r.z))
            ideal_p = float(getattr(best_r, 'progress', ideal_p) or ideal_p)

    apex_miss_m = round(max(0.0, float(line_err_fallback or 0.0)), 1)
    apex_timing_m = 0.0
    if stu_win:
        stu_xyz = [
            r for r in stu_win
            if abs(float(getattr(r, 'x', 0.0) or 0.0)) > 1e-3 or abs(float(getattr(r, 'z', 0.0) or 0.0)) > 1e-3
        ]
        if stu_xyz and ideal_xz is not None:
            best_s = min(stu_xyz, key=lambda r: math.hypot(float(r.x) - ideal_xz[0], float(r.z) - ideal_xz[1]))
            raw_miss = math.hypot(float(best_s.x) - ideal_xz[0], float(best_s.z) - ideal_xz[1])
            if raw_miss <= 25.0:
                apex_miss_m = round(raw_miss, 1)
                apex_timing_m = round(_signed_fwd_m(ideal_p, float(getattr(best_s, 'progress', ideal_p) or ideal_p)), 1)
            else:
                min_s = min(stu_win, key=lambda r: float(getattr(r, 'speed', 999.0) or 999.0))
                apex_timing_m = round(_signed_fwd_m(ideal_p, float(getattr(min_s, 'progress', ideal_p) or ideal_p)), 1)
        else:
            min_s = min(stu_win, key=lambda r: float(getattr(r, 'speed', 999.0) or 999.0))
            apex_timing_m = round(_signed_fwd_m(ideal_p, float(getattr(min_s, 'progress', ideal_p) or ideal_p)), 1)

    apex_timing_m = round(max(-40.0, min(40.0, apex_timing_m)), 1)

    if apex_miss_m <= 1.2 and abs(apex_timing_m) <= 5.0:
        exec_note = f"Great clip — within {apex_miss_m:.1f}m of the ideal curb point."
    elif apex_timing_m < -5.0 and apex_miss_m > 1.2:
        exec_note = f"You turned in {abs(apex_timing_m):.0f}m early and washed {apex_miss_m:.1f}m wide of the curb — wait longer before turning in."
    elif apex_timing_m < -5.0:
        exec_note = f"You reached the inside {abs(apex_timing_m):.0f}m early — delay turn-in slightly to protect exit speed."
    elif apex_timing_m > 5.0 and apex_miss_m > 1.2:
        exec_note = f"You apexed {apex_timing_m:.0f}m late and {apex_miss_m:.1f}m wide — commit to rotation slightly earlier."
    elif apex_miss_m > 1.2:
        exec_note = f"You missed the ideal curb by {apex_miss_m:.1f}m wide — trail brake deeper to pull the nose to the inside paint."
    else:
        exec_note = f"Reached the inside {abs(apex_timing_m):.0f}m {'late' if apex_timing_m > 0 else 'early'} ({apex_miss_m:.1f}m from curb)."

    return {
        'ideal_apex_type': apex_type,
        'ideal_apex_side': side_lbl,
        'ideal_apex_offset_m': ideal_off_m,
        'ideal_apex_progress': round(ideal_p, 5),
        'apex_timing_m': apex_timing_m,
        'apex_miss_m': apex_miss_m,
        'ideal_apex_note': f"Ideal apex is {why}. {exec_note}",
    }


def analyze_with_unit(student, model, reference=None, speed_unit: str = 'mph'):
    if not student or not model or not getattr(model, 'ready', False):
        return []
    corners = getattr(model, 'corners', None) or []
    if not corners:
        return []

    L = max(50.0, float(getattr(model, 'length', 0.0) or 1000.0))
    is_closed = _is_closed_model(model)
    gaps = _corner_neighbor_gaps_m(model)
    stu_ps, stu_rs = _index_rows(student, is_closed)
    ref_ps, ref_rs = _index_rows(reference, is_closed) if reference else ([], [])
    track_id, layout_id, _ = _norm_track_key(model)
    track_pack = load_track_pack(track_id, layout_id)
    car_profile = getattr(model, 'car_profile', None)

    out = []
    for idx, c in enumerate(corners):
        prev_gap_m, next_gap_m = gaps[idx]
        span_m = _corner_span_m(c, L, is_closed)
        apex_half_m = min(35.0, max(4.0, span_m * 0.45), max(3.5, 0.48 * min(prev_gap_m, next_gap_m)))
        win = _slice_meter_window(stu_ps, stu_rs, c.apex, apex_half_m, apex_half_m, L, is_closed)
        if not win:
            continue

        ref_win = _slice_meter_window(ref_ps, ref_rs, c.apex, apex_half_m, apex_half_m, L, is_closed) if ref_ps else None
        tgt = _corner_target_speed(c, model, ref_win=ref_win, car_profile=car_profile)
        mn = min(r.speed for r in win)

        prev_c = corners[(idx - 1) % len(corners)] if (len(corners) > 1 and (is_closed or idx > 0)) else None
        prev_exit_to_apex_m = _forward_dist_m(getattr(prev_c, 'exit', prev_c.apex), c.apex, L, is_closed) if prev_c is not None else 999.0
        max_clean_pre_m = max(18.0, prev_exit_to_apex_m - 2.0) if (prev_c is not None and 5.0 < prev_exit_to_apex_m < L * 0.5) else 220.0
        approach_m = min(220.0, max_clean_pre_m, max(28.0, prev_gap_m * 0.85))
        approach = _slice_meter_window(stu_ps, stu_rs, c.apex, approach_m, 0.0, L, is_closed)
        brake_start = _extract_brake_start_m(approach, c.apex, L, is_closed)

        ref_brake_start = 0.0
        if ref_ps:
            ref_approach = _slice_meter_window(ref_ps, ref_rs, c.apex, approach_m, 0.0, L, is_closed)
            ref_brake_start = _extract_brake_start_m(ref_approach, c.apex, L, is_closed)

        line_vals = []
        line_step = max(1, len(win) // 240) if len(win) > 240 else 1
        for r in win[::line_step]:
            try:
                line_vals.append(model.signed_line_error(r.x, r.z, r.progress)[1])
            except Exception:
                pass
        line = max(line_vals) if line_vals else 0.0

        exit_m = min(50.0, max(12.0, next_gap_m * 0.55))
        exits_raw = _slice_meter_window(stu_ps, stu_rs, c.apex, 0.0, exit_m, L, is_closed)
        exits = [
            r for r in exits_raw
            if 0.0 < _forward_dist_m(c.apex, float(getattr(r, 'progress', 0.0) or 0.0), L, is_closed) <= exit_m
            and getattr(r, 'brake', 0.0) < 0.1
        ]
        throttle = sum(r.throttle for r in exits) / len(exits) if exits else 0.0
        delta = tgt - mn
        off_track_apex = any(int(getattr(r, 'tyres', 0) or 0) >= 3 for r in win)
        if (
            reference is None
            and not off_track_apex
            and getattr(c, 'min_radius_m', 0.0) >= 95.0
            and brake_start <= 0.0
            and throttle >= 0.75
            and line <= 2.5
            and delta < -8.0
        ):
            tgt = max(tgt, mn)
            delta = 0.0

        # True distance-synced time loss across corner entry, apex, and exit
        seg_pre_m = min(140.0, max_clean_pre_m, max(24.0, prev_gap_m * 0.70))
        seg_post_m = min(280.0, max(35.0, next_gap_m * 0.75))
        seg_win = _slice_meter_window(stu_ps, stu_rs, c.apex, seg_pre_m, seg_post_m if reference is not None else min(80.0, seg_post_m), L, is_closed)
        cp_obj = car_profile or getattr(model, 'car_profile', None)
        st_lock = float(getattr(cp_obj, 'steer_lock_deg', 90.0) or 90.0)
        steer_sc = max(1.0, st_lock / 90.0)
        pedal_stats = evaluate_corner_pedal_shape(
            _slice_meter_window(stu_ps, stu_rs, c.apex, seg_pre_m, min(25.0, seg_post_m), L, is_closed),
            steer_scale=steer_sc,
        )

        corner_arc_m = max(20.0, min(160.0, span_m if span_m > 5.0 else min(prev_gap_m, next_gap_m) * 0.6))
        dt_synced = 0.0
        has_synced = False
        if len(seg_win) >= 4:
            def _row_p(r):
                pv = float(getattr(r, 'progress', 0.0) or 0.0)
                return (pv % 1.0) if is_closed else pv

            for k_w in range(1, len(seg_win)):
                p0_w = _row_p(seg_win[k_w - 1])
                p1_w = _row_p(seg_win[k_w])
                ds_m = _forward_dist_m(p0_w, p1_w, L, is_closed)
                if not (0.2 <= ds_m <= 60.0):
                    continue
                v_s_kmh = max(12.0, float(getattr(seg_win[k_w], 'speed', 0.0) or 0.0))
                v_r_kmh = 0.0
                if ref_ps:
                    idx_r = bisect_left(ref_ps, p1_w)
                    if idx_r >= len(ref_rs):
                        idx_r = len(ref_rs) - 1
                    elif idx_r > 0 and abs(ref_ps[idx_r - 1] - p1_w) < abs(ref_ps[idx_r] - p1_w):
                        idx_r -= 1
                    v_r_kmh = float(getattr(ref_rs[idx_r], 'speed', 0.0) or 0.0)
                elif hasattr(model, 'target_speed_at'):
                    try:
                        v_r_kmh = float(model.target_speed_at(p1_w, car_profile=cp_obj) or 0.0)
                    except Exception:
                        v_r_kmh = 0.0
                if v_r_kmh > 15.0:
                    has_synced = True
                    dt_step = (ds_m / (v_s_kmh / 3.6)) - (ds_m / (v_r_kmh / 3.6))
                    dt_synced += dt_step if reference is not None else max(0.0, dt_step)

        if has_synced:
            time_loss_est = round(max(0.0, dt_synced), 2)
        else:
            v_tgt = max(5.0, tgt) / 3.6
            v_stu = max(5.0, mn) / 3.6
            dt_speed = max(0.0, (corner_arc_m / v_stu) - (corner_arc_m / v_tgt)) if delta > 0 else 0.0
            dt_brake = 0.0
            if ref_brake_start > 0 and (brake_start - ref_brake_start) > 12.0:
                dt_brake = (brake_start - ref_brake_start) * 0.012
            dt_line = max(0.0, (line - 1.2) * 0.035) if line > 1.2 else 0.0
            time_loss_est = round(dt_speed + dt_brake + dt_line, 2)

        coast_ms = int(pedal_stats['coasting_ms'])
        pre_coast_ms = int(pedal_stats.get('pre_brake_coast_ms', coast_ms))
        mid_coast_ms = int(pedal_stats.get('mid_corner_coast_ms', max(0, coast_ms - pre_coast_ms)))
        off_win = _slice_meter_window(stu_ps, stu_rs, c.apex, min(65.0, seg_pre_m), min(45.0, seg_post_m, max(12.0, next_gap_m * 0.48)), L, is_closed)
        off_track_samples = sum(1 for r in off_win if int(getattr(r, 'tyres', 0) or 0) >= 3)
        if off_track_samples >= 4:
            time_loss_est = round(max(time_loss_est, 0.35 + min(1.5, off_track_samples * 0.01)), 2)
        elif reference is None and delta < -8.0 and (line > 1.8 or throttle < 0.35):
            exit_compromise_s = max(0.0, (line - 1.5) * 0.06) + (max(0.0, 0.55 - throttle) * 0.35 if throttle < 0.55 else 0.0)
            time_loss_est = round(max(time_loss_est, min(1.20, exit_compromise_s)), 2)
        impact_score = round(time_loss_est * 100.0 + abs(delta) * 1.5 + max(0.0, line) * 3.0 + coast_ms * 0.02 + off_track_samples * 0.8, 1)

        strat = getattr(c, 'strategy', 'BALANCED')
        brake_delta = (brake_start - ref_brake_start) if ref_brake_start > 0 else 0.0

        # 0-100 Corner Skill Score breakdown
        atk_sc = int(pedal_stats['attack_score'])
        if ref_brake_start > 0 and abs(brake_delta) > 12.0:
            atk_sc = max(20, int(atk_sc - min(35.0, abs(brake_delta) * 0.9)))
        trl_sc = int(pedal_stats['trail_brake_score'])
        cst_sc = int(round(max(15.0, min(100.0, 100.0 - coast_ms / 6.0))))
        line_sc = int(round(max(15.0, min(100.0, 100.0 - line * 22.0))))
        exit_sc = int(round(max(20.0, min(100.0, throttle * 100.0 + (10.0 if abs(delta) <= 3.0 else -min(25.0, abs(delta)))))))
        skill_score = int(round(0.20 * atk_sc + 0.20 * trl_sc + 0.20 * cst_sc + 0.20 * line_sc + 0.20 * exit_sc))
        if off_track_samples >= 4:
            skill_score = min(skill_score, 38)
        sub_scores = {
            'brake_attack': atk_sc,
            'trail_brake': trl_sc,
            'coasting': cst_sc,
            'line': line_sc,
            'exit': exit_sc,
        }

        mn_disp = _spd_val(mn, speed_unit)
        tgt_disp = _spd_val(tgt, speed_unit)
        d_disp = _spd_val(delta, speed_unit)
        u_lbl = _spd_lbl(speed_unit)

        if off_track_samples >= 4:
            spd_note = f"speed dropped to {mn_disp:.0f} {u_lbl}" if delta > 2 else f"{mn_disp:.0f} {u_lbl} through turn"
            lesson = f"Turn {c.number}: ran off track ({line:.1f}m off line, {spd_note}), costing ~{time_loss_est:.2f}s. Keep two tires inside the curbing."
        elif delta < -8 and line > 1.8:
            lesson = f"Turn {c.number}: entered +{abs(d_disp):.0f} {u_lbl} hot ({mn_disp:.0f} vs {tgt_disp:.0f} {u_lbl}) -> pushed {line:.1f}m wide & delayed throttle ({throttle*100:.0f}%), costing ~{time_loss_est:.2f}s."
        elif delta > 8:
            if pedal_stats['peak_brake_pct'] < 10.0:
                lesson = f"Turn {c.number}: overslowed to {mn_disp:.0f} {u_lbl} (target {tgt_disp:.0f} {u_lbl}, -{d_disp:.0f} {u_lbl}) after lifting early. Carry more roll speed and maintenance throttle to save ~{time_loss_est:.2f}s."
            else:
                lesson = f"Turn {c.number}: overslowed to {mn_disp:.0f} {u_lbl} (target {tgt_disp:.0f} {u_lbl}, -{d_disp:.0f} {u_lbl}; shape {pedal_stats['brake_shape']}). Release brake smoother into apex to save ~{time_loss_est:.2f}s."
        elif delta < -8:
            if line > 1.2 or time_loss_est >= 0.08:
                lesson = f"Turn {c.number}: overspeeding apex by {abs(d_disp):.0f} {u_lbl} ({mn_disp:.0f} vs {tgt_disp:.0f} {u_lbl}). Pushed wide by {line:.1f}m. Brake slightly earlier."
            else:
                lesson = f"Turn {c.number}: carried +{abs(d_disp):.0f} {u_lbl} above baseline ({mn_disp:.0f} vs {tgt_disp:.0f} {u_lbl}) on a tight {line:.1f}m line."
        elif ref_brake_start > 0 and brake_delta > 18:
            lesson = f"Turn {c.number}: braking {brake_delta:.0f}m too early ({brake_start:.0f}m vs ref {ref_brake_start:.0f}m). Carry straight-line speed deeper."
        elif ref_brake_start > 0 and brake_delta < -18:
            lesson = f"Turn {c.number}: braking {abs(brake_delta):.0f}m late ({brake_start:.0f}m vs ref {ref_brake_start:.0f}m). Missed braking zone, causing wide apex."
        elif coast_ms >= 420:
            if pre_coast_ms >= 260:
                lesson = f"Turn {c.number}: coasted {pre_coast_ms}ms off throttle before braking (total {coast_ms}ms off pedals, cost ~{time_loss_est:.2f}s). Stay on gas to your marker, then hit the brake decisively."
            else:
                mc_disp = mid_coast_ms if mid_coast_ms >= 150 else coast_ms
                lesson = f"Turn {c.number}: coasted {mc_disp}ms mid-corner off both pedals (cost ~{time_loss_est:.2f}s). Trail brake smoothly to apex, then pick up maintenance throttle."
        elif ref_brake_start <= 0 and brake_start > min(approach_m * 0.80, 155.0):
            lesson = f"Turn {c.number}: brake onset is {brake_start:.0f}m before apex. Trust the grip and brake deeper."
        elif ref_brake_start <= 0 and 0 < brake_start < min(28.0, prev_gap_m * 0.35) and float(getattr(c, 'solver_brake_dist_m', 0.0) or 0.0) >= 18.0:
            lesson = f"Turn {c.number}: braking very late ({brake_start:.0f}m out). Start braking earlier with smooth release."
        elif line > 3.0:
            lesson = f"Turn {c.number}: apex line is {line:.1f}m wide. Delay initial turn-in to clip the late apex curb."
        elif throttle < .40:
            lesson = f"Turn {c.number}: hesitant exit throttle ({throttle*100:.0f}%). Unwind the steering wheel earlier and commit to power."
        else:
            lesson = f"Turn {c.number}: strong execution ({skill_score}/100, {pedal_stats['brake_shape']}). Speed {mn_disp:.0f} {u_lbl}, line {line:.1f}m err."

        elev = _corner_elevation_features(model, c, L, is_closed)
        hazard = _corner_hazard(c, model, idx, gaps, elev, track_pack=track_pack)
        apex_info = _compute_ideal_apex_analysis(c, model, win, ref_win, L, is_closed, span_m, line)

        out.append(CornerReview(
            c.number, c.progress, c.direction, tgt, mn, delta,
            brake_start, line, throttle, lesson,
            ref_brake_start_m=ref_brake_start,
            time_loss_est=time_loss_est,
            impact_score=impact_score,
            strategy=strat,
            hazard_warning=hazard,
            brake_delta_m=brake_delta,
            skill_score=skill_score,
            sub_scores=sub_scores,
            brake_shape=pedal_stats['brake_shape'],
            coasting_ms=coast_ms,
            peak_brake_pct=pedal_stats['peak_brake_pct'],
            abs_pct=pedal_stats['abs_pct'],
            steer_sawing=pedal_stats['steer_sawing'],
            ffb_clip_pct=pedal_stats['ffb_clip_pct'],
            pre_brake_coast_ms=pre_coast_ms,
            mid_corner_coast_ms=mid_coast_ms,
            off_track_samples=off_track_samples,
            ideal_apex_type=apex_info['ideal_apex_type'],
            ideal_apex_side=apex_info['ideal_apex_side'],
            ideal_apex_offset_m=apex_info['ideal_apex_offset_m'],
            ideal_apex_progress=apex_info['ideal_apex_progress'],
            apex_timing_m=apex_info['apex_timing_m'],
            apex_miss_m=apex_info['apex_miss_m'],
            ideal_apex_note=apex_info['ideal_apex_note'],
        ))
    return out


def analyze_stint(lap_datasets: List[Tuple[str, List]], model, reference=None, speed_unit: str = 'mph') -> Dict:
    """Aggregate multi-lap consistency, braking spread, coasting habits, and top time-loss corners."""
    if not lap_datasets or not model or not getattr(model, 'ready', False):
        return {
            'laps_analyzed': 0,
            'avg_skill_score': 0,
            'avg_coasting_ms': 0,
            'avg_abs_pct': 0.0,
            'avg_ffb_clip_pct': 0.0,
            'top_corners': [],
            'session_habits': [],
            'corner_stats': [],
        }

    per_corner: Dict[int, List[CornerReview]] = {}
    laps_used = 0
    for _lbl, rows in lap_datasets[-6:]:
        if not rows or len(rows) < 60:
            continue
        reviews = analyze_with_unit(rows, model, reference=reference, speed_unit=speed_unit)
        if not reviews:
            continue
        laps_used += 1
        for cr in reviews:
            per_corner.setdefault(cr.number, []).append(cr)

    if not per_corner:
        return {
            'laps_analyzed': 0,
            'avg_skill_score': 0,
            'avg_coasting_ms': 0,
            'avg_abs_pct': 0.0,
            'avg_ffb_clip_pct': 0.0,
            'top_corners': [],
            'session_habits': [],
            'corner_stats': [],
        }

    corner_stats = []
    all_skills = []
    all_coast = []
    all_abs = []
    all_clip = []
    for c_num, crs in sorted(per_corner.items()):
        brks = [x.brake_start_m for x in crs if x.brake_start_m > 1.0]
        brake_spread = round(max(brks) - min(brks), 1) if len(brks) >= 2 else 0.0
        avg_loss = round(sum(x.time_loss_est for x in crs) / len(crs), 2)
        avg_skill = int(round(sum(x.skill_score for x in crs) / len(crs)))
        avg_coast = int(round(sum(x.coasting_ms for x in crs) / len(crs)))
        avg_line = round(sum(x.line_error_m for x in crs) / len(crs), 1)
        avg_delta = round(sum(x.speed_delta for x in crs) / len(crs), 1)  # tgt - min (>0 overslowed, <0 overspeed)
        avg_thr = round(sum(x.exit_throttle for x in crs) / len(crs), 2)
        avg_abs = round(sum(x.abs_pct for x in crs) / len(crs), 1)
        avg_clip = round(sum(x.ffb_clip_pct for x in crs) / len(crs), 1)

        all_skills.append(avg_skill)
        all_coast.append(avg_coast)
        all_abs.append(avg_abs)
        all_clip.append(avg_clip)

        if avg_delta < -5.0 and (avg_line > 1.3 or avg_delta < -9.0):
            dom = 'overspeed'
        elif brake_spread >= 16.0:
            dom = 'brake_inconsistency'
        elif avg_coast >= 360:
            dom = 'coasting'
        elif avg_delta > 7.0:
            dom = 'overslowed'
        elif avg_line > 2.2:
            dom = 'wide_line'
        elif avg_thr < 0.45:
            dom = 'hesitant_exit'
        else:
            dom = 'trail_brake' if any(x.brake_shape in ('CLIFF-DUMP', 'STAIR-STEP') for x in crs) else 'clean'

        corner_stats.append({
            'number': c_num,
            'direction': crs[0].direction,
            'samples': len(crs),
            'avg_time_loss_s': avg_loss,
            'avg_skill_score': avg_skill,
            'avg_speed_delta': avg_delta,
            'brake_spread_m': brake_spread,
            'avg_coasting_ms': avg_coast,
            'avg_line_error_m': avg_line,
            'avg_abs_pct': avg_abs,
            'dominant_issue': dom,
        })

    top_corners = sorted(corner_stats, key=lambda d: (d['avg_time_loss_s'], 100 - d['avg_skill_score']), reverse=True)[:3]
    avg_skill_all = int(round(sum(all_skills) / max(1, len(all_skills))))
    avg_coast_all = int(round(sum(all_coast) / max(1, len(all_coast))))
    avg_abs_all = round(sum(all_abs) / max(1, len(all_abs)), 1)
    avg_clip_all = round(sum(all_clip) / max(1, len(all_clip)), 1)

    habits = []
    if avg_coast_all >= 320:
        habits.append(f'Coasting {avg_coast_all}ms per corner before braking')
    if top_corners and top_corners[0]['brake_spread_m'] >= 15.0:
        habits.append(f"Turn {top_corners[0]['number']} braking point varies by ±{top_corners[0]['brake_spread_m']/2:.0f}m")
    if avg_abs_all >= 35.0:
        habits.append(f'ABS active {avg_abs_all:.0f}% of braking zones')
    if avg_clip_all >= 4.0:
        habits.append(f'8Nm FFB clipping {avg_clip_all:.0f}% — lower per-car FFB gain')

    return {
        'laps_analyzed': laps_used,
        'avg_skill_score': avg_skill_all,
        'avg_coasting_ms': avg_coast_all,
        'avg_abs_pct': avg_abs_all,
        'avg_ffb_clip_pct': avg_clip_all,
        'top_corners': top_corners,
        'session_habits': habits,
        'corner_stats': corner_stats,
    }


def analyze(student, model, reference=None):
    return analyze_with_unit(student, model, reference, speed_unit=getattr(model, 'speed_unit', 'mph'))


AMP_WALKTHROUGH = {
    1: {
        'name': 'Turn 1 — Uphill Entry',
        'where_to_slow': 'Brake firmly in a straight line from top speed. The uphill incline creates heavy compression — use it to brake deeper without locking up.',
        'where_to_apex': 'Target a late apex on the inside curbing. Let the positive camber catch and rotate the car.',
        'where_to_accelerate': 'Squeeze onto throttle right as you clip the apex and let the car track out for the uphill climb.',
        'hazard': 'Do not overslow! The uphill grade helps stop the car.',
        'spoken': 'Turn 1 is an uphill right-hander off the main straight. The uphill slope provides extra mechanical grip, so you can brake deep. Hit a late apex and carry momentum onto the climb.'
    },
    2: {
        'name': 'Turn 2 — Incline Sweeper',
        'where_to_slow': 'Light brush of the brakes or a quick lift to transfer weight onto the front tires.',
        'where_to_apex': 'Clip the inside curb smoothly while maintaining high roll speed up the hill.',
        'where_to_accelerate': 'Maintain steady throttle to keep the platform settled while positioning to the right side of the track.',
        'hazard': 'Rushing the car over the crest can cause front-end wash out.',
        'spoken': 'Turn 2 is a fast right sweeper up the hill. Keep the car settled and hug the right side to set up your line into Turn 3.'
    },
    3: {
        'name': 'Turn 3 — Carousel Setup',
        'where_to_slow': 'Moderate braking as you transition from right to left.',
        'where_to_apex': 'Clip the left curb. This is an Exit Priority corner that dictates your entry speed and position for the Carousel.',
        'where_to_accelerate': 'Progressive throttle out to the right edge of the track.',
        'hazard': 'Quick left weight transfer can unsettle the rear if you are aggressive on turn-in.',
        'spoken': 'Turn 3 is a quick left transition. This positions you for the Carousel entrance. Smooth steering inputs are key.'
    },
    4: {
        'name': 'Turn 4 — The Carousel',
        'where_to_slow': 'Trail-brake in from the left and drop down into the banked concrete bowl.',
        'where_to_apex': 'Ride the banking through the long carousel bowl. Stay tight down in the bowl.',
        'where_to_accelerate': 'Be very patient with throttle! Do not jump on the power early or you will wash up and off the banking.',
        'hazard': 'Aggressive throttle inside the bowl will wash you wide off the banking or snap the rear.',
        'spoken': 'Turn 4 is the famous Carousel, inspired by the Nürburgring. Stay out initially, drop into the banked bowl, and be patient on throttle until the car begins to straighten.'
    },
    5: {
        'name': 'Turn 5 — Downhill Chute',
        'where_to_slow': 'Light trail brake as the car exits the banking and plunges downhill.',
        'where_to_apex': 'Clip the right curb on the descent.',
        'where_to_accelerate': 'Roll onto full throttle down the steep descent toward Turn 6.',
        'hazard': 'Downhill gradient increases stopping distance and lightens the rear.',
        'spoken': 'Turn 5 is the downhill right sweeper exiting the Carousel. Unwind the steering smoothly and let the car track out down the descent.'
    },
    6: {
        'name': 'Turn 6 — Blind Crest (High Hazard)',
        'where_to_slow': 'Hard braking in a straight line before the crest. Settle the car completely before turning.',
        'where_to_apex': 'Tight right apex right over the uphill crest.',
        'where_to_accelerate': 'WAIT for the rear suspension to compress and settle after the crest before applying heavy throttle.',
        'hazard': 'CRITICAL HAZARD: Blind uphill crest unloads the rear tires. Any sudden steering or aggressive throttle causes immediate snap-oversteer!',
        'spoken': 'Caution at Turn 6! This is a tight, blind uphill crest. The rear suspension unloads right as you turn. Be very disciplined with your throttle until the car settles.'
    },
    7: {
        'name': 'Turn 7 — Paddock Chute Kink',
        'where_to_slow': 'Flat out or gentle lift depending on car setup.',
        'where_to_apex': 'Clip the left kink past the pit wall.',
        'where_to_accelerate': 'Full throttle onto the back straightaway.',
        'hazard': 'Pit exit merge area on the right.',
        'spoken': 'Turn 7 is the flat-out exit kink past the pit wall. Open the steering and use the track width.'
    },
    8: {
        'name': 'Turn 8 — Back Straight Kink',
        'where_to_slow': 'Flat out in most cars; brake marker coming up at the end.',
        'where_to_apex': 'Left-hand kink along the chute.',
        'where_to_accelerate': '100% full throttle, moving over to the left side to prepare for Turn 9.',
        'hazard': 'High approach speed into the next braking zone.',
        'spoken': 'Turn 8 is a fast left kink. Keep your foot in it and position the car to the left for the braking zone into Turn 9.'
    },
    9: {
        'name': 'Turn 9 — Middle Right',
        'where_to_slow': 'Medium braking in a straight line.',
        'where_to_apex': 'Right apex. Sacrifice corner: do not run all the way to the outside on exit.',
        'where_to_accelerate': 'Partial throttle, keeping the car positioned toward the right for Turn 10.',
        'hazard': 'Do not track out too far or you will compromise Turn 10.',
        'spoken': 'Turn 9 is a medium-speed right. Sacrifice your exit speed here so you stay positioned on the right for Turn 10.'
    },
    10: {
        'name': 'Turn 10 — Hump Crest',
        'where_to_slow': 'Brake firmly and trail in over the crest.',
        'where_to_apex': 'Late left apex over the rise.',
        'where_to_accelerate': 'Squeeze throttle as the car levels out down the slope.',
        'hazard': 'Blind crest; front grip is light at the apex.',
        'spoken': 'Turn 10 is a blind left over the elevation hump. Aim for a late apex and wait for the front end to bite before full throttle.'
    },
    11: {
        'name': 'Turn 11 — Downhill Dip',
        'where_to_slow': 'Trail brake downhill to keep weight on the front axle.',
        'where_to_apex': 'Left apex down in the compression dip.',
        'where_to_accelerate': 'Moderate throttle transition into Turn 12.',
        'hazard': 'Downhill braking can easily induce front lockup.',
        'spoken': 'Turn 11 plunges downhill to the left. Trail the brakes gently down the slope to rotate the car into the dip.'
    },
    12: {
        'name': 'Turn 12 — Western Complex Entry',
        'where_to_slow': 'Hard braking into the tight 90-degree right.',
        'where_to_apex': 'Clip the inside right curb.',
        'where_to_accelerate': 'Stay tight on exit to set up Turn 13.',
        'hazard': 'Over-driving the entry here ruins the entire western loop.',
        'spoken': 'Turn 12 is a sharp right-hander entering the inner loop. Rotate the car quickly and stay tight on exit.'
    },
    13: {
        'name': 'Turn 13 — Technical Loop',
        'where_to_slow': 'Trail brake deep into the loop.',
        'where_to_apex': 'Patience is paramount: late apex to square up the exit.',
        'where_to_accelerate': 'Hard acceleration as the steering unwinds toward Turn 14.',
        'hazard': 'Very easy to push wide and scrub front tire grip.',
        'spoken': 'Turn 13 is a technical loop. Be patient on entry, roll through the center, and square up your exit.'
    },
    14: {
        'name': 'Turn 14 — Downhill Sweeper',
        'where_to_slow': 'Flat out or slight breath off the throttle.',
        'where_to_apex': 'Clip the right-hand curb on the descent.',
        'where_to_accelerate': 'Full throttle accelerating toward Turn 15.',
        'hazard': 'Unwinding steering while on the throttle down the hill.',
        'spoken': 'Turn 14 is a fast right sweeper. Smoothly unwind the wheel as you feed in power.'
    },
    15: {
        'name': 'Turn 15 — Lower Chute Sweeper',
        'where_to_slow': 'Flat out.',
        'where_to_apex': 'Right bend along the perimeter.',
        'where_to_accelerate': 'Maintain 100% throttle; move car over to the right side to set up Turn 16.',
        'hazard': 'Ensure you get all the way to the right side of the track for Turn 16 entry.',
        'spoken': 'Turn 15 is a fast right sweeper. Stay flat on the gas and position the car to the right for the crucial final turn.'
    },
    16: {
        'name': 'Turn 16 — Main Straight Launch (Crucial)',
        'where_to_slow': 'Moderate braking from the far right edge of the track.',
        'where_to_apex': 'Late left apex. Maximize car rotation early.',
        'where_to_accelerate': 'FULL THROTTLE EARLY! This corner dictates your top speed all the way down the front straight.',
        'hazard': 'Never sacrifice exit speed here. An early apex will force a lift on exit and destroy your lap time.',
        'spoken': 'Turn 16 is the most important corner on the lap. Take a late apex, get the car rotated, and hammer the throttle early. Your exit speed carries all the way down the front straight.'
    }
}


def get_track_walkthrough_data(model, car_profile=None, speed_unit: Optional[str] = None):
    """Generate structured pre-run walkthrough briefing data for every corner on any track."""
    if not model or not getattr(model, 'ready', False) or not getattr(model, 'corners', None):
        return []
    su = str(speed_unit or getattr(model, 'speed_unit', 'mph')).lower()
    u_lbl = _spd_lbl(su)
    u_spoken = 'kilometers per hour' if su == 'kmh' else 'MPH'
    out = []
    track_id, layout_id, _ = _norm_track_key(model)
    tname = track_id.lower()
    is_amp = _is_amp_track(track_id)
    is_closed = _is_closed_model(model)
    L = max(50.0, float(getattr(model, 'length', 0.0) or 1000.0))
    n_c = len(model.corners)
    gaps = _corner_neighbor_gaps_m(model)
    track_pack = load_track_pack(track_id, layout_id)
    pack_wt = (track_pack.get('walkthrough') or {}) if track_pack else {}

    for i, c in enumerate(model.corners):
        num = c.number
        strat = getattr(c, 'strategy', 'BALANCED')
        tgt_speed = round(_corner_target_speed(c, model, car_profile=car_profile), 1)
        tgt_disp = round(_spd_val(tgt_speed, su))
        prev_gap_m, _ = gaps[i]
        raw_bd = _forward_dist_m(c.brake, c.apex, L, is_closed) if hasattr(c, 'brake') else min(65.0, prev_gap_m * 0.5)
        brake_dist = max(15.0, min(max(25.0, prev_gap_m * 0.9), round(raw_bd)))

        pack_entry = pack_wt.get(str(num)) or pack_wt.get(num)
        if isinstance(pack_entry, dict):
            out.append({
                'number': num,
                'name': pack_entry.get('name', f'Turn {num} ({c.direction.capitalize()})'),
                'direction': c.direction,
                'severity': c.severity,
                'strategy': strat,
                'target_speed': tgt_speed,
                'brake_dist_m': brake_dist,
                'where_to_slow': pack_entry.get('where_to_slow', f'Brake smoothly ~{brake_dist:.0f}m out.'),
                'where_to_apex': pack_entry.get('where_to_apex', f'Target {tgt_disp:.0f} {u_lbl} at the apex.'),
                'where_to_accelerate': pack_entry.get('where_to_accelerate', 'Unwind steering smoothly as you apply throttle.'),
                'hazard': pack_entry.get('hazard', ''),
                'spoken': pack_entry.get('spoken', f'Turn {num}: target {tgt_disp:.0f} {u_spoken} at the apex.'),
                'progress': c.progress,
                'apex': c.apex
            })
        elif is_amp and num in AMP_WALKTHROUGH:
            info = AMP_WALKTHROUGH[num]
            out.append({
                'number': num,
                'name': info['name'],
                'direction': c.direction,
                'severity': c.severity,
                'strategy': strat,
                'target_speed': tgt_speed,
                'brake_dist_m': brake_dist,
                'where_to_slow': info['where_to_slow'],
                'where_to_apex': info['where_to_apex'],
                'where_to_accelerate': info['where_to_accelerate'],
                'hazard': info['hazard'],
                'spoken': info['spoken'],
                'progress': c.progress,
                'apex': c.apex
            })
        else:
            elev = _corner_elevation_features(model, c, L, is_closed)
            hazard = _corner_hazard(c, model, i, gaps, elev, track_pack=track_pack)
            dir_str = 'left-hander' if c.direction == 'left' else 'right-hander'
            sev_str = 'Heavy braking' if c.severity == 'hard' else 'Medium-speed' if c.severity == 'medium' else 'Fast, sweeping'
            nxt_num = model.corners[(i + 1) % n_c].number if is_closed or (i + 1 < n_c) else num

            elev_note = ''
            if elev['crest'] > 0.065 and elev['entry_grade'] > 0.025:
                elev_note = ' Over an uphill crest — wait for suspension to settle before full throttle.'
            elif elev['entry_grade'] < -0.055:
                elev_note = ' Downhill entry — brake early to avoid locking the fronts.'
            elif elev['entry_grade'] > 0.055:
                elev_note = ' Uphill grade adds braking grip.'

            if not hazard:
                hazard = ('Heavy braking stability.' if c.severity == 'hard'
                          else 'Maintain platform balance through transition.' if c.severity == 'medium'
                          else 'High-speed commitment.')

            if strat == 'EXIT_PRIORITY':
                where_slow = f'Brake in a straight line ~{brake_dist:.0f}m out. Prioritize early rotation for exit speed.{elev_note}'
                where_apex = f'Clip a late apex kerb near {tgt_disp:.0f} {u_lbl} to square up the exit.'
                where_accel = 'Full throttle before or at the apex onto the following straight.'
                spoken = f'Turn {num} is an exit-priority {dir_str}. Brake around {brake_dist:.0f} meters out, take a late apex near {tgt_disp:.0f} {u_spoken}, and commit early to throttle.{elev_note}'
            elif strat == 'SACRIFICE' and nxt_num != num:
                where_slow = f'Trail-brake into the apex at approximately {tgt_disp:.0f} {u_lbl}.{elev_note}'
                where_apex = 'Keep the car tucked tight along the inside curbing.'
                where_accel = f'Hold controlled exit to stay positioned for Turn {nxt_num}.'
                spoken = f'Turn {num} is a setup {dir_str}. Target {tgt_disp:.0f} {u_spoken}, and stay tight on exit to position the car for Turn {nxt_num}.{elev_note}'
            else:
                where_slow = f'Brake progressively from ~{brake_dist:.0f}m out, bleeding brake pressure on turn-in.{elev_note}'
                where_apex = f'Clip the apex kerb at roughly {tgt_disp:.0f} {u_lbl} while balancing tire grip.'
                where_accel = 'Smoothly unwind the steering wheel as you roll back onto full throttle.'
                spoken = f'Turn {num} is a {sev_str} {dir_str}. Target {tgt_disp:.0f} {u_spoken} at the apex with smooth trail-braking and a clean exit.{elev_note}'

            out.append({
                'number': num,
                'name': f'Turn {num} ({c.direction.capitalize()})',
                'direction': c.direction,
                'severity': c.severity,
                'strategy': strat,
                'target_speed': tgt_speed,
                'brake_dist_m': brake_dist,
                'where_to_slow': where_slow,
                'where_to_apex': where_apex,
                'where_to_accelerate': where_accel,
                'hazard': hazard,
                'spoken': spoken,
                'progress': c.progress,
                'apex': c.apex
            })
    return out


def generate_track_briefing(model, car_profile=None, speed_unit: Optional[str] = None) -> str:
    """Generate a concise spoken pre-session briefing for ANY track and layout."""
    if not model or not getattr(model, 'ready', False):
        return 'Track model is not loaded yet.'
    su = str(speed_unit or getattr(model, 'speed_unit', 'mph')).lower()
    track_id, layout_id, _ = _norm_track_key(model)
    track_pack = load_track_pack(track_id, layout_id)
    if track_pack and track_pack.get('briefing'):
        return str(track_pack['briefing'])

    pretty_name = (track_pack.get('display_name') if track_pack else None) or track_id.replace('_', ' ').replace('-', ' ').title() or 'this circuit'
    if layout_id:
        pretty_name = f"{pretty_name}, {layout_id.replace('_', ' ')} layout"

    L_km = float(getattr(model, 'length', 0.0) or 0.0) / 1000.0
    dist_txt = f"{L_km:.2f} kilometer" if su == 'kmh' else f"{L_km * _KMH_TO_MPH:.2f} mile"
    corners = getattr(model, 'corners', None) or []
    is_closed = _is_closed_model(model)
    mode_str = 'point-to-point stage' if not is_closed else 'circuit'
    hard_nums = [str(c.number) for c in corners if getattr(c, 'severity', '') == 'hard'][:4]
    exit_nums = [str(c.number) for c in corners if getattr(c, 'strategy', '') == 'EXIT_PRIORITY'][:3]

    wt = get_track_walkthrough_data(model, car_profile=car_profile, speed_unit=su)
    elev_nums = [
        str(item['number']) for item in wt
        if any(k in (item.get('hazard') or '').lower() for k in ('crest', 'downhill', 'uphill', 'dip'))
    ][:3]

    parts = [f"Session briefing for {pretty_name}, a {dist_txt} {mode_str} with {len(corners)} key corners."]
    if hard_nums:
        parts.append(f"Heaviest braking zones are Turns {', '.join(hard_nums)}.")
    if elev_nums:
        parts.append(f"Pay close attention to elevation changes at Turns {', '.join(elev_nums)}.")
    if exit_nums:
        parts.append(f"Prioritize clean exits at Turns {', '.join(exit_nums)} onto the longest straights.")
    parts.append('Focus on smooth brake release, early rotation, and patient throttle pickup.')
    return ' '.join(parts)


def generate_pit_debrief(reviews, model=None, reference=None, speed_unit: Optional[str] = None) -> Dict:
    """
    Automated Post-Session Debrief Logic:
    1. Top 2 Positives (What Went Well)
    2. Top 2 High-Yield Opportunities (What Needs Work)
    3. Targeted Homework Assignment (One concrete drill for next stint)
    """
    if not reviews:
        return {
            'positives': [],
            'opportunities': [],
            'homework': {'focus': 'Establish Baseline', 'drill': 'Complete 3 clean laps to establish repeatable telemetry baselines.'},
            'summary_text': 'No lap data available for debrief.'
        }

    su = str(speed_unit or getattr(model, 'speed_unit', 'mph')).lower()
    u_lbl = _spd_lbl(su)

    clean_corners = [
        r for r in reviews
        if getattr(r, 'off_track_samples', 0) == 0
        and getattr(r, 'skill_score', 0) >= 75
        and r.exit_throttle >= 0.50
        and r.line_error_m <= 2.2
        and getattr(r, 'time_loss_est', 0.0) <= 0.12
    ]
    clean_corners.sort(key=lambda r: (-getattr(r, 'skill_score', 0), getattr(r, 'time_loss_est', 0.0)))
    if not clean_corners:
        on_trk = [r for r in reviews if getattr(r, 'off_track_samples', 0) == 0] or list(reviews)
        clean_corners = sorted(on_trk, key=lambda r: (-getattr(r, 'skill_score', 0), getattr(r, 'time_loss_est', 0.0)))[:2]
    else:
        clean_corners = clean_corners[:2]

    positives = []
    for r in clean_corners:
        mn_disp = _spd_val(r.min_speed, su)
        d_disp = abs(_spd_val(r.speed_delta, su))
        positives.append({
            'turn': r.number,
            'title': f'Turn {r.number} Consistency & Line Precision',
            'detail': f'Apex speed ({mn_disp:.0f} {u_lbl}) was within {d_disp:.1f} {u_lbl} of reference pace with only {r.line_error_m:.1f}m line deviation. Excellent platform control.'
        })

    def _has_real_leak(r) -> bool:
        pre_c = int(getattr(r, 'pre_brake_coast_ms', 0) or 0)
        mid_c = int(getattr(r, 'mid_corner_coast_ms', 0) or 0)
        tot_c = int(getattr(r, 'coasting_ms', 0) or 0)
        exit_thr = getattr(r, 'exit_throttle', 1.0)
        if exit_thr is None:
            exit_thr = 1.0
        return (
            getattr(r, 'off_track_samples', 0) >= 4
            or float(getattr(r, 'time_loss_est', 0.0) or 0.0) >= 0.12
            or float(getattr(r, 'line_error_m', 0.0) or 0.0) > 1.8
            or abs(float(getattr(r, 'speed_delta', 0.0) or 0.0)) > 6.0
            or abs(float(getattr(r, 'brake_delta_m', 0.0) or 0.0)) > 15.0
            or max(tot_c, pre_c, mid_c) >= 320
            or float(exit_thr) < 0.55
        )

    pos_turns = {p['turn'] for p in positives}
    opp_pool = [r for r in reviews if r.number not in pos_turns and _has_real_leak(r)]
    if not opp_pool:
        opp_pool = [r for r in reviews if _has_real_leak(r)]
    leak_corners = sorted(opp_pool, key=lambda r: getattr(r, 'impact_score', 0.0), reverse=True)[:2]
    opportunities = []
    for r in leak_corners:
        t_loss = getattr(r, 'time_loss_est', 0.15)
        mn_disp = _spd_val(r.min_speed, su)
        d_disp = _spd_val(r.speed_delta, su)
        pre_c = int(getattr(r, 'pre_brake_coast_ms', 0) or 0)
        mid_c = int(getattr(r, 'mid_corner_coast_ms', 0) or 0)
        tot_c = int(getattr(r, 'coasting_ms', 0) or 0)
        if getattr(r, 'off_track_samples', 0) >= 4 or 'ran off track' in (r.lesson or '').lower():
            fault = f'Off-track excursion ({r.line_error_m:.1f}m off line at {mn_disp:.0f} {u_lbl}).'
            domino = 'Exceeded track limits and scrubbed exit momentum.'
        elif r.speed_delta < -6 and (r.line_error_m > 1.5 or t_loss >= 0.08):
            fault = f'Carried +{abs(d_disp):.0f} {u_lbl} excess speed through apex ({mn_disp:.0f} {u_lbl}).'
            domino = 'Entry overspeed washed the nose wide and delayed full-throttle pickup.'
        elif r.speed_delta > 6:
            fault = f'Carrying {mn_disp:.0f} {u_lbl} ({d_disp:.0f} {u_lbl} deficit) at apex.'
            domino = 'Overslowed apex compromised exit trajectory and delayed full-power application.'
        elif getattr(r, 'brake_delta_m', 0) > 15:
            fault = f'Braked {r.brake_delta_m:.0f}m too early ({r.brake_start_m:.0f}m out).'
            domino = 'Scrubbed momentum prematurely down the approach straight.'
        elif max(tot_c, pre_c, mid_c) >= 320:
            if pre_c >= 260:
                fault = f'Coasted {pre_c}ms before braking (total {tot_c}ms off pedals).'
                domino = 'Delayed brake onset sacrificed straight-line approach speed and stability.'
            else:
                mc_val = mid_c if mid_c >= 150 else tot_c
                fault = f'Coasted {mc_val}ms mid-corner off both pedals.'
                domino = 'Dropped trail-brake support before picking up maintenance throttle.'
        elif r.line_error_m > 1.8:
            fault = f'Apex line pushed wide by {r.line_error_m:.1f}m.'
            domino = 'Delayed vehicle rotation forced steering scrub and late throttle pickup.'
        else:
            fault = f'Exit throttle application delayed ({r.exit_throttle*100:.0f}%).'
            domino = 'Reduced terminal speed down the following straight.'

        opportunities.append({
            'turn': r.number,
            'title': f'Turn {r.number} Time Leak (-{t_loss:.2f}s)',
            'time_lost': t_loss,
            'telemetry_fault': fault,
            'domino_effect': domino,
            'lesson': r.lesson,
            'ideal_apex_note': str(getattr(r, 'ideal_apex_note', '') or ''),
            'apex_miss_m': float(getattr(r, 'apex_miss_m', 0.0) or 0.0),
        })

    if opportunities:
        top = opportunities[0]
        apex_extra = f" {top['ideal_apex_note']}" if (top.get('apex_miss_m', 0.0) >= 1.5 and top.get('ideal_apex_note')) else ''
        homework = {
            'focus': f'Turn {top["turn"]} Telemetry & Apex Execution',
            'drill': f'On your out-lap and first flying lap, focus specifically on Turn {top["turn"]}: {top["lesson"]}{apex_extra}'
        }
        opp_str = f"Primary time opportunity is Turn {top['turn']} (-{top['time_lost']:.2f}s)."
    else:
        homework = {
            'focus': 'Maintain Consistency',
            'drill': 'Push braking zones 3 meters deeper while maintaining current smooth trail-off decay.'
        }
        opp_str = 'No major corner time leaks detected.'

    summary = (
        f"DEBRIEF: Strongest execution in Turns {', '.join(str(p['turn']) for p in positives)}. "
        f"{opp_str} "
        f"Homework: {homework['drill']}"
    )

    return {
        'positives': positives,
        'opportunities': opportunities,
        'homework': homework,
        'summary_text': summary
    }
