import { useEffect, useId, useRef } from 'react'

// The EntryStation mark, alive.
//
// The logo is six candlesticks around a hexagon, so the bot is that shape with the
// hexagon grown into a head. Two rules shape everything below.
//
// IT IS ONE BODY. Every limb starts inside the head at a corner of the hexagon and leaves
// it straight, in the head's own coordinates, so a candle cannot come away from its corner
// whatever the body is doing. It used to be a ring swaying around a level head, which slid
// the stems off the corners.
//
// IT MOVES LIKE AN OCTOPUS. A limb is one soft shape with a candle's profile, not a stiff
// candle on a hinge: its heading is worked out along its length, so bends travel from root
// to tip and the tip curls most. Each arm has its own speed and its own idea of where to
// curl, which is what stops six of them looking like a machine. Now and then the whole
// body squeezes and glides, the way one swims, and arms near the pointer reach for it.
//
// IT REACTS. A fixed loop reads as a screensaver however good the loop is, so nothing
// here is on a timeline: a small brain decides when to blink, where to look and how it
// feels, at uneven intervals.
//
// NOTHING IS ALLOWED TO JERK. The owner watched an earlier version twitch and was right:
// every move here eases in and out. So a reaction never sets a position or a speed
// directly, it only changes where a soft spring is heading, and every spring is close to
// critically damped so it arrives without wobbling. Anything sudden added here, an impulse
// or a value that switches on, shows up straight away as a jerk in the arms.
//
// The eyes are chevrons, chosen by the owner, and two upright pills were tried and sent
// back as somebody else's face. They are drawn from coordinates rather than rotated, so an eye keeps its width in every
// expression. MAX_X, MAX_Y and the EYE_ sizes are chosen so that the widest eye, looking
// as far as it can, still sits inside the head. Change them together.
//
// One animation frame drives every bot on the page, and only the ones on screen.
// prefers-reduced-motion gets the rest pose and no movement at all.

const TAU = Math.PI * 2
const ANGLES = [0, 60, 120, 180, 240, 300]
export const AURORA = ['#12d6ff', '#14e8a8', '#ffb01f', '#ff2fa8', '#8b3dff', '#4d3dff']

const HEAD = 1000    // corner radius of the hexagon, and so where every limb is rooted
const ROOT = 880     // where a limb starts: inside the head, so the joint never shows
const NECK = 1250    // where its candle body begins
const REACH = 1100   // that body's resting length
const WICK = 600     // and the wick beyond it, which is what does the curling
const STEM_W = 95    // half-widths
const BODY_W = 370
const CORNER = 170   // the radius on a candle body's corners, as in the logo

const EYE_X = 360
const EYE_Y = -10
const EYE_W = 205
const EYE_H = 250
const EYE_STROKE = 190
const MAX_X = 170    // how far the eyes may travel
const MAX_Y = 130

// Where each corner of the head is, for a limb's angle.
const corner = (deg, r = HEAD) => {
  const a = (deg * Math.PI) / 180
  return [r * Math.sin(a), -r * Math.cos(a)]
}

// The head's outline: the hexagon with its corners rounded. A real outline rather than a
// thick stroke, because the colour layers below are see-through, and a see-through fill
// and stroke double up where they overlap and leave a visible band inside the edge.
const HEAD_OUTLINE = (() => {
  const w = 85
  const f = (n) => n.toFixed(1)
  const [nx, ny] = [(deg) => Math.sin((deg * Math.PI) / 180), (deg) => -Math.cos((deg * Math.PI) / 180)]
  let d = ''
  ANGLES.forEach((deg, i) => {
    const [x, y] = corner(deg)
    const before = deg - 30   // the outward direction of the edge arriving at this corner
    const after = deg + 30    // and of the edge leaving it
    d += `${i ? 'L' : 'M'}${f(x + w * nx(before))} ${f(y + w * ny(before))}`
    d += `A${w} ${w} 0 0 1 ${f(x + w * nx(after))} ${f(y + w * ny(after))}`
  })
  return `${d}Z`
})()
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v))
const rand = (lo, hi) => lo + Math.random() * (hi - lo)

