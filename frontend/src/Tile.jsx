import React, { memo } from 'react'
import { api } from './api.js'
import { gradeOf } from './grades.js'
import { CLARITY_TIP, bodyLabel } from './clarity.js'

const REFINE_TAG = '精修'
const KEEP_TAG = '保留'

function Stars({ n }) {
  if (n == null) return null   // 极速扫描:没算过星级
  if (n < 0) return <span className="badge">无鸟</span>
  return <span className="stars">{'★'.repeat(n)}{'☆'.repeat(3 - n)}</span>
}

// memo:上万张的网格里点选一张时,只重画变化的格子
export const Tile = memo(function Tile({ shot, selected, onToggle, onOpen, showTags = false, highlighted = false, className, largeSrc, imgStyle, onThumbLoad, scores, fullScores = false, children }) {
  const cls = ['tile']
  if (className) cls.push(className)
  if (selected) cls.push('selected')
  if (shot.is_cluster_best) cls.push('best')
  if (shot.pick) cls.push('pick')
  if (highlighted) cls.push('search-hit')
  const sharp = shot.subject_sharpness
  const sharpLabel = sharp == null ? '—' : sharp.toFixed(2)
  const eye = shot.eye_sharpness
  const eyeLabel = eye == null ? null : eye.toFixed(1)
  const aes = shot.aesthetic_score
  const aesLabel = aes == null ? null : aes.toFixed(2)
  const conf = shot.bird_confidence
  const isRefined = (shot.tags || []).some(t => t.name === REFINE_TAG)
  const isKept = (shot.tags || []).some(t => t.name === KEEP_TAG)
  const grade = gradeOf(shot)
  return (
    <div
      id={`tile-${shot.primary_id}`}
      className={cls.join(' ')}
      onClick={(e) => onToggle(shot.primary_id, e)}
      onDoubleClick={(e) => { e.stopPropagation(); onOpen && onOpen(shot) }}
      title={`${shot.stem}  ${shot.formats.join('+')}  sharp ${sharpLabel}${eyeLabel ? '  eye ' + eyeLabel : ''}${aesLabel ? '  aes ' + aesLabel : ''}`}
    >
      <img src={api.thumbUrl(shot.primary_id)} loading="lazy" alt="" style={imgStyle} draggable={false}
        onLoad={onThumbLoad} />
      {/* 大格子:缩略图先顶着,中等预览加载完再盖上去 */}
      {largeSrc && (
        <img className="tile-large" src={largeSrc} loading="lazy" alt="" style={imgStyle} draggable={false}
          onLoad={e => e.currentTarget.classList.add('loaded')} />
      )}
      <div className="tile-tl">
        <Stars n={shot.rating} />
        {shot.pick && <span className="badge pick-flag">PICK</span>}
        {shot.focus_weight != null && shot.focus_weight >= 1.05 && <span className="badge focus-best">精焦</span>}
        {shot.focus_weight != null && shot.focus_weight < 0.7 && <span className="badge focus-bad">脱焦</span>}
        {shot.is_flying && <span className="badge flying">飞</span>}
        {shot.is_over && <span className="badge over">过曝</span>}
        {shot.is_under && <span className="badge under">欠曝</span>}
      </div>
      <div className="meta">
        <span className="badge">{shot.formats.join('+')}</span>
        <span className="stem" title={shot.stem}>{shot.stem}</span>
        <span className="meta-right">
          {scores && (scores.pending || scores.clarity != null) ? (
            <span className={'badge clarity' + (scores.top ? ' top' : '')} title={CLARITY_TIP}>
              总{scores.pending ? '…' : scores.clarity}
              {fullScores && !scores.pending && (
                <>
                  <i className={scores.eye_score === 100 ? 'top' : ''}>眼{scores.eye_score ?? '—'}</i>
                  <i className={scores.body_score === 100 ? 'top' : ''}>{scores.source === 'af' ? '焦' : '身'}{scores.body_score ?? '—'}</i>
                </>
              )}
            </span>
          ) : shot.clarity_rel != null ? (
            <span className={'badge clarity' + (shot.clarity_top ? ' top' : '')}
              title={`清晰度(眼、身以组内最清楚的为 100;总分 = 眼 75% + 身 25%):总分 ${shot.clarity_rel} · 眼睛 ${shot.eye_score_rel ?? '—'} · ${bodyLabel(shot) === '焦' ? '对焦点' : '身体'} ${shot.body_score_rel ?? '—'}`}>
              总{shot.clarity_rel}
            </span>
          ) : (
            <span className="badge sharp" title="眼部锐度 / 全图锐度(旧)">{eyeLabel || sharpLabel}</span>
          )}
          {aesLabel && <span className="badge aes" title="TOPIQ 美学">{aesLabel}</span>}
        </span>
      </div>
      {(grade || isRefined || isKept || (conf != null && conf > 0)) && (
        <div className="tile-tr">
          {grade && <span className="badge tag-grade" style={{ background: grade.color }} title={grade.tag}>{grade.key}</span>}
          {isRefined && <span className="badge tag-refine" title="已标「精修」">精修</span>}
          {isKept && <span className="badge tag-keep" title="已标「保留」">保留</span>}
          {conf != null && conf > 0 && (
            <span className="bird-conf" title="鸟检测置信度">{Math.round(conf * 100)}%</span>
          )}
        </div>
      )}
      {showTags && shot.tags && shot.tags.length > 0 && (
        <div className="tile-tags">
          {shot.tags.slice(0, 4).map(t => (
            <span key={t.id} className="tile-tag" style={t.color ? { background: t.color, color:'#0a1612' } : undefined}>{t.name}</span>
          ))}
          {shot.tags.length > 4 && <span className="tile-tag more">+{shot.tags.length - 4}</span>}
        </div>
      )}
      {children}
    </div>
  )
})
