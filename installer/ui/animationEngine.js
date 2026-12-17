/**
 * AUTO-MAS standalone installer Canvas 2D animation engine.
 *
 * Stars Suzuran Xueji assembling the AUTO-MAS logo (blue outline -> golden frame -> mascot),
 * with the "gate" (gate-die.webp) fast-progress portal Easter egg and a dedicated
 * `incremental` mode that reuses the brisk fast-progress rhythm for future delta updates.
 */

const STAGE_W = 540
const STAGE_H = 216
const GROUND_Y = 196
const LOGO_CX = 286
const LOGO_CY = 96
const LOGO_SIZE = 148
const X_START = 144
const X_LEFT = 186
const X_RIGHT = 386

// Full-mode milestones: 0% walk -> 10% Action 1 -> 50% Action 2 -> 85% Action 3 -> 100% Done
const M1_PROGRESS = 10
const M2_PROGRESS = 50
const M3_PROGRESS = 85
const SKIP_M2_AFTER_A1_PROGRESS = 35
const SKIP_M2_DURING_WALK_PROGRESS = 58
// Incremental-mode milestone: enter Action 3 briskly right after Action 1 + gate portal flourish
const INCREMENTAL_M3_PROGRESS = 35

const MAX_WALK_SPEED = STAGE_W * 0.08
const MAX_WALK_ACCEL = 95
const PORTAL_TRIGGER_DIST = 36
const PORTAL_DURATION = 0.96
const TELEPORT_DURATION = 0.62
const TURN_DURATION = 0.14
const POSE_SETTLE_DURATION = 0.1
const SHEET_FPS = 20

const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v))
const lerp = (a, b, t) => a + (b - a) * clamp(t, 0, 1)
const easeOutCubic = t => 1 - Math.pow(1 - clamp(t, 0, 1), 3)
const smoothstep = t => {
  const c = clamp(t, 0, 1)
  return c * c * (3 - 2 * c)
}

const loadImage = src =>
  new Promise((resolve, reject) => {
    const img = new Image()
    img.onload = () => resolve(img)
    img.onerror = reject
    img.src = src
  })

let cachedAssetsPromise = null

export function loadAnimationAssets(basePath = './assets') {
  if (!cachedAssetsPromise) {
    const p = name => `${basePath}/${name}`
    cachedAssetsPromise = Promise.all([
      fetch(p('manifest.json')).then(r => {
        if (!r.ok) throw new Error(`Failed to load manifest.json (${r.status})`)
        return r.json()
      }),
      loadImage(p('xueji-move.webp')),
      loadImage(p('xueji-attack.webp')),
      loadImage(p('xueji-skill2.webp')),
      loadImage(p('xueji-s3b.webp')),
      loadImage(p('xueji-s3l.webp')),
      loadImage(p('xueji-s3e.webp')),
      loadImage(p('gate-die.webp')),
      loadImage(p('logo-outline.webp')),
      loadImage(p('logo-frame.webp')),
      loadImage(p('logo-mascot.webp')),
    ]).then(([manifest, move, attack, skill2, s3b, s3l, s3e, gateDie, outline, frame, mascot]) => ({
      manifest,
      sheets: { move, attack, skill2, s3b, s3l, s3e },
      gateDie,
      outline,
      frame,
      mascot,
    }))
  }
  return cachedAssetsPromise
}

export class UpdateInstallAnimationEngine {
  constructor() {
    this.assets = null
    this.offscreen = document.createElement('canvas')
    this.offscreen.width = LOGO_SIZE * 2
    this.offscreen.height = LOGO_SIZE * 2
    const ctx = this.offscreen.getContext('2d')
    if (!ctx) throw new Error('Failed to create offscreen 2D context')
    this.offCtx = ctx

    this.targetProgress = 0
    this.smoothProgress = 0
    this.status = 'downloading'
    /** @type {'full' | 'incremental'} */
    this.installMode = 'full'

    this.reset()
  }

  setAssets(assets) {
    this.assets = assets
  }

  /**
   * Switch between full installation rhythm and fast incremental-update rhythm.
   * @param {'full' | 'incremental'} mode
   */
  setInstallMode(mode) {
    this.installMode = mode === 'incremental' ? 'incremental' : 'full'
  }

  isCompleted() {
    return this.completed
  }

  reset() {
    this.smoothProgress = 0
    this.phase = 0
    this.skippedAction2 = false
    this.actionElapsed = 0
    this.idleAge = 0
    this.walkStartProgress = 0
    this.s3LoopFrame = 0
    this.s3LoopPlayedOnce = false
    this.s3EndElapsed = -1
    this.teleport = null
    this.portals = []
    this.charAlpha = 1
    this.charX = X_START
    this.charVx = 0
    this.walkPhase = 0
    this.lastStepHalf = -1
    this.facingLeft = false
    this.prevFacingLeft = false
    this.turnProgress = 1
    this.turnFromSheet = 'move'
    this.turnFromFrame = 0
    this.curSheet = 'move'
    this.curFrame = 0
    this.poseSettle = 1
    this.outlineReveal = 0
    this.frameReveal = 0
    this.mascotOpacity = 0
    this.completed = false
    this.completeAge = 0
    this.m1BeamDone = false
    this.m2BeamDone = false
    this.m2FinishBurstDone = false
    this.incrementalPortalSpawned = false
    this.s3SparkTimer = 0
    this.idleSparkTimer = 0
    this.particles = []
  }