// One eye. `m` is the mood: 1 points up, 0 is flat, -1 points down. `lid` closes it.
// Looking sideways narrows the eye on the side being turned towards, as on a round head.
function chevron(side, { gx = 0, gy = 0, m = 1, lid = 0, lift = 0, skew = 0 } = {}) {
  const w = EYE_W * (1 - side * (gx / MAX_X) * 0.18)
  const h = EYE_H * m * (1 - clamp(lid, 0, 1))
  const cx = side * EYE_X + gx
  const cy = EYE_Y + gy - lift
  const tip = cy - h / 2
  const ends = cy + h / 2
  return `M${(cx - w).toFixed(1)} ${(ends + side * skew).toFixed(1)}`
       + `L${cx.toFixed(1)} ${tip.toFixed(1)}`
       + `L${(cx + w).toFixed(1)} ${(ends - side * skew).toFixed(1)}`
}

// How far a candle body's half-width has got, `d` from either end of it.
const shoulder = (d) => BODY_W - CORNER + Math.sqrt(CORNER * CORNER - (CORNER - d) * (CORNER - d))
const ARC = [0, 8, 30, 70, 120, CORNER]

// One limb, as a single outline. `heading(s)` says which way the limb is pointing at each
// point along it, from 0 at the root to 1 at the tip, in radians off straight out. Walking
// along it and stepping out to each side gives the shape, so a bend anywhere carries
// everything beyond it along, which is what a tentacle does and a hinge does not.
function tentacle(reach, heading) {
  const neck = NECK - ROOT
  const total = neck + reach + WICK
  const left = []
  const right = []
  let x = 0
  let y = -ROOT
  let at = 0
  const station = (dist, half) => {
    const step = dist - at
    const th = heading((at + step / 2) / total)
    const sin = Math.sin(th)
    const cos = Math.cos(th)
    x += sin * step
    y -= cos * step
    at = dist
    left.push([x - cos * half, y - sin * half])
    right.push([x + cos * half, y + sin * half])
  }
  station(0, STEM_W)
  station(neck / 2, STEM_W)
  station(neck - 1, STEM_W)
  ARC.forEach((d) => station(neck + d, shoulder(d)))
  for (let n = 1; n <= 7; n += 1) station(neck + CORNER + ((reach - 2 * CORNER) * n) / 8, BODY_W)
  for (let i = ARC.length - 1; i >= 0; i -= 1) station(neck + reach - ARC[i], shoulder(ARC[i]))
  const tip = neck + reach
  station(tip + 1, STEM_W)
  station(tip + WICK * 0.25, 88)
  station(tip + WICK * 0.5, 78)
  station(tip + WICK * 0.75, 68)
  station(tip + WICK - 60, 60)
  station(tip + WICK - 25, 50)
  station(tip + WICK - 6, 26)
  station(tip + WICK, 0)
  // A smooth line through those points, not straight pieces between them: it is what lets
  // the wick grow out of the body with no joint to see, and keeps a bend from looking cut.
  const pts = left.concat(right.reverse())
  // One decimal: on a big bot a whole unit is enough to make a slow edge shimmer.
  const n = (v) => v.toFixed(1)
  let d = `M${n(pts[0][0])} ${n(pts[0][1])}`
  for (let i = 1; i < pts.length - 1; i += 1) {
    const [px, py] = pts[i]
    const [qx, qy] = pts[i + 1]
    d += `Q${n(px)} ${n(py)} ${n((px + qx) / 2)} ${n((py + qy) / 2)}`
  }
  const end = pts[pts.length - 1]
  return `${d}L${n(end[0])} ${n(end[1])}Z`
}

const REST_LIMB = tentacle(REACH, () => 0)

// What it can feel. Pleased is home: anything else is a short visit that comes back.
const PLEASED = { m: 1, hold: [5, 11] }
const MOODS = [
  { m: 0.16, lift: 80, skew: -26, hold: [2.4, 5], look: true, weight: 2.2 },  // weighing it up
  { m: -0.8, skew: 55, hold: [1.8, 3.2], weight: 1.1 },                       // bearish
  { m: 1.17, hold: [1.4, 2.6], hop: true, weight: 1.6 },                      // delighted
]

// An expression held on purpose, to show which way a read leans, instead of its own moods.
const PINS = { up: { m: 1 }, flat: { m: 0.1 }, down: { m: -0.8, skew: 55 } }

const spring = () => ({ x: 0, v: 0 })

