# AI Race Instructor (V5.9.0) — Assetto Corsa AI Racing Coach

A real-time AI driving coach, **HD Carbon-Fiber GT3 Pro Cockpit**, and **Custom Shaders Patch (CSP) 3D HUD overlay** for **Assetto Corsa**. Works with **any car** and **any track** (circuits, rovals, and point-to-point stages) by reading Assetto Corsa shared-memory telemetry at 60 Hz, learning the track spline and car grip/braking profile dynamically, and delivering spoken motorsport coaching in real time.

---

## Key Features

- **HD Carbon-Fiber GT3 Pro Cockpit (Single-Window + Tablet / 2nd Screen):**
  - 5 GPU-accelerated SVG chrome-bezel analog gauges: **Brake (Load Cell %)**, **Speed (MPH / km/h)** with recessed **Target Speed** readout & live rim target bug, **Center Tachometer (RPM × 1000)** with **12-LED GT3 sequential shift-light bar**, **Target Gear & Steering Angle**, and **Throttle (%)**.
  - Unified 4-tab interface: **Live Coach**, **Race Review**, **Lingo & HUD**, and **Diagnostics**.
  - Built-in local WebSocket server (`http://<YOUR-PC-IP>:8765`) so you can open the exact same live cockpit on an **iPad, phone, or secondary monitor** mounted to your sim rig.
- **Proactive Speed & Braking Coaching (MPH / km/h):**
  - **Corner Target Speed Callouts:** Calls out upcoming corner target speeds (e.g., *"Coming in fast, slow to 58 miles an hour, Gear 3"*) ahead of the braking zone.
  - **Two-Stage Overspeed Warnings:** Early advance heads-up before braking zones plus an urgent high-priority *"Too fast! Brake hard to X miles an hour!"* alert if you reach the braking zone without firm brake pressure.
  - **Load-Cell & Direct-Drive Coaching:** Detects brake hesitation (*"Hit harder"*), trail-braking release dumps (*"Bleed slow"*), front vs. rear lockups, spin recovery (*"Both feet in!"*), tire overheating, and track limits.
- **Lifelike HD Neural Voices:**
  - Powered by Microsoft Edge Neural TTS with next-gen natural voices (**Ava HD**, **Andrew HD**, **Brian HD**, **Emma HD**, **Ryan UK**) selectable directly from the cockpit bar — no API key required.
- **Interactive Race Review & Spoken Lap Debrief:**
  - Clickable track map with large corner numbers, **Entry / Apex / Exit Actual vs. Target Speed** cards, dual-line **Your Speed vs. Target Speed + Brake/Throttle** telemetry graphs, and one-click **`🔊 HEAR COACH REVIEW LAP`** / **`🔊 HEAR CORNER`** spoken playback.
- **In-Sim CSP 3D Overlay (`AI_Race_Instructor.lua`):**
  - Dynamic green / amber / red 3D racing line, braking & turn-in markers, 3D holographic **Ghost Car** of your fastest lap, and top HUD bar with MPH speed and large Turn numbers.

---

## Requirements