  updateInputs(progress, status, installMode) {
    if (installMode === 'full' || installMode === 'incremental') {
      this.installMode = installMode
    }
    const clamped = clamp(Number.isFinite(progress) ? progress : 0, 0, 100)
    if (
      clamped < this.targetProgress - 15 ||
      (clamped === 0 && this.targetProgress > 0) ||
      status === 'idle'
    ) {
      this.reset()
    }
    this.targetProgress = status === 'completed' ? 100 : clamped
    this.status = status
  }

  switchSheet(next, nextFrame = 0) {
    if (this.curSheet !== next) {
      const crossingMoveBoundary = this.curSheet === 'move' || next === 'move'
      if (this.turnProgress < 0.5) {
        this.turnFromSheet = this.curSheet
        this.turnFromFrame = this.curFrame
      }
      this.curSheet = next
      this.curFrame = nextFrame
      if (crossingMoveBoundary && this.turnProgress >= 1) {
        this.poseSettle = 0
      }
    }
  }

  setFacing(left) {
    if (this.facingLeft !== left) {
      this.prevFacingLeft = this.facingLeft
      this.facingLeft = left
      this.turnFromSheet = this.curSheet
      this.turnFromFrame = this.curFrame
      this.turnProgress = 0
    }
  }

  enterActionPhase(targetPhase) {
    this.charVx = 0
    this.charAlpha = 1
    this.actionElapsed = 0
    this.phase = targetPhase

    if (targetPhase === 1) {
      this.m1BeamDone = false
      this.setFacing(false)
      this.switchSheet('attack', 0)
    } else if (targetPhase === 3) {
      this.m2BeamDone = false
      this.m2FinishBurstDone = false
      this.setFacing(true)
      this.switchSheet('skill2', 0)
    } else {
      this.s3LoopFrame = 0
      this.s3LoopPlayedOnce = false
      this.s3EndElapsed = -1
      this.setFacing(false)
      this.switchSheet('s3b', 0)
    }
  }

  startPortalTeleport(toX, targetPhase) {
    if (Math.abs(this.charX - toX) <= PORTAL_TRIGGER_DIST) {
      this.enterActionPhase(targetPhase)
      return
    }
    this.charVx = 0
    this.portals.push({ x: this.charX, elapsed: 0, duration: PORTAL_DURATION })
    this.teleport = {
      fromX: this.charX,
      toX,
      targetPhase,
      targetFacingLeft: targetPhase === 3,
      elapsed: 0,
      duration: TELEPORT_DURATION,
      swapped: false,
      arrivalSpawned: false,
    }
  }

  stepPortalTeleport(dt) {
    const tp = this.teleport
    if (!tp) return
    tp.elapsed += dt
    const t = clamp(tp.elapsed / tp.duration, 0, 1)

    if (t < 0.22) {
      this.charAlpha = 1
    } else if (t < 0.46) {
      this.charAlpha = 1 - smoothstep((t - 0.22) / 0.24)
    } else {
      if (!tp.arrivalSpawned) {
        tp.arrivalSpawned = true
        this.portals.push({ x: tp.toX, elapsed: 0.14, duration: PORTAL_DURATION })
      }
      if (!tp.swapped) {
        tp.swapped = true
        this.charX = tp.toX
        this.facingLeft = tp.targetFacingLeft
        this.turnProgress = 1
      }
      this.charAlpha = smoothstep((t - 0.5) / 0.35)
    }

    if (t >= 1) {
      const nextPhase = tp.targetPhase
      this.teleport = null
      this.charAlpha = 1
      this.enterActionPhase(nextPhase)
    }
  }

  spawnBurst(x, y, level) {
    if (level === 'grand') {
      this.particles.push(
        {
          x,
          y,
          vx: 0,
          vy: 0,
          life: 0.9,
          maxLife: 0.9,
          kind: 'ring',
          size: 48,
          color: '#ffd64e',
          gravity: 0,
          rot: 0,
          vrot: 0,
        },
        {
          x,
          y,
          vx: 0,
          vy: 0,
          life: 1.0,
          maxLife: 1.0,
          kind: 'ring',
          size: 64,
          color: '#76d0ff',
          gravity: 0,
          rot: 0,
          vrot: 0,
        }
      )
    } else {
      this.particles.push({
        x,
        y,
        vx: 0,
        vy: 0,
        life: 0.65,
        maxLife: 0.65,
        kind: 'ring',
        size: 34,
        color: level === 'outline' ? '#70c0ff' : '#ffd456',
        gravity: 0,
        rot: 0,
        vrot: 0,
      })
    }

    const nStars = level === 'grand' ? 16 : 8
    const nPetals = level === 'grand' ? 10 : 5
    const starColors =
      level === 'outline'
        ? ['#76ceff', '#b0e8ff', '#fff2a8']
        : ['#ffe05c', '#fff8b8', '#76d2ff', '#ffc480']

    for (let i = 0; i < nStars; i++) {
      const ang = Math.random() * Math.PI * 2
      const spd = 40 + Math.random() * (level === 'grand' ? 110 : 75)
      const life = 0.65 + Math.random() * 0.45
      this.particles.push({
        x: x + (Math.random() - 0.5) * 14,
        y: y + (Math.random() - 0.5) * 14,
        vx: Math.cos(ang) * spd,
        vy: Math.sin(ang) * spd - 14,
        life,
        maxLife: life,
        kind: 'star',
        size: 6 + Math.random() * (level === 'grand' ? 5 : 3.5),
        color: starColors[i % starColors.length],
        gravity: 42,
        rot: Math.random() * 360,
        vrot: (Math.random() - 0.5) * 160,
      })
    }

    const petalColors = ['#ffb8c6', '#ffced8', '#ffa2b6']
    for (let i = 0; i < nPetals; i++) {
      const ang = -Math.PI + Math.random() * (Math.PI * 1.15)
      const spd = 30 + Math.random() * (level === 'grand' ? 75 : 55)
      const life = 0.9 + Math.random() * 0.55
      this.particles.push({
        x: x + (Math.random() - 0.5) * 18,
        y: y + (Math.random() - 0.5) * 14,
        vx: Math.cos(ang) * spd,
        vy: Math.sin(ang) * spd - 10,
        life,
        maxLife: life,
        kind: 'petal',
        size: 4.5 + Math.random() * 2.5,
        color: petalColors[i % petalColors.length],
        gravity: 52,
        rot: Math.random() * 360,
        vrot: (Math.random() - 0.5) * 260,
      })
    }
  }