// Small fixed steps, because a stiff spring in one long frame would explode.
function pull(s, target, k, c, dt) {
  const n = Math.max(1, Math.ceil(dt * 120))
  const h = dt / n
  for (let i = 0; i < n; i += 1) {
    s.v += (k * (target - s.x) - c * s.v) * h
    s.x += s.v * h
  }
}

// ── the brain ───────────────────────────────────────────────────────────────────
const bots = new Set()
const pointer = { x: 0, y: 0, at: -100 }
let frame = 0
let last = 0
let scrollKick = 0
const scrollTops = new WeakMap()

function blink(b, t, twice = Math.random() < 0.15) {
  // The second eye is a touch late. Identical eyes are what make a face look printed.
  const late = rand(0.012, 0.03)
  b.shut[0] = [t, t + 0.13]
  b.shut[1] = [t + late, t + late + 0.13]
  b.again = twice ? t + rand(0.34, 0.42) : 0
  b.nextBlink = t + rand(2.6, 7)
}

function glance(b, t) {
  const far = Math.random() < 0.35
  b.fix = { x: rand(-1, 1) * (far ? MAX_X : 80), y: rand(-1, 1) * (far ? MAX_Y : 50) }
  b.nextGlance = t + rand(1.6, 5)
  if (Math.random() < 0.2) blink(b, t, false)  // eyes tend to blink as they move
}

function feel(b, t) {
  if (b.pinned) { b.nextMood = t + 6; return }
  if (b.mood !== PLEASED) {
    b.mood = PLEASED
  } else {
    let pick = rand(0, MOODS.reduce((sum, x) => sum + x.weight, 0))
    b.mood = MOODS.find((x) => (pick -= x.weight) <= 0) || PLEASED
  }
  b.nextMood = t + rand(...b.mood.hold)
  if (b.mood.look) { b.fix = { x: rand(-1, 1) * MAX_X * 0.8, y: -MAX_Y * 0.7 }; b.nextGlance = t + 2 }
  if (b.mood.hop) ripple(b, t, 130)
}

// A lift of the body that travels out through the limbs one after another. It only says
// where the springs should head, for a moment, so it cannot arrive as a kick.
function ripple(b, t, height) {
  b.rippleAt = t
  b.hopUntil = t + 0.42
  b.hopHeight = height
}

