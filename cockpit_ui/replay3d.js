(() => {
  if (typeof window === "undefined") return;

  class Replay3DEngine {
    constructor(containerEl, opts = {}) {
      this.container = containerEl;
      this.opts = opts;
      this.ok = false;
      this.renderer = null;
      this.domElement = null;
      this.scene = null;
      this.camera = null;
      this.groundMesh = null;
      this.trackGroup = null;
      this.staticGateGroup = null;
      this.gateGroup = null;
      this.optCar = null;
      this.drvCar = null;
      this.optBrakeLight = null;
      this.drvBrakeLight = null;
      this.optTailMat = null;
      this.drvTailMat = null;
      this.optLineMesh = null;
      this.drvLineMesh = null;

      this.data = null;
      this.t3d = null;
      this.optArr = null;
      this.drvArr = null;
      this.L = 2000;
      this.closed = true;

      this.camMode = "chase"; // "chase" | "onboard" | "orbit"
      this.colorMode = "default"; // "default" | "throttle" | "brake"
      this.camInit = false;
      this.camPos = null;
      this.lookPos = null;
      this.orbitYaw = 0.55;
      this.orbitPitch = 0.32;
      this.orbitDist = 18.0;
      this._dragging = false;
      this._lastMouse = { x: 0, y: 0 };
      this._lastW = 0;
      this._lastH = 0;
      this._lastDpr = 0;
      this._resizeObs = null;
      this._vTmp1 = null;
      this._vTmp2 = null;
      this._vTmp3 = null;
      this._vTmp4 = null;
      this._lastDrvDist = 0;

      this._initThree();
    }

    _initThree() {
      if (!window.THREE || !this.container) return;
      try {
        const THREE = window.THREE;
        const rect = this.container.getBoundingClientRect();
        const W = Math.max(320, Math.round(rect.width || 800));
        const H = Math.max(175, Math.round(rect.height || 260));

        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        this.renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
        this.renderer.setPixelRatio(dpr);
        this.renderer.setSize(W, H, false);
        this._lastW = W;
        this._lastH = H;
        this._lastDpr = dpr;
        if ("outputEncoding" in this.renderer && THREE.sRGBEncoding !== undefined) {
          this.renderer.outputEncoding = THREE.sRGBEncoding;
        }
        this.renderer.shadowMap.enabled = false;
        this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
        this.renderer.toneMappingExposure = 1.12;

        const dom = this.renderer.domElement;
        this.domElement = dom;
        dom.id = "rev-webgl-canvas";
        dom.style.position = "absolute";
        dom.style.inset = "0";
        dom.style.width = "100%";
        dom.style.height = "100%";
        dom.style.display = "block";
        dom.style.zIndex = "1";
        this.container.insertBefore(dom, this.container.firstChild);

        this.scene = new THREE.Scene();
        this.scene.background = new THREE.Color(0x5b7fa6);
        this.scene.fog = new THREE.FogExp2(0x4b688a, 0.0022);

        this.camera = new THREE.PerspectiveCamera(56, W / H, 0.4, 900);
        this.camPos = new THREE.Vector3();
        this.lookPos = new THREE.Vector3();
        this._vTmp1 = new THREE.Vector3();
        this._vTmp2 = new THREE.Vector3();
        this._vTmp3 = new THREE.Vector3();
        this._vTmp4 = new THREE.Vector3();

        if (typeof ResizeObserver === "function") {
          this._resizeObs = new ResizeObserver(() => this._syncViewportSize());
          this._resizeObs.observe(this.container);
        }

        // Atmospheric Lighting
        const hemi = new THREE.HemisphereLight(0xcbe2ff, 0x1b242c, 0.95);
        this.scene.add(hemi);
        const sun = new THREE.DirectionalLight(0xfff5e4, 1.45);
        sun.position.set(120, 180, 90);
        sun.castShadow = false;
        this.scene.add(sun);
        const rim = new THREE.DirectionalLight(0x70a8ff, 0.45);
        rim.position.set(-90, 60, -110);
        this.scene.add(rim);

        // Large ground plane (re-centered to track bounds on setData)
        const gndGeo = new THREE.PlaneGeometry(6000, 6000);
        const gndMat = new THREE.MeshStandardMaterial({ color: 0x151c22, roughness: 0.96, metalness: 0.02 });
        const gnd = new THREE.Mesh(gndGeo, gndMat);
        gnd.rotation.x = -Math.PI / 2;
        gnd.position.y = -3.0;
        gnd.receiveShadow = false;
        this.groundMesh = gnd;
        this.scene.add(gnd);

        this.trackGroup = new THREE.Group();
        this.staticGateGroup = new THREE.Group();
        this.gateGroup = new THREE.Group();
        this.scene.add(this.trackGroup);
        this.scene.add(this.staticGateGroup);
        this.scene.add(this.gateGroup);

        // Build sculpted GT3 cars
        const optBuild = this._buildGT3Car(0x1fd160, 0xb8ffcf, 0x22c55e);
        this.optCar = optBuild.group;
        this.optTailMat = optBuild.tailMat;
        this.optBrakeLight = optBuild.brakeLight;
        this.scene.add(this.optCar);

        const drvBuild = this._buildGT3Car(0xf2f6fb, 0xe83434, 0xef3b3b);
        this.drvCar = drvBuild.group;
        this.drvTailMat = drvBuild.tailMat;
        this.drvBrakeLight = drvBuild.brakeLight;
        this.scene.add(this.drvCar);

        // Orbit drag & zoom listeners
        dom.addEventListener("mousedown", (e) => {
          this._dragging = true;
          this._lastMouse = { x: e.clientX, y: e.clientY };
          if (this.camMode === "orbit") dom.style.cursor = "grabbing";
        });
        window.addEventListener("mouseup", () => {
          this._dragging = false;
          if (this.domElement) this.domElement.style.cursor = this.camMode === "orbit" ? "grab" : "default";
        });
        window.addEventListener("mousemove", (e) => {
          if (!this._dragging || this.camMode !== "orbit") return;
          const dx = e.clientX - this._lastMouse.x;
          const dy = e.clientY - this._lastMouse.y;
          this._lastMouse = { x: e.clientX, y: e.clientY };
          this.orbitYaw -= dx * 0.008;
          this.orbitPitch = Math.max(0.08, Math.min(1.25, this.orbitPitch + dy * 0.006));
        });
        dom.addEventListener("wheel", (e) => {
          if (this.camMode !== "orbit") return;
          e.preventDefault();
          this.orbitDist = Math.max(7.0, Math.min(55.0, this.orbitDist + e.deltaY * 0.02));
        }, { passive: false });

        this.ok = true;
      } catch (err) {
        console.warn("WebGL Replay3DEngine fallback to 2D Canvas:", err);
        this.ok = false;
      }
    }

    _buildGT3Car(bodyHex, stripeHex, accentHex) {
      const THREE = window.THREE;
      const g = new THREE.Group();

      const bodyMat = new THREE.MeshStandardMaterial({ color: bodyHex, roughness: 0.24, metalness: 0.58 });
      const carbonMat = new THREE.MeshStandardMaterial({ color: 0x161b22, roughness: 0.45, metalness: 0.35 });
      const glassMat = new THREE.MeshStandardMaterial({ color: 0x132030, roughness: 0.08, metalness: 0.85 });
      const stripeMat = new THREE.MeshStandardMaterial({ color: stripeHex, roughness: 0.28, metalness: 0.4 });
      const accentMat = new THREE.MeshStandardMaterial({ color: accentHex, roughness: 0.3, metalness: 0.45 });
      const tireMat = new THREE.MeshStandardMaterial({ color: 0x111419, roughness: 0.85, metalness: 0.1 });
      const rimMat = new THREE.MeshStandardMaterial({ color: 0x9aa6b8, roughness: 0.25, metalness: 0.85 });
      const tailMat = new THREE.MeshStandardMaterial({ color: 0xb81d24, emissive: 0x80080c, emissiveIntensity: 0.8, roughness: 0.2 });

      // Lower chassis / splitter
      const splitter = new THREE.Mesh(new THREE.BoxGeometry(1.98, 0.12, 4.46), carbonMat);
      splitter.position.set(0, 0.14, 0);
      g.add(splitter);

      // Main sculpted body hull (GT3 proportions: 1.94m wide, 4.35m long)
      const hull = new THREE.Mesh(new THREE.BoxGeometry(1.90, 0.46, 4.26), bodyMat);
      hull.position.set(0, 0.42, 0);
      hull.castShadow = true;
      g.add(hull);

      // Nose sloped hood
      const hood = new THREE.Mesh(new THREE.BoxGeometry(1.76, 0.18, 1.45), bodyMat);
      hood.position.set(0, 0.62, 1.35);
      hood.rotation.x = 0.12;
      g.add(hood);

      // Wide front & rear haunch fenders
      const fenderGeo = new THREE.BoxGeometry(0.32, 0.30, 1.12);
      [[-0.86, 1.35], [0.86, 1.35], [-0.88, -1.36], [0.88, -1.36]].forEach(([fx, fz]) => {
        const f = new THREE.Mesh(fenderGeo, bodyMat);
        f.position.set(fx, 0.56, fz);
        g.add(f);
      });

      // Center racing stripe
      const stripe = new THREE.Mesh(new THREE.BoxGeometry(0.28, 0.02, 4.22), stripeMat);
      stripe.position.set(0, 0.67, 0);
      g.add(stripe);

      // Fastback cockpit greenhouse
      const cabin = new THREE.Mesh(new THREE.BoxGeometry(1.36, 0.44, 1.85), glassMat);
      cabin.position.set(0, 0.88, -0.15);
      g.add(cabin);
      const roof = new THREE.Mesh(new THREE.BoxGeometry(1.28, 0.08, 1.15), bodyMat);
      roof.position.set(0, 1.11, -0.10);
      g.add(roof);
      const scoop = new THREE.Mesh(new THREE.BoxGeometry(0.26, 0.09, 0.52), carbonMat);
      scoop.position.set(0, 1.18, -0.15);
      g.add(scoop);

      // 4 Wide Racing Slicks + Alloy Wheels
      const wheelGeo = new THREE.CylinderGeometry(0.33, 0.33, 0.30, 18);
      const rimGeo = new THREE.CylinderGeometry(0.21, 0.21, 0.31, 12);
      wheelGeo.rotateZ(Math.PI / 2);
      rimGeo.rotateZ(Math.PI / 2);
      [[-0.88, 1.36], [0.88, 1.36], [-0.90, -1.38], [0.90, -1.38]].forEach(([wx, wz]) => {
        const w = new THREE.Mesh(wheelGeo, tireMat);
        w.position.set(wx, 0.33, wz);
        g.add(w);
        const r = new THREE.Mesh(rimGeo, rimMat);
        r.position.set(wx, 0.33, wz);
        g.add(r);
      });

      // Rear Carbon Diffuser + Twin Exhausts
      const diff = new THREE.Mesh(new THREE.BoxGeometry(1.56, 0.22, 0.24), carbonMat);
      diff.position.set(0, 0.22, -2.14);
      g.add(diff);
      const exGeo = new THREE.CylinderGeometry(0.055, 0.055, 0.18, 10);
      exGeo.rotateX(Math.PI / 2);
      [-0.36, 0.36].forEach((ex) => {
        const pipe = new THREE.Mesh(exGeo, rimMat);
        pipe.position.set(ex, 0.26, -2.20);
        g.add(pipe);
      });

      // Taillight LED bar
      const tailBar = new THREE.Mesh(new THREE.BoxGeometry(1.66, 0.08, 0.06), tailMat);
      tailBar.position.set(0, 0.58, -2.14);
      g.add(tailBar);

      // Dynamic Red Brake Glow Light
      const brakeLight = new THREE.PointLight(0xff2020, 0.0, 9.5);
      brakeLight.position.set(0, 0.55, -2.45);
      g.add(brakeLight);

      // Swan-Neck Carbon GT3 Rear Wing + Endplates
      [-0.42, 0.42].forEach((sx) => {
        const strut = new THREE.Mesh(new THREE.BoxGeometry(0.05, 0.38, 0.16), carbonMat);
        strut.position.set(sx, 0.86, -1.96);
        g.add(strut);
      });
      const wing = new THREE.Mesh(new THREE.BoxGeometry(2.02, 0.06, 0.34), carbonMat);
      wing.position.set(0, 1.06, -2.06);
      wing.rotation.x = -0.10;
      g.add(wing);
      [-1.02, 1.02].forEach((ex) => {
        const plate = new THREE.Mesh(new THREE.BoxGeometry(0.04, 0.24, 0.40), accentMat);
        plate.position.set(ex, 1.04, -2.06);
        g.add(plate);
      });

      return { group: g, tailMat, brakeLight };
    }

    _makeTarmacTexture() {
      const c = document.createElement("canvas");
      c.width = 256; c.height = 256;
      const ctx = c.getContext("2d");
      ctx.fillStyle = "#181d25";
      ctx.fillRect(0, 0, 256, 256);
      // Darker rubbered racing groove down center
      const grad = ctx.createLinearGradient(0, 0, 256, 0);
      grad.addColorStop(0, "rgba(255,255,255,0.03)");
      grad.addColorStop(0.5, "rgba(0,0,0,0.34)");
      grad.addColorStop(1, "rgba(255,255,255,0.03)");
      ctx.fillStyle = grad;
      ctx.fillRect(0, 0, 256, 256);
      for (let i = 0; i < 1800; i++) {
        const x = Math.random() * 256, y = Math.random() * 256;
        const v = 22 + Math.floor(Math.random() * 18);
        ctx.fillStyle = `rgb(${v},${v + 2},${v + 5})`;
        ctx.fillRect(x, y, 2, 2);
      }
      const tex = new window.THREE.CanvasTexture(c);
      tex.wrapS = window.THREE.RepeatWrapping;
      tex.wrapT = window.THREE.RepeatWrapping;
      tex.repeat.set(1, 140);
      return tex;
    }

    _makeSignSprite(text, borderHex, bgHex) {
      const THREE = window.THREE;
      const c = document.createElement("canvas");
      c.width = 256; c.height = 64;
      const ctx = c.getContext("2d");
      ctx.fillStyle = bgHex;
      ctx.strokeStyle = borderHex;
      ctx.lineWidth = 4;
      ctx.beginPath();
      ctx.roundRect(4, 4, 248, 56, 10);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = "#ffffff";
      ctx.font = "bold 24px Segoe UI, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(text, 128, 33);
      const tex = new THREE.CanvasTexture(c);
      if ("encoding" in tex && THREE.sRGBEncoding !== undefined) {
        tex.encoding = THREE.sRGBEncoding;
      }
      const mat = new THREE.SpriteMaterial({ map: tex, transparent: true, depthTest: true });
      const sp = new THREE.Sprite(mat);
      sp.scale.set(5.6, 1.4, 1);
      return sp;
    }

    _smoothArr(arr, closed, passes = 2) {
      if (!arr || arr.length < 5) return arr;
      let cur = arr.map((r) => r.slice());
      const n = cur.length;
      for (let p = 0; p < passes; p++) {
        const nxt = cur.map((r) => r.slice());
        for (let i = 0; i < n; i++) {
          if (!closed && (i === 0 || i === n - 1)) continue;
          const a = cur[(i - 1 + n) % n], b = cur[i], c = cur[(i + 1) % n];
          nxt[i][0] = 0.25 * a[0] + 0.5 * b[0] + 0.25 * c[0];
          nxt[i][1] = 0.25 * a[1] + 0.5 * b[1] + 0.25 * c[1];
          nxt[i][2] = 0.25 * a[2] + 0.5 * b[2] + 0.25 * c[2];
        }
        cur = nxt;
      }
      return cur;
    }

    _wrapDist(d) {
      if (this.closed) return ((d % this.L) + this.L) % this.L;
      return Math.max(0, Math.min(this.L - 0.01, d));
    }

    _catmull(p0, p1, p2, p3, t) {
      const t2 = t * t, t3 = t2 * t;
      return 0.5 * ((2 * p1) + (-p0 + p2) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t2 + (-p0 + 3 * p1 - 3 * p2 + p3) * t3);
    }

    sampleAt(arr, distM) {
      const n = arr.length;
      if (!n) return [0, 0, 0, 0, 0, 0, 0];
      const p = this._wrapDist(distM) / this.L;
      const fIdx = p * (this.closed ? n : (n - 1));
      const i1 = Math.floor(fIdx) % n;
      const idx = (k) => this.closed ? ((k % n) + n) % n : Math.max(0, Math.min(n - 1, k));
      const p0 = arr[idx(i1 - 1)], p1 = arr[idx(i1)], p2 = arr[idx(i1 + 1)], p3 = arr[idx(i1 + 2)];
      const t = fIdx - Math.floor(fIdx);
      return [
        this._catmull(p0[0], p1[0], p2[0], p3[0], t),
        this._catmull(p0[1], p1[1], p2[1], p3[1], t),
        this._catmull(p0[2], p1[2], p2[2], p3[2], t),
        p1[3] + (p2[3] - p1[3]) * t,
        p1[4] + (p2[4] - p1[4]) * t,
        p1[5] + (p2[5] - p1[5]) * t,
        p1[6] + (p2[6] - p1[6]) * t,
      ];
    }

    sampleTan(arr, distM) {
      const a = this.sampleAt(arr, distM - 4.5);
      const b = this.sampleAt(arr, distM + 4.5);
      const dx = b[0] - a[0], dy = b[1] - a[1], dz = b[2] - a[2];
      const len = Math.hypot(dx, dy, dz) || 1;
      return [dx / len, dy / len, dz / len];
    }

    setData(reviewData, activeCornerIdx = 0, preserveCam = false) {
      if (!this.ok || !reviewData || !reviewData.ready || !reviewData.track_3d || reviewData.track_3d.length < 6) {
        return;
      }
      const THREE = window.THREE;
      this.L = Math.max(100, Number(reviewData.lap_length_m || 2000));
      this.closed = reviewData.is_closed !== false;

      if (this.data !== reviewData) {
        this.data = reviewData;
        this.t3d = this._smoothArr(reviewData.track_3d, this.closed, 2);
        this.optArr = this._smoothArr(reviewData.optimal_line && reviewData.optimal_line.length ? reviewData.optimal_line : reviewData.track_3d, this.closed, 3);
        this.drvArr = this._smoothArr(reviewData.driver_line && reviewData.driver_line.length ? reviewData.driver_line : reviewData.track_3d, this.closed, 3);
        this._buildTrackMesh();
        this._buildStaticGates();
      }
      this._buildGates(activeCornerIdx);
      if (!preserveCam) this.camInit = false;
    }

    _syncViewportSize() {
      if (!this.ok || !this.renderer || !this.container) return null;
      const rect = this.container.getBoundingClientRect();
      const W = Math.max(320, Math.round(rect.width || 800));
      const H = Math.max(140, Math.round(rect.height || 240));
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      if (W !== this._lastW || H !== this._lastH || dpr !== this._lastDpr) {
        this._lastW = W;
        this._lastH = H;
        this._lastDpr = dpr;
        this.renderer.setPixelRatio(dpr);
        this.renderer.setSize(W, H, false);
        this.camera.aspect = W / H;
        this.camera.updateProjectionMatrix();
      }
      return { W, H };
    }

    _buildTrackMesh() {
      const THREE = window.THREE;
      this.optLineMesh = null;
      this.drvLineMesh = null;
      this._disposeGroup(this.trackGroup);
      if (this.groundMesh && this.t3d && this.t3d.length) {
        let minX = Infinity, maxX = -Infinity, minY = Infinity, minZ = Infinity, maxZ = -Infinity;
        for (const pt of this.t3d) {
          if (pt[0] < minX) minX = pt[0];
          if (pt[0] > maxX) maxX = pt[0];
          if (pt[1] < minY) minY = pt[1];
          if (pt[2] < minZ) minZ = pt[2];
          if (pt[2] > maxZ) maxZ = pt[2];
        }
        this.groundMesh.position.set((minX + maxX) * 0.5, minY - 6.0, (minZ + maxZ) * 0.5);
      }
      const segs = Math.max(180, Math.min(720, Math.round(this.L / 4.5)));

      const pos = [];
      const uvs = [];
      const idx = [];
      const leftPts = [], rightPts = [];

      for (let i = 0; i <= segs; i++) {
        const dm = (i / segs) * this.L;
        const s = this.sampleAt(this.t3d, dm);
        const f = this.sampleTan(this.t3d, dm);
        let rx = -f[2], rz = f[0];
        const rl = Math.hypot(rx, rz) || 1;
        rx /= rl; rz /= rl;
        const lw = s[3] || 6.5, rw = s[4] || 6.5;
        const pL = [s[0] - rx * lw, s[1], s[2] - rz * lw];
        const pR = [s[0] + rx * rw, s[1], s[2] + rz * rw];
        pos.push(pL[0], pL[1], pL[2], pR[0], pR[1], pR[2]);
        uvs.push(0, i / segs, 1, i / segs);
        leftPts.push(new THREE.Vector3(pL[0], pL[1] + 0.05, pL[2]));
        rightPts.push(new THREE.Vector3(pR[0], pR[1] + 0.05, pR[2]));
        if (i < segs) {
          const b = i * 2;
          idx.push(b, b + 1, b + 2, b + 1, b + 3, b + 2);
        }
      }
      const roadGeo = new THREE.BufferGeometry();
      roadGeo.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
      roadGeo.setAttribute("uv", new THREE.Float32BufferAttribute(uvs, 2));
      roadGeo.setIndex(idx);
      roadGeo.computeVertexNormals();
      const roadTex = this._makeTarmacTexture();
      roadTex.repeat.set(1, Math.max(40, Math.round(this.L / 15)));
      const roadMat = new THREE.MeshStandardMaterial({
        map: roadTex,
        roughness: 0.85,
        metalness: 0.08,
        side: THREE.DoubleSide,
      });
      const roadMesh = new THREE.Mesh(roadGeo, roadMat);
      roadMesh.receiveShadow = true;
      this.trackGroup.add(roadMesh);

      // White track edge boundary lines
      const edgeMat = new THREE.LineBasicMaterial({ color: 0xe6eef8, transparent: true, opacity: 0.85 });
      this.trackGroup.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(leftPts), edgeMat));
      this.trackGroup.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(rightPts), edgeMat));

      // Racing lines (Green Optimal vs Red Yours)
      this._rebuildRacingLines();
    }

    _rebuildRacingLines() {
      if (!this.trackGroup || !this.optArr || !this.drvArr) return;
      const THREE = window.THREE;
      [this.optLineMesh, this.drvLineMesh].forEach((m) => {
        if (m) {
          this.trackGroup.remove(m);
          if (m.geometry) m.geometry.dispose();
          if (m.material) m.material.dispose();
        }
      });

      const mkLine = (arr, isOpt) => {
        const n = Math.max(180, Math.min(720, Math.round(this.L / 4.5)));
        const halfW = isOpt ? 0.14 : 0.13;
        const pts = [];
        const cols = [];
        const idxs = [];
        for (let i = 0; i <= n; i++) {
          const dm = (i / n) * this.L;
          const s = this.sampleAt(arr, dm);
          const f = this.sampleTan(arr, dm);
          let rx = -f[2], rz = f[0];
          const rl = Math.hypot(rx, rz) || 1;
          rx /= rl; rz /= rl;
          const yOff = s[1] + (isOpt ? 0.10 : 0.13);
          pts.push(
            s[0] - rx * halfW, yOff, s[2] - rz * halfW,
            s[0] + rx * halfW, yOff, s[2] + rz * halfW
          );
          let r = isOpt ? 0.18 : 1.0;
          let g = isOpt ? 0.91 : 0.23;
          let b = isOpt ? 0.42 : 0.23;
          if (this.colorMode === "throttle") {
            const tFrac = Math.max(0.25, Math.min(1.0, (s[5] || 0) / 100));
            if (isOpt) { r = 0.15; g = 0.4 + 0.58 * tFrac; b = 0.25; }
            else { r = 0.45 + 0.55 * tFrac; g = tFrac > 0.6 ? 0.22 : 0.62; b = 0.20; }
          } else if (this.colorMode === "brake") {
            const bFrac = Math.max(0.0, Math.min(1.0, (s[4] || 0) / 100));
            if (bFrac > 0.12) {
              if (isOpt) { r = 0.35; g = 1.0; b = 0.55; }
              else { r = 1.0; g = 0.12; b = 0.12; }
            } else {
              if (isOpt) { r = 0.15; g = 0.55; b = 0.28; }
              else { r = 0.65; g = 0.25; b = 0.25; }
            }
          }
          cols.push(r, g, b, r, g, b);
          if (i < n) {
            const bIdx = i * 2;
            idxs.push(bIdx, bIdx + 1, bIdx + 2, bIdx + 1, bIdx + 3, bIdx + 2);
          }
        }
        const geo = new THREE.BufferGeometry();
        geo.setAttribute("position", new THREE.Float32BufferAttribute(pts, 3));
        geo.setAttribute("color", new THREE.Float32BufferAttribute(cols, 3));
        geo.setIndex(idxs);
        const mat = new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.DoubleSide });
        return new THREE.Mesh(geo, mat);
      };

      this.optLineMesh = mkLine(this.optArr, true);
      this.drvLineMesh = mkLine(this.drvArr, false);
      this.trackGroup.add(this.optLineMesh);
      this.trackGroup.add(this.drvLineMesh);
    }

    setColorMode(mode) {
      this.colorMode = mode || "default";
      this._rebuildRacingLines();
    }

    setCamMode(mode) {
      this.camMode = mode || "chase";
      this.camInit = false;
      if (this.domElement) this.domElement.style.cursor = this.camMode === "orbit" ? "grab" : "default";
      if (this.camMode === "orbit" && this.drvArr) {
        const carFwd = this.sampleTan(this.drvArr, this._lastDrvDist || 0);
        this.orbitYaw = Math.atan2(-carFwd[0], -carFwd[2]);
      }
    }

    _disposeGroup(grp) {
      if (!grp) return;
      while (grp.children.length > 0) {
        const ch = grp.children[0];
        grp.remove(ch);
        if (ch.isGroup) {
          this._disposeGroup(ch);
          continue;
        }
        if (ch.geometry) ch.geometry.dispose();
        if (ch.material) {
          if (ch.material.map) ch.material.map.dispose();
          ch.material.dispose();
        }
      }
    }

    _addGateToGroup(grp, dm, label, hexCol, bgCss, showBar = true) {
      const THREE = window.THREE;
      const s = this.sampleAt(this.t3d, dm);
      const f = this.sampleTan(this.t3d, dm);
      let rx = -f[2], rz = f[0];
      const rl = Math.hypot(rx, rz) || 1;
      rx /= rl; rz /= rl;
      const lw = s[3] || 6.5, rw = s[4] || 6.5;
      const pL = new THREE.Vector3(s[0] - rx * lw, s[1] + 0.12, s[2] - rz * lw);
      const pR = new THREE.Vector3(s[0] + rx * rw, s[1] + 0.12, s[2] + rz * rw);

      const postMat = new THREE.MeshBasicMaterial({ color: hexCol });
      const postGeo = new THREE.CylinderGeometry(0.08, 0.08, 2.2, 8);
      const mL = new THREE.Mesh(postGeo, postMat);
      mL.position.set(pL.x, pL.y + 1.1, pL.z);
      const mR = new THREE.Mesh(postGeo, postMat);
      mR.position.set(pR.x, pR.y + 1.1, pR.z);
      grp.add(mL, mR);

      if (showBar) {
        const barGeo = new THREE.BufferGeometry().setFromPoints([pL, pR]);
        grp.add(new THREE.Line(barGeo, new THREE.LineBasicMaterial({ color: hexCol })));
      }

      const cssHex = "#" + hexCol.toString(16).padStart(6, "0");
      const sp = this._makeSignSprite(label, cssHex, bgCss);
      sp.position.set(s[0], s[1] + 2.75, s[2]);
      grp.add(sp);
    }

    _buildStaticGates() {
      if (!this.ok || !this.data || !this.data.corners || !this.staticGateGroup) return;
      const THREE = window.THREE;
      this._disposeGroup(this.staticGateGroup);
      this.data.corners.forEach((cn) => {
        const sub = new THREE.Group();
        const apexM = (((Number(cn.progress || 0) % 1) + 1) % 1) * this.L;
        const lbl = cn.name ? `T${cn.number} ${cn.direction || ""} • ${cn.name}` : `T${cn.number} ${cn.direction || ""}`;
        this._addGateToGroup(sub, apexM, lbl.trim(), 0xe8be54, "rgba(65,52,14,0.84)", false);
        this.staticGateGroup.add(sub);
      });
    }

    _buildGates(activeIdx) {
      if (!this.ok || !this.data || !this.data.corners) return;
      const THREE = window.THREE;
      this._disposeGroup(this.gateGroup);
      if (this.staticGateGroup) {
        this.staticGateGroup.children.forEach((ch, idx) => { ch.visible = (idx !== activeIdx); });
      }
      const cn = this.data.corners[activeIdx];
      if (!cn) return;
      const apexM = (((Number(cn.progress || 0) % 1) + 1) % 1) * this.L;
      const brkM = Math.max(28, Number(cn.ref_brake_start_m || cn.brake_start_m || 85));
      const tN = `T${cn.number}`;
      this._addGateToGroup(this.gateGroup, apexM - brkM, `${tN} BRAKE`, 0xff3838, "rgba(155,20,20,0.92)", true);
      this._addGateToGroup(this.gateGroup, apexM - 28, `${tN} TURN IN`, 0x29e0ff, "rgba(10,110,140,0.92)", true);
      this._addGateToGroup(this.gateGroup, apexM, cn.name ? `${tN} APEX • ${cn.name}` : `${tN} ${cn.direction || ""} APEX`, 0xf4c95d, "rgba(135,100,15,0.92)", true);
      this._addGateToGroup(this.gateGroup, apexM + 26, `${tN} THROTTLE / EXIT`, 0x2ee86c, "rgba(15,120,48,0.92)", true);

      // Translucent red braking-zone carpet between OPT BRAKE and TURN IN
      const startD = apexM - brkM;
      const endD = apexM - 28;
      if (endD > startD + 4) {
        const steps = Math.max(6, Math.min(28, Math.round((endD - startD) / 4)));
        const pos = [];
        const idxs = [];
        for (let i = 0; i <= steps; i++) {
          const dm = startD + (i / steps) * (endD - startD);
          const s = this.sampleAt(this.t3d, dm);
          const f = this.sampleTan(this.t3d, dm);
          let rx = -f[2], rz = f[0];
          const rl = Math.hypot(rx, rz) || 1;
          rx /= rl; rz /= rl;
          const lw = Math.max(2.0, (s[3] || 6.5) - 0.8);
          const rw = Math.max(2.0, (s[4] || 6.5) - 0.8);
          pos.push(
            s[0] - rx * lw, s[1] + 0.06, s[2] - rz * lw,
            s[0] + rx * rw, s[1] + 0.06, s[2] + rz * rw
          );
          if (i < steps) {
            const b = i * 2;
            idxs.push(b, b + 1, b + 2, b + 1, b + 3, b + 2);
          }
        }
        const carpGeo = new THREE.BufferGeometry();
        carpGeo.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
        carpGeo.setIndex(idxs);
        const carpMat = new THREE.MeshBasicMaterial({ color: 0xff2e2e, transparent: true, opacity: 0.22, side: THREE.DoubleSide, depthWrite: false });
        this.gateGroup.add(new THREE.Mesh(carpGeo, carpMat));
      }

      this._buildIdealApexBeacon(cn, apexM);
    }

    _buildIdealApexBeacon(cn, apexM) {
      const THREE = window.THREE;
      if (!THREE || !this.gateGroup || !this.t3d) return;
      const offM = Number(cn.ideal_apex_offset_m || 0);
      const targetDistM = apexM + offM;
      const s = this.sampleAt(this.t3d, targetDistM);
      const f = this.sampleTan(this.t3d, targetDistM);
      let rx = -f[2], rz = f[0];
      const rl = Math.hypot(rx, rz) || 1;
      rx /= rl; rz /= rl;
      const lw = s[3] || 6.0, rw = s[4] || 6.0;
      const dir = String(cn.direction || "").toLowerCase();
      let ix = s[0], iy = s[1], iz = s[2];
      if (dir === "left") {
        ix = s[0] - rx * lw * 0.82;
        iz = s[2] - rz * lw * 0.82;
      } else if (dir === "right") {
        ix = s[0] + rx * rw * 0.82;
        iz = s[2] + rz * rw * 0.82;
      }
      if (!Number.isFinite(ix) || !Number.isFinite(iz)) return;

      // Glowing gold/emerald bullseye target flat on the inside curb asphalt
      const outerRing = new THREE.Mesh(
        new THREE.RingGeometry(1.05, 1.65, 32),
        new THREE.MeshBasicMaterial({ color: 0xffd24d, side: THREE.DoubleSide, transparent: true, opacity: 0.96, depthTest: false })
      );
      outerRing.rotation.x = -Math.PI / 2;
      outerRing.position.set(ix, iy + 0.14, iz);
      outerRing.renderOrder = 10;
      this.gateGroup.add(outerRing);

      const innerDisc = new THREE.Mesh(
        new THREE.CircleGeometry(0.62, 24),
        new THREE.MeshBasicMaterial({ color: 0x2ee86c, side: THREE.DoubleSide, transparent: true, opacity: 0.96, depthTest: false })
      );
      innerDisc.rotation.x = -Math.PI / 2;
      innerDisc.position.set(ix, iy + 0.16, iz);
      innerDisc.renderOrder = 11;
      this.gateGroup.add(innerDisc);

      // Inverted vertical gold pointer cone hovering over exact inside-curb clipping point
      const cone = new THREE.Mesh(
        new THREE.ConeGeometry(0.45, 1.75, 12),
        new THREE.MeshBasicMaterial({ color: 0xffd24d })
      );
      cone.rotation.x = Math.PI;
      cone.position.set(ix, iy + 1.25, iz);
      this.gateGroup.add(cone);

      const rawType = String(cn.ideal_apex_type || "GEOMETRIC APEX").toUpperCase();
      const beaconLbl = rawType.includes("LATE")
        ? "★ IDEAL LATE APEX"
        : rawType.includes("EARLY")
          ? "★ IDEAL EARLY APEX"
          : "★ IDEAL APEX";
      const sp = this._makeSignSprite(beaconLbl, "#ffd24d", "rgba(14,44,24,0.96)");
      sp.position.set(ix, iy + 3.45, iz);
      sp.scale.set(6.4, 1.5, 1);
      this.gateGroup.add(sp);

      // Show driver's actual apex + miss-distance connector on the asphalt when > 1.0m off curb
      const missM = Number(cn.apex_miss_m || 0);
      if (this.drvArr && this.drvArr.length >= 4 && missM > 1.0) {
        const drvAt = this.sampleAt(this.drvArr, targetDistM + Number(cn.apex_timing_m || 0));
        const dx = drvAt[0], dy = Math.max(drvAt[1], iy), dz = drvAt[2];
        if (Number.isFinite(dx) && Number.isFinite(dz) && Math.hypot(dx - ix, dz - iz) > 1.0) {
          const drvRing = new THREE.Mesh(
            new THREE.RingGeometry(0.55, 0.92, 24),
            new THREE.MeshBasicMaterial({ color: 0xff4444, side: THREE.DoubleSide, transparent: true, opacity: 0.94, depthTest: false })
          );
          drvRing.rotation.x = -Math.PI / 2;
          drvRing.position.set(dx, dy + 0.15, dz);
          drvRing.renderOrder = 10;
          this.gateGroup.add(drvRing);

          const connGeo = new THREE.BufferGeometry().setFromPoints([
            new THREE.Vector3(dx, dy + 0.20, dz),
            new THREE.Vector3(ix, iy + 0.20, iz),
          ]);
          const connLine = new THREE.Line(connGeo, new THREE.LineBasicMaterial({ color: 0xff8c42 }));
          this.gateGroup.add(connLine);
        }
      }
    }

    render(drvDistM, optDistM, dt) {
      if (!this.ok || !this.t3d) return null;
      const vp = this._syncViewportSize();
      const W = vp ? vp.W : (this._lastW || 800);
      const H = vp ? vp.H : (this._lastH || 240);
      this._lastDrvDist = drvDistM;

      const carP = this.sampleAt(this.drvArr, drvDistM);
      const optP = this.sampleAt(this.optArr, optDistM);
      const carFwd = this.sampleTan(this.drvArr, drvDistM);
      const optFwd = this.sampleTan(this.optArr, optDistM);
      const camFwd = this.sampleTan(this.t3d, drvDistM + 10);

      // Update 3D cars
      this.drvCar.position.set(carP[0], carP[1], carP[2]);
      this.drvCar.lookAt(carP[0] + carFwd[0] * 10, carP[1] + carFwd[1] * 10, carP[2] + carFwd[2] * 10);
      this.drvCar.visible = this.camMode !== "onboard";
      const drvBrk = (carP[4] || 0) > 15;
      this.drvTailMat.emissiveIntensity = drvBrk ? 2.6 : 0.7;
      this.drvBrakeLight.intensity = drvBrk ? 3.2 : 0.0;

      this.optCar.position.set(optP[0], optP[1], optP[2]);
      this.optCar.lookAt(optP[0] + optFwd[0] * 10, optP[1] + optFwd[1] * 10, optP[2] + optFwd[2] * 10);
      const optBrk = (optP[4] || 0) > 15;
      this.optTailMat.emissiveIntensity = optBrk ? 2.6 : 0.7;
      this.optBrakeLight.intensity = optBrk ? 3.2 : 0.0;

      // Update spring-damped camera using preallocated scratch vectors
      const tgtCam = this._vTmp1;
      const tgtLook = this._vTmp2;
      if (this.camMode === "onboard") {
        tgtCam.set(carP[0] + carFwd[0] * 0.4, carP[1] + 1.55, carP[2] + carFwd[2] * 0.4);
        tgtLook.set(carP[0] + camFwd[0] * 40, carP[1] + 1.1 + camFwd[1] * 18, carP[2] + camFwd[2] * 40);
      } else if (this.camMode === "orbit") {
        const cx = carP[0] + Math.sin(this.orbitYaw) * Math.cos(this.orbitPitch) * this.orbitDist;
        const cy = carP[1] + Math.sin(this.orbitPitch) * this.orbitDist + 1.2;
        const cz = carP[2] + Math.cos(this.orbitYaw) * Math.cos(this.orbitPitch) * this.orbitDist;
        tgtCam.set(cx, cy, cz);
        tgtLook.set(carP[0], carP[1] + 0.9, carP[2]);
      } else {
        tgtCam.set(carP[0] - camFwd[0] * 11.8, carP[1] + 4.1, carP[2] - camFwd[2] * 11.8);
        tgtLook.set(carP[0] + camFwd[0] * 28, carP[1] + 1.1 + camFwd[1] * 12, carP[2] + camFwd[2] * 28);
      }

      if (!this.camInit || this.camMode === "orbit") {
        this.camPos.copy(tgtCam);
        this.lookPos.copy(tgtLook);
        this.camInit = true;
      } else {
        const k = 1 - Math.exp(-8.0 * Math.max(dt, 0.008));
        this.camPos.lerp(tgtCam, k);
        this.lookPos.lerp(tgtLook, k);
      }
      this.camera.position.copy(this.camPos);
      this.camera.lookAt(this.lookPos);
      this.renderer.render(this.scene, this.camera);

      // Project car HUD positions for OPT / YOU callout pills (distance returned in meters)
      const toScreen = (wx, wy, wz) => {
        const v = this._vTmp3.set(wx, wy, wz);
        const distM = v.distanceTo(this.camera.position);
        v.project(this.camera);
        if (v.z < -1.0 || v.z > 1.0) return null;
        return [(v.x * 0.5 + 0.5) * W, (-v.y * 0.5 + 0.5) * H, distM];
      };
      return {
        W, H,
        carP, optP,
        optProj: toScreen(optP[0], optP[1] + 1.65, optP[2]),
        drvProj: toScreen(carP[0], carP[1] + 1.55, carP[2]),
      };
    }
  }

  window.Replay3DEngine = Replay3DEngine;
})();
