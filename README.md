# 🦌 Autonomous Camouflage Animal Detection in ROS 2 + Gazebo

An autonomous wildlife perception and search-patrol simulation system built on **ROS 2 Humble** and **Gazebo Classic**. A differential-drive mobile robot equipped with a forward-facing RGB camera navigates procedurally generated forest environments, enhances low-contrast camouflaged textures using **CLAHE**, detects hidden deer in real time with a **fine-tuned YOLOv8n** model, estimates monocular range, and autonomously aligns, approaches, confirms, and logs sightings via a **7-state finite state machine (FSM)** and a **Web Mission Control Dashboard**.

> **Simulation-First Design:** Runs end-to-end on CPU inside Docker (Ubuntu 22.04 + ROS 2 Humble) with a zero-dependency **Windows Native Interactive Simulator** fallback built into the dashboard.

---

## 📌 System Highlights

| Component | Details |
|---|---|
| **Middleware & Sim** | ROS 2 Humble + Gazebo Classic (ODE physics, `real_time_factor: 1.0`, shadows disabled for CPU) |
| **Robot Platform** | `animal_robot` differential-drive UGV (`libgazebo_ros_diff_drive.so` @ 50 Hz, `rgb_cam` 640×480 @ 15 Hz, ~80° HFOV) |
| **Perception** | Fine-tuned **YOLOv8n** (`training/weights/best.pt`) + LAB **CLAHE** (`4×4`, clip `3.0`) + **EMA** box smoothing + **Monocular Pinhole** range estimation |
| **CPU Optimization** | Decoupled async inference thread, `imgsz=320`, `frame_skip=2` (every 3rd frame), `torch.set_num_threads(3)` |
| **Autonomy** | 7-state FSM (`SCAN_SWEEP` → `EXPLORE_CREEP` → `ALIGN_TARGET` → `TRACK_TARGET` → `CONFIRM_HALT` → `TURN_BOUNCE` → `DEPART_FORWARD`) with spatial deadzone & temporal cooldown |
| **Procedural Worlds** | Seeded 22×22 m forest generator (`oak_tree`, `pine_tree`, `rock`, 1–4 camouflaged `deer` with occlusion cover, randomized sun lighting) |
| **Mission Control** | Flask Web Dashboard (`http://localhost:5000`) with MJPEG HUD, WASD/QEZC/D-Pad teleop, confirmed sightings log, live terminal, and world builder |

---

## 🔁 End-to-End Pipeline & Data Flow

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                    GAZEBO SIMULATION (animal_gazebo)                    │
│  Procedural 22×22m Forest • Camouflaged Deer • animal_robot (URDF)      │
└───────────────┬─────────────────────────────────────────▲───────────────┘
                │ /rgb_cam/image_raw (640×480 @ 15 Hz)    │ /animal_robot/cmd_vel
                ▼                                         │ (Twist)
┌─────────────────────────────────────────┐               │
│  PERCEPTION NODE (animal_recognition)   │               │
│  • Async Worker (imgsz=320, skip=2)     │               │
│  • LAB CLAHE Texture Enhancement        │               │
│  • YOLOv8n (best.pt) + Noise Filtering  │               │
│  • EMA Box Smoothing + Pinhole Range    │               │
└──────┬──────────────────────────┬───────┘               │
       │ /animal_detection/       │ /animal_detection/    │
       │   annotated_image        │   detection_status    │
       │   (HUD Video)            │   (JSON Telemetry)    │
       ▼                          ▼                       │
