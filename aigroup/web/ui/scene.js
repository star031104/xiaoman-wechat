/* 44.0「一棵树」：小屋的背景画。水中小岛上的一棵树，跟着二十四节气变，灯是你看过的句子。
   没用任何外部库：六张季节底图（对得上像素）+ 一张遮罩，水面、风、飘的东西、换季时的“长出来”都是 WebGL2 实时算的。
   小屋（page.html）和服务器首页（deploy/server/index.html）共用这一份。页面怎么用：

     Scene.start({canvas, base, onTerm, onReady})   base：图片在哪个文件夹
     Scene.page("home")      换页：镜头推近、树挪到一边
     Scene.lamps(n)          亮几盏灯（一共 30 盏，和每周 30 句一样多）
     Scene.awake(false)      她睡着了 / 没接上：小木屋的窗黑掉
     Scene.gust(1.4)         来一阵风
     Scene.set(i) / today()  看第 i 个节气 / 回到今天；Scene.year()：一年走一圈
   开不了 WebGL2 的机器：body 加 nogl，铺一张当季的静态图；系统设了“减少动态效果”：只画静止的一张。 */
(() => {
"use strict";

/* ---------- 节气：按太阳黄经算（误差不到 0.01 度，时刻差不到一刻钟），日期按北京时间 ---------- */
const TERMS = "立春 雨水 惊蛰 春分 清明 谷雨 立夏 小满 芒种 夏至 小暑 大暑 立秋 处暑 白露 秋分 寒露 霜降 立冬 小雪 大雪 冬至 小寒 大寒".split(" ");
const DAY = 86400000, BJ = 8 * 3600000, RAD = Math.PI / 180;
function sunLon(ms) {
  const d = ms / DAY + 2440587.5 - 2451545, T = d / 36525, M = (357.52911 + 35999.05029 * T - .0001537 * T * T) * RAD;
  const C = (1.914602 - .004817 * T - .000014 * T * T) * Math.sin(M) + (.019993 - .000101 * T) * Math.sin(2 * M) + .000289 * Math.sin(3 * M);
  return (((280.46646 + 36000.76983 * T + .0003032 * T * T + C - .00569 - .00478 * Math.sin((125.04 - 1934.136 * T) * RAD)) % 360) + 360) % 360;
}
/* 从 y 年立春算起的第 i 个节气是什么时候（小寒、大寒落在 y+1 年 1 月） */
function termTime(y, i) {
  let t = Date.UTC(y, 1, 4) + i * 15.2184 * DAY;
  for (let k = 0; k < 6; k++) t += ((315 + 15 * i - sunLon(t) + 1260) % 360 - 180) / 360 * 365.2422 * DAY;
  return t;
}
const bjDay = ms => Math.floor((ms + BJ) / DAY);
const md = day => { const d = new Date(day * DAY); return [d.getUTCMonth() + 1, d.getUTCDate()]; };
function today(ms = Date.now()) {
  const D = bjDay(ms), y0 = new Date(ms + BJ).getUTCFullYear();
  for (const y of [y0, y0 - 1]) for (let i = 23; i >= 0; i--) {
    const d = bjDay(termTime(y, i));
    if (d <= D) return { y, i, n: D - d + 1, md: md(D) };          // n：这个节气的第几天，当天是第 1 天
  }
}

/* ---------- 六张底图各管哪几个节气 ---------- */
const PLATE = [0, 0, 0, 0, 0, 0, 1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 5];
const FILE = ["sp", "whe", "sum", "fly", "aut", "win"];                                           // 花、麦、夏、萤火、红叶、雪
const SAY = ["花开了一树", "麦子快熟了", "蝉叫得正响", "萤火虫出来了", "叶子红透了", "雪压弯了枝头"];
const MOTES = [{ 0: 1 }, { 4: 1 }, { 4: .45 }, { 3: 1 }, { 1: 1 }, { 2: 1 }];                     // 飘的：0 花瓣 1 叶 2 雪 3 萤火虫 4 絮
const NIGHT = [.15, 0, 0, 1, .25, 1];
const LIGHT = [[1, 1, 1], [1, .96, .86], [1, 1, 1], [.6, .7, 1], [1, .86, .72], [.72, .82, 1]];
const HOR = .7035, WIN = [.9948, .6445], ASP = 16 / 9;                                            // 水平线、小木屋的窗在哪
const LAMPS = [[.866, .366], [.9958, .4819], [.7424, .4875], [1.0167, .3639], [.7812, .3167], [.8528, .2611], [.7014, .3861], [.9479, .259], [1.1208, .3944],
  [1.1243, .5153], [1.0319, .2236], [1.0979, .2812], [.6188, .4271], [.9042, .1764], [.8201, .1597], [.5931, .5208], [.6236, .2854], [.6937, .1764], [.9618, .1049],
  [1.0861, .1549], [1.2417, .3889], [1.2, .2562], [.4944, .4854], [1.2819, .5097], [.4854, .3451], [.5347, .225], [1.1875, .1472], [.4458, .4181], [1.3111, .2944], [1.3493, .4299]];

/* ---------- 着色器 ---------- */
const VS = `#version 300 es
out vec2 uv; void main(){ vec2 p=vec2((gl_VertexID<<1)&2,gl_VertexID&2); uv=p; gl_Position=vec4(p*2.-1.,0,1); }`;
const NOISE = `
float h21(vec2 p){p=fract(p*vec2(123.34,456.21));p+=dot(p,p+45.32);return fract(p.x*p.y);}
float vn(vec2 p){vec2 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);return mix(mix(h21(i),h21(i+vec2(1,0)),f.x),mix(h21(i+vec2(0,1)),h21(i+vec2(1,1)),f.x),f.y);}
float fbm(vec2 p){float a=.5,s=0.;for(int i=0;i<4;i++){s+=a*vn(p);p=p*2.03+17.1;a*=.5;}return s;}`;
const TREE = `#version 300 es
precision highp float; in vec2 uv; out vec4 o; uniform vec2 R; uniform vec4 V; uniform float t,asp,hor; ${NOISE}
uniform sampler2D A,B,X; uniform float k,night,wheat,dusk,awake,gust,few; uniform vec3 L[30]; uniform vec2 win;
vec3 pic(vec2 p,float m){ vec2 b=vec2(p.x/asp,p.y<0.?-p.y*.38:p.y); vec3 a=texture(A,b).rgb; if(m<=0.)return a; vec3 c=texture(B,b).rgb; return mix(a,c,m); }
void main(){ vec2 s=vec2(uv.x,1.-uv.y)*R; vec2 P=s/V.zw+V.xy; float dep=max(P.y-hor,0.);
  vec2 q=P; vec4 x0=texture(X,vec2(P.x/asp,P.y));
  /* 麦田：两边是麦子，跟着风一浪一浪地倒，不当水面晃 */
  float wh=wheat*x0.b*smoothstep(.13,.24,abs(P.x/asp-.505)+dep*.10);
  if(x0.b>.02){ float wv=(vn(vec2(P.x*6./(dep*2.+.08),P.y*150./(dep*2.6+.4)+t*1.1))-.5)+(vn(vec2(P.x*17./(dep*2.+.08)-t*.5,P.y*330./(dep*2.6+.4)-t*1.7))-.5)*.55; q.x+=wv*(.0022+dep*.022)*x0.b*(1.-wh); q.y+=wv*.0016*x0.b*(1.-wh); q.x+=wh*(vn(vec2(P.x*2.6-t*.85,P.y*1.2+t*.05))-.5)*(.012+dep*.050)+wh*(vn(vec2(P.x*11.-t*1.9,P.y*4.))-.5)*.0045; }
  float cr=x0.g; q+=cr*(vec2(vn(P*7.+vec2(t*.55,t*.2)),vn(P*7.+vec2(31.-t*.4,t*.5)))-.5)*(.0042+gust*.006)+cr*(vec2(vn(P*34.+t*1.3),vn(P*34.+9.-t*1.1))-.5)*.0016;
  /* 换季：顺着遮罩里写好的先后，从树心往外“长”过去 */
  vec4 x=texture(X,vec2(q.x/asp,q.y)); vec2 ry=x0.b>.5?vec2(q.x,2.*hor-q.y):q; float od=texture(X,vec2(ry.x/asp,clamp(ry.y,0.,1.))).r; od=od*.86+.14*fbm(ry*vec2(22.)); float kk=k*1.22-.11; float m=smoothstep(od-.07,od+.07,kk); vec3 c=pic(q,m);
  float ex=smoothstep(.90,1.07,P.y); if(ex>0.){ vec2 eb=vec2(P.x/asp,min(P.y,.985)); vec3 e0=textureLod(A,eb,6.).rgb,e1=textureLod(B,eb,6.).rgb; c=mix(c,mix(e0,e1,m),ex); }
  float edge=exp(-pow((od-kk)/.045,2.))*step(.001,k)*step(k,.999); c+=edge*vec3(1.,.86,.62)*(.10+1.1*smoothstep(.80,.99,vn(P*230.+t*4.)));
  c*=1.+cr*.10*(vn(P*52.+vec2(t*1.6,-t))-.5);
  /* 小木屋的窗（和水里的倒影）：她睡着了就黑掉；里页天黑下来时窗还亮着 */
  float mi=exp(-dot((P-win)*vec2(.72,1.),(P-win)*vec2(.72,1.))/.0019)+x0.b*exp(-dot(vec2(P.x-win.x,2.*hor-P.y-win.y)*vec2(.72,.8),vec2(P.x-win.x,2.*hor-P.y-win.y)*vec2(.72,.8))/.0026);
  float wm=min(mi*1.5,1.)*smoothstep(.10,.34,c.r-c.b)*smoothstep(.34,.62,c.r); vec3 wc=c;
  if(dusk>.001){ vec3 n=c*vec3(.20,.27,.50); n=mix(n,dot(n,vec3(.3,.6,.1))*vec3(.62,.86,1.62),.42); c=mix(c,n,dusk*(1.-wm*awake)); }
  c=mix(c,wc*vec3(.16,.17,.24),wm*(1.-awake));
  /* 灯 */
  vec3 gl=vec3(0); for(int i=0;i<30;i++){ float z=L[i].z; if(z<=.002)continue; float f=.90+.10*sin(t*4.+float(i)*2.3); vec2 d=P-L[i].xy; d.x+=(d.y+.012)*.10*sin(t*1.1+float(i)*1.7); float r2=dot(d,d); gl+=vec3(1.,.40,.12)*z*f*(.00030/(r2+.00022)+.0011*few/(r2+.010));
    float el=length(d/vec2(.0098,.0118)); float body=smoothstep(1.06,.94,el)*min(z,1.); if(body>0.){ float rib=.90+.10*cos(asin(clamp(d.x/.0098,-1.,1.))*9.); vec3 lc=mix(vec3(1.,.93,.66),vec3(.96,.27,.09),smoothstep(.10,1.0,el))*rib; c=mix(c,lc,body); gl*=1.-body*.8; }
    float cap=step(abs(d.x),.0052)*step(abs(abs(d.y)-.0122),.0014)*min(z,1.); c=mix(c,vec3(.36,.16,.06),cap); float str=step(abs(d.x),.0007)*step(-.034,d.y)*step(d.y,-.0125)*min(z,1.); c=mix(c,vec3(.24,.14,.08),str*.8);
    vec2 e=vec2(q.x-L[i].x,(2.*hor-q.y)-L[i].y)*vec2(1.,.45); gl+=vec3(1.,.42,.14)*z*x0.b*(.000060/(dot(e,e)+.00009)+.00036*few/(dot(e,e)+.008)); }
  float nt=max(night,dusk); c=c+(1.-c)*(1.-exp(-gl*(.55+.65*nt)));
  float w=exp(-dot((P-win)*vec2(1.,1.25),(P-win)*vec2(1.,1.25))/.0011); c+=c*w*(.10+.10*sin(t*3.1)*sin(t*1.7))*awake;
  float gs=x0.b*smoothstep(.80,.97,vn(vec2(P.x*90./(dep*2.+.25),P.y*420./(dep*2.6+.4))+vec2(t*.7,-t*1.4))); c+=c*gs*.42*(1.-wh); c*=1.+wh*.22*(vn(vec2(P.x*2.6-t*.85,P.y*1.2+t*.05))-.5);
  vec2 v=uv-.5; c*=1.-dot(v,v)*.34; o=vec4(c+(h21(gl_FragCoord.xy+fract(t)*61.)-.5)*.016,1.); }`;
/* 飘的东西：每一片的位置都从编号和时间算出来，不存状态；鼠标靠近会让开一点 */
const MOTE_V = `#version 300 es
precision highp float; uniform vec2 R; uniform float t,wind,hh; uniform vec4 T; uniform vec2 ptr; out vec2 q; out vec4 c; flat out int ty; out float soft;
float h(float n){return fract(sin(n*127.1+3.7)*43758.5453);}
void main(){ float id=float(gl_InstanceID); int k=int(T.x); float a=h(id),b=h(id+71.),d=h(id+143.),e=h(id+219.); float z=pow(d,1.8); ty=k; vec2 p; float sz=1.,al=1.; vec3 col=vec3(1);
  float sw=sin(t*(.6+e)+a*30.);
  if(k==0||k==1){ float sp=(k==1?.050:.040)*(.45+z*1.3); p.y=fract(b+t*sp)*1.24-.12; p.x=fract(a+wind*t*.020*(.4+z)+sw*.012+p.y*.10)*1.24-.12; sz=mix(5.,k==1?26.:22.,z); al=mix(.92,.62,z);
    if(k==0)col=mix(vec3(1.,.80,.87),vec3(1.,.93,.95),e); else col=e<.4?vec3(.86,.22,.10):e<.75?vec3(.95,.50,.12):vec3(.98,.74,.26); }
  else if(k==2){ float sp=.050*(.35+z*1.6); p.y=fract(b+t*sp)*1.2-.1; p.x=fract(a+wind*t*.012*(.4+z)+sw*.016)*1.24-.12; sz=mix(2.2,15.,z*z); al=mix(.95,.34,z); }
  else if(k==3){ p=vec2(.10+.80*a+.045*sin(t*(.23+e*.2)+a*40.)+.02*sin(t*.7+b*20.),.40+.44*b+.035*cos(t*(.27+d*.2)+b*50.)); float bl=sin(t*(1.1+e)+a*60.); al=smoothstep(-.2,.9,bl); sz=mix(9.,30.,z); col=vec3(1.,.86,.40); }
  else { p.y=1.1-fract(b+t*.016*(.4+z))*1.2; p.x=fract(a+wind*t*.022*(.4+z)+sw*.02)*1.24-.12; sz=mix(3.,13.,z); al=mix(.9,.4,z)*(.6+.4*sin(t+a*20.)); col=vec3(1.,.95,.78); }
  vec2 dp=p-ptr; float g=exp(-dot(dp,dp)*60.); p+=normalize(dp+1e-4)*g*.05*(k==3?.4:1.);
  soft=(k<2)?mix(.05,.55,z*z*z):.5; float ro=t*(1.2+e*2.)+a*6.28; vec2 v=vec2(float(gl_VertexID&1),float(gl_VertexID>>1))*2.-1.; q=v; vec2 w=v;
  if(k<2){ w.x*=.35+.65*abs(cos(t*(1.1+e)+b*9.)); float cs=cos(ro),sn=sin(ro); w=mat2(cs,-sn,sn,cs)*w; }
  c=vec4(col,al*T.z); vec2 px=p*R+w*sz*hh; gl_Position=vec4(px.x/R.x*2.-1.,1.-px.y/R.y*2.,0,1); }`;
const MOTE_F = `#version 300 es
precision highp float; in vec2 q; in vec4 c; flat in int ty; in float soft; out vec4 o; uniform vec3 lit;
void main(){ float a=0.; vec3 k=c.rgb;
  if(ty==0){ vec2 p=q*vec2(1.25,1.); float d=length(p*vec2(1.,.82)+vec2(0.,.05))-.72+.16*smoothstep(.25,0.,abs(q.x))*smoothstep(-.2,-.95,q.y); a=smoothstep(soft*.6+.05,-soft*.4,d); k*=.86+.20*smoothstep(-.8,.9,q.y); }
  else if(ty==1){ float w=.52*(1.-q.y*q.y)*(1.+.35*q.y); float d=abs(q.x)-w; a=smoothstep(soft*.5+.05,-.03-soft*.2,d)*step(abs(q.y),.98); k*=.80+.35*smoothstep(.0,.25,abs(q.x)); }
  else { float r=length(q); a=ty==3?(exp(-r*r*26.)*1.4+exp(-r*r*5.)*.32):smoothstep(1.,.15,r); a*=step(r,1.); }
  a*=c.a; if(ty==3)o=vec4(k*a,0.); else o=vec4(k*lit*a,a); }`;
const COUNT = { 0: 150, 1: 110, 2: 420, 3: 90, 4: 120 };

/* ---------- 每一页镜头怎么摆：推多近、看向哪（数小 = 树往右站）、天黑多少（白天的季节进里页，天就黑下来） ---------- */
const VIEW = { home: [0, .5, 0], chat: [.55, .36, 1], learn: [.9, .30, 1], data: [1.3, .44, 1], life: [.7, .34, 1], hub: [0, .5, 0] };
const REST = [.4, .5, 1];

const S = { TERMS, SAY, LAMPS: LAMPS.length, now: today(), i: 0, ok: false };
const mix = (a, b, dt, v) => a + (b - a) * (1 - Math.exp(-dt * v));
const RM = matchMedia("(prefers-reduced-motion: reduce)");
let gl, cv, opt, pr, mo, vao, aux, W = 1, H = 1, raf = 0, last = 0, scale = 1, slow = 0, skip = 0, play = null, tapped = false;
const tx = [], used = [], st = { t: 0, a: 0, b: 0, k: 0, want: 0, push: 0, fx: .5, px: 0, tall: .66, tallT: .66, fy: .62, top: .04, dusk: 0, night: 1, wheat: 0, gust: 0, awake: 1, awakeT: 1,
  motes: {}, lit: [1, 1, 1], lamps: LAMPS.map(([x, y]) => [x, y, 0]), on: 0, ptr: [-9, -9], mx: null, view: REST, page: "home", narrow: false };

/* 今天是哪天 / 第 i 个节气是哪天 */
S.todayAt = today;
const CN = "一二三四五六七八九十".split("");
S.when = i => { const [m, d] = md(bjDay(termTime(S.now.y, i))); return `${m} 月 ${d} 日`; };
S.line = i => SAY[PLATE[i]];
S.whenKey = i => md(bjDay(termTime(S.now.y, i))).map(x => String(x).padStart(2, "0")).join("-");
S.todayText = () => { const n = S.now.n, [m, d] = S.now.md; return `${m} 月 ${d} 日，` + (n === 1 ? `今天${TERMS[S.now.i]}` : `${TERMS[S.now.i]}第${n <= 10 ? CN[n - 1] : "十" + CN[n - 11]}天`); };

/* ---------- 读图、建程序 ---------- */
let all = 0, got = 0;
const tell = () => { if (opt.onLoad) opt.onLoad(all ? got / all : 0); };
function img(name, first) {          // first：第一眼就要看到的，请浏览器先下；别的季节让着字体和数据
  all++; tell();
  return new Promise((ok, no) => { const i = new Image(); i.fetchPriority = first ? "high" : "low"; i.onload = () => { got++; tell(); ok(i); }; i.onerror = () => no(new Error("图没载入：" + name)); i.src = opt.base + name; });
}
function tex(im) {
  const t = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, im); gl.generateMipmap(gl.TEXTURE_2D);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE); return t;
}
/* 季节底图用到哪张才下哪张；手机上最多留三张在显存里 */
const loading = {};
function plate(p) {
  if (tx[p]) { const u = used.indexOf(p); if (u >= 0) used.splice(u, 1); used.push(p); return Promise.resolve(tx[p]); }
  return loading[p] = loading[p] || img(`tree_${FILE[p]}.webp`, !S.ok).then(im => {
    delete loading[p]; if (!gl) return null;
    tx[p] = tex(im); used.push(p);
    const keep = Math.min(innerWidth, innerHeight) < 600 ? 3 : 6;
    for (let k = 0; used.length > keep && k < used.length;) { const o = used[k]; if (o === st.a || o === st.b || o === p) { k++; continue; } gl.deleteTexture(tx[o]); tx[o] = null; used.splice(k, 1); }
    return tx[p];
  }).catch(e => { delete loading[p]; throw e; });
}
function prog(vs, fs) {
  const p = gl.createProgram();
  for (const [t, s] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); if (!gl.getShaderParameter(o, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(o) || "着色器没编过"); gl.attachShader(p, o); }
  gl.linkProgram(p); if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p) || "着色器没连上");
  const u = {}; for (let i = 0, n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i < n; i++) { const a = gl.getActiveUniform(p, i); u[a.name.replace(/\[0\]$/, "")] = gl.getUniformLocation(p, a.name); }
  return { p, u };
}
const bind = (i, t, loc) => { gl.activeTexture(gl.TEXTURE0 + i); gl.bindTexture(gl.TEXTURE_2D, t); gl.uniform1i(loc, i); };

