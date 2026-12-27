// A small WebGL2 kit for her picture in a call: programs, points of light, ribbons, and the light that spills over (bloom).

const HEAD = `#version 300 es
precision highp float; precision highp int; precision highp sampler2D;
`;
const COMMON = `${HEAD}
uniform mat4 uView, uProj; uniform mat3 uFace; uniform vec2 uRes, uLens; uniform float uPx, T, uForm, uHead;
uniform sampler2D uVoice; uniform vec4 uMood; uniform vec3 uDeep, uMain, uHot;
const float TAU = 6.2831853;
uint mixed(uint x){ x^=x>>16; x*=0x7feb352du; x^=x>>15; x*=0x846ca68bu; x^=x>>16; return x; }
float rnd(int i,int k){ return float(mixed(uint(i)*16u+uint(k))>>8)/16777215.; }
vec3 rnd3(int i,int k){ return vec3(rnd(i,k),rnd(i,k+1),rnd(i,k+2))*2.-1.; }
float cell(ivec3 p){ return float(mixed(uint(p.x)*73856093u^uint(p.y)*19349663u^uint(p.z)*83492791u)>>8)/16777215.; }
float noise(vec3 p){ ivec3 i=ivec3(floor(p)); vec3 f=fract(p); f=f*f*(3.-2.*f); ivec2 e=ivec2(0,1);
  return mix(mix(mix(cell(i),cell(i+e.yxx),f.x),mix(cell(i+e.xyx),cell(i+e.yyx),f.x),f.y),
             mix(mix(cell(i+e.xxy),cell(i+e.yxy),f.x),mix(cell(i+e.xyy),cell(i+e.yyy),f.x),f.y),f.z); }
/** A slow wind. */
vec3 wind(vec3 p){ return vec3(sin(p.y*2.1+T*.5)+cos(p.z*1.7-T*.35),sin(p.z*1.9+T*.4)+cos(p.x*2.3+T*.3),sin(p.x*1.8-T*.3)+cos(p.y*2.2+T*.45))*.5; }
/** How loud a band (0 low, 1 high) was, some seconds ago. */
float voice(float band,float ago){ return textureLod(uVoice,vec2((uHead-min(ago,4.)*60.)/256.,band),0.).r; }
`;
const POINT = `${COMMON}
out vec3 vCol; out float vSoft;
/** One point of light, blurred by how far it is from where the lens looks. */
void put(vec3 p,float size,vec3 col){
  float away=1.-uForm; int i=gl_VertexID+gl_InstanceID*977;
  p+=normalize(rnd3(i,12)+.001)*away*away*(.3+1.5*rnd(i,15));
  vec4 m=uView*vec4(p,1.); float d=max(.05,-m.z);
  gl_Position=uProj*m;
  float s=size*uPx/d, c=abs(1./d-1./uLens.x)*uLens.y*uPx, big=max(sqrt(s*s+c*c),1.5);
  gl_PointSize=min(big,110.); vCol=col*(s*s)/(big*big)*uForm*smoothstep(.1,.5,d); vSoft=c/(s+c+1e-4);
}
`;
const POINT_FS = `${HEAD} in vec3 vCol; in float vSoft; out vec4 o;
void main(){ float d=length(gl_PointCoord-.5)*2.; float a=mix(exp(-d*d*3.2)*1.5,smoothstep(1.,.75,d)*(.55+.45*d),vSoft); if(d>1.)discard; o=vec4(vCol*a,1.); }`;
/** A ribbon follows curve(t); lit() says its colour there. Both are written by the effect. */
const ribbon = (body: string) => `${COMMON}
uniform float uSeg; out vec3 vCol; out float vSide;
${body}
void main(){
  float t=float(gl_VertexID>>1)/uSeg, side=float(gl_VertexID&1)*2.-1., e=.5/uSeg;
  vec4 m=uView*vec4(curve(t),1.), P=uProj*m, A=uProj*uView*vec4(curve(t-e),1.), B=uProj*uView*vec4(curve(t+e),1.);
  vec2 way=(B.xy/B.w-A.xy/A.w)*uRes; way=length(way)>1e-5?normalize(way):vec2(1,0);
  float d=max(.05,-m.z), size; vec3 col=lit(t,size);
  float s=size*uPx/d, c=abs(1./d-1./uLens.x)*uLens.y*uPx, big=max(sqrt(s*s+c*c),2.);
  P.xy+=vec2(-way.y,way.x)*side*big/uRes*P.w; gl_Position=P;
  vCol=col*s/big*uForm*uForm; vSide=side;
}`;
const RIBBON_FS = `${HEAD} in vec3 vCol; in float vSide; out vec4 o; void main(){ o=vec4(vCol*exp(-vSide*vSide*3.),1.); }`;
const FULL_VS = `${HEAD} out vec2 v; void main(){ v=vec2(gl_VertexID&1,gl_VertexID>>1)*2.; gl_Position=vec4(v*2.-1.,0,1); }`;

