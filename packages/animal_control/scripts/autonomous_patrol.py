#!/usr/bin/env python3
"""
Autonomous Camouflage Wildlife Search & Patrol Node (ROS 2 Humble).
Enables the mobile robot to autonomously explore the simulated forest,
scan for camouflaged deer, and visually lock onto targets using camera feedback.

States:
  1. SCAN_SWEEP      - Rotates in-place 360° to scan surrounding woodland.
  2. EXPLORE_CREEP   - Moves forward with a gentle S-curve weave to widen FOV.
  3. ALIGN_TARGET    - Rotates IN-PLACE to centre the deer within ±30 px before advancing.
  4. TRACK_TARGET    - Drives straight toward the centred deer; micro-steers only.
  5. CONFIRM_HALT    - Stops for 1 s when conf ≥ 0.85 AND dist ≤ 5.2 m; logs sighting.
  6. TURN_BOUNCE     - ATOMIC: Mandatory blind 2.8 s turn away from confirmed target.
                       Vision is completely muted during this state.
  7. DEPART_FORWARD  - ATOMIC: Straight-line 3.5 s escape drive into new sector.
                       Vision is completely muted during this state.

Bug Fixes (v3):
  A. TURN_BOUNCE is now atomic and placed at the top of control_loop() so it cannot
     be pre-empted by a fresh camera detection.
  B. DEPART_FORWARD state added after TURN_BOUNCE as a physical escape corridor —
     drives the robot ~1 m away before resuming search, preventing re-sighting of
     the same deer from behind.
  C. Deadzone is now target-to-target (candidate world coords vs logged deer coords),
     not robot-to-deer. _is_already_visited() replaced by _is_target_already_confirmed().
  D. 8-second post-confirmation cooldown (CONFIRM_COOLDOWN_S) blocks all new target
     confirmations immediately after a sighting is logged — temporal refractory period.
"""

import rclpy
from rclpy.node import Node
from geometry_msgs.msg import Twist
from nav_msgs.msg import Odometry
from std_msgs.msg import String
import json
import math
import time


