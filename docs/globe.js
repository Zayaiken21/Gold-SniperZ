// Gold SniperZ — central neural globe.
// The globe never decides on its own that something happened. app.js calls
// setPhase() and pulse() only in response to backend events, so every animation
// corresponds to a real operation (see README, "Globe ↔ backend mapping").
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

const COLORS = {
  cyan: new THREE.Color("#00e5ff"),
  blue: new THREE.Color("#2f6bff"),
  violet: new THREE.Color("#b04dff"),
  magenta: new THREE.Color("#ff3fd0"),
  amber: new THREE.Color("#ffb020"),
  white: new THREE.Color("#e2e8f0"),
  dim: new THREE.Color("#1e293b"),
  red: new THREE.Color("#f43f5e"),
};

// The globe never stops turning, even when disconnected or in an emergency.
// Phases can slow it or speed it up, but never below this floor.
const MIN_MOTION = 0.9;
// Global tempo multiplier for rings, globe spin, scan front and signal particles.
const SPEED_BOOST = 1.6;

// Speed multiplier and emphasis per backend phase.
const PHASE_PROFILE = {
  IDLE: { speed: 1.0, scan: 0.0, edge: 0.15 },
  SCANNING: { speed: 1.2, scan: 1.0, edge: 0.2 },
  ANALYZING: { speed: 1.0, scan: 0.4, edge: 0.7 },
  SETUP_DETECTED: { speed: 0.9, scan: 0.2, edge: 0.45 },
  RISK_CHECK: { speed: 0.8, scan: 0.1, edge: 0.3 },
  PREPARING: { speed: 0.35, scan: 0.0, edge: 0.5 },
  EXECUTING: { speed: 0.6, scan: 0.0, edge: 0.6 },
  TRADE_OPENED: { speed: 0.8, scan: 0.0, edge: 0.4 },
  MONITORING: { speed: 0.9, scan: 0.0, edge: 0.2 },
  CLOSING: { speed: 0.7, scan: 0.0, edge: 0.4 },
  DISCONNECTED: { speed: 0.2, scan: 0.0, edge: 0.0 },
  EMERGENCY: { speed: 0.5, scan: 0.0, edge: 0.1 },
};

export class NeuralGlobe {
  constructor(container, { nodeCount = 520, particleCount = 180 } = {}) {
    this.container = container;
    this.connected = false;
    this.phase = "IDLE";
    this.profile = PHASE_PROFILE.IDLE;
    this.emergency = false;
    this.monitoring = false;
    this.monitorMode = "LIVE";
    this.effects = [];
    this.scanLevel = 0;
    this.time = 0;

    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(42, 1, 0.1, 100);
    this.camera.position.set(0, 0.6, 3.4);

    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setClearColor(0x000000, 0);
    container.appendChild(this.renderer.domElement);

    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.enablePan = false;
    this.controls.minDistance = 2.2;
    this.controls.maxDistance = 5.2;

    this.root = new THREE.Group();
    this.scene.add(this.root);

    this._buildNodes(nodeCount);
    this._buildEdges();
    this._buildParticles(particleCount);
    this._buildShell();
    this._buildRings();
    this._buildAtmosphere();
    this._buildStars(420);

    this._resizeObserver = new ResizeObserver(() => this.resize());
    this._resizeObserver.observe(container);
    this.resize();

    this._raf = null;
    this._last = performance.now();
    this._loop = this._loop.bind(this);
    this._raf = requestAnimationFrame(this._loop);
    document.addEventListener("visibilitychange", () => {
      this._last = performance.now();
    });
  }