  stepWalk(targetX, dt, facingLeft, speedMultiplier = 1) {
    if (!this.assets) return
    const moveFrames = this.assets.manifest.sheets.move.frames
    this.setFacing(facingLeft)
    this.switchSheet('move', Math.floor(this.walkPhase) % moveFrames)

    const prevX = this.charX
    const dist = targetX - this.charX
    const maxSpeed = MAX_WALK_SPEED * speedMultiplier
    const desiredVx = clamp(dist * 6.0 * speedMultiplier, -maxSpeed, maxSpeed)
    const maxDv = MAX_WALK_ACCEL * speedMultiplier * dt
    this.charVx += clamp(desiredVx - this.charVx, -maxDv, maxDv)
    const stepDx = this.charVx * dt
    if (
      Math.abs(dist) < 0.35 ||
      (Math.sign(stepDx) === Math.sign(dist) && Math.abs(stepDx) >= Math.abs(dist))
    ) {
      this.charX = targetX
      this.charVx = 0
    } else {
      this.charX += stepDx
    }

    const dx = this.charX - prevX
    const absDx = Math.abs(dx)
    if (absDx > 0.02) {
      this.walkPhase += Math.max(dt * 7, absDx * 0.48)
      const curHalf = Math.floor(this.walkPhase / 10)
      if (curHalf !== this.lastStepHalf && absDx > 0.28) {
        this.lastStepHalf = curHalf
        const dir = facingLeft ? -1 : 1
        this.particles.push({
          x: this.charX - dir * 16,
          y: GROUND_Y - 5,
          vx: -dir * (14 + Math.random() * 12),
          vy: -(10 + Math.random() * 8),
          life: 0.42,
          maxLife: 0.42,
          kind: 'dust',
          size: 3.5 + Math.random() * 1.8,
          color: '#cbd5e1',
          gravity: -16,
          rot: 0,
          vrot: 0,
        })
      }
    }
    this.curFrame = Math.floor(this.walkPhase) % moveFrames
  }

