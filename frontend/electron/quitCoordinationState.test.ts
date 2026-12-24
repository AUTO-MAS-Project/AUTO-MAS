import { expect, it } from 'vite-plus/test'
import { canRequestApplicationRestart } from './quitCoordinationState'

it('普通退出或受控停机开始后，迟到的重启不能改写 relaunch 决定', () => {
  const idle = {
    coordinatedQuit: false,
    forceQuitInProgress: false,
    quitRequestInFlight: false,
    backendStopInFlight: false,
    backendStopped: false,
  }
  expect(canRequestApplicationRestart(idle)).toBe(true)
  for (const flag of Object.keys(idle)) {
    expect(canRequestApplicationRestart({ ...idle, [flag]: true }), flag).toBe(false)
  }
})
