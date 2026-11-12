// 3D_Shower WebGL2 renderer. Draws the buffers built by shower3d-engine.js:
//   - rectangles as instances of one unit box, every other prism from one merged buffer;
//   - per-object colour and state (visible, selected, hovered, findings, alpha) live in two small
//     textures, so filters and highlights never rebuild geometry;
//   - hemisphere + sun + a weak viewer fill light on flat normals, dark edge lines on top;
//   - translucent objects in a second pass; chunks outside the view are skipped;
//   - picking renders object ids into an off-screen target and reads the pixel under the pointer.
(function (root) {
  "use strict";

  const Engine = root.CDMIR3DEngine;
  const FLAG = { VISIBLE: 1, SELECTED: 2, HOVER: 4, REVIEW: 16, MULTI: 32, ASSEMBLY: 64 };

  const VERTEX_SOURCE = `
precision highp float;
precision highp int;
uniform mat4 uViewProj;
uniform highp sampler2D uObjColor;
uniform highp sampler2D uObjState;
uniform int uPass;
uniform vec2 uPixelOffset;
uniform float uExplode;
#ifdef INSTANCED
layout(location = 0) in vec3 aCorner;
layout(location = 1) in vec3 aCentre;
layout(location = 2) in vec3 aSize;
layout(location = 3) in vec3 aRot;
#else
layout(location = 0) in vec4 aPosition;
#endif
out vec3 vWorld;
flat out vec4 vColor;
flat out int vFlags;
flat out vec3 vPick;
void main() {
#ifdef INSTANCED
  float index = aRot.z;
  vec2 local = vec2(aCorner.x * aSize.x, aCorner.y * aSize.y);
  vec3 world = vec3(aCentre.x + local.x * aRot.x - local.y * aRot.y,
                    aCentre.y + local.x * aRot.y + local.y * aRot.x,
                    aCentre.z + aCorner.z * aSize.z);
#else
  float index = aPosition.w;
  vec3 world = aPosition.xyz;
#endif
  int i = int(index + 0.5);
  ivec2 cell = ivec2(i % ${Engine.STATE_TEXTURE_WIDTH}, i / ${Engine.STATE_TEXTURE_WIDTH});
  vec4 state = texelFetch(uObjState, cell, 0);
  vec4 color = texelFetch(uObjColor, cell, 0);
  int flags = int(state.r * 255.0 + 0.5);
  bool shown = (flags & 1) != 0;
  bool translucent = state.g < 0.995;
  world.z += floor(state.b * 255.0 + 0.5) * uExplode;
  if (uPass == 0 && translucent) shown = false;
  if (uPass == 1 && !translucent) shown = false;
  vWorld = world;
  vColor = vec4(color.rgb, state.g);
  vFlags = flags;
  int id = i + 1;
  vPick = vec3(float(id & 255), float((id >> 8) & 255), float((id >> 16) & 255)) / 255.0;
  vec4 clip = uViewProj * vec4(world, 1.0);
  clip.xy += uPixelOffset;
  gl_Position = shown ? clip : vec4(2.0, 2.0, 2.0, 1.0);
}`;

  const FRAGMENT_SOURCE = `
precision highp float;
precision highp int;
in vec3 vWorld;
flat in vec4 vColor;
flat in int vFlags;
flat in vec3 vPick;
uniform int uMode;
uniform int uClip;
uniform vec3 uClipMin;
uniform vec3 uClipMax;
uniform vec3 uViewDir;
uniform vec3 uSunDir;
uniform float uFindingTint;
uniform vec4 uLineColor;
uniform float uLighting;
out vec4 outColor;
void main() {
  if (uClip == 1 && (any(lessThan(vWorld, uClipMin)) || any(greaterThan(vWorld, uClipMax)))) discard;
  if (uMode == 1) { outColor = vec4(vPick, 1.0); return; }
#ifdef LINES
  if (uMode == 2) { outColor = uLineColor; return; }
  outColor = vec4(vColor.rgb * 0.30, min(1.0, vColor.a + 0.3) * 0.92);
#else
  vec3 base = vColor.rgb;
  if ((vFlags & 64) != 0) base = mix(base, vec3(0.97, 0.64, 0.16), uFindingTint * 0.75);
  if ((vFlags & 16) != 0) base = mix(base, vec3(0.94, 0.25, 0.27), uFindingTint);
  if ((vFlags & 4) != 0) base = mix(base, vec3(1.0), 0.25);
  if ((vFlags & 34) != 0) base = mix(base, vec3(1.0, 0.86, 0.32), 0.66);
  vec3 n = normalize(cross(dFdx(vWorld), dFdy(vWorld)));
  if (dot(n, uViewDir) < 0.0) n = -n;
  float hemi = n.z * 0.5 + 0.5;
  vec3 ambient = mix(vec3(0.34, 0.35, 0.40), vec3(0.66, 0.69, 0.74), hemi);
  float sun = max(dot(n, uSunDir), 0.0);
  float fill = max(dot(n, uViewDir), 0.0);
  vec3 lit = base * (ambient + vec3(0.50, 0.48, 0.43) * sun + vec3(0.08) * fill);
  lit = mix(base, lit, uLighting);
  if (!gl_FrontFacing) lit = base * 0.34 + vec3(0.06, 0.03, 0.03);
  outColor = vec4(lit, vColor.a);
#endif
}`;

  const BACKGROUND_VERTEX = `#version 300 es
out vec2 vUv;
void main() {
  vec2 p = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
  vUv = p;
  gl_Position = vec4(p * 2.0 - 1.0, 0.999, 1.0);
}`;
  const BACKGROUND_FRAGMENT = `#version 300 es
precision mediump float;
in vec2 vUv;
uniform vec3 uTop;
uniform vec3 uBottom;
out vec4 outColor;
void main() { outColor = vec4(mix(uBottom, uTop, vUv.y), 1.0); }`;

  function compile(gl, type, source) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    return shader;
  }

  // Compiling and linking are only queued here: the GPU process works on them while the page
  // reads the scene. `resolve` asks for the result, which is the first call that has to wait.
  function link(gl, vertex, fragment, names) {
    const program = gl.createProgram();
    const shaders = [compile(gl, gl.VERTEX_SHADER, vertex), compile(gl, gl.FRAGMENT_SHADER, fragment)];
    shaders.forEach((shader) => gl.attachShader(program, shader));
    gl.linkProgram(program);
    return { program: program, uniforms: null, names: names, shaders: shaders };
  }

  function resolve(gl, entry) {
    if (entry.uniforms) return entry;
    if (!gl.getProgramParameter(entry.program, gl.LINK_STATUS) && !gl.isContextLost()) {
      const logs = entry.shaders.map((shader) => gl.getShaderInfoLog(shader)).concat(gl.getProgramInfoLog(entry.program));
      throw new Error("shader program: " + logs.filter(Boolean).join(" | "));
    }
    entry.uniforms = {};
    entry.names.forEach((name) => { entry.uniforms[name] = gl.getUniformLocation(entry.program, name); });
    return entry;
  }

  const UNIFORMS = [
    "uViewProj", "uObjColor", "uObjState", "uPass", "uPixelOffset", "uMode", "uClip", "uClipMin", "uClipMax",
    "uViewDir", "uSunDir", "uFindingTint", "uLineColor", "uLighting", "uExplode"
  ];

  function createRenderer(canvas, options) {
    const settings = options || {};
    const attributes = { alpha: false, depth: true, stencil: false, powerPreference: "high-performance", preserveDrawingBuffer: false };
    // A GPU-backed context first. When the browser only has a software GL it refuses that one,
    // and the second request takes the software context without multisampling, which is the
    // single most expensive thing a software rasteriser does.
    let gl = canvas.getContext("webgl2", Object.assign({ antialias: settings.antialias !== false, failIfMajorPerformanceCaveat: true }, attributes));
    let software = false;
    if (!gl) {
      gl = canvas.getContext("webgl2", Object.assign({ antialias: false }, attributes));
      software = Boolean(gl);
    }
    if (!gl) return null;

    const self = {
      gl: gl,
      lost: false,
      stats: { frames: 0, draw_calls: 0, chunks_drawn: 0, chunks_total: 0, triangles: 0, gpu_bytes: 0, last_ms: 0 },
      background: { top: [0.075, 0.115, 0.175], bottom: [0.035, 0.05, 0.08] }
    };
    let programs = null;
    let buffers = null;      // CPU data from Engine.buildBuffers
    let gpu = null;          // GL objects for the current scene
    let colorData = null;
    let stateData = null;
    let translucentCount = 0;
    let pick = { framebuffer: null, texture: null, depth: null, width: 0, height: 0, dirty: true, pixels: null, key: "" };

    function init() {
      const define = (flags) => "#version 300 es\n" + flags.map((flag) => "#define " + flag + "\n").join("");
      programs = {
        meshFill: link(gl, define([]) + VERTEX_SOURCE, define([]) + FRAGMENT_SOURCE, UNIFORMS),
        boxFill: link(gl, define(["INSTANCED"]) + VERTEX_SOURCE, define([]) + FRAGMENT_SOURCE, UNIFORMS),
        meshLine: link(gl, define([]) + VERTEX_SOURCE, define(["LINES"]) + FRAGMENT_SOURCE, UNIFORMS),
        boxLine: link(gl, define(["INSTANCED"]) + VERTEX_SOURCE, define(["LINES"]) + FRAGMENT_SOURCE, UNIFORMS),
        background: link(gl, BACKGROUND_VERTEX, BACKGROUND_FRAGMENT, ["uTop", "uBottom"])
      };
      gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
      gl.pixelStorei(gl.PACK_ALIGNMENT, 1);
      pick = { framebuffer: null, texture: null, depth: null, width: 0, height: 0, dirty: true, pixels: null, key: "" };
    }

    // Throws when a shader failed to build; the viewer then falls back to the Canvas 2D painter.
    function ensurePrograms() {
      if (programs.resolved) return;
      Object.keys(programs).forEach((name) => resolve(gl, programs[name]));
      Object.defineProperty(programs, "resolved", { value: true, enumerable: false });
    }

    function dataTexture(unit) {
      const texture = gl.createTexture();
      gl.activeTexture(gl.TEXTURE0 + unit);
      gl.bindTexture(gl.TEXTURE_2D, texture);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      return texture;
    }

    function disposeScene() {
      if (!gpu) return;
      [gpu.boxTemplate, gpu.boxTriangles, gpu.boxEdges, gpu.boxInstances, gpu.vertices, gpu.indices, gpu.edges]
        .forEach((buffer) => buffer && gl.deleteBuffer(buffer));
      [gpu.boxFillVao, gpu.boxLineVao, gpu.meshVao, gpu.edgeVao].forEach((vao) => vao && gl.deleteVertexArray(vao));
      [gpu.colorTexture, gpu.stateTexture].forEach((texture) => texture && gl.deleteTexture(texture));
      gpu = null;
    }

    function textureRows(count) {
      return Math.max(1, Math.ceil(count / Engine.STATE_TEXTURE_WIDTH));
    }

    function setScene(next) {
      disposeScene();
      buffers = next;
      if (!next) return;
      const box = Engine.unitBox();
      const make = (target, data, usage) => {
        const buffer = gl.createBuffer();
        gl.bindBuffer(target, buffer);
        gl.bufferData(target, data, usage || gl.STATIC_DRAW);
        return buffer;
      };
      gpu = { rows: textureRows(next.count) };
      gl.bindVertexArray(null);
      gpu.boxTemplate = make(gl.ARRAY_BUFFER, box.positions);
      gpu.boxInstances = make(gl.ARRAY_BUFFER, next.boxes);
      gpu.vertices = make(gl.ARRAY_BUFFER, next.vertices);
      gpu.edges = make(gl.ARRAY_BUFFER, next.edges);

      const boxVao = (elements) => {
        const vao = gl.createVertexArray();
        gl.bindVertexArray(vao);
        gl.bindBuffer(gl.ARRAY_BUFFER, gpu.boxTemplate);
        gl.enableVertexAttribArray(0);
        gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
        gl.bindBuffer(gl.ARRAY_BUFFER, gpu.boxInstances);
        for (let location = 1; location <= 3; location += 1) {
          gl.enableVertexAttribArray(location);
          gl.vertexAttribDivisor(location, 1);
        }
        const buffer = make(gl.ELEMENT_ARRAY_BUFFER, elements);
        gl.bindVertexArray(null);
        return { vao: vao, elements: buffer };
      };
      const fill = boxVao(box.triangles);
      const line = boxVao(box.edges);
      gpu.boxFillVao = fill.vao; gpu.boxTriangles = fill.elements;
      gpu.boxLineVao = line.vao; gpu.boxEdges = line.elements;

      gpu.meshVao = gl.createVertexArray();
      gl.bindVertexArray(gpu.meshVao);
      gl.bindBuffer(gl.ARRAY_BUFFER, gpu.vertices);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 4, gl.FLOAT, false, 0, 0);
      gpu.indices = make(gl.ELEMENT_ARRAY_BUFFER, next.indices);
      gl.bindVertexArray(null);

      gpu.edgeVao = gl.createVertexArray();
      gl.bindVertexArray(gpu.edgeVao);
      gl.bindBuffer(gl.ARRAY_BUFFER, gpu.edges);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 4, gl.FLOAT, false, 0, 0);
      gl.bindVertexArray(null);

      const bytes = gpu.rows * Engine.STATE_TEXTURE_WIDTH * 4;
      colorData = new Uint8Array(bytes);
      stateData = new Uint8Array(bytes);
      gpu.colorTexture = dataTexture(0);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, Engine.STATE_TEXTURE_WIDTH, gpu.rows, 0, gl.RGBA, gl.UNSIGNED_BYTE, colorData);
      gpu.stateTexture = dataTexture(1);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, Engine.STATE_TEXTURE_WIDTH, gpu.rows, 0, gl.RGBA, gl.UNSIGNED_BYTE, stateData);
      self.stats.gpu_bytes = next.byteLength + bytes * 2 + box.positions.byteLength;
      self.stats.triangles = next.triangleCount;
      pick.dirty = true;
    }

    // rgba: Uint8Array with 4 bytes per object.
    function setColors(rgba) {
      if (!gpu) return;
      colorData.set(rgba.subarray(0, Math.min(rgba.length, colorData.length)));
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, gpu.colorTexture);
      gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, Engine.STATE_TEXTURE_WIDTH, gpu.rows, gl.RGBA, gl.UNSIGNED_BYTE, colorData);
    }

    // states: Uint8Array with 4 bytes per object: flags, alpha (0..255), 0, 0.
    function setStates(states) {
      if (!gpu) return;
      stateData.set(states.subarray(0, Math.min(states.length, stateData.length)));
      translucentCount = 0;
      for (let at = 0; at < buffers.count * 4; at += 4) {
        if ((stateData[at] & FLAG.VISIBLE) && stateData[at + 1] < 254) translucentCount += 1;
      }
      gl.activeTexture(gl.TEXTURE1);
      gl.bindTexture(gl.TEXTURE_2D, gpu.stateTexture);
      gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, Engine.STATE_TEXTURE_WIDTH, gpu.rows, gl.RGBA, gl.UNSIGNED_BYTE, stateData);
      pick.dirty = true;
    }

    function resize(cssWidth, cssHeight, ratio) {
      const width = Math.max(1, Math.round(cssWidth * ratio));
      const height = Math.max(1, Math.round(cssHeight * ratio));
      if (canvas.width !== width || canvas.height !== height) {
        canvas.width = width;
        canvas.height = height;
        pick.dirty = true;
      }
    }

    function frameUniforms(entry, frame, matrix, clip) {
      const u = entry.uniforms;
      gl.useProgram(entry.program);
      gl.uniformMatrix4fv(u.uViewProj, false, matrix);
      gl.uniform1i(u.uObjColor, 0);
      gl.uniform1i(u.uObjState, 1);
      gl.uniform3fv(u.uViewDir, frame.viewDir);
      gl.uniform3fv(u.uSunDir, frame.sunDir);
      gl.uniform1f(u.uFindingTint, frame.findingTint);
      gl.uniform1f(u.uLighting, frame.lighting);
      gl.uniform1f(u.uExplode, frame.explode || 0);
      gl.uniform1i(u.uClip, clip ? 1 : 0);
      if (clip) {
        gl.uniform3fv(u.uClipMin, clip.min);
        gl.uniform3fv(u.uClipMax, clip.max);
      }
      gl.uniform2f(u.uPixelOffset, 0, 0);
      gl.uniform1i(u.uMode, 0);
      gl.uniform1i(u.uPass, 0);
    }

    function pointBoxes(start) {
      const stride = Engine.BOX_STRIDE * 4;
      const base = start * stride;
      gl.bindBuffer(gl.ARRAY_BUFFER, gpu.boxInstances);
      gl.vertexAttribPointer(1, 3, gl.FLOAT, false, stride, base);
      gl.vertexAttribPointer(2, 3, gl.FLOAT, false, stride, base + 12);
      gl.vertexAttribPointer(3, 3, gl.FLOAT, false, stride, base + 24);
    }

    function drawFills(runs, pass, mode) {
      const box = programs.boxFill;
      const mesh = programs.meshFill;
      if (buffers.boxCount) {
        gl.useProgram(box.program);
        gl.uniform1i(box.uniforms.uPass, pass);
        gl.uniform1i(box.uniforms.uMode, mode);
        gl.bindVertexArray(gpu.boxFillVao);
        runs.forEach((run) => {
          if (!run.boxCount) return;
          pointBoxes(run.boxStart);
          gl.drawElementsInstanced(gl.TRIANGLES, 36, gl.UNSIGNED_SHORT, 0, run.boxCount);
          self.stats.draw_calls += 1;
        });
      }
      if (buffers.indexCount) {
        gl.useProgram(mesh.program);
        gl.uniform1i(mesh.uniforms.uPass, pass);
        gl.uniform1i(mesh.uniforms.uMode, mode);
        gl.bindVertexArray(gpu.meshVao);
        runs.forEach((run) => {
          if (!run.indexCount) return;
          gl.drawElements(gl.TRIANGLES, run.indexCount, gl.UNSIGNED_INT, run.indexStart * 4);
          self.stats.draw_calls += 1;
        });
      }
    }

    function drawLines(runs, pass, mode, color, offset) {
      const box = programs.boxLine;
      const mesh = programs.meshLine;
      const apply = (entry) => {
        gl.useProgram(entry.program);
        gl.uniform1i(entry.uniforms.uPass, pass);
        gl.uniform1i(entry.uniforms.uMode, mode);
        if (color) gl.uniform4fv(entry.uniforms.uLineColor, color);
        gl.uniform2f(entry.uniforms.uPixelOffset, offset ? offset[0] : 0, offset ? offset[1] : 0);
      };
      if (buffers.boxCount) {
        apply(box);
        gl.bindVertexArray(gpu.boxLineVao);
        runs.forEach((run) => {
          if (!run.boxCount) return;
          pointBoxes(run.boxStart);
          gl.drawElementsInstanced(gl.LINES, 24, gl.UNSIGNED_SHORT, 0, run.boxCount);
          self.stats.draw_calls += 1;
        });
      }
      if (buffers.edgeVertexCount) {
        apply(mesh);
        gl.bindVertexArray(gpu.edgeVao);
        runs.forEach((run) => {
          if (!run.edgeCount) return;
          gl.drawArrays(gl.LINES, run.edgeStart, run.edgeCount);
          self.stats.draw_calls += 1;
        });
      }
    }

    function objectRuns(indices) {
      const runs = [];
      indices.forEach((index) => {
        const object = buffers.objects[index];
        if (!object || !object.drawable) return;
        runs.push(object.range);
      });
      return runs;
    }

    // Buffer ranges per object, filled lazily (objects are stored contiguously inside a chunk).
    function ensureObjectRanges() {
      if (buffers.rangesReady) return;
      const stride = Engine.BOX_STRIDE;
      const ranges = buffers.objects.map(() => ({ boxStart: 0, boxCount: 0, indexStart: 0, indexCount: 0, edgeStart: 0, edgeCount: 0 }));
      for (let at = 0; at < buffers.boxCount; at += 1) {
        const range = ranges[buffers.boxes[at * stride + 8]];
        if (!range.boxCount) range.boxStart = at;
        range.boxCount += 1;
      }
      for (let at = 0; at < buffers.edgeVertexCount; at += 1) {
        const range = ranges[buffers.edges[at * 4 + 3]];
        if (!range.edgeCount) range.edgeStart = at;
        range.edgeCount += 1;
      }
      for (let at = 0; at < buffers.indexCount; at += 1) {
        const range = ranges[buffers.vertices[buffers.indices[at] * 4 + 3]];
        if (!range.indexCount) range.indexStart = at;
        range.indexCount += 1;
      }
      buffers.objects.forEach((object, index) => { object.range = ranges[index]; });
      buffers.rangesReady = true;
    }

    function relativeClip(clip) {
      if (!clip) return null;
      return {
        min: new Float32Array([0, 1, 2].map((axis) => clip.min[axis] - buffers.origin[axis])),
        max: new Float32Array([0, 1, 2].map((axis) => clip.max[axis] - buffers.origin[axis]))
      };
    }

    // Chunks in view; an exploded model moves objects off their chunk boxes, so it draws them all.
    function rangesFor(frame) {
      if (frame.explode) {
        return {
          runs: [{ boxStart: 0, boxCount: buffers.boxCount, indexStart: 0, indexCount: buffers.indexCount, edgeStart: 0, edgeCount: buffers.edgeVertexCount }],
          drawn: buffers.chunks.length,
          total: buffers.chunks.length
        };
      }
      return Engine.visibleRanges(buffers.chunks, frame.camera, frame.width, frame.height, frame.clip);
    }

    function sceneRadius(camera, explode) {
      const bounds = buffers.bounds;
      if (!bounds) return 100;
      const centre = [0, 1, 2].map((axis) => (bounds.min[axis] + bounds.max[axis]) / 2);
      const half = Math.hypot(bounds.max[0] - bounds.min[0], bounds.max[1] - bounds.min[1], bounds.max[2] - bounds.min[2]) / 2;
      const away = Math.hypot(centre[0] - camera.target[0], centre[1] - camera.target[1], centre[2] - camera.target[2]);
      return (half + away) * 1.05 + 1 + (explode || 0) * 64;
    }

    // frame: {camera, width, height (CSS px), clip, edges, lighting, findingTint, selected: [index],
    //         review: [index]}
    function render(frame) {
      if (self.lost || !programs) return;
      const started = performance.now();
      ensurePrograms();
      self.stats.draw_calls = 0;
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.disable(gl.BLEND);
      gl.depthMask(true);
      gl.clearColor(self.background.bottom[0], self.background.bottom[1], self.background.bottom[2], 1);
      gl.clearDepth(1);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.disable(gl.DEPTH_TEST);
      gl.disable(gl.CULL_FACE);
      gl.useProgram(programs.background.program);
      gl.uniform3fv(programs.background.uniforms.uTop, self.background.top);
      gl.uniform3fv(programs.background.uniforms.uBottom, self.background.bottom);
      gl.bindVertexArray(null);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      if (!gpu || !buffers || !buffers.bounds) { self.stats.frames += 1; return; }

      const camera = frame.camera;
      const matrix = Engine.viewProjection(camera, frame.width, frame.height, buffers.origin, sceneRadius(camera, frame.explode));
      const clip = relativeClip(frame.clip);
      const axes = Engine.cameraBasis(camera);
      const shared = {
        viewDir: new Float32Array(axes.depth),
        sunDir: new Float32Array(frame.sunDir || [-0.42, -0.56, 0.71]),
        findingTint: frame.findingTint == null ? 0.55 : frame.findingTint,
        lighting: frame.lighting === false ? 0 : 1,
        explode: frame.explode || 0
      };
      const visible = rangesFor(frame);
      self.stats.chunks_drawn = visible.drawn;
      self.stats.chunks_total = visible.total;
      [programs.boxFill, programs.meshFill, programs.boxLine, programs.meshLine].forEach((entry) => frameUniforms(entry, shared, matrix, clip));
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, gpu.colorTexture);
      gl.activeTexture(gl.TEXTURE1);
      gl.bindTexture(gl.TEXTURE_2D, gpu.stateTexture);

      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      if (clip) gl.disable(gl.CULL_FACE);
      else { gl.enable(gl.CULL_FACE); gl.cullFace(gl.BACK); }
      gl.enable(gl.POLYGON_OFFSET_FILL);
      gl.polygonOffset(1, 1);
      drawFills(visible.runs, 0, 0);
      gl.disable(gl.POLYGON_OFFSET_FILL);
      gl.enable(gl.BLEND);
      gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      if (frame.edges !== false) drawLines(visible.runs, 0, 0);
      if (translucentCount) {
        gl.depthMask(false);
        gl.enable(gl.CULL_FACE);
        gl.cullFace(gl.BACK);
        drawFills(visible.runs, 1, 0);
        if (frame.edges !== false) drawLines(visible.runs, 1, 0);
        gl.depthMask(true);
      }

      // Highlight outlines, drawn over everything so that a hidden pick is still found.
      const outline = (indices, color) => {
        if (!indices || !indices.length) return;
        ensureObjectRanges();
        const runs = objectRuns(indices.length > 400 ? indices.slice(0, 400) : indices);
        const px = 2 / canvas.width * (canvas.width / frame.width);
        const py = 2 / canvas.height * (canvas.height / frame.height);
        [[0, 0], [px, 0], [-px, 0], [0, py], [0, -py]].forEach((offset) => drawLines(runs, 2, 2, color, offset));
      };
      gl.disable(gl.DEPTH_TEST);
      outline(frame.review, [0.98, 0.30, 0.32, 0.95]);
      outline(frame.selected, [1.0, 0.92, 0.45, 1.0]);
      gl.enable(gl.DEPTH_TEST);
      gl.disable(gl.BLEND);
      gl.bindVertexArray(null);
      self.stats.frames += 1;
      self.stats.last_ms = performance.now() - started;
      pick.lastFrame = frame;
    }

    function ensurePickTarget(width, height) {
      if (pick.framebuffer && pick.width === width && pick.height === height) return;
      if (pick.framebuffer) {
        gl.deleteFramebuffer(pick.framebuffer);
        gl.deleteTexture(pick.texture);
        gl.deleteRenderbuffer(pick.depth);
      }
      pick.width = width;
      pick.height = height;
      pick.texture = gl.createTexture();
      gl.activeTexture(gl.TEXTURE2);
      gl.bindTexture(gl.TEXTURE_2D, pick.texture);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
      pick.depth = gl.createRenderbuffer();
      gl.bindRenderbuffer(gl.RENDERBUFFER, pick.depth);
      gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT24, width, height);
      pick.framebuffer = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, pick.framebuffer);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, pick.texture, 0);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, pick.depth);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      pick.dirty = true;
    }

    function frameKey(frame) {
      const camera = frame.camera;
      const clip = frame.clip ? frame.clip.min.concat(frame.clip.max).join(",") : "";
      return [camera.azimuth, camera.elevation, camera.zoom, camera.pan[0], camera.pan[1], camera.target.join(","), frame.width, frame.height, clip, frame.explode || 0].join("|");
    }

    // Object ids drawn into the off-screen target, one texel per CSS pixel. Re-drawn only when
    // the camera, the section box or the object states changed.
    function renderPick(frame) {
      if (self.lost || !gpu || !buffers || !buffers.bounds) return false;
      const width = Math.max(1, Math.round(frame.width));
      const height = Math.max(1, Math.round(frame.height));
      ensurePrograms();
      ensurePickTarget(width, height);
      const key = frameKey(frame);
      if (!pick.dirty && pick.key === key) return true;
      const camera = frame.camera;
      const matrix = Engine.viewProjection(camera, frame.width, frame.height, buffers.origin, sceneRadius(camera, frame.explode));
      const clip = relativeClip(frame.clip);
      const axes = Engine.cameraBasis(camera);
      const shared = { viewDir: new Float32Array(axes.depth), sunDir: new Float32Array([0, 0, 1]), findingTint: 0, lighting: 0, explode: frame.explode || 0 };
      gl.bindFramebuffer(gl.FRAMEBUFFER, pick.framebuffer);
      gl.viewport(0, 0, width, height);
      gl.disable(gl.BLEND);
      gl.depthMask(true);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      if (clip) gl.disable(gl.CULL_FACE);
      else { gl.enable(gl.CULL_FACE); gl.cullFace(gl.BACK); }
      [programs.boxFill, programs.meshFill].forEach((entry) => frameUniforms(entry, shared, matrix, clip));
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, gpu.colorTexture);
      gl.activeTexture(gl.TEXTURE1);
      gl.bindTexture(gl.TEXTURE_2D, gpu.stateTexture);
      const visible = rangesFor(frame);
      drawFills(visible.runs, 2, 1);
      gl.bindVertexArray(null);
      pick.dirty = false;
      pick.key = key;
      pick.pixels = null;
      return true;
    }

    // Object index under a CSS pixel (nearest hit inside a small window), or -1.
    function pickAt(frame, x, y, reach) {
      if (!renderPick(frame)) return -1;
      const radius = reach == null ? 2 : reach;
      const size = radius * 2 + 1;
      const px = Math.round(x - 0.5);
      const py = pick.height - 1 - Math.round(y - 0.5);
      const pixels = new Uint8Array(size * size * 4);
      gl.bindFramebuffer(gl.FRAMEBUFFER, pick.framebuffer);
      gl.readPixels(px - radius, py - radius, size, size, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      return Engine.nearestPick(pixels, size);
    }

    // The whole id image: {width, height, pixels} with row 0 at the bottom of the view.
    function pickImage(frame) {
      if (!renderPick(frame)) return null;
      if (!pick.pixels) {
        pick.pixels = new Uint8Array(pick.width * pick.height * 4);
        gl.bindFramebuffer(gl.FRAMEBUFFER, pick.framebuffer);
        gl.readPixels(0, 0, pick.width, pick.height, gl.RGBA, gl.UNSIGNED_BYTE, pick.pixels);
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      }
      return { width: pick.width, height: pick.height, pixels: pick.pixels };
    }

    // Waits until everything issued so far is really drawn: reading a pixel back is the one call
    // the browser cannot defer (gl.finish() returns early in Chrome).
    const probe = new Uint8Array(4);
    function finish() {
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, probe);
    }

    canvas.addEventListener("webglcontextlost", (event) => {
      event.preventDefault();
      self.lost = true;
    });
    canvas.addEventListener("webglcontextrestored", () => {
      self.lost = false;
      gpu = null;
      init();
      const kept = buffers;
      const colors = colorData;
      const states = stateData;
      if (kept) {
        setScene(kept);
        if (colors) setColors(colors);
        if (states) setStates(states);
      }
      if (typeof settings.onRestore === "function") settings.onRestore();
    });

    const debug = gl.getExtension("WEBGL_debug_renderer_info");
    self.info = {
      version: gl.getParameter(gl.VERSION),
      renderer: debug ? gl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
      vendor: debug ? gl.getParameter(debug.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
      samples: gl.getParameter(gl.SAMPLES)
    };
    self.info.software = software || /swiftshader|llvmpipe|software|basic render/i.test(String(self.info.renderer));
    init();
    self.setScene = setScene;
    self.setColors = setColors;
    self.setStates = setStates;
    self.resize = resize;
    self.render = render;
    self.pickAt = pickAt;
    self.pickImage = pickImage;
    self.finish = finish;
    self.invalidatePick = () => { pick.dirty = true; };
    self.translucent = () => translucentCount;
    return self;
  }

  root.CDMIR3DGL = Object.freeze({ FLAG: FLAG, createRenderer: createRenderer });
})(typeof globalThis !== "undefined" ? globalThis : this);
