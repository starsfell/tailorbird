// 清晰度三项分:总分(眼睛为主)、眼睛、身体。原始分只在同一组相似照片里可比,
// 所以界面一律显示相对分:眼、身以这一组最清楚的为 100,总分由这两项合成。
export const CLARITY_KEYS = [
  { key: 'clarity', label: '总', name: '总分' },
  { key: 'eye_score', label: '眼', name: '眼睛' },
  { key: 'body_score', label: '身', name: '身体' },
]

export const CLARITY_TIP = '眼、身:100 = 这一组里最清楚的。总分 = 眼睛 75% + 身体 25%,绿色是最高的;「眼 —」表示看不到眼睛;「焦」表示没认出鸟,改看对焦点附近'

export function bodyLabel(shot) {
  return shot?.clarity_source === 'af' ? '焦' : '身'
}

// 给一批照片算相对分:{ primary_id: { clarity, eye_score, body_score } }
// 眼、身各自跟这一批里最清楚的比;总分 = 眼 75% + 身 25%,向下取整,所以两项都 100 总分才是 100。
// 与 backend/app/core/clarity.py 的 relative_scores 保持一致。
export function relativeScores(shots) {
  const maxOf = key => Math.max(0, ...shots.map(s => s[key] ?? 0))
  const maxEye = maxOf('eye_score')
  const maxBody = maxOf('body_score')
  const pct = (v, max) => (v == null || !max ? null : Math.round(100 * v / max))
  return Object.fromEntries(shots.map(s => {
    const eye = pct(s.eye_score, maxEye)
    const body = pct(s.body_score, maxBody)
    let total = null
    if (eye != null || body != null) {
      if (!maxEye) total = body          // 这一批都看不到眼睛
      else if (!maxBody) total = eye
      else total = Math.floor((3 * (eye ?? 0) + (body ?? 0)) / 4)
    }
    return [s.primary_id, { clarity: total, eye_score: eye, body_score: body }]
  }))
}
