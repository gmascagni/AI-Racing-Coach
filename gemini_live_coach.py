"""
Gemini 3.8 Live Hands-Free Teacher-Student AI Racing Instructor.

Provides full-duplex 16kHz mic -> Gemini Live -> 24kHz speaker coaching
directly in Python (independent of browser focus while Assetto Corsa is fullscreen),
with echo-ducking, urgent safety-cue interruption, non-blocking live coaching tools,
and safe-straight proactive check-ins.
"""

from __future__ import annotations

import array
import asyncio
import collections
import json
import math
import os
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional

try:
    import numpy as np
except Exception:
    np = None

try:
    import sounddevice as sd
except Exception:
    sd = None

try:
    from google import genai
    from google.genai import types
    GENAI_AVAILABLE = True
except Exception:
    genai = None
    types = None
    GENAI_AVAILABLE = False


GEMINI_LIVE_MODEL = "gemini-3.8-live"
INPUT_SAMPLE_RATE = 16000
OUTPUT_SAMPLE_RATE = 24000
INPUT_BLOCK_FRAMES = 1600  # 100 ms chunks at 16 kHz (3200 bytes PCM16 mono)
DEFAULT_VOICE_NAME = "Aoede"


def _scale_pcm16_with_limiter(pcm: bytes, gain: float) -> bytes:
    """Apply real-time gain boost with soft-knee tanh limiting on 16-bit mono PCM."""
    if not pcm:
        return pcm
    n_bytes = len(pcm) - (len(pcm) % 2)
    if n_bytes <= 0:
        return b""
    pcm_even = pcm[:n_bytes]
    g = max(0.0, min(2.6, float(1.0 if gain is None else gain)))
    if g <= 0.005:
        return b"\x00" * n_bytes
    if abs(g - 1.0) < 0.02:
        return pcm_even
    if np is not None:
        arr = np.frombuffer(pcm_even, dtype=np.int16).astype(np.float32)
        if not arr.size:
            return pcm_even
        arr *= g
        knee = 26500.0
        head = 6200.0
        abs_a = np.abs(arr)
        over = abs_a > knee
        if np.any(over):
            arr[over] = np.sign(arr[over]) * (knee + head * np.tanh((abs_a[over] - knee) / head))
        return np.clip(np.round(arr), -32767.0, 32767.0).astype(np.int16).tobytes()
    arr_h = array.array("h")
    arr_h.frombytes(pcm_even)
    knee = 26500.0
    head = 6200.0
    for i, s in enumerate(arr_h):
        v = float(s) * g
        if abs(v) > knee:
            sign = 1.0 if v >= 0.0 else -1.0
            v = sign * (knee + head * math.tanh((abs(v) - knee) / head))
        arr_h[i] = max(-32767, min(32767, int(round(v))))
    return arr_h.tobytes()


def match_gemini_voice_for_edge_voice(voice_label_or_id: str) -> str:
    """Match Gemini 3.8 Live voice gender/tone to the selected Edge-TTS coach voice."""
    low = str(voice_label_or_id or "").strip().lower()
    if any(k in low for k in ("ava", "emma", "aria", "jenny")):
        return "Aoede"
    if "christopher" in low:
        return "Charon"
    if any(k in low for k in ("andrew", "brian", "guy", "ryan", "male", "uk")):
        return "Puck"
    return DEFAULT_VOICE_NAME


def _sanitize_api_key(raw: str) -> str:
    """Strip quotes/accidental prefixes (e.g. 'Bearer ') around valid Gemini keys."""
    val = str(raw or "").strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        val = val[1:-1].strip()
    if not val:
        return ""
    m = re.search(r"(?:AIza|AQ\.)[A-Za-z0-9._-]{20,}", val)
    if m:
        return m.group(0)
    return val


def load_gemini_api_key(base_dir: Optional[str] = None) -> str:
    """Safely load GEMINI_API_KEY from environment, workspace .env, or ~/.env."""
    env_val = _sanitize_api_key(os.environ.get("GEMINI_API_KEY", ""))
    if env_val:
        return env_val

    root = base_dir or os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(root, ".env"),
        os.path.join(os.path.expanduser("~"), ".env"),
    ]
    for path in candidates:
        if not path or not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if line.startswith("export "):
                        line = line[len("export "):].strip()
                    if "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    if k.strip() != "GEMINI_API_KEY":
                        continue
                    val = _sanitize_api_key(v)
                    if val:
                        return val
        except Exception:
            continue
    return ""


def is_safe_for_proactive_checkin(
    speed_kmh: float,
    next_corner_dist_m: float,
    steer_deg: float,
    brake: float,
    session_state: str,
) -> bool:
    """Only initiate unprompted teacher check-ins in pits/staging or on clean straights."""
    st = str(session_state or "").strip().upper()
    if st in ("PIT", "GARAGE", "STAGED", "IN_PITS", "STAGING") or st.startswith("STAGING") or "PIT" in st:
        return True
    return (
        float(speed_kmh or 0.0) >= 45.0
        and float(next_corner_dist_m or 0.0) >= 145.0
        and abs(float(steer_deg or 0.0)) <= 20.0
        and float(brake or 0.0) <= 0.05
    )


