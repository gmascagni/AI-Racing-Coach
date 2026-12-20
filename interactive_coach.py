"""
Interactive Two-Way AI Race Coach & Focus Profile Engine
Allows proactive stint-based focus proposals and natural driver feedback rules.
"""

import json
import os
import re
import threading
import urllib.request
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional


VALID_FOCUS_GOALS = (
    'auto',
    'braking',
    'trail_brake',
    'coasting',
    'apex_line',
    'exit_throttle',
    'overspeed',
    'steering',
)


@dataclass
class FocusProfile:
    focus_goal: str = 'auto'
    current_drill: str = ''
    early_overspeed_alert: bool = False
    brake_tones_enabled: bool = True
    quiet_non_focus: bool = False
    watch_corners: Dict[str, Dict] = field(default_factory=dict)
    auto_watch_corners: Dict[str, Dict] = field(default_factory=dict)
    auto_early_overspeed: bool = False
    auto_study_enabled: bool = True
    last_study_summary: str = ''
    turn_in_offset_m: float = 0.0
    brake_offset_m: float = 0.0
    flat_corners: List[int] = field(default_factory=list)
    corner_overrides: Dict[str, Dict] = field(default_factory=dict)

    def to_dict(self) -> Dict:
        return {
            'focus_goal': self.focus_goal,
            'current_drill': str(self.current_drill or ''),
            'early_overspeed_alert': bool(self.early_overspeed_alert),
            'brake_tones_enabled': bool(self.brake_tones_enabled),
            'quiet_non_focus': bool(self.quiet_non_focus),
            'watch_corners': dict(self.watch_corners or {}),
            'auto_watch_corners': dict(self.auto_watch_corners or {}),
            'auto_early_overspeed': bool(self.auto_early_overspeed),
            'auto_study_enabled': bool(self.auto_study_enabled),
            'last_study_summary': str(self.last_study_summary or ''),
            'turn_in_offset_m': round(float(self.turn_in_offset_m or 0.0), 1),
            'brake_offset_m': round(float(self.brake_offset_m or 0.0), 1),
            'flat_corners': sorted({int(x) for x in (self.flat_corners or []) if int(x) > 0}),
            'corner_overrides': dict(self.corner_overrides or {}),
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict]) -> 'FocusProfile':
        if not isinstance(data, dict):
            return cls()
        fg = str(data.get('focus_goal', 'auto') or 'auto').lower()
        if fg not in VALID_FOCUS_GOALS:
            fg = 'auto'
        wc_raw = data.get('watch_corners') or {}
        wc = {}
        if isinstance(wc_raw, dict):
            for k, v in wc_raw.items():
                if isinstance(v, dict):
                    wc[str(k)] = dict(v)
        awc_raw = data.get('auto_watch_corners') or {}
        awc = {}
        if isinstance(awc_raw, dict):
            for k, v in awc_raw.items():
                if isinstance(v, dict):
                    awc[str(k)] = dict(v)
        co_raw = data.get('corner_overrides') or {}
        co = {}
        if isinstance(co_raw, dict):
            for k, v in co_raw.items():
                if isinstance(v, dict):
                    co[str(k)] = dict(v)
        flats = []
        for x in (data.get('flat_corners') or []):
            try:
                xi = int(x)
                if xi > 0 and xi not in flats:
                    flats.append(xi)
            except (TypeError, ValueError):
                pass
        try:
            ti_off = max(-25.0, min(25.0, float(data.get('turn_in_offset_m', 0.0) or 0.0)))
        except (TypeError, ValueError):
            ti_off = 0.0
        try:
            brk_off = max(-30.0, min(40.0, float(data.get('brake_offset_m', 0.0) or 0.0)))
        except (TypeError, ValueError):
            brk_off = 0.0
        return cls(
            focus_goal=fg,
            current_drill=str(data.get('current_drill', '') or ''),
            early_overspeed_alert=bool(data.get('early_overspeed_alert', False)),
            brake_tones_enabled=bool(data.get('brake_tones_enabled', True)),
            quiet_non_focus=bool(data.get('quiet_non_focus', False)),
            watch_corners=wc,
            auto_watch_corners=awc,
            auto_early_overspeed=bool(data.get('auto_early_overspeed', False)),
            auto_study_enabled=bool(data.get('auto_study_enabled', True)),
            last_study_summary=str(data.get('last_study_summary', '') or ''),
            turn_in_offset_m=ti_off,
            brake_offset_m=brk_off,
            flat_corners=flats,
            corner_overrides=co,
        )