  step(dtSec) {
    if (!this.assets) return
    const manifest = this.assets.manifest
    const dt = clamp(dtSec, 0.001, 0.06)
    const isIncremental = this.installMode === 'incremental'

    this.idleAge += dt
    if (this.poseSettle < 1) {
      this.poseSettle = Math.min(1, this.poseSettle + dt / POSE_SETTLE_DURATION)
    }
    this.turnProgress = Math.min(1, this.turnProgress + dt / TURN_DURATION)

    this.smoothProgress += (this.targetProgress - this.smoothProgress) * (1 - Math.exp(-8.5 * dt))
    if (this.targetProgress >= 99.9 && 100 - this.smoothProgress < 0.2) {
      this.smoothProgress = 100
    }
    const rawP = this.targetProgress
    const p = this.smoothProgress

    const alivePortals = []
    for (const portal of this.portals) {
      portal.elapsed += dt
      if (portal.elapsed < portal.duration) {
        alivePortals.push(portal)
      }
    }
    this.portals = alivePortals

    const autoCoverThreshold = isIncremental ? M1_PROGRESS : M2_PROGRESS
    const shouldAutoCoverFrame =
      rawP >= autoCoverThreshold &&
      (isIncremental
        ? this.phase >= 4 || this.skippedAction2
        : this.phase === 1 ||
          this.skippedAction2 ||
          this.phase >= 4 ||
          (this.frameReveal > 0 && this.phase !== 3))
    if (shouldAutoCoverFrame && this.frameReveal < 1) {
      if (this.outlineReveal < 1 && this.phase >= 1) {
        this.outlineReveal = Math.min(1, this.outlineReveal + dt / 0.25)
      }
      this.frameReveal = Math.min(1, this.frameReveal + dt / (isIncremental ? 0.34 : 0.45))
    }

    if (this.teleport) {
      this.stepPortalTeleport(dt)
    } else if (this.phase === 0) {
      const m1Target = isIncremental ? 6 : M1_PROGRESS
      const u = rawP >= m1Target ? 1 : clamp(p / m1Target, 0, 1)
      const tx = lerp(X_START, X_LEFT, u)
      this.stepWalk(tx, dt, false, isIncremental ? 1.35 : 1)

      if (rawP >= m1Target && Math.abs(this.charX - X_LEFT) <= 3) {
        this.enterActionPhase(1)
      }
    } else if (this.phase === 1) {
      this.setFacing(false)
      this.charX = lerp(this.charX, X_LEFT, 1 - Math.exp(-12 * dt))
      this.actionElapsed += dt
      const fIdx = Math.floor(this.actionElapsed * SHEET_FPS)
      const total = manifest.sheets.attack.frames
      this.curFrame = Math.min(total - 1, fIdx)

      if (fIdx >= 8 && !this.m1BeamDone) {
        this.m1BeamDone = true
        this.spawnBurst(LOGO_CX - 26, LOGO_CY, 'outline')
      }
      if (fIdx >= 8) {
        this.outlineReveal = Math.max(
          this.outlineReveal,
          easeOutCubic((this.actionElapsed - 8 / SHEET_FPS) / 0.36)
        )
      }
      if (fIdx >= total) {
        this.outlineReveal = 1
        this.actionElapsed = 0
        this.charVx = 0
        this.walkPhase = 0
        if (isIncremental) {
          // Incremental fast-mode: skip Stage 2 walk, open the "gate" flourish, and gild straight into Action 3!
          this.skippedAction2 = true
          if (!this.incrementalPortalSpawned) {
            this.incrementalPortalSpawned = true
            this.portals.push({ x: X_LEFT, elapsed: 0, duration: PORTAL_DURATION })
            this.spawnBurst(LOGO_CX, LOGO_CY, 'medium')
          }
          if (rawP >= INCREMENTAL_M3_PROGRESS) {
            this.enterActionPhase(5)
          } else {
            this.phase = 4
            this.setFacing(false)
            this.curFrame = total - 1
          }
        } else if (rawP >= M3_PROGRESS) {
          this.skippedAction2 = true
          this.enterActionPhase(5)
        } else if (rawP >= SKIP_M2_AFTER_A1_PROGRESS) {
          this.skippedAction2 = true
          this.phase = 4
          this.setFacing(false)
          this.curFrame = total - 1
        } else {
          this.skippedAction2 = false
          this.phase = 2
          this.walkStartProgress = Math.min(p, M2_PROGRESS - 4)
        }
      }
    } else if (this.phase === 2) {
      if (rawP >= SKIP_M2_DURING_WALK_PROGRESS) {
        if (rawP >= M3_PROGRESS) {
          if (Math.abs(this.charX - X_LEFT) <= PORTAL_TRIGGER_DIST) {
            this.skippedAction2 = false
            this.phase = 4
            this.stepWalk(X_LEFT, dt, true)
            if (Math.abs(this.charX - X_LEFT) <= 3) this.enterActionPhase(5)
          } else {
            this.skippedAction2 = true
            this.startPortalTeleport(X_LEFT, 5)
          }
        } else {
          this.skippedAction2 = false
          this.phase = 4
          this.walkStartProgress = Math.min(p, M3_PROGRESS - 4)
        }
      } else if (rawP >= M2_PROGRESS) {
        const distRight = Math.abs(this.charX - X_RIGHT)
        if (distRight <= 3) {
          this.enterActionPhase(3)
        } else if (distRight <= PORTAL_TRIGGER_DIST) {
          this.stepWalk(X_RIGHT, dt, false)
        } else {
          this.startPortalTeleport(X_RIGHT, 3)
        }
      } else {
        const span = Math.max(1, M2_PROGRESS - this.walkStartProgress)
        const u = clamp((p - this.walkStartProgress) / span, 0, 1)
        const tx = lerp(X_LEFT, X_RIGHT, u)
        this.stepWalk(tx, dt, false)
      }
    } else if (this.phase === 3) {
      this.setFacing(true)
      this.charX = lerp(this.charX, X_RIGHT, 1 - Math.exp(-12 * dt))
      this.actionElapsed += dt
      const fIdx = Math.floor(this.actionElapsed * SHEET_FPS)
      const total = manifest.sheets.skill2.frames
      this.curFrame = Math.min(total - 1, fIdx)

      if (fIdx >= 14 && !this.m2BeamDone) {
        this.m2BeamDone = true
        this.spawnBurst(LOGO_CX + 26, LOGO_CY, 'medium')
      }
      if (fIdx >= 14) {
        this.frameReveal = Math.max(
          this.frameReveal,
          smoothstep((this.actionElapsed - 14 / SHEET_FPS) / 0.42)
        )
      }
      if (this.frameReveal >= 0.99 && !this.m2FinishBurstDone) {
        this.m2FinishBurstDone = true
        this.spawnBurst(LOGO_CX, LOGO_CY, 'medium')
      }
      if (fIdx >= total) {
        this.frameReveal = 1
        this.actionElapsed = 0
        this.charVx = 0
        this.walkPhase = 0
        if (rawP >= M3_PROGRESS) {
          this.startPortalTeleport(X_LEFT, 5)
        } else {
          this.phase = 4
          this.walkStartProgress = Math.min(p, M3_PROGRESS - 4)
        }
      }
    } else if (this.phase === 4) {
      const m3Target = isIncremental ? INCREMENTAL_M3_PROGRESS : M3_PROGRESS
      if (this.skippedAction2) {
        this.charX = lerp(this.charX, X_LEFT, 1 - Math.exp(-10 * dt))
        this.charVx = 0
        this.setFacing(false)
        this.curFrame = manifest.sheets.attack.frames - 1
        if (rawP >= m3Target) {
          this.enterActionPhase(5)
        }
      } else if (rawP >= m3Target) {
        const distLeft = Math.abs(this.charX - X_LEFT)
        if (distLeft <= 3) {
          this.enterActionPhase(5)
        } else if (distLeft <= PORTAL_TRIGGER_DIST) {
          this.stepWalk(X_LEFT, dt, true)
        } else {
          this.startPortalTeleport(X_LEFT, 5)
        }
      } else {
        const span = Math.max(1, m3Target - this.walkStartProgress)
        const u = clamp((p - this.walkStartProgress) / span, 0, 1)
        const tx = lerp(X_RIGHT, X_LEFT, u)
        this.stepWalk(tx, dt, true)
      }
    } else if (this.phase === 5) {
      this.setFacing(false)
      this.charX = lerp(this.charX, X_LEFT, 1 - Math.exp(-12 * dt))
      this.actionElapsed += dt
      const fTotal = this.actionElapsed * SHEET_FPS
      const nB = manifest.sheets.s3b.frames
      const nL = manifest.sheets.s3l.frames
      const nE = manifest.sheets.s3e.frames

      if (fTotal < nB) {
        this.switchSheet('s3b', Math.floor(fTotal))
        this.curFrame = Math.floor(fTotal)
      } else if (this.s3EndElapsed < 0) {
        const mascotFadeDuration = isIncremental ? 0.85 : 1.45
        this.mascotOpacity = Math.min(1, this.mascotOpacity + dt / mascotFadeDuration)

        this.s3SparkTimer += dt
        if (this.s3SparkTimer > 0.28) {
          this.s3SparkTimer = 0
          this.particles.push({
            x: LOGO_CX + (Math.random() - 0.5) * 84,
            y: LOGO_CY + (Math.random() - 0.5) * 68,
            vx: (Math.random() - 0.5) * 14,
            vy: -(22 + Math.random() * 18),
            life: 0.7,
            maxLife: 0.7,
            kind: 'star',
            size: 5 + Math.random() * 3,
            color: Math.random() > 0.4 ? '#ffea80' : '#9cdeff',
            gravity: -10,
            rot: 0,
            vrot: 150,
          })
        }

        this.s3LoopFrame += dt * SHEET_FPS
        const wrappedCycle = this.s3LoopFrame >= nL
        if (wrappedCycle) {
          this.s3LoopPlayedOnce = true
          this.s3LoopFrame %= nL
        }

        const readyToFinish =
          wrappedCycle &&
          (rawP >= 99.9 || this.status === 'completed') &&
          this.mascotOpacity >= 0.98 &&
          this.s3LoopPlayedOnce

        if (readyToFinish) {
          this.s3EndElapsed = 0
          this.mascotOpacity = 1
          this.switchSheet('s3e', 0)
          this.curFrame = 0
        } else {
          const loopIdx = Math.floor(this.s3LoopFrame) % nL
          this.switchSheet('s3l', loopIdx)
          this.curFrame = loopIdx
        }
      } else {
        this.mascotOpacity = 1
        this.s3EndElapsed += dt
        const endIdx = Math.floor(this.s3EndElapsed * SHEET_FPS)
        this.switchSheet('s3e', Math.min(nE - 1, endIdx))
        this.curFrame = Math.min(nE - 1, endIdx)
        if (endIdx >= nE) {
          this.phase = 6
          this.completed = true
          this.completeAge = 0
          this.mascotOpacity = 1
          this.frameReveal = 1
          this.outlineReveal = 1
          this.switchSheet('attack', manifest.sheets.attack.frames - 1)
          this.spawnBurst(LOGO_CX, LOGO_CY, 'grand')
          this.particles.push({
            x: this.charX + 28,
            y: GROUND_Y - 118,
            vx: 14,
            vy: -44,
            life: 1.25,
            maxLife: 1.25,
            kind: 'heart',
            size: 11,
            color: '#ff7294',
            gravity: -8,
            rot: 0,
            vrot: 0,
          })
        }
      }
    } else if (this.phase === 6) {
      this.completeAge += dt
      this.curFrame = manifest.sheets.attack.frames - 1
      this.idleSparkTimer += dt
      if (this.idleSparkTimer > 0.45) {
        this.idleSparkTimer = 0
        this.particles.push({
          x: LOGO_CX + (Math.random() - 0.5) * 145,
          y: LOGO_CY + (Math.random() - 0.5) * 130,
          vx: (Math.random() - 0.5) * 14,
          vy: -(22 + Math.random() * 20),
          life: 0.75,
          maxLife: 0.75,
          kind: 'star',
          size: 5 + Math.random() * 3.5,
          color: Math.random() > 0.4 ? '#ffe874' : '#84d4ff',
          gravity: -10,
          rot: 0,
          vrot: 150,
        })
      }
    }

    const alive = []
    for (const pt of this.particles) {
      pt.x += pt.vx * dt
      pt.y += pt.vy * dt
      pt.vy += pt.gravity * dt
      pt.rot += pt.vrot * dt
      if (pt.kind === 'petal') {
        pt.vx += Math.sin(pt.rot * 0.05) * 24 * dt
      }
      pt.life -= dt
      if (pt.life > 0) alive.push(pt)
    }
    this.particles = alive
  }