function step(b, t, dt) {
  b.phase += dt * (b.busy ? 1.4 : 1)
  const p = b.phase + b.seed

  if (t >= b.nextMood) feel(b, t)
  if (t >= b.nextBlink) blink(b, t)
  if (b.again && t >= b.again) { const a = b.again; b.again = 0; blink(b, a, false) }

  // Now and then it slowly squeezes itself, then glides off the back of it, as one swims.
  if (t >= b.nextPulse) {
    b.squeezeUntil = t + rand(0.8, 1.15)
    b.nextPulse = t + rand(6, 12)
  }
  const squeezing = t < b.squeezeUntil
  if (b.wasSqueezing && !squeezing) { b.hopUntil = t + 0.55; b.hopHeight = 150; b.glide = t }
  b.wasSqueezing = squeezing
  pull(b.pulse, squeezing ? 1 : 0, 12, 7, dt)
  pull(b.lively, t - b.glide < 1.2 ? 1 : 0, 2.5, 3.2, dt)

  // Where to look: at the pointer while it is moving, otherwise wherever it fancies.
  let tx
  let ty
  if (b.track && t - pointer.at < 2.5) {
    const r = b.el.getBoundingClientRect()
    const dx = pointer.x - (r.left + r.width / 2)
    const dy = pointer.y - (r.top + r.height / 2)
    const dist = Math.hypot(dx, dy) || 1
    const k = Math.min(1, dist / Math.max(r.width * 0.9, 240))
    tx = (dx / dist) * k * MAX_X
    ty = (dy / dist) * k * MAX_Y
    b.aim = { x: dx / dist, y: dy / dist, k: Math.min(1, Math.max(r.width, 240) * 1.8 / dist) }
    // Glad when the pointer comes close.
    const near = dist < r.width * 0.36
    if (near && !b.near) { ripple(b, t, 90); blink(b, t, true) }
    b.near = near
  } else {
    b.near = false
    b.aim = null
    if (t >= b.nextGlance) glance(b, t)
    tx = b.fix.x
    ty = b.fix.y
  }
  ty += scrollKick  // the page moved, so it looks where the page went

  pull(b.gx, clamp(tx, -MAX_X, MAX_X), 70, 15, dt)
  pull(b.gy, clamp(ty, -MAX_Y, MAX_Y), 70, 15, dt)
  const feeling = b.pinned || b.mood
  pull(b.m, b.near && !b.pinned ? 1.18 : feeling.m, 40, 12, dt)
  pull(b.skew, feeling.skew || 0, 30, 11, dt)
  pull(b.lift, feeling.lift || 0, 30, 11, dt)
  pull(b.hop, t < b.hopUntil ? -b.hopHeight : 0, 20, 8, dt)

  const gx = clamp(b.gx.x, -MAX_X, MAX_X)
  const gy = clamp(b.gy.x, -MAX_Y, MAX_Y)
  const gxN = gx / MAX_X
  const gyN = gy / MAX_Y
  const skew = clamp(b.skew.x, -70, 70)
  const lift = clamp(b.lift.x, 0, 90)

  // The body follows the eyes slowly, or every glance would jolt all of it.
  pull(b.leanX, gxN, 8, 5.6, dt)
  pull(b.leanY, gyN, 8, 5.6, dt)

  // Looking down lowers the lids a little, as it does on anyone.
  const droop = Math.max(0, gyN) * 0.22
  for (let i = 0; i < 2; i += 1) {
    const [from, to] = b.shut[i]
    pull(b.lid[i], t >= from && t < to ? 1 : 0, 900, 56, dt)
    // A raised brow belongs to one eye only.
    const side = i === 0 ? -1 : 1
    const d = chevron(side, {
      gx, gy, m: clamp(b.m.x, -1, 1.2), lid: b.lid[i].x + droop, skew,
      lift: side === b.browSide ? lift : lift * 0.15,
    })
    b.eyes[i].setAttribute('d', d)
  }

  // The body: one breath for the head and every limb, and a wave passing around them.
  const breath = Math.sin(p * 1.05)
  const stretch = clamp(b.hop.v * 0.00004, -0.025, 0.025)
  const sy = (1 + breath * 0.012) * (1 - stretch) * (1 - b.pulse.x * 0.03)
  const sx = (1 + breath * 0.012) * (1 + stretch) * (1 + b.pulse.x * 0.02)
  const bob = Math.sin(p * 0.8) * 50 + b.hop.x
  b.body.setAttribute('transform',
    `translate(0 ${bob.toFixed(1)}) rotate(${(b.leanX.x * 4).toFixed(2)}) scale(${sx.toFixed(4)} ${sy.toFixed(4)})`)

  // After a squeeze the arms are livelier for a moment, then settle back to drifting.
  const lively = 1 + b.lively.x * 0.45

  for (let i = 0; i < b.limbs.length; i += 1) {
    const rad = (ANGLES[i] * Math.PI) / 180
    const dirX = Math.sin(rad)
    const dirY = -Math.cos(rad)
    const sideX = Math.cos(rad)
    const sideY = Math.sin(rad)

    // Arms facing the pointer stretch towards it and bend its way.
    const facing = b.aim ? Math.max(0, dirX * b.aim.x + dirY * b.aim.y) : 0
    const want = b.aim ? facing * facing * b.aim.k : 0
    pull(b.reachFor[i], want, 12, 7, dt)
    pull(b.bendFor[i], b.aim ? want * (sideX * b.aim.x + sideY * b.aim.y) : 0, 12, 7, dt)

    // Limbs trail a little away from where the eyes go, which makes the head seem to turn.
    const lean = -(sideX * b.leanX.x + sideY * b.leanY.x) * 0.05

    // A ripple reaches each arm a little after the one before it.
    const age = t - b.rippleAt - i * 0.07
    pull(b.kicks[i], age > 0 && age < 0.5 ? 1 : 0, 11, 6, dt)
    const kick = b.kicks[i].x

    // The arm being talked about reaches out.
    pull(b.reachOut[i], b.focus === i ? 1 : 0, 9, 6, dt)

    // An arm of its own: its own speed, its own swell, its own slow idea of where to curl.
    const speed = 1.15 + Math.sin(i * 2.1) * 0.2
    const travel = p * speed + i * 1.37
    const swell = (0.46 + Math.sin(p * 0.41 + i * 1.7) * 0.2) * lively
    const curl = Math.sin(p * 0.23 + i * 2.4) * 0.62
    const squeeze = b.pulse.x
    const toward = b.bendFor[i].x

    const reach = REACH + breath * 45 + Math.sin(p * 0.62 + i * 1.9) * 110
      + Math.sin(p * 1.1 + i * 2.7) * 35 + kick * 110 - squeeze * 150 + b.reachFor[i].x * 200 + b.reachOut[i].x * 260

    // Zero at the root, so the limb always leaves its corner straight, growing towards the
    // tip. The wave runs root to tip because `travel` is taken away from the position.
    const heading = (u) => {
      const grow = u ** 1.25
      return lean * Math.min(1, u * 3)
        + swell * grow * Math.sin(TAU * 1.15 * u - travel)
        + curl * u * u
        + squeeze * 0.35 * u
        + toward * 1.0 * u
        + kick * Math.sin(p * 3 - u * 5 + i) * 0.35 * u
    }
    b.limbs[i].setAttribute('d', tentacle(reach, heading))
  }
}

