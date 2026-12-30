// 清晰度三项分:总分(眼睛为主)、眼睛、身体。原始分只在同一组相似照片里可比,
// 所以界面一律显示「这一组最清楚的 = 100」的相对分。
export const CLARITY_KEYS = [
  { key: 'clarity', label: '总', name: '总分' },
  { key: 'eye_score', label: '眼', name: '眼睛' },
  { key: 'body_score', label: '身', name: '身体' },
]

export const CLARITY_TIP = '100 = 这一组里最清楚的一张。总分以眼睛为主(约八成),身体为辅;「眼 —」表示看不到眼睛;「焦」表示没认出鸟,改看对焦点附近'

export function bodyLabel(shot) {
  return shot?.clarity_source === 'af' ? '焦' : '身'
}

// 给一批照片算相对分:{ primary_id: { clarity, eye_score, body_score } }
export function relativeScores(shots) {
  const max = {}
  for (const { key } of CLARITY_KEYS) max[key] = Math.max(0, ...shots.map(s => s[key] ?? 0))
  return Object.fromEntries(shots.map(s => [s.primary_id, Object.fromEntries(
    CLARITY_KEYS.map(({ key }) => [key, s[key] == null || !max[key] ? null : Math.round(100 * s[key] / max[key])]))]))
}