  drawWipeImage(ctx, img, reveal, direction, cx, cy, size) {
    if (reveal <= 0.005) return
    if (reveal >= 0.999) {
      ctx.drawImage(img, cx - size / 2, cy - size / 2, size, size)
      return
    }
    const ow = this.offscreen.width
    const oh = this.offscreen.height
    const octx = this.offCtx
    octx.clearRect(0, 0, ow, oh)
    octx.globalCompositeOperation = 'source-over'
    octx.drawImage(img, 0, 0, ow, oh)

    octx.globalCompositeOperation = 'destination-in'
    const feather = 0.16
    const edge = reveal * (1 + feather)
    const grad =
      direction === 'lr'
        ? octx.createLinearGradient(0, oh * 0.15, ow, 0)
        : octx.createLinearGradient(ow, 0, 0, oh * 0.15)
    grad.addColorStop(0, 'rgba(255,255,255,1)')
    grad.addColorStop(clamp(edge - feather, 0, 1), 'rgba(255,255,255,1)')
    grad.addColorStop(clamp(edge, 0, 1), 'rgba(255,255,255,0)')
    grad.addColorStop(1, 'rgba(255,255,255,0)')
    octx.fillStyle = grad
    octx.fillRect(0, 0, ow, oh)
    octx.globalCompositeOperation = 'source-over'

    ctx.drawImage(this.offscreen, cx - size / 2, cy - size / 2, size, size)
  }

