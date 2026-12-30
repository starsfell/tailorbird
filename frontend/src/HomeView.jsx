import React, { useState } from 'react'
import { IconFolder, IconImage } from './Icons.jsx'
import { FolderSelectionToolbar, useFolderSelection } from './FolderSelection.jsx'

function fmtTime(ts) {
  if (!ts) return '未扫描'
  const d = new Date(ts * 1000)
  const now = new Date()
  const sameDay = d.toDateString() === now.toDateString()
  const pad = (n) => String(n).padStart(2, '0')
  if (sameDay) return `今天 ${pad(d.getHours())}:${pad(d.getMinutes())}`
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function fmtSize(bytes) {
  if (!bytes) return '0 MB'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let n = bytes, i = 0
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++ }
  return `${n.toFixed(n >= 10 || i === 0 ? 0 : 1)} ${units[i]}`
}

const SCAN_MODES = [
  { key: 'turbo', label: '极速', hint: '只出缩略图和拍摄参数,不算清晰度、相似度和星级,最快' },
  { key: 'fast', label: '快速', hint: '加上清晰度、相似度和基础星级,不跑 AI' },
  { key: 'ai', label: '扫描+AI', hint: '再加鸟类识别、眼部清晰度和美学评分,量大会较慢' },
]

export function HomeView({ folders, busy, managingFolders, onPickFolder, onPickFiles, onOpenTask, onManageFolders }) {
  const [mode, setMode] = useState('fast')
  const selection = useFolderSelection(folders)
  const disabled = busy || managingFolders
  return (
    <div className="home">
      <div className="home-hero">
        <h1 className="home-logo">Tailorbird ｜ 捡鸟</h1>
        <div className="home-actions">
          <button className="home-card" onClick={() => onPickFolder(mode)} disabled={disabled}>
            <div className="home-card-icon"><IconFolder size={32} /></div>
            <div className="home-card-title">选择文件夹</div>
            <div className="home-card-sub">扫描整个文件夹里的照片</div>
          </button>
          <button className="home-card" onClick={() => onPickFiles(mode)} disabled={disabled}>
            <div className="home-card-icon"><IconImage size={32} /></div>
            <div className="home-card-title">选择文件</div>
            <div className="home-card-sub">只挑选其中一部分照片</div>
          </button>
        </div>
        <div className="home-scan-mode" title="选低一档也没关系:之后随时可以在工作区用「快速扫描」或「重跑 AI」补上">
          <span>扫描方式</span>
          {SCAN_MODES.map(m => (
            <button key={m.key} className={'chip' + (mode === m.key ? ' active' : '')} aria-pressed={mode === m.key}
              onClick={() => setMode(m.key)} disabled={disabled}>{m.label}</button>
          ))}
        </div>
        <div className="home-scan-hint">{SCAN_MODES.find(m => m.key === mode).hint}</div>
        {busy && <div className="home-busy">正在扫描，请稍候…</div>}
      </div>

      <div className="home-history">
        <FolderSelectionToolbar title="最近的挑片任务" folders={folders} selection={selection}
          disabled={disabled} onManage={onManageFolders} />
        {(!folders || folders.length === 0) ? (
          <div className="home-empty">还没有任务。选择上方的文件夹或文件即可开始。</div>
        ) : (
          <div className="home-task-grid">
            {folders.map(f => (
              <div
                key={f.id}
                className={'home-task' + (selection.selecting && selection.ids.has(f.id) ? ' selected' : '')}
                onClick={() => {
                  if (selection.selecting) { if (!disabled) selection.toggle(f.id); return }
                  onOpenTask(f.path)
                }}
                title={f.path}
              >
                <div className="home-task-head">
                  {selection.selecting && <input type="checkbox" className="home-task-checkbox"
                    aria-label={`选择目录 ${f.path.replace(/^.*\//, '')}`} checked={selection.ids.has(f.id)}
                    disabled={disabled} onClick={e => e.stopPropagation()} onChange={() => selection.toggle(f.id)} />}
                  <div className="home-task-name">{f.path.replace(/^.*\//, '')}</div>
                  {!selection.selecting && (
                  <div className="home-task-controls">
                    <button
                      className={'home-task-done' + (f.completed_at ? ' done' : '')}
                      title={f.completed_at ? '点击改回「待捡图」' : '点击标记为「已完成」'}
                      disabled={disabled}
                      onClick={(e) => {
                        e.stopPropagation()
                        onManageFolders([f.id], f.completed_at ? 'pending' : 'complete')
                      }}
                    >{f.completed_at ? '已完成' : '待捡图'}</button>
                    <button
                      className="home-task-del"
                      title="从 tailorbird 移除此任务(不删磁盘文件)"
                      disabled={disabled}
                      onClick={(e) => {
                        e.stopPropagation()
                        onManageFolders([f.id], 'delete')
                      }}
                    >✕</button>
                  </div>
                  )}
                </div>
                {selection.selecting && <div className={'home-task-state' + (f.completed_at ? ' done' : '')}>{f.completed_at ? '已完成' : '待捡图'}</div>}
                <div className="home-task-meta">
                  {(f.alive_count ?? f.photo_count ?? 0)} 张 · {fmtSize(f.alive_size)} · {fmtTime(f.last_scanned_at)}
                </div>
                <div className="home-task-path">{f.path}</div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
