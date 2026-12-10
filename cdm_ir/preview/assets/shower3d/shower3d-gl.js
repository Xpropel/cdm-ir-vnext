// 3D_Shower WebGL2 renderer. Draws the buffers built by shower3d-engine.js:
//   - rectangles as instances of one unit box, every other prism from one merged buffer;
//   - per-object colour and state (visible, selected, hovered, findings, alpha) live in two small
//     textures, so filters and highlights never rebuild geometry;
//   - hemisphere + sun + a weak viewer fill light on flat normals, dark edge lines on top;
//   - translucent objects in a second pass that keeps only the nearest translucent surface of
//     each pixel (a depth pre-pass), so the picture does not depend on the draw order;
//   - indicative members (drawn for orientation, awaiting confirmation) get a hatched translucent
//     fill and bright dashed edges;
//   - faces of different members that lie in one plane are settled by a per-object depth rank;
//   - chunks outside the view are skipped;
//   - a software GL (no GPU) gets a context without multisampling, the boxes as ordinary indexed
//     geometry instead of instances, and can draw the moving picture into a smaller off-screen
//     target that is stretched onto the canvas;
//   - picking renders object ids into an off-screen target and reads the pixel under the pointer;
//   - on a GPU, the "structural" look: the sun casts soft shadows (a depth map from the light,
//     3×3 percentage-closer lookups), a ground plate under the model receives them and carries
//     the axis grid, creases and contacts are darkened by screen-space ambient occlusion, and
//     the picture is multisampled in an off-screen target. A software GL draws none of these.
(function (root) {
  "use strict";

  const Engine = root.CDMIR3DEngine;
  // Most axis lines of one direction the ground plate draws.
  const GRID_LIMIT = 32;
  // FRESH: a member the growth animation is placing (its alpha is the progress); GHOST: a member
  // of a neighbouring storey, drawn grey for reference and not pickable.
  const FLAG = { VISIBLE: 1, SELECTED: 2, HOVER: 4, FRESH: 8, REVIEW: 16, MULTI: 32, ASSEMBLY: 64, GHOST: 128 };

  // Sun shadow of a point: nine percentage-closer lookups (each one filtered over 2×2 texels by
  // the sampler), the point pushed along its normal and the reference depth biased against acne.
  const SHADOW_CHUNK = `
uniform highp sampler2DShadow uShadowMap;
uniform mat4 uShadowMatrix;
uniform vec3 uShadowParams;
float sunShadow(vec3 world, vec3 n, float ndl) {
  vec4 s = uShadowMatrix * vec4(world + n * (uShadowParams.y * 1.5), 1.0);
  if (s.x <= 0.0 || s.x >= 1.0 || s.y <= 0.0 || s.y >= 1.0 || s.z >= 1.0) return 1.0;
  float z = s.z - uShadowParams.z * (1.0 + 3.0 * (1.0 - ndl));
  float reach = uShadowParams.x * 1.5;
  float sum = 0.0;
  for (int y = -1; y <= 1; y += 1) {
    for (int x = -1; x <= 1; x += 1) {
      sum += texture(uShadowMap, vec3(s.xy + vec2(float(x), float(y)) * reach, z));
    }
  }
  return sum / 9.0;
}`;

  const VERTEX_SOURCE = `
precision highp float;
precision highp int;
uniform mat4 uViewProj;
uniform highp sampler2D uObjColor;
uniform highp sampler2D uObjState;
uniform int uPass;
uniform int uMode;
uniform vec2 uPixelOffset;
uniform float uExplode;
uniform float uGrowDrop;
uniform float uDepthBias;
uniform vec2 uViewport;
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
flat out int vStyle;
flat out vec3 vPick;
out vec2 vScreen;
flat out vec2 vStart;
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
  // a member being placed by the growth animation comes down into its position
  if ((flags & 8) != 0) world.z += (1.0 - state.g) * (1.0 - state.g) * uGrowDrop;
  if (uPass == 0 && translucent) shown = false;
  if (uPass == 1 && !translucent) shown = false;
  // a ghost storey is neither picked nor casts a shadow
  if ((uMode == 1 || uMode == 3) && (flags & 128) != 0) shown = false;
  vWorld = world;
  vColor = vec4(color.rgb, state.g);
  vFlags = flags;
  // style byte: bit 0 = indicative member, bits 1-2 = depth rank (0 gives way, 2 shows on top)
  int style = int(state.a * 255.0 + 0.5);
  vStyle = style;
  int id = i + 1;
  vPick = vec3(float(id & 255), float((id >> 8) & 255), float((id >> 16) & 255)) / 255.0;
  vec4 clip = uViewProj * vec4(world, 1.0);
  clip.z += uDepthBias * float(1 - ((style >> 1) & 3));
  clip.xy += uPixelOffset;
  // CSS pixels from the view centre; the flat copy is one end of a line, for its dashes
  vScreen = clip.xy * 0.5 * uViewport;
  vStart = vScreen;
  gl_Position = shown ? clip : vec4(2.0, 2.0, 2.0, 1.0);
}`;

  const FRAGMENT_SOURCE = `
precision highp float;
precision highp int;
in vec3 vWorld;
flat in vec4 vColor;
flat in int vFlags;
flat in int vStyle;
flat in vec3 vPick;
in vec2 vScreen;
flat in vec2 vStart;
uniform int uMode;
uniform float uPixelRatio;
uniform int uClip;
uniform vec3 uClipMin;
uniform vec3 uClipMax;
uniform vec3 uViewDir;
uniform vec3 uSunDir;
uniform float uFindingTint;
uniform vec4 uLineColor;
uniform float uLighting;
uniform int uFx;
uniform float uEdgeAlpha;
uniform vec3 uSkyLight;
uniform vec3 uGroundLight;
uniform vec3 uSunLight;
out vec4 outColor;
#if defined(FX) && !defined(LINES)
${SHADOW_CHUNK}
float hash3(vec3 p) {
  p = fract(p * vec3(0.1031, 0.1030, 0.0973));
  p += dot(p, p.yxz + 33.33);
  return fract((p.x + p.y) * p.z);
}
float noise3(vec3 x) {
  vec3 i = floor(x);
  vec3 f = fract(x);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(mix(hash3(i), hash3(i + vec3(1.0, 0.0, 0.0)), f.x), mix(hash3(i + vec3(0.0, 1.0, 0.0)), hash3(i + vec3(1.0, 1.0, 0.0)), f.x), f.y),
             mix(mix(hash3(i + vec3(0.0, 0.0, 1.0)), hash3(i + vec3(1.0, 0.0, 1.0)), f.x), mix(hash3(i + vec3(0.0, 1.0, 1.0)), hash3(i + vec3(1.0, 1.0, 1.0)), f.x), f.y), f.z);
}
#endif
void main() {
  if (uClip == 1 && (any(lessThan(vWorld, uClipMin)) || any(greaterThan(vWorld, uClipMax)))) discard;
  if (uMode == 1) { outColor = vec4(vPick, 1.0); return; }
  if (uMode == 3) { outColor = vec4(1.0); return; }
#ifdef LINES
  if (uMode == 2) { outColor = uLineColor; return; }
  if ((vFlags & 128) != 0) { outColor = vec4(0.42, 0.47, 0.54, 0.30); return; }
  if ((vStyle & 1) != 0) {
    // indicative member: bright outline, dashed along each edge
    if (fract(length(vScreen - vStart) / 9.0 + 0.2) > 0.62) discard;
    outColor = vec4(mix(vColor.rgb, vec3(1.0), 0.62), 0.96);
    return;
  }
  outColor = vec4(vColor.rgb * 0.30, min(1.0, vColor.a + 0.3) * 0.92 * uEdgeAlpha);
#else
  vec3 base = vColor.rgb;
  vec3 n = normalize(cross(dFdx(vWorld), dFdy(vWorld)));
  if (dot(n, uViewDir) < 0.0) n = -n;
#ifdef FX
  if ((uFx & 2) != 0) {
    // cast concrete: broad mottling, and a fine grain that fades out where it would alias
    float footprint = length(fwidth(vWorld));
    float broad = (noise3(vWorld * 0.55) - 0.5) * 0.6 + (noise3(vWorld * 2.3) - 0.5) * 0.4;
    float fine = (noise3(vWorld * 13.0) - 0.5) * (1.0 - smoothstep(0.02, 0.10, footprint));
    base *= 1.0 + broad * 0.055 + fine * 0.05;
  }
#endif
  if ((vFlags & 64) != 0) base = mix(base, vec3(0.97, 0.64, 0.16), uFindingTint * 0.75);
  if ((vFlags & 16) != 0) {
    int sev = (vStyle >> 3) & 3;
    vec3 reviewTint = sev == 3 ? vec3(0.88, 0.16, 0.24)
                    : sev == 2 ? vec3(0.92, 0.30, 0.23)
                    : sev == 1 ? vec3(0.89, 0.69, 0.25)
                    :            vec3(0.36, 0.60, 0.85);
    float reviewWeight = sev == 3 ? 1.0
                       : sev == 2 ? 0.92
                       : sev == 1 ? 0.64
                       :            0.54;
    base = mix(base, reviewTint, uFindingTint * reviewWeight);
  }
  if ((vFlags & 8) != 0) base = mix(base, vec3(0.30, 0.86, 0.76), 0.16 + 0.6 * (1.0 - vColor.a));
  if ((vFlags & 128) != 0) base = vec3(0.60, 0.65, 0.71);
  if ((vFlags & 4) != 0) base = mix(base, vec3(1.0), 0.25);
  if ((vFlags & 34) != 0) base = mix(base, vec3(1.0, 0.86, 0.32), 0.66);
  float hemi = n.z * 0.5 + 0.5;
  vec3 ambient = mix(uGroundLight, uSkyLight, hemi);
  float sun = max(dot(n, uSunDir), 0.0);
#ifdef FX
  // a highlighted member keeps most of its light: the highlight has to read as one surface
  if ((uFx & 1) != 0 && sun > 0.0) sun *= mix(sunShadow(vWorld, n, sun), 1.0, (vFlags & 34) != 0 ? 0.7 : 0.0);
#endif
  float fill = max(dot(n, uViewDir), 0.0);
  vec3 lit = base * (ambient + uSunLight * sun + vec3(0.08) * fill);
  lit = mix(base, lit, uLighting);
  if (!gl_FrontFacing) lit = base * 0.34 + vec3(0.06, 0.03, 0.03);
  float alpha = vColor.a;
  if ((vStyle & 1) != 0) {
    // indicative member: diagonal hatch, lighter and denser on the stripes
    vec2 at = gl_FragCoord.xy / uPixelRatio;
    float stripe = step(0.56, fract((at.x + at.y) / 9.0));
    lit = mix(lit, vec3(1.0), 0.06 + 0.30 * stripe);
    alpha = min(1.0, alpha * mix(0.60, 1.30, stripe));
  }
  outColor = vec4(lit, alpha);
#endif
}`;

  // The ground plate: a rounded patch under the model that fades into the sky, takes the sun
  // shadow and carries the axis grid lines.
  const GROUND_VERTEX = `#version 300 es
precision highp float;
uniform mat4 uViewProj;
uniform vec4 uQuad;
out vec3 vWorld;
void main() {
  vec2 corner = vec2(float(gl_VertexID & 1), float((gl_VertexID >> 1) & 1)) * 2.0 - 1.0;
  vWorld = vec3(uQuad.xy + corner * uQuad.z, uQuad.w);
  gl_Position = uViewProj * vec4(vWorld, 1.0);
}`;
  const GROUND_FRAGMENT = `#version 300 es
precision highp float;
precision highp int;
in vec3 vWorld;
uniform vec3 uColor;
uniform vec4 uLine;
uniform vec4 uRect;
uniform vec2 uFade;
uniform float uGridX[${GRID_LIMIT}];
uniform float uGridY[${GRID_LIMIT}];
uniform int uGridXCount;
uniform int uGridYCount;
uniform vec4 uGridSpan;
uniform int uFx;
uniform vec3 uSunDir;
uniform vec3 uSkyLight;
uniform vec3 uSunLight;
out vec4 outColor;
${SHADOW_CHUNK}
void main() {
  vec2 q = abs(vWorld.xy - uRect.xy) - uRect.zw + uFade.x;
  float d = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - uFade.x;
  float alpha = 1.0 - smoothstep(0.0, uFade.y, d);
  if (alpha <= 0.004) discard;
  float sun = uSunDir.z;
  if ((uFx & 1) != 0) sun *= sunShadow(vWorld, vec3(0.0, 0.0, 1.0), uSunDir.z);
  vec3 color = uColor * (uSkyLight + uSunLight * sun);
  float line = 0.0;
  if (vWorld.y >= uGridSpan.z && vWorld.y <= uGridSpan.w) {
    float w = max(fwidth(vWorld.x), 1e-5);
    for (int i = 0; i < ${GRID_LIMIT}; i += 1) {
      if (i >= uGridXCount) break;
      line = max(line, 1.0 - smoothstep(w * 0.45, w * 1.35, abs(vWorld.x - uGridX[i])));
    }
  }
  if (vWorld.x >= uGridSpan.x && vWorld.x <= uGridSpan.y) {
    float w = max(fwidth(vWorld.y), 1e-5);
    for (int i = 0; i < ${GRID_LIMIT}; i += 1) {
      if (i >= uGridYCount) break;
      line = max(line, 1.0 - smoothstep(w * 0.45, w * 1.35, abs(vWorld.y - uGridY[i])));
    }
  }
  color = mix(color, uLine.rgb, line * uLine.a);
  outColor = vec4(color, alpha);
}`;

  // Screen-space ambient occlusion for the orthographic camera: the view-space position of a
  // pixel is its screen position and its depth, both linear; samples on a spiral in the
  // hemisphere over the surface are tested against the depth image.
  const SCREEN_VERTEX = `#version 300 es
out vec2 vUv;
void main() {
  vec2 p = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
  vUv = p;
  gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}`;
  const AO_FRAGMENT = `#version 300 es
precision highp float;
precision highp int;
uniform highp sampler2D uDepth;
uniform vec2 uSize;
uniform vec2 uViewSize;
uniform float uDepthRange;
uniform float uRadius;
out vec4 outColor;
// View-space position of a texel of the depth image, taken at the texel's centre. Texels are
// addressed by their integer cell: a lookup by coordinate on the border between texels (where
// the centres of the half-size occlusion image lie) would fall to either side row by row.
vec3 positionAt(ivec2 cell) {
  ivec2 at = clamp(cell, ivec2(0), ivec2(uSize) - 1);
  float d = texelFetch(uDepth, at, 0).r;
  return vec3(((vec2(at) + 0.5) / uSize - 0.5) * uViewSize, -(2.0 * d - 1.0) * uDepthRange);
}
void main() {
  ivec2 cell = min(ivec2(gl_FragCoord.xy) * 2, ivec2(uSize) - 1);
  float depth = texelFetch(uDepth, cell, 0).r;
  if (depth >= 0.99999) { outColor = vec4(1.0); return; }
  vec3 p = positionAt(cell);
  vec3 right = positionAt(cell + ivec2(1, 0)) - p;
  vec3 left = p - positionAt(cell - ivec2(1, 0));
  vec3 up = positionAt(cell + ivec2(0, 1)) - p;
  vec3 down = p - positionAt(cell - ivec2(0, 1));
  // on the border of the picture only the neighbour inside it exists
  ivec2 last = ivec2(uSize) - 1;
  vec3 dx = cell.x <= 0 ? right : cell.x >= last.x ? left : (abs(right.z) < abs(left.z) ? right : left);
  vec3 dy = cell.y <= 0 ? up : cell.y >= last.y ? down : (abs(up.z) < abs(down.z) ? up : down);
  vec3 n = normalize(cross(dx, dy));
  vec3 t = normalize(abs(n.z) < 0.999 ? cross(vec3(0.0, 0.0, 1.0), n) : vec3(1.0, 0.0, 0.0));
  vec3 b = cross(n, t);
  float turn = 6.2831853 * fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715))));
  // A sample is compared with the depth at the centre of the texel it falls in: on a surface
  // seen at a slant that is off by up to half a texel's worth of depth, which must not count
  // as something in front.
  float slack = 0.03 + 0.75 * (abs(dx.z) + abs(dy.z));
  float occlusion = 0.0;
  const int COUNT = 12;
  for (int i = 0; i < COUNT; i += 1) {
    float f = (float(i) + 0.5) / float(COUNT);
    float a = turn + float(i) * 2.39996323;
    vec3 dir = vec3(cos(a) * sqrt(f), sin(a) * sqrt(f), sqrt(1.0 - f));
    vec3 s = p + (t * dir.x + b * dir.y + n * dir.z) * uRadius * mix(0.25, 1.0, f);
    ivec2 at = ivec2(floor((s.xy / uViewSize + 0.5) * uSize));
    // what lies outside the picture is unknown: it does not occlude
    if (any(lessThan(at, ivec2(0))) || any(greaterThan(at, last))) continue;
    float z = positionAt(at).z;
    float near = smoothstep(0.0, 1.0, uRadius / max(abs(p.z - z), 1e-4));
    occlusion += (z >= s.z + slack ? 1.0 : 0.0) * near;
  }
  outColor = vec4(vec3(1.0 - occlusion / float(COUNT)), 1.0);
}`;
  // The occlusion smoothed over 5×5 texels, with weights that fall off across a depth step so
  // that it does not bleed over silhouettes.
  const BLUR_FRAGMENT = `#version 300 es
precision highp float;
precision highp int;
uniform sampler2D uAo;
uniform highp sampler2D uDepth;
uniform vec2 uSize;
uniform float uDepthRange;
out vec4 outColor;
void main() {
  ivec2 here = ivec2(gl_FragCoord.xy);
  ivec2 last = ivec2(uSize) - 1;
  ivec2 span = textureSize(uAo, 0) - 1;
  float depth = texelFetch(uDepth, min(here * 2, last), 0).r;
  if (depth >= 0.99999) { outColor = vec4(1.0); return; }
  float sum = 0.0;
  float weight = 0.0;
  for (int y = -2; y <= 2; y += 1) {
    for (int x = -2; x <= 2; x += 1) {
      ivec2 at = clamp(here + ivec2(x, y), ivec2(0), span);
      float w = 1.0 / (1.0 + abs(texelFetch(uDepth, min(at * 2, last), 0).r - depth) * uDepthRange * 8.0);
      sum += texelFetch(uAo, at, 0).r * w;
      weight += w;
    }
  }
  outColor = vec4(vec3(sum / weight), 1.0);
}`;
  // The resolved picture times the smoothed occlusion.
  const COMPOSITE_FRAGMENT = `#version 300 es
precision highp float;
in vec2 vUv;
uniform sampler2D uColor;
uniform sampler2D uAo;
uniform float uStrength;
out vec4 outColor;
void main() {
  vec3 color = texture(uColor, vUv).rgb;
  float ao = mix(1.0, texture(uAo, vUv).r, uStrength);
  outColor = vec4(color * ao, 1.0);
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
void main() { outColor = vec4(mix(uBottom, uTop, smoothstep(0.0, 1.0, vUv.y)), 1.0); }`;

  const SOFTWARE_GL = /swiftshader|llvmpipe|software|basic render/i;

  function rendererName(gl) {
    const debug = gl.getExtension("WEBGL_debug_renderer_info");
    return String(debug ? gl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER));
  }

  // Above this many see-through members the translucent passes go over the whole scene.
  const TRANSLUCENT_RUN_LIMIT = 600;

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
    "uViewDir", "uSunDir", "uFindingTint", "uLineColor", "uLighting", "uExplode", "uDepthBias", "uPixelRatio", "uViewport",
    "uGrowDrop", "uFx", "uEdgeAlpha", "uSkyLight", "uGroundLight", "uSunLight", "uShadowMap", "uShadowMatrix", "uShadowParams"
  ];
  const GROUND_UNIFORMS = [
    "uViewProj", "uQuad", "uColor", "uLine", "uRect", "uFade", "uGridX", "uGridY", "uGridXCount", "uGridYCount", "uGridSpan",
    "uFx", "uSunDir", "uSkyLight", "uSunLight", "uShadowMap", "uShadowMatrix", "uShadowParams"
  ];
  // Light of the classic look (what the viewer drew before the structural look) and of the
  // structural look: sky and ground ambient, and the sun.
  const LIGHT_CLASSIC = { sky: [0.66, 0.69, 0.74], ground: [0.34, 0.35, 0.40], sun: [0.50, 0.48, 0.43] };
  const LIGHT_STRUCTURAL = { sky: [0.56, 0.60, 0.66], ground: [0.38, 0.38, 0.39], sun: [0.60, 0.565, 0.49] };
  const SHADOW_UNIT = 4;
  // Faces of two members in one plane: the lower depth rank is pushed this far back (metres).
  const DEPTH_RANK_STEP_M = 0.004;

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
    // A browser told to use its software rasteriser hands it out as if it were a GPU,
    // multisampling included. The same rule then: a context without it, on a fresh canvas (a
    // canvas keeps the first context it gave out). The caller puts `self.canvas` in the page.
    if (!software && settings.antialias !== false && settings.softwareWithoutMsaa !== false
        && SOFTWARE_GL.test(rendererName(gl)) && gl.getParameter(gl.SAMPLES) > 0 && typeof canvas.cloneNode === "function") {
      const fresh = canvas.cloneNode(false);
      const plain = fresh.getContext("webgl2", Object.assign({ antialias: false }, attributes));
      if (plain) {
        const lose = gl.getExtension("WEBGL_lose_context");
        if (lose) lose.loseContext();
        canvas = fresh;
        gl = plain;
        software = true;
      }
    }

    // A software GL runs an instanced call as one draw per instance, which costs it more than
    // all the pixels of the frame: there the boxes are sent as ordinary indexed geometry.
    const plainBoxes = settings.plainBoxes == null ? software || SOFTWARE_GL.test(rendererName(gl)) : Boolean(settings.plainBoxes);

    const self = {
      gl: gl,
      canvas: canvas,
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
    let translucentList = null;   // the see-through objects, when they are few
    let translucentRuns = null;   // their buffer ranges, merged
    let pick = { framebuffer: null, texture: null, depth: null, width: 0, height: 0, dirty: true, pixels: null, key: "" };
    let sceneTarget = { framebuffer: null, texture: null, depth: null, width: 0, height: 0 };
    // Effects (GPU only): the sun's depth map, and the multisampled target with its resolved
    // colour and depth that the occlusion pass reads.
    const effects = settings.effects !== false && !software && !SOFTWARE_GL.test(rendererName(gl));
    let shadow = null;
    let post = null;
    const gridX = new Float32Array(GRID_LIMIT);
    const gridY = new Float32Array(GRID_LIMIT);

    function init() {
      const define = (flags) => "#version 300 es\n" + flags.map((flag) => "#define " + flag + "\n").join("");
      const fill = effects ? ["FX"] : [];
      programs = {
        meshFill: link(gl, define([]) + VERTEX_SOURCE, define(fill) + FRAGMENT_SOURCE, UNIFORMS),
        meshLine: link(gl, define([]) + VERTEX_SOURCE, define(["LINES"]) + FRAGMENT_SOURCE, UNIFORMS),
        background: link(gl, BACKGROUND_VERTEX, BACKGROUND_FRAGMENT, ["uTop", "uBottom"])
      };
      // The instanced programs are not built where the boxes are drawn as ordinary geometry.
      if (!plainBoxes) {
        programs.boxFill = link(gl, define(["INSTANCED"]) + VERTEX_SOURCE, define(fill) + FRAGMENT_SOURCE, UNIFORMS);
        programs.boxLine = link(gl, define(["INSTANCED"]) + VERTEX_SOURCE, define(["LINES"]) + FRAGMENT_SOURCE, UNIFORMS);
      }
      if (effects) {
        programs.ground = link(gl, GROUND_VERTEX, GROUND_FRAGMENT, GROUND_UNIFORMS);
        programs.ao = link(gl, SCREEN_VERTEX, AO_FRAGMENT, ["uDepth", "uSize", "uViewSize", "uDepthRange", "uRadius"]);
        programs.blur = link(gl, SCREEN_VERTEX, BLUR_FRAGMENT, ["uAo", "uDepth", "uSize", "uDepthRange"]);
        programs.composite = link(gl, SCREEN_VERTEX, COMPOSITE_FRAGMENT, ["uColor", "uAo", "uStrength"]);
      }
      gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
      gl.pixelStorei(gl.PACK_ALIGNMENT, 1);
      pick = { framebuffer: null, texture: null, depth: null, width: 0, height: 0, dirty: true, pixels: null, key: "" };
      sceneTarget = { framebuffer: null, texture: null, depth: null, width: 0, height: 0 };
      shadow = { size: 0, framebuffer: null, texture: null, blank: null, dirty: true, key: "", matrix: new Float32Array(16), lookup: new Float32Array(16), texel: 0, bias: 0, passes: 0 };
      post = { width: 0, height: 0, samples: 0, msFramebuffer: null, msColor: null, msDepth: null, framebuffer: null, color: null, depth: null, aoFramebuffer: null, ao: null, blurFramebuffer: null, blur: null, aoWidth: 0, aoHeight: 0 };
      if (effects) shadow.blank = depthCompareTexture(1);
    }

    // A depth texture the shadow sampler compares against (and filters over 2×2 texels).
    function depthCompareTexture(size) {
      const texture = gl.createTexture();
      gl.activeTexture(gl.TEXTURE0 + SHADOW_UNIT);
      gl.bindTexture(gl.TEXTURE_2D, texture);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_COMPONENT24, size, size, 0, gl.DEPTH_COMPONENT, gl.UNSIGNED_INT, null);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_COMPARE_MODE, gl.COMPARE_REF_TO_TEXTURE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_COMPARE_FUNC, gl.LEQUAL);
      return texture;
    }

    function ensureShadowTarget(size) {
      if (shadow.framebuffer && shadow.size === size) return;
      if (shadow.framebuffer) {
        gl.deleteFramebuffer(shadow.framebuffer);
        gl.deleteTexture(shadow.texture);
      }
      shadow.size = size;
      shadow.texture = depthCompareTexture(size);
      shadow.framebuffer = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, shadow.framebuffer);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, shadow.texture, 0);
      gl.drawBuffers([gl.NONE]);
      gl.readBuffer(gl.NONE);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      shadow.dirty = true;
    }

    // The multisampled target the structural look is drawn into, the single-sample colour and
    // depth it is resolved to, and the half-resolution occlusion image.
    function ensurePost(width, height) {
      if (post.framebuffer && post.width === width && post.height === height) return post;
      if (post.framebuffer) {
        [post.msFramebuffer, post.framebuffer, post.aoFramebuffer, post.blurFramebuffer].forEach((item) => gl.deleteFramebuffer(item));
        [post.msColor, post.msDepth].forEach((item) => gl.deleteRenderbuffer(item));
        [post.color, post.depth, post.ao, post.blur].forEach((item) => gl.deleteTexture(item));
      }
      const samples = Math.min(4, gl.getParameter(gl.MAX_SAMPLES) || 0);
      const texture = (unit, internal, format, type, filter, w, h) => {
        const item = gl.createTexture();
        gl.activeTexture(gl.TEXTURE0 + unit);
        gl.bindTexture(gl.TEXTURE_2D, item);
        gl.texImage2D(gl.TEXTURE_2D, 0, internal, w, h, 0, format, type, null);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filter);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        return item;
      };
      const storage = (format) => {
        const item = gl.createRenderbuffer();
        gl.bindRenderbuffer(gl.RENDERBUFFER, item);
        gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, format, width, height);
        return item;
      };
      post.width = width;
      post.height = height;
      post.samples = samples;
      post.msColor = storage(gl.RGBA8);
      post.msDepth = storage(gl.DEPTH_COMPONENT24);
      post.msFramebuffer = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, post.msFramebuffer);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, post.msColor);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, post.msDepth);
      post.color = texture(5, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, gl.LINEAR, width, height);
      post.depth = texture(6, gl.DEPTH_COMPONENT24, gl.DEPTH_COMPONENT, gl.UNSIGNED_INT, gl.NEAREST, width, height);
      post.framebuffer = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, post.framebuffer);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, post.color, 0);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, post.depth, 0);
      post.aoWidth = Math.max(1, Math.round(width / 2));
      post.aoHeight = Math.max(1, Math.round(height / 2));
      post.ao = texture(7, gl.R8, gl.RED, gl.UNSIGNED_BYTE, gl.LINEAR, post.aoWidth, post.aoHeight);
      post.aoFramebuffer = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, post.aoFramebuffer);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, post.ao, 0);
      post.blur = texture(8, gl.R8, gl.RED, gl.UNSIGNED_BYTE, gl.LINEAR, post.aoWidth, post.aoHeight);
      post.blurFramebuffer = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, post.blurFramebuffer);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, post.blur, 0);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      self.stats.effect_bytes = width * height * Math.max(samples, 1) * 8 + width * height * 8 + post.aoWidth * post.aoHeight * 2 + shadow.size * shadow.size * 4;
      return post;
    }

    // Off-screen colour + depth target for the moving picture of a software GL. Allocated once
    // per size: resizing the canvas itself costs a software GL far more than a frame.
    function ensureSceneTarget(width, height) {
      if (sceneTarget.framebuffer && sceneTarget.width === width && sceneTarget.height === height) return sceneTarget;
      if (sceneTarget.framebuffer) {
        gl.deleteFramebuffer(sceneTarget.framebuffer);
        gl.deleteTexture(sceneTarget.texture);
        gl.deleteRenderbuffer(sceneTarget.depth);
      }
      sceneTarget = { framebuffer: gl.createFramebuffer(), texture: gl.createTexture(), depth: gl.createRenderbuffer(), width: width, height: height };
      gl.activeTexture(gl.TEXTURE3);
      gl.bindTexture(gl.TEXTURE_2D, sceneTarget.texture);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.bindRenderbuffer(gl.RENDERBUFFER, sceneTarget.depth);
      gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT24, width, height);
      gl.bindFramebuffer(gl.FRAMEBUFFER, sceneTarget.framebuffer);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, sceneTarget.texture, 0);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, sceneTarget.depth);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      return sceneTarget;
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
      [gpu.boxTemplate, gpu.boxTriangles, gpu.boxEdges, gpu.boxInstances, gpu.vertices, gpu.indices, gpu.edges, gpu.boxVertices]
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
      gpu.vertices = make(gl.ARRAY_BUFFER, next.vertices);
      gpu.edges = make(gl.ARRAY_BUFFER, next.edges);
      let boxBytes = box.positions.byteLength;

      const expanded = plainBoxes ? Engine.expandBoxes(next.boxes, next.boxCount) : null;
      gpu.plainBoxes = plainBoxes;
      const boxVao = (elements) => {
        const vao = gl.createVertexArray();
        gl.bindVertexArray(vao);
        gl.enableVertexAttribArray(0);
        if (expanded) {
          gl.bindBuffer(gl.ARRAY_BUFFER, gpu.boxVertices);
          gl.vertexAttribPointer(0, 4, gl.FLOAT, false, 0, 0);
        } else {
          gl.bindBuffer(gl.ARRAY_BUFFER, gpu.boxTemplate);
          gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 0, 0);
          gl.bindBuffer(gl.ARRAY_BUFFER, gpu.boxInstances);
          for (let location = 1; location <= 3; location += 1) {
            gl.enableVertexAttribArray(location);
            gl.vertexAttribDivisor(location, 1);
          }
        }
        const buffer = make(gl.ELEMENT_ARRAY_BUFFER, elements);
        gl.bindVertexArray(null);
        return { vao: vao, elements: buffer };
      };
      if (expanded) {
        gpu.boxVertices = make(gl.ARRAY_BUFFER, expanded.vertices);
        boxBytes = expanded.vertices.byteLength + expanded.triangles.byteLength + expanded.edges.byteLength - next.boxes.byteLength;
      } else {
        gpu.boxTemplate = make(gl.ARRAY_BUFFER, box.positions);
        gpu.boxInstances = make(gl.ARRAY_BUFFER, next.boxes);
      }
      const fill = boxVao(expanded ? expanded.triangles : box.triangles);
      const line = boxVao(expanded ? expanded.edges : box.edges);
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
      self.stats.gpu_bytes = next.byteLength + bytes * 2 + boxBytes;
      self.stats.triangles = next.triangleCount;
      pick.dirty = true;
      if (shadow) shadow.dirty = true;
    }

    // rgba: Uint8Array with 4 bytes per object.
    function setColors(rgba) {
      if (!gpu) return;
      colorData.set(rgba.subarray(0, Math.min(rgba.length, colorData.length)));
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, gpu.colorTexture);
      gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, Engine.STATE_TEXTURE_WIDTH, gpu.rows, gl.RGBA, gl.UNSIGNED_BYTE, colorData);
    }

    // states: Uint8Array with 4 bytes per object: flags, alpha (0..255), storey index, style
    // (bit 0 indicative, bits 1-2 depth rank).
    function setStates(states) {
      if (!gpu) return;
      stateData.set(states.subarray(0, Math.min(states.length, stateData.length)));
      translucentCount = 0;
      const few = [];
      for (let at = 0; at < buffers.count * 4; at += 4) {
        if ((stateData[at] & FLAG.VISIBLE) && stateData[at + 1] < 254) {
          translucentCount += 1;
          if (few.length <= TRANSLUCENT_RUN_LIMIT) few.push(at / 4);
        }
      }
      translucentList = translucentCount && translucentCount <= TRANSLUCENT_RUN_LIMIT ? few : null;
      translucentRuns = null;
      gl.activeTexture(gl.TEXTURE1);
      gl.bindTexture(gl.TEXTURE_2D, gpu.stateTexture);
      gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, Engine.STATE_TEXTURE_WIDTH, gpu.rows, gl.RGBA, gl.UNSIGNED_BYTE, stateData);
      pick.dirty = true;
      if (shadow) shadow.dirty = true;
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
      gl.uniform1f(u.uDepthBias, frame.depthBias || 0);
      gl.uniform1f(u.uPixelRatio, frame.pixelRatio || 1);
      gl.uniform2f(u.uViewport, frame.viewport ? frame.viewport[0] : 1, frame.viewport ? frame.viewport[1] : 1);
      gl.uniform1i(u.uClip, clip ? 1 : 0);
      if (clip) {
        gl.uniform3fv(u.uClipMin, clip.min);
        gl.uniform3fv(u.uClipMax, clip.max);
      }
      gl.uniform2f(u.uPixelOffset, 0, 0);
      gl.uniform1i(u.uMode, 0);
      gl.uniform1i(u.uPass, 0);
      const light = frame.light || LIGHT_CLASSIC;
      gl.uniform1f(u.uGrowDrop, frame.growDrop || 0);
      gl.uniform1f(u.uEdgeAlpha, frame.edgeAlpha == null ? 1 : frame.edgeAlpha);
      gl.uniform3fv(u.uSkyLight, light.sky);
      gl.uniform3fv(u.uGroundLight, light.ground);
      gl.uniform3fv(u.uSunLight, light.sun);
      gl.uniform1i(u.uFx, frame.fxBits || 0);
      if (effects) shadowUniforms(u);
    }

    function shadowUniforms(u) {
      gl.uniform1i(u.uShadowMap, SHADOW_UNIT);
      gl.uniformMatrix4fv(u.uShadowMatrix, false, shadow.lookup);
      gl.uniform3f(u.uShadowParams, shadow.size ? 1 / shadow.size : 1, shadow.texel, shadow.bias);
    }

    function wholeScene() {
      return [{ boxStart: 0, boxCount: buffers.boxCount, indexStart: 0, indexCount: buffers.indexCount, edgeStart: 0, edgeCount: buffers.edgeVertexCount }];
    }

    // The sun's depth map over `bounds` (world): drawn again only when the object states, the
    // section box, the exploded gap or what it has to cover changed.
    function renderShadow(frame, shared, clip) {
      const size = Math.min(frame.fx.shadowSize || 4096, gl.getParameter(gl.MAX_TEXTURE_SIZE));
      ensureShadowTarget(size);
      const bounds = frame.fx.bounds || buffers.bounds;
      const key = [bounds.min.join(","), bounds.max.join(","), Array.from(shared.sunDir).join(","), shared.explode, shared.growDrop,
        frame.clip ? frame.clip.min.concat(frame.clip.max).join(",") : ""].join("|");
      if (!shadow.dirty && shadow.key === key) return;
      const depth = Array.from(shared.sunDir);
      const flat = Math.hypot(depth[0], depth[1]) || 1;
      const right = [-depth[1] / flat, depth[0] / flat, 0];
      const up = [depth[1] * right[2] - depth[2] * right[1], depth[2] * right[0] - depth[0] * right[2], depth[0] * right[1] - depth[1] * right[0]];
      const low = [Infinity, Infinity, Infinity];
      const high = [-Infinity, -Infinity, -Infinity];
      Engine.boundsCorners(bounds).forEach((corner) => {
        const p = [0, 1, 2].map((axis) => corner[axis] - buffers.origin[axis]);
        [right, up, depth].forEach((axis, at) => {
          const value = p[0] * axis[0] + p[1] * axis[1] + p[2] * axis[2];
          if (value < low[at]) low[at] = value;
          if (value > high[at]) high[at] = value;
        });
      });
      const pad = 1.5;
      const spanX = Math.max(high[0] - low[0], 1) + pad * 2;
      const spanY = Math.max(high[1] - low[1], 1) + pad * 2;
      const spanZ = Math.max(high[2] - low[2], 1) + pad * 2;
      const centre = [(low[0] + high[0]) / 2, (low[1] + high[1]) / 2, (low[2] + high[2]) / 2];
      const m = shadow.matrix;
      const scale = [2 / spanX, 2 / spanY, -2 / spanZ];
      [right, up, depth].forEach((axis, row) => {
        m[row] = axis[0] * scale[row];
        m[4 + row] = axis[1] * scale[row];
        m[8 + row] = axis[2] * scale[row];
        m[12 + row] = -centre[row] * scale[row];
      });
      m[3] = 0; m[7] = 0; m[11] = 0; m[15] = 1;
      for (let at = 0; at < 16; at += 1) shadow.lookup[at] = m[at] * 0.5;
      shadow.lookup[12] += 0.5; shadow.lookup[13] += 0.5; shadow.lookup[14] += 0.5; shadow.lookup[15] = 1;
      shadow.texel = Math.max(spanX, spanY) / size;
      shadow.bias = shadow.texel * 1.2 / spanZ;

      gl.activeTexture(gl.TEXTURE0 + SHADOW_UNIT);
      gl.bindTexture(gl.TEXTURE_2D, shadow.blank);
      gl.bindFramebuffer(gl.FRAMEBUFFER, shadow.framebuffer);
      gl.viewport(0, 0, size, size);
      gl.disable(gl.BLEND);
      gl.depthMask(true);
      gl.clearDepth(1);
      gl.clear(gl.DEPTH_BUFFER_BIT);
      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      gl.disable(gl.CULL_FACE);
      gl.enable(gl.POLYGON_OFFSET_FILL);
      gl.polygonOffset(1.5, 3);
      const cast = Object.assign({}, shared, { depthBias: 0, fxBits: 0, viewport: [1, 1], pixelRatio: 1 });
      [programs.boxFill, programs.meshFill].filter(Boolean).forEach((entry) => frameUniforms(entry, cast, m, clip));
      drawFills(wholeScene(), 0, 3);
      gl.disable(gl.POLYGON_OFFSET_FILL);
      gl.bindVertexArray(null);
      shadow.dirty = false;
      shadow.key = key;
      shadow.passes += 1;
      self.stats.shadow_passes = shadow.passes;
    }

    // The ground plate under the model: shadow, axis lines, fading out into the sky.
    function drawGround(frame, shared, matrix) {
      const ground = frame.fx.ground;
      const entry = programs.ground;
      const u = entry.uniforms;
      const origin = buffers.origin;
      gl.useProgram(entry.program);
      gl.uniformMatrix4fv(u.uViewProj, false, matrix);
      const centre = [ground.rect[0] - origin[0], ground.rect[1] - origin[1]];
      const reach = Math.max(ground.rect[2], ground.rect[3]) + ground.fade;
      gl.uniform4f(u.uQuad, centre[0], centre[1], reach, ground.z - origin[2]);
      gl.uniform4f(u.uRect, centre[0], centre[1], ground.rect[2], ground.rect[3]);
      gl.uniform2f(u.uFade, ground.round == null ? 12 : ground.round, ground.fade);
      gl.uniform3fv(u.uColor, ground.color);
      gl.uniform4fv(u.uLine, ground.line || [0, 0, 0, 0]);
      const grid = frame.fx.grid;
      const fill = (target, values, base) => {
        const count = Math.min(values ? values.length : 0, GRID_LIMIT);
        for (let at = 0; at < count; at += 1) target[at] = values[at] - base;
        return count;
      };
      const countX = grid ? fill(gridX, grid.x, origin[0]) : 0;
      const countY = grid ? fill(gridY, grid.y, origin[1]) : 0;
      gl.uniform1fv(u.uGridX, gridX);
      gl.uniform1fv(u.uGridY, gridY);
      gl.uniform1i(u.uGridXCount, countX);
      gl.uniform1i(u.uGridYCount, countY);
      if (grid && grid.span) gl.uniform4f(u.uGridSpan, grid.span[0] - origin[0], grid.span[1] - origin[0], grid.span[2] - origin[1], grid.span[3] - origin[1]);
      else gl.uniform4f(u.uGridSpan, 0, 0, 0, 0);
      gl.uniform1i(u.uFx, shared.fxBits);
      gl.uniform3fv(u.uSunDir, shared.sunDir);
      gl.uniform3fv(u.uSkyLight, shared.light.sky);
      gl.uniform3fv(u.uSunLight, shared.light.sun);
      shadowUniforms(u);
      gl.bindVertexArray(null);
      gl.disable(gl.CULL_FACE);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      self.stats.draw_calls += 1;
    }

    // Resolve the multisampled picture, compute and smooth the occlusion at half resolution,
    // and put the picture times the occlusion on the canvas.
    function composite(frame, radius) {
      gl.bindFramebuffer(gl.READ_FRAMEBUFFER, post.msFramebuffer);
      gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, post.framebuffer);
      gl.blitFramebuffer(0, 0, post.width, post.height, 0, 0, post.width, post.height, gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT, gl.NEAREST);
      gl.disable(gl.DEPTH_TEST);
      gl.disable(gl.BLEND);
      gl.disable(gl.CULL_FACE);
      gl.depthMask(false);
      gl.bindVertexArray(null);
      gl.activeTexture(gl.TEXTURE5);
      gl.bindTexture(gl.TEXTURE_2D, post.color);
      gl.activeTexture(gl.TEXTURE6);
      gl.bindTexture(gl.TEXTURE_2D, post.depth);
      gl.activeTexture(gl.TEXTURE7);
      gl.bindTexture(gl.TEXTURE_2D, post.ao);
      gl.activeTexture(gl.TEXTURE8);
      gl.bindTexture(gl.TEXTURE_2D, post.blur);

      gl.bindFramebuffer(gl.FRAMEBUFFER, post.aoFramebuffer);
      gl.viewport(0, 0, post.aoWidth, post.aoHeight);
      let entry = programs.ao;
      gl.useProgram(entry.program);
      gl.uniform1i(entry.uniforms.uDepth, 6);
      gl.uniform2f(entry.uniforms.uSize, post.width, post.height);
      gl.uniform2f(entry.uniforms.uViewSize, frame.width / frame.camera.zoom, frame.height / frame.camera.zoom);
      gl.uniform1f(entry.uniforms.uDepthRange, radius);
      gl.uniform1f(entry.uniforms.uRadius, Math.min(frame.fx.aoRadius || 0.9, 80 / frame.camera.zoom));
      gl.drawArrays(gl.TRIANGLES, 0, 3);

      gl.bindFramebuffer(gl.FRAMEBUFFER, post.blurFramebuffer);
      entry = programs.blur;
      gl.useProgram(entry.program);
      gl.uniform1i(entry.uniforms.uAo, 7);
      gl.uniform1i(entry.uniforms.uDepth, 6);
      gl.uniform2f(entry.uniforms.uSize, post.width, post.height);
      gl.uniform1f(entry.uniforms.uDepthRange, radius);
      gl.drawArrays(gl.TRIANGLES, 0, 3);

      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, canvas.width, canvas.height);
      entry = programs.composite;
      gl.useProgram(entry.program);
      gl.uniform1i(entry.uniforms.uColor, 5);
      gl.uniform1i(entry.uniforms.uAo, 8);
      gl.uniform1f(entry.uniforms.uStrength, frame.fx.aoStrength == null ? 0.85 : frame.fx.aoStrength);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      gl.depthMask(true);
      self.stats.draw_calls += 3;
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
      if (buffers.boxCount && !gpu.plainBoxes) {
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
      if (buffers.indexCount || gpu.plainBoxes && buffers.boxCount) {
        gl.useProgram(mesh.program);
        gl.uniform1i(mesh.uniforms.uPass, pass);
        gl.uniform1i(mesh.uniforms.uMode, mode);
      }
      if (gpu.plainBoxes && buffers.boxCount) {
        gl.bindVertexArray(gpu.boxFillVao);
        runs.forEach((run) => {
          if (!run.boxCount) return;
          gl.drawElements(gl.TRIANGLES, run.boxCount * 36, gl.UNSIGNED_INT, run.boxStart * 144);
          self.stats.draw_calls += 1;
        });
      }
      if (buffers.indexCount) {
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
      if (buffers.boxCount && !gpu.plainBoxes) {
        apply(box);
        gl.bindVertexArray(gpu.boxLineVao);
        runs.forEach((run) => {
          if (!run.boxCount) return;
          pointBoxes(run.boxStart);
          gl.drawElementsInstanced(gl.LINES, 24, gl.UNSIGNED_SHORT, 0, run.boxCount);
          self.stats.draw_calls += 1;
        });
      }
      if (buffers.edgeVertexCount || gpu.plainBoxes && buffers.boxCount) apply(mesh);
      if (gpu.plainBoxes && buffers.boxCount) {
        gl.bindVertexArray(gpu.boxLineVao);
        runs.forEach((run) => {
          if (!run.boxCount) return;
          gl.drawElements(gl.LINES, run.boxCount * 24, gl.UNSIGNED_INT, run.boxStart * 96);
          self.stats.draw_calls += 1;
        });
      }
      if (buffers.edgeVertexCount) {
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

    // The buffer ranges of a few objects as draw runs, neighbours joined: what the translucent
    // passes draw instead of sending the whole scene through the vertex stage twice more.
    function mergedRuns(indices) {
      ensureObjectRanges();
      const empty = { boxStart: 0, boxCount: 0, indexStart: 0, indexCount: 0, edgeStart: 0, edgeCount: 0 };
      const runs = [];
      [["boxStart", "boxCount"], ["indexStart", "indexCount"], ["edgeStart", "edgeCount"]].forEach((keys) => {
        const spans = [];
        indices.forEach((index) => {
          const object = buffers.objects[index];
          if (object && object.drawable && object.range[keys[1]]) spans.push([object.range[keys[0]], object.range[keys[1]]]);
        });
        spans.sort((a, b) => a[0] - b[0]);
        let open = null;
        spans.forEach((span) => {
          if (open && open[0] + open[1] === span[0]) { open[1] += span[1]; return; }
          open = span.slice();
          const run = Object.assign({}, empty);
          run.span = open;
          run.keys = keys;
          runs.push(run);
        });
      });
      runs.forEach((run) => { run[run.keys[0]] = run.span[0]; run[run.keys[1]] = run.span[1]; });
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
      if (frame.explode || frame.fx && frame.fx.growDrop) {
        return {
          runs: wholeScene(),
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
    //         review: [index], hover: [index], offscreen: 0..1 (draw at that share of the canvas
    //         resolution into an off-screen target and stretch it onto the canvas; a canvas
    //         without multisampling only),
    //         fx: the structural look, drawn on a GPU only: {shadows, ao, grain, shadowSize,
    //         bounds (world box the sun's depth map covers), ground: {z, rect: [cx, cy, hx, hy],
    //         fade, color, line}, grid: {x: [m], y: [m], span: [x0, x1, y0, y1]}, edgeAlpha,
    //         growDrop, glow, aoRadius, aoStrength}}
    function render(frame) {
      if (self.lost || !programs) return;
      const started = performance.now();
      ensurePrograms();
      self.stats.draw_calls = 0;
      const fx = effects && frame.fx ? frame.fx : null;
      const reduced = frame.offscreen > 0 && frame.offscreen < 1 && !self.info.samples;
      const usePost = Boolean(fx && fx.ao && gpu && buffers && buffers.bounds);
      const targetWidth = reduced ? Math.max(1, Math.round(canvas.width * frame.offscreen)) : canvas.width;
      const targetHeight = reduced ? Math.max(1, Math.round(canvas.height * frame.offscreen)) : canvas.height;
      const target = usePost ? ensurePost(canvas.width, canvas.height).msFramebuffer : reduced ? ensureSceneTarget(targetWidth, targetHeight).framebuffer : null;
      self.stats.offscreen_scale = reduced ? frame.offscreen : 1;
      self.stats.fx = fx ? { shadows: Boolean(fx.shadows), ao: usePost, grain: Boolean(fx.grain), ground: Boolean(fx.ground) } : null;

      let camera = null; let radius = 0; let matrix = null; let clip = null; let shared = null;
      if (gpu && buffers && buffers.bounds) {
        camera = frame.camera;
        radius = sceneRadius(camera, frame.explode) + (fx && fx.ground ? fx.ground.fade + Math.max(fx.ground.rect[2], fx.ground.rect[3]) * 0.5 : 0) + (fx && fx.growDrop ? fx.growDrop : 0);
        matrix = Engine.viewProjection(camera, frame.width, frame.height, buffers.origin, radius);
        clip = relativeClip(frame.clip);
        const axes = Engine.cameraBasis(camera);
        const sun = frame.sunDir || [-0.42, -0.56, 0.71];
        const length = Math.hypot(sun[0], sun[1], sun[2]) || 1;
        shared = {
          viewDir: new Float32Array(axes.depth),
          sunDir: new Float32Array([sun[0] / length, sun[1] / length, sun[2] / length]),
          findingTint: frame.findingTint == null ? 0.55 : frame.findingTint,
          lighting: frame.lighting === false ? 0 : 1,
          explode: frame.explode || 0,
          depthBias: DEPTH_RANK_STEP_M / radius,
          pixelRatio: targetWidth / frame.width,
          viewport: [frame.width, frame.height],
          light: frame.look === "structural" ? LIGHT_STRUCTURAL : LIGHT_CLASSIC,
          edgeAlpha: fx && fx.edgeAlpha != null ? fx.edgeAlpha : frame.edgeAlpha,
          growDrop: fx ? fx.growDrop || 0 : 0,
          fxBits: fx ? (fx.shadows ? 1 : 0) | (fx.grain ? 2 : 0) : 0
        };
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, gpu.colorTexture);
        gl.activeTexture(gl.TEXTURE1);
        gl.bindTexture(gl.TEXTURE_2D, gpu.stateTexture);
        if (fx && fx.shadows) renderShadow(frame, shared, clip);
        if (effects) {
          gl.activeTexture(gl.TEXTURE0 + SHADOW_UNIT);
          gl.bindTexture(gl.TEXTURE_2D, fx && fx.shadows ? shadow.texture : shadow.blank);
        }
      }

      gl.bindFramebuffer(gl.FRAMEBUFFER, target);
      gl.viewport(0, 0, targetWidth, targetHeight);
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
      const present = () => {
        if (!target || usePost) return;
        gl.bindFramebuffer(gl.READ_FRAMEBUFFER, target);
        gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, null);
        gl.blitFramebuffer(0, 0, targetWidth, targetHeight, 0, 0, canvas.width, canvas.height, gl.COLOR_BUFFER_BIT, gl.LINEAR);
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      };
      if (!shared) { present(); self.stats.frames += 1; return; }

      const visible = rangesFor(frame);
      self.stats.chunks_drawn = visible.drawn;
      self.stats.chunks_total = visible.total;
      [programs.boxFill, programs.meshFill, programs.boxLine, programs.meshLine].filter(Boolean).forEach((entry) => frameUniforms(entry, shared, matrix, clip));

      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      if (clip) gl.disable(gl.CULL_FACE);
      else { gl.enable(gl.CULL_FACE); gl.cullFace(gl.BACK); }
      gl.enable(gl.POLYGON_OFFSET_FILL);
      gl.polygonOffset(1, 1);
      drawFills(visible.runs, 0, 0);
      gl.enable(gl.BLEND);
      gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      // The plate lies under everything: seen from below it would cover the model.
      if (fx && fx.ground && camera.elevation > 0.03) drawGround(frame, shared, matrix);
      gl.disable(gl.POLYGON_OFFSET_FILL);
      if (clip) gl.disable(gl.CULL_FACE);
      else { gl.enable(gl.CULL_FACE); gl.cullFace(gl.BACK); }
      if (frame.edges !== false) drawLines(visible.runs, 0, 0);
      if (translucentCount) {
        // Nearest translucent surface only: its depth first, then its colour where the depth
        // matches. Two translucent members that overlap on screen never blend in draw order.
        // A few see-through members are drawn by their own buffer ranges. A GPU would rather
        // take the whole scene again in a handful of calls than a call per member; a software
        // GL, which runs the vertex stage on the CPU, the other way round.
        let runs = visible.runs;
        if (translucentList && !frame.explode && !shared.growDrop) {
          if (!translucentRuns) translucentRuns = mergedRuns(translucentList);
          if (self.info.software || translucentRuns.length <= visible.runs.length * 2) runs = translucentRuns;
        }
        gl.enable(gl.CULL_FACE);
        gl.cullFace(gl.BACK);
        gl.enable(gl.POLYGON_OFFSET_FILL);
        gl.colorMask(false, false, false, false);
        drawFills(runs, 1, 0);
        gl.colorMask(true, true, true, true);
        gl.depthMask(false);
        drawFills(runs, 1, 0);
        gl.disable(gl.POLYGON_OFFSET_FILL);
        if (frame.edges !== false) drawLines(runs, 1, 0);
        gl.depthMask(true);
      }
      if (usePost) {
        composite(frame, radius);
        gl.enable(gl.BLEND);
        gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
        [programs.boxLine, programs.meshLine].filter(Boolean).forEach((entry) => {
          gl.useProgram(entry.program);
          gl.uniform1f(entry.uniforms.uPixelRatio, canvas.width / frame.width);
        });
      }

      // Highlight outlines, drawn over everything so that a hidden pick is still found. `halo`
      // adds a soft ring around the outline.
      const outline = (indices, color, halo) => {
        if (!indices || !indices.length) return;
        ensureObjectRanges();
        const runs = objectRuns(indices.length > 400 ? indices.slice(0, 400) : indices);
        const px = 2 / frame.width;
        const py = 2 / frame.height;
        if (halo) {
          const soft = [color[0], color[1], color[2], color[3] * 0.16];
          for (let step = 0; step < 8; step += 1) {
            const angle = step * Math.PI / 4;
            drawLines(runs, 2, 2, soft, [Math.cos(angle) * px * 2.6, Math.sin(angle) * py * 2.6]);
          }
          for (let step = 0; step < 8; step += 1) {
            const angle = (step + 0.5) * Math.PI / 4;
            drawLines(runs, 2, 2, soft, [Math.cos(angle) * px * 4.2, Math.sin(angle) * py * 4.2]);
          }
        }
        [[0, 0], [px, 0], [-px, 0], [0, py], [0, -py]].forEach((offset) => drawLines(runs, 2, 2, color, offset));
      };
      gl.disable(gl.DEPTH_TEST);
      if (Array.isArray(frame.reviewGroups)) {
        frame.reviewGroups.forEach((group) => {
          if (group && group.indices && group.indices.length) outline(group.indices, group.color, false);
        });
      } else {
        outline(frame.review, [0.94, 0.33, 0.24, 0.94], false);
      }
      if (frame.hover && frame.hover.length) {
        ensureObjectRanges();
        drawLines(objectRuns(frame.hover), 2, 2, frame.hoverColor || [1, 1, 1, 0.9], [0, 0]);
      }
      outline(frame.selected, frame.selectedColor || [1.0, 0.92, 0.45, 1.0], Boolean(frame.glow));
      gl.enable(gl.DEPTH_TEST);
      gl.disable(gl.BLEND);
      gl.bindVertexArray(null);
      present();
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
      return [camera.azimuth, camera.elevation, camera.zoom, camera.pan[0], camera.pan[1], camera.target.join(","), frame.width, frame.height, clip, frame.explode || 0, frame.fx && frame.fx.growDrop || 0].join("|");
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
      const radius = sceneRadius(camera, frame.explode);
      const matrix = Engine.viewProjection(camera, frame.width, frame.height, buffers.origin, radius);
      const clip = relativeClip(frame.clip);
      const axes = Engine.cameraBasis(camera);
      const shared = { viewDir: new Float32Array(axes.depth), sunDir: new Float32Array([0, 0, 1]), findingTint: 0, lighting: 0, explode: frame.explode || 0, depthBias: DEPTH_RANK_STEP_M / radius, pixelRatio: 1, viewport: [frame.width, frame.height], growDrop: frame.fx && frame.fx.growDrop || 0 };
      if (effects) {
        gl.activeTexture(gl.TEXTURE0 + SHADOW_UNIT);
        gl.bindTexture(gl.TEXTURE_2D, shadow.blank);
      }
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
      [programs.boxFill, programs.meshFill].filter(Boolean).forEach((entry) => frameUniforms(entry, shared, matrix, clip));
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
    self.info.software = software || SOFTWARE_GL.test(String(self.info.renderer));
    self.info.plain_boxes = plainBoxes;
    // Whether this context draws the structural look's shadows, ground plate and occlusion.
    self.info.effects = effects;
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