  drawGatePortal(ctx, portal) {
    if (!this.assets) return
    const gd = this.assets.manifest.gateDie
    const t = clamp(portal.elapsed / portal.duration, 0, 1)
    const idx = clamp(Math.floor(t * gd.frames), 0, gd.frames - 1)
    const col = idx % gd.cols
    const row = Math.floor(idx / gd.cols)

    const drawScale = 0.84
    const dw = gd.cellW * drawScale
    const dh = gd.cellH * drawScale
    const ax = gd.anchorX * drawScale
    const ay = gd.anchorY * drawScale

    ctx.save()
    ctx.translate(portal.x, GROUND_Y + 2)
    ctx.drawImage(
      this.assets.gateDie,
      col * gd.cellW,
      row * gd.cellH,
      gd.cellW,
      gd.cellH,
      -ax,
      -ay,
      dw,
      dh
    )
    ctx.restore()
  }

  drawSheetFrame(ctx, key, frameIdx, x, y, scaleX, scaleY, alpha) {
    if (!this.assets || alpha <= 0.01) return
    const manifest = this.assets.manifest
    const img = this.assets.sheets[key]
    const info = manifest.sheets[key]
    const cell = manifest.cell
    const idx = clamp(frameIdx, 0, info.frames - 1)
    const col = idx % info.cols
    const row = Math.floor(idx / info.cols)

    const drawScale = 0.72
    const dw = cell * drawScale
    const dh = cell * drawScale
    const ax = manifest.anchorX * drawScale
    const ay = manifest.anchorY * drawScale

    ctx.save()
    ctx.globalAlpha = alpha
    ctx.translate(x, y)
    ctx.scale(scaleX, scaleY)
    ctx.drawImage(img, col * cell, row * cell, cell, cell, -ax, -ay, dw, dh)
    ctx.restore()
  }