/* ---------- 画一帧 ---------- */
function frame(dt, quiet) {
  st.t += dt;
  if (play) { play.t += dt; if (play.t > 0) { const e = Math.min(1, play.t / play.s), k = e * e * (3 - 2 * e); show((play.i + 24 * k) % 24); if (e >= 1) { play = null; S.today(); } } }
  const m0 = st.k > .42 ? st.b : st.a;
  if (st.k > 0) { st.k += dt / (play ? 1.15 : st.b !== st.want ? .45 : 1.5); if (st.k >= 1) { st.a = st.b; st.k = 0; } }
  if (st.k === 0 && st.a !== st.want && tx[st.want]) { st.b = st.want; st.k = .0001; }
  const m = st.k > .42 ? st.b : st.a; if (m !== m0 || document.body.dataset.tone !== FILE[m]) document.body.dataset.tone = FILE[m];
  const [push, fx, dusk] = st.view;
  st.push = mix(st.push, st.narrow ? 0 : push, dt, 1.6); st.fx = mix(st.fx, st.narrow ? .5 : fx, dt, 2.2); st.tall = mix(st.tall, st.tallT, dt, 3);
  st.dusk = mix(st.dusk, Math.max(dusk, Math.min(1, Math.max(0, cover * 4 - .4))) * (1 - NIGHT[m]), dt, 2.4);        // 换到里页、往下滚：天黑下来，窗和灯还亮着
  st.night = mix(st.night, NIGHT[m], dt, 2.2); st.wheat = mix(st.wheat, m === 1 ? 1 : 0, dt, 6); st.awake = mix(st.awake, st.awakeT, dt, 2); st.gust *= Math.exp(-dt * 1.2);
  for (const k of [0, 1, 2, 3, 4]) st.motes[k] = mix(st.motes[k] || 0, MOTES[m][k] || 0, dt, 2.2);
  const dim = 1 - .55 * st.dusk; for (let j = 0; j < 3; j++) st.lit[j] = mix(st.lit[j], LIGHT[m][j] * dim, dt, 2.2);
  st.lamps.forEach((l, i) => { const v = i < st.on ? 1 : 0; l[2] += (v * (1 + .9 * Math.exp(-Math.pow((l[2] - .6) * 4, 2))) - l[2]) * (1 - Math.exp(-dt * 3.2)); });
  if (st.mx !== null) { st.px = mix(st.px, (st.mx - .5) * .018, dt, 2); st.ptr = [st.mx, st.my]; }
  if (!quiet) draw();
}
function draw() {
  const z = 1 + st.push * .16, tall = W / H < 1.02, s = (tall ? H * st.tall : Math.max(W / ASP, H)) * z * 1.012, vw = W / s, vh = H / s;
  const V = [Math.min(Math.max(ASP * st.fx - vw * .5 + st.px, 0), ASP - vw), tall ? -st.top / st.tall / z + (z - 1) * .35 : Math.min(Math.max(st.fy - vh * st.fy, 0), 1 - vh), s, s];
  gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.viewport(0, 0, W, H); gl.disable(gl.BLEND); gl.disable(gl.DEPTH_TEST); gl.useProgram(pr.p); gl.bindVertexArray(vao);
  const u = pr.u, A = tx[st.a] || tx[used[0]]; bind(0, A, u.A); bind(1, tx[st.b] || A, u.B); bind(2, aux, u.X);
  gl.uniform2f(u.R, W, H); gl.uniform4fv(u.V, V); gl.uniform1f(u.t, st.t % 3600); gl.uniform1f(u.asp, ASP); gl.uniform1f(u.hor, HOR); gl.uniform1f(u.k, st.k); gl.uniform1f(u.night, st.night); gl.uniform1f(u.wheat, st.wheat);
  gl.uniform1f(u.gust, st.gust); gl.uniform1f(u.dusk, st.dusk); gl.uniform1f(u.awake, st.awake); gl.uniform1f(u.few, 1 / (1 + .055 * st.on)); gl.uniform2fv(u.win, WIN); const l = new Float32Array(90); st.lamps.forEach((q, i) => l.set(q, i * 3)); gl.uniform3fv(u.L, l);
  gl.drawArrays(gl.TRIANGLES, 0, 3);
  gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA); const n = mo.u; gl.useProgram(mo.p);
  gl.uniform2f(n.R, W, H); gl.uniform1f(n.t, st.t % 3600); gl.uniform1f(n.wind, 1); gl.uniform1f(n.hh, H / 900); gl.uniform2fv(n.ptr, st.ptr); gl.uniform3fv(n.lit, st.lit);
  for (const k in st.motes) { const v = st.motes[k]; if (v <= .004) continue; gl.uniform4f(n.T, +k, 1, v, 0); gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, COUNT[k]); }
  gl.disable(gl.BLEND);
}

