/**
 * 智能下载服务
 * 重构版本 - 独立实现，支持单线程和多线程下载
 */

import * as fs from 'fs'
import * as https from 'https'
import * as http from 'http'
import { pipeline } from 'node:stream/promises'

// 导入日志服务
import { getLogger } from './logger'
const logger = getLogger('下载服务')

// ==================== 类型定义 ====================

export interface DownloadProgress {
  progress: number // 百分比 0-100
  speed: number // 字节/秒
  downloadedSize: number
  totalSize: number
}

export type ProgressCallback = (progress: DownloadProgress) => void

export interface DownloadResult {
  success: boolean
  error?: string
  networkUnavailable?: true
}

class DownloadNetworkError extends Error {}

interface DownloadChunk {
  start: number
  end: number
  index: number
  data: Buffer[]
  completed: boolean
}

// ==================== 智能下载类 ====================

export class SmartDownloader {
  private readonly MIN_SIZE_FOR_MULTITHREAD = 10 * 1024 * 1024 // 10MB

  /**
   * 智能下载方法
   * 自动判断是否使用多线程下载
   */
  async download(
    url: string,
    savePath: string,
    onProgress?: ProgressCallback,
    signal?: AbortSignal
  ): Promise<DownloadResult> {
    logger.info('=== 开始智能下载 ===')
    logger.info(`URL: ${url}`)
    logger.info(`保存路径: ${savePath}`)

    try {
      signal?.throwIfAborted()
      // 1. 获取文件头信息
      const fileInfo = await this.getFileInfo(url, signal)
      signal?.throwIfAborted()

      if (!fileInfo.isFile) {
        throw new Error('URL 返回的不是文件类型')
      }

      logger.info(`文件大小: ${(fileInfo.size / 1024 / 1024).toFixed(2)} MB`)
      logger.info(`支持 Range: ${fileInfo.supportsRange}`)

      // 2. 判断下载方式
      const useMultiThread = fileInfo.supportsRange && fileInfo.size > this.MIN_SIZE_FOR_MULTITHREAD

      if (useMultiThread) {
        logger.info('使用多线程下载')
        return await this.multiThreadDownload(url, savePath, fileInfo.size, onProgress, signal)
      } else {
        logger.info('使用单线程下载')
        return await this.singleThreadDownload(url, savePath, fileInfo.size, onProgress, signal)
      }
    } catch (error) {
      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.error(`❌ 下载失败: ${errorMsg}`)
      return {
        success: false,
        error: errorMsg,
        ...(error instanceof DownloadNetworkError ? { networkUnavailable: true as const } : {}),
      }
    }
  }

  /**
   * 获取文件信息
   */
  private getFileInfo(
    url: string,
    signal?: AbortSignal
  ): Promise<{
    isFile: boolean
    size: number
    supportsRange: boolean
  }> {
    return new Promise((resolve, reject) => {
      const client = url.startsWith('https') ? https : http

      let redirected = false
      const req = client.request(url, { method: 'HEAD', timeout: 10000, signal }, response => {
        // 处理重定向 (301, 302, 307, 308)
        if (response.statusCode && [301, 302, 307, 308].includes(response.statusCode)) {
          const redirectUrl = response.headers.location
          if (redirectUrl) {
            logger.debug(`跟随重定向: ${response.statusCode} -> ${redirectUrl}`)
            redirected = true
            response.destroy()
            this.getFileInfo(redirectUrl, signal).then(resolve).catch(reject)
            return
          }
        }

        const contentType = response.headers['content-type'] || ''
        const contentLength = response.headers['content-length']
        const acceptRanges = response.headers['accept-ranges']

        // 判断是否为文件
        const isFile = !contentType.includes('text/html') && contentLength !== undefined

        resolve({
          isFile,
          size: parseInt(contentLength || '0', 10),
          supportsRange: acceptRanges === 'bytes',
        })
      })

      req.on('error', error => {
        if (!redirected) reject(new DownloadNetworkError(error.message))
      })
      req.on('timeout', () => {
        req.destroy()
        reject(new DownloadNetworkError('获取文件信息超时'))
      })
      req.end()
    })
  }