  render(ctx, cssWidth, cssHeight, isDark) {
    ctx.clearRect(0, 0, cssWidth, cssHeight)
    if (!this.assets) return

    const scale = Math.min(cssWidth / STAGE_W, cssHeight / STAGE_H)
    const offX = (cssWidth - STAGE_W * scale) / 2
    const offY = (cssHeight - STAGE_H * scale) / 2

    ctx.save()
    ctx.translate(offX, offY)
    ctx.scale(scale, scale)

    // 1. Subtle ground contact shadows
    if (this.outlineReveal > 0.05 || this.frameReveal > 0.05) {
      ctx.save()
      ctx.fillStyle = isDark ? 'rgba(0, 0, 0, 0.32)' : 'rgba(96, 108, 132, 0.16)'
      ctx.beginPath()
      ctx.ellipse(LOGO_CX, GROUND_Y, 56, 5.5, 0, 0, Math.PI * 2)
      ctx.fill()
      ctx.restore()
    }
    if (this.charAlpha > 0.05) {
      ctx.save()
      ctx.globalAlpha = this.charAlpha
      ctx.fillStyle = isDark ? 'rgba(0, 0, 0, 0.34)' : 'rgba(96, 86, 100, 0.18)'
      ctx.beginPath()
      ctx.ellipse(this.charX, GROUND_Y, 46, 5.5, 0, 0, Math.PI * 2)
      ctx.fill()
      ctx.restore()
    }

    // 2. Grand completion 8-ray starburst halo (behind Logo)
    if (this.completed) {
      const glowAlpha = clamp(this.completeAge / 0.22, 0, 1)
      const pulse = 1 + 0.04 * Math.sin(this.completeAge * 4.8)
      ctx.save()
      ctx.translate(LOGO_CX, LOGO_CY)
      ctx.fillStyle = `rgba(255, 224, 118, ${0.22 * glowAlpha})`
      ctx.beginPath()
      ctx.arc(0, 0, 96 * pulse, 0, Math.PI * 2)
      ctx.fill()

      ctx.fillStyle = `rgba(148, 216, 255, ${0.24 * glowAlpha})`
      ctx.beginPath()
      ctx.arc(0, 0, 76 * pulse, 0, Math.PI * 2)
      ctx.fill()

      ctx.rotate(this.completeAge * 0.55)
      ctx.fillStyle = `rgba(255, 244, 186, ${0.18 * glowAlpha})`
      for (let i = 0; i < 8; i++) {
        const a = (i * Math.PI) / 4
        const r = (i % 2 === 0 ? 106 : 86) * pulse
        ctx.beginPath()
        ctx.moveTo(0, 0)
        ctx.lineTo(Math.cos(a - 0.11) * r, Math.sin(a - 0.11) * r)
        ctx.lineTo(Math.cos(a + 0.11) * r, Math.sin(a + 0.11) * r)
        ctx.closePath()
        ctx.fill()
      }
      ctx.restore()
    }

    // 3. Logo assembly layers
    const bobAmp = this.completed ? clamp(this.completeAge / 0.7, 0, 1) * 2.5 : 0
    const bobY = this.completed ? Math.sin(this.completeAge * 3.4) * bobAmp : 0

    ctx.save()
    if (this.outlineReveal > 0.01 && this.frameReveal < 0.99) {
      ctx.save()
      ctx.globalAlpha = 1 - this.frameReveal * 0.9
      this.drawWipeImage(
        ctx,
        this.assets.outline,
        this.outlineReveal,
        'lr',
        LOGO_CX,
        LOGO_CY + bobY,
        LOGO_SIZE
      )
      ctx.restore()
    }

    if (this.frameReveal > 0.01) {
      this.drawWipeImage(
        ctx,
        this.assets.frame,
        this.frameReveal,
        'rl',
        LOGO_CX,
        LOGO_CY + bobY,
        LOGO_SIZE
      )
    }

    if (this.mascotOpacity > 0.005) {
      const alpha = smoothstep(this.mascotOpacity)
      ctx.save()
      ctx.globalAlpha = alpha
      ctx.drawImage(
        this.assets.mascot,
        LOGO_CX - LOGO_SIZE / 2,
        LOGO_CY + bobY - LOGO_SIZE / 2,
        LOGO_SIZE,
        LOGO_SIZE
      )
      ctx.restore()
    }
    ctx.restore()

    if (this.completed) {
      const wa = clamp(this.completeAge / 0.24, 0, 1)
      ctx.save()
      ctx.globalAlpha = wa
      const bx = LOGO_CX - 54
      const by = 176
      ctx.fillStyle = isDark ? 'rgba(30, 38, 52, 0.92)' : 'rgba(255, 255, 255, 0.94)'
      ctx.strokeStyle = '#e8ba56'
      ctx.lineWidth = 1.6
      ctx.beginPath()
      ctx.roundRect(bx, by, 108, 22, 11)
      ctx.fill()
      ctx.stroke()
      ctx.fillStyle = isDark ? '#e6f0ff' : '#2c487c'
      ctx.font = '700 13px "Segoe UI", system-ui, sans-serif'
      ctx.textAlign = 'center'
      ctx.textBaseline = 'middle'
      ctx.fillText('AUTO-MAS', LOGO_CX, by + 11.5)
      ctx.restore()
    }

    // 4. Magic casting beam on Attack & Skill2
    if (this.phase === 1 && !this.teleport && this.curFrame >= 6 && this.curFrame <= 11) {
      const s = 1 - Math.abs((this.curFrame - 8.5) / 2.5)
      this.drawBeam(
        ctx,
        this.charX + 46,
        GROUND_Y - 72,
        LOGO_CX - 22,
        LOGO_CY,
        s,
        'rgba(124, 204, 255,'
      )
    } else if (this.phase === 3 && !this.teleport && this.curFrame >= 12 && this.curFrame <= 17) {
      const s = 1 - Math.abs((this.curFrame - 14.5) / 2.5)
      this.drawBeam(
        ctx,
        this.charX - 46,
        GROUND_Y - 78,
        LOGO_CX + 22,
        LOGO_CY,
        s,
        'rgba(255, 214, 96,'
      )
    }

    // 5. Background "gate" portals rendered behind Suzuran
    for (const portal of this.portals) {
      this.drawGatePortal(ctx, portal)
    }

    // 6. Suzuran character: 100%-opaque single-sprite rendering (zero ghosting / zero flicker)
    if (this.charAlpha > 0.01) {
      const isWalking = this.curSheet === 'move' && !this.teleport
      const isIdlePose =
        (this.phase === 6 || (this.phase === 4 && this.skippedAction2)) && !this.teleport
      const walkMotion = isWalking ? clamp(Math.abs(this.charVx) / 14, 0, 1) : 0
      const stepWave = Math.abs(Math.sin((this.walkPhase / 10) * Math.PI))
      const bounce = stepWave * 2.2 * walkMotion
      const centeredWave = (stepWave - 0.6366) * walkMotion
      const breath = isIdlePose ? Math.sin(this.idleAge * 2.6) : 0
      const settlePulse = this.poseSettle < 1 ? Math.sin(this.poseSettle * Math.PI) : 0
      const walkSqY = 1 + centeredWave * 0.024 + breath * 0.012 - settlePulse * 0.035
      const walkSqX = 1 - centeredWave * 0.02 - breath * 0.008 + settlePulse * 0.028

      const turnEase = smoothstep(this.turnProgress)
      const inFirstHalfOfTurn = this.turnProgress < 1 && turnEase < 0.5
      const turnScale =
        this.turnProgress < 1 ? 0.28 + 0.72 * Math.abs(Math.cos(turnEase * Math.PI)) : 1
      const visualFacingLeft = inFirstHalfOfTurn ? this.prevFacingLeft : this.facingLeft
      const dirSign = visualFacingLeft ? -1 : 1
      const drawSheet = inFirstHalfOfTurn ? this.turnFromSheet : this.curSheet
      const drawFrame = inFirstHalfOfTurn ? this.turnFromFrame : this.curFrame
      const drawY = inFirstHalfOfTurn ? GROUND_Y : GROUND_Y - bounce
      const effSx = dirSign * walkSqX * turnScale

      this.drawSheetFrame(
        ctx,
        drawSheet,
        drawFrame,
        this.charX,
        drawY,
        effSx,
        walkSqY,
        this.charAlpha
      )
    }

    // 7. Foreground particles
    for (const pt of this.particles) {
      const t = pt.life / pt.maxLife
      const a = clamp(t * 1.5, 0, 1)
      const s = pt.size * (0.55 + 0.45 * t)
      ctx.save()
      ctx.globalAlpha = a
      if (pt.kind === 'star') {
        ctx.translate(pt.x, pt.y)
        ctx.rotate((pt.rot * Math.PI) / 180)
        ctx.fillStyle = pt.color
        ctx.beginPath()
        for (let i = 0; i < 8; i++) {
          const ang = (i * Math.PI) / 4
          const r = i % 2 === 0 ? s : s * 0.28
          if (i === 0) ctx.moveTo(Math.cos(ang) * r, Math.sin(ang) * r)
          else ctx.lineTo(Math.cos(ang) * r, Math.sin(ang) * r)
        }
        ctx.closePath()
        ctx.fill()
      } else if (pt.kind === 'petal') {
        ctx.translate(pt.x, pt.y)
        ctx.rotate((pt.rot * Math.PI) / 180)
        ctx.fillStyle = pt.color
        ctx.beginPath()
        ctx.ellipse(0, 0, s, s * 0.55, 0, 0, Math.PI * 2)
        ctx.fill()
      } else if (pt.kind === 'ring') {
        const rr = pt.size * (2.0 - t)
        ctx.strokeStyle = pt.color
        ctx.lineWidth = Math.max(1.2, 3.2 * t)
        ctx.beginPath()
        ctx.arc(pt.x, pt.y, rr, 0, Math.PI * 2)
        ctx.stroke()
      } else if (pt.kind === 'dust') {
        ctx.globalAlpha = a * 0.55
        ctx.fillStyle = pt.color
        ctx.beginPath()
        ctx.ellipse(pt.x, pt.y, s, s * 0.7, 0, 0, Math.PI * 2)
        ctx.fill()
      } else if (pt.kind === 'heart') {
        ctx.translate(pt.x, pt.y)
        ctx.fillStyle = pt.color
        const r = s * 0.55
        ctx.beginPath()
        ctx.arc(-r * 0.65, -r * 0.2, r * 0.72, 0, Math.PI * 2)
        ctx.arc(r * 0.65, -r * 0.2, r * 0.72, 0, Math.PI * 2)
        ctx.moveTo(-r * 1.32, 0)
        ctx.lineTo(r * 1.32, 0)
        ctx.lineTo(0, r * 1.55)
        ctx.closePath()
        ctx.fill()
      }
      ctx.restore()
    }

    ctx.restore()
  }

  drawBeam(ctx, x0, y0, x1, y1, strength, rgbaPrefix) {
    if (strength <= 0.05) return
    const mx = (x0 + x1) / 2
    const my = Math.min(y0, y1) - 26
    ctx.save()
    ctx.lineCap = 'round'
    ctx.strokeStyle = `${rgbaPrefix} ${(0.52 * strength).toFixed(2)})`
    ctx.lineWidth = 8
    ctx.beginPath()
    ctx.moveTo(x0, y0)
    ctx.quadraticCurveTo(mx, my, x1, y1)
    ctx.stroke()

    ctx.strokeStyle = `rgba(255, 252, 232, ${(0.82 * strength).toFixed(2)})`
    ctx.lineWidth = 3
    ctx.beginPath()
    ctx.moveTo(x0, y0)
    ctx.quadraticCurveTo(mx, my, x1, y1)
    ctx.stroke()
    ctx.restore()
  }
}