┌──────────────────┐    ┌─────────────────────────────────┴───────────────┐
│  MISSION CONTROL │◄───│  AUTONOMOUS PATROL NODE (animal_control)        │
│  WEB DASHBOARD   │    │  • Subscribes: detection_status + /odom         │
│  (Flask :5000)   │    │  • 7-State Search, Align, Approach & Escape FSM │
│  • MJPEG Stream  │    │  • Spatial Deadzone (4.0m) + Cooldown (8.0s)    │
│  • Teleop (WASD) │    │  • Publishes: /animal_patrol/confirmed_sightings│
└──────────────────┘    └─────────────────────────────────────────────────┘
```

---

## 🗂️ Repository Structure

```text
animal_camouflage_detection/
├── README.md                              # Project overview & architecture
├── QUICKSTART.md                          # Step-by-step setup, launch, and training guide
├── Dockerfile                             # Ubuntu 22.04 + ROS 2 Humble + Gazebo + PyTorch CPU + Ultralytics
├── start_docker.sh                        # Host script to launch Docker container (`animal_sim`) with X11 GUI
├── start_dashboard.py                     # Python launcher for the Web Mission Control Dashboard (auto-opens browser)
├── start_dashboard.sh                     # Linux/Docker wrapper for start_dashboard.py
├── start_dashboard.bat                    # Windows launcher for start_dashboard.py
├── yolov8n.pt                             # Base pretrained YOLOv8n weights (fallback & training initialization)
│
├── packages/                              # ROS 2 colcon workspace packages
│   ├── animal_description/                # Robot URDF & entity spawner
│   │   ├── urdf/animal_robot.urdf         # Differential-drive chassis, wheels, caster, rgb_cam plugin
│   │   └── launch/spawn_robot.launch.py   # robot_state_publisher + gazebo_ros spawn_entity.py
│   ├── animal_gazebo/                     # Gazebo worlds, procedural generator & top-level launch
│   │   ├── launch/simulation.launch.py    # Unified launcher (world, robot, optional recognition & autonomous patrol)
│   │   ├── launch/start_world.launch.py   # gzserver/gzclient + optional procedural world generation
│   │   ├── scripts/generate_random_world.py # Seeded forest generator (Poisson-like clearance, cover, lighting)
│   │   └── worlds/animal_world.world      # Default generated SDF world
│   ├── animal_recognition/                # Real-time YOLO + CLAHE perception package
│   │   ├── launch/recognition.launch.py   # Launches animal_recognition_node with tunable ROS parameters
│   │   └── scripts/ros_recognition_yolo.py # CamouflageDetectionNode (async YOLO, EMA, pinhole range, HUD)
│   └── animal_control/                    # Autonomous patrol & joystick control package
│       ├── scripts/autonomous_patrol.py   # 7-state FSM search, visual servoing, confirmation & bounce escape
│       └── scripts/robot_control.py       # /joy -> /animal_robot/cmd_vel bridge
│
├── dashboard/                             # Web-based Mission Control GUI
│   ├── app.py                             # Flask server, ROS 2 bridge, MJPEG streamer, Windows native simulator
│   └── templates/index.html               # Dark-mode Mission Control UI (HUD, D-pad, world gen, sightings, logs)
│
├── models/                                # Gazebo 3D models & texture synthesis scripts
│   ├── deer/                              # Primary target (OBJ mesh + camouflaged woodland texture)
│   ├── fox/, rabbit/, leopard/, snake/    # Additional wildlife SDF models
│   ├── oak_tree/, pine_tree/, rock/       # Forest foliage & occlusion cover props
│   ├── ground_plane/, person_standing/, sun/
│   ├── setup_realistic_models.py          # Downloads/configures 3D OBJ/DAE models & SDF definitions
│   └── setup_camouflage_textures.py       # Synthesizes dappled deer camouflage & forest_floor textures
│
├── training/                              # Gazebo-in-the-loop dataset generation & YOLOv8 fine-tuning
│   ├── generate_simulation_dataset.py     # Headless Gazebo teleportation capture + 3D-to-2D YOLO bbox projection
│   ├── capture_dataset.py                 # Live /rgb_cam/image_raw frame capture node
│   ├── train_camouflage_yolo.py           # GPU fine-tuning script (AdamW, AMP FP16, camouflage augmentations)
│   ├── dataset/                           # Generated YOLO dataset (data.yaml, images/{train,val}, labels/{train,val})
│   ├── weights/                           # Exported model weights (best.pt, last.pt)
│   └── runs/deer_camouflage/              # Ultralytics training logs, plots, confusion matrix & results.csv
│
└── camouflage_run_01/                     # Recorded ROS 2 sqlite3 rosbag (45 s, 910 msgs)
```

---

## 📦 ROS 2 Packages & Core Modules

### 1. `animal_description` — Robot & Sensor Model
* **`animal_robot.urdf`**:
  * **Chassis & Drive**: `0.22 × 0.12 × 0.06 m` (`3.0 kg`), wheel separation `0.12 m`, wheel diameter `0.07 m`, front caster sphere (`0.015 m`). Controlled via `libgazebo_ros_diff_drive.so` in namespace `/animal_robot`.
  * **Camera Sensor**: Mounted forward at `(0.10, 0.0, 0.08)` relative to `chassis` (plus `0.10 m` spawn `z` = `0.18 m` lens height). Publishes `640×480` `R8G8B8` frames at `15.0 Hz` with `1.3962634 rad` (~80°) HFOV.

### 2. `animal_gazebo` — Procedural World & Simulation Orchestration
* **`generate_random_world.py`**: Synthesizes a `22×22 m` enclosed forest SDF (`animal_world.world`) with configurable `--seed`, `--density` (`low`: 20 trees / 14 rocks, `medium`: 36 / 24, `high`: 54 / 36), and `--num-deer` (1–4). Places deer across **Close** (`2.8–4.2 m`), **Medium** (`4.8–6.8 m`), **Far** (`7.2–9.5 m`), and **Flank** (`5.0–8.0 m`) tiers with sightline and flank occlusion cover (`rock`, `oak_tree`, `pine_tree`), randomized sun azimuth/elevation, and `2.0 m` robot spawn clearance.
* **`simulation.launch.py`**: Launches Gazebo (`start_world.launch.py`), spawns `animal_robot` (`spawn_robot.launch.py`), and optionally starts `animal_recognition` (`recognition:=true`) and `autonomous_patrol.py` (`autonomous:=true`).

### 3. `animal_recognition` — Camouflage Perception Pipeline
* **`ros_recognition_yolo.py` (`CamouflageDetectionNode`)**:
  1. **Model Resolution**: Auto-loads `training/weights/best.pt` (with fallback candidates including `yolov8n.pt`).
  2. **Async Worker Architecture**: Subscribes to `/rgb_cam/image_raw` without blocking the ROS 2 callback; runs inference in a background thread every `(frame_skip + 1)`-th frame (`frame_skip=2` by default) at `inference_imgsz=320` using 3 PyTorch CPU threads.
  3. **Camouflage Preprocessing**: Applies **CLAHE** (`clipLimit=3.0`, `tileGridSize=(4, 4)`) on the LAB `L` luminance channel to separate camouflaged fur edges from bark and foliage.
  4. **Taxonomy & Noise Filtering**: Maps single-class custom models or COCO ungulate classes (`deer`, `horse`, `giraffe`, `cow`, etc.) to `DEER`, and suppresses spurious foliage detections (`bird`, `potted plant`, etc.) below `0.65` confidence.
  5. **Temporal EMA & Monocular Range**: Smooths bounding boxes with Exponential Moving Average (`alpha=0.65`, IoU `> 0.35`) and estimates distance via the pinhole model:
     $$D = \text{clamp}\!\left(\frac{f_x \cdot H_{\text{deer}}}{h_{\text{px}}},\; 0.8,\; 25.0\right), \quad f_x = 381.5\text{ px},\; H_{\text{deer}} = 1.35\text{ m}$$
  6. **Outputs**: Tactical HUD stream on `/animal_detection/annotated_image` and structured JSON on `/animal_detection/detection_status` (plus optional OpenCV window when `show_window:=true`).

### 4. `animal_control` — Autonomous Patrol FSM & Teleop
* **`autonomous_patrol.py` (`AutonomousPatrolNode`, 10 Hz)**:
  * **`SCAN_SWEEP`**: In-place 360° rotation (`0.58 rad/s`).
  * **`EXPLORE_CREEP`**: Forward exploration (`0.24 m/s`, `9.0 s`) with sinusoidal weave (`0.14 * sin(1.5t)`) to widen FOV coverage.
  * **`ALIGN_TARGET`**: Pure in-place rotation (`Kp = 0.0028`, capped `±0.60 rad/s`) until target center is within `±30 px`.
  * **`TRACK_TARGET`**: Straight-line approach (`0.20 m/s`) with damped micro-steering (`0.4 × Kp`, capped `±0.25 rad/s`).
  * **`CONFIRM_HALT`**: Requires `conf ≥ 0.85` and `dist ≤ 5.2 m` for `3` consecutive ticks; halts for `1.0 s` and publishes the sighting to `/animal_patrol/confirmed_sightings`.
  * **`TURN_BOUNCE` & `DEPART_FORWARD`**: Atomic vision-muted escape sequence (`2.8 s` blind turn at `0.65 rad/s` + `3.5 s` straight drive at `0.24 m/s`), combined with an `8.0 s` post-confirmation cooldown and a `4.0 m` target-to-target world-coordinate deadzone to prevent re-logging the same animal.
* **`robot_control.py` (`JoySubscriber`)**: Bridges `/joy` (`sensor_msgs/Joy`) axes to `/animal_robot/cmd_vel`.

### 5. `dashboard/` — Mission Control Web Interface
* **`app.py` & `index.html`**: Serves a real-time web console at `http://localhost:5000`:
  * **Dual Mode**: Uses live ROS 2 topics & subprocess orchestration when ROS 2 is available, or falls back to `VirtualForestSimulation` (a built-in 2.5D perspective forest simulator with autonomous FSM) on non-ROS hosts such as Windows.
  * **Controls & Telemetry**: 1-click simulation start/stop (headless or 3D GUI), autonomous patrol toggle, 3×3 D-pad + simultaneous keyboard steering (`W/A/S/D`, `Q/E/Z/C`, `Space`), procedural world rebuilds, snapshot capture (`training/dataset/images/snapshots/`), confirmed sightings table, and live event console.