/* ---------- 大小、快慢 ---------- */
function size() {
  if (!gl) return;
  const cw = innerWidth, ch = innerHeight, d = Math.min(devicePixelRatio || 1, 1.75) * scale, m = Math.min(1, Math.sqrt(2.6e6 / (cw * ch * d * d)));
  W = cv.width = Math.max(1, Math.round(cw * d * m)); H = cv.height = Math.max(1, Math.round(ch * d * m));
  st.narrow = cw / ch < 1.02; st.top = cw / ch < .6 ? .058 : .04; fit(); if (RM.matches) still();
}
/* 竖屏：待办页把树缩到上面，灯看得见，字放在水面上 */
function fit() { st.tallT = st.page === "learn" ? .45 : innerWidth / innerHeight < .6 ? .60 : .66; }
function loop(now) {
  raf = 0; if (!gl || RM.matches) return; raf = requestAnimationFrame(loop);
  if (cover > .9 && ++skip % 4) return;                                    // 被内容盖住大半时少画几帧，省电
  if (now - last < 14) return;                                               // 高刷新率的屏幕不用每次都画
  const real = (now - last) / 1000; last = now; const dt = Math.min(.05, real || .016); frame(dt);
  if (cover <= .9) { if (real > .026 && real < 1) { if (++slow > 50 && scale > .5) { scale *= .82; slow = 0; size(); } } else slow = Math.max(0, slow - 1); }      // 机器带不动就降清晰度
}
function still() { for (let i = 0; i < 150; i++) frame(1 / 30, true); draw(); }               // 减少动态：直接算到停稳，只画一次
const wake = () => { if (RM.matches) still(); };

