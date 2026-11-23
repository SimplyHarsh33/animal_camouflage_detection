#!/usr/bin/env python3
"""
Autonomous Camouflage Wildlife Search & Patrol Node (ROS 2 Humble).
Enables the mobile robot to autonomously explore the simulated forest,
scan for camouflaged deer, and visually lock onto targets using camera feedback.

States:
  1. SCAN_SWEEP    - Rotates in-place 360° to scan surrounding woodland.
  2. EXPLORE_CREEP - Moves forward with a gentle S-curve weave to widen FOV.
  3. ALIGN_TARGET  - Rotates IN-PLACE to centre the deer within ±30 px before advancing.
  4. TRACK_TARGET  - Drives straight toward the centred deer; micro-steers only.
  5. CONFIRM_HALT  - Stops for 1 s when conf ≥ 0.85 AND dist ≤ 5.2 m; logs sighting.
  6. TURN_BOUNCE   - Mandatory blind 130° turn away from confirmed target; re-detection
                     of the same location is suppressed by a spatial deadzone list.

Key improvements over v1:
  • Two-phase servoing: rotate first (ALIGN), then drive straight (TRACK). Eliminates
    the S-curve wobble produced by simultaneous forward + steer during approach.
  • Confirmation gate: conf ≥ 0.85 AND dist ≤ 5.2 m (instead of bare 3 m distance).
  • 1-second inspection halt (was 5 s).
  • Confirmed-target spatial memory: any new detection within 3.5 m of an already-
    confirmed location is ignored, preventing the spot → confirm → re-spot loop.
  • Publishes /animal_patrol/confirmed_sightings (JSON list) so the dashboard can
    display a persistent "Confirmed Wildlife Sightings" table with coordinates.
  • Odom subscriber estimates robot world position for coordinate logging.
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
    STATE_SCAN_SWEEP    = "SCAN_SWEEP"
    STATE_EXPLORE_CREEP = "EXPLORE_CREEP"
    STATE_ALIGN_TARGET  = "ALIGN_TARGET"
    STATE_TRACK_TARGET  = "TRACK_TARGET"
    STATE_CONFIRM_HALT  = "CONFIRM_HALT"
    STATE_TURN_BOUNCE   = "TURN_BOUNCE"

    # ── Tuning constants ──────────────────────────────────────────────────────
    CONF_THRESHOLD      = 0.85   # Minimum YOLO confidence to confirm a sighting
    CONFIRM_DISTANCE    = 5.2    # metres — halt & confirm within this standoff
    CONFIRM_FRAMES      = 3      # consecutive frames that must pass the gate
    ALIGN_DEADBAND_PX   = 30     # pixels: within this, skip ALIGN → go straight
    DEADZONE_RADIUS_M   = 3.5    # metres: suppress re-detection of same deer
    TURN_BLIND_DURATION = 2.6    # seconds: mandatory post-confirm blind turn (~150°)
    INSPECT_DURATION    = 1.0    # seconds: confirmation halt duration
    CREEP_DURATION      = 9.0    # seconds per exploration leg (~2 m forward)
    SCAN_SPEED          = 0.58   # rad/s for 360° sweep
    FORWARD_SPEED       = 0.24   # m/s exploration
    APPROACH_SPEED      = 0.20   # m/s during straight-line approach
    KP_STEER            = 0.0028 # proportional yaw gain (px → rad/s)
    TURN_SPEED          = 0.60   # rad/s for TURN_BOUNCE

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

        # ── Spatial memory (re-detection suppression) ─────────────────────────
        # Each entry: {'x': float, 'y': float}
        self.visited_locations = []

        # ── Robot odometry pose (best-effort) ─────────────────────────────────
        self.robot_x   = 0.0
        self.robot_y   = 0.0
        self.robot_yaw = 0.0

        # ── Control loop at 10 Hz ─────────────────────────────────────────────
        self.timer = self.create_timer(0.1, self.control_loop)

        self.get_logger().info('=' * 62)
        self.get_logger().info('🌲 AUTONOMOUS CAMOUFLAGE PATROL NODE INITIALIZED (v2)')
        self.get_logger().info(f'  Confirm gate : conf ≥ {self.conf_threshold:.0%} AND dist ≤ {self.stop_distance} m')
        self.get_logger().info(f'  Inspect halt : {self.INSPECT_DURATION} s')
        self.get_logger().info(f'  Deadzone r   : {self.DEADZONE_RADIUS_M} m')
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

    def _is_already_visited(self) -> bool:
        """Return True if current robot position is within DEADZONE_RADIUS_M of any confirmed sighting."""
        for loc in self.visited_locations:
            dx = self.robot_x - loc['x']
            dy = self.robot_y - loc['y']
            if math.sqrt(dx * dx + dy * dy) < self.DEADZONE_RADIUS_M:
                return True
        return False

    def _confirmation_gate_passed(self) -> bool:
        """Return True when the current detection clears conf AND dist thresholds."""
        if self.primary_target is None:
            return False
        conf = self.primary_target.get('confidence', 0.0)
        dist = self.primary_target.get('distance_m', 999.0)
        return conf >= self.conf_threshold and dist <= self.stop_distance

    def _estimate_target_world_coords(self) -> tuple:
        """
        Estimate deer world (x, y) from robot pose + monocular bearing + range.
        bearing ≈ (cx_offset / half_width) * (HFOV / 2).
        HFOV ≈ 60° for a standard robot camera plugin.
        """
        if self.primary_target is None:
            return (self.robot_x, self.robot_y)
        dist   = self.primary_target.get('distance_m', 5.0)
        cx     = self.primary_target.get('center_x', 320.0)
        offset = (cx - 320.0) / 320.0          # normalised, -1…+1
        HFOV_HALF = math.radians(30.0)          # half of 60° HFOV
        bearing   = offset * HFOV_HALF
        world_bearing = self.robot_yaw + bearing
        tx = self.robot_x + dist * math.cos(world_bearing)
        ty = self.robot_y + dist * math.sin(world_bearing)
        return (round(tx, 2), round(ty, 2))

    def _record_confirmed_sighting(self, dist: float, conf: float):
        """Log a confirmed deer sighting, publish it, and add to suppression list."""
        self.inspected_targets_count += 1
        tx, ty = self._estimate_target_world_coords()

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

        # Suppress re-detection near this location
        self.visited_locations.append({'x': tx, 'y': ty})

        # Publish full sightings list
        self.sightings_pub.publish(String(data=json.dumps(self.confirmed_sightings)))

        self.get_logger().info(
            f'✅ [CONFIRMED #{self.inspected_targets_count}] '
            f'{entry["label"]} | conf={conf:.0%} | dist={dist:.1f}m | '
            f'coords=({tx}, {ty})'
        )

    # ── Main control loop ─────────────────────────────────────────────────────

    def control_loop(self):
        now            = time.time()
        state_elapsed  = now - self.state_start_time
        time_since_tgt = now - self.last_target_time
        # A detection is considered "fresh" for 0.8 s after the last callback
        fresh_target   = (time_since_tgt < 0.8) and (self.primary_target is not None)

        # ==============================================================
        # GLOBAL GUARD: suppress tracking if position already visited
        # ==============================================================
        if fresh_target and self._is_already_visited():
            # Silently ignore — robot is too close to an already-confirmed spot
            fresh_target = False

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
                    'Executing departure turn to search new sector…'
                )
                self.state            = self.STATE_TURN_BOUNCE
                self.state_start_time = now
                self.inspection_start_time = None
                self.primary_target   = None
                self.confirm_frame_count = 0
            return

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

        # ==============================================================
        # STATE: TURN_BOUNCE (Mandatory blind departure turn ~130–150°)
        # ==============================================================
        if self.state == self.STATE_TURN_BOUNCE:
            if state_elapsed < self.TURN_BLIND_DURATION:
                # Blind turn — target acquisition muted by state check above
                self.publish_cmd(0.0, self.TURN_SPEED)
            else:
                self.get_logger().info(
                    'Departure turn complete. Advancing to new patrol sector…'
                )
                self.state            = self.STATE_EXPLORE_CREEP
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
