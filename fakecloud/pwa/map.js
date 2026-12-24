class VacuumMap {
  constructor(canvas, onRoomTap, onZoneDraw) {
    this.canvas = canvas;
    this.context = canvas.getContext("2d");
    this.scale = 1;
    this.offsetX = 0;
    this.offsetY = 0;
    this.pointers = new Map();
    this.rooms = [];
    this.selectedRooms = [];
    this.selectionMode = false;
    this.targetMode = null;
    this.zone = null;
    this.restrictions = null;
    this.track = [];
    this.darkMode = false;
    this.onRoomTap = onRoomTap;
    this.onZoneDraw = onZoneDraw;
    this.bindGestures();
  }

  setData(document, preserveView = false) {
    const previous = preserveView && this.image ? {
      width: this.width,
      resolution: this.resolution,
      xMin: this.xMin,
      yMin: this.yMin,
      scale: this.scale,
      offsetX: this.offsetX,
      offsetY: this.offsetY
    } : null;
    this.document = document;
    this.width = Number(document.width);
    this.height = Number(document.height);
    this.resolution = Number(document.resolution) || 0.05;
    this.xMin = Number(document.x_min) || 0;
    this.yMin = Number(document.y_min) || 0;
    this.cells = this.decode(document.map);
    this.rooms = this.prepareRooms(document.smartArea?.value);
    this.image = this.makeImage();
    if (!previous) {
      this.fit();
      return;
    }
    this.scale = previous.scale * this.resolution / previous.resolution;
    const referenceX = previous.width * previous.scale + previous.offsetX;
    const updatedReferenceX = this.width - (previous.xMin - this.xMin) / this.resolution;
    this.offsetX = referenceX - updatedReferenceX * this.scale;
    this.offsetY = previous.offsetY
      - (previous.yMin - this.yMin) / this.resolution * this.scale;
    this.draw(this.status);
  }

  setTheme(theme) {
    const darkMode = theme === "dark";
    if (this.darkMode === darkMode) return;
    this.darkMode = darkMode;
    if (this.document) this.image = this.makeImage();
    this.draw(this.status);
  }

  prepareRooms(rooms) {
    if (!Array.isArray(rooms)) return [];
    return rooms.filter(room => Number.isInteger(room.id)
      && Array.isArray(room.vertexs || room.vertices)
      && (room.vertexs || room.vertices).length >= 3).map(room => {
      const vertices = room.vertexs || room.vertices;
      let area = 0;
      let x = 0;
      let y = 0;
      vertices.forEach((vertex, index) => {
        const next = vertices[(index + 1) % vertices.length];
        const cross = vertex[0] * next[1] - next[0] * vertex[1];
        area += cross;
        x += (vertex[0] + next[0]) * cross;
        y += (vertex[1] + next[1]) * cross;
      });
      const divisor = Math.abs(area) > 1 ? 3 * area : 2 * vertices.length;
      if (Math.abs(area) <= 1) {
        x = vertices.reduce((sum, vertex) => sum + vertex[0], 0);
        y = vertices.reduce((sum, vertex) => sum + vertex[1], 0);
      }
      let name = `Room ${room.id + 1}`;
      try {
        const binary = atob(room.name || "");
        const bytes = Uint8Array.from(binary, character => character.charCodeAt(0));
        name = new TextDecoder().decode(bytes).trim() || name;
      } catch {}
      return { id: room.id, name: name.slice(0, 60), vertices, center: [x / divisor, y / divisor] };
    });
  }

  getRooms() {
    return this.rooms.map(({ id, name }) => ({ id, name }));
  }

  getRestrictions() {
    const areas = this.document?.area;
    if (!Array.isArray(areas)) return [];
    return areas.flatMap(area => {
      const vertices = area?.vertexs;
      if (!Array.isArray(vertices)) return [];
      if (area.active === "forbid" && vertices.length >= 4) {
        return [{ type: "forbid", zone: [...vertices[0], ...vertices[2]] }];
      }
      if (area.active === "line" && vertices.length >= 2) {
        return [{ type: "line", points: [...vertices[0], ...vertices[1]] }];
      }
      return [];
    });
  }

  setRestrictions(restrictions) {
    this.restrictions = restrictions;
    this.draw(this.status);
  }

  setCleaningTarget(mode, zone) {
    this.targetMode = mode;
    this.zone = zone;
    this.canvas.style.cursor = ["zone", "forbid", "line"].includes(mode) ? "crosshair" : "grab";
    this.canvas.setAttribute("aria-label", mode === "zone" || mode === "forbid"
      ? "Vacuum map. Drag to draw a rectangular area."
      : mode === "line"
        ? "Vacuum map. Drag to draw a virtual wall."
        : mode === "spot"
          ? "Vacuum map. Tap a location to place a cleaning spot."
          : "Vacuum map with room names, cleaning trail, and live robot position. Drag to pan.");
    this.draw(this.status);
  }

  setRoomSelection(roomIds, selectionMode) {
    this.selectedRooms = roomIds;
    this.selectionMode = selectionMode;
    this.canvas.setAttribute("aria-label", selectionMode
      ? "Select rooms in cleaning order by tapping the map."
      : "Vacuum map with room names, cleaning trail, and live robot position. Drag to pan.");
    this.draw(this.status);
  }

  roomAt(clientX, clientY) {
    const bounds = this.canvas.getBoundingClientRect();
    const ratio = window.devicePixelRatio || 1;
    const x = (clientX - bounds.left) * ratio;
    const y = (clientY - bounds.top) * ratio;
    return this.rooms.find(room => {
      let inside = false;
      const points = room.vertices.map(vertex => this.point(vertex));
      for (let index = 0, previous = points.length - 1; index < points.length; previous = index++) {
        const a = points[index];
        const b = points[previous];
        if ((a.y > y) !== (b.y > y)
            && x < (b.x - a.x) * (y - a.y) / (b.y - a.y) + a.x) inside = !inside;
      }
      return inside;
    });
  }

  decode(encoded) {
    if (!Number.isInteger(this.width) || !Number.isInteger(this.height)
        || this.width < 1 || this.height < 1 || this.width * this.height > 16777216) {
      throw new Error("Invalid map dimensions");
    }
    const binary = atob(String(encoded).replace(/ /g, "+"));
    const input = Uint8Array.from(binary, character => character.charCodeAt(0));
    const output = new Uint8Array(this.width * this.height);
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

  makeImage() {
    const image = document.createElement("canvas");
    image.width = this.width;
    image.height = this.height;
    const context = image.getContext("2d");
    const pixels = context.createImageData(this.width, this.height);
    const wallCanvas = document.createElement("canvas");
    wallCanvas.width = this.width;
    wallCanvas.height = this.height;
    const wallContext = wallCanvas.getContext("2d");
    const wallPixels = wallContext.createImageData(this.width, this.height);
    const palette = this.darkMode ? [
      [27, 35, 30], [82, 76, 127], [129, 107, 49], [47, 112, 94],
      [45, 94, 116], [123, 79, 59], [94, 74, 113], [64, 96, 107]
    ] : [
      [245, 247, 242], [181, 177, 238], [246, 218, 102], [134, 224, 199],
      [105, 188, 219], [239, 190, 157], [203, 185, 225], [169, 207, 222]
    ];
    let left = this.width;
    let top = this.height;
    let right = -1;
    let bottom = -1;
    this.cells.forEach((cell, index) => {
      if (cell === 127) return;
      const x = index % this.width;
      const y = Math.floor(index / this.width);
      const offset = (y * this.width + this.width - 1 - x) * 4;
      if (cell === 0) {
        wallPixels.data[offset] = this.darkMode ? 124 : 132;
        wallPixels.data[offset + 1] = this.darkMode ? 145 : 147;
        wallPixels.data[offset + 2] = this.darkMode ? 131 : 136;
        wallPixels.data[offset + 3] = 255;
      } else {
        const color = cell === 255 ? palette[0] : palette[cell % (palette.length - 1) + 1];
        pixels.data[offset] = color[0];
        pixels.data[offset + 1] = color[1];
        pixels.data[offset + 2] = color[2];
        pixels.data[offset + 3] = 255;
      }
      left = Math.min(left, x);
      right = Math.max(right, x);
      top = Math.min(top, y);
      bottom = Math.max(bottom, y);
    });
    context.putImageData(pixels, 0, 0);
    const rooms = this.drawRooms(palette, pixels);
    if (rooms) context.drawImage(rooms, 0, 0);
    wallContext.putImageData(wallPixels, 0, 0);
    context.drawImage(wallCanvas, 0, 0);
    if (right < left) throw new Error("The map is empty");
    const padding = 3;
    this.bounds = {
      left: Math.max(0, this.width - 1 - right - padding),
      top: Math.max(0, top - padding),
      right: Math.min(this.width - 1, this.width - 1 - left + padding),
      bottom: Math.min(this.height - 1, bottom + padding)
    };
    return image;
  }

  drawRooms(palette, floorPixels) {
    const rooms = this.document.smartArea?.value;
    if (!Array.isArray(rooms)) return null;
    const canvas = document.createElement("canvas");
    canvas.width = this.width;
    canvas.height = this.height;
    const context = canvas.getContext("2d");
    rooms.forEach(room => {
      const vertices = room.vertexs || room.vertices;
      if (!Array.isArray(vertices) || vertices.length < 3) return;
      const color = palette[(Number(room.id) || 0) % (palette.length - 1) + 1];
      context.fillStyle = `rgb(${color.join(",")})`;
      context.beginPath();
      vertices.forEach((vertex, index) => {
        const x = this.width - 1 - (Number(vertex[0]) / 1000 - this.xMin) / this.resolution;
        const y = (Number(vertex[1]) / 1000 - this.yMin) / this.resolution;
        if (index === 0) context.moveTo(x, y);
        else context.lineTo(x, y);
      });
      context.closePath();
      context.fill();
    });
    const floor = document.createElement("canvas");
    floor.width = this.width;
    floor.height = this.height;
    floor.getContext("2d").putImageData(floorPixels, 0, 0);
    context.globalCompositeOperation = "destination-in";
    context.drawImage(floor, 0, 0);
    return canvas;
  }

  resize() {
    const bounds = this.canvas.getBoundingClientRect();
    const ratio = window.devicePixelRatio || 1;
    const width = Math.max(1, Math.round(bounds.width * ratio));
    const height = Math.max(1, Math.round(bounds.height * ratio));
    const changed = this.canvas.width !== width || this.canvas.height !== height;
    this.canvas.width = width;
    this.canvas.height = height;
    return changed;
  }

  fit() {
    if (!this.image) return;
    this.resize();
    const width = this.bounds.right - this.bounds.left + 1;
    const height = this.bounds.bottom - this.bounds.top + 1;
    this.scale = Math.min(this.canvas.width / width, this.canvas.height / height) * 0.94;
    this.offsetX = (this.canvas.width - width * this.scale) / 2 - this.bounds.left * this.scale;
    this.offsetY = (this.canvas.height - height * this.scale) / 2 - this.bounds.top * this.scale;
    this.draw();
  }

  point(position) {
    if (!Array.isArray(position) || position.length < 2) return null;
    const x = Number(position[0]);
    const y = Number(position[1]);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    return {
      x: (this.width - (x / 1000 - this.xMin) / this.resolution) * this.scale + this.offsetX,
      y: (y / 1000 - this.yMin) / this.resolution * this.scale + this.offsetY
    };
  }

  worldPoint(point) {
    if (!point || !this.image) return null;
    return [
      Math.round(((this.width - (point.x - this.offsetX) / this.scale) * this.resolution
        + this.xMin) * 1000),
      Math.round(((point.y - this.offsetY) / this.scale * this.resolution + this.yMin) * 1000)
    ];
  }

  drawMarker(point, color, angle) {
    if (!point) return;
    const context = this.context;
    const radius = Math.max(8, Math.min(14, this.canvas.width / 35));
    context.save();
    context.translate(point.x, point.y);
    context.fillStyle = color;
    context.strokeStyle = "#ffffff";
    context.lineWidth = Math.max(2, radius / 5);
    context.beginPath();
    context.arc(0, 0, radius, 0, Math.PI * 2);
    context.fill();
    context.stroke();
    if (Number.isFinite(angle)) {
      context.rotate(angle);
      context.fillStyle = "#ffffff";
      context.beginPath();
      context.moveTo(radius * 0.7, 0);
      context.lineTo(-radius * 0.25, -radius * 0.42);
      context.lineTo(-radius * 0.25, radius * 0.42);
      context.closePath();
      context.fill();
    }
    context.restore();
  }

  startTrackAnimation(fromSegment = 0, animationDuration) {
    if (this.trackAnimation?.frame) cancelAnimationFrame(this.trackAnimation.frame);
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      this.trackAnimation = null;
      this.draw(this.status);
      return;
    }
    const segments = this.track.length - 1;
    this.trackAnimation = {
      fromSegment,
      startedAt: performance.now(),
      duration: Number.isFinite(animationDuration) && animationDuration > 0
        ? animationDuration
        : Math.min(1600, 300 + (segments - fromSegment) * 40)
    };
    const step = () => {
      if (!this.trackAnimation) return;
      this.draw(this.status);
      if (this.trackAnimation) {
        this.trackAnimation.frame = requestAnimationFrame(step);
      }
    };
    step();
  }

  drawTrack() {
    if (!Array.isArray(this.track) || this.track.length < 2) return;
    let visibleSegments = this.track.length - 1;
    if (this.trackAnimation) {
      const animation = this.trackAnimation;
      const progress = Math.min(1, (performance.now() - animation.startedAt) / animation.duration);
      const eased = 1 - Math.pow(1 - progress, 3);
      visibleSegments = animation.fromSegment + (visibleSegments - animation.fromSegment) * eased;
      if (progress === 1) this.trackAnimation = null;
    }
    const completeSegments = Math.floor(visibleSegments);
    const points = this.track.slice(0, completeSegments + 1).map(position => this.point(position));
    if (completeSegments < this.track.length - 1) {
      const from = this.track[completeSegments];
      const to = this.track[completeSegments + 1];
      const fraction = visibleSegments - completeSegments;
      points.push(this.point([
        from[0] + (to[0] - from[0]) * fraction,
        from[1] + (to[1] - from[1]) * fraction
      ]));
    }
    const context = this.context;
    const ratio = window.devicePixelRatio || 1;
    context.save();
    context.strokeStyle = this.darkMode ? "rgba(139, 208, 165, 0.78)" : "rgba(39, 103, 73, 0.7)";
    context.lineWidth = Math.max(2, ratio * 2);
    context.lineCap = "round";
    context.lineJoin = "round";
    context.beginPath();
    points.forEach((point, index) => {
      if (!point) return;
      if (index === 0) context.moveTo(point.x, point.y);
      else context.lineTo(point.x, point.y);
    });
    context.stroke();
    context.restore();
  }

  drawZone() {
    let zone = this.zone;
    if (this.draftZone) {
      const start = this.worldPoint(this.draftZone[0]);
      const end = this.worldPoint(this.draftZone[1]);
      zone = start && end ? [...start, ...end] : null;
    }
    if (!zone || zone.some(point => !point)) return;
    const first = this.point(zone.slice(0, 2));
    const second = this.point(zone.slice(2, 4));
    if (!first || !second) return;
    const ratio = window.devicePixelRatio || 1;
    const context = this.context;
    context.save();
    if (this.targetMode === "line") {
      context.strokeStyle = "#c84b43";
      context.lineWidth = Math.max(4, ratio * 4);
      context.lineCap = "round";
      context.beginPath();
      context.moveTo(first.x, first.y);
      context.lineTo(second.x, second.y);
      context.stroke();
    } else {
      context.fillStyle = "rgba(39, 103, 73, 0.2)";
      context.strokeStyle = "#276749";
      context.lineWidth = Math.max(2, ratio * 2);
      context.setLineDash([8 * ratio, 5 * ratio]);
      context.fillRect(first.x, first.y, second.x - first.x, second.y - first.y);
      context.strokeRect(first.x, first.y, second.x - first.x, second.y - first.y);
    }
    context.restore();
  }

  drawRestrictions() {
    const restrictions = Array.isArray(this.restrictions) ? this.restrictions : this.getRestrictions();
    const context = this.context;
    const ratio = window.devicePixelRatio || 1;
    context.save();
    restrictions.forEach(restriction => {
      const coordinates = restriction.type === "forbid" ? restriction.zone : restriction.points;
      if (!Array.isArray(coordinates) || coordinates.length !== 4) return;
      const first = this.point(coordinates.slice(0, 2));
      const second = this.point(coordinates.slice(2, 4));
      if (!first || !second) return;
      context.strokeStyle = "#c84b43";
      context.fillStyle = "rgba(200, 75, 67, 0.22)";
      context.lineWidth = Math.max(2, ratio * 2);
      if (restriction.type === "forbid") {
        context.fillRect(first.x, first.y, second.x - first.x, second.y - first.y);
        context.strokeRect(first.x, first.y, second.x - first.x, second.y - first.y);
      } else {
        context.lineWidth = Math.max(4, ratio * 4);
        context.lineCap = "round";
        context.beginPath();
        context.moveTo(first.x, first.y);
        context.lineTo(second.x, second.y);
        context.stroke();
      }
    });
    context.restore();
  }

  drawRoomLabels() {
    const context = this.context;
    const ratio = window.devicePixelRatio || 1;
    const fontSize = Math.max(11, Math.min(15, this.canvas.width / 42)) * ratio;
    context.font = `600 ${fontSize}px -apple-system, BlinkMacSystemFont, sans-serif`;
    context.textAlign = "center";
    context.textBaseline = "middle";
    this.rooms.forEach(room => {
      const center = this.point(room.center);
      const order = this.selectedRooms.indexOf(room.id);
      const label = order >= 0 ? `${order + 1} · ${room.name}` : room.name;
      const width = context.measureText(label).width + 18 * ratio;
      const height = 27 * ratio;
      context.fillStyle = order >= 0
        ? (this.darkMode ? "rgba(57, 124, 84, 0.96)" : "rgba(39, 103, 73, 0.94)")
        : (this.darkMode ? "rgba(17, 23, 19, 0.88)" : "rgba(255, 255, 255, 0.84)");
      context.strokeStyle = order >= 0
        ? (this.darkMode ? "#8bd0a5" : "#276749")
        : (this.darkMode ? "rgba(190, 210, 195, 0.22)" : "rgba(65, 85, 72, 0.2)");
      context.lineWidth = ratio;
      context.beginPath();
      context.roundRect(center.x - width / 2, center.y - height / 2, width, height, height / 2);
      context.fill();
      context.stroke();
      context.fillStyle = order >= 0 ? "#ffffff" : (this.darkMode ? "#e7ede8" : "#34483b");
      context.fillText(label, center.x, center.y + ratio * 0.5);
    });
  }

  draw(status = {}) {
    if (!this.image) return;
    const context = this.context;
    context.clearRect(0, 0, this.canvas.width, this.canvas.height);
    context.imageSmoothingEnabled = false;
    context.drawImage(this.image, this.offsetX, this.offsetY,
      this.width * this.scale, this.height * this.scale);
    this.drawRestrictions();
    this.drawTrack();
    this.drawZone();
    this.drawRoomLabels();
    const charger = this.point(this.document.chargeHandlePos);
    this.drawMarker(charger, this.darkMode ? "#a2b0a7" : "#64736a");
    const robot = this.point(status.pos);
    this.drawMarker(robot, this.darkMode ? "#79c895" : "#276749", Number(status.phi) / 1000 - Math.PI);
  }

  updateStatus(status, track, animationDuration) {
    const previousTrack = this.track;
    this.status = status || {};
    if (Array.isArray(track)) this.track = track;
    const previousLast = previousTrack.at(-1);
    const currentLast = this.track.at(-1);
    const unchanged = previousTrack.length === this.track.length
      && previousLast?.[0] === currentLast?.[0] && previousLast?.[1] === currentLast?.[1];
    if (!unchanged && this.track.length > 1) {
      const appended = previousTrack.length > 1 && this.track.length > previousTrack.length
        && previousLast?.[0] === this.track[previousTrack.length - 1]?.[0]
        && previousLast?.[1] === this.track[previousTrack.length - 1]?.[1];
      this.startTrackAnimation(appended ? previousTrack.length - 1 : 0, animationDuration);
    } else if (!this.trackAnimation) {
      this.draw(this.status);
    }
  }

  bindGestures() {
    const canvasPoint = event => {
      const bounds = this.canvas.getBoundingClientRect();
      const ratio = window.devicePixelRatio || 1;
      return {
        x: (event.clientX - bounds.left) * ratio,
        y: (event.clientY - bounds.top) * ratio
      };
    };
    this.canvas.addEventListener("pointerdown", event => {
      this.canvas.setPointerCapture(event.pointerId);
      const point = canvasPoint(event);
      this.pointers.set(event.pointerId, {
        x: event.clientX, y: event.clientY, startX: event.clientX, startY: event.clientY
      });
      this.moved = this.pointers.size > 1;
      if (["zone", "forbid", "line"].includes(this.targetMode)) this.draftZone = [point, point];
    });
    this.canvas.addEventListener("pointermove", event => {
      if (!this.pointers.has(event.pointerId)) return;
      const previous = this.pointers.get(event.pointerId);
      if (Math.hypot(event.clientX - previous.startX, event.clientY - previous.startY) > 6) {
        this.moved = true;
      }
      this.pointers.set(event.pointerId, { ...previous, x: event.clientX, y: event.clientY });
      if (this.pointers.size !== 1) return;
      if (["zone", "forbid", "line"].includes(this.targetMode)) {
        this.draftZone = [this.draftZone[0], canvasPoint(event)];
      } else {
        const ratio = window.devicePixelRatio || 1;
        this.offsetX += (event.clientX - previous.x) * ratio;
        this.offsetY += (event.clientY - previous.y) * ratio;
      }
      this.draw(this.status);
    });
    const release = event => {
      const wasTap = event.type === "pointerup" && !this.moved && this.pointers.size === 1;
      this.pointers.delete(event.pointerId);
      if (wasTap && this.onRoomTap) {
        this.draftZone = null;
        const room = this.roomAt(event.clientX, event.clientY);
        this.onRoomTap(room?.id, this.worldPoint(canvasPoint(event)));
        this.draw(this.status);
      } else if (event.type === "pointerup" && ["zone", "forbid", "line"].includes(this.targetMode) && this.draftZone) {
        const start = this.worldPoint(this.draftZone[0]);
        const end = this.worldPoint(this.draftZone[1]);
        this.draftZone = null;
        if (start && end && this.onZoneDraw) this.onZoneDraw([...start, ...end]);
        this.draw(this.status);
      } else if (event.type === "pointercancel") {
        this.draftZone = null;
        this.draw(this.status);
      }
    };
    this.canvas.addEventListener("pointerup", release);
    this.canvas.addEventListener("pointercancel", release);
  }
}