function tick(now) {
  const t = now / 1000
  const dt = Math.min(t - last, 1 / 20) || 1 / 60
  last = t
  scrollKick *= Math.exp(-dt * 3.5)
  let any = false
  bots.forEach((b) => {
    if (!b.visible) return
    any = true
    step(b, t, dt)
  })
  frame = any ? requestAnimationFrame(tick) : 0
}

function wake() {
  if (frame) return
  last = performance.now() / 1000
  frame = requestAnimationFrame(tick)
}

const onPointer = (e) => {
  pointer.x = e.clientX
  pointer.y = e.clientY
  pointer.at = performance.now() / 1000
}

function onScroll(e) {
  const el = e.target
  if (!el || el.scrollTop === undefined) return
  const before = scrollTops.get(el)
  scrollTops.set(el, el.scrollTop)
  if (before !== undefined) scrollKick = clamp(scrollKick + (el.scrollTop - before) * 0.4, -MAX_Y, MAX_Y)
}

function listen(on) {
  const act = on ? 'addEventListener' : 'removeEventListener'
  window[act]('pointermove', onPointer, { passive: true })
  window[act]('pointerdown', onPointer, { passive: true })
  window[act]('scroll', onScroll, { passive: true, capture: true })
}

function join(el, { track, busy }) {
  const now = performance.now() / 1000
  const b = {
    el, track, busy,
    body: el.querySelector('.bot-org'),
    limbs: [...el.querySelectorAll('.bot-limb')],
    eyes: [...el.querySelectorAll('.bot-eye')],
    visible: false,
    // Bots side by side should not move as one. The one you are looking at starts level.
    phase: 0,
    seed: track ? 0 : rand(0, TAU),
    browSide: Math.random() < 0.5 ? -1 : 1,
    gx: spring(), gy: spring(), m: { x: 1, v: 0 }, skew: spring(), lift: spring(),
    leanX: spring(), leanY: spring(), hop: spring(), pulse: spring(), lively: spring(),
    lid: [spring(), spring()],
    reachFor: ANGLES.map(spring), bendFor: ANGLES.map(spring), kicks: ANGLES.map(spring),
    reachOut: ANGLES.map(spring), pinned: null, focus: null,
    aim: null, glide: -100, squeezeUntil: 0, wasSqueezing: false, hopUntil: 0, hopHeight: 0,
    shut: [[-1, -1], [-1, -1]],
    again: 0, rippleAt: -100, near: false,
    mood: PLEASED,
    fix: { x: 0, y: 0 },
    nextMood: now + rand(6, track ? 11 : 16),
    nextBlink: now + rand(1, 4),
    nextGlance: now + rand(0.8, 2.4),
    nextPulse: now + rand(track ? 3 : 2, 9),
  }
  if (!bots.size) listen(true)
  bots.add(b)
  return b
}

