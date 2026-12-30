import React, { useEffect, useRef, useState } from 'react'

const ACTIVE = ['scanning', 'analyzing', 'clustering', 'scoring', 'ai_analyzing']

function fmtLeft(sec) {
  if (sec < 60) return '不到 1 分钟'
  const m = Math.round(sec / 60)
  return m < 60 ? `约 ${m} 分钟` : `约 ${Math.floor(m / 60)} 小时 ${m % 60} 分钟`
}

// 扫描/AI 进度条。没有总数的阶段(找文件、聚类)显示来回滑动的条。
export function ScanProgress({ status, label }) {
  // 剩余时间按最近约 30 秒的速度估算;电脑睡过一觉也能很快恢复准确。
  const samples = useRef([])
  const [left, setLeft] = useState(null)
  const active = ACTIVE.includes(status?.phase)
  const counted = active && status.total > 0 && ['analyzing', 'scoring', 'ai_analyzing'].includes(status.phase)

  useEffect(() => { samples.current = []; setLeft(null) }, [status?.phase, status?.folder])
  useEffect(() => {
    if (!counted) return
    const now = Date.now()
    const list = samples.current
    if (list.length && status.done < list[list.length - 1].done) list.length = 0
    list.push({ t: now, done: status.done })
    while (list.length > 2 && now - list[0].t > 30000) list.shift()
    const dt = (now - list[0].t) / 1000
    const dn = status.done - list[0].done
    setLeft(dt >= 5 && dn > 0 ? (status.total - status.done) * dt / dn : null)
  }, [status])

  if (!active) return null
  const pct = counted ? Math.min(100, status.done / status.total * 100) : null
  return (
    <div className="scan-progress" role="progressbar" aria-label={label}
      aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct == null ? undefined : Math.floor(pct)}>
      <div className="scan-progress-text">
        <span>{label}{counted ? ` ${status.done}/${status.total}` : ''}</span>
        <span>{counted ? `${Math.floor(pct)}%${left != null ? ` · 剩 ${fmtLeft(left)}` : ''}` : ''}</span>
      </div>
      <div className="scan-progress-track">
        <div className={'scan-progress-fill' + (pct == null ? ' indeterminate' : '')}
          style={pct == null ? undefined : { width: `${pct}%` }} />
      </div>
    </div>
  )
}