class InteractiveCoachAgent:
    """Conversational race engineer that learns driver preferences and sets live coaching focus."""

    def __init__(self, logs_dir: str = ''):
        self.logs_dir = logs_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs')
        self.store_path = os.path.join(self.logs_dir, 'coach_focus.json')
        self._lock = threading.RLock()
        self._profiles: Dict[str, FocusProfile] = {}
        self.active_key = 'global'
        self.history: List[Dict] = []
        self._load()

    def _load(self):
        if not os.path.isfile(self.store_path):
            return
        with self._lock:
            try:
                with open(self.store_path, 'r', encoding='utf-8') as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        self._profiles[str(k)] = FocusProfile.from_dict(v)
            except Exception:
                pass

    def _save(self):
        with self._lock:
            tmp = f'{self.store_path}.{threading.get_ident()}.tmp'
            try:
                os.makedirs(self.logs_dir, exist_ok=True)
                data = {k: v.to_dict() for k, v in self._profiles.items()}
                with open(tmp, 'w', encoding='utf-8') as f:
                    json.dump(data, f, indent=2)
                os.replace(tmp, self.store_path)
            except Exception:
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except Exception:
                    pass

    def set_context_key(self, track_key: str = ''):
        clean = str(track_key or '').strip()
        new_key = clean if clean else 'global'
        with self._lock:
            if new_key != 'global' and new_key not in self._profiles:
                g = self._profiles.get('global')
                inherited = FocusProfile()
                if g is not None:
                    inherited.focus_goal = g.focus_goal
                    inherited.early_overspeed_alert = g.early_overspeed_alert
                    inherited.brake_tones_enabled = g.brake_tones_enabled
                    inherited.quiet_non_focus = g.quiet_non_focus
                    inherited.auto_study_enabled = g.auto_study_enabled
                    inherited.turn_in_offset_m = float(getattr(g, 'turn_in_offset_m', 0.0) or 0.0)
                    inherited.brake_offset_m = float(getattr(g, 'brake_offset_m', 0.0) or 0.0)
                    inherited.watch_corners = dict(g.watch_corners or {})
                self._profiles[new_key] = inherited
            self.active_key = new_key

    @property
    def profile(self) -> FocusProfile:
        with self._lock:
            if self.active_key not in self._profiles:
                self._profiles[self.active_key] = FocusProfile()
            return self._profiles[self.active_key]

    def active_badges(self, speed_unit: str = 'mph') -> List[Dict]:
        with self._lock:
            return self._active_badges_unlocked(speed_unit=speed_unit)

    def _active_badges_unlocked(self, speed_unit: str = 'mph') -> List[Dict]:
        p = self.profile
        is_kmh = str(speed_unit or 'mph').lower() == 'kmh'
        sc = 1.0 if is_kmh else 0.621371
        ulbl = 'KMH' if is_kmh else 'MPH'
        badges = []
        goal_labels = {
            'braking': 'FOCUS: BRAKING POINTS',
            'trail_brake': 'FOCUS: TRAIL BRAKING',
            'coasting': 'FOCUS: CUT COASTING',
            'apex_line': 'FOCUS: APEX & TURN-IN',
            'exit_throttle': 'FOCUS: EXIT POWER',
            'overspeed': 'FOCUS: ENTRY SPEED',
            'steering': 'FOCUS: STEERING SMOOTH',
        }
        if p.current_drill:
            badges.append({'id': 'current_drill', 'label': f'DRILL: {p.current_drill}', 'kind': 'focus'})
        if p.focus_goal != 'auto':
            badges.append({'id': 'focus_goal', 'label': goal_labels.get(p.focus_goal, f'FOCUS: {p.focus_goal.upper()}'), 'kind': 'focus'})
        if p.early_overspeed_alert:
            badges.append({'id': 'early_overspeed', 'label': 'EARLY OVERSPEED ALERT', 'kind': 'warn'})
        if p.quiet_non_focus:
            badges.append({'id': 'quiet_non_focus', 'label': 'QUIET NON-FOCUS', 'kind': 'muted'})
        if abs(float(p.turn_in_offset_m or 0.0)) >= 1.0:
            off_ti = float(p.turn_in_offset_m)
            badges.append({'id': 'turn_in_offset', 'label': f'TURN-IN {off_ti:+.0f}m ({"EARLIER" if off_ti > 0 else "LATER"})', 'kind': 'watch'})
        if abs(float(p.brake_offset_m or 0.0)) >= 1.0:
            off_bk = float(p.brake_offset_m)
            badges.append({'id': 'brake_offset', 'label': f'BRAKE {off_bk:+.0f}m ({"EARLIER" if off_bk > 0 else "DEEPER"})', 'kind': 'watch'})
        for cn in sorted({int(x) for x in (p.flat_corners or []) if int(x) > 0}):
            badges.append({'id': f'flat_{cn}', 'label': f'T{cn} FLAT-OUT', 'corner': str(cn), 'kind': 'watch'})
        for c_num, ov in sorted((p.corner_overrides or {}).items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 999):
            parts = []
            if abs(float(ov.get('brake_offset_m', 0.0) or 0.0)) >= 1.0:
                parts.append(f"BRK {float(ov['brake_offset_m']):+.0f}m")
            if abs(float(ov.get('turn_in_offset_m', 0.0) or 0.0)) >= 1.0:
                parts.append(f"TI {float(ov['turn_in_offset_m']):+.0f}m")
            if float(ov.get('target_speed_kmh', 0.0) or 0.0) > 15.0:
                parts.append(f"TGT {int(round(float(ov['target_speed_kmh']) * sc))}{ulbl}")
            if parts:
                badges.append({'id': f'override_{c_num}', 'label': f'T{c_num} {" ".join(parts)}', 'corner': str(c_num), 'kind': 'watch'})
        for c_num, spec in sorted(p.watch_corners.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 999):
            lead = int(round(float(spec.get('extra_brake_lead_m', 0.0) or 0.0)))
            lbl = f'WATCH T{c_num}' + (f' (+{lead}m)' if lead > 0 else '')
            badges.append({'id': f'watch_{c_num}', 'label': lbl, 'corner': c_num, 'kind': 'watch'})
        if p.auto_early_overspeed and not p.early_overspeed_alert:
            badges.append({'id': 'auto_early_overspeed', 'label': 'AUTO EARLY SLOWDOWN', 'kind': 'auto-warn'})
        for c_num, spec in sorted(p.auto_watch_corners.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 999):
            if str(c_num) in p.watch_corners:
                continue
            lead = int(round(float(spec.get('extra_brake_lead_m', 0.0) or 0.0)))
            lbl = f'AUTO T{c_num}' + (f' (+{lead}m)' if lead > 0 else '')
            badges.append({'id': f'auto_watch_{c_num}', 'label': lbl, 'corner': c_num, 'kind': 'auto-watch'})
        return badges

    def dismiss_badge(self, badge_id: str) -> FocusProfile:
        with self._lock:
            p = self.profile
            bid = str(badge_id or '').strip()
            if bid == 'current_drill':
                p.current_drill = ''
            elif bid == 'focus_goal':
                p.focus_goal = 'auto'
            elif bid == 'early_overspeed':
                p.early_overspeed_alert = False
            elif bid == 'auto_early_overspeed':
                p.auto_early_overspeed = False
            elif bid == 'quiet_non_focus':
                p.quiet_non_focus = False
            elif bid == 'turn_in_offset':
                p.turn_in_offset_m = 0.0
            elif bid == 'brake_offset':
                p.brake_offset_m = 0.0
            elif bid.startswith('flat_'):
                try:
                    fn = int(bid[len('flat_'):])
                    p.flat_corners = [x for x in (p.flat_corners or []) if int(x) != fn]
                    ov = p.corner_overrides.get(str(fn))
                    if isinstance(ov, dict) and 'flat_out' in ov:
                        ov.pop('flat_out', None)
                        if not ov:
                            p.corner_overrides.pop(str(fn), None)
                except (TypeError, ValueError):
                    pass
            elif bid.startswith('override_'):
                c_str = bid[len('override_'):]
                p.corner_overrides.pop(c_str, None)
                try:
                    fn = int(c_str)
                    if fn in (p.flat_corners or []):
                        ov_still = p.corner_overrides.get(c_str) or {}
                        if not ov_still.get('flat_out'):
                            pass
                except (TypeError, ValueError):
                    pass
            elif bid.startswith('watch_'):
                p.watch_corners.pop(bid[len('watch_'):], None)
            elif bid.startswith('auto_watch_'):
                p.auto_watch_corners.pop(bid[len('auto_watch_'):], None)
            self._save()
            return p

    def clear_focus(self) -> FocusProfile:
        with self._lock:
            p = self.profile
            p.focus_goal = 'auto'
            p.current_drill = ''
            p.early_overspeed_alert = False
            p.quiet_non_focus = False
            p.watch_corners.clear()
            p.auto_watch_corners.clear()
            p.auto_early_overspeed = False
            p.last_study_summary = ''
            p.turn_in_offset_m = 0.0
            p.brake_offset_m = 0.0
            p.flat_corners = []
            p.corner_overrides.clear()
            self._save()
            return p

    def apply_auto_habit_study(self, stint_summary: Optional[Dict], track_name: str = '', speed_unit: str = 'mph') -> Dict:
        """Study recent recorded laps for this track/car and auto-configure earlier slowdown & braking cues."""
        with self._lock:
            return self._apply_auto_habit_study_unlocked(stint_summary, track_name=track_name, speed_unit=speed_unit)

    def _apply_auto_habit_study_unlocked(self, stint_summary: Optional[Dict], track_name: str = '', speed_unit: str = 'mph') -> Dict:
        if not self.profile.auto_study_enabled:
            return {'applied': False, 'corners': [], 'briefing': '', 'badges': self.active_badges(speed_unit=speed_unit)}
        if not stint_summary or int(stint_summary.get('laps_analyzed', 0) or 0) < 1:
            return {'applied': False, 'corners': [], 'briefing': '', 'badges': self.active_badges(speed_unit=speed_unit)}
        c_stats = stint_summary.get('corner_stats') or []
        laps_n = int(stint_summary.get('laps_analyzed', 0) or 0)
        flagged = []
        for cs in c_stats:
            cn = int(cs.get('number', 0) or 0)
            if cn <= 0:
                continue
            dom = str(cs.get('dominant_issue', 'clean') or 'clean')
            avg_loss = float(cs.get('avg_time_loss_s', 0.0) or 0.0)
            avg_line = float(cs.get('avg_line_error_m', 0.0) or 0.0)
            avg_delta = float(cs.get('avg_speed_delta', 0.0) or 0.0)  # target - actual (<0 = overspeed)
            is_bad = (
                (dom in ('overspeed', 'wide_line', 'brake_inconsistency', 'coasting') and avg_loss >= 0.18)
                or avg_line >= 2.8
                or (avg_delta <= -5.0 and (avg_loss >= 0.10 or avg_line >= 2.2))
            )
            if is_bad:
                sev = avg_loss * 100.0 + max(0.0, -avg_delta) * 2.5 + avg_line * 8.0
                flagged.append((sev, cn, dom, avg_loss, avg_line, avg_delta))

        flagged.sort(reverse=True)
        top_flagged = flagged[:4]
        p = self.profile
        new_auto = {}
        overspeed_cnt = 0
        for _sev, cn, dom, avg_loss, avg_line, avg_delta in top_flagged:
            extra_m = 24.0 if (avg_loss >= 0.45 or avg_delta <= -12.0 or avg_line >= 3.8) else 18.0
            if dom in ('overspeed', 'wide_line') or avg_delta <= -5.0:
                overspeed_cnt += 1
            new_auto[str(cn)] = {
                'extra_brake_lead_m': extra_m,
                'overspeed_alert': True,
                'issue': dom,
                'avg_loss_s': round(avg_loss, 2),
                'last_delta_kmh': round(max(0.0, -avg_delta), 1),
                'source': 'pre_race_study',
            }

        p.auto_watch_corners = new_auto
        p.auto_early_overspeed = (overspeed_cnt >= 2) or (int(stint_summary.get('avg_coasting_ms', 0) or 0) >= 450 and len(new_auto) >= 2)
        if top_flagged:
            trk = (track_name or 'this circuit').strip()
            t_list = [f'Turn {x[1]}' for x in top_flagged]
            t_str = ', '.join(t_list[:-1]) + (f', and {t_list[-1]}' if len(t_list) > 1 else t_list[0])
            avg_coast = int(stint_summary.get('avg_coasting_ms', 0) or 0)
            coast_note = f' You also coasted ~{avg_coast}ms before braking.' if avg_coast >= 380 else ''
            briefing = (
                f"Studied your last {laps_n} lap{'s' if laps_n != 1 else ''} at {trk}: "
                f"you carried too much speed or ran wide at {t_str}.{coast_note} "
                f"I automatically moved your brake cues 18-24m earlier and armed early slowdown warnings on those corners."
            )
            p.last_study_summary = briefing
            self._save()
            return {'applied': True, 'corners': [x[1] for x in top_flagged], 'briefing': briefing, 'badges': self.active_badges(speed_unit=speed_unit)}
        p.last_study_summary = ''
        self._save()
        return {'applied': False, 'corners': [], 'briefing': '', 'badges': self.active_badges(speed_unit=speed_unit)}

    def watch_corner(self, corner_num: int, extra_lead_m: float = 18.0, overspeed_alert: bool = True) -> FocusProfile:
        with self._lock:
            p = self.profile
            p.watch_corners[str(int(corner_num))] = {
                'extra_brake_lead_m': float(extra_lead_m),
                'overspeed_alert': bool(overspeed_alert),
                'always_call_speed': True,
                'note': f'Overshoot watch (+{int(round(extra_lead_m))}m brake lead)',
            }
            self._save()
            return p

    def build_proactive_prompt(self, stint_summary: Optional[Dict] = None, review_lessons=None,
                               track_name: str = '', speed_unit: str = 'mph') -> Dict:
        with self._lock:
            return self._build_proactive_prompt_unlocked(stint_summary=stint_summary, review_lessons=review_lessons, track_name=track_name, speed_unit=speed_unit)

    def _build_proactive_prompt_unlocked(self, stint_summary: Optional[Dict] = None, review_lessons=None,
                                         track_name: str = '', speed_unit: str = 'mph') -> Dict:
        trk = (track_name or 'this track').strip()
        top_c = (stint_summary or {}).get('top_corners') or []
        laps_n = int((stint_summary or {}).get('laps_analyzed', 0) or 0)
        avg_coast = int((stint_summary or {}).get('avg_coasting_ms', 0) or 0)
        habits = (stint_summary or {}).get('session_habits') or []

        if self.profile.auto_watch_corners and top_c and laps_n >= 1:
            t_nums = ', '.join(f'T{k}' for k in sorted(self.profile.auto_watch_corners.keys(), key=lambda x: int(x) if str(x).isdigit() else 99))
            question = self.profile.last_study_summary or (
                f"Auto-Habit Study active for {t_nums} from your last {laps_n} laps at {trk}: brake cues shifted earlier with early slowdown warnings."
            )
            chips = [
                {'label': 'Make Warnings Even Earlier', 'prompt': "Warn me even earlier if I'm approaching too fast"},
                {'label': f'Watch Turn {top_c[0]["number"]} (+18m)', 'prompt': f'I keep overshooting Turn {top_c[0]["number"]}'},
                {'label': 'Focus On Trail Braking', 'prompt': 'Focus on trail braking'},
                {'label': 'Reset Auto-Corrections', 'prompt': 'Reset focus'},
            ]
            return {'question': question, 'chips': chips}

        if top_c and laps_n >= 1:
            worst = top_c[0]
            cn = worst['number']
            loss = worst['avg_time_loss_s']
            issue = worst.get('dominant_issue', 'clean')
            issue_desc = {
                'overspeed': 'entry overspeed & running wide',
                'overslowed': 'overslowing the apex',
                'brake_inconsistency': f"braking point variance (±{worst.get('brake_spread_m', 0)/2:.0f}m)",
                'coasting': f"coasting {worst.get('avg_coasting_ms', 0)}ms before turn-in",
                'wide_line': f"missing the apex by {worst.get('avg_line_error_m', 0):.1f}m",
                'hesitant_exit': 'delayed exit throttle',
                'trail_brake': 'abrupt brake release',
            }.get(issue, 'corner entry & exit timing')

            extra = f' Plus, you average {avg_coast}ms of coasting off both pedals.' if avg_coast >= 320 else ''
            if habits and not extra:
                extra = f' Also noted: {habits[0].lower()}.'

            question = (
                f"Based on your last {laps_n} lap{'s' if laps_n != 1 else ''} at {trk}, "
                f"Turn {cn} is costing ~{loss:.2f}s/lap ({issue_desc}).{extra} "
                f"Want to focus on Turn {cn} or a specific habit this run?"
            )
            chips = [
                {'label': f'Watch Turn {cn} Overshoot', 'prompt': f'I keep overshooting Turn {cn}'},
                {'label': 'Warn Me Early On Overspeed', 'prompt': "Warn me if I'm approaching a corner too fast"},
            ]
            if avg_coast >= 280:
                chips.append({'label': f'Fix Coasting ({avg_coast}ms)', 'prompt': 'Focus on coasting'})
            else:
                chips.append({'label': 'Focus On Trail Braking', 'prompt': 'Focus on trail braking'})
            chips.append({'label': 'Full Balanced Coach', 'prompt': 'Reset focus'})
            return {'question': question, 'chips': chips}

        if review_lessons:
            ranked = sorted(list(review_lessons), key=lambda x: float(getattr(x, 'time_loss_est', 0.0) or 0.0), reverse=True)
            if ranked:
                w = ranked[0]
                question = (
                    f"From your loaded lap on {trk}, Turn {w.number} has the biggest gain (~{float(getattr(w, 'time_loss_est', 0.0)):.2f}s). "
                    f"Want me to watch Turn {w.number}, warn you early on overspeed, or drill one skill?"
                )
                chips = [
                    {'label': f'Watch Turn {w.number}', 'prompt': f'I keep overshooting Turn {w.number}'},
                    {'label': 'Early Overspeed Alert', 'prompt': "Warn me if I'm approaching a corner too fast"},
                    {'label': 'Focus On Trail Braking', 'prompt': 'Focus on trail braking'},
                    {'label': 'Reset Focus', 'prompt': 'Reset focus'},
                ]
                return {'question': question, 'chips': chips}

        return {
            'question': "Ready when you are! Based on your rig (Fanatec 8Nm DD + Load Cell), what should we focus on first — early overspeed warnings, braking points, or trail braking?",
            'chips': [
                {'label': 'Early Overspeed Alert', 'prompt': "Warn me if I'm approaching a corner too fast"},
                {'label': 'Focus On Trail Braking', 'prompt': 'Focus on trail braking'},
                {'label': 'Focus On Coasting', 'prompt': 'Focus on coasting'},
                {'label': 'Full Balanced Coach', 'prompt': 'Reset focus'},
            ],
        }

    @staticmethod
    def _extract_turn_number(text: str, active_corner_num: Optional[int] = None) -> Optional[int]:
        m = re.search(r'(?:\bturn\s*|\bt\s*)(\d{1,2})\b', text, re.I)
        if m:
            return int(m.group(1))
        if re.search(r'\b(that|this|last|the)\s+(corner|turn)\b', text, re.I) and active_corner_num:
            return int(active_corner_num)
        return None

    def _optional_gemini_reply(self, user_text: str, context_summary: str) -> Optional[str]:
        api_key = os.environ.get('GEMINI_API_KEY', '').strip()
        if not api_key:
            return None
        try:
            url = f'https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}'
            payload = {
                'contents': [{
                    'parts': [{
                        'text': (
                            'You are an expert GT3 sim racing engineer coaching a driver using a Fanatec GT DD Pro 8Nm wheelbase and Load Cell pedals. '
                            'Reply in 2 concise, practical sentences.\n'
                            f'Telemetry context: {context_summary}\nDriver says: {user_text}'
                        )
                    }]
                }]
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode('utf-8'),
                headers={'Content-Type': 'application/json'},
                method='POST',
            )
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                body = json.loads(resp.read().decode('utf-8'))
            cands = body.get('candidates') or []
            if cands:
                parts = (cands[0].get('content') or {}).get('parts') or []
                if parts and parts[0].get('text'):
                    return str(parts[0]['text']).strip()
        except Exception:
            return None
        return None

    def calibrate_corner(
        self,
        turn_number: Optional[int] = None,
        flat_out: Optional[bool] = None,
        brake_offset_delta_m: float = 0.0,
        turn_in_offset_delta_m: float = 0.0,
        target_speed_kmh: Optional[float] = None,
        corner_num: Optional[int] = None,
        brake_delta_m: Optional[float] = None,
        turn_in_delta_m: Optional[float] = None,
        reset: bool = False,
        speed_unit: str = 'mph',
    ) -> Dict:
        with self._lock:
            p = self.profile
            raw_turn = corner_num if corner_num is not None else turn_number
            try:
                cn = int(raw_turn) if raw_turn not in (None, '', 0, '0') else None
            except (TypeError, ValueError):
                cn = None
            b_delta = float(brake_delta_m if brake_delta_m is not None else (brake_offset_delta_m or 0.0))
            ti_delta = float(turn_in_delta_m if turn_in_delta_m is not None else (turn_in_offset_delta_m or 0.0))
            msgs = []
            if reset:
                if cn is not None and cn > 0:
                    key = str(cn)
                    p.flat_corners = [x for x in (p.flat_corners or []) if int(x) != cn]
                    p.corner_overrides.pop(key, None)
                    p.watch_corners.pop(key, None)
                    msgs.append(f'Turn {cn} cues reset to baseline')
                else:
                    p.turn_in_offset_m = 0.0
                    p.brake_offset_m = 0.0
                    p.flat_corners = []
                    p.corner_overrides.clear()
                    msgs.append('All cue timing offsets reset to baseline')
            elif cn is not None and cn > 0:
                key = str(cn)
                ov = dict(p.corner_overrides.get(key) or {})
                if flat_out is True:
                    if cn not in p.flat_corners:
                        p.flat_corners.append(cn)
                    p.watch_corners.pop(key, None)
                    p.auto_watch_corners.pop(key, None)
                    ov['flat_out'] = True
                    msgs.append(f'Turn {cn} marked flat-out')
                elif flat_out is False:
                    p.flat_corners = [x for x in p.flat_corners if int(x) != cn]
                    ov.pop('flat_out', None)
                    msgs.append(f'Turn {cn} full coaching cues restored')
                if abs(b_delta) >= 0.5:
                    cur_b = float(ov.get('brake_offset_m', 0.0) or 0.0)
                    ov['brake_offset_m'] = max(-35.0, min(45.0, cur_b + b_delta))
                    msgs.append(f'Turn {cn} brake cues {b_delta:+.0f}m (total {ov["brake_offset_m"]:+.0f}m)')
                if abs(ti_delta) >= 0.5:
                    cur_ti = float(ov.get('turn_in_offset_m', 0.0) or 0.0)
                    ov['turn_in_offset_m'] = max(-25.0, min(25.0, cur_ti + ti_delta))
                    msgs.append(f'Turn {cn} turn-in cues {ti_delta:+.0f}m (total {ov["turn_in_offset_m"]:+.0f}m)')
                if target_speed_kmh is not None and float(target_speed_kmh) > 15.0:
                    ov['target_speed_kmh'] = float(target_speed_kmh)
                    sc = 1.0 if str(speed_unit or 'mph').lower() == 'kmh' else 0.621371
                    ul = 'KMH' if str(speed_unit or 'mph').lower() == 'kmh' else 'MPH'
                    msgs.append(f'Turn {cn} target speed {float(target_speed_kmh) * sc:.0f} {ul}')
                if ov:
                    p.corner_overrides[key] = ov
                else:
                    p.corner_overrides.pop(key, None)
            else:
                if abs(b_delta) >= 0.5:
                    p.brake_offset_m = max(-30.0, min(40.0, float(p.brake_offset_m or 0.0) + b_delta))
                    dir_w = 'earlier' if b_delta > 0 else 'deeper'
                    msgs.append(f'All brake cues {abs(b_delta):.0f}m {dir_w} (net {p.brake_offset_m:+.0f}m)')
                if abs(ti_delta) >= 0.5:
                    p.turn_in_offset_m = max(-25.0, min(25.0, float(p.turn_in_offset_m or 0.0) + ti_delta))
                    dir_w = 'earlier' if ti_delta > 0 else 'later'
                    msgs.append(f'All turn-in cues {abs(ti_delta):.0f}m {dir_w} (net {p.turn_in_offset_m:+.0f}m)')
            self._save()
            msg = ('Copy — ' + '; '.join(msgs) + '.') if msgs else 'Cue calibration updated.'
            return {
                'ok': True,
                'message': msg,
                'spoken': msg,
                'turn': cn,
                'focus': p.to_dict(),
                'profile': p.to_dict(),
                'active_badges': self._active_badges_unlocked(speed_unit=speed_unit),
            }

    def handle_message(
        self,
        user_text: str,
        active_corner_num: Optional[int] = None,
        model=None,
        review_lessons=None,
        stint_summary: Optional[Dict] = None,
        speed_unit: str = 'mph',
        hw_stats: Optional[Dict] = None,
        live_corners: Optional[Dict] = None,
    ) -> Dict:
        text = str(user_text or '').strip()
        low = text.lower()
        with self._lock:
            return self._handle_message_unlocked(
                text=text,
                low=low,
                active_corner_num=active_corner_num,
                model=model,
                review_lessons=review_lessons,
                stint_summary=stint_summary,
                speed_unit=speed_unit,
                hw_stats=hw_stats,
                live_corners=live_corners,
            )

    def _handle_message_unlocked(
        self,
        text: str,
        low: str,
        active_corner_num: Optional[int] = None,
        model=None,
        review_lessons=None,
        stint_summary: Optional[Dict] = None,
        speed_unit: str = 'mph',
        hw_stats: Optional[Dict] = None,
        live_corners: Optional[Dict] = None,
    ) -> Dict:
        p = self.profile
        action_cmd = None
        reply_parts: List[str] = []
        spoken_parts: List[str] = []

        if not text:
            return {
                'reply': 'Ask me to watch a corner, warn on overspeed, or focus on a specific skill.',
                'spoken_reply': '',
                'focus': p.to_dict(),
                'active_badges': self.active_badges(speed_unit=speed_unit),
                'quick_actions': [],
                'action_cmd': None,
            }

        # 1. Reset / Clear focus
        if re.search(r'\b(reset|clear)\b.*\b(focus|rules|watch|all|auto)\b|\bfull\s+(coach|coaching)\b', low):
            self.clear_focus()
            reply = 'Cleared all focus & auto-study rules — returning to balanced AI coaching.'
            self._record_turn(text, reply)
            return self._response(reply, reply, action_cmd='reset')
        if re.search(r'\b(enable|run|turn on)\b.*\b(auto\s*-?\s*study|habit\s*study)\b', low):
            p.auto_study_enabled = True
            self._save()
            reply = 'Auto-Habit Study re-enabled — I will automatically flag problem corners from your stint.'
            self._record_turn(text, reply)
            return self._response(reply, reply, action_cmd='enable_auto_study')
        if re.search(r'\b(disable|stop|turn off)\b.*\b(auto\s*-?\s*study|habit\s*study)\b', low):
            p.auto_study_enabled = False
            p.auto_watch_corners.clear()
            p.auto_early_overspeed = False
            self._save()
            reply = 'Auto-Habit Study disabled — I will leave corner rules strictly manual until you re-enable it.'
            self._record_turn(text, reply)
            return self._response(reply, reply, action_cmd='disable_auto_study')

        # 2. Mute / Silence / Brake tones toggles
        if re.search(r'\b(brake\s*(tone|beep)s?|tones?|beeps?)\s*(off|disable|mute)\b', low) or (re.search(r'\bno\b', low) and ('tone' in low or 'beep' in low)):
            p.brake_tones_enabled = False
            self._save()
            reply = 'Brake countdown tones turned OFF. Voice coaching remains active.'
            self._record_turn(text, reply)
            return self._response(reply, reply, action_cmd='brake_tones_off')

        if re.search(r'\b(brake\s*(tone|beep)s?|tones?|beeps?)\s*(on|enable)\b', low):
            p.brake_tones_enabled = True
            self._save()
            reply = '3-2-1 brake countdown tones turned ON for braking points.'
            self._record_turn(text, reply)
            return self._response(reply, reply, action_cmd='brake_tones_on')

        if re.search(r'\b(unmute|voice\s*(back\s*)?on|resume\s*(voice|coach|talking)|talk\s*again)\b', low):
            reply = 'Voice coaching is back ON. Ready on pit-wall radio.'
            self._record_turn(text, reply)
            return self._response(reply, reply, action_cmd='unmute')

        if re.search(r'\b(mute|shut up|stop talking|be quiet)\b', low):
            reply = 'Voice muted. I will keep recording telemetry and updating the 3D racing line.'
            self._record_turn(text, reply)
            return self._response(reply, '', action_cmd='mute')

        # 2b. Voice Volume & Audio Feedback
        if re.search(r'(louder|turn.*volume.*up|volume\s*up|boost\s*voice|can.?t\s*hear|hard\s*to\s*hear|hear\s*you\s*better)', low):
            reply = 'Boosted voice radio volume (+25%) with speed-adaptive gain enabled.'
            self._record_turn(text, reply)
            return self._response(reply, reply, action_cmd='volume_up')
        if re.search(r'(quieter|softer|turn.*volume.*down|volume\s*down|too\s*loud)', low):
            reply = 'Lowered voice radio volume (-20%).'
            self._record_turn(text, reply)
            return self._response(reply, reply, action_cmd='volume_down')

        turn_num = self._extract_turn_number(text, active_corner_num=active_corner_num)

        # 2c. Live Collaborative Cue Timing & Flat-Out Calibration
        is_diag_q = bool(re.match(r'^\s*(did\s+i|was\s+i|is\s+(turn|t\d+|this|that)|why\s+did|how\s+was|how\s+did|am\s+i)\b', low))
        is_flat_req = (
            not is_diag_q
            and not low.endswith('?')
            and bool(re.search(r'(flat[\s-]*out|\bis\s+flat\b|full\s*throttle|don.?t\s*(call\s*)?brake|ignore\s+turn)', low))
        )
        if is_flat_req and turn_num is not None:
            want_flat = not bool(re.search(r'\b(not\s+flat|unmark|remove|clear|restore)\b', low))
            self.calibrate_corner(turn_number=turn_num, flat_out=want_flat, speed_unit=speed_unit)
            if want_flat:
                reply = f'Copy — marked Turn {turn_num} flat-out. Suppressing brake and overspeed warnings there.'
                spoken = f'Copy, Turn {turn_num} marked flat out.'
            else:
                reply = f'Restored full coaching cues on Turn {turn_num}.'
                spoken = f'Full cues restored on Turn {turn_num}.'
            self._record_turn(text, reply)
            return self._response(reply, spoken)

        ti_later = (not is_diag_q) and bool(re.search(r'turn[\s-]*in.*(too\s*early|\blater\b|\bcloser\b|\bdelay\b|way\s*early)|call\s*turn[\s-]*in\s*later', low))
        ti_earlier = (not is_diag_q) and (not ti_later) and bool(re.search(r'turn[\s-]*in.*(too\s*late|\bearlier\b|\bsooner\b)|call\s*turn[\s-]*in\s*(earlier|sooner)', low))
        if ti_later or ti_earlier:
            delta_ti = -8.0 if ti_later else 8.0
            explicit_t = re.search(r'(?:\bturn\s*|\bt\s*)(\d{1,2})\b', text, re.I)
            target_t = int(explicit_t.group(1)) if explicit_t else (turn_num if re.search(r'\b(that|this|last)\s+(corner|turn)\b', low) else None)
            self.calibrate_corner(turn_number=target_t, turn_in_offset_delta_m=delta_ti, speed_unit=speed_unit)
            scope = f'Turn {target_t}' if target_t else 'all corners'
            dir_word = 'later (8m closer to apex)' if ti_later else 'earlier (+8m lead)'
            reply = f'Adjusted turn-in cues {dir_word} for {scope}.'
            self._record_turn(text, reply)
            return self._response(reply, reply)

        brk_later = (not is_diag_q) and bool(re.search(r'brak(e|ing).*(too\s*early|\blater\b|\bdeeper\b)|call\s*brakes?\s*(later|deeper)', low))
        brk_earlier_cal = (not is_diag_q) and (not brk_later) and bool(re.search(r'brak(e|ing).*(too\s*late|sooner)|(?:call\s*brakes?|brak(?:e|ing)\s*(?:cues?|markers?)?)\s*earlier', low))
        if brk_later or brk_earlier_cal:
            delta_bk = -10.0 if brk_later else 12.0
            explicit_t = re.search(r'(?:\bturn\s*|\bt\s*)(\d{1,2})\b', text, re.I)
            target_t = int(explicit_t.group(1)) if explicit_t else (turn_num if re.search(r'\b(that|this|last)\s+(corner|turn)\b', low) else None)
            self.calibrate_corner(turn_number=target_t, brake_offset_delta_m=delta_bk, speed_unit=speed_unit)
            scope = f'Turn {target_t}' if target_t else 'all corners'
            dir_word = '10m deeper (later)' if brk_later else '12m earlier'
            reply = f'Adjusted braking callouts {dir_word} for {scope}.'
            self._record_turn(text, reply)
            return self._response(reply, reply)

        # 3. Early Overspeed Warning rule
        asked_overspeed = bool(re.search(r'(warn|alert|tell).*(fast|hot|overspeed|speed)|(approaching|coming in).*(too fast|too hot)|early overspeed', low))
        # 4. Corner Overshoot / Watch Corner rule
        asked_overshoot = bool(re.search(r'(overshoot|overshooting|going wide|miss(ing)? (the )?apex|struggling|watch\s+turn|brake earlier)', low))

        if asked_overshoot and turn_num is not None:
            self.watch_corner(turn_num, extra_lead_m=18.0, overspeed_alert=True)
            reply_parts.append(
                f"Got it — watching Turn {turn_num}. I moved your braking callout 18m earlier and armed early overspeed warnings so you won't overshoot it."
            )
            spoken_parts.append(f'Watching Turn {turn_num}. Calling brakes 18 meters earlier with overspeed alerts.')
        elif asked_overshoot and turn_num is None:
            p.early_overspeed_alert = True
            p.focus_goal = 'braking'
            self._save()
            reply_parts.append(
                'Armed early overspeed warnings across all corners and prioritized braking points so you do not overshoot entries. Tell me a turn number (like "Turn 5") anytime to add an extra +18m brake lead there.'
            )
            spoken_parts.append('Early overspeed alerts armed for all corners.')

        if asked_overspeed:
            p.early_overspeed_alert = True
            if 'even earlier' in low or 'sooner' in low:
                for k, v in list(p.auto_watch_corners.items()):
                    v['extra_brake_lead_m'] = min(35.0, float(v.get('extra_brake_lead_m', 18.0) or 18.0) + 6.0)
                for k, v in list(p.watch_corners.items()):
                    v['extra_brake_lead_m'] = min(35.0, float(v.get('extra_brake_lead_m', 18.0) or 18.0) + 6.0)
            if turn_num is not None and str(turn_num) not in p.watch_corners:
                self.watch_corner(turn_num, extra_lead_m=18.0, overspeed_alert=True)
                reply_parts.append(f'Armed early overspeed alerts specifically on Turn {turn_num} (+18m warning lead).')
                spoken_parts.append(f'Early overspeed warning armed on Turn {turn_num}.')
            elif not asked_overshoot:
                self._save()
                reply_parts.append(
                    'Done — Early Overspeed Warning is ON. If you approach any corner >11 MPH hot before the brake point, I will warn you early to brake.'
                )
                spoken_parts.append('Early overspeed warnings are now active.')

        # 5. Single-Skill Focus Topic
        topic_map = [
            (r'trail\s*-?\s*brak|bleed|release', 'trail_brake', 'Trail Braking & Smooth Brake Release'),
            (r'coast', 'coasting', 'Eliminating Coasting Dead-Zones'),
            (r'brak(e|ing)\s*(point|marker|hit|harder)?', 'braking', 'Braking Points & Threshold Hit'),
            (r'exit|throttle|gas|power|accel', 'exit_throttle', 'Corner Exit & Early Throttle'),
            (r'apex|line|turn[- ]?in', 'apex_line', 'Turn-In Timing & Apex Line'),
            (r'steer|scrub|understeer|oversteer|wheel', 'steering', 'Steering Smoothness & Front Grip'),
            (r'overspeed|entry speed|too fast', 'overspeed', 'Entry Speed Control'),
        ]
        wants_focus = bool(re.search(r'\b(focus|work on|help|drill|concentrate|only|just)\b', low))
        if wants_focus or (not reply_parts and any(re.search(pat, low) for pat, _, _ in topic_map)):
            for pat, goal_key, goal_name in topic_map:
                if re.search(pat, low) and not (asked_overspeed and goal_key == 'overspeed'):
                    p.focus_goal = goal_key
                    if re.search(r'\b(only|just|quiet|less talking|focus)\b', low):
                        p.quiet_non_focus = True
                    self._save()
                    reply_parts.append(
                        f'Locked focus onto **{goal_name}**' + (' (filtering out unrelated non-safety chatter).' if p.quiet_non_focus else '.')
                    )
                    spoken_parts.append(f'Focusing on {goal_name}.')
                    break

        if re.search(r'\b(less talking|quiet|concise)\b', low) and not reply_parts:
            p.quiet_non_focus = True
            self._save()
            reply_parts.append('Switched to quiet focus mode — only safety, overspeed, and your priority focus cues will speak.')
            spoken_parts.append('Quiet focus mode enabled.')
            action_cmd = 'concise'

        # 6. Telemetry / Hardware Q&A if driver asked a diagnostic question
        if not reply_parts:
            if re.search(r'(ffb|clip|fanatec|load cell|pedal|gamma|hardware)', low):
                hw = hw_stats or {}
                clip_pct = float(hw.get('ffb_clip_pct', 0.0) or 0.0)
                gamma_w = bool(hw.get('brake_gamma_warning', False))
                msg = f"Fanatec 8Nm FFB clipping is currently {clip_pct:.1f}%."
                if clip_pct > 3.0:
                    msg += ' Lower your per-car FFB gain in Assetto Corsa (-10%) so 8Nm stays crisp in high-G corners.'
                else:
                    msg += ' No significant 8Nm FFB clipping detected.'
                if gamma_w:
                    msg += ' Load Cell warning: your brake curve looks non-linear — verify Assetto Corsa Brake Gamma is set to 1.00.'
                else:
                    msg += ' Load cell linearity looks clean.'
                reply_parts.append(msg)
                spoken_parts.append(msg)
            elif re.search(r'(slow|how did|how was|last\s*(turn|corner)|that\s*(turn|corner)|review|losing time|worst|turn \d+|stats|score)', low):
                st_top = (stint_summary or {}).get('top_corners') or []
                live_map = live_corners if isinstance(live_corners, dict) else {}
                explicit_t = re.search(r'(?:\bturn\s*|\bt\s*)(\d{1,2})\b', text, re.I)
                asked_last = bool(re.search(r'\b(last|previous|just exited)\s+(turn|corner)\b', low)) and not explicit_t
                if asked_last and live_map.get('_last'):
                    live_hit = live_map.get('_last')
                elif explicit_t:
                    tn_i = int(explicit_t.group(1))
                    live_hit = live_map.get(tn_i) or live_map.get(str(tn_i))
                elif turn_num is not None:
                    live_hit = live_map.get(turn_num) or live_map.get(str(turn_num)) or (live_map.get('_last') if re.search(r'\b(last|that|just)\b', low) else None)
                else:
                    live_hit = live_map.get('_last')
                if live_hit and (asked_last or re.search(r'\b(last|that|just)\b', low) or not review_lessons or turn_num in live_map or str(turn_num) in live_map):
                    sc_u = 0.621371 if str(speed_unit or 'mph').lower() != 'kmh' else 1.0
                    u_l = 'MPH' if str(speed_unit or 'mph').lower() != 'kmh' else 'km/h'
                    apx_raw = live_hit.get('apex_speed_kmh', live_hit.get('min_speed_kmh', 0.0)) or 0.0
                    apx_v = float(apx_raw) * sc_u
                    tgt_v = float(live_hit.get('target_speed_kmh', 0.0) or 0.0) * sc_u
                    err_m = float(live_hit.get('apex_line_error_m', live_hit.get('line_error_m', 0.0)) or 0.0)
                    brk_m = live_hit.get('brake_start_m')
                    brk_txt = f'braked {brk_m:.0f}m out, ' if brk_m else ''
                    raw_rating = str(live_hit.get('rating', '') or '').replace('_', ' ')
                    verdict_txt = str(live_hit.get('debrief', '') or live_hit.get('verdict', '') or '').strip()
                    t_disp = live_hit.get('turn', live_hit.get('number', turn_num or '?'))
                    hdr = f'Turn {t_disp}' + (f' ({raw_rating})' if raw_rating else '')
                    msg = f"{hdr}: {brk_txt}apex {apx_v:.0f} vs {tgt_v:.0f} {u_l}, line {err_m:.1f}m off. {verdict_txt}".strip()
                    reply_parts.append(msg)
                    spoken_parts.append(msg)
                elif turn_num is not None and review_lessons:
                    cr = next((x for x in review_lessons if int(x.number) == turn_num), None)
                    if cr:
                        msg = (
                            f"Turn {cr.number} scored {getattr(cr, 'skill_score', 80)}/100 "
                            f"(shape {getattr(cr, 'brake_shape', 'SHARK-FIN')}, coast {getattr(cr, 'coasting_ms', 0)}ms, loss ~{cr.time_loss_est:.2f}s). {cr.lesson}"
                        )
                        reply_parts.append(msg)
                        spoken_parts.append(msg)
                elif st_top:
                    summary = ', '.join(f"Turn {c['number']} (-{c['avg_time_loss_s']:.2f}s, {c['dominant_issue']})" for c in st_top[:3])
                    msg = f'Top time losses across your stint: {summary}. Want me to watch Turn {st_top[0]["number"]}?'
                    reply_parts.append(msg)
                    spoken_parts.append(f"Biggest time loss is Turn {st_top[0]['number']}, averaging {st_top[0]['avg_time_loss_s']:.2f} seconds.")
                elif review_lessons:
                    ranked = sorted(list(review_lessons), key=lambda x: float(getattr(x, 'time_loss_est', 0.0) or 0.0), reverse=True)
                    w = ranked[0]
                    msg = f'Turn {w.number} is your biggest gain (~{w.time_loss_est:.2f}s). {w.lesson}'
                    reply_parts.append(msg)
                    spoken_parts.append(msg)
                else:
                    msg = 'Drive 1 clean lap or load a session CSV so I can analyze your exact corner time losses.'
                    reply_parts.append(msg)
                    spoken_parts.append(msg)

        if not reply_parts:
            ctx = f"focus={p.focus_goal}, early_overspeed={p.early_overspeed_alert}, watch={list(p.watch_corners.keys())}"
            gem = self._optional_gemini_reply(text, ctx)
            if gem:
                reply_parts.append(gem)
                spoken_parts.append(gem)
            else:
                msg = (
                    'I can customize live coaching right now — try saying: '
                    '"Warn me if I approach a corner too fast", "I keep overshooting Turn 5", "Focus on trail braking", or "Reset focus".'
                )
                reply_parts.append(msg)
                spoken_parts.append('Tell me a turn to watch, or say focus on braking, trail braking, or coasting.')

        reply = ' '.join(reply_parts)
        spoken = ' '.join(spoken_parts) if spoken_parts else reply
        self._record_turn(text, reply)
        return self._response(reply, spoken, action_cmd=action_cmd, speed_unit=speed_unit)

    def _record_turn(self, user_text: str, reply: str):
        with self._lock:
            self.history.append({'role': 'driver', 'text': user_text})
            self.history.append({'role': 'coach', 'text': reply})
            if len(self.history) > 20:
                self.history = self.history[-20:]

    def record_history_entry(self, role: str, text: str):
        with self._lock:
            self.history.append({'role': 'driver' if role == 'driver' else 'coach', 'text': str(text or '')})
            if len(self.history) > 20:
                self.history = self.history[-20:]

    def _response(self, reply: str, spoken_reply: str, action_cmd: Optional[str] = None, speed_unit: str = 'mph') -> Dict:
        return {
            'reply': reply,
            'spoken_reply': spoken_reply,
            'focus': self.profile.to_dict(),
            'active_badges': self.active_badges(speed_unit=speed_unit),
            'quick_actions': [
                {'label': 'Early Overspeed Alert', 'prompt': "Warn me if I'm approaching a corner too fast"},
                {'label': 'Focus Trail Braking', 'prompt': 'Focus on trail braking'},
                {'label': 'Reset Focus', 'prompt': 'Reset focus'},
            ],
            'action_cmd': action_cmd,
        }
