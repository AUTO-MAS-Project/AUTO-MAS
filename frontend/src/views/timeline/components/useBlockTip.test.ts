import { afterEach, beforeEach, expect, it, vi } from 'vite-plus/test'
import { effectScope, nextTick, shallowRef } from 'vue'
import type { BlockView } from './blockModel'
import { useBlockTip } from './useBlockTip'

const block = (id: string, more: Partial<BlockView> = {}) =>
  ({ id, bare: false, width: 100, ...more }) as BlockView
const mouse = { clientX: 40, clientY: 60 }

const scope = effectScope()
beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

function setup(...first: BlockView[]) {
  const blocks = shallowRef(first)
  const tip = scope.run(() => useBlockTip(() => blocks.value))!
  /** 停上去，等到提示出来 */
  async function rest(on: BlockView) {
    tip.hover(mouse, on)
    vi.runAllTimers()
    await nextTick()
  }
  async function become(...now: BlockView[]) {
    blocks.value = now
    await nextTick()
  }
  return { ...tip, rest, become }
}

it('停一会儿才出，路过不出', async () => {
  const { tip, hover, leave, rest } = setup(block('a'))
  hover(mouse, block('a'))
  expect(tip.value).toBeNull()
  leave()
  vi.runAllTimers()
  expect(tip.value).toBeNull()
  await rest(block('a'))
  expect(tip.value).toMatchObject({ block: { id: 'a' }, x: 40, y: 60 })
})

it('停着的那块跑完缩成细线，或者没了，提示跟着收', async () => {
  const { tip, rest, become } = setup(block('a'), block('b'))
  await rest(block('a'))
  await become(block('a', { width: 90 }), block('b'))
  expect(tip.value?.block.width).toBe(90)
  await become(block('a', { width: 3, bare: true }), block('b'))
  expect(tip.value).toBeNull()

  await rest(block('b'))
  await become(block('a'))
  expect(tip.value).toBeNull()
  // 撤销回来，也不会自己又冒出来
  await become(block('a'), block('b'))
  expect(tip.value).toBeNull()
})

it('从宽的一块挪到旁边的细线上，提示直接换过去', async () => {
  const thin = block('b', { bare: true })
  const { tip, hover, rest } = setup(block('a'), thin)
  await rest(block('a'))
  hover(mouse, thin)
  await nextTick()
  expect(tip.value?.block.id).toBe('b')
})