  // ------------------------------------------------------------ construction
  _buildNodes(count) {
    const positions = new Float32Array(count * 3);
    const normals = [];
    const golden = Math.PI * (3 - Math.sqrt(5));
    for (let i = 0; i < count; i++) {
      const y = 1 - (i / (count - 1)) * 2;
      const r = Math.sqrt(1 - y * y);
      const theta = golden * i;
      const n = new THREE.Vector3(Math.cos(theta) * r, y, Math.sin(theta) * r);
      normals.push(n);
      // Slight radial jitter gives depth without clutter.
      const radius = 1.0 + (Math.sin(i * 12.9898) * 0.5 + 0.5) * 0.03;
      positions.set([n.x * radius, n.y * radius, n.z * radius], i * 3);
    }
    this.nodeNormals = normals;
    // Each node is tinted from violet (bottom) to cyan (top) for a layered, neural look.
    this.nodeTints = normals.map((n, i) => {
      if (i % 9 === 4) return COLORS.amber.clone();
      if (i % 6 === 1) return COLORS.magenta.clone();
      return COLORS.violet.clone().lerp(COLORS.cyan, (n.y + 1) / 2);
    });
    this.nodeBase = new Float32Array(count);
    this.nodeLevel = new Float32Array(count);
    this.nodeTarget = new Float32Array(count);
    for (let i = 0; i < count; i++) {
      this.nodeBase[i] = 0.35 + 0.65 * ((Math.sin(i * 7.31) * 0.5 + 0.5));
    }
    const colors = new Float32Array(count * 3);
    const geom = new THREE.BufferGeometry();
    geom.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    geom.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    this.nodeColors = colors;
    this.nodePoints = new THREE.Points(
      geom,
      new THREE.PointsMaterial({ size: 0.05, vertexColors: true, map: this._glowTexture(), transparent: true, opacity: 0.95,
        depthWrite: false, blending: THREE.AdditiveBlending, sizeAttenuation: true }),
    );
    this.root.add(this.nodePoints);
    this.nodeCount = count;
  }

