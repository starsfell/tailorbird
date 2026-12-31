import React, { useState, useEffect, useCallback, useRef } from 'react'
import { CLARITY_KEYS, CLARITY_TIP, bodyLabel, relativeScores } from './clarity.js'
import { api } from './api.js'
import { PanZoom } from './PanZoom.jsx'
import { TagQuickBar } from './TagQuickBar.jsx'
import { IconFolder } from './Icons.jsx'

const ZOOM_DEFAULT = 5.0  // 500%
const COMPARE_SOURCE_PX = 6400
const DIFF_MAX = 9         // 与后端 diff.MAX_SHOTS 一致
const REFINE_TAG = '精修'   // 与 App.jsx 一致:批量"精修"标签名
const KEEP_TAG = '保留'     // 与 App.jsx 一致:批量"保留"标签名

// Side-by-side comparison with linked pan/zoom by default.
//
// All photos use a single shared {scale, offsetX, offsetY}. Each photo's
// transform = -scale * base * (anchor - 0.5) + offset, where `anchor` is the
// photo's logical center-of-interest:
//   - zoom_xy (eye or bird centre found by the clarity scoring) if scored
//   - eye_xy (AI eye keypoint) if detected
//   - bird_bbox center if a bird was detected but no eye
//   - image center (0.5, 0.5) otherwise
// This means every bird's interest point sits at the same screen position; pan
// or zoom any photo and all others follow.
//
// S (or the button) disables linkage entirely; in that mode each photo is on
// its own (still fit-to-cell initially).
export function Compare({ shots, onClose, onScored, onDelete, onRemove, onBatchDelete, onBatchRemove, onUndo, allTags, countsByTag, onTagsApplied }) {
  const [linked, setLinked] = useState(true)
  const [shared, setShared] = useState({ scale: ZOOM_DEFAULT, offsetX: 0, offsetY: 0 })
  // 曝光预览:纯前端 CSS 滤镜,不写回原图;对比组统一调节,关闭对比自动还原(state 不持久化)。
  const [exposure, setExposure] = useState(0)   // 单位:档(EV),-1.5 ~ +1.5
  // 纯 brightness() 是在已 gamma 编码的 sRGB 像素上直接相乘:高光一大片糊成
  // 死白、色彩发闷,跟真实曝光的观感不一样。配一点反向的 contrast/saturate
  // 做经验补偿(不是精确线性光计算——那得 canvas 逐像素算,500% 大图会掉帧),
  // 视觉上更接近"提亮/压暗"而不是套了层滤镜。
  const exposureFilter = exposure === 0 ? undefined : (() => {
    const brightness = Math.pow(2, exposure)
    const contrast = 1 + Math.min(0.25, Math.abs(exposure) * 0.15)
    const saturate = 1 - Math.min(0.2, Math.max(0, exposure) * 0.12)
    return `brightness(${brightness.toFixed(3)}) contrast(${contrast.toFixed(3)}) saturate(${saturate.toFixed(3)})`
  })()

  // 滑块拖动时原生 input 事件触发频率可能远超 60fps,每次都走 setState 会让
  // 大图(500% 缩放)跟着抖。这里把提交节流到每帧最多一次,拖动手感更跟手。
  const exposureRafRef = useRef(null)
  const onExposureInput = useCallback((v) => {
    if (exposureRafRef.current != null) cancelAnimationFrame(exposureRafRef.current)
    exposureRafRef.current = requestAnimationFrame(() => {
      exposureRafRef.current = null
      setExposure(v)
    })
  }, [])
  useEffect(() => () => { if (exposureRafRef.current != null) cancelAnimationFrame(exposureRafRef.current) }, [])
  const [bases, setBases] = useState({})
  const [indepT, setIndepT] = useState({})
  const [pickedIds, setPickedIds] = useState(new Set())
  const togglePick = (id) => setPickedIds(prev => {
    const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n
  })
  const pickableShots = shots.filter(s => !s.isStackResult)
  const pickAll = () => setPickedIds(new Set(pickableShots.map(s => s.primary_id)))
  // 清晰度:打开对比时把还没算过的几张现算出来,相对分按当前对比的这几张算
  const [scores, setScores] = useState({})
  const [scoreState, setScoreState] = useState('idle')   // idle | loading | error
  const scoreIds = shots.filter(s => !s.isStackResult && !s.clarity_done && !scores[s.primary_id])
    .map(s => s.primary_id).join(',')
  useEffect(() => {
    if (!scoreIds) return
    let alive = true
    setScoreState('loading')
    api.clarity(scoreIds.split(',').map(Number))
      .then(r => {
        if (!alive) return
        setScores(prev => ({ ...prev, ...Object.fromEntries(r.items.map(i => [i.primary_id, i])) }))
        setScoreState('idle')
        if (r.computed) onScored?.()
      })
      .catch(() => { if (alive) setScoreState('error') })
    return () => { alive = false }
  }, [scoreIds])
  const scored = shots.filter(s => !s.isStackResult).map(s => ({ ...s, ...scores[s.primary_id] }))
  const rel = relativeScores(scored)
  const topTotal = Math.max(...scored.map(s => rel[s.primary_id]?.clarity ?? 0))
  const scoredById = Object.fromEntries(scored.map(s => [s.primary_id, s]))

  const invertPick = () => setPickedIds(prev => new Set(
    pickableShots.map(s => s.primary_id).filter(id => !prev.has(id))
  ))
  const clearPick = () => setPickedIds(new Set())
  const pickedShots = shots.filter(s => pickedIds.has(s.primary_id))

  // 放大对准哪里:算清晰度时找到的鸟眼(看不到眼睛则是鸟身中心)优先。
  // 分数是打开后才陆续算好的:用户还没动过画面就自动对过去;动过了就不跳,按 0 重置时再对准。
  const touchedRef = useRef(false)
  const anchorsRef = useRef({})
  const anchorFor = (s) => {
    const kept = anchorsRef.current[s.primary_id]
    if (kept && touchedRef.current) return kept
    return (anchorsRef.current[s.primary_id] = pickAnchor(scoredById[s.primary_id] || s))
  }
  const pickAnchor = (s) => {
    if (Array.isArray(s.zoom_xy) && s.zoom_xy.length === 2) return s.zoom_xy
    if (Array.isArray(s.eye_xy) && s.eye_xy.length === 2) return s.eye_xy
    if (Array.isArray(s.bird_bbox) && s.bird_bbox.length === 4) {
      const [x, y, w, h] = s.bird_bbox
      return [x + w / 2, y + h / 2]
    }
    return [0.5, 0.5]
  }

  const transformForShot = useCallback((s) => {
    const base = bases[s.primary_id]
    if (!base || !base.w) return undefined
    if (!linked) {
      return indepT[s.primary_id] || { scale: 1, x: 0, y: 0 }
    }
    const [ax, ay] = anchorFor(s)
    return {
      scale: shared.scale,
      x: -shared.scale * base.w * (ax - 0.5) + shared.offsetX,
      y: -shared.scale * base.h * (ay - 0.5) + shared.offsetY,
    }
  }, [bases, shared, linked, indepT, scores, shots])

  const reportFromShot = useCallback((s, newT) => {
    touchedRef.current = true
    if (!linked) {
      setIndepT(prev => ({ ...prev, [s.primary_id]: newT }))
      return
    }
    const base = bases[s.primary_id]
    if (!base) return
    const [ax, ay] = anchorFor(s)
    const anchorX = -newT.scale * base.w * (ax - 0.5)
    const anchorY = -newT.scale * base.h * (ay - 0.5)
    setShared({
      scale: newT.scale,
      offsetX: newT.x - anchorX,
      offsetY: newT.y - anchorY,
    })
  }, [bases, linked, scores, shots])

  const handleBase = useCallback((s, b) => {
    setBases(prev => ({ ...prev, [s.primary_id]: b }))
  }, [])

  // 看差异:圈出每张明显比其他几张清楚的羽毛。只是显示,不影响分数。
  const [diffOn, setDiffOn] = useState(false)
  const [diff, setDiff] = useState({ state: 'idle', items: {} })   // idle | loading | done | error
  const diffFitRef = useRef(false)
  const diffSeenRef = useRef({})
  const canDiff = pickableShots.length >= 2 && pickableShots.length <= DIFF_MAX
  const diffIds = pickableShots.map(s => s.primary_id).join(',')
  const diffReady = diffOn && canDiff && !(scoreIds && scoreState !== 'error')   // 等清晰度分算完,免得算两遍
  const toggleDiff = () => {
    if (!diffOn && !canDiff) return
    diffFitRef.current = !diffOn
    setDiffOn(!diffOn)
  }
  useEffect(() => {
    if (!diffReady) return
    let alive = true
    diffSeenRef.current = {}
    setDiff({ state: 'loading', items: {} })
    api.clarityDiff(diffIds.split(',').map(Number))
      .then(r => { if (alive) setDiff({ state: 'done', items: Object.fromEntries(r.items.map(i => [i.primary_id, i])) }) })
      .catch(() => { if (alive) setDiff({ state: 'error', items: {} }) })
    return () => { alive = false }
  }, [diffReady, diffIds])
  // 刚打开时退到能看见整只鸟,不然圈出来的地方多半在画面外
  useEffect(() => {
    if (!diffFitRef.current || diff.state !== 'done' || !linked) return
    const views = pickableShots.map(s => {
      const box = diff.items[s.primary_id]?.box, base = bases[s.primary_id]
      return box && base?.w ? { s, box, base } : null
    }).filter(Boolean)
    if (views.length === 0) return
    diffFitRef.current = false
    touchedRef.current = true
    const scale = Math.max(1, 0.85 * Math.min(...views.map(v => Math.min(1 / v.box[2], 1 / v.box[3]))))
    const { s, box, base } = views[0]
    const [ax, ay] = anchorFor(s)
    setShared({
      scale,
      offsetX: -scale * base.w * (box[0] + box[2] / 2 - ax),
      offsetY: -scale * base.h * (box[1] + box[3] / 2 - ay),
    })
  }, [diff, bases, linked])
  // 点「更清楚 N 处」:依次放大到这张的下一处
  const showNextDiff = (s) => {
    const regions = diff.items[s.primary_id]?.regions || []
    const base = bases[s.primary_id]
    if (!regions.length || !base?.w) return
    const i = (diffSeenRef.current[s.primary_id] ?? -1) + 1
    diffSeenRef.current[s.primary_id] = i
    const [cx, cy] = regions[i % regions.length].center
    touchedRef.current = true
    const x = -ZOOM_DEFAULT * base.w * (cx - 0.5), y = -ZOOM_DEFAULT * base.h * (cy - 0.5)
    if (!linked) {
      setIndepT(prev => ({ ...prev, [s.primary_id]: { scale: ZOOM_DEFAULT, x, y } }))
      return
    }
    const [ax, ay] = anchorFor(s)
    setShared({
      scale: ZOOM_DEFAULT,
      offsetX: x + ZOOM_DEFAULT * base.w * (ax - 0.5),
      offsetY: y + ZOOM_DEFAULT * base.h * (ay - 0.5),
    })
  }
  const diffLabel = !diffOn || !canDiff ? '看差异' : diff.state === 'error' ? '对比失败' : diff.state === 'done' ? '关闭差异' : '对比中…'

  const resetView = () => {
    touchedRef.current = false
    setShared({ scale: ZOOM_DEFAULT, offsetX: 0, offsetY: 0 })
    setIndepT({})
    setExposure(0)
  }

  const hasTag = (s, name) => (s.tags || []).some(t => t.name === name)

  // 切换某标签:remove=true 取消,否则添加(后端不存在时自动建)。堆栈结果跳过。
  const toggleTag = async (tagName, targetShots, remove) => {
    const ids = targetShots.filter(s => !s.isStackResult).map(s => s.primary_id)
    if (ids.length === 0) return
    try {
      if (remove) {
        const tag = (allTags || []).find(t => t.name === tagName)
        if (!tag) return
        await api.batchPhotoTags(ids, { remove_tag_ids: [tag.id] })
      } else {
        await api.batchPhotoTags(ids, { add_tag_names: [tagName] })
      }
      onTagsApplied?.()
    } catch (e) { alert('标签操作失败: ' + e.message) }
  }

  // 是否"全部已带该标签" → 决定按钮是"取消"(实心)还是"添加"(空心)。
  const allPickedRefined = pickedShots.length > 0 && pickedShots.every(s => hasTag(s, REFINE_TAG))
  const allPickableRefined = pickableShots.length > 0 && pickableShots.every(s => hasTag(s, REFINE_TAG))
  const allPickedKept = pickedShots.length > 0 && pickedShots.every(s => hasTag(s, KEEP_TAG))
  const allPickableKept = pickableShots.length > 0 && pickableShots.every(s => hasTag(s, KEEP_TAG))

  useEffect(() => {
    const onKey = (e) => {
      if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return
      // 左手键(A/D/S/R)与右手键(L/J/K/U)双套并行。
      const k = e.key.toLowerCase()
      if (e.key === 'Escape') {
        if (pickedIds.size > 0) clearPick()
        else onClose()
      }
      else if (k === 's' || k === 'k') setLinked(v => !v)   // 联动
      else if (k === 'v') toggleDiff()   // 看差异
      else if (e.key === '0') resetView()
      else if (k === 'r' || k === 'u') {   // Finder
        // Reveal the first picked, else the first non-stack compared shot.
        const target = pickedShots[0] || pickableShots[0]
        if (target) {
          e.preventDefault()
          const p = target.isStackResult
            ? api.revealPath(target.resultPath)
            : api.revealInFinder(target.primary_id)
          p.catch(err => alert('打开 Finder 失败: ' + err.message))
        }
      }
      else if (k === 'a' || k === 'o') { e.preventDefault(); pickAll() }   // 全选
      else if (k === 'p') {   // 全选删除 = 删除全部对比中的图
        if (pickableShots.length > 0) { e.preventDefault(); onBatchDelete?.(pickableShots) }
      }
      else if (k === 'd' || k === 'j') {   // 删选
        if (pickedShots.length > 0) {
          e.preventDefault()
          onBatchDelete?.(pickedShots)
          clearPick()
        }
      }
      else if (k === 'z') { e.preventDefault(); onUndo?.() }   // 撤销上一步移走/删除
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose, shots, pickedIds, onUndo, diffOn])

  const n = shots.length
  const cols = n <= 1 ? 1 : n <= 4 ? 2 : 3

  return (
    <div className="modal compare-modal">
      <div className="modal-header">
        <div>
          <div style={{fontSize:13}}>
            对比 {n} 张 · {linked ? '联动 (500% 对鸟眼/鸟身/中心)' : '独立操作'}
          </div>
          <div style={{fontSize:11, color:'var(--muted)', marginTop:2}}>
            点格子标题栏加入多选(图片区不受影响,可自由拖动) · 全选 A/O · 删选 D/J · 删除全部 P · 撤销 Z · Finder R/U · 联动 S/K · 看差异 V · 0 重置 · Esc 关闭
          </div>
        </div>
        <div style={{display:'flex', gap:8, alignItems:'center'}}>
          {pickedIds.size > 0 ? (
            <>
              <span style={{fontSize:12, color:'var(--accent)'}}>已选 {pickedIds.size}</span>
              <button onClick={pickAll} title="全选 (A / O)">全选</button>
              <button onClick={invertPick}>反选</button>
              <button onClick={clearPick} title="清空选择 (Esc)">清空</button>
              <button className="danger" onClick={() => { onBatchDelete?.(pickedShots); clearPick() }}
                title="按当前删除模式删选中 (D / J)">{`删除 (${pickedIds.size})`}</button>
              <button className={allPickedRefined ? 'success' : 'success-outline'}
                onClick={() => toggleTag(REFINE_TAG, pickedShots, allPickedRefined)}
                title={allPickedRefined ? '取消选中照片的「精修」标签' : '给选中的照片加「精修」标签'}>
                {allPickedRefined ? `取消精修 (${pickedIds.size})` : `精修 (${pickedIds.size})`}
              </button>
              <button className={allPickedKept ? 'keep' : 'keep-outline'}
                onClick={() => toggleTag(KEEP_TAG, pickedShots, allPickedKept)}
                title={allPickedKept ? '取消选中照片的「保留」标签' : '给选中的照片加「保留」标签'}>
                {allPickedKept ? `取消保留 (${pickedIds.size})` : `保留 (${pickedIds.size})`}
              </button>
              <button onClick={() => { onBatchRemove?.(pickedShots); clearPick() }}
                title="把选中从对比里移出,不删文件">移出对比 ({pickedIds.size})</button>
            </>
          ) : (
            <>
              <button onClick={pickAll} title="全选所有对比中的图 (A / O)">A 全选</button>
              <button className={allPickableRefined ? 'success' : 'success-outline'}
                onClick={() => toggleTag(REFINE_TAG, pickableShots, allPickableRefined)}
                title={allPickableRefined ? '取消全部对比照片的「精修」标签' : '给全部对比中的照片加「精修」标签'}>
                {allPickableRefined ? '取消精修全部' : '精修全部'}
              </button>
              <button className={allPickableKept ? 'keep' : 'keep-outline'}
                onClick={() => toggleTag(KEEP_TAG, pickableShots, allPickableKept)}
                title={allPickableKept ? '取消全部对比照片的「保留」标签' : '给全部对比中的照片加「保留」标签'}>
                {allPickableKept ? '取消保留全部' : '保留全部'}
              </button>
              <button className="danger" onClick={() => onBatchDelete?.(pickableShots)}
                title="按当前删除模式删除所有对比中的图 (P)">{`删除全部 (${pickableShots.length})`}</button>
            </>
          )}
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginRight: 4 }}>
            <span style={{ fontSize: 12, color: 'var(--muted)' }}>曝光</span>
            <input
              type="range" min={-1.5} max={1.5} step={0.1} value={exposure}
              onChange={(e) => onExposureInput(Number(e.target.value))}
              style={{ width: 120 }}
              title="仅预览,不影响原图"
            />
            <span style={{
              fontSize: 12, fontVariantNumeric: 'tabular-nums', minWidth: 34, textAlign: 'right',
              color: exposure !== 0 ? 'var(--accent)' : 'var(--muted)',
            }}>
              {exposure > 0 ? '+' : ''}{exposure.toFixed(1)}
            </span>
            {exposure !== 0 && (
              <button onClick={() => setExposure(0)} style={{ padding: '2px 6px' }} title="重置曝光">⟲</button>
            )}
          </div>
          <button className={diffOn && canDiff ? 'success' : ''} disabled={!diffOn && !canDiff} onClick={toggleDiff}
            title={canDiff ? '圈出每张明显更清楚的羽毛,线越亮越值得看;眼睛不参与 (V)' : `需要 2 到 ${DIFF_MAX} 张照片`}>{diffLabel}</button>
          <button onClick={resetView}>0 重置</button>
          <button onClick={() => setLinked(v => !v)}>{linked ? '解除联动' : '开启联动'}</button>
          <button onClick={() => onUndo?.()} title="撤销上一步移走/删除 (Z)">↩ 撤销</button>
          <button onClick={onClose}>Esc 关闭</button>
        </div>
      </div>
      <div className="compare-grid" style={{ gridTemplateColumns: `repeat(${cols}, 1fr)` }}>
        {shots.map(s => {
          const stars = s.rating == null ? '未评分' : s.rating < 0
            ? '— 无鸟 —'
            : ('★'.repeat(s.rating) + '☆'.repeat(3 - s.rating))
          return (
            <div
              key={s.primary_id}
              className={'compare-cell' + (pickedIds.has(s.primary_id) ? ' picked' : '')}
            >
              <div
                className="compare-cell-head"
                onClick={(e) => {
                  if (e.target.closest('button')) return
                  if (e.nativeEvent.detail !== 1) return
                  if (s.isStackResult) return  // can't pick the synthetic stack result
                  togglePick(s.primary_id)
                }}
                title={s.isStackResult ? '堆栈结果(只展示,不参与多选)' : '点击此条加入多选'}
                style={{cursor: s.isStackResult ? 'default' : 'pointer'}}
              >
                <span style={{display:'flex', alignItems:'center', gap:6}}>
                  {s.isStackResult ? (
                    <span className="badge" style={{background:'var(--accent)', color:'#000'}}>STACK</span>
                  ) : (
                    <span className={'cmp-pick' + (pickedIds.has(s.primary_id) ? ' on' : '')}>
                      {pickedIds.has(s.primary_id) ? '✓' : ''}
                    </span>
                  )}
                  {!s.isStackResult && <span style={{color:'#ffd970'}}>{stars}</span>}
                  <span>{s.stem}</span>
                  {s.pick && <span className="badge pick-flag">P</span>}
                  {s.focus_weight != null && s.focus_weight >= 1.05 && <span className="badge focus-best">精焦</span>}
                </span>
                {!s.isStackResult && (
                  <span className="cmp-scores" title={CLARITY_TIP}>
                    {CLARITY_KEYS.map(({ key, label }) => {
                      const v = rel[s.primary_id]?.[key]
                      return (
                        <span key={key} className={v != null && v === (key === 'clarity' ? topTotal : 100) && scored.length > 1 ? 'top' : ''}>
                          {key === 'body_score' ? bodyLabel(scoredById[s.primary_id]) : label}
                          <b>{v ?? (scoreState === 'loading' ? '…' : '—')}</b>
                        </span>
                      )
                    })}
                  </span>
                )}
                {diffOn && canDiff && diff.state === 'done' && diff.items[s.primary_id] && (() => {
                  const { aligned, regions } = diff.items[s.primary_id]
                  if (!aligned) return <span className="cmp-diff">姿势不同,没法对比</span>
                  if (!regions.length) return <span className="cmp-diff">没有明显更清楚的地方</span>
                  return (
                    <button className="cmp-diff on" onClick={() => showNextDiff(s)}
                      title={'点击依次放大查看\n' + regions.map((r, i) => `第 ${i + 1} 处:细节多约 ${r.gain}%`).join('\n')}>
                      更清楚 {regions.length} 处 ›
                    </button>
                  )
                })()}
                <span style={{display:'flex', gap:6, alignItems:'center'}}>
                  {!s.isStackResult && (
                    <>
                      <button
                        className={'refine-dot' + (hasTag(s, REFINE_TAG) ? ' on' : '')}
                        onClick={(e) => { e.stopPropagation(); toggleTag(REFINE_TAG, [s], hasTag(s, REFINE_TAG)) }}
                        title={hasTag(s, REFINE_TAG) ? '已精修 · 点击取消' : '标记为精修'}
                      >精</button>
                      <button
                        className={'keep-dot' + (hasTag(s, KEEP_TAG) ? ' on' : '')}
                        onClick={(e) => { e.stopPropagation(); toggleTag(KEEP_TAG, [s], hasTag(s, KEEP_TAG)) }}
                        title={hasTag(s, KEEP_TAG) ? '已保留 · 点击取消' : '标记为保留'}
                      >保</button>
                    </>
                  )}
                  <button
                    onClick={(e) => {
                      e.stopPropagation()
                      const p = s.isStackResult
                        ? api.revealPath(s.resultPath)
                        : api.revealInFinder(s.primary_id)
                      p.catch(err => alert(err.message))
                    }}
                    style={{padding:'2px 8px', display:'inline-flex', alignItems:'center'}}
                    title="在 Finder 中显示 (R / U)"
                  ><IconFolder size={13} /></button>
                  {!s.isStackResult && (
                    <>
                      <button onClick={() => onRemove?.(s)} style={{padding:'2px 8px'}} title="从对比中移出(不删文件)">移出对比</button>
                      <button onClick={() => onDelete?.(s)} className="danger" style={{padding:'2px 8px'}}>删</button>
                    </>
                  )}
                </span>
              </div>
              <PanZoom
                src={s.imageUrl ?? api.fullUrl(s.primary_id, COMPARE_SOURCE_PX)}
                placeholder={s.imageUrl ? undefined : api.quickUrl(s.primary_id)}
                onBaseChange={(b) => handleBase(s, b)}
                transform={transformForShot(s)}
                onTransform={(nt) => reportFromShot(s, nt)}
                filter={exposureFilter}
              >
                {diffOn && canDiff && diff.items[s.primary_id]?.regions.length > 0 && (
                  // 换 key 重建图层:否则放大后浏览器只是拉伸旧图层,线会有锯齿
                  <svg key={Math.ceil(transformForShot(s)?.scale || 1)} className="diff-marks" viewBox="0 0 1 1" preserveAspectRatio="none">
                    {diff.items[s.primary_id].regions.map((r, i) => (
                      <polygon key={i} points={r.points.map(p => p.join(',')).join(' ')}
                        strokeWidth={2 / (transformForShot(s)?.scale || 1)}
                        strokeOpacity={Math.min(1, 0.4 + r.weight * 0.5 + r.gain / 200)} />
                    ))}
                  </svg>
                )}
              </PanZoom>
            </div>
          )
        })}
      </div>
      {pickedShots.length > 0 && (
        <TagQuickBar
          shots={pickedShots}
          allTags={allTags || []}
          countsByTag={countsByTag}
          onApplied={onTagsApplied}
          onClose={clearPick}
        />
      )}
    </div>
  )
}
