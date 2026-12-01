# 🦌 Quickstart Guide: Autonomous Camouflage Animal Detection

**Designed for CPU-Only Execution in Docker (ROS 2 Humble + Gazebo Classic) with Optional GPU Training & Windows Simulator Fallback**

---

## 1. Prerequisites & Docker Setup

All ROS 2, Gazebo, OpenCV, PyTorch, Ultralytics, and Flask dependencies are packaged in [Dockerfile](file:///home/kali/Desktop/animal_camouflage_detection/Dockerfile).

### Build the Image (First Time Only)
From the repository root on your host machine:
```bash
docker build -t animal_detection_ros2:humble .
```

### Start the Container
Use the provided helper script (grants X11 display access, cleans up any stale `animal_sim` container, sets `GAZEBO_MODEL_PATH=/workspace/models`, and mounts the repo at `/workspace`):
```bash
./start_docker.sh
```

Or run Docker directly:
```bash
xhost +local:root >/dev/null 2>&1 || true
docker run -it --rm \
  --name animal_sim \
  --net=host \
  --ipc=host \
  -e DISPLAY=$DISPLAY \
  -e QT_X11_NO_MITSHM=1 \
  -e LIBGL_ALWAYS_SOFTWARE=1 \
  -e GAZEBO_MODEL_DATABASE_URI="" \
  -e GAZEBO_MODEL_PATH="/workspace/models" \
  -v /tmp/.X11-unix:/tmp/.X11-unix:rw \
  -v "$(pwd)":/workspace \
  animal_detection_ros2:humble \
  bash
```

---

## 2. Build the ROS 2 Workspace (Inside Docker)

Inside the `animal_sim` container:
```bash
cd /workspace
colcon build --symlink-install
source install/setup.bash
```
*(Note: `~/.bashrc` inside the container automatically sources `/opt/ros/humble/setup.bash` and `/workspace/install/setup.bash` for new shells once built.)*

---

## 3. Running the System

### Method 1: Web Mission Control Dashboard (Recommended)

Launch the Flask Mission Control server inside Docker (or directly on a host without ROS 2 to use the built-in **Windows Native Interactive Simulator**):
```bash
./start_dashboard.sh
# Or:
python3 start_dashboard.py
# On Windows host (no Docker/ROS 2 required): double-click start_dashboard.bat
```

Open **`http://localhost:5000`** in your browser:
* **Launch / Stop Simulation**: Starts `animal_gazebo simulation.launch.py` (`recognition:=true`, `show_window:=false`). Keep **Headless Mode** checked (`gui:=false`) to save CPU and maintain a `1.0` Real-Time Factor.
* **Autonomous Patrol**: Click **Start Autonomous Patrol** to launch `autonomous_patrol.py` and track its 7-state FSM (`SCAN_SWEEP`, `EXPLORE_CREEP`, `ALIGN_TARGET`, `TRACK_TARGET`, `CONFIRM_HALT`, `TURN_BOUNCE`, `DEPART_FORWARD`).
* **Manual Teleop**: Use the on-screen 3×3 D-Pad or keyboard (`W/A/S/D`, arrow keys, `Q/E/Z/C` arcs, `Space`/`X` emergency stop).
* **Procedural World Builder**: Choose vegetation density (`low`, `medium`, `high`), deer count (`1–4`), and random seed, then click **Rebuild World** before launching.
* **Confirmed Sightings & Logs**: Watch verified detections (`conf ≥ 0.85` and `dist ≤ 5.2 m`) appear in the **Confirmed Wildlife Sightings** table and live events in the **Live Mission Terminal**.
* **Snapshot**: Click **Snapshot** to save the current HUD frame into `training/dataset/images/snapshots/`.

---

### Method 2: Command-Line ROS 2 Launch

#### Option A: One-Command All-In-One
Launches Gazebo 3D GUI, `animal_robot`, YOLO camouflage detection, and autonomous patrol together:
```bash
ros2 launch animal_gazebo simulation.launch.py gui:=true recognition:=true autonomous:=true
```

Useful launch arguments on `simulation.launch.py`:
* `gui:=true|false` — Open Gazebo 3D window (`true`) or run `gzserver` headless (`false`)
* `recognition:=true|false` — Start `animal_recognition_node`
* `autonomous:=true|false` — Start `autonomous_patrol_node`
* `show_window:=true|false` — Show (`true`) or suppress (`false`) the OpenCV HUD window
* `random_world:=true|false` — Procedurally regenerate `animal_world.world` on startup
* `seed:=<int>` — Reproducible world seed (setting `seed` automatically triggers generation)
* `density:=low|medium|high` — Forest vegetation density (default `medium`)
* `num_deer:=1|2|3|4` — Number of camouflaged deer targets (default `3`)

Example procedural benchmark launch:
```bash
ros2 launch animal_gazebo simulation.launch.py gui:=true recognition:=true autonomous:=true random_world:=true seed:=101 density:=low num_deer:=3
```

#### Option B: Step-by-Step Modular Launch (Multi-Terminal)

1. **Terminal 1 — Gazebo Simulation & Robot**
   ```bash
   ros2 launch animal_gazebo simulation.launch.py gui:=true
   ```

2. **Terminal 2 — YOLO Camouflage Recognition**
   ```bash
   docker exec -it animal_sim bash
   ros2 launch animal_recognition recognition.launch.py
   ```
   Optional parameter overrides:
   ```bash
   ros2 launch animal_recognition recognition.launch.py \
     confidence_threshold:=0.22 \
     frame_skip:=2 \
     enable_clahe_enhancement:=true \
     show_window:=true
   ```
   *(By default, `ros_recognition_yolo.py` auto-loads `training/weights/best.pt` if present, falling back to `yolov8n.pt`.)*

3. **Terminal 3 — Autonomous Patrol or Manual Teleop**
   ```bash
   docker exec -it animal_sim bash

   # Option 3a: Autonomous 7-state search & patrol
   ros2 run animal_control autonomous_patrol.py

   # Option 3b: Keyboard teleoperation
   ros2 run teleop_twist_keyboard teleop_twist_keyboard --ros-args -r cmd_vel:=/animal_robot/cmd_vel

   # Option 3c: Gamepad/Joystick bridge (/joy -> /animal_robot/cmd_vel)
   ros2 run animal_control robot_control.py
   ```

---

## 4. Live Telemetry & Rosbag Inspection

* **Detection status JSON stream**:
  ```bash
  ros2 topic echo /animal_detection/detection_status
  ```
  Sample payload:
  ```json
  {
    "fps": 14.8,
    "inference_time_ms": 58.4,
    "target_animal": "deer",
    "clahe_enabled": true,
    "target_acquired": true,
    "target_count": 1,
    "primary_target": {
      "label": "DEER",
      "confidence": 0.74,
      "distance_m": 4.1,
      "center_x": 328.0,
      "center_y": 242.0,
      "bbox": [265, 175, 391, 309]
    }
  }
  ```

* **Confirmed wildlife sightings log** (published whenever `autonomous_patrol.py` passes the `conf ≥ 0.85` & `dist ≤ 5.2 m` gate):
  ```bash
  ros2 topic echo /animal_patrol/confirmed_sightings
  ```

* **Check raw camera rate**:
  ```bash
  ros2 topic hz /rgb_cam/image_raw
  ```

* **Replay included sample rosbag** (`camouflage_run_01/`, 45 s recording):
  ```bash
  ros2 bag play camouflage_run_01
  ```

---

## 5. Dataset Generation & Model Training (Optional)

### Regenerate Synthetic Gazebo Dataset (Inside Docker)
Runs headless `gzserver` across seeds `40–49`, teleports the robot via `/set_entity_state`, captures `/rgb_cam/image_raw`, and writes YOLO labels + `debug_vis/` overlays:
```bash
cd /workspace
python3 training/generate_simulation_dataset.py --seed-start 40 --seed-end 49 --num-deer 4 --captures-per-seed 20
```
*(Or capture live camera frames manually with `python3 training/capture_dataset.py --ros-args -p auto_interval_sec:=1.0`.)*

### Fine-Tune YOLOv8n (On GPU Host)
Run on a host Python environment with CUDA PyTorch + `ultralytics` installed:
```bash
python3 training/train_camouflage_yolo.py --epochs 50 --batch 16 --imgsz 640
```
On completion, `best.pt` is automatically copied to `training/weights/best.pt`, which `animal_recognition` picks up on the next launch.

---

## 6. Key CPU & Real-Time Optimizations

1. **Shadows Disabled**: Procedural worlds set `<cast_shadows>false</cast_shadows>` with ODE `quick` solver (`iters=20`, `max_step_size=0.002`) so Gazebo runs at `1.0` RTF on laptop CPUs.
2. **Decoupled Async Inference**: `ros_recognition_yolo.py` runs YOLO in a background thread at `imgsz=320` with `frame_skip=2` (every 3rd frame) and `torch.set_num_threads(3)` so camera rendering and HUD display remain responsive (~10–15 FPS).
3. **CLAHE Camouflage Enhancement**: `4×4` tile CLAHE (`clipLimit=3.0`) on the LAB `L` channel boosts boundary micro-contrast between deer coats and oak/pine backgrounds.
4. **Monocular Range + EMA Smoothing**: Smooths bounding boxes (`alpha=0.65`, IoU `> 0.35`) and computes distance via $D \approx f_x \cdot H / h$ (`fx = 381.5 px`, `H = 1.35 m`).

---

## 7. Troubleshooting

* **Gazebo GUI won't open in Docker**: Ensure X11 access is enabled on the host (`xhost +local:root`) and `DISPLAY` is set before running `./start_docker.sh`.
* **Leftover Gazebo / ROS processes blocking restart**: Inside Docker, clear stale processes with:
  ```bash
  pkill -9 -f gzserver; pkill -9 -f gzclient; pkill -9 -f ros_recognition_yolo; pkill -9 -f autonomous_patrol
  ```
  (The dashboard's **Stop All** button performs this cleanup automatically.)
* **Robot drives slowly / Gazebo lagging**: Run Gazebo headless (`gui:=false`) from the dashboard or CLI and use `density:=low` for lighter scene geometry.