// `color` makes a one-hue bot, `mono` takes the surrounding ink, and neither gives the
// full colours, which is the one reserved for Hexapus. `headOnly` leaves the limbs off
// and fills the space with the face, for places too small to carry them. `mood` holds an
// expression ('up', 'flat', 'down'), and `focus` picks one arm to reach out while the others dim.
export default function EntryBot({ size, color, mono, track, busy, headOnly, mood, focus, label, className = '' }) {
  const ref = useRef(null)
  const brain = useRef(null)
  const gradient = useId().replace(/:/g, '')

  useEffect(() => {
    const el = ref.current
    if (!el || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return undefined
    const b = join(el, { track, busy })
    brain.current = b
    b.pinned = PINS[mood] || null
    b.focus = focus ?? null
    const io = new IntersectionObserver(([e]) => {
      b.visible = e.isIntersecting
      if (b.visible) wake()
    })
    io.observe(el)
    // Press it and it jumps, shuts its eyes and is delighted about it.
    const boop = () => {
      const t = performance.now() / 1000
      ripple(b, t, 320)
      blink(b, t, true)
      b.mood = MOODS[2]
      b.nextMood = t + 2.2
    }
    if (track) el.addEventListener('pointerdown', boop)
    return () => {
      io.disconnect()
      if (track) el.removeEventListener('pointerdown', boop)
      bots.delete(b)
      brain.current = null
      if (!bots.size) listen(false)
    }
  // `busy` is NOT a reason to start over. In chat it flips the moment a reply
  // finishes, and a fresh brain starts from rest, which snapped the face. It is
  // handed to the running brain below instead, like mood and focus.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [track])

  useEffect(() => {
    if (!brain.current) return
    brain.current.pinned = PINS[mood] || null
    brain.current.focus = focus ?? null
    brain.current.busy = !!busy
  }, [mood, focus, busy])

  const full = !color && !mono
  const head = mono ? 'currentColor' : color || `url(#${gradient})`
  const limb = (i) => (mono ? 'currentColor' : color || AURORA[i])
  const eye = mono ? 'var(--bot-eye, var(--bg-primary))' : '#fff'

  // What is drawn here is the rest pose, and all that reduced motion ever sees.
  return (
    <svg ref={ref} viewBox={headOnly ? '-1120 -1120 2240 2240' : '-3050 -3050 6100 6100'} width={size} height={size}
         className={'bot' + (track ? ' bot--track' : '') + (className ? ` ${className}` : '')}
         role={label ? 'img' : undefined} aria-label={label} aria-hidden={label ? undefined : true}>
      {full && (
        <defs>
          <linearGradient id={gradient} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" stopColor="#12a8ff" />
            <stop offset="0.45" stopColor="#0e00ff" />
            <stop offset="1" stopColor="#d51fff" />
          </linearGradient>
          {/* Each corner of the head fades into the colour of the limb rooted there, so limb
              and head are one piece. It reaches exactly as far as the next corner and the
              centre, so a corner is that limb's pure colour and the middle stays blue behind
              the eyes. In the head's own coordinates, so it moves with the body. */}
          {AURORA.map((c, i) => {
            const [cx, cy] = corner(ANGLES[i])
            return (
              <radialGradient key={c} id={`${gradient}c${i}`} gradientUnits="userSpaceOnUse"
                              cx={cx} cy={cy} r={HEAD}>
                <stop offset="0.14" stopColor={c} />
                <stop offset="0.5" stopColor={c} stopOpacity="0.5" />
                <stop offset="0.74" stopColor={c} stopOpacity="0.12" />
                <stop offset="1" stopColor={c} stopOpacity="0" />
              </radialGradient>
            )
          })}
        </defs>
      )}
      <g className="bot-org">
        {!headOnly && ANGLES.map((deg, i) => (
          <g key={deg} transform={`rotate(${deg})`} fill={limb(i)}
             className={'bot-arm' + (focus != null && focus !== i ? ' is-dim' : '')}>
            <path className="bot-limb" d={REST_LIMB} />
          </g>
        ))}
        <path className="bot-head" d={HEAD_OUTLINE} fill={head} />
        {full && AURORA.map((c, i) => <path key={c} d={HEAD_OUTLINE} fill={`url(#${gradient}c${i})`} />)}
        <g fill="none" stroke={eye} strokeWidth={EYE_STROKE} strokeLinecap="round" strokeLinejoin="round">
          <path className="bot-eye" d={chevron(-1, PINS[mood])} />
          <path className="bot-eye" d={chevron(1, PINS[mood])} />
        </g>
      </g>
    </svg>
  )
}