---

## 🧠 Dataset & Training Pipeline

### Gazebo-in-the-Loop Dataset (`training/generate_simulation_dataset.py`)
Automates synthetic dataset creation directly inside headless Gazebo:
1. Generates procedural worlds across seeds `40–49` (4 camouflaged deer per world).
2. Injects `libgazebo_ros_state.so` and teleports `animal_robot` via `/set_entity_state` to **Close** (`2.5–3.5 m`), **Medium** (`4.0–6.0 m`), **Far** (`6.0–8.0 m`), **Flank** (`3.0–5.0 m`), and **Sweep** viewpoints.
3. Captures `/rgb_cam/image_raw` frames and projects each deer's `1.4 × 0.6 × 1.4 m` 3D collision box into normalized YOLO labels (`class 0: deer`).
* Current dataset in `training/dataset/`: **134 training** images/labels (seeds 40–47) and **38 validation** images/labels (seeds 48–49).

### Fine-Tuning Results (`training/train_camouflage_yolo.py`)
Fine-tuned from `yolov8n.pt` on GPU (`imgsz=640`, `batch=16`, `AdamW`, `lr0=0.001`, AMP FP16, mosaic/mixup/copy-paste/random-erasing/HSV augmentations). From `training/runs/deer_camouflage/results.csv` (30 epochs):