  _buildEdges() {
    const pts = this.nodePoints.geometry.getAttribute("position");
    const n = this.nodeCount;
    const seen = new Set();
    const segs = [];
    for (let i = 0; i < n; i++) {
      const dists = [];
      for (let j = 0; j < n; j++) {
        if (i === j) continue;
        const dx = pts.getX(i) - pts.getX(j);
        const dy = pts.getY(i) - pts.getY(j);
        const dz = pts.getZ(i) - pts.getZ(j);
        dists.push([dx * dx + dy * dy + dz * dz, j]);
      }
      dists.sort((a, b) => a[0] - b[0]);
      for (let k = 0; k < 3; k++) {
        const j = dists[k][1];
        const key = i < j ? `${i}-${j}` : `${j}-${i}`;
        if (!seen.has(key)) {
          seen.add(key);
          segs.push([i, j]);
        }
      }
    }
    this.edges = segs;
    const positions = new Float32Array(segs.length * 6);
    const colors = new Float32Array(segs.length * 6);
    segs.forEach(([a, b], e) => {
      positions.set([pts.getX(a), pts.getY(a), pts.getZ(a), pts.getX(b), pts.getY(b), pts.getZ(b)], e * 6);
    });
    const geom = new THREE.BufferGeometry();
    geom.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    geom.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    this.edgeColors = colors;
    this.edgeLevel = new Float32Array(segs.length);
    this.edgeLines = new THREE.LineSegments(
      geom,
      new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.9,
        depthWrite: false, blending: THREE.AdditiveBlending }),
    );
    this.root.add(this.edgeLines);
  }

  _buildParticles(count) {
    this.particles = [];
    const positions = new Float32Array(count * 3);
    const colors = new Float32Array(count * 3);
    const palette = [COLORS.cyan, COLORS.magenta, COLORS.amber, COLORS.violet];
    for (let i = 0; i < count; i++) {
      this.particles.push({ edge: Math.floor(Math.random() * this.edges.length), t: Math.random(),
        speed: 0.15 + Math.random() * 0.3, dir: Math.random() < 0.5 ? 1 : -1 });
      const c = palette[i % palette.length];
      colors.set([c.r, c.g, c.b], i * 3);
    }
    const geom = new THREE.BufferGeometry();
    geom.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    geom.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    this.particlePositions = positions;
    this.particlePoints = new THREE.Points(
      geom,
      new THREE.PointsMaterial({ size: 0.11, vertexColors: true, map: this._glowTexture(), transparent: true, opacity: 0.95,
        depthWrite: false, blending: THREE.AdditiveBlending }),
    );
    this.root.add(this.particlePoints);
  }

  _buildShell() {
    const wire = new THREE.Mesh(
      new THREE.SphereGeometry(0.985, 28, 18),
      new THREE.MeshBasicMaterial({ color: COLORS.blue, wireframe: true, transparent: true, opacity: 0.07 }),
    );
    this.root.add(wire);
  }

  _ringLine(radius, segments = 192, color = COLORS.blue, opacity = 0.35) {
    const pts = [];
    for (let i = 0; i <= segments; i++) {
      const a = (i / segments) * Math.PI * 2;
      pts.push(new THREE.Vector3(Math.cos(a) * radius, 0, Math.sin(a) * radius));
    }
    const geom = new THREE.BufferGeometry().setFromPoints(pts);
    return new THREE.Line(geom, new THREE.LineBasicMaterial({ color, transparent: true, opacity }));
  }

  _anchorDot(angle, radius, color) {
    const geom = new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(Math.cos(angle) * radius, 0, Math.sin(angle) * radius),
    ]);
    return new THREE.Points(geom, new THREE.PointsMaterial({ size: 0.06, color, transparent: true,
      opacity: 0.9, depthWrite: false, blending: THREE.AdditiveBlending }));
  }

  _buildRings() {
    // Three orbital paths: own tilt, radius, speed and direction.
    this.orbits = [
      { group: new THREE.Group(), radius: 1.22, speed: 0.12, tilt: [0.45, 0, 0.15], color: COLORS.cyan },
      { group: new THREE.Group(), radius: 1.38, speed: -0.075, tilt: [0, 0.9, -0.6], color: COLORS.blue },
      { group: new THREE.Group(), radius: 1.55, speed: 0.05, tilt: [-0.95, 0.2, 0.5], color: COLORS.violet },
    ];
    this.orbits.forEach((o, idx) => {
      o.group.rotation.set(...o.tilt);
      o.line = this._ringLine(o.radius, 192, o.color, 0.28);
      o.group.add(o.line);
      // Subtle 3 / 6 / 9 anchors on the first orbit only.
      if (idx === 0) {
        o.anchors = [
          this._anchorDot(0, o.radius, COLORS.cyan),              // 3 o'clock
          this._anchorDot(-Math.PI / 2, o.radius, COLORS.violet), // 6 o'clock
          this._anchorDot(Math.PI, o.radius, COLORS.blue),        // 9 o'clock
        ];
        o.anchors.forEach((a) => o.group.add(a));
      }
      this.root.add(o.group);
    });

    // Persistent monitor indicator rides the second orbit while a position is open.
    const dotGeom = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(1.38, 0, 0)]);
    this.monitorDot = new THREE.Points(dotGeom, new THREE.PointsMaterial({ size: 0.075, color: COLORS.white,
      transparent: true, opacity: 0, depthWrite: false, blending: THREE.AdditiveBlending }));
    this.orbits[1].group.add(this.monitorDot);
  }

  _buildAtmosphere() {
    const size = 256;
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = size;
    const ctx = canvas.getContext("2d");
    const g = ctx.createRadialGradient(size / 2, size / 2, size * 0.28, size / 2, size / 2, size / 2);
    g.addColorStop(0, "rgba(34,211,238,0.0)");
    g.addColorStop(0.55, "rgba(34,211,238,0.18)");
    g.addColorStop(0.8, "rgba(59,130,246,0.08)");
    g.addColorStop(1, "rgba(59,130,246,0.0)");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, size, size);
    const tex = new THREE.CanvasTexture(canvas);
    this.atmosphere = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true,
      depthWrite: false, blending: THREE.AdditiveBlending }));
    this.atmosphere.scale.set(3.6, 3.6, 1);
    this.scene.add(this.atmosphere);
  }

  // Soft round sprite used by every point so nodes and signals glow instead of looking square.
  _glowTexture() {
    if (this._glowTex) return this._glowTex;
    const size = 64;
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = size;
    const ctx = canvas.getContext("2d");
    const g = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
    g.addColorStop(0, "rgba(255,255,255,1)");
    g.addColorStop(0.25, "rgba(255,255,255,0.75)");
    g.addColorStop(0.55, "rgba(255,255,255,0.18)");
    g.addColorStop(1, "rgba(255,255,255,0)");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, size, size);
    this._glowTex = new THREE.CanvasTexture(canvas);
    return this._glowTex;
  }

  // Distant background starfield: cosmetic depth only, not tied to any backend data.
  _buildStars(count) {
    const positions = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      const dir = this._randomDir();
      const r = 12 + Math.random() * 12;
      positions.set([dir.x * r, dir.y * r, dir.z * r], i * 3);
    }
    const geom = new THREE.BufferGeometry();
    geom.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    this.stars = new THREE.Points(geom, new THREE.PointsMaterial({ size: 0.09, color: COLORS.white,
      map: this._glowTexture(), transparent: true, opacity: 0.5, depthWrite: false,
      blending: THREE.AdditiveBlending, sizeAttenuation: true }));
    this.scene.add(this.stars);
  }

  // ------------------------------------------------------------- public API
  resize() {
    const w = Math.max(1, this.container.clientWidth);
    const h = Math.max(1, this.container.clientHeight);
    this.renderer.setSize(w, h, false);
    this.renderer.domElement.style.width = "100%";
    this.renderer.domElement.style.height = "100%";
    this.camera.aspect = w / h;
    // Frame the globe so its full orbit fits the box in both directions,
    // on phones and on wide desktop windows alike.
    const halfFov = THREE.MathUtils.degToRad(this.camera.fov / 2);
    const limiting = Math.min(1, w / h);
    const distance = 1.5 / (Math.tan(halfFov) * limiting);
    this.camera.position.z = THREE.MathUtils.clamp(distance, 3.0, 5.0);
    this.camera.updateProjectionMatrix();
  }

  setConnected(connected) {
    this.connected = connected;
    this._applyEmergencyOrConnection();
  }

  setEmergency(active) {
    this.emergency = active;
    this._applyEmergencyOrConnection();
  }

  setPhase(phase) {
    this.phase = phase in PHASE_PROFILE ? phase : "IDLE";
    this.profile = PHASE_PROFILE[this.phase];
    this._applyEmergencyOrConnection();
  }

  setMonitoring(active, mode = "LIVE") {
    this.monitoring = active;
    this.monitorMode = mode;
    this.monitorDot.material.opacity = active ? 0.95 : 0;
    this.monitorDot.material.color = mode === "PAPER" ? COLORS.violet : COLORS.white;
  }

  // Transient effects. Only called from app.js on the matching backend event.
  pulse(kind) {
    const now = this.time;
    if (kind === "setup") {
      this.effects.push({ kind, start: now, dur: 1.6, dir: this._randomDir() });
    } else if (kind === "risk") {
      this.effects.push({ kind, start: now, dur: 1.8 });
    } else if (kind === "energy") {
      this.effects.push({ kind, start: now, dur: 1.5 });
    } else if (kind === "confirm") {
      this.effects.push({ kind, start: now, dur: 1.4 });
    }
  }

  // --------------------------------------------------------------- internals
  _applyEmergencyOrConnection() {
    if (!this.connected) {
      this.profile = PHASE_PROFILE.DISCONNECTED;
    } else if (this.emergency) {
      this.profile = PHASE_PROFILE.EMERGENCY;
    } else {
      this.profile = PHASE_PROFILE[this.phase] || PHASE_PROFILE.IDLE;
    }
    const disconnected = !this.connected;
    this.particlePoints.visible = true;
    this.particlePoints.material.opacity = disconnected ? 0.45 : 0.95;
    this.edgeLines.material.opacity = disconnected ? 0.3 : 0.9;
    this.nodePoints.material.opacity = disconnected ? 0.35 : 0.95;
    this.atmosphere.material.opacity = disconnected ? 0.35 : 1.0;
  }

  _randomDir() {
    const v = new THREE.Vector3(Math.random() * 2 - 1, Math.random() * 2 - 1, Math.random() * 2 - 1);
    return v.normalize();
  }

  _loop(now) {
    const dt = Math.min(0.05, (now - this._last) / 1000);
    this._last = now;
    this.time += dt;
    this.controls.update();
    this._animate(dt);
    this.renderer.render(this.scene, this.camera);
    this._raf = requestAnimationFrame(this._loop);
  }

  _animate(dt) {
    const p = this.profile;
    const t = this.time;

    // Motion is continuous: phases adjust the speed, but it never drops below MIN_MOTION.
    const motion = Math.max(p.speed, MIN_MOTION) * SPEED_BOOST;

    // Orbital rings: independent speeds and directions.
    this.orbits.forEach((o) => {
      o.group.rotation.y += o.speed * motion * dt;
    });
    if (this.monitoring && this.connected) {
      const a = t * 0.9;
      this.monitorDot.position.set(Math.cos(a) * 1.38, 0, Math.sin(a) * 1.38);
    }

    // Globe rotation (always on).
    this.root.rotation.y += 0.13 * motion * dt;
    this.stars.rotation.y += 0.02 * motion * dt;

    // Scanning progresses node by node (illumination front).
    const scanRate = p.scan * 1.4;
    this.scanLevel = (this.scanLevel + scanRate * dt) % (this.nodeCount + 80);
    const front = Math.floor(this.scanLevel);

    // Node targets: base breathing + scan front + effects.
    for (let i = 0; i < this.nodeCount; i++) {
      let target = this.connected ? this.nodeBase[i] * 0.45 + 0.12 : 0.12;
      if (p.scan > 0 && this.connected) {
        const d = Math.abs(i - front);
        if (d < 40) target += (1 - d / 40) * 0.7 * p.scan;
      }
      target += this.connected
        ? 0.18 * Math.sin(t * 2.1 - this.nodeNormals[i].y * 5 + i * 0.37)
        : 0.06 * Math.sin(t * 0.8 + i * 0.37);
      this.nodeTarget[i] = target;
    }

    // Effects: each modifies the nodes it touches.
    this.effects = this.effects.filter((e) => t - e.start < e.dur);
    const ringEffects = [];
    for (const e of this.effects) {
      const k = (t - e.start) / e.dur; // 0..1
      const env = Math.sin(Math.PI * k);
      if (e.kind === "setup") {
        for (let i = 0; i < this.nodeCount; i++) {
          const d = this.nodeNormals[i].dot(e.dir);
          const cone = Math.max(0, d - 0.35) * 1.6;
          this.nodeTarget[i] += cone * env * 1.2;
        }
      } else if (e.kind === "energy") {
        const front2 = -1 + 2 * k;
        for (let i = 0; i < this.nodeCount; i++) {
          const d = Math.abs(this.nodeNormals[i].y - front2);
          if (d < 0.12) this.nodeTarget[i] += (1 - d / 0.12) * 0.9;
        }
      } else if (e.kind === "risk" || e.kind === "confirm") {
        ringEffects.push(e);
      }
    }
    // Smooth node brightness toward targets.
    const ease = 1 - Math.exp(-dt * 6);
    for (let i = 0; i < this.nodeCount; i++) {
      this.nodeLevel[i] += (this.nodeTarget[i] - this.nodeLevel[i]) * ease;
      const lvl = Math.min(1.9, this.nodeLevel[i]);
      const c = this.connected ? this.nodeTints[i] : COLORS.dim;
      const mix = this.emergency && this.connected ? COLORS.red : c;
      this.nodeColors[i * 3] = mix.r * lvl;
      this.nodeColors[i * 3 + 1] = mix.g * lvl;
      this.nodeColors[i * 3 + 2] = mix.b * lvl;
    }
    this.nodePoints.geometry.attributes.color.needsUpdate = true;

    // Edges brighten with phase emphasis and where both ends are lit.
    for (let e = 0; e < this.edges.length; e++) {
      const [a, b] = this.edges[e];
      const lit = (this.nodeLevel[a] + this.nodeLevel[b]) * 0.5;
      const wave = Math.max(0, Math.sin(t * 2.4 - (this.nodeNormals[a].y + this.nodeNormals[b].y) * 2.5));
      const lvl = (this.connected ? p.edge * 0.5 + 0.1 : 0.05) + lit * 0.35 + (this.connected ? 0.3 * wave : 0.05 * wave);
      const col = this.emergency && this.connected ? COLORS.red : (this.connected ? COLORS.blue : COLORS.dim);
      for (let v = 0; v < 2; v++) {
        this.edgeColors[e * 6 + v * 3] = col.r * lvl;
        this.edgeColors[e * 6 + v * 3 + 1] = col.g * lvl;
        this.edgeColors[e * 6 + v * 3 + 2] = col.b * lvl;
      }
    }
    this.edgeLines.geometry.attributes.color.needsUpdate = true;

    // Particles travel along edges (information flow) only while connected.
    {
      const pace = this.connected ? 1 : 0.3;
      for (let i = 0; i < this.particles.length; i++) {
        const pr = this.particles[i];
        pr.t += pr.speed * motion * 1.4 * pace * dt * pr.dir;
        if (pr.t > 1 || pr.t < 0) {
          pr.t = pr.t > 1 ? 0 : 1;
          pr.edge = Math.floor(Math.random() * this.edges.length);
          pr.dir = Math.random() < 0.5 ? 1 : -1;
        }
        const [a, b] = this.edges[pr.edge];
        const pa = this.nodePoints.geometry.getAttribute("position");
        const x = pa.getX(a) + (pa.getX(b) - pa.getX(a)) * pr.t;
        const y = pa.getY(a) + (pa.getY(b) - pa.getY(a)) * pr.t;
        const z = pa.getZ(a) + (pa.getZ(b) - pa.getZ(a)) * pr.t;
        this.particlePositions.set([x, y, z], i * 3);
      }
      this.particlePoints.geometry.attributes.position.needsUpdate = true;
    }

    // Violet risk scan and confirmation ring: a shell ring expanding outward.
    this._updateRingEffects(ringEffects, t);

    // Atmosphere breathes; slower when disconnected.
    const breathe = this.connected ? 1 + Math.sin(t * 0.9) * 0.02 : 1;
    this.atmosphere.scale.set(3.6 * breathe, 3.6 * breathe, 1);
  }

  _updateRingEffects(list, t) {
    if (!this._ring) {
      const geom = new THREE.RingGeometry(0.98, 1.0, 160);
      this._ring = new THREE.Mesh(geom, new THREE.MeshBasicMaterial({ color: COLORS.violet, transparent: true,
        opacity: 0, side: THREE.DoubleSide, depthWrite: false, blending: THREE.AdditiveBlending }));
      this._ring.rotation.x = Math.PI / 2;
      this.scene.add(this._ring);
    }
    if (list.length === 0) {
      this._ring.material.opacity = 0;
      return;
    }
    const e = list[list.length - 1];
    const k = (t - e.start) / e.dur;
    const scale = 1.0 + k * 0.8;
    this._ring.scale.set(scale, scale, scale);
    this._ring.material.color = e.kind === "confirm" ? COLORS.cyan : COLORS.violet;
    this._ring.material.opacity = Math.sin(Math.PI * k) * 0.8;
  }

  dispose() {
    cancelAnimationFrame(this._raf);
    this._resizeObserver.disconnect();
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }
}