  /**
   * 单线程下载
   */
  private singleThreadDownload(
    url: string,
    savePath: string,
    totalSize: number,
    onProgress?: ProgressCallback,
    signal?: AbortSignal
  ): Promise<DownloadResult> {
    return new Promise(resolve => {
      const client = url.startsWith('https') ? https : http
      let responseStarted = false
      const req = client.get(url, { signal }, response => {
        responseStarted = true
        // 重定向和 HTTP 失败均不创建文件，避免两个写入流使用同一路径。
        if (response.statusCode && [301, 302, 307, 308].includes(response.statusCode)) {
          const redirectUrl = response.headers.location
          if (redirectUrl) {
            response.destroy()
            this.singleThreadDownload(redirectUrl, savePath, totalSize, onProgress, signal)
              .then(resolve)
              .catch(error => resolve({ success: false, error: error.message }))
            return
          }
        }
        if (response.statusCode !== 200) {
          response.destroy()
          resolve({ success: false, error: 'HTTP ' + response.statusCode })
          return
        }
        // 响应开始写文件后，仅 pipeline 结束才返回；取消时不能提前释放写入流。
        void this.writeResponse(response, savePath, totalSize, onProgress, signal).then(
          resolve,
          error => {
            response.destroy()
            resolve({ success: false, error: String(error) })
          }
        )
      })
      req.on('error', err => {
        if (!responseStarted)
          resolve({
            success: false,
            error: '网络连接错误: ' + err.message,
            networkUnavailable: true,
          })
      })
      req.on('timeout', () => {
        req.destroy(new Error('下载超时'))
      })
    })
  }

  private async writeResponse(
    response: http.IncomingMessage,
    savePath: string,
    totalSize: number,
    onProgress?: ProgressCallback,
    signal?: AbortSignal
  ): Promise<DownloadResult> {
    const file = fs.createWriteStream(savePath)
    let downloadedSize = 0
    let lastTime = Date.now()
    let lastDownloaded = 0
    let networkError = false
    let fileError = false
    response.on('error', () => {
      if (!fileError) networkError = true
    })
    file.on('error', () => {
      if (!networkError) fileError = true
    })
    response.on('data', (chunk: Buffer) => {
      downloadedSize += chunk.length
      const currentTime = Date.now()
      const timeDiff = (currentTime - lastTime) / 1000
      if (timeDiff >= 0.5 && onProgress) {
        onProgress({
          progress: totalSize > 0 ? Math.min((downloadedSize / totalSize) * 100, 100) : 0,
          speed: (downloadedSize - lastDownloaded) / timeDiff,
          downloadedSize,
          totalSize,
        })
        lastTime = currentTime
        lastDownloaded = downloadedSize
      }
    })
    try {
      await pipeline(response, file, { signal })
    } catch (error) {
      // pipeline 等待流停写后才清理。
      await fs.promises.rm(savePath, { force: true })
      return {
        success: false,
        error:
          (networkError ? '网络错误: ' : '文件写入错误: ') +
          (error instanceof Error ? error.message : String(error)),
        ...(networkError ? { networkUnavailable: true as const } : {}),
      }
    }
    if (onProgress) {
      const timeDiff = (Date.now() - lastTime) / 1000
      onProgress({
        progress: 100,
        speed: timeDiff > 0 ? (downloadedSize - lastDownloaded) / timeDiff : 0,
        downloadedSize,
        totalSize,
      })
    }
    logger.info('单线程下载完成')
    return { success: true }
  }

