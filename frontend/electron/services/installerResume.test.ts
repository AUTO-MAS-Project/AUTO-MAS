import { createHash } from 'node:crypto'
import { execFile } from 'node:child_process'
import * as fs from 'node:fs/promises'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import { tmpdir } from 'node:os'
import * as path from 'node:path'
import { pathToFileURL } from 'node:url'
import { promisify } from 'node:util'
import { afterEach, describe, expect, it } from 'vite-plus/test'
import { downloadVerifiedInstaller } from './installerResume'

const exec = promisify(execFile)
const body = Buffer.concat([Buffer.alloc(32 * 1024, 0x41), Buffer.alloc(32 * 1024, 0x42)])
const prefix = 16 * 1024
const sha = (bytes: Buffer) => createHash('sha256').update(bytes).digest('hex')
const etag = '"trusted-v1"'
const roots: string[] = []
const servers: ReturnType<typeof createServer>[] = []

async function work() {
  const root = await fs.mkdtemp(path.join(tmpdir(), 'mas-installer-resume-test-'))
  roots.push(root)
  const staging = path.join(root, '.frontend-updates', 'package-test')
  await fs.mkdir(staging, { recursive: true })
  return {
    root,
    file: path.join(staging, 'archive.part'),
    partial: path.join(root, '.frontend-updates', 'installer-resume', 'package.part'),
    state: path.join(root, '.frontend-updates', 'installer-resume', 'state.json'),
  }
}

async function serve(handler: (req: IncomingMessage, res: ServerResponse) => void) {
  const server = createServer(handler)
  servers.push(server)
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const address = server.address()
  if (!address || typeof address === 'string') throw new Error('test server did not bind')
  return `http://127.0.0.1:${address.port}/installer.zip?temporary-token=redacted-test`
}

function full(res: ServerResponse, bytes = body, tag: string | undefined = etag) {
  res.writeHead(200, { 'Content-Length': bytes.length, ...(tag ? { ETag: tag } : {}) })
  res.end(bytes)
}

function interrupted(res: ServerResponse, bytes = body, tag: string | null = etag) {
  res.writeHead(200, { 'Content-Length': bytes.length, ...(tag ? { ETag: tag } : {}) })
  res.write(bytes.subarray(0, prefix))
  setTimeout(() => res.destroy(), 40)
}

function tail(
  res: ServerResponse,
  offset: number,
  options: { bytes?: Buffer; tag?: string | null; range?: string } = {}
) {
  const bytes = options.bytes ?? body
  const tag = options.tag === undefined ? etag : options.tag
  res.writeHead(206, {
    'Content-Length': bytes.length - offset,
    'Content-Range': options.range ?? `bytes ${offset}-${bytes.length - 1}/${bytes.length}`,
    ...(tag ? { ETag: tag } : {}),
  })
  res.end(bytes.subarray(offset))
}

const offsetFrom = (req: IncomingMessage) => Number(req.headers.range?.match(/^bytes=(\d+)-$/)?.[1])
const invoke = (
  root: string,
  url: string,
  file: string,
  hash = sha(body),
  signal = new AbortController().signal
) => downloadVerifiedInstaller(root, url, file, hash, signal, () => {}, fetch)

async function isolateProcess(root: string, url: string, file: string) {
  const module = pathToFileURL(path.resolve(__dirname, 'installerResume.ts')).href
  const source = `
import {downloadVerifiedInstaller} from ${JSON.stringify(module)};
const [root,url,file,hash] = process.argv.slice(1);
try { await downloadVerifiedInstaller(root,url,file,hash,new AbortController().signal,()=>{},fetch); }
catch (error) { console.error(error.message); process.exitCode=1; }
`
  return exec(process.execPath, ['--input-type=module', '-e', source, root, url, file, sha(body)], {
    timeout: 10_000,
  })
}

afterEach(async () => {
  for (const server of servers.splice(0)) {
    server.closeAllConnections()
    await new Promise<void>(resolve => server.close(() => resolve()))
  }
  for (const root of roots.splice(0)) {
    const relative = path.relative(tmpdir(), root)
    if (!relative.startsWith('mas-installer-resume-test-') || path.isAbsolute(relative))
      throw new Error('unsafe test cleanup path')
    await fs.rm(root, { recursive: true, force: true })
  }
})