export type Sets = Record<string, number | readonly number[] | Float32Array>;
export type Kit = ReturnType<typeof kit>;
/** Where numbers of one point stand in a buffer: [place, how many, from which byte]. */
type Part = [at: number, n: number, from: number];

export function kit(gl: WebGL2RenderingContext) {
  function program(vs: string, fs: string) {
    const p = gl.createProgram();
    for (const [kind, text] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]] as const) {
      const s = gl.createShader(kind)!;
      gl.shaderSource(s, text);
      gl.compileShader(s);
      gl.attachShader(p, s);
    }
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(`no program: ${gl.getProgramInfoLog(p)} ${gl.getAttachedShaders(p)?.map((s) => gl.getShaderInfoLog(s)).join(" ")}`);
    const put: Record<string, (v: never) => void> = {};
    for (let i = 0; i < gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i++) {
      const u = gl.getActiveUniform(p, i)!, at = gl.getUniformLocation(p, u.name);
      const by = { [gl.FLOAT]: "uniform1fv", [gl.FLOAT_VEC2]: "uniform2fv", [gl.FLOAT_VEC3]: "uniform3fv", [gl.FLOAT_VEC4]: "uniform4fv" }[u.type] as "uniform1fv" | undefined;
      put[u.name.replace("[0]", "")] = by ? (v: number | number[]) => gl[by](at, typeof v === "number" ? [v] : v)
        : u.type === gl.FLOAT_MAT4 ? (v: number[]) => gl.uniformMatrix4fv(at, false, v)
        : u.type === gl.FLOAT_MAT3 ? (v: number[]) => gl.uniformMatrix3fv(at, false, v)
        : (v: number) => gl.uniform1i(at, v);
    }
    return (...sets: Sets[]) => { gl.useProgram(p); for (const s of sets) for (const [k, v] of Object.entries(s)) put[k]?.(v as never); };
  }

  const bare = gl.createVertexArray();
  /** Points or ribbons from one buffer. With `each` a row of it belongs to an instance and not to a point. */
  function shape(data: Float32Array<ArrayBuffer>, stride: number, parts: Part[], each = 0) {
    const vao = gl.createVertexArray(), buffer = gl.createBuffer();
    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
    for (const [at, n, from] of parts) {
      gl.enableVertexAttribArray(at);
      gl.vertexAttribPointer(at, n, gl.FLOAT, false, stride, from);
      gl.vertexAttribDivisor(at, each);
    }
    gl.bindVertexArray(null);
    return vao;
  }
  const points = (vs: string) => {
    const use = program(POINT + vs, POINT_FS);
    return (common: Sets, own: Sets, count: number, vao = bare, many = 1) => { use(common, own); gl.bindVertexArray(vao); gl.drawArraysInstanced(gl.POINTS, 0, count, many); };
  };
  const ribbons = (vs: string) => {
    const use = program(ribbon(vs), RIBBON_FS);
    return (common: Sets, own: Sets, seg: number, many: number, vao = bare) => { use(common, { uSeg: seg }, own); gl.bindVertexArray(vao); gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, (seg + 1) * 2, many); };
  };
  /** A picture of numbers. `soft`: read between them, and round and round from left to right. */
  const picture = (soft: boolean) => {
    const tex = gl.createTexture(), by = soft ? gl.LINEAR : gl.NEAREST;
    gl.bindTexture(gl.TEXTURE_2D, tex);
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, by], [gl.TEXTURE_MAG_FILTER, by], [gl.TEXTURE_WRAP_S, soft ? gl.REPEAT : gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]] as const) gl.texParameteri(gl.TEXTURE_2D, k, v);
    return tex;
  };
  return { gl, shape, points, ribbons, picture, light: light(gl, program, bare) };
}