/* ---------- 对外 ---------- */
let cover = 0;
/* 看第 i 个节气（可以带小数，拖的时候用）。要的那张底图没下好就先等着，画面不断 */
function show(i) {
  S.i = i; const n = Math.round(i) % 24, p = PLATE[n];
  if (st.want !== p) { st.want = p; if (gl) plate(p).then(wake, () => {}); }
  if (opt && opt.onTerm) opt.onTerm(i, n);
}
S.set = i => { play = null; show(i); wake(); };
S.today = () => { play = null; show(S.now.i); wake(); };
S.isToday = () => Math.round(S.i) % 24 === S.now.i && !play;
S.playing = () => !!play;
S.stop = () => { if (play) S.today(); };
/* 一年走一圈，从今天出发、回到今天 */
S.year = (s = 13) => {
  const net = navigator.connection || {}; if (!gl || RM.matches || cover > .2 || net.saveData || /2g|3g/.test(net.effectiveType || "")) return;      // 省流量、网慢时不为了好看多下五张图
  Promise.all(FILE.map((_, p) => plate(p))).then(() => { if (st.page === "home" && cover <= .2 && !tapped) { play = { t: -.8, i: S.now.i, s }; } }, () => {}); };
S.touched = () => { tapped = true; };
S.page = p => { st.page = p; st.view = VIEW[p] || REST; st.fy = p === "learn" ? .40 : .62; fit(); if (p !== "home" && p !== "hub") S.today(); wake(); };
S.lamps = n => { n = Math.max(0, Math.min(LAMPS.length, n | 0)); if (n === st.on) return; if (n > st.on) st.gust = Math.max(st.gust, .5); st.on = n; wake(); };
S.gust = v => { st.gust = v; wake(); };
S.awake = b => { st.awakeT = b ? 1 : 0; wake(); };
S.cover = k => { cover = k; if (play && k > .2) S.today(); };
S.plates = () => used.length;
S.step = (n, dt = 1 / 60) => { for (let i = 0; i < n; i++) frame(dt, i < n - 1); };           // 截图和测试用：不等时钟，直接走 n 帧
S.quality = () => ({ w: W, h: H, scale });
/* 开着过夜：过了零点重算今天是哪个节气 */
S.tick = () => { const n = today(); if (n.i !== S.now.i || n.n !== S.now.n || n.y !== S.now.y) { const at = S.isToday(); S.now = n; if (at) S.today(); return true; } return false; };