describe('可信整包升级断点续传', () => {
  it('跨两个真实 Node 进程恢复部分文件，并不保存含凭证的 URL', async () => {
    const w = await work()
    const requests: { range?: string; validator?: string }[] = []
    const url = await serve((req, res) => {
      requests.push({ range: req.headers.range, validator: req.headers['if-range'] as string })
      if (!req.headers.range) interrupted(res)
      else tail(res, offsetFrom(req))
    })
    await expect(isolateProcess(w.root, url, w.file)).rejects.toThrow()
    const received = (await fs.stat(w.partial)).size
    expect(received).toBeGreaterThan(0)
    expect(received).toBeLessThan(body.length)
    expect(await fs.readFile(w.state, 'utf8')).not.toContain('temporary-token')
    await isolateProcess(w.root, url, w.file)
    expect(requests).toEqual([
      { range: undefined, validator: undefined },
      { range: `bytes=${received}-`, validator: etag },
    ])
    expect(await fs.readFile(w.file)).toEqual(body)
    await expect(fs.access(w.partial)).rejects.toThrow()
  })

  it('上次已经收到完整且摘要正确的残片先校验再发布，不发送空 Range', async () => {
    const w = await work()
    await fs.mkdir(path.dirname(w.partial), { recursive: true })
    await fs.writeFile(w.partial, body)
    await fs.writeFile(
      w.state,
      JSON.stringify({
        sha256: sha(body),
        total: body.length,
        validator: { name: 'etag', value: etag },
      })
    )
    let requests = 0
    const url = await serve((_req, res) => {
      requests++
      res.writeHead(416, { 'Content-Range': `bytes */${body.length}` })
      res.end()
    })
    await invoke(w.root, url, w.file)
    expect(requests).toBe(0)
    expect(await fs.readFile(w.file)).toEqual(body)
  })

  it('服务器忽略 Range 返回 200 时从零覆盖，不能追加整包', async () => {
    const w = await work()
    let calls = 0
    const requests: (string | undefined)[] = []
    const url = await serve((req, res) => {
      requests.push(req.headers.range)
      if (++calls === 1) interrupted(res)
      else full(res, body, '"new-etag"')
    })
    await expect(invoke(w.root, url, w.file)).rejects.toThrow()
    await invoke(w.root, url, w.file)
    expect(requests).toEqual([undefined, expect.stringMatching(/^bytes=\d+-$/)])
    expect(await fs.readFile(w.file)).toEqual(body)
  })

  it.each(['range', 'higher', 'total', 'malformed', 'etag', '416'])(
    '拒绝错误的 %s 续传响应后整包重来',
    async kind => {
      const w = await work()
      let calls = 0
      const requests: (string | undefined)[] = []
      const url = await serve((req, res) => {
        requests.push(req.headers.range)
        if (++calls === 1) interrupted(res)
        else if (calls === 2 && kind === '416') {
          res.writeHead(416, { 'Content-Range': `bytes */${body.length}` })
          res.end()
        } else if (calls === 2)
          tail(
            res,
            offsetFrom(req),
            kind === 'range'
              ? { range: `bytes 0-${body.length - 1}/${body.length}` }
              : kind === 'higher'
                ? { range: `bytes ${offsetFrom(req) + 1}-${body.length - 1}/${body.length}` }
                : kind === 'total'
                  ? { range: `bytes ${offsetFrom(req)}-${body.length}/${body.length + 1}` }
                  : kind === 'malformed'
                    ? { range: 'invalid' }
                    : { tag: '"different-entity"' }
          )
        else full(res)
      })
      await expect(invoke(w.root, url, w.file)).rejects.toThrow()
      await invoke(w.root, url, w.file)
      expect(requests).toEqual([undefined, expect.stringMatching(/^bytes=\d+-$/), undefined])
      expect(await fs.readFile(w.file)).toEqual(body)
    }
  )

  it('无 validator 的错误前缀不能混入安装包，整包摘要失败后只重下一次', async () => {
    const w = await work()
    const corrupt = Buffer.from(body)
    corrupt[0] = (corrupt[0] ?? 0) ^ 0xff
    const ranges: (string | undefined)[] = []
    const url = await serve((req, res) => {
      ranges.push(req.headers.range)
      if (ranges.length === 1) interrupted(res, corrupt, null)
      else if (ranges.length === 2) tail(res, offsetFrom(req), { tag: null })
      else full(res)
    })
    await expect(invoke(w.root, url, w.file)).rejects.toThrow()
    await invoke(w.root, url, w.file)
    expect(ranges).toEqual([undefined, expect.stringMatching(/^bytes=\d+-$/), undefined])
    expect(await fs.readFile(w.file)).toEqual(body)
  })

  it('不同可信摘要不复用旧版残片，仍只保留一个缓存槽', async () => {
    const w = await work()
    const replacement = Buffer.from('new release archive')
    const ranges: (string | undefined)[] = []
    const url = await serve((req, res) => {
      ranges.push(req.headers.range)
      if (ranges.length === 1) interrupted(res)
      else full(res, replacement)
    })
    await expect(invoke(w.root, url, w.file)).rejects.toThrow()
    await invoke(w.root, url, w.file, sha(replacement))
    expect(ranges).toEqual([undefined, undefined])
    expect(await fs.readFile(w.file)).toEqual(replacement)
  })

  it('用户取消保留已写字节，错误摘要整包不能发布', async () => {
    const w = await work()
    let calls = 0
    const url = await serve((req, res) => {
      if (++calls === 1) {
        res.writeHead(200, { 'Content-Length': body.length, ETag: etag })
        res.write(body.subarray(0, prefix))
        setTimeout(() => res.end(body.subarray(prefix)), 80)
      } else if (req.headers.range) tail(res, offsetFrom(req))
      else full(res, Buffer.alloc(body.length, 0x33))
    })
    const controller = new AbortController()
    await expect(
      downloadVerifiedInstaller(
        w.root,
        url,
        w.file,
        sha(body),
        controller.signal,
        received => {
          if (received >= prefix) controller.abort()
        },
        fetch
      )
    ).rejects.toThrow()
    expect((await fs.stat(w.partial)).size).toBeGreaterThan(0)
    await invoke(w.root, url, w.file)
    expect(await fs.readFile(w.file)).toEqual(body)
    const wrongFile = path.join(path.dirname(w.file), 'wrong.part')
    await expect(invoke(w.root, url, wrongFile)).rejects.toThrow('摘要不匹配')
    await expect(fs.access(wrongFile)).rejects.toThrow()
    await expect(fs.access(w.partial)).rejects.toThrow()
  })
})