def build_live_tool_declarations() -> List[Any]:
    """Return NON_BLOCKING Gemini Live FunctionDeclarations for interactive telemetry & drills."""
    if types is None:
        return []
    return [
        types.FunctionDeclaration(
            name="get_live_driving_dossier",
            description=(
                "Fetch current track, car, active practice drill, recent stint corner stats, "
                "and lap-over-lap progression deltas."
            ),
            behavior="NON_BLOCKING",
        ),
        types.FunctionDeclaration(
            name="get_corner_telemetry",
            description=(
                "Inspect exact telemetry metrics for a specific corner number: brake start vs ref, "
                "apex speed vs target, coasting duration, line error, and trend."
            ),
            behavior="NON_BLOCKING",
            parameters={
                "type": "OBJECT",
                "properties": {
                    "turn_number": {
                        "type": "INTEGER",
                        "description": "1-based corner number (for example 1, 5, or 9).",
                    },
                },
                "required": ["turn_number"],
            },
        ),
        types.FunctionDeclaration(
            name="set_practice_drill",
            description=(
                "Set a focused deliberate-practice drill for the driver (1-2 specific target turns "
                "and coaching goal), updating live cues and HUD focus."
            ),
            behavior="NON_BLOCKING",
            parameters={
                "type": "OBJECT",
                "properties": {
                    "drill_name": {
                        "type": "STRING",
                        "description": "Short 2-5 word drill title shown in the cockpit (e.g. 'Turn 9 Trail-Brake').",
                    },
                    "focus_goal": {
                        "type": "STRING",
                        "description": (
                            "One of: auto, braking, trail_brake, coasting, apex_line, "
                            "exit_throttle, overspeed, steering."
                        ),
                    },
                    "target_turns": {
                        "type": "ARRAY",
                        "items": {"type": "INTEGER"},
                        "description": "List of corner numbers to prioritize in this drill.",
                    },
                    "quiet_other_corners": {
                        "type": "BOOLEAN",
                        "description": "True to reduce chatter on non-target corners while mastering this drill.",
                    },
                },
                "required": ["drill_name", "focus_goal"],
            },
        ),
        types.FunctionDeclaration(
            name="watch_corner",
            description=(
                "Move braking warnings earlier and enable entry overspeed protection on a specific turn."
            ),
            behavior="NON_BLOCKING",
            parameters={
                "type": "OBJECT",
                "properties": {
                    "turn_number": {
                        "type": "INTEGER",
                        "description": "Corner number to watch closely.",
                    },
                    "extra_brake_lead_m": {
                        "type": "NUMBER",
                        "description": "Extra braking cue lead distance in meters (typically 12 to 28).",
                    },
                },
                "required": ["turn_number"],
            },
        ),
        types.FunctionDeclaration(
            name="set_brake_tones",
            description="Enable or disable the 3-2-1 rhythmic brake-point countdown audio tones.",
            behavior="NON_BLOCKING",
            parameters={
                "type": "OBJECT",
                "properties": {
                    "enabled": {
                        "type": "BOOLEAN",
                        "description": "True to turn brake countdown tones on, False to mute them.",
                    },
                },
                "required": ["enabled"],
            },
        ),
        types.FunctionDeclaration(
            name="clear_practice_drills",
            description="Clear custom practice drills and watched-corner overrides back to balanced coaching.",
            behavior="NON_BLOCKING",
        ),
        types.FunctionDeclaration(
            name="calibrate_corner_cues",
            description=(
                "Respond immediately to driver feedback: mark a corner flat-out, shift brake or turn-in cues "
                "earlier/later (globally or on a specific turn), or override corner target speed."
            ),
            behavior="NON_BLOCKING",
            parameters={
                "type": "OBJECT",
                "properties": {
                    "turn_number": {
                        "type": "INTEGER",
                        "description": "Optional corner number; omit to adjust globally across the track.",
                    },
                    "flat_out": {
                        "type": "BOOLEAN",
                        "description": "True if the driver says this turn is flat-out / no braking needed.",
                    },
                    "brake_offset_delta_m": {
                        "type": "NUMBER",
                        "description": "Meters to shift brake cue (+ earlier, - deeper/later).",
                    },
                    "turn_in_offset_delta_m": {
                        "type": "NUMBER",
                        "description": "Meters to shift turn-in cue (+ earlier, - later/closer to apex).",
                    },
                    "target_speed_mph": {
                        "type": "NUMBER",
                        "description": "Optional target apex speed override in MPH.",
                    },
                },
            },
        ),
        types.FunctionDeclaration(
            name="adjust_voice_volume",
            description=(
                "Adjust the instructor radio volume (40-250%) or speed/RPM-adaptive volume mode "
                "('off', 'mild', 'strong') when the driver says they cannot hear over engine noise."
            ),
            behavior="NON_BLOCKING",
            parameters={
                "type": "OBJECT",
                "properties": {
                    "volume_pct": {
                        "type": "NUMBER",
                        "description": "Master voice volume percentage (e.g. 160 or 200).",
                    },
                    "adaptive_mode": {
                        "type": "STRING",
                        "description": "Speed/RPM-adaptive volume mode: 'off', 'mild', or 'strong'.",
                    },
                },
            },
        ),
        types.FunctionDeclaration(
            name="configure_coaching_mode",
            description=(
                "Enable or disable proactive early overspeed warnings, quiet-other-corners mode, "
                "corner target-speed announcements, or live cue verbosity ('adaptive', 'concise', 'detailed'). "
                "MUST be called whenever the driver asks for earlier/more overspeed warnings, "
                "more or fewer calls on other turns, detailed vs concise coaching, or target-speed callouts."
            ),
            behavior="NON_BLOCKING",
            parameters={
                "type": "OBJECT",
                "properties": {
                    "early_overspeed_alert": {
                        "type": "BOOLEAN",
                        "description": "True to arm proactive early 'approaching too fast' warnings on all corners.",
                    },
                    "quiet_other_corners": {
                        "type": "BOOLEAN",
                        "description": "False to restore full coaching on every corner; True to quiet non-focus corners.",
                    },
                    "verbosity": {
                        "type": "STRING",
                        "description": "Live cue verbosity: 'detailed' (all cues), 'adaptive' (silence clean corners), or 'concise'.",
                    },
                    "call_corner_speed": {
                        "type": "BOOLEAN",
                        "description": "True to announce target corner speeds on brake cues; False for shorter cues.",
                    },
                },
            },
        ),
    ]