type Sheet = { tex: WebGLTexture; fbo: WebGLFramebuffer; w: number; h: number };
/** What is drawn goes on to a sheet of its own first. Its bright places spill over, and it is taken to the colours of a screen. */
function light(gl: WebGL2RenderingContext, program: (vs: string, fs: string) => (...sets: Sets[]) => void, bare: WebGLVertexArrayObject) {
  const deep = gl.getExtension("EXT_color_buffer_float") ?? gl.getExtension("EXT_color_buffer_half_float");
  const make = (w: number, h: number): Sheet => {
    const tex = gl.createTexture(), fbo = gl.createFramebuffer();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texStorage2D(gl.TEXTURE_2D, 1, deep ? gl.RGBA16F : gl.RGBA8, w, h);
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]] as const) gl.texParameteri(gl.TEXTURE_2D, k, v);
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
    gl.clearColor(0, 0, 0, 1);
    gl.clear(gl.COLOR_BUFFER_BIT);
    return { tex, fbo, w, h };
  };
  const F = `${HEAD} in vec2 v; out vec4 o; uniform sampler2D uA, uB; uniform vec2 uStep; uniform float uKeep;`;
  const down = program(FULL_VS, `${F} void main(){ vec2 s=uStep; vec3 c=texture(uA,v).rgb*.25;
    c+=(texture(uA,v+s*vec2(1,1)).rgb+texture(uA,v+s*vec2(-1,1)).rgb+texture(uA,v+s*vec2(1,-1)).rgb+texture(uA,v+s*vec2(-1,-1)).rgb)*.125;
    c+=(texture(uA,v+s*vec2(2,0)).rgb+texture(uA,v-s*vec2(2,0)).rgb+texture(uA,v+s*vec2(0,2)).rgb+texture(uA,v-s*vec2(0,2)).rgb)*.0625; o=vec4(c,1.); }`);
  const up = program(FULL_VS, `${F} void main(){ vec2 s=uStep; vec3 c=texture(uA,v).rgb*.25;
    c+=(texture(uA,v+vec2(s.x,0)).rgb+texture(uA,v-vec2(s.x,0)).rgb+texture(uA,v+vec2(0,s.y)).rgb+texture(uA,v-vec2(0,s.y)).rgb)*.125;
    c+=(texture(uA,v+s).rgb+texture(uA,v-s).rgb+texture(uA,v+s*vec2(1,-1)).rgb+texture(uA,v+s*vec2(-1,1)).rgb)*.0625; o=vec4(c*uKeep,1.); }`);
  const trail = program(FULL_VS, `${F} void main(){ o=vec4(max(texture(uA,v).rgb,texture(uB,v).rgb*uKeep-.0008),1.); }`);
  const show = program(FULL_VS, `${F} uniform vec3 uGlow, uGround; uniform vec2 uRes, uMid; uniform float uBloom, uSeed;
    void main(){ vec3 c=texture(uA,v).rgb+texture(uB,v).rgb*uBloom;
      vec2 q=(v-uMid)*uRes/min(uRes.x,uRes.y); c+=uGlow*exp(-dot(q,q)*3.2);
      // Bright light keeps its colour and only the very brightest turns pale, or everything she says would be white.
      float m=max(c.r,max(c.g,c.b))+1e-5, k=1.-exp(-m*1.05); c=mix(c/m*k,vec3(k),smoothstep(1.4,9.,m)*.55); c=uGround+c*(1.-uGround);
      c=mix(c*12.92,1.055*pow(max(c,1e-5),vec3(1./2.4))-.055,step(.0031308,c));
      float g=fract(52.9829189*fract(dot(gl_FragCoord.xy+uSeed*5.588,vec2(.06711056,.00583715)))); o=vec4(c+(g-.5)/160.,1.); }`);
  let scene: Sheet, past: Sheet, now: Sheet, steps: Sheet[] = [];
  const pass = (use: (...sets: Sets[]) => void, to: Sheet | null, on: { uA: Sheet; uB?: Sheet }, sets: Sets) => {
    gl.bindFramebuffer(gl.FRAMEBUFFER, to?.fbo ?? null);
    gl.viewport(0, 0, to?.w ?? gl.canvas.width, to?.h ?? gl.canvas.height);
    Object.values(on).forEach((sheet, unit) => { gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, sheet.tex); });
    use({ uA: 0, uB: 1 }, sets);
    gl.bindVertexArray(bare);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };
  const over = (s: Sheet) => [1 / s.w, 1 / s.h];
  return {
    size(w: number, h: number) {
      for (const s of steps.length ? [scene, past, now, ...steps] : []) { gl.deleteTexture(s.tex); gl.deleteFramebuffer(s.fbo); }
      [scene, past, now] = [make(w, h), make(w, h), make(w, h)];
      steps = [];
      for (let i = 1; i < 8 && (i === 1 || Math.min(w, h) >> i > 5); i++) steps.push(make(Math.max(1, w >> i), Math.max(1, h >> i)));
    },
    begin() {
      gl.bindFramebuffer(gl.FRAMEBUFFER, scene.fbo);
      gl.viewport(0, 0, scene.w, scene.h);
      gl.clearColor(0, 0, 0, 1);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE);
    },
    /** `keep`: how much of the picture before stays, as a trail. */
    end(keep: number, look: Sets) {
      gl.disable(gl.BLEND);
      let from = scene;
      if (keep > 0.02) { pass(trail, now, { uA: scene, uB: past }, { uKeep: keep }); from = now; [past, now] = [now, past]; }
      let last = from;
      for (const s of steps) { pass(down, s, { uA: last }, { uStep: over(last) }); last = s; }
      gl.enable(gl.BLEND);
      for (let i = steps.length - 1; i > 0; i--) pass(up, steps[i - 1]!, { uA: steps[i]! }, { uStep: over(steps[i]!), uKeep: 0.85 });
      gl.disable(gl.BLEND);
      pass(show, null, { uA: from, uB: steps[0]! }, { uRes: [gl.canvas.width, gl.canvas.height], ...look });
    },
  };
}