class AutonomousPatrolNode(Node):
    # ── State definitions ─────────────────────────────────────────────────────
    STATE_SCAN_SWEEP      = "SCAN_SWEEP"
    STATE_EXPLORE_CREEP   = "EXPLORE_CREEP"
    STATE_ALIGN_TARGET    = "ALIGN_TARGET"
    STATE_TRACK_TARGET    = "TRACK_TARGET"
    STATE_CONFIRM_HALT    = "CONFIRM_HALT"
    STATE_TURN_BOUNCE     = "TURN_BOUNCE"
    STATE_DEPART_FORWARD  = "DEPART_FORWARD"

    # ── Tuning constants ──────────────────────────────────────────────────────
    CONF_THRESHOLD        = 0.85   # Minimum YOLO confidence to confirm a sighting
    CONFIRM_DISTANCE      = 5.2    # metres — halt & confirm within this standoff
    CONFIRM_FRAMES        = 3      # consecutive frames that must pass the gate
    ALIGN_DEADBAND_PX     = 30     # pixels: within this, skip ALIGN → go straight
    DEADZONE_RADIUS_M     = 4.0    # metres: target-to-target suppression radius
    TURN_BLIND_DURATION   = 2.8    # seconds: atomic post-confirm blind turn (~140°)
    DEPART_DURATION       = 3.5    # seconds: straight escape after turn
    INSPECT_DURATION      = 1.0    # seconds: confirmation halt duration
    CREEP_DURATION        = 9.0    # seconds per exploration leg (~2 m forward)
    SCAN_SPEED            = 0.58   # rad/s for 360° sweep
    FORWARD_SPEED         = 0.24   # m/s exploration
    APPROACH_SPEED        = 0.20   # m/s during straight-line approach
    KP_STEER              = 0.0028 # proportional yaw gain (px → rad/s)
    TURN_SPEED            = 0.65   # rad/s for TURN_BOUNCE
    CONFIRM_COOLDOWN_S    = 8.0    # seconds: post-confirmation refractory period

    def __init__(self):
        super().__init__('autonomous_patrol_node')

        # ROS parameters (kept for external launch-file overrides)
        self.declare_parameter('scan_speed',     self.SCAN_SPEED)
        self.declare_parameter('forward_speed',  self.FORWARD_SPEED)
        self.declare_parameter('stop_distance',  self.CONFIRM_DISTANCE)
        self.declare_parameter('conf_threshold', self.CONF_THRESHOLD)
        self.declare_parameter('auto_start',     True)

        self.scan_speed      = self.get_parameter('scan_speed').get_parameter_value().double_value
        self.forward_speed   = self.get_parameter('forward_speed').get_parameter_value().double_value
        self.stop_distance   = self.get_parameter('stop_distance').get_parameter_value().double_value
        self.conf_threshold  = self.get_parameter('conf_threshold').get_parameter_value().double_value

        # ── Publishers ────────────────────────────────────────────────────────
        self.cmd_vel_pub  = self.create_publisher(Twist,  '/animal_robot/cmd_vel', 10)
        self.sightings_pub = self.create_publisher(String, '/animal_patrol/confirmed_sightings', 10)

        # ── Subscribers ───────────────────────────────────────────────────────
        self.status_sub = self.create_subscription(
            String,
            '/animal_detection/detection_status',
            self.detection_status_callback,
            10
        )
        self.odom_sub = self.create_subscription(
            Odometry,
            '/animal_robot/odom',
            self.odom_callback,
            10
        )

        # ── State machine ─────────────────────────────────────────────────────
        self.state            = self.STATE_SCAN_SWEEP
        self.state_start_time = time.time()

        # ── Target telemetry (from perception node) ───────────────────────────
        self.target_acquired  = False
        self.primary_target   = None   # dict: label, confidence, distance_m, center_x, center_y
        self.last_target_time = 0.0

        # ── Consecutive-frame confirmation gate ───────────────────────────────
        self.confirm_frame_count = 0   # frames that have passed the conf+dist gate

        # ── Visual servoing ───────────────────────────────────────────────────
        self.image_center_x = 320.0    # 640 px / 2

        # ── Inspection tracking ───────────────────────────────────────────────
        self.inspection_start_time   = None
        self.inspected_targets_count = 0
        self.confirmed_sightings     = []  # list of confirmed sighting dicts

        # ── Spatial memory (target-to-target re-detection suppression) ────────
        # Each entry: {'x': float, 'y': float}  ← deer world coordinates
        self.visited_locations = []

        # ── Post-confirmation temporal cooldown ───────────────────────────────
        self.last_confirm_time = 0.0   # epoch time of most recent confirmed sighting

        # ── Robot odometry pose (best-effort) ─────────────────────────────────
        self.robot_x   = 0.0
        self.robot_y   = 0.0
        self.robot_yaw = 0.0

        # ── Control loop at 10 Hz ─────────────────────────────────────────────
        self.timer = self.create_timer(0.1, self.control_loop)

        self.get_logger().info('=' * 62)
        self.get_logger().info('🌲 AUTONOMOUS CAMOUFLAGE PATROL NODE INITIALIZED (v3)')
        self.get_logger().info(f'  Confirm gate  : conf ≥ {self.conf_threshold:.0%} AND dist ≤ {self.stop_distance} m')
        self.get_logger().info(f'  Inspect halt  : {self.INSPECT_DURATION} s')
        self.get_logger().info(f'  Deadzone r    : {self.DEADZONE_RADIUS_M} m (target-to-target)')
        self.get_logger().info(f'  Cooldown      : {self.CONFIRM_COOLDOWN_S} s post-confirmation')
        self.get_logger().info(f'  Blind turn    : {self.TURN_BLIND_DURATION} s @ {self.TURN_SPEED} rad/s (atomic)')
        self.get_logger().info(f'  Depart escape : {self.DEPART_DURATION} s @ {self.FORWARD_SPEED} m/s (atomic)')
        self.get_logger().info('  Phase 1 tracking: rotate-to-align, then straight approach')
        self.get_logger().info('  Starting initial 360° environmental scan…')
        self.get_logger().info('=' * 62)

    # ── Callbacks ─────────────────────────────────────────────────────────────

    def odom_callback(self, msg: Odometry):
        """Update robot world pose from odometry."""
        self.robot_x = msg.pose.pose.position.x
        self.robot_y = msg.pose.pose.position.y
        # Convert quaternion → yaw
        q = msg.pose.pose.orientation
        siny_cosp = 2.0 * (q.w * q.z + q.x * q.y)
        cosy_cosp = 1.0 - 2.0 * (q.y * q.y + q.z * q.z)
        self.robot_yaw = math.atan2(siny_cosp, cosy_cosp)

    def detection_status_callback(self, msg: String):
        try:
            data = json.loads(msg.data)
            self.target_acquired = data.get('target_acquired', False)
            pt = data.get('primary_target', None)
            if self.target_acquired and pt:
                self.primary_target   = pt
                self.last_target_time = time.time()
        except Exception as e:
            self.get_logger().error(f'Error parsing detection JSON: {e}')

    # ── Helpers ───────────────────────────────────────────────────────────────

    def publish_cmd(self, linear_x: float, angular_z: float):
        cmd = Twist()
        cmd.linear.x  = float(linear_x)
        cmd.angular.z = float(angular_z)
        self.cmd_vel_pub.publish(cmd)

    def _estimate_candidate_world_coords(self, target_dict: dict) -> tuple:
        """
        Estimate deer world (x, y) from robot pose + monocular bearing + range.
        bearing ≈ (cx_offset / half_width) * (HFOV / 2).
        HFOV ≈ 60° for a standard robot camera plugin.
        """
        if target_dict is None:
            return (self.robot_x, self.robot_y)
        dist   = target_dict.get('distance_m', 5.0)
        cx     = target_dict.get('center_x', 320.0)
        offset = (cx - 320.0) / 320.0          # normalised, -1…+1
        HFOV_HALF = math.radians(30.0)          # half of 60° HFOV
        bearing   = offset * HFOV_HALF
        world_bearing = self.robot_yaw + bearing
        tx = self.robot_x + dist * math.cos(world_bearing)
        ty = self.robot_y + dist * math.sin(world_bearing)
        return (round(tx, 2), round(ty, 2))

    def _is_target_already_confirmed(self, target_dict: dict) -> bool:
        """
        Return True if the candidate target's estimated world coordinates are within
        DEADZONE_RADIUS_M of any previously confirmed deer.

        Fix C: compares target-world-pos vs logged-deer-pos (not robot vs deer).
        """
        if not self.visited_locations or not target_dict:
            return False
        tx, ty = self._estimate_candidate_world_coords(target_dict)
        for loc in self.visited_locations:
            if math.hypot(tx - loc['x'], ty - loc['y']) < self.DEADZONE_RADIUS_M:
                return True
        return False

    def _confirmation_gate_passed(self) -> bool:
        """Return True when the current detection clears conf AND dist thresholds."""
        if self.primary_target is None:
            return False
        conf = self.primary_target.get('confidence', 0.0)
        dist = self.primary_target.get('distance_m', 999.0)
        return conf >= self.conf_threshold and dist <= self.stop_distance

    def _record_confirmed_sighting(self, dist: float, conf: float):
        """Log a confirmed deer sighting, publish it, add to suppression list, start cooldown."""
        self.inspected_targets_count += 1
        tx, ty = self._estimate_candidate_world_coords(self.primary_target)

        entry = {
            "id":           self.inspected_targets_count,
            "timestamp":    time.strftime("%H:%M:%S"),
            "label":        self.primary_target.get('label', 'DEER') if self.primary_target else 'DEER',
            "confidence":   round(conf, 3),
            "distance_m":   round(dist, 2),
            "world_x":      tx,
            "world_y":      ty,
        }
        self.confirmed_sightings.append(entry)

        # Suppress re-detection near this deer's world position (Fix C)
        self.visited_locations.append({'x': tx, 'y': ty})

        # Start temporal cooldown — block all new confirmations for CONFIRM_COOLDOWN_S (Fix D)
        self.last_confirm_time = time.time()

        # Publish full sightings list
        self.sightings_pub.publish(String(data=json.dumps(self.confirmed_sightings)))

        self.get_logger().info(
            f'✅ [CONFIRMED #{self.inspected_targets_count}] '
            f'{entry["label"]} | conf={conf:.0%} | dist={dist:.1f}m | '
            f'coords=({tx}, {ty}) | cooldown={self.CONFIRM_COOLDOWN_S}s'
        )

    # ── Main control loop ─────────────────────────────────────────────────────

    def control_loop(self):
        now            = time.time()
        state_elapsed  = now - self.state_start_time
        time_since_tgt = now - self.last_target_time
        # A detection is considered "fresh" for 0.8 s after the last callback
        fresh_target   = (time_since_tgt < 0.8) and (self.primary_target is not None)

        # ==============================================================
        # FIX A: TURN_BOUNCE — ATOMIC, non-interruptible.
        # Placed at the VERY TOP before any target detection logic.
        # Vision is completely muted while executing the departure turn.
        # ==============================================================
        if self.state == self.STATE_TURN_BOUNCE:
            if state_elapsed < self.TURN_BLIND_DURATION:
                self.publish_cmd(0.0, self.TURN_SPEED)
            else:
                self.get_logger().info(
                    f'🔄 Blind turn complete ({self.TURN_BLIND_DURATION}s). '
                    'Departing to new sector…'
                )
                self.state            = self.STATE_DEPART_FORWARD
                self.state_start_time = now
                self.publish_cmd(0.0, 0.0)
            return  # ← always returns; no detection logic below is reached

        # ==============================================================
        # FIX B: DEPART_FORWARD — ATOMIC escape corridor.
        # Drives straight for DEPART_DURATION seconds to physically leave
        # the confirmed deer's vicinity before resuming exploration.
        # Vision is completely muted during this state.
        # ==============================================================
        if self.state == self.STATE_DEPART_FORWARD:
            if state_elapsed < self.DEPART_DURATION:
                self.publish_cmd(self.FORWARD_SPEED, 0.0)
            else:
                self.get_logger().info(
                    f'🚀 Escape corridor complete ({self.DEPART_DURATION}s). '
                    'Resuming patrol scan in new sector…'
                )
                self.state            = self.STATE_SCAN_SWEEP
                self.state_start_time = now
                self.publish_cmd(0.0, 0.0)
            return  # ← always returns; no detection logic below is reached

        # ==============================================================
        # STATE: CONFIRM_HALT (1-second hard stop for sighting logging)
        # ==============================================================
        if self.state == self.STATE_CONFIRM_HALT:
            self.publish_cmd(0.0, 0.0)
            if self.inspection_start_time is None:
                # First tick: record sighting immediately
                dist = self.primary_target.get('distance_m', 0.0) if self.primary_target else 0.0
                conf = self.primary_target.get('confidence', 0.0) if self.primary_target else 0.0
                self._record_confirmed_sighting(dist, conf)
                self.inspection_start_time = now

            if (now - self.inspection_start_time) >= self.INSPECT_DURATION:
                self.get_logger().info(
                    f'🔄 Sighting #{self.inspected_targets_count} logged. '
                    'Executing atomic departure turn to clear FOV…'
                )
                self.state            = self.STATE_TURN_BOUNCE
                self.state_start_time = now
                self.inspection_start_time = None
                self.primary_target   = None
                self.confirm_frame_count = 0
            return

        # ==============================================================
        # FIX D: Temporal cooldown guard — suppress all new target
        # confirmations for CONFIRM_COOLDOWN_S after a sighting is logged.
        # ==============================================================
        time_since_cfm = now - self.last_confirm_time
        if time_since_cfm < self.CONFIRM_COOLDOWN_S:
            fresh_target = False

        # ==============================================================
        # FIX C: Spatial deadzone guard — suppress target if its estimated
        # world coordinates are within DEADZONE_RADIUS_M of a logged deer.
        # ==============================================================
        if fresh_target and self._is_target_already_confirmed(self.primary_target):
            self.get_logger().debug(
                'Target suppressed: within deadzone of confirmed sighting.'
            )
            fresh_target = False

        # ==============================================================
        # TRACK / ALIGN: active target detected and not yet confirmed
        # ==============================================================
        if fresh_target and self.primary_target is not None:
            cx    = self.primary_target.get('center_x', 320.0)
            dist  = self.primary_target.get('distance_m', 999.0)
            conf  = self.primary_target.get('confidence', 0.0)
            error = self.image_center_x - cx       # positive → target is left of centre

            # ── Check confirmation gate ────────────────────────────────
            if self._confirmation_gate_passed():
                self.confirm_frame_count += 1
                if self.confirm_frame_count >= self.CONFIRM_FRAMES:
                    self.get_logger().info(
                        f'🎯 CONFIRMATION GATE PASSED! '
                        f'conf={conf:.0%} dist={dist:.1f}m — switching to CONFIRM_HALT'
                    )
                    self.state            = self.STATE_CONFIRM_HALT
                    self.state_start_time = now
                    self.publish_cmd(0.0, 0.0)
                    return
            else:
                self.confirm_frame_count = 0

            # ── Phase A: ALIGN — rotate in-place until centred ─────────
            if abs(error) > self.ALIGN_DEADBAND_PX:
                if self.state != self.STATE_ALIGN_TARGET:
                    self.get_logger().info(
                        f'🦌 TARGET SPOTTED! Aligning… error={error:.0f}px '
                        f'dist={dist:.1f}m conf={conf:.0%}'
                    )
                    self.state            = self.STATE_ALIGN_TARGET
                    self.state_start_time = now

                # Pure rotation — no forward motion
                angular_z = float(self.KP_STEER * error)
                angular_z = max(min(angular_z, 0.60), -0.60)
                self.publish_cmd(0.0, angular_z)

            # ── Phase B: TRACK — drive straight with micro-steer ───────
            else:
                if self.state != self.STATE_TRACK_TARGET:
                    self.get_logger().info(
                        f'➡️  Aligned! Driving straight toward target '
                        f'dist={dist:.1f}m conf={conf:.0%}'
                    )
                    self.state            = self.STATE_TRACK_TARGET
                    self.state_start_time = now

                # Soft micro-correction only (damped gain)
                micro_steer = float(self.KP_STEER * error * 0.4)
                micro_steer = max(min(micro_steer, 0.25), -0.25)
                self.publish_cmd(self.APPROACH_SPEED, micro_steer)

            return

        # ── Target lost while in an active tracking state ─────────────
        if self.state in (self.STATE_ALIGN_TARGET, self.STATE_TRACK_TARGET):
            if time_since_tgt > 1.5:
                self.get_logger().info('Target lost/obscured. Resuming environmental sweep…')
                self.state            = self.STATE_SCAN_SWEEP
                self.state_start_time = now
                self.primary_target   = None
                self.confirm_frame_count = 0
            else:
                # Short grace: slow in-place scan toward last-seen direction
                self.publish_cmd(0.0, 0.18)
            return

        # ==============================================================
        # STATE: SCAN_SWEEP (In-Place 360° Rotational Scan)
        # ==============================================================
        if self.state == self.STATE_SCAN_SWEEP:
            scan_duration = (2.0 * math.pi) / self.scan_speed
            if state_elapsed < scan_duration:
                self.publish_cmd(0.0, self.scan_speed)
            else:
                self.get_logger().info(
                    '360° scan complete. No targets. Creeping to new sector…'
                )
                self.state            = self.STATE_EXPLORE_CREEP
                self.state_start_time = now
                self.publish_cmd(0.0, 0.0)
            return

        # ==============================================================
        # STATE: EXPLORE_CREEP (Forward with gentle S-curve FOV sweep)
        # ==============================================================
        if self.state == self.STATE_EXPLORE_CREEP:
            if state_elapsed < self.CREEP_DURATION:
                # Sinusoidal weave widens effective camera lateral coverage
                weave = 0.14 * math.sin(state_elapsed * 1.5)
                self.publish_cmd(self.forward_speed, weave)
            else:
                self.get_logger().info(
                    'Exploration leg complete. Initiating localised scan…'
                )
                self.state            = self.STATE_SCAN_SWEEP
                self.state_start_time = now
                self.publish_cmd(0.0, 0.0)
            return

    def stop_robot(self):
        self.publish_cmd(0.0, 0.0)


def main(args=None):
    rclpy.init(args=args)
    node = AutonomousPatrolNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.stop_robot()
        node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