- **OS:** Windows 10 / 11 (64-bit)
- **Simulator:** **Assetto Corsa** with **Content Manager** & **Custom Shaders Patch (CSP)** installed
- **Python:** Python **3.10+** (tested on 3.10–3.14) — [python.org/downloads](https://www.python.org/downloads/) *(check **"Add Python to PATH"** during installation)*
- **Browser (for HD Pro Cockpit window):** Microsoft Edge or Google Chrome (pre-installed on Windows 10/11)

---

## Setup & Installation

### 1. Download or Clone the Repository
```powershell
git clone https://github.com/gmascagni/AI-Racing-Coach.git
cd AI-Racing-Coach
```
*(Or download the ZIP from GitHub and extract it to a folder such as `Documents\AI-Racing-Coach`.)*

### 2. Install Python Dependencies
Open PowerShell or Command Prompt inside the project folder and run:
```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```
This installs `edge-tts` (HD Neural coaching voices) and `aiohttp` (local WebSocket server for the HD Pro Cockpit).

### 3. Install the Assetto Corsa CSP Lua Overlay
Run the included installer script (or let `run_ai_race_instructor.bat` run it automatically):
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install_csp_overlay.ps1
```
Then **restart Assetto Corsa / Content Manager** so CSP detects the new Lua app:
1. Open **Content Manager → Settings → Custom Shaders Patch → GUI / Apps** (or in-game **App Shelf / Right Sidebar**).
2. Enable **AI Race Instructor**.

---

## Running the AI Race Instructor

### Option A — One-Click Launch (Recommended)
Double-click **`run_pro_cockpit.bat`** (or **`run_ai_race_instructor.bat`**):
- Starts the Python 60 Hz telemetry & coaching engine in the background.
- Opens the single **HD Carbon-Fiber Pro Cockpit** window (`960×590` compact single-monitor layout).
- Click **`DEMO SWEEP`** in the top-right corner anytime to preview the animated gauges before launching Assetto Corsa.

### Option B — Command Line
```powershell
python app.py
```
*(Pass `python app.py --legacy-tk` if you ever want to open the legacy Tkinter desktop window instead.)*

### Option C — Open on an iPad, Phone, or Second Monitor
While the app is running, look at the **`TABLET: http://<your-ip>:8765`** pill in the bottom-right corner of the cockpit and type that address into Safari/Chrome on any device connected to the same Wi-Fi network.

---

## Driving Workflow

1. **Launch Assetto Corsa** and enter any session (**Practice, Hotlap, Track Day, or Race**) with any car and track.
2. **Launch AI Race Instructor** via `run_pro_cockpit.bat`. The top readiness lamps will turn green (`AC SHARED MEMORY`, `TRACK MODEL`, `COACHING VOICE`, `LOAD CELL & DD`).
3. Click **`▶ START SESSION`** (or simply drive out of the pits / off the grid).
4. **First Lap on a New Track:** If no cached track model exists yet, drive one clean lap and the coach automatically builds and caches the track's corner geometry and target speeds.
5. **Post-Lap Review:** Switch to the **`RACE REVIEW`** tab to inspect your **Entry / Apex / Exit speed vs. Target speed** on every corner, view the dual-line speed & pedal chart, or click **`🔊 HEAR COACH REVIEW LAP`** to hear the coach talk through your biggest time-gain opportunities.
6. **Exiting Cleanly:** Click **`✕ QUIT`** in the top-right corner of the Pro Cockpit window to stop both the cockpit and background Python engine.

---

## Controls & Shortcuts

| Control | How to Trigger |
| :--- | :--- |
| **Start / Stop Session** | **`▶ START SESSION`** button in Pro Cockpit |
| **Mute / Unmute Coach Voice** | **`MUTE VOICE`** button, or wheel **L2** (Button 7/8 while stopped) |
| **Show / Hide 3D Racing Line** | **`HIDE RACING LINE`** button, **`Ctrl+L`** / **`Alt+L`**, or in-game HUD button |
| **Change Voice** | **`VOICE`** dropdown (`Ava HD`, `Andrew HD`, `Brian HD`, `Emma HD`, `Ryan UK`) + **`TEST VOICE`** |
| **Switch MPH / km/h** | **`UNITS`** dropdown (`MPH` / `km/h`) |
| **Toggle Corner Speed Callouts** | **`CALL SPEED: ON / OFF`** button |
| **Coaching Style** | **`COACHING`** dropdown (`Adaptive`, `Concise`, `Detailed`) |

---

## Running the Automated Test Suite

Verify all coaching physics, telemetry handling, voice pipeline, review analysis, and cockpit server endpoints:
```powershell
python tests\test_audit_remediation.py
python tests\test_v54.py
python tests\test_universal_coach.py
```

---

## Troubleshooting

- **I don't hear the coach:**
  - Make sure the button in the bottom bar says **`MUTE VOICE`** (meaning voice is currently **active/unmuted**).
  - Click **`TEST VOICE`** and check the **`DIAGNOSTICS`** tab for any `VOICE_STATUS` messages.
  - Ensure you have an internet connection for Microsoft Edge HD Neural voices (if offline, the app automatically falls back to Windows SAPI).
- **In-game 3D line or HUD isn't visible:**
  - Make sure **Custom Shaders Patch (CSP)** is enabled in Content Manager.
  - Re-run `install_csp_overlay.ps1` and restart Assetto Corsa so CSP rescans Lua apps.
- **Assetto Corsa stays on `WAITING FOR ASSETTO CORSA`:**
  - Enter an active driving session (sit in the car in pits or on the grid); Assetto Corsa only populates shared memory once a session is loaded.
