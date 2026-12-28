import { Agent } from 'undici'

/** 在线归档及生命周期执行结束前没有响应头。只让交接请求自己的 signal 控制总时限。 */
export async function handoffFetch(url: URL, init: RequestInit, longRunning: boolean) {
  if (!longRunning) return fetch(url, init)
  const dispatcher = new Agent({ headersTimeout: 0, bodyTimeout: 0 })
  try {
    const options = { ...init, dispatcher }
    return await fetch(url, options)
  } finally {
    // close 会等待响应体消费完毕，不能在交给调用方读取前 await。
    void dispatcher.close()
  }
}