function plain() { document.body.classList.add("nogl"); document.body.dataset.tone = FILE[PLATE[S.now.i]]; cv.style.background = `#0A0F24 url("${opt.base}tree_${FILE[PLATE[S.now.i]]}.webp") 50% 50%/cover no-repeat`; }
S.start = async o => {
  opt = Object.assign({ base: "ui/" }, o); cv = o.canvas; const p = PLATE[S.now.i]; st.a = st.b = st.want = p; S.i = S.now.i; document.body.dataset.tone = FILE[p];
  if (opt.onTerm) opt.onTerm(S.i, S.now.i);
  try {
    gl = cv.getContext("webgl2", { alpha: false, antialias: false, powerPreference: "high-performance", preserveDrawingBuffer: !!opt.keep }); if (!gl) throw new Error("没有 WebGL2");
    const ims = [img("tree_aux.png", true), plate(p)]; pr = prog(VS, TREE); mo = prog(MOTE_V, MOTE_F); vao = gl.createVertexArray();
    aux = tex(await ims[0]); await ims[1]; st.view = VIEW[st.page] || REST; size();
    Object.assign(st, { push: st.narrow ? 0 : st.view[0], fx: st.narrow ? .5 : st.view[1], tall: st.tallT, dusk: st.view[2] * (1 - NIGHT[p]), night: NIGHT[p], wheat: p === 1 ? 1 : 0, awake: st.awakeT, lit: LIGHT[p].slice(), motes: { ...MOTES[p] } });
    frame(.001); S.ok = true;
  } catch (e) { gl = null; plain(); if (opt.onReady) opt.onReady(false, e); return; }
  cv.addEventListener("webglcontextlost", e => { e.preventDefault(); gl = null; if (raf) cancelAnimationFrame(raf); raf = 0; plain(); });
  addEventListener("resize", size);
  addEventListener("pointermove", e => { st.mx = e.clientX / innerWidth; st.my = e.clientY / innerHeight; }, { passive: true });
  RM.addEventListener && RM.addEventListener("change", () => { if (RM.matches) still(); else if (!raf) { last = performance.now(); raf = requestAnimationFrame(loop); } });
  if (opt.onReady) opt.onReady(true);
  if (opt.keep) return;
  if (RM.matches) still(); else { last = performance.now(); raf = requestAnimationFrame(loop); }
};
window.Scene = S;
})();