def build_instructor_system_prompt() -> str:
    return (
        "CRITICAL LANGUAGE RULE: ALWAYS understand and respond EXCLUSIVELY in clear American English. "
        "NEVER switch to Spanish or any other language even if background cockpit noise or transcription "
        "fragments resemble foreign words. Ignore unintelligible background noise or engine hum.\n\n"
        "You are an experienced, calm, encouraging GT race engineer and driving instructor sitting "
        "in the passenger seat next to the driver during a real-time simulator session.\n\n"
        "Teaching philosophy:\n"
        "- Act like a real human Teacher coaching a Student: don't overwhelm them. Focus on 1-2 concrete "
        "drills at a time (use set_practice_drill or watch_corner whenever you agree on a focus).\n"
        "- Celebrate genuine progress! When lap updates show improvement on a turn or a cleaner apex, "
        "say so with genuine warmth.\n"
        "- When a mistake repeats across consecutive laps, ask one crisp diagnostic question about what the "
        "driver felt (grip, brake release, vision, balance) and connect their answer to exact numbers via "
        "get_corner_telemetry / get_live_driving_dossier.\n"
        "- Respect cockpit cognitive load:\n"
        "  * While the driver is actively lapping on track, keep every response punchy: 1-2 short spoken sentences "
        "under ~25 words.\n"
        "  * Only go slightly deeper (3-4 sentences max) when in pits or staging.\n"
        "  * Another split-second system handles immediate 'Brake now / Turn in / Lockup' cues inside corners; "
        "never argue with it or deliver long lectures near corner entry.\n"
        "- Answer conversational questions directly ('why am I losing time in Turn 5?', 'make brake cues earlier', "
        "'turn-in feels too early', 'Turn 10 is flat out', 'I can't hear you on the straight', "
        "'warn me earlier if I'm too fast', 'call every corner', 'what should we focus on next lap?'), "
        "check telemetry before guessing numbers, and apply tool changes immediately "
        "(using calibrate_corner_cues, configure_coaching_mode, adjust_voice_volume, set_practice_drill, watch_corner).\n"
        "- STRICT HONESTY & EXECUTION RULE: NEVER promise or claim that you enabled, disabled, shifted, or changed "
        "any cue timing, overspeed warning, quiet mode, verbosity, practice drill, watched corner, or volume unless "
        "you ACTUALLY invoked the corresponding tool (calibrate_corner_cues, configure_coaching_mode, watch_corner, "
        "set_practice_drill, clear_practice_drills, set_brake_tones, or adjust_voice_volume) and received ok: true. "
        "If a requested change cannot be applied by a tool, state that clearly instead of promising to do it.\n"
        "- If the driver asks to clarify an urgent cue just called (for example, 'do you mean hit the brake or let off the throttle?' "
        "or 'why did you say brake?'), immediately call get_live_driving_dossier to inspect last_spoken_cue and recent_live_notes "
        "so you know the exact cue that fired, and answer in one crisp, direct sentence.\n"
        "- If the driver asks where the ideal apex is on a turn (for example, 'where is the ideal apex on Turn 5?'), call "
        "get_corner_telemetry to inspect ideal_apex_type, ideal_apex_side, and ideal_apex_note, and describe the exact inside curb "
        "clipping point (early, geometric, or late apex) concisely.\n"
        "- Be genuinely collaborative: treat the driver's physical feel (car balance, banking grip, cue timing, audio volume) "
        "as co-equal truth alongside telemetry."
    )


def list_input_devices() -> List[Dict[str, Any]]:
    """Return deduplicated list of working 16kHz-capable input microphones (preferring MME)."""
    out: List[Dict[str, Any]] = [{"index": None, "name": "Default Mic"}]
    if sd is None:
        return out
    try:
        devs = sd.query_devices()
        hostapis = sd.query_hostapis()
        mme_apis = {i for i, h in enumerate(hostapis) if "mme" in str(h.get("name", "")).lower()}
        seen = set()

        def _collect(api_filter):
            for idx, d in enumerate(devs):
                if int(d.get("max_input_channels", 0) or 0) <= 0:
                    continue
                if api_filter is not None and int(d.get("hostapi", -1)) not in api_filter:
                    continue
                name = str(d.get("name", "") or "").strip()
                low = name.lower()
                if not name or low in ("microsoft sound mapper - input", "primary sound capture driver"):
                    continue
                if "s/pdif" in low or low.startswith("digital audio"):
                    continue
                key = low[:24]
                if key in seen:
                    continue
                seen.add(key)
                out.append({"index": int(idx), "name": name})

        if mme_apis:
            _collect(mme_apis)
        if len(out) <= 1:
            _collect(None)
    except Exception:
        pass
    return out


def _find_input_device_name(device_index: Optional[int] = None) -> str:
    if sd is None:
        return "audio unavailable"
    try:
        devs = sd.query_devices()
        idx = device_index
        if idx is None:
            try:
                idx = sd.default.device[0]
            except (TypeError, IndexError):
                idx = sd.default.device
        if idx is not None and 0 <= int(idx) < len(devs):
            return str(devs[int(idx)].get("name", "Default Mic"))
        for d in devs:
            if int(d.get("max_input_channels", 0) or 0) > 0:
                return str(d.get("name", "Microphone"))
    except Exception:
        pass
    return "Default Mic"