  /**
   * 多线程下载
   */
  private async multiThreadDownload(
    url: string,
    savePath: string,
    totalSize: number,
    onProgress?: ProgressCallback,
    signal?: AbortSignal,
    threadCount: number = 4
  ): Promise<DownloadResult> {
    try {
      // 计算每个分片的大小
      const chunkSize = Math.ceil(totalSize / threadCount)
      const chunks: DownloadChunk[] = []

      for (let i = 0; i < threadCount; i++) {
        const start = i * chunkSize
        const end = Math.min(start + chunkSize - 1, totalSize - 1)

        chunks.push({
          start,
          end,
          index: i,
          data: [],
          completed: false,
        })
      }

      logger.info(`分片信息: ${chunks.length} 个分片`)

      // 进度监控
      let lastTime = Date.now()
      let lastDownloaded = 0

      const progressInterval = setInterval(() => {
        const downloadedSize = chunks.reduce((total, chunk) => {
          return total + chunk.data.reduce((sum, buffer) => sum + buffer.length, 0)
        }, 0)

        const currentTime = Date.now()
        const timeDiff = (currentTime - lastTime) / 1000

        if (timeDiff >= 0.5 && onProgress) {
          const speed = (downloadedSize - lastDownloaded) / timeDiff
          const progress = (downloadedSize / totalSize) * 100

          onProgress({
            progress: Math.min(progress, 100),
            speed,
            downloadedSize,
            totalSize,
          })

          lastTime = currentTime
          lastDownloaded = downloadedSize
        }
      }, 500)

      try {
        // 并行下载所有分片
        const downloadPromises = chunks.map(chunk => this.downloadChunk(url, chunk, signal))
        const outcomes = await Promise.allSettled(downloadPromises)
        const failure =
          outcomes.find(
            result =>
              result.status === 'rejected' && !(result.reason instanceof DownloadNetworkError)
          ) ?? outcomes.find(result => result.status === 'rejected')
        if (failure?.status === 'rejected') throw failure.reason
        signal?.throwIfAborted()

        clearInterval(progressInterval)

        // 下载完成时，无论是否达到上报间隔，都执行最后一次进度上报
        if (onProgress) {
          const downloadedSize = chunks.reduce((total, chunk) => {
            return total + chunk.data.reduce((sum, buffer) => sum + buffer.length, 0)
          }, 0)

          const currentTime = Date.now()
          const timeDiff = (currentTime - lastTime) / 1000
          const speed = timeDiff > 0 ? (downloadedSize - lastDownloaded) / timeDiff : 0

          onProgress({
            progress: 100,
            speed,
            downloadedSize: totalSize,
            totalSize,
          })
        }

        // 合并分片
        logger.info('开始合并分片...')
        await pipeline(
          chunks.flatMap(chunk => chunk.data),
          fs.createWriteStream(savePath),
          { signal }
        )

        logger.info('多线程下载完成')
        return { success: true }
      } catch (downloadError) {
        // 确保清理进度定时器
        clearInterval(progressInterval)

        const errorMsg =
          downloadError instanceof Error ? downloadError.message : String(downloadError)
        logger.error(`❌ 分片下载失败: ${errorMsg}`)
        throw downloadError
      }
    } catch (error) {
      const errorMsg = error instanceof Error ? error.message : String(error)
      logger.error(`❌ 多线程下载失败: ${errorMsg}`)

      // 清理不完整的文件
      if (fs.existsSync(savePath)) {
        fs.unlinkSync(savePath)
      }

      return {
        success: false,
        error: errorMsg,
        ...(error instanceof DownloadNetworkError ? { networkUnavailable: true as const } : {}),
      }
    }
  }

  /**
   * 下载单个分片
   */
  private downloadChunk(url: string, chunk: DownloadChunk, signal?: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
      const client = url.startsWith('https') ? https : http

      const options = {
        headers: {
          Range: `bytes=${chunk.start}-${chunk.end}`,
        },
        timeout: 30000,
        signal,
      }

      let redirected = false
      const req = client.get(url, options, response => {
        // 处理重定向 (301, 302, 307, 308)
        if (response.statusCode && [301, 302, 307, 308].includes(response.statusCode)) {
          const redirectUrl = response.headers.location
          if (redirectUrl) {
            logger.debug(`分片 ${chunk.index} 跟随重定向: ${response.statusCode} -> ${redirectUrl}`)
            redirected = true
            response.destroy()
            this.downloadChunk(redirectUrl, chunk, signal).then(resolve).catch(reject)
            return
          }
        }

        if (response.statusCode !== 206) {
          response.destroy()
          reject(new Error(`分片下载失败，状态码: ${response.statusCode}`))
          return
        }

        chunk.data = []

        response.on('data', (data: Buffer) => {
          chunk.data.push(data)
        })

        response.on('end', () => {
          chunk.completed = true
          resolve()
        })

        response.on('error', err => {
          logger.error(`分片 ${chunk.index} 响应错误: ${err.message}`)
          req.destroy()
          reject(new DownloadNetworkError(`分片 ${chunk.index} 网络错误: ${err.message}`))
        })
      })

      req.on('error', err => {
        if (redirected) return
        logger.error(`分片 ${chunk.index} 请求错误: ${err.message}`)
        reject(new DownloadNetworkError(`分片 ${chunk.index} 网络连接错误: ${err.message}`))
      })

      req.on('timeout', () => {
        logger.warn(`分片 ${chunk.index} 请求超时`)
        req.destroy()
        reject(new DownloadNetworkError(`分片 ${chunk.index} 下载超时`))
      })
    })
  }
}
