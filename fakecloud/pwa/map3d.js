class VacuumMap3D {
  constructor(canvas, onFollowChange) {
    this.canvas = canvas;
    this.onFollowChange = onFollowChange;
    this.gl = canvas.getContext("webgl", { antialias: true, alpha: false });
    if (!this.gl) throw new Error("WebGL is not available in this browser");
    this.darkMode = false;
    this.follow = false;
    this.chase = false;
    this.yaw = 0.72;
    this.pitch = 0.86;
    this.status = {};
    this.track = [];
    this.pointers = new Map();
    this.program = this.createProgram();
    this.locations = {
      position: this.gl.getAttribLocation(this.program, "position"),
      normal: this.gl.getAttribLocation(this.program, "normal"),
      color: this.gl.getAttribLocation(this.program, "color"),
      viewProjection: this.gl.getUniformLocation(this.program, "viewProjection"),
      model: this.gl.getUniformLocation(this.program, "model")
    };
    this.identity = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
    this.robotMesh = this.makeRobot();
    this.bindGestures();
  }

  createProgram() {
    const gl = this.gl;
    const compile = (type, source) => {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
        const error = gl.getShaderInfoLog(shader);
        gl.deleteShader(shader);
        throw new Error(`3D shader failed: ${error}`);
      }
      return shader;
    };
    const vertex = compile(gl.VERTEX_SHADER, `
      attribute vec3 position;
      attribute vec3 normal;
      attribute vec3 color;
      uniform mat4 viewProjection;
      uniform mat4 model;
      varying vec3 surfaceNormal;
      varying vec3 surfaceColor;
      void main() {
        gl_Position = viewProjection * model * vec4(position, 1.0);
        surfaceNormal = mat3(model) * normal;
        surfaceColor = color;
      }
    `);
    const fragment = compile(gl.FRAGMENT_SHADER, `
      precision mediump float;
      varying vec3 surfaceNormal;
      varying vec3 surfaceColor;
      void main() {
        float light = 0.52 + 0.48 * max(dot(normalize(surfaceNormal), normalize(vec3(-0.45, 0.85, 0.3))), 0.0);
        gl_FragColor = vec4(surfaceColor * light, 1.0);
      }
    `);
    const program = gl.createProgram();
    gl.attachShader(program, vertex);
    gl.attachShader(program, fragment);
    gl.linkProgram(program);
    gl.deleteShader(vertex);
    gl.deleteShader(fragment);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
      throw new Error(`3D renderer failed: ${gl.getProgramInfoLog(program)}`);
    }
    return program;
  }

  upload(vertices, mode = this.gl.TRIANGLES) {
    const gl = this.gl;
    const mesh = { mode, count: vertices.length / 9, buffers: [] };
    [[0, 3], [3, 3], [6, 3]].forEach(([offset, size], index) => {
      const values = new Float32Array(mesh.count * size);
      for (let vertex = 0; vertex < mesh.count; vertex++) {
        for (let component = 0; component < size; component++) {
          values[vertex * size + component] = vertices[vertex * 9 + offset + component];
        }
      }
      const buffer = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(values), gl.STATIC_DRAW);
      mesh.buffers.push(buffer);
      mesh[index === 0 ? "positions" : index === 1 ? "normals" : "colors"] = buffer;
    });
    return mesh;
  }

  deleteMesh(mesh) {
    if (!mesh) return;
    mesh.buffers.forEach(buffer => this.gl.deleteBuffer(buffer));
  }

  drawMesh(mesh, model = this.identity) {
    if (!mesh || !mesh.count) return;
    const gl = this.gl;
    gl.uniformMatrix4fv(this.locations.model, false, model);
    ["position", "normal", "color"].forEach((name, index) => {
      const buffer = mesh[`${name}s`];
      const location = this.locations[name];
      gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.enableVertexAttribArray(location);
      gl.vertexAttribPointer(location, 3, gl.FLOAT, false, 0, 0);
    });
    gl.drawArrays(mesh.mode, 0, mesh.count);
  }

  setData(documentData, preserveView = false) {
    const cells = VacuumMap3D.decode(documentData);
    this.document = documentData;
    this.width = Number(documentData.width);
    this.height = Number(documentData.height);
    this.resolution = Number(documentData.resolution) || 0.05;
    this.xMin = Number(documentData.x_min) || 0;
    this.yMin = Number(documentData.y_min) || 0;
    let left = this.width;
    let right = -1;
    let top = this.height;
    let bottom = -1;
    cells.forEach((cell, index) => {
      if (cell === 127) return;
      const x = index % this.width;
      const y = Math.floor(index / this.width);
      left = Math.min(left, x);
      right = Math.max(right, x);
      top = Math.min(top, y);
      bottom = Math.max(bottom, y);
    });
    if (right < left) throw new Error("The map is empty");
    this.center = [
      this.xMin + (left + right + 1) * this.resolution / 2,
      this.yMin + (top + bottom + 1) * this.resolution / 2
    ];
    this.extent = Math.max(3, Math.hypot(
      (right - left + 1) * this.resolution,
      (bottom - top + 1) * this.resolution
    ));
    this.buildMap(cells);
    if (!preserveView) this.resetView();
    if (this.status.pos) this.updateStatus(this.status, this.track);
  }

  static decode(documentData) {
    const width = Number(documentData.width);
    const height = Number(documentData.height);
    if (!Number.isInteger(width) || !Number.isInteger(height)
        || width < 1 || height < 1 || width * height > 16777216) {
      throw new Error("Invalid map dimensions");
    }
    const binary = atob(String(documentData.map).replace(/ /g, "+"));
    const input = Uint8Array.from(binary, character => character.charCodeAt(0));
    const output = new Uint8Array(width * height);
    let source = 0;
    let target = 0;
    const extendedLength = () => {
      let length = 0;
      let value;
      do {
        if (source >= input.length) throw new Error("Truncated map data");
        value = input[source++];
        length += value;
      } while (value === 255);
      return length;
    };
    while (source < input.length) {
      const token = input[source++];
      let literals = token >> 4;
      if (literals === 15) literals += extendedLength();
      if (source + literals > input.length || target + literals > output.length) {
        throw new Error("Invalid map data");
      }
      output.set(input.subarray(source, source + literals), target);
      source += literals;
      target += literals;
      if (source === input.length) break;
      if (source + 2 > input.length) throw new Error("Truncated map offset");
      const offset = input[source] | input[source + 1] << 8;
      source += 2;
      if (!offset || offset > target) throw new Error("Invalid map offset");
      let matches = (token & 15) + 4;
      if ((token & 15) === 15) matches += extendedLength();
      if (target + matches > output.length) throw new Error("Map data exceeds its dimensions");
      for (let index = 0; index < matches; index++, target++) {
        output[target] = output[target - offset];
      }
    }
    if (target !== output.length) throw new Error("Incomplete map data");
    return output;
  }

  palette() {
    return this.darkMode ? [
      [0.11, 0.14, 0.12], [0.32, 0.30, 0.50], [0.51, 0.42, 0.19], [0.18, 0.44, 0.37],
      [0.18, 0.37, 0.45], [0.48, 0.31, 0.23], [0.37, 0.29, 0.44], [0.25, 0.38, 0.42]
    ] : [
      [0.83, 0.86, 0.81], [0.71, 0.69, 0.93], [0.96, 0.85, 0.40], [0.53, 0.88, 0.78],
      [0.41, 0.74, 0.86], [0.94, 0.69, 0.62], [0.80, 0.69, 0.88], [0.66, 0.81, 0.87]
    ];
  }

  point(x, y, height = 0) {
    return [
      -(x / 1000 - this.center[0]),
      height,
      y / 1000 - this.center[1]
    ];
  }

  cellPoint(x, y, height = 0) {
    return [
      -(x * this.resolution + this.xMin - this.center[0]),
      height,
      y * this.resolution + this.yMin - this.center[1]
    ];
  }

  quad(vertices, points, normal, color) {
    [0, 1, 2, 0, 2, 3].forEach(index => {
      vertices.push(...points[index], ...normal, ...color);
    });
  }

  floorColor(cell, x, y, palette) {
    const rooms = this.document.smartArea?.value;
    if (Array.isArray(rooms)) {
      for (const room of rooms) {
        const vertices = room.vertexs || room.vertices;
        if (!Array.isArray(vertices) || vertices.length < 3) continue;
        let inside = false;
        for (let index = 0, previous = vertices.length - 1; index < vertices.length; previous = index++) {
          const a = vertices[index];
          const b = vertices[previous];
          if ((a[1] > y) !== (b[1] > y)
              && x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]) inside = !inside;
        }
        if (inside) return palette[(Number(room.id) || 0) % (palette.length - 1) + 1];
      }
    }
    return cell === 255 ? palette[0] : palette[cell % (palette.length - 1) + 1];
  }

  buildMap(cells) {
    const palette = this.palette();
    const floors = [];
    const walls = [];
    const wallColor = this.darkMode ? [0.39, 0.45, 0.41] : [0.49, 0.54, 0.50];
    const wallTop = this.darkMode ? [0.48, 0.55, 0.50] : [0.61, 0.66, 0.62];
    const wallHeight = 0.24;
    const at = (x, y) => x >= 0 && y >= 0 && x < this.width && y < this.height
      ? cells[y * this.width + x] : 127;
    let floorCells = 0;
    cells.forEach((cell, index) => {
      const x = index % this.width;
      const y = Math.floor(index / this.width);
      if (cell !== 127 && cell !== 0) {
        floorCells++;
        if (floorCells > 180000) throw new Error("This map is too detailed for the 3D view");
        const positionX = this.xMin * 1000 + (x + 0.5) * this.resolution * 1000;
        const positionY = this.yMin * 1000 + (y + 0.5) * this.resolution * 1000;
        const color = this.floorColor(cell, positionX, positionY, palette);
        this.quad(floors, [
          this.cellPoint(x, y, 0.012), this.cellPoint(x + 1, y, 0.012),
          this.cellPoint(x + 1, y + 1, 0.012), this.cellPoint(x, y + 1, 0.012)
        ], [0, 1, 0], color);
      }
      if (cell !== 0) return;
      const top = [
        this.cellPoint(x, y, wallHeight), this.cellPoint(x + 1, y, wallHeight),
        this.cellPoint(x + 1, y + 1, wallHeight), this.cellPoint(x, y + 1, wallHeight)
      ];
      this.quad(walls, top, [0, 1, 0], wallTop);
      const sides = [
        { neighbor: at(x, y - 1), normal: [0, 0, -1], a: this.cellPoint(x + 1, y), b: this.cellPoint(x, y) },
        { neighbor: at(x, y + 1), normal: [0, 0, 1], a: this.cellPoint(x, y + 1), b: this.cellPoint(x + 1, y + 1) },
        { neighbor: at(x - 1, y), normal: [1, 0, 0], a: this.cellPoint(x, y), b: this.cellPoint(x, y + 1) },
        { neighbor: at(x + 1, y), normal: [-1, 0, 0], a: this.cellPoint(x + 1, y + 1), b: this.cellPoint(x + 1, y) }
      ];
      sides.forEach(side => {
        if (side.neighbor === 0) return;
        const a = side.a;
        const b = side.b;
        this.quad(walls, [a, b, [b[0], wallHeight, b[2]], [a[0], wallHeight, a[2]]], side.normal, wallColor);
      });
    });
    this.deleteMesh(this.floorMesh);
    this.deleteMesh(this.wallMesh);
    this.floorMesh = this.upload(floors);
    this.wallMesh = this.upload(walls);
    this.buildGround();
  }

  buildGround() {
    const size = this.extent * 1.4;
    const ground = [];
    const color = this.darkMode ? [0.065, 0.09, 0.075] : [0.79, 0.83, 0.77];
    this.quad(ground, [[-size, -0.025, -size], [size, -0.025, -size], [size, -0.025, size], [-size, -0.025, size]],
      [0, 1, 0], color);
    this.deleteMesh(this.groundMesh);
    this.groundMesh = this.upload(ground);
    const lines = [];
    const lineColor = this.darkMode ? [0.14, 0.19, 0.16] : [0.68, 0.73, 0.66];
    const limit = Math.ceil(size);
    for (let value = -limit; value <= limit; value++) {
      lines.push(-limit, -0.02, value, 0, 1, 0, ...lineColor, limit, -0.02, value, 0, 1, 0, ...lineColor);
      lines.push(value, -0.02, -limit, 0, 1, 0, ...lineColor, value, -0.02, limit, 0, 1, 0, ...lineColor);
    }
    this.deleteMesh(this.gridMesh);
    this.gridMesh = this.upload(lines, this.gl.LINES);
  }

  cylinder(vertices, radius, bottom, top, color, centerX = 0, centerZ = 0, segments = 32) {
    for (let index = 0; index < segments; index++) {
      const first = index / segments * Math.PI * 2;
      const second = (index + 1) / segments * Math.PI * 2;
      const a = [centerX + Math.cos(first) * radius, centerZ + Math.sin(first) * radius];
      const b = [centerX + Math.cos(second) * radius, centerZ + Math.sin(second) * radius];
      const push = (point, normal) => vertices.push(...point, ...normal, ...color);
      [[centerX, top, centerZ], [a[0], top, a[1]], [b[0], top, b[1]]].forEach(point => push(point, [0, 1, 0]));
      const normalA = [Math.cos(first), 0, Math.sin(first)];
      const normalB = [Math.cos(second), 0, Math.sin(second)];
      [[a[0], bottom, a[1]], normalA, [b[0], bottom, b[1]], normalB,
        [b[0], top, b[1]], normalB, [a[0], bottom, a[1]], normalA,
        [b[0], top, b[1]], normalB, [a[0], top, a[1]], normalA].forEach((value, vertexIndex) => {
        if (vertexIndex % 2 === 0) this.temporaryPoint = value;
        else push(this.temporaryPoint, value);
      });
    }
  }

  makeRobot() {
    const vertices = [];
    this.cylinder(vertices, 0.175, 0.018, 0.105, [0.15, 0.40, 0.29]);
    this.cylinder(vertices, 0.06, 0.105, 0.145, [0.23, 0.55, 0.39], -0.025, 0, 24);
    this.quad(vertices, [[0.176, 0.108, 0], [0.075, 0.108, -0.055], [0.075, 0.108, 0.055], [0.176, 0.108, 0]],
      [0, 1, 0], [0.9, 0.96, 0.91]);
    return this.upload(vertices);
  }

  setTheme(theme) {
    const darkMode = theme === "dark";
    if (darkMode === this.darkMode) return;
    this.darkMode = darkMode;
    if (this.document) this.buildMap(VacuumMap3D.decode(this.document));
    this.requestRender();
  }

  updateStatus(status, track) {
    this.status = status || {};
    if (Array.isArray(track)) this.track = track;
    if (Array.isArray(this.status.pos) && this.status.pos.length >= 2 && this.center) {
      const target = this.point(Number(this.status.pos[0]), Number(this.status.pos[1]), 0);
      const angle = Number(this.status.phi);
      this.targetPose = { position: target, angle: Number.isFinite(angle) ? angle / 1000 + Math.PI : 0 };
      if (!this.pose) this.pose = { position: [...target], angle: this.targetPose.angle };
    }
    if (track !== this.trackReference) {
      this.trackReference = track;
      const vertices = [];
      this.track.forEach(position => {
        if (!Array.isArray(position) || position.length < 2 || !this.center) return;
        const point = this.point(Number(position[0]), Number(position[1]), 0.026);
        vertices.push(...point, 0, 1, 0, ...(this.darkMode ? [0.55, 0.82, 0.65] : [0.12, 0.35, 0.23]));
      });
      this.deleteMesh(this.trackMesh);
      this.trackMesh = this.upload(vertices, this.gl.LINE_STRIP);
    }
    this.requestRender();
  }

  setFollow(follow) {
    this.follow = Boolean(follow && this.targetPose);
    if (this.follow) {
      this.distance = Math.max(2.8, Math.min(this.distance || this.extent, 6));
      this.pitch = Math.max(this.pitch, 0.65);
    }
    if (this.onFollowChange) this.onFollowChange(this.follow);
    this.requestRender();
  }

  resetView() {
    this.follow = false;
    this.yaw = 0.72;
    this.pitch = 0.86;
    this.distance = Math.max(3.5, this.extent * 1.35);
    if (this.onFollowChange) this.onFollowChange(false);
    this.requestRender();
  }

  resize() {
    const bounds = this.canvas.getBoundingClientRect();
    const ratio = Math.min(2, window.devicePixelRatio || 1);
    const width = Math.max(1, Math.round(bounds.width * ratio));
    const height = Math.max(1, Math.round(bounds.height * ratio));
    if (this.canvas.width !== width || this.canvas.height !== height) {
      this.canvas.width = width;
      this.canvas.height = height;
    }
    this.gl.viewport(0, 0, width, height);
    return width / height;
  }

  start() {
    this.active = true;
    this.requestRender();
  }

  stop() {
    this.active = false;
    if (this.frame) cancelAnimationFrame(this.frame);
    this.frame = null;
  }

  requestRender() {
    if (!this.active || this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = null;
      if (this.active) this.draw();
    });
  }

  draw() {
    if (!this.floorMesh) return;
    const gl = this.gl;
    const aspect = this.resize();
    if (this.pose && this.targetPose) {
      const smoothing = 0.24;
      this.pose.position = this.pose.position.map((value, index) => value + (this.targetPose.position[index] - value) * smoothing);
      const difference = Math.atan2(Math.sin(this.targetPose.angle - this.pose.angle), Math.cos(this.targetPose.angle - this.pose.angle));
      this.pose.angle += difference * smoothing;
      if (this.follow && this.chase) this.yaw = Math.atan2(-Math.cos(this.pose.angle), Math.sin(this.pose.angle));
    }
    const target = this.follow && this.pose ? this.pose.position : [0, 0, 0];
    const horizontal = Math.cos(this.pitch) * this.distance;
    const eye = [
      target[0] + Math.sin(this.yaw) * horizontal,
      target[1] + Math.sin(this.pitch) * this.distance,
      target[2] + Math.cos(this.yaw) * horizontal
    ];
    const projection = VacuumMap3D.perspective(Math.PI / 4, aspect, 0.04, 200);
    const view = VacuumMap3D.lookAt(eye, [target[0], 0.05, target[2]], [0, 1, 0]);
    const viewProjection = VacuumMap3D.multiply(projection, view);
    const background = this.darkMode ? [0.065, 0.09, 0.075, 1] : [0.87, 0.90, 0.85, 1];
    gl.clearColor(...background);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST);
    gl.disable(gl.CULL_FACE);
    gl.useProgram(this.program);
    gl.uniformMatrix4fv(this.locations.viewProjection, false, viewProjection);
    this.drawMesh(this.groundMesh);
    this.drawMesh(this.gridMesh);
    this.drawMesh(this.floorMesh);
    this.drawMesh(this.trackMesh);
    this.drawMesh(this.wallMesh);
    if (this.pose) {
      const angle = this.pose.angle;
      const model = new Float32Array([
        Math.cos(angle), 0, -Math.sin(angle), 0,
        0, 1, 0, 0,
        Math.sin(angle), 0, Math.cos(angle), 0,
        this.pose.position[0], 0.014, this.pose.position[2], 1
      ]);
      this.drawMesh(this.robotMesh, model);
    }
    if (this.pose && this.targetPose) {
      const moving = this.pose.position.some((value, index) => Math.abs(value - this.targetPose.position[index]) > 0.0005)
        || Math.abs(Math.atan2(Math.sin(this.targetPose.angle - this.pose.angle), Math.cos(this.targetPose.angle - this.pose.angle))) > 0.002;
      if (moving) this.requestRender();
    }
  }

  bindGestures() {
    this.canvas.addEventListener("pointerdown", event => {
      this.canvas.setPointerCapture(event.pointerId);
      this.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
      if (this.pointers.size === 2) {
        const [first, second] = [...this.pointers.values()];
        this.pinchDistance = Math.hypot(first.x - second.x, first.y - second.y);
      }
    });
    this.canvas.addEventListener("pointermove", event => {
      const previous = this.pointers.get(event.pointerId);
      if (!previous) return;
      this.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
      if (this.pointers.size === 2) {
        const [first, second] = [...this.pointers.values()];
        const distance = Math.hypot(first.x - second.x, first.y - second.y);
        if (this.pinchDistance) this.distance = VacuumMap3D.clamp(this.distance * this.pinchDistance / Math.max(1, distance), 1.2, this.extent * 2.5);
        this.pinchDistance = distance;
      } else if (this.pointers.size === 1) {
        this.setFollow(false);
        this.yaw -= (event.clientX - previous.x) * 0.008;
        this.pitch = VacuumMap3D.clamp(this.pitch + (event.clientY - previous.y) * 0.006, 0.18, 1.45);
      }
      this.requestRender();
    });
    const release = event => {
      this.pointers.delete(event.pointerId);
      this.pinchDistance = null;
    };
    this.canvas.addEventListener("pointerup", release);
    this.canvas.addEventListener("pointercancel", release);
    this.canvas.addEventListener("wheel", event => {
      event.preventDefault();
      this.distance = VacuumMap3D.clamp(this.distance * Math.exp(event.deltaY * 0.001), 1.2, this.extent * 2.5);
      this.requestRender();
    }, { passive: false });
    this.canvas.addEventListener("dblclick", () => this.setFollow(true));
  }

  static clamp(value, minimum, maximum) {
    return Math.max(minimum, Math.min(maximum, value));
  }

  static perspective(fov, aspect, near, far) {
    const f = 1 / Math.tan(fov / 2);
    const range = 1 / (near - far);
    return new Float32Array([
      f / aspect, 0, 0, 0,
      0, f, 0, 0,
      0, 0, (far + near) * range, -1,
      0, 0, 2 * far * near * range, 0
    ]);
  }

  static lookAt(eye, center, up) {
    let zx = eye[0] - center[0];
    let zy = eye[1] - center[1];
    let zz = eye[2] - center[2];
    let length = Math.hypot(zx, zy, zz);
    zx /= length; zy /= length; zz /= length;
    let xx = up[1] * zz - up[2] * zy;
    let xy = up[2] * zx - up[0] * zz;
    let xz = up[0] * zy - up[1] * zx;
    length = Math.hypot(xx, xy, xz);
    xx /= length; xy /= length; xz /= length;
    const yx = zy * xz - zz * xy;
    const yy = zz * xx - zx * xz;
    const yz = zx * xy - zy * xx;
    return new Float32Array([
      xx, yx, zx, 0,
      xy, yy, zy, 0,
      xz, yz, zz, 0,
      -(xx * eye[0] + xy * eye[1] + xz * eye[2]),
      -(yx * eye[0] + yy * eye[1] + yz * eye[2]),
      -(zx * eye[0] + zy * eye[1] + zz * eye[2]), 1
    ]);
  }

  static multiply(a, b) {
    const output = new Float32Array(16);
    for (let column = 0; column < 4; column++) {
      for (let row = 0; row < 4; row++) {
        output[column * 4 + row] = a[row] * b[column * 4]
          + a[4 + row] * b[column * 4 + 1]
          + a[8 + row] * b[column * 4 + 2]
          + a[12 + row] * b[column * 4 + 3];
      }
    }
    return output;
  }
}
