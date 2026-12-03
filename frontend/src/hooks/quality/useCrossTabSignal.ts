'use client'

import { useEffect, useRef } from 'react'

/**
 * 质量模块跨页面/跨标签页轻量信号：操作方 broadcast，监�方收到后刷新。
 * 使用 BroadcastChannel（同源即通），不依赖全局状态库。
 */
export function useCrossTabSignal(channel: string, onSignal: () => void) {
  // 回调用 ref 持有：调用方传内联箭头函数，也不会导致 channel 每次渲染都关闭重建
  const handlerRef = useRef(onSignal)
  useEffect(() => { handlerRef.current = onSignal }, [onSignal])
  useEffect(() => {
    if (typeof BroadcastChannel === 'undefined') return
    const bc = new BroadcastChannel(`quality:${channel}`)
    bc.onmessage = () => handlerRef.current()
    return () => bc.close()
  }, [channel])
}

export function broadcastSignal(channel: string) {
  if (typeof BroadcastChannel === 'undefined') return
  const bc = new BroadcastChannel(`quality:${channel}`)
  bc.postMessage('refresh')
  // 发完即关，不留下无人持有的 channel；延后一拍关，确保消息已投递
  setTimeout(() => bc.close(), 0)
}