| Metric | Best (Epoch 21) | Final (Epoch 30) |
|---|---|---|
| **mAP@50** | `0.6095` | `0.5986` |
| **mAP@50–95** | `0.3489` | `0.3416` |
| **Precision** | `0.8064` | `0.9599` |
| **Recall** | `0.5306` | `0.4885` |

Exported weights live at [training/weights/best.pt](file:///home/kali/Desktop/animal_camouflage_detection/training/weights/best.pt) and are automatically loaded by `animal_recognition`.

---

## 📡 ROS 2 Topics Reference

| Topic | Type | Publisher → Subscriber |
|---|---|---|
| `/rgb_cam/image_raw` | `sensor_msgs/Image` | Gazebo Camera → `CamouflageDetectionNode`, `DashboardROSNode` (fallback) |
| `/rgb_cam/camera_info` | `sensor_msgs/CameraInfo` | Gazebo Camera |
| `/animal_detection/annotated_image` | `sensor_msgs/Image` | `CamouflageDetectionNode` → `DashboardROSNode` (MJPEG stream) |
| `/animal_detection/detection_status` | `std_msgs/String` (JSON) | `CamouflageDetectionNode` → `AutonomousPatrolNode`, `DashboardROSNode` |
| `/animal_robot/odom` | `nav_msgs/Odometry` | Gazebo DiffDrive → `AutonomousPatrolNode` |
| `/animal_robot/cmd_vel` | `geometry_msgs/Twist` | `AutonomousPatrolNode` / `DashboardROSNode` / `JoySubscriber` → Gazebo DiffDrive |
| `/animal_patrol/confirmed_sightings` | `std_msgs/String` (JSON) | `AutonomousPatrolNode` → `DashboardROSNode` |

---

## 🚀 Getting Started

See **[QUICKSTART.md](file:///home/kali/Desktop/animal_camouflage_detection/QUICKSTART.md)** for full instructions covering:
* Docker build & launch (`./start_docker.sh`)
* `colcon build --symlink-install`
* Launching via the **Web Mission Control Dashboard** (`python3 start_dashboard.py`) or **Modular ROS 2 CLI**
* Procedural world benchmarks, dataset regeneration, and GPU model retraining

---

## 🔧 Core Dependencies

Handled automatically inside the Docker container ([Dockerfile](file:///home/kali/Desktop/animal_camouflage_detection/Dockerfile)):
* **ROS 2 Humble** (`ros-humble-desktop-full`, `gazebo-ros-pkgs`, `gazebo-msgs`, `cv-bridge`, `robot-state-publisher`, `xacro`, `teleop-twist-keyboard`, `joy`)
* **Deep Learning & Vision**: PyTorch (CPU in Docker), `ultralytics` (YOLOv8), `opencv-python`, `numpy<2.0.0`, `scipy`, `Pillow`
* **Dashboard & Utilities**: `flask`, `PyYAML`, `matplotlib`, `seaborn`, `tqdm`, `requests`

---

*Simulation Only — No Physical Hardware Required.*