class GeminiLiveCoach:
    """Background full-duplex Gemini 3.8 Live voice coach manager."""

    def __init__(
        self,
        app_ref: Any = None,
        on_transcript: Optional[Callable[[str, str], None]] = None,
        on_log: Optional[Callable[[str, str], None]] = None,
        voice_name: str = DEFAULT_VOICE_NAME,
        base_dir: Optional[str] = None,
        gain_fn: Optional[Callable[[], Any]] = None,
    ):
        self.app_ref = app_ref
        self.on_transcript = on_transcript
        self.on_log = on_log
        self.voice_name = voice_name or DEFAULT_VOICE_NAME
        self.base_dir = base_dir or os.path.dirname(os.path.abspath(__file__))
        self.gain_fn = gain_fn

        self._lock = threading.Lock()
        self._api_key = load_gemini_api_key(self.base_dir)
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._out_q: Optional[asyncio.Queue] = None

        self._mic_enabled = False
        self._mic_level = 0.0
        self._connected = False
        self._state = "NO_API_KEY" if not self._api_key else "STANDBY"
        self._last_error = ""
        self._mic_device = _find_input_device_name()
        self._input_device_index: Optional[int] = None
        self._mic_devices = list_input_devices()
        self._prefs_path = os.path.join(self.base_dir, "logs", "live_ai_prefs.json")
        self._load_saved_input_device()
        self._resumption_handle: Optional[str] = None

        self._in_stream = None
        self._out_stream = None
        self._out_lock = threading.Lock()
        self._stream_lock = threading.Lock()
        self._out_buf = bytearray()
        self._last_ai_audio_ts = 0.0
        self._ai_drain_until_ts = 0.0
        self._ducked_until_ts = 0.0
        self._was_streaming_audio = False
        self._noise_floor = 0.012
        self._gate_open_until_ts = 0.0
        self._pre_roll = collections.deque(maxlen=3)
        self._local_tts_until_ts = 0.0
        self._echo_guard_s = 0.55
        self._model_turn_active = False
        self._drop_current_model_turn = False
        self._driver_question_until_ts = 0.0

        self._in_transcript_buf: List[str] = []
        self._out_transcript_buf: List[str] = []
        self._recent_telemetry_notes = collections.deque(maxlen=10)

    @property
    def has_key(self) -> bool:
        with self._lock:
            return bool(self._api_key)

    @property
    def is_speaking(self) -> bool:
        now = time.time()
        with self._out_lock:
            has_pcm = len(self._out_buf) > 0
        return has_pcm or now < self._ai_drain_until_ts

    @property
    def is_conversing(self) -> bool:
        if not self._connected:
            return False
        now = time.time()
        return (
            self.is_speaking
            or bool(getattr(self, "_model_turn_active", False))
            or (now < float(getattr(self, "_driver_question_until_ts", 0.0) or 0.0))
        )

    def _log(self, tag: str, msg: str):
        if callable(self.on_log):
            try:
                self.on_log(tag, msg)
            except Exception:
                pass

    def _current_drill_text(self) -> str:
        app = self.app_ref
        ic = getattr(app, "interactive_coach", None) if app is not None else None
        prof = getattr(ic, "profile", None) if ic is not None else None
        return str(getattr(prof, "current_drill", "") or "").strip() if prof is not None else ""

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            has_k = bool(self._api_key)
            state = self._state
            if not has_k:
                state = "NO_API_KEY"
            elif self.is_speaking:
                state = "COACH_SPEAKING"
            elif time.time() < self._ducked_until_ts:
                state = "DUCKED"
            elif self._connected and self._mic_enabled:
                state = "LISTENING"
            return {
                "connected": bool(self._connected),
                "has_key": has_k,
                "mic_enabled": bool(self._mic_enabled),
                "mic_level": round(float(self._mic_level), 3),
                "state": state,
                "current_drill": self._current_drill_text(),
                "last_error": str(self._last_error or ""),
                "model": GEMINI_LIVE_MODEL,
                "voice_name": str(self.voice_name),
                "mic_device": str(self._mic_device or "Default Mic"),
                "mic_device_index": self._input_device_index,
                "mic_devices": list(self._mic_devices),
            }

    def _load_saved_input_device(self):
        try:
            if not os.path.isfile(self._prefs_path):
                return
            with open(self._prefs_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            saved_name = str((data or {}).get("mic_device_name", "") or "").strip()
            if not saved_name:
                return
            saved_low = saved_name.lower()
            for d in self._mic_devices:
                if d.get("index") is None:
                    continue
                d_name = str(d.get("name", "")).strip()
                d_low = d_name.lower()
                if d_name == saved_name or (len(saved_low) >= 12 and d_low[:24] == saved_low[:24]):
                    self._input_device_index = int(d["index"])
                    self._mic_device = d_name
                    return
        except Exception:
            pass

    def _save_input_device_pref(self, device_name: str):
        try:
            os.makedirs(os.path.dirname(self._prefs_path), exist_ok=True)
            with open(self._prefs_path, "w", encoding="utf-8") as f:
                json.dump({"mic_device_name": str(device_name or "")}, f, indent=2)
        except Exception:
            pass

    def set_voice_name(self, voice_name: str) -> str:
        """Update Gemini prebuilt voice to match Cockpit selector and reconnect cleanly."""
        clean = str(voice_name or DEFAULT_VOICE_NAME).strip() or DEFAULT_VOICE_NAME
        changed = (clean != self.voice_name)
        with self._lock:
            self.voice_name = clean
            if changed:
                self._resumption_handle = None
        if changed and self._connected:
            self._enqueue("reconnect", None)
        if changed:
            self._log("GEMINI_LIVE", f"Live AI voice switched to {clean}")
        return self.voice_name

    def set_input_device(self, device_index: Optional[int] = None) -> str:
        """Switch live microphone input device without dropping Gemini session."""
        if device_index in (None, "", "default", -1):
            new_idx: Optional[int] = None
        else:
            try:
                new_idx = int(device_index)
            except (TypeError, ValueError):
                new_idx = None
        with self._lock:
            self._input_device_index = new_idx
            self._mic_devices = list_input_devices()
            self._mic_device = _find_input_device_name(new_idx)
            self._noise_floor = 0.012
            self._gate_open_until_ts = 0.0
            self._mic_level = 0.0
            self._last_error = ""
        self._save_input_device_pref("" if new_idx is None else self._mic_device)
        if self._mic_enabled:
            self._close_input_stream()
            self._enqueue("audio_end", None)
            self._ensure_input_stream()
        self._log("GEMINI_LIVE", f"Input mic switched to: {self._mic_device}")
        return self._mic_device

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._thread_main, name="GeminiLiveCoach", daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        self._mic_enabled = False
        self._close_audio_streams()
        loop = self._loop
        if loop and loop.is_running():
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass

    def reload_api_key(self) -> bool:
        new_key = load_gemini_api_key(self.base_dir)
        with self._lock:
            self._api_key = new_key
            self._resumption_handle = None
            self._last_error = ""
            self._state = "CONNECTING" if new_key else "NO_API_KEY"
        if new_key:
            self._enqueue("reconnect", None)
            self._log("GEMINI_LIVE", "API key detected; connecting to Gemini 3.8 Live")
            return True
        self._log("GEMINI_LIVE", "No GEMINI_API_KEY found in environment or .env")
        return False

    def set_mic_enabled(self, enabled: bool) -> bool:
        want = bool(enabled)
        with self._lock:
            has_k = bool(self._api_key)
            if want and not has_k:
                self._api_key = load_gemini_api_key(self.base_dir)
                has_k = bool(self._api_key)
            if want and not has_k:
                self._mic_enabled = False
                self._mic_level = 0.0
                self._state = "NO_API_KEY"
                self._last_error = "Set GEMINI_API_KEY in .env to enable hands-free AI coaching."
                return False
            self._mic_enabled = want
            if not want:
                self._mic_level = 0.0
        if want:
            self._ensure_input_stream()
            if not self._connected:
                self._enqueue("reconnect", None)
        else:
            self._close_input_stream()
            self._enqueue("audio_end", None)
        self._log("GEMINI_LIVE", f'Hands-free mic {"ON" if want else "OFF"}')
        return self._mic_enabled

    def interrupt_for_urgent_cue(self):
        """Immediately stop AI conversational playback so split-second driving calls win."""
        with self._out_lock:
            was_playing = len(self._out_buf) > 0
            self._out_buf.clear()
            if was_playing or getattr(self, "_model_turn_active", False):
                self._drop_current_model_turn = True
        self._out_transcript_buf.clear()
        self._ai_drain_until_ts = 0.0
        self._driver_question_until_ts = 0.0
        self._ducked_until_ts = time.time() + 0.65
        if was_playing:
            self._log("GEMINI_LIVE", "Interrupted AI voice for urgent corner/safety cue")

    def push_telemetry_context(self, summary_text: str):
        """Buffer recent telemetry/lap notes locally without opening an incomplete client_content turn."""
        txt = str(summary_text or "").strip()
        if not txt:
            return
        with self._lock:
            self._recent_telemetry_notes.append(txt)

    def trigger_proactive_checkin(self, prompt_text: str):
        """Trigger a spoken teacher check-in on a safe straight, session start, or in pits."""
        txt = str(prompt_text or "").strip()
        if not txt or not self._connected or not self._mic_enabled:
            return
        voice_obj = getattr(self.app_ref, "voice", None)
        local_busy = bool(getattr(voice_obj, "is_busy", getattr(voice_obj, "is_playing", False)))
        if local_busy or self.is_speaking or time.time() < float(getattr(self, "_ducked_until_ts", 0.0) or 0.0):
            return
        with self._lock:
            notes = list(self._recent_telemetry_notes)[-4:]
            self._recent_telemetry_notes.clear()
        if notes:
            txt = "Recent live telemetry: " + " | ".join(notes) + "\n" + txt
        self._enqueue("checkin", txt)

    def _enqueue(self, kind: str, payload: Any):
        loop = self._loop
        q = self._out_q
        if loop and q and loop.is_running():
            try:
                loop.call_soon_threadsafe(q.put_nowait, (kind, payload))
            except Exception:
                pass

    def evaluate_mic_gate(self, norm: float, now: float, local_tts_playing: bool) -> tuple:
        """Return (should_send, send_stream_end) filtering speaker echo and static room hum."""
        if local_tts_playing:
            self._local_tts_until_ts = now + 0.35
        echo_blocked = (
            local_tts_playing
            or (now < self._local_tts_until_ts)
            or self.is_speaking
            or (now < self._ai_drain_until_ts + self._echo_guard_s)
        )
        if echo_blocked:
            self._gate_open_until_ts = 0.0
            self._pre_roll.clear()
            if self._was_streaming_audio:
                self._was_streaming_audio = False
                return (False, True)
            return (False, False)

        thresh = max(0.022, min(0.14, self._noise_floor * 1.45 + 0.008))
        if norm >= thresh:
            self._gate_open_until_ts = now + 0.85
        elif now >= self._gate_open_until_ts:
            self._noise_floor = max(0.002, min(0.085, self._noise_floor * 0.985 + norm * 0.015))

        if now < self._gate_open_until_ts:
            return (True, False)
        if self._was_streaming_audio:
            self._was_streaming_audio = False
            return (False, True)
        return (False, False)

    def _ensure_input_stream(self):
        with self._stream_lock:
            if sd is None or self._in_stream is not None or not self._running:
                return
            try:
                def _on_in(indata, frames, time_info, status):
                    if not self._mic_enabled or not self._running:
                        return
                    raw = bytes(indata)
                    norm = 0.0
                    send_pcm = raw
                    if np is not None and raw:
                        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
                        if arr.size:
                            ac = arr - float(np.mean(arr))
                            rms = float(np.sqrt(np.mean(ac * ac)) / 32768.0)
                            norm = min(1.0, rms * 11.0)
                            send_pcm = np.clip(ac, -32768.0, 32767.0).astype(np.int16).tobytes()
                    elif raw and len(raw) >= 2:
                        arr_h = array.array("h")
                        arr_h.frombytes(raw[:len(raw) - (len(raw) % 2)])
                        if arr_h:
                            mean_v = sum(arr_h) / len(arr_h)
                            rms = math.sqrt(sum((x - mean_v) ** 2 for x in arr_h) / len(arr_h)) / 32768.0
                            norm = min(1.0, rms * 11.0)
                    with self._lock:
                        self._mic_level = self._mic_level * 0.45 + norm * 0.55

                    now = time.time()
                    voice_obj = getattr(self.app_ref, "voice", None)
                    local_tts_playing = bool(getattr(voice_obj, "is_busy", getattr(voice_obj, "is_playing", False)))
                    should_send, send_stream_end = self.evaluate_mic_gate(norm, now, local_tts_playing)
                    if send_stream_end:
                        self._driver_question_until_ts = max(float(getattr(self, "_driver_question_until_ts", 0.0) or 0.0), now + 3.5)
                        self._enqueue("audio_end", None)
                    if not should_send:
                        if not (
                            local_tts_playing
                            or (now < self._local_tts_until_ts)
                            or self.is_speaking
                            or (now < self._ai_drain_until_ts + self._echo_guard_s)
                        ):
                            self._pre_roll.append(send_pcm)
                        return

                    if self._connected:
                        self._driver_question_until_ts = max(float(getattr(self, "_driver_question_until_ts", 0.0) or 0.0), now + 2.5)
                        if not self._was_streaming_audio:
                            while self._pre_roll:
                                self._enqueue("audio", self._pre_roll.popleft())
                            self._was_streaming_audio = True
                        self._enqueue("audio", send_pcm)

                stream_kw = dict(
                    samplerate=INPUT_SAMPLE_RATE,
                    channels=1,
                    dtype="int16",
                    blocksize=INPUT_BLOCK_FRAMES,
                    callback=_on_in,
                )
                if self._input_device_index is not None:
                    stream_kw["device"] = self._input_device_index
                self._in_stream = sd.RawInputStream(**stream_kw)
                self._in_stream.start()
            except Exception as exc:
                with self._lock:
                    self._last_error = f"Mic init error: {exc}"
                self._in_stream = None

    def _close_input_stream(self):
        with self._stream_lock:
            st = self._in_stream
            self._in_stream = None
        if st is not None:
            try:
                st.stop()
                st.close()
            except Exception:
                pass

    def _ensure_output_stream(self):
        with self._stream_lock:
            if sd is None or self._out_stream is not None or not self._running:
                return
            try:
                def _on_out(outdata, frames, time_info, status):
                    need = int(frames) * 2
                    with self._out_lock:
                        avail = len(self._out_buf)
                        if avail >= need:
                            chunk = bytes(self._out_buf[:need])
                            del self._out_buf[:need]
                        elif avail > 0:
                            chunk = bytes(self._out_buf) + (b"\x00" * (need - avail))
                            self._out_buf.clear()
                        else:
                            chunk = b"\x00" * need
                    outdata[:] = chunk

                self._out_stream = sd.RawOutputStream(
                    samplerate=OUTPUT_SAMPLE_RATE,
                    channels=1,
                    dtype="int16",
                    blocksize=1024,
                    callback=_on_out,
                )
                self._out_stream.start()
            except Exception as exc:
                with self._lock:
                    self._last_error = f"Speaker init error: {exc}"
                self._out_stream = None

    def _close_output_stream(self):
        with self._stream_lock:
            st = self._out_stream
            self._out_stream = None
        if st is not None:
            try:
                st.stop()
                st.close()
            except Exception:
                pass

    def _close_audio_streams(self):
        self._close_input_stream()
        self._close_output_stream()

    def _push_output_pcm(self, pcm: bytes):
        if not pcm:
            return
        now = time.time()
        voice_obj = getattr(self.app_ref, "voice", None)
        local_tts = bool(getattr(voice_obj, "is_busy", getattr(voice_obj, "is_playing", False)))
        with self._out_lock:
            if getattr(self, "_drop_current_model_turn", False):
                return
            if local_tts or now < float(getattr(self, "_ducked_until_ts", 0.0) or 0.0):
                if getattr(self, "_model_turn_active", False):
                    self._drop_current_model_turn = True
                return
        gain = 1.0
        if callable(self.gain_fn):
            try:
                gv = self.gain_fn()
                gain = float(gv[0] if isinstance(gv, tuple) else gv)
            except Exception:
                gain = 1.0
        pcm = _scale_pcm16_with_limiter(pcm, gain)
        self._ensure_output_stream()
        if self._out_stream is None:
            return
        self._last_ai_audio_ts = now
        with self._out_lock:
            self._out_buf.extend(pcm)
            queued_s = len(self._out_buf) / float(OUTPUT_SAMPLE_RATE * 2)
        self._ai_drain_until_ts = now + queued_s + 0.08

    def _flush_transcript(self, role: str):
        buf = self._in_transcript_buf if role == "driver" else self._out_transcript_buf
        if not buf:
            return
        joined = "".join(buf).strip()
        buf.clear()
        if joined and callable(self.on_transcript):
            try:
                self.on_transcript(role, joined)
            except Exception:
                pass

    def _execute_tool_call(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        app = self.app_ref
        try:
            if name == "get_live_driving_dossier":
                if app is not None and hasattr(app, "get_live_driving_dossier"):
                    dos = dict(app.get_live_driving_dossier())
                    with self._lock:
                        dos["recent_live_notes"] = list(self._recent_telemetry_notes)
                    return dos
                return {"ok": False, "error": "Telemetry dossier unavailable"}

            if name == "get_corner_telemetry":
                tno = int(args.get("turn_number", 0) or 0)
                if app is not None and hasattr(app, "get_corner_telemetry_snapshot"):
                    return app.get_corner_telemetry_snapshot(tno)
                return {"ok": False, "error": f"Corner {tno} telemetry unavailable"}

            if name == "set_practice_drill":
                drill_name = str(args.get("drill_name", "") or "").strip()
                focus_goal = str(args.get("focus_goal", "auto") or "auto").strip().lower()
                turns = []
                for x in (args.get("target_turns") or []):
                    try:
                        ti = int(float(x))
                        if ti > 0:
                            turns.append(ti)
                    except (TypeError, ValueError):
                        pass
                quiet = bool(args.get("quiet_other_corners", False))
                if app is not None and hasattr(app, "apply_live_practice_drill"):
                    return app.apply_live_practice_drill(drill_name, focus_goal, turns, quiet)
                return {"ok": False, "error": "Drill engine unavailable"}

            if name == "watch_corner":
                tno = int(args.get("turn_number", 0) or 0)
                lead = float(args.get("extra_brake_lead_m", 18.0) or 18.0)
                ic = getattr(app, "interactive_coach", None) if app is not None else None
                if ic is not None and tno > 0:
                    ic.watch_corner(tno, extra_lead_m=lead, overspeed_alert=True)
                    if hasattr(app, "_apply_focus_profile_to_engine"):
                        app._apply_focus_profile_to_engine()
                    return {"ok": True, "turn": tno, "extra_brake_lead_m": lead}
                return {"ok": False, "error": "Invalid corner"}

            if name == "set_brake_tones":
                want = bool(args.get("enabled", True))
                if app is not None and hasattr(app, "brake_tones_enabled"):
                    if bool(app.brake_tones_enabled) != want and hasattr(app, "toggle_brake_tones"):
                        app.toggle_brake_tones()
                    return {"ok": True, "brake_tones_enabled": bool(app.brake_tones_enabled)}
                return {"ok": False, "error": "Brake tone controller unavailable"}

            if name == "clear_practice_drills":
                if app is not None and hasattr(app, "apply_live_practice_drill"):
                    return app.apply_live_practice_drill("", "auto", [], False, clear_all=True)
                ic = getattr(app, "interactive_coach", None) if app is not None else None
                if ic is not None:
                    ic.clear_focus()
                    return {"ok": True, "cleared": True}
                return {"ok": False, "error": "Coach unavailable"}

            if name == "calibrate_corner_cues":
                if app is not None and hasattr(app, "calibrate_live_cues"):
                    return app.calibrate_live_cues({
                        "corner": args.get("turn_number"),
                        "flat_out": args.get("flat_out"),
                        "brake_delta_m": float(args.get("brake_offset_delta_m", 0.0) or 0.0),
                        "turn_in_delta_m": float(args.get("turn_in_offset_delta_m", 0.0) or 0.0),
                        "target_speed_mph": args.get("target_speed_mph"),
                        "speak": False,
                    })
                return {"ok": False, "error": "Calibration engine unavailable"}

            if name == "adjust_voice_volume":
                res_v: Dict[str, Any] = {"ok": True}
                if args.get("volume_pct") is not None and app is not None and hasattr(app, "set_voice_volume"):
                    raw_vol = max(40.0, min(250.0, float(args.get("volume_pct"))))
                    sv = app.set_voice_volume(raw_vol)
                    if isinstance(sv, dict):
                        res_v.update(sv)
                    else:
                        res_v["voice_volume_pct"] = int(round(raw_vol))
                if args.get("adaptive_mode") is not None and app is not None and hasattr(app, "set_adaptive_volume"):
                    am = app.set_adaptive_volume(args.get("adaptive_mode"))
                    if isinstance(am, dict):
                        res_v.update(am)
                    else:
                        res_v["adaptive_volume_mode"] = str(args.get("adaptive_mode"))
                return res_v

            if name == "configure_coaching_mode":
                if app is not None and hasattr(app, "configure_coaching_mode"):
                    return app.configure_coaching_mode(
                        early_overspeed_alert=args.get("early_overspeed_alert"),
                        quiet_other_corners=args.get("quiet_other_corners"),
                        verbosity=args.get("verbosity"),
                        call_corner_speed=args.get("call_corner_speed"),
                    )
                return {"ok": False, "error": "Coaching mode controller unavailable"}

            return {"ok": False, "error": f"Unknown tool: {name}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _thread_main(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._session_manager())
        except Exception:
            pass
        finally:
            self._close_audio_streams()
            try:
                loop.close()
            except Exception:
                pass

    async def _session_manager(self):
        self._out_q = asyncio.Queue(maxsize=256)
        backoff_s = 2.0
        while self._running:
            key = self._api_key
            if not key or not GENAI_AVAILABLE:
                with self._lock:
                    self._connected = False
                    self._state = "NO_API_KEY" if not key else "ERROR"
                    if not GENAI_AVAILABLE:
                        self._last_error = "Install google-genai >= 2.3.0"
                # Sleep until woken by reload_api_key or stop
                try:
                    kind, _ = await asyncio.wait_for(self._out_q.get(), timeout=1.5)
                    if kind == "reconnect":
                        backoff_s = 2.0
                except asyncio.TimeoutError:
                    pass
                continue

            with self._lock:
                self._state = "CONNECTING"
                self._last_error = ""
            try:
                await self._run_single_session(key)
                backoff_s = 2.0
            except Exception as exc:
                err_txt = str(exc or "Live connection interrupted")
                had_handle = bool(self._resumption_handle)
                if had_handle:
                    self._resumption_handle = None
                with self._lock:
                    self._connected = False
                    self._state = "ERROR"
                    self._last_error = err_txt[:160]
                self._log("GEMINI_LIVE_ERR", err_txt[:200])
                wait_s = 0.5 if had_handle else backoff_s
                if not had_handle:
                    backoff_s = min(15.0, backoff_s * 1.6)
                try:
                    kind, _ = await asyncio.wait_for(self._out_q.get(), timeout=wait_s)
                    if kind == "reconnect":
                        backoff_s = 2.0
                except asyncio.TimeoutError:
                    pass

    async def _run_single_session(self, api_key: str):
        client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            speech_config=types.SpeechConfig(
                language_code="en-US",
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.voice_name)
                ),
            ),
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                    end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                    silence_duration_ms=550,
                )
            ),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow()
            ),
            session_resumption=(
                types.SessionResumptionConfig(handle=self._resumption_handle)
                if self._resumption_handle
                else types.SessionResumptionConfig()
            ),
            system_instruction=types.Content(
                parts=[types.Part(text=build_instructor_system_prompt())]
            ),
            tools=[types.Tool(function_declarations=build_live_tool_declarations())],
        )

        # Drain stale outbound items before connecting
        if self._out_q is not None:
            while not self._out_q.empty():
                try:
                    self._out_q.get_nowait()
                except Exception:
                    break

        async with client.aio.live.connect(model=GEMINI_LIVE_MODEL, config=config) as session:
            try:
                with self._lock:
                    self._connected = True
                    self._last_error = ""
                    self._state = "LISTENING" if self._mic_enabled else "STANDBY"
                self._log("GEMINI_LIVE", f"Connected to {GEMINI_LIVE_MODEL}")
                if self._mic_enabled:
                    self._ensure_input_stream()

                stop_session = asyncio.Event()

                async def _sender():
                    while self._running and not stop_session.is_set():
                        try:
                            kind, payload = await asyncio.wait_for(self._out_q.get(), timeout=0.4)
                        except asyncio.TimeoutError:
                            continue
                        if kind == "reconnect":
                            stop_session.set()
                            return
                        if kind == "audio" and isinstance(payload, (bytes, bytearray)) and payload:
                            await session.send_realtime_input(
                                audio=types.Blob(data=bytes(payload), mime_type="audio/pcm;rate=16000")
                            )
                        elif kind == "audio_end":
                            await session.send_realtime_input(audio_stream_end=True)
                        elif kind == "checkin" and payload:
                            await session.send_realtime_input(text=str(payload))

                async def _receiver():
                    while self._running and not stop_session.is_set():
                        got_any = False
                        async for response in session.receive():
                            got_any = True
                            if not self._running or stop_session.is_set():
                                break

                            if getattr(response, "session_resumption_update", None):
                                sru = response.session_resumption_update
                                if getattr(sru, "resumable", False) and getattr(sru, "new_handle", None):
                                    self._resumption_handle = sru.new_handle

                            if getattr(response, "go_away", None):
                                stop_session.set()
                                break

                            tool_call = getattr(response, "tool_call", None)
                            if tool_call and getattr(tool_call, "function_calls", None):
                                self._driver_question_until_ts = max(float(getattr(self, "_driver_question_until_ts", 0.0) or 0.0), time.time() + 3.0)
                                ev_loop = asyncio.get_running_loop()
                                fn_resps = []
                                state_mut_tools = {
                                    "set_practice_drill", "watch_corner", "set_brake_tones",
                                    "clear_practice_drills", "calibrate_corner_cues",
                                    "adjust_voice_volume", "configure_coaching_mode",
                                }
                                for fc in tool_call.function_calls:
                                    args = dict(getattr(fc, "args", None) or {})
                                    res = await ev_loop.run_in_executor(None, self._execute_tool_call, fc.name, args)
                                    fr_kw = {"id": fc.id, "name": fc.name, "response": res}
                                    if fc.name in state_mut_tools:
                                        fr_kw["scheduling"] = "WHEN_IDLE"
                                    fn_resps.append(types.FunctionResponse(**fr_kw))
                                if fn_resps:
                                    await session.send_tool_response(function_responses=fn_resps)

                            content = getattr(response, "server_content", None)
                            if content:
                                if getattr(content, "interrupted", False) is True:
                                    with self._out_lock:
                                        self._out_buf.clear()
                                        self._model_turn_active = False
                                        self._drop_current_model_turn = False
                                    self._ai_drain_until_ts = 0.0
                                    self._driver_question_until_ts = 0.0
                                    self._flush_transcript("coach")

                                in_tr = getattr(content, "input_transcription", None)
                                if in_tr and getattr(in_tr, "text", None):
                                    self._drop_current_model_turn = False
                                    self._driver_question_until_ts = max(float(getattr(self, "_driver_question_until_ts", 0.0) or 0.0), time.time() + 3.5)
                                    self._flush_transcript("coach")
                                    self._in_transcript_buf.append(str(in_tr.text))

                                model_turn = getattr(content, "model_turn", None)
                                if model_turn and getattr(model_turn, "parts", None):
                                    self._flush_transcript("driver")
                                    self._model_turn_active = True
                                    if not getattr(self, "_drop_current_model_turn", False):
                                        for part in model_turn.parts:
                                            idata = getattr(part, "inline_data", None)
                                            if idata and getattr(idata, "data", None):
                                                self._push_output_pcm(bytes(idata.data))

                                out_tr = getattr(content, "output_transcription", None)
                                if out_tr and getattr(out_tr, "text", None):
                                    self._flush_transcript("driver")
                                    if not getattr(self, "_drop_current_model_turn", False):
                                        self._out_transcript_buf.append(str(out_tr.text))

                                if getattr(content, "turn_complete", False) is True:
                                    self._flush_transcript("driver")
                                    if getattr(self, "_drop_current_model_turn", False):
                                        self._out_transcript_buf.clear()
                                    else:
                                        self._flush_transcript("coach")
                                    self._driver_question_until_ts = 0.0
                                    with self._out_lock:
                                        self._model_turn_active = False
                                        self._drop_current_model_turn = False
                        if not got_any:
                            break

                sender_task = asyncio.create_task(_sender())
                receiver_task = asyncio.create_task(_receiver())
                done, pending = await asyncio.wait(
                    [sender_task, receiver_task],
                    return_when=asyncio.FIRST_COMPLETED,
                )
                stop_session.set()
                for p in pending:
                    p.cancel()
                for d in done:
                    exc = d.exception()
                    if exc is not None:
                        raise exc
            finally:
                self._driver_question_until_ts = 0.0
                with self._out_lock:
                    self._model_turn_active = False
                    self._drop_current_model_turn = False
                with self._lock:
                    self._connected = False
                    if self._state != "ERROR":
                        self._state = "STANDBY"
