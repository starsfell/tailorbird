import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from './api.js'
import { Grid } from './Grid.jsx'
import { Clusters } from './Clusters.jsx'
import { DetailView } from './DetailView.jsx'
import { Compare } from './Compare.jsx'
import { SimilarView } from './SimilarView.jsx'
import { TagBatchDialog } from './TagBatchDialog.jsx'
import { TagFilterPanel } from './TagFilterPanel.jsx'
import { ExifPanel } from './ExifPanel.jsx'
import { TagCenterView } from './TagCenterView.jsx'
import { TriageView } from './TriageView.jsx'
import { StackDialog } from './StackDialog.jsx'
import { HomeView } from './HomeView.jsx'
import { PickView } from './PickView.jsx'
import { GRADES } from './grades.js'
import { FolderSelectionToolbar, useFolderSelection } from './FolderSelection.jsx'
import { ScanProgress } from './ScanProgress.jsx'

const REFINE_TAG = '精修'   // 批量打"精修"标签 / 移动到「精修」子文件夹用的固定标签名
const KEEP_TAG = '保留'     // 批量打"保留"标签用的固定标签名

const TURBO_TIP = '只出缩略图和拍摄参数,不算清晰度/相似度/星级;连拍组只按时间分。之后可用「快速扫描」或「重跑 AI」补上'

const PHASE_LABEL = {
  idle: '空闲',
  scanning: '扫描目录…',
  analyzing: '抽预览/算清晰度',
  clustering: '聚类连拍',
  scoring: '算眼睛/身体清晰度',
  ai_analyzing: 'AI 分析',
  done: '完成',
  cancelled: '已停止',
  error: '出错',
}

// 等后台扫描/AI 结束,返回最终 phase。电脑睡眠/唤醒时偶尔一次请求失败不代表扫描停了,
// 连续失败约 30 秒才放弃;'idle' 说明后端重启过,之前的任务已经不在了。
async function waitForScan() {
  let failures = 0
  while (true) {
    await new Promise(r => setTimeout(r, 1500))
    try {
      const { phase } = await api.scanStatus()
      failures = 0
      if (['done', 'error', 'cancelled', 'idle'].includes(phase)) return phase
    } catch (e) {
      if (++failures >= 20) return 'error'
    }
  }
}

export default function App() {
  const [view, setView] = useState('home')   // 'home' 引导首页 | 'workspace' 挑片工作区
  // 记录后台正在扫描哪个目录(而不是"是否有扫描在跑"),这样切到别的已扫描目录时
  // 网格不会被误清空 —— 只有正在看"正在扫描的那个目录"时才显示进度、不显示残留数据。
  const scanningFolderRef = useRef(null)
  const [folder, setFolder] = useState('')
  const folderRef = useRef(folder)   // 供扫描后台任务结束时判断"用户是否还在看这个目录"
  useEffect(() => { folderRef.current = folder }, [folder])
  const [pickedFiles, setPickedFiles] = useState([])   // 用"选文件"挑出的文件子集
  const [openMenuOpen, setOpenMenuOpen] = useState(false)   // "打开 ▾" 下拉是否展开
  const [undoMenuOpen, setUndoMenuOpen] = useState(false)   // "撤销 ▾" 历史面板是否展开
  const [subsetStems, setSubsetStems] = useState(new Set())   // 子集扫描后只看刚扫描的这些 stem;空=看整目录
  const [tab, setTab] = useState('grid')
  const [handMode, setHandMode] = useState(() => localStorage.getItem('birdye_hand') || 'left')   // 'left'=左手键 'right'=左撇子右手键
  useEffect(() => { localStorage.setItem('birdye_hand', handMode) }, [handMode])
  // 各动作两套键, 按当前手别取一个用于按钮/帮助提示(快捷键监听两套始终都生效)
  const HK = handMode === 'right'
    ? { all: 'O', clear: 'M', best: 'N', del: 'J', delAll: 'P', compare: 'L', tag: ';', stack: 'S', finder: 'U' }
    : { all: 'A', clear: 'M', best: 'B', del: 'D', delAll: 'P', compare: 'C', tag: 'T', stack: 'S', finder: 'R' }
  const [scanStatus, setScanStatus] = useState(null)
  const [shots, setShots] = useState([])
  const [shotsBeforeTagFilter, setShotsBeforeTagFilter] = useState([])
  const [total, setTotal] = useState(0)
  const [selected, setSelected] = useState(new Set())
  const [filter, setFilter] = useState({ min_sharpness: 0, only_cluster_best: false, min_stars: 0, only_pick: false })
  const [category, setCategory] = useState(null)   // 'no-bird' | 'oof' | 'over' | 'under' | 'zero' | 'flying' | 'best-focus' | null
  const [tagFilter, setTagFilter] = useState(new Set())   // Set<tag_id>
  const [tagFilterMode, setTagFilterMode] = useState('or')   // 'or' | 'and'
  const [tagFilterNegate, setTagFilterNegate] = useState(false)  // 开启后:显示"不含这些标签"的 shot
  const [allTags, setAllTags] = useState([])
  const [tagsTick, setTagsTick] = useState(0)
  const [tagPanelExpanded, setTagPanelExpanded] = useState(() => {
    try { return localStorage.getItem('tagPanelExpanded') !== '0' } catch { return true }
  })
  useEffect(() => {
    try { localStorage.setItem('tagPanelExpanded', tagPanelExpanded ? '1' : '0') } catch {}
  }, [tagPanelExpanded])
  const [exifPanelExpanded, setExifPanelExpanded] = useState(() => {
    try { return localStorage.getItem('exifPanelExpanded') !== '0' } catch { return true }
  })
  useEffect(() => {
    try { localStorage.setItem('exifPanelExpanded', exifPanelExpanded ? '1' : '0') } catch {}
  }, [exifPanelExpanded])
  const [statusFilter, setStatusFilter] = useState(new Set())   // Set<string> of STATUS_GROUPS ids
  const [statusCounts, setStatusCounts] = useState({})            // {[id]: number}
  const [sortBy, setSortBy] = useState(() => {
    try { return localStorage.getItem('sortBy') || 'shot_at' } catch { return 'shot_at' }
  })
  const [sortOrder, setSortOrder] = useState(() => {
    try { return localStorage.getItem('sortOrder') || 'asc' } catch { return 'asc' }
  })
  useEffect(() => { try { localStorage.setItem('sortBy', sortBy) } catch {} }, [sortBy])
  useEffect(() => { try { localStorage.setItem('sortOrder', sortOrder) } catch {} }, [sortOrder])
  const [busy, setBusy] = useState(false)
  const [pairDelete, setPairDelete] = useState(true)
  const [deleteMode, setDeleteMode] = useState('move')  // 'trash' | 'move' (move is safer)
  const [subfolderName, setSubfolderName] = useState('ToReview')
  const [preset, setPreset] = useState('intermediate')
  const [folders, setFolders] = useState([])
  const [folderActionBusy, setFolderActionBusy] = useState(false)
  const folderSelection = useFolderSelection(folders)
  const [detail, setDetail] = useState(null)
  const [compare, setCompare] = useState(null)
  const [pickIds, setPickIds] = useState(new Set())   // 选片页这一批(网格多选后按 Y 带进来)
  // 从选片页回到网格时,网格滚到这一批的最后一张(网格切走会卸载,滚动位置会丢)
  const [gridFocusIds, setGridFocusIds] = useState(null)
  const prevTabRef = useRef(tab)
  useEffect(() => {
    if (prevTabRef.current === 'pick' && tab === 'grid' && pickIds.size > 0) setGridFocusIds(new Set(pickIds))
    prevTabRef.current = tab
  }, [tab])
  // 选片页里标为「未选中」的:只是从选片里藏起来,不删、不打标签;换一批/换文件夹就清空
  const [pickRejected, setPickRejected] = useState(new Set())
  useEffect(() => { setPickIds(new Set()); setPickRejected(new Set()) }, [folder])
  const onRejectPick = (ids, rejected) => {
    setPickRejected(prev => {
      const next = new Set(prev)
      for (const id of ids) rejected ? next.add(id) : next.delete(id)
      return next
    })
    setSelected(prev => {
      const next = new Set(prev)
      for (const id of ids) next.delete(id)
      return next
    })
  }
  const [similarTick, setSimilarTick] = useState(0)   // bump to force SimilarView re-fetch
  const [tagDialogIds, setTagDialogIds] = useState(null)  // Set<id> | null
  const [stackDialogOpen, setStackDialogOpen] = useState(false)
  const [undoHistory, setUndoHistory] = useState([])   // 最近几批移走/删除操作,供撤销面板用

  const refreshUndoHistory = useCallback(async () => {
    try {
      const { batches } = await api.undoHistory(5)
      setUndoHistory(batches || [])
    } catch (e) { /* 静默失败即可,不影响主流程 */ }
  }, [])

  const refreshFolders = useCallback(async () => {
    try {
      const { folders } = await api.listFolders()
      setFolders(folders || [])
      setFolder(current => current || folders?.[0]?.path || '')
    } catch (e) { console.error(e) }
  }, [])

  const shotsRequestRef = useRef(0)
  const refreshShots = useCallback(async () => {
    if (folderRef.current !== folder) return
    const request = ++shotsRequestRef.current
    if (!folder) {
      setShots([]); setShotsBeforeTagFilter([]); setTotal(0); setStatusCounts({})
      return
    }
    // 只有当前正在看"正在被扫描的那个目录"时才清空网格只显示进度;
    // 扫描其它目录时不影响这里的浏览/删除/打标签。
    if (scanningFolderRef.current && scanningFolderRef.current === folder) {
      setShots([]); setShotsBeforeTagFilter([]); setTotal(0); return
    }
    try {
      const r = await api.listShots({ folder, min_sharpness: filter.min_sharpness, only_cluster_best: filter.only_cluster_best, sort_by: sortBy, sort_order: sortOrder, include_deleted: false })
      // 切目录/筛选后,晚到的旧请求不能覆盖当前网格。
      if (request !== shotsRequestRef.current || folderRef.current !== folder) return
      let items = r.items
      // 子集视图: 只保留刚用"选文件"扫描的那几张(按 stem 匹配)
      if (subsetStems.size > 0) items = items.filter(s => subsetStems.has(s.stem))
      const datasetTotal = subsetStems.size > 0 ? items.length : r.total
      if (filter.min_stars > 0) items = items.filter(s => (s.rating ?? -1) >= filter.min_stars)
      if (filter.only_pick) items = items.filter(s => s.pick)
      if (category === 'no-bird') items = items.filter(s => s.rating === -1)
      else if (category === 'oof') items = items.filter(s => s.focus_weight != null && s.focus_weight < 0.7)
      else if (category === 'over') items = items.filter(s => s.is_over)
      else if (category === 'under') items = items.filter(s => s.is_under)
      else if (category === 'zero') items = items.filter(s => s.rating === 0)
      else if (category === 'flying') items = items.filter(s => s.is_flying)
      else if (category === 'best-focus') items = items.filter(s => s.focus_weight != null && s.focus_weight >= 1.05)
      // Counts shown next to status rows are computed BEFORE statusFilter is
      // applied, so toggling one doesn't zero out the others.
      const counts = { 'star-3':0,'star-2':0,'star-1':0,'star-0':0,'no-bird':0,
                       pick:0, 'focus-best':0, 'focus-off':0, flying:0, over:0, under:0 }
      for (const s of items) {
        if (s.rating === 3) counts['star-3']++
        else if (s.rating === 2) counts['star-2']++
        else if (s.rating === 1) counts['star-1']++
        else if (s.rating === 0) counts['star-0']++
        else if (s.rating === -1) counts['no-bird']++
        if (s.pick) counts.pick++
        if (s.focus_weight != null && s.focus_weight >= 1.05) counts['focus-best']++
        if (s.focus_weight != null && s.focus_weight < 0.8) counts['focus-off']++
        if (s.is_flying) counts.flying++
        if (s.is_over) counts.over++
        if (s.is_under) counts.under++
      }
      setStatusCounts(counts)
      // Status virtual filters (OR within set — any selected status matches)
      if (statusFilter.size > 0) {
        items = items.filter(s => {
          for (const id of statusFilter) {
            if (id === 'star-3' && s.rating === 3) return true
            if (id === 'star-2' && s.rating === 2) return true
            if (id === 'star-1' && s.rating === 1) return true
            if (id === 'star-0' && s.rating === 0) return true
            if (id === 'no-bird' && s.rating === -1) return true
            if (id === 'pick' && s.pick) return true
            if (id === 'focus-best' && s.focus_weight != null && s.focus_weight >= 1.05) return true
            if (id === 'focus-off' && s.focus_weight != null && s.focus_weight < 0.8) return true
            if (id === 'flying' && s.is_flying) return true
            if (id === 'over' && s.is_over) return true
            if (id === 'under' && s.is_under) return true
          }
          return false
        })
      }
      setShotsBeforeTagFilter(items)
      if (tagFilter.size > 0) {
        const matchAnd = (s) => {
          const ids = new Set((s.tags || []).map(t => t.id))
          for (const id of tagFilter) if (!ids.has(id)) return false
          return true
        }
        const matchOr = (s) => (s.tags || []).some(t => tagFilter.has(t.id))
        const match = tagFilterMode === 'and' ? matchAnd : matchOr
        items = items.filter(s => tagFilterNegate ? !match(s) : match(s))
      }
      setShots(items)
      setTotal(datasetTotal)
    } catch (e) { console.error(e) }
  }, [folder, filter, category, tagFilter, tagFilterMode, tagFilterNegate, statusFilter, sortBy, sortOrder, subsetStems])
  const refreshShotsRef = useRef(refreshShots)
  useEffect(() => { refreshShotsRef.current = refreshShots }, [refreshShots])

  useEffect(() => { refreshFolders() }, [refreshFolders])
  useEffect(() => { refreshShots() }, [refreshShots])
  useEffect(() => { refreshUndoHistory() }, [refreshUndoHistory])
  const gradeTagsEnsuredRef = useRef(false)
  useEffect(() => {
    api.listTags().then(async r => {
      const tags = r.tags || []
      // 等级标签预先建好,侧栏里还没打过分也能看到 A-D 四行
      const missing = GRADES.filter(g => !tags.some(t => t.name === g.tag))
      if (missing.length && !gradeTagsEnsuredRef.current) {
        gradeTagsEnsuredRef.current = true   // 只尝试一次,建失败也不反复刷
        await Promise.all(missing.map(g => api.createTag(g.tag).catch(() => {})))
        setTagsTick(t => t + 1)
        return
      }
      setAllTags(tags)
    }).catch(() => {})
  }, [tagsTick])

  const pickShots = useMemo(() => shots.filter(s => pickIds.has(s.primary_id)), [shots, pickIds])
  // 快捷键里的全选/选非最佳/全选删除/Space 只作用于当前页面能看到的那批
  const pickKeptShots = useMemo(() => pickShots.filter(s => !pickRejected.has(s.primary_id)), [pickShots, pickRejected])
  const viewShots = tab === 'pick' ? pickKeptShots : shots

  const countsByTag = useMemo(() => {
    const m = new Map()
    for (const s of shots) for (const t of (s.tags || [])) m.set(t.id, (m.get(t.id) || 0) + 1)
    return m
  }, [shots])
  // 当前文件夹里打过的标签(不受标签筛选影响),侧栏「自定义」只列这些
  const folderTagIds = useMemo(() => {
    const ids = new Set()
    for (const s of shotsBeforeTagFilter) for (const t of (s.tags || [])) ids.add(t.id)
    return ids
  }, [shotsBeforeTagFilter])

  // 选中的照片是否「全部」已带某标签 → 决定按钮是"取消"(实心)还是"添加"(空心)。
  const [allSelectedRefined, allSelectedKept] = useMemo(() => {
    if (selected.size === 0) return [false, false]
    const sel = shots.filter(s => selected.has(s.primary_id))
    if (sel.length === 0) return [false, false]
    const everyHas = (name) => sel.every(s => (s.tags || []).some(t => t.name === name))
    return [everyHas(REFINE_TAG), everyHas(KEEP_TAG)]
  }, [shots, selected])

  // Continuous poll of scan status — works regardless of who started the run
  useEffect(() => {
    let cancelled = false
    let lastPhase = null
    const tick = async () => {
      try {
        const s = await api.scanStatus()
        if (cancelled) return
        setScanStatus(s)
        if (lastPhase && lastPhase !== 'done' && lastPhase !== 'error' && s.phase === 'done') {
          refreshShots()
        }
        lastPhase = s.phase
      } catch (e) {}
      if (!cancelled) setTimeout(tick, 1000)
    }
    tick()
    return () => { cancelled = true }
  }, [refreshShots])

  const stemOf = (p) => (p.split('/').pop() || '').replace(/\.[^.]+$/, '')

  // 开始一次新扫描前: 清空网格 + 进入"扫描中"状态, 这样工作区只显示进度不显示残留
  const beginFreshScan = (target) => {
    scanningFolderRef.current = target
    setSubsetStems(new Set()); setSelected(new Set())
    setShots([]); setShotsBeforeTagFilter([]); setTotal(0)
  }

  const onScan = async (mode = 'ai', folderArg = null) => {
    const target = (folderArg ?? folder).trim()
    if (!target) return
    beginFreshScan(target)
    setBusy(true)
    try { await api.startScan(target, mode) }
    catch (e) { scanningFolderRef.current = null; alert('扫描启动失败: ' + e.message); setBusy(false); return }
    await waitForScan()
    scanningFolderRef.current = null
    setBusy(false)
    // 扫描完成时用户可能已经切到别的目录看;只有还在看这个目录才需要刷新它。
    if (folderRef.current === target) await refreshShotsRef.current()
    await refreshFolders()
  }

  const onScanFiles = async (mode = 'ai', filesArg = null, folderArg = null) => {
    const files = filesArg ?? pickedFiles
    if (!files.length) return
    const target = folderArg ?? folder
    beginFreshScan(target)
    setBusy(true)
    try { await api.startScanFiles(files, mode) }
    catch (e) { scanningFolderRef.current = null; alert('扫描启动失败: ' + e.message); setBusy(false); return }
    const phase = await waitForScan()
    scanningFolderRef.current = null
    const stillHere = folderRef.current === target
    if (phase === 'done') {
      // 扫描成功: 清空已选, 切到"只看刚扫描的这几张"子集视图
      const stems = new Set(files.map(stemOf))
      setPickedFiles([])
      if (stillHere) setSubsetStems(stems)   // 触发 refreshShots(经依赖变化), 故不在此手动刷新 shots
      setBusy(false); await refreshFolders()
      return
    }
    // 失败/取消: 保留已选以便重试
    setBusy(false)
    if (stillHere) await refreshShotsRef.current()
    await refreshFolders()
  }

  // ── 首页(引导页)入口 ───────────────────────────────────────────────
  // 新建任务 = 选文件夹/文件 → 进入工作区并开始扫描; 历史 = 直接打开已扫描目录
  const onHomePickFolder = async (mode = 'ai') => {
    let r
    try { r = await api.pickFolder() } catch (e) { alert('打开选择框失败: ' + e.message); return }
    if (!r.path) return
    setFolder(r.path); setPickedFiles([]); setSubsetStems(new Set()); setView('workspace')
    const known = folders.some(f => f.path === r.path)
    if (!known) await onScan(mode, r.path)   // 新文件夹才扫描; 已扫过的直接打开
  }

  const onHomePickFiles = async (mode = 'ai') => {
    let r
    try { r = await api.pickFiles() } catch (e) { alert('打开选择框失败: ' + e.message); return }
    if (!r.files || !r.files.length) return
    setPickedFiles(r.files)
    if (r.folder) setFolder(r.folder)
    setView('workspace')
    await onScanFiles(mode, r.files, r.folder)
  }

  const onOpenTask = (path) => { setFolder(path); setPickedFiles([]); setSubsetStems(new Set()); setView('workspace') }

  const onManageFolders = async (ids, action) => {
    if (!ids.length || busy || folderActionBusy) return []
    const targets = folders.filter(f => ids.includes(f.id))
    if (action === 'delete' && !window.confirm(
      `删除 ${targets.length} 个目录的信息?\n${targets.map(f => '· ' + f.path.replace(/^.*\//, '')).join('\n')}\n\n将移除照片记录、标签关联、撤销历史和缩略图缓存。磁盘上的原始照片和 XMP 文件保留。`
    )) return []
    setFolderActionBusy(true)
    try {
      const results = await Promise.allSettled(targets.map(f => action === 'delete'
        ? api.deleteFolder(f.id)
        : api.setFolderComplete(f.id, action === 'complete')))
      const succeeded = targets.filter((_, i) => results[i].status === 'fulfilled')
      if (action === 'delete') {
        if (succeeded.some(f => f.path === folderRef.current)) {
          setFolder(''); setSelected(new Set()); setSubsetStems(new Set())
          setPickedFiles([]); setDetail(null); setCompare(null)
        }
        setTagsTick(t => t + 1)
        await refreshUndoHistory()
      }
      await refreshFolders()
      if (action === 'delete') await refreshShotsRef.current()
      const failures = targets.flatMap((f, i) => results[i].status === 'rejected'
        ? [`${f.path.replace(/^.*\//, '')}: ${results[i].reason.message}`] : [])
      if (failures.length) alert(`已处理 ${succeeded.length} 个目录,${failures.length} 个失败:\n${failures.join('\n')}`)
      return succeeded.map(f => f.id)
    } finally { setFolderActionBusy(false) }
  }

  const onCancelScan = async () => {
    try { await api.cancelScan() } catch (e) { /* 扫描可能刚好结束,忽略 */ }
  }

  const onPickFolder = async () => {
    try {
      const r = await api.pickFolder()
      if (r.path) { setFolder(r.path); setPickedFiles([]); setSubsetStems(new Set()) }
    } catch (e) { alert('打开选择框失败: ' + e.message) }
  }

  const onPickFiles = async () => {
    try {
      const r = await api.pickFiles()
      if (r.files && r.files.length) {
        setPickedFiles(r.files)
        if (r.folder) setFolder(r.folder)   // 让"已扫描目录"等视图能对上父目录
      }
    } catch (e) { alert('打开选择框失败: ' + e.message) }
  }

  const onRerunAi = async () => {
    setBusy(true)
    try { await api.recompute(folder, true, preset) }
    catch (e) { alert('AI 启动失败: ' + e.message); setBusy(false); return }
    await waitForScan()
    setBusy(false); await refreshShots()
  }

  const onScoreClarity = async () => {
    setBusy(true)
    try { await api.clarityFolder(folder) }
    catch (e) { alert('算清晰度启动失败: ' + e.message); setBusy(false); return }
    await waitForScan()
    setBusy(false); await refreshShotsRef.current()
  }

  const onApplyPreset = async (p) => {
    setPreset(p)
    try {
      await api.applyPreset(folder, p)
      await refreshShots()
    } catch (e) { alert('预设应用失败: ' + e.message) }
  }

  // 返回 true = 文件已处理；false = 用户取消或失败。调用方据此决定是否更新本地 UI 状态。
  const onDelete = async (overrideIds) => {
    const ids = overrideIds ? Array.from(overrideIds) : Array.from(selected)
    if (ids.length === 0) return false
    const verb = deleteMode === 'move' ? `移到 "${subfolderName}" 子文件夹` : '送入废纸篓'
    const ok = window.confirm(`将 ${ids.length} 张${verb}${pairDelete ? '(含 ARW/HIF 配对)' : ''}?`)
    if (!ok) return false
    try {
      const r = await api.deletePhotos(ids, pairDelete, deleteMode, subfolderName)
      setSelected(prev => { const next = new Set(prev); ids.forEach(i => next.delete(i)); return next })
      await refreshShots()
      await refreshUndoHistory()
      setSimilarTick(t => t + 1)
      const failed = r.failed?.length || 0
      if (failed) alert(`完成,${failed} 失败`)
      return true
    } catch (e) { alert('删除失败: ' + e.message); return false }
  }

  // 撤销最近一批移走/删除操作(不传 batchId 时后端自动挑"最近一次还没撤销过的批次")。
  // 反复调用(比如反复按 Z)会一批批往回撤,历史上至少能撤 5 步。
  const onUndo = async (batchId) => {
    try {
      const r = await api.undo(batchId ?? null)
      const restored = r.restored?.length || 0
      const failed = r.failed?.length || 0
      await refreshShots()
      await refreshUndoHistory()
      setSimilarTick(t => t + 1)
      if (restored === 0 && failed > 0) alert(`撤销失败: ${failed} 张 - ${r.failed[0]?.error || ''}`)
      else if (failed > 0) alert(`已恢复 ${restored} 张,${failed} 张失败(${r.failed[0]?.error || ''})`)
    } catch (e) {
      if (String(e.message).startsWith('404')) alert('没有可撤销的操作了')
      else alert('撤销失败: ' + e.message)
    }
  }

  const describeUndoAction = (action) => {
    if (!action) return '操作'
    if (action === 'trash') return '送入废纸篓'
    if (action.startsWith('move:')) return `移到「${action.slice(5)}」`
    return action
  }

  const timeAgo = (at) => {
    if (!at) return ''
    const diff = Date.now() / 1000 - at
    if (diff < 60) return '刚刚'
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`
    return `${Math.floor(diff / 86400)} 天前`
  }

  // 切换选中照片的某个标签:remove=true 取消,否则添加(标签不存在后端会自动建)。
  const onToggleTag = async (tagName, remove, overrideIds) => {
    const ids = overrideIds ? Array.from(overrideIds) : Array.from(selected)
    if (ids.length === 0) return
    try {
      if (remove) {
        const tag = allTags.find(t => t.name === tagName)
        if (!tag) return
        await api.batchPhotoTags(ids, { remove_tag_ids: [tag.id] })
      } else {
        await api.batchPhotoTags(ids, { add_tag_names: [tagName] })
      }
      await refreshShots()
      setTagsTick(t => t + 1)
    } catch (e) { alert('标签操作失败: ' + e.message) }
  }

  // 侧边栏标签树的 + 图标:把某个具体标签一键加到当前网格已选中的照片上。
  const onQuickAddTagToSelected = async (tagId) => {
    const ids = Array.from(selected)
    if (ids.length === 0) return
    // 等级互斥:走 onGrade,顺手去掉其它等级
    const grade = GRADES.find(g => g.tag === allTags.find(t => t.id === tagId)?.name)
    if (grade) return onGrade(ids, grade.key)
    try {
      await api.batchPhotoTags(ids, { add_tag_ids: [tagId] })
      await refreshShots()
      setTagsTick(t => t + 1)
    } catch (e) { alert('标签操作失败: ' + e.message) }
  }

  // 选片等级:四个等级互斥。gradeKey=null 清除等级;否则打上该等级并去掉其它等级。
  const onGrade = async (ids, gradeKey) => {
    if (!ids || ids.length === 0) return
    const target = GRADES.find(g => g.key === gradeKey)
    const removeIds = GRADES
      .filter(g => g !== target)
      .map(g => allTags.find(t => t.name === g.tag)?.id)
      .filter(id => id != null)
    if (!target && removeIds.length === 0) return
    try {
      await api.batchPhotoTags(ids, {
        add_tag_names: target ? [target.tag] : [],
        remove_tag_ids: removeIds,
      })
      await refreshShots()
      setTagsTick(t => t + 1)
    } catch (e) { alert('等级操作失败: ' + e.message) }
  }

  // 网格多选 → 选片页;已在选片页则回网格。没选也能回到上一批。
  const openPick = () => {
    if (tab === 'pick') { setTab('grid'); return }
    if (selected.size > 0) {
      setPickIds(new Set(selected))
      setPickRejected(new Set())
      setSelected(new Set())
    }
    setTab('pick')
  }

  // 把所有带「精修」标签的照片移动到各自源目录下的「精修」子文件夹(没有就自动建)。
  const onMoveRefineToSubfolder = async () => {
    const tag = allTags.find(t => t.name === REFINE_TAG)
    if (!tag) { alert(`还没有任何「${REFINE_TAG}」标签的照片`); return }
    const ok = window.confirm(
      `把所有带「${REFINE_TAG}」标签的照片移动到各自目录下的「${REFINE_TAG}」子文件夹?\n(子文件夹不存在会自动创建,含 ARW/HIF 配对)`
    )
    if (!ok) return
    try {
      const r = await api.moveTagToSubfolder(tag.id)
      const moved = r.moved?.length || 0
      const failed = r.failed?.length || 0
      await refreshShots()
      await refreshUndoHistory()
      setSimilarTick(t => t + 1)
      if (moved === 0 && failed === 0) { alert(`没有可移动的「${REFINE_TAG}」照片`); return }
      alert(`已移动 ${moved} 个文件到「${REFINE_TAG}」子文件夹` + (failed ? `,失败 ${failed} 个` : ''))
    } catch (e) { alert('移动失败: ' + e.message) }
  }

  const onWriteXmp = async () => {
    const ids = selected.size > 0
      ? Array.from(selected)
      : shots.filter(s => s.rating != null && s.rating >= 0).map(s => s.primary_id)
    if (ids.length === 0) return alert('没有可写的对象')
    const ok = window.confirm(`将 ${ids.length} 张的星级/Pick/Label 写回 XMP(原文件)?`)
    if (!ok) return
    try {
      const r = await api.writeXmp(ids)
      alert(`已写入 ${r.updated.length} 个,失败 ${r.failed.length}`)
    } catch (e) { alert('写 EXIF 失败: ' + e.message) }
  }

  const openDetail = (shot, list = shots) => {
    const i = Math.max(0, list.findIndex(s => s.primary_id === shot.primary_id))
    setDetail({ list, index: i })
  }

  const openCompare = () => {
    const list = shots.filter(s => selected.has(s.primary_id))
    if (list.length < 1) { alert('请先选照片'); return }
    const final = list.length > 9
      ? [...list].sort((a, b) => (a.shot_at ?? Infinity) - (b.shot_at ?? Infinity) || a.stem.localeCompare(b.stem)).slice(0, 9)
      : list
    setCompare(final)
    // 打开对比后清空"已选":不管下一次关对比走哪条路径(Esc/移出对比自动关/删剩下),
    // 再回到网格点别的图,下次 C 进对比就只看新选,不带旧组。
    setSelected(new Set())
  }

  useEffect(() => {
    const onKey = (e) => {
      if (view === 'home') return
      if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return
      if (detail || compare) return
      if (tagDialogIds) {
        if (e.key === 'Escape') { e.preventDefault(); setTagDialogIds(null) }
        return
      }
      if (stackDialogOpen) return
      // 左手键(A/D/C/T/B/R…)与右手键(L/J/K/;/N/U…)双套并行,方便左撇子右手操作。
      const k = e.key.toLowerCase()
      if (k === 'y') { e.preventDefault(); openPick(); return }   // 选片页 进/出
      if (tab === 'pick' && !e.metaKey && !e.ctrlKey && /^[0-4]$/.test(e.key)) {   // 选片等级 1-4=A-D, 0 清除
        if (selected.size === 0) return
        e.preventDefault()
        const ids = Array.from(selected)
        const g = e.key === '0' ? null : GRADES[Number(e.key) - 1]
        // 选中的全都已是这个等级 → 再按一次取消
        const allHave = g && ids.every(id => (viewShots.find(s => s.primary_id === id)?.tags || []).some(t => t.name === g.tag))
        onGrade(ids, g && !allHave ? g.key : null)
        return
      }
      if (tab === 'pick' && k === 'x' && !e.metaKey && !e.ctrlKey) {   // 选中的标为未选中(已是未选中则恢复)
        if (selected.size === 0) return
        e.preventDefault()
        const ids = Array.from(selected)
        onRejectPick(ids, !ids.every(id => pickRejected.has(id)))
        return
      }
      if (k === 'a' || k === 'o') { e.preventDefault(); setSelected(new Set(viewShots.map(s => s.primary_id))) }   // 全选
      else if (e.key === 'Escape') { setSelected(new Set()) }
      else if (k === 'm') { e.preventDefault(); setSelected(new Set()) }   // 清空
      else if (k === 'b' || k === 'n') {   // 选非最佳
        const ids = viewShots.filter(s => s.cluster_id != null && !s.is_cluster_best).map(s => s.primary_id)
        setSelected(new Set(ids))
      }
      else if (k === 'p') { e.preventDefault(); onDelete(new Set(viewShots.map(s => s.primary_id))) }   // 全选删除(删全部当前可见,有二次确认)
      else if (k === 'd' || k === 'j') { e.preventDefault(); onDelete() }   // 删除
      else if (k === 'z') { e.preventDefault(); onUndo() }   // 撤销上一步移走/删除
      else if (k === 'c' || k === 'l') { e.preventDefault(); openCompare() }   // 对比
      else if (k === 't' || e.key === ';') {   // 打标签
        if (selected.size > 0) { e.preventDefault(); setTagDialogIds(new Set(selected)) }
      }
      else if (k === 's') {   // 堆栈(仅左手键)
        if (selected.size >= 2) { e.preventDefault(); setStackDialogOpen(true) }
      }
      else if (k === 'r' || k === 'u') {   // Finder
        if (selected.size > 0) {
          e.preventDefault()
          const firstId = [...selected][0]
          api.revealInFinder(firstId).catch(err => alert('打开 Finder 失败: ' + err.message))
        }
      }
      else if (e.key === ' ') {
        e.preventDefault()
        const first = viewShots.find(s => selected.has(s.primary_id))
        if (first) openDetail(first, viewShots)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [view, shots, selected, detail, compare, tagDialogIds, stackDialogOpen, tab, viewShots, allTags])

  const scanActive = ['scanning', 'analyzing', 'clustering', 'scoring', 'ai_analyzing'].includes(scanStatus?.phase)
  const phaseLabel = scanStatus?.turbo && scanStatus.phase === 'analyzing'
    ? '抽预览/读参数' : PHASE_LABEL[scanStatus?.phase]
  const statusText = [
    scanStatus
      ? `${PHASE_LABEL[scanStatus.phase] || scanStatus.phase}${scanStatus.total ? ` ${scanStatus.done}/${scanStatus.total}` : ''}`
      : '',
    total ? `共 ${total} 张${shots.length !== total ? ` · 筛后 ${shots.length}` : ''}` : '',
  ].filter(Boolean).join('  ·  ')

  const handleDetailDelete = async (shot) => {
    const ok = await onDelete([shot.primary_id])
    if (!ok) return
    setDetail(prev => {
      if (!prev) return null
      const newList = prev.list.filter(s => s.primary_id !== shot.primary_id)
      return newList.length === 0 ? null : { list: newList, index: Math.min(prev.index, newList.length - 1) }
    })
  }
  const handleCompareDelete = async (shot) => {
    const ok = await onDelete([shot.primary_id])
    if (!ok) return
    setCompare(prev => prev ? prev.filter(s => s.primary_id !== shot.primary_id) : null)
  }

  const handleCompareRemove = (shot) => {
    setCompare(prev => {
      if (!prev) return null
      const next = prev.filter(s => s.primary_id !== shot.primary_id)
      return next.length === 0 ? null : next
    })
    setSelected(prev => {
      const next = new Set(prev)
      next.delete(shot.primary_id)
      return next
    })
  }

  const handleCompareBatchDelete = async (shotList) => {
    const ids = shotList.map(s => s.primary_id)
    if (ids.length === 0) return
    const ok = await onDelete(ids)
    if (!ok) return
    setCompare(prev => prev ? prev.filter(s => !ids.includes(s.primary_id)) : null)
  }

  const handleCompareBatchRemove = (shotList) => {
    const idSet = new Set(shotList.map(s => s.primary_id))
    setCompare(prev => {
      if (!prev) return null
      const next = prev.filter(s => !idSet.has(s.primary_id))
      return next.length === 0 ? null : next
    })
    setSelected(prev => {
      const next = new Set(prev)
      for (const id of idSet) next.delete(id)
      return next
    })
  }

  if (view === 'home') {
    return (
      <HomeView
        folders={folders}
        busy={busy}
        managingFolders={folderActionBusy}
        onPickFolder={onHomePickFolder}
        onPickFiles={onHomePickFiles}
        onOpenTask={onOpenTask}
        onManageFolders={onManageFolders}
      />
    )
  }

  return (
    <div className="app">
      <div className="topbar">
        <button className="home-back" onClick={() => { setView('home'); refreshFolders() }} title="返回首页">← 首页</button>
        <input
          type="text" value={folder} onChange={e => setFolder(e.target.value)}
          placeholder="照片目录绝对路径"
        />
        <div className={`open-dropdown${openMenuOpen ? ' open' : ''}`}>
          <button className="open-trigger" onClick={() => setOpenMenuOpen(v => !v)} title="选择要扫描的文件或文件夹">
            打开 <span className="caret">▾</span>
          </button>
          {openMenuOpen && (
            <>
              <div className="open-menu-backdrop" onClick={() => setOpenMenuOpen(false)} />
              <div className="open-menu">
                <button onClick={() => { setOpenMenuOpen(false); onPickFolder() }}>打开文件夹…</button>
                <button onClick={() => { setOpenMenuOpen(false); onPickFiles() }}>打开文件…</button>
              </div>
            </>
          )}
        </div>
        {pickedFiles.length > 0 && (
          <span className="picked-files-badge" title={pickedFiles.slice(0, 20).join('\n') + (pickedFiles.length > 20 ? `\n… 共 ${pickedFiles.length} 个` : '')}>
            已选 {pickedFiles.length} 个文件
            <button className="picked-files-clear" onClick={() => setPickedFiles([])} title="清空已选文件,改回整目录扫描">✕</button>
          </span>
        )}
        {pickedFiles.length > 0 ? (
          <>
            <button className="primary" onClick={() => onScanFiles('ai')} disabled={busy || folderActionBusy}>{busy ? '处理中…' : `扫描选中 ${pickedFiles.length} 张+AI`}</button>
            <button onClick={() => onScanFiles('fast')} disabled={busy || folderActionBusy} title="只抽预览/EXIF,跳过 AI">快速扫描选中</button>
            <button onClick={() => onScanFiles('turbo')} disabled={busy || folderActionBusy} title={TURBO_TIP}>极速扫描选中</button>
          </>
        ) : (
          <>
            <button className="primary" onClick={() => onScan('ai')} disabled={busy || folderActionBusy || !folder.trim()}>{busy ? '处理中…' : '扫描+AI'}</button>
            <button onClick={() => onScan('fast')} disabled={busy || folderActionBusy || !folder.trim()} title="只抽预览/EXIF,跳过 AI(适合非鸟摄,快很多)">快速扫描</button>
            <button onClick={() => onScan('turbo')} disabled={busy || folderActionBusy || !folder.trim()} title={TURBO_TIP}>极速扫描</button>
          </>
        )}
        {busy && (
          <button className="danger" onClick={onCancelScan} title="停止当前扫描(已分析的照片会保留)">停止</button>
        )}
        <button onClick={onScoreClarity} disabled={busy || folderActionBusy || !folder}
          title="给整个目录算总分/眼睛/身体清晰度(约每秒 7 张,算过的会跳过)。对比时会自动算那几张,不用先点这里">算清晰度</button>
        <button onClick={onRerunAi} disabled={busy || folderActionBusy || !folder} title="只重跑 AI,不重新扫描">重跑 AI</button>
        {scanActive
          ? <ScanProgress status={scanStatus} label={phaseLabel} />
          : <div className="status">{statusText}</div>}
        <div className="tabs">
          <button className={tab === 'grid' ? 'active' : ''} onClick={() => setTab('grid')}>网格</button>
          <button className={tab === 'pick' ? 'active' : ''} onClick={openPick} title="网格多选后按 Y 进入选片(大格子看姿态/构图,打 A/B/C/D)">
            选片{pickIds.size > 0 ? ` ${pickKeptShots.length}` : ''}
          </button>
          <button className={tab === 'cluster' ? 'active' : ''} onClick={() => setTab('cluster')}>连拍组</button>
          <button className={tab === 'similar' ? 'active' : ''} onClick={() => setTab('similar')}>相似图片</button>
          <button className={tab === 'triage' ? 'active' : ''} onClick={() => setTab('triage')}>整理</button>
          <button className={tab === 'tags' ? 'active' : ''} onClick={() => setTab('tags')}>标签</button>
        </div>
      </div>

      {subsetStems.size > 0 && (
        <div className="subset-banner">
          <span>只看刚扫描的 {subsetStems.size} 张</span>
          <button onClick={() => setSubsetStems(new Set())} title="显示该目录全部照片">显示整个目录</button>
        </div>
      )}

      <div className={`body${(tab === 'tags' || tab === 'triage') ? ' tag-mode' : ''}`}>
        {tab === 'tags' ? (
          <TagCenterView
            allTags={allTags}
            tagFilter={tagFilter}
            setTagFilter={setTagFilter}
            filterMode={tagFilterMode}
            setFilterMode={setTagFilterMode}
            onTagsChanged={() => setTagsTick(t => t + 1)}
            selected={selected}
            setSelected={setSelected}
            onOpen={openDetail}
          />
        ) : tab === 'triage' ? (
          <TriageView
            folder={folder}
            setFolder={setFolder}
            folders={folders}
            allTags={allTags}
            onTagsChanged={() => setTagsTick(t => t + 1)}
            selected={selected}
            setSelected={setSelected}
            onOpen={openDetail}
          />
        ) : (<>
        <aside className="sidebar">
          <FolderSelectionToolbar title="已扫描目录" folders={folders} selection={folderSelection}
            disabled={busy || folderActionBusy} onManage={onManageFolders} compact />
          {folders.length === 0 && <div style={{color:'var(--muted)', fontSize:12}}>暂无</div>}
          {folders.map(f => (
            <div key={f.id} className="folder-row" style={{
              padding:'6px 8px', borderRadius:6, marginBottom:4,
              background: folderSelection.selecting && folderSelection.ids.has(f.id)
                ? 'color-mix(in srgb, var(--accent) 12%, transparent)'
                : f.path === folder ? 'var(--hover)' : 'transparent',
              cursor:'pointer', fontSize:12, wordBreak:'break-all',
              position:'relative',
            }} onClick={() => {
              if (folderSelection.selecting) { if (!busy && !folderActionBusy) folderSelection.toggle(f.id); return }
              setFolder(f.path); setSubsetStems(new Set())
            }} title={f.path}>
              {folderSelection.selecting && <input type="checkbox" className="folder-checkbox"
                aria-label={`选择目录 ${f.path.replace(/^.*\//, '')}`} checked={folderSelection.ids.has(f.id)}
                disabled={busy || folderActionBusy} onClick={e => e.stopPropagation()}
                onChange={() => folderSelection.toggle(f.id)} />}
              {!folderSelection.selecting && (
              <button
                className="folder-del"
                title="从 tailorbird 移除(不删磁盘文件)"
                disabled={busy || folderActionBusy}
                onClick={(e) => {
                  e.stopPropagation()
                  onManageFolders([f.id], 'delete')
                }}
              >×</button>
              )}
              <div style={{paddingRight: 18, marginLeft: folderSelection.selecting ? 24 : 0}}>
                {f.path.replace(/^.*\//, '')}
                <div style={{color:'var(--muted)', fontSize:11}}>{f.alive_count}/{f.photo_count} 文件</div>
                {f.completed_at && <span className="folder-completed">已完成</span>}
              </div>
            </div>
          ))}

          <h3 style={{marginTop:20}}>水平预设</h3>
          <div className="row">
            <select value={preset} onChange={e => onApplyPreset(e.target.value)}>
              <option value="beginner">新手 (宽松)</option>
              <option value="intermediate">初级 (平衡)</option>
              <option value="master">大师 (严格)</option>
            </select>
          </div>

          <h3 style={{marginTop:20}}>快速分类</h3>
          <div className="chips">
            {[
              ['全部', null],
              ['无鸟', 'no-bird'],
              ['0★', 'zero'],
              ['脱焦', 'oof'],
              ['精焦', 'best-focus'],
              ['过曝', 'over'],
              ['欠曝', 'under'],
              ['飞鸟', 'flying'],
            ].map(([label, val]) => (
              <button
                key={label}
                className={`chip${category === val ? ' active' : ''}`}
                onClick={() => setCategory(val)}
              >
                {label}
              </button>
            ))}
          </div>

          <h3 style={{marginTop:20}}>排序</h3>
          <div className="row">
            <select value={sortBy} onChange={e => setSortBy(e.target.value)} style={{flex:1}}>
              <option value="shot_at">拍摄时间</option>
              <option value="rating">星级</option>
              <option value="iso">ISO</option>
              <option value="f_number">光圈</option>
              <option value="focal_length">焦距</option>
              <option value="clarity">清晰度总分</option>
              <option value="eye_score">眼睛清晰度</option>
              <option value="body_score">身体清晰度</option>
              <option value="subject_sharpness">全图锐度(旧)</option>
              <option value="eye_sharpness">鸟眼锐度</option>
              <option value="aesthetic_score">美学</option>
              <option value="bird_confidence">鸟检置信</option>
            </select>
            <button onClick={() => setSortOrder(o => o === 'asc' ? 'desc' : 'asc')}
              title={sortOrder === 'asc' ? '升序(点切倒序)' : '降序(点切升序)'}
              style={{minWidth:36}}
            >{sortOrder === 'asc' ? '↑' : '↓'}</button>
          </div>

          <h3 style={{marginTop:20}}>筛选</h3>
          <div className="row">
            <label>最低星级</label>
            <select value={filter.min_stars} onChange={e => setFilter(f => ({...f, min_stars: Number(e.target.value)}))}>
              <option value="0">全部</option>
              <option value="1">≥ 1★</option>
              <option value="2">≥ 2★</option>
              <option value="3">3★</option>
            </select>
          </div>
          <div className="row">
            <input type="checkbox" id="pickonly" checked={filter.only_pick}
              onChange={e => setFilter(f => ({...f, only_pick: e.target.checked}))} />
            <label htmlFor="pickonly">只看 Pick</label>
          </div>
          <div className="row">
            <input type="checkbox" id="best" checked={filter.only_cluster_best}
              onChange={e => setFilter(f => ({...f, only_cluster_best: e.target.checked}))} />
            <label htmlFor="best">只看每组最佳</label>
          </div>

          <h3 style={{marginTop:20}}>删除方式</h3>
          <div className="row">
            <select value={deleteMode} onChange={e => setDeleteMode(e.target.value)}>
              <option value="move">移到子文件夹</option>
              <option value="trash">送系统废纸篓</option>
            </select>
          </div>
          {deleteMode === 'move' && (
            <>
              <div className="row">
                <label style={{flexShrink:0}}>子文件夹</label>
                <input type="text" value={subfolderName} style={{flex:1, minWidth:0}}
                  onChange={e => setSubfolderName(e.target.value)} />
              </div>
              <div className="row">
                <button
                  style={{width:'100%'}}
                  disabled={!folder || !subfolderName.trim()}
                  onClick={async () => {
                    try {
                      const { matches } = await api.findMoveTarget(folder, subfolderName.trim())
                      if (!matches || matches.length === 0) {
                        alert(`还没有移动过文件到「${subfolderName}」`)
                        return
                      }
                      // Prefer the one with files; fall back to most-recently-modified.
                      const withFiles = matches.filter(m => m.file_count > 0)
                      const pick = (withFiles[0] || matches[0]).path
                      await api.openFolder(pick)
                    } catch (e) { alert('打开失败: ' + e.message) }
                  }}
                  title="在 Finder 中打开该子文件夹"
                >
                  在 Finder 中打开
                </button>
              </div>
              <div className="row">
                <button
                  className="danger"
                  style={{width:'100%'}}
                  disabled={!folder || !subfolderName.trim()}
                  onClick={async () => {
                    try {
                      const { matches } = await api.findMoveTarget(folder, subfolderName.trim())
                      const total = (matches || []).reduce((n, m) => n + (m.file_count || 0), 0)
                      if (total === 0) {
                        alert(`「${subfolderName}」里没有文件`)
                        return
                      }
                      const ok = window.confirm(
                        `把所有「${subfolderName}」子文件夹里的 ${total} 个文件送入废纸篓?\n` +
                        `(可在系统废纸篓里恢复)`
                      )
                      if (!ok) return
                      const r = await api.emptyMoveTarget(folder, subfolderName.trim())
                      const failed = r.failed?.length || 0
                      alert(`已移入废纸篓 ${r.trashed_count} 个文件` + (failed ? `,失败 ${failed} 个` : ''))
                    } catch (e) { alert('清空失败: ' + e.message) }
                  }}
                  title={`把所有 ${subfolderName}/ 里的文件送入系统废纸篓`}
                >
                  清空 {subfolderName} 到废纸篓
                </button>
              </div>
            </>
          )}
          <div className="row">
            <input type="checkbox" id="pair" checked={pairDelete}
              onChange={e => setPairDelete(e.target.checked)} />
            <label htmlFor="pair">成对处理 ARW/HIF</label>
          </div>

          <h3 style={{marginTop:20}}>精修</h3>
          <div className="row">
            <button
              className="success"
              style={{width:'100%'}}
              onClick={onMoveRefineToSubfolder}
              title={`把所有带「${REFINE_TAG}」标签的照片移动到各自目录下的「${REFINE_TAG}」子文件夹(不存在则自动创建)`}
            >
              移动精修到子文件夹
            </button>
          </div>

          <h3 style={{marginTop:20}}>EXIF 写回</h3>
          <button onClick={onWriteXmp} style={{width:'100%'}}>
            写星级到原文件
          </button>
          <div style={{fontSize:10, color:'var(--muted)', marginTop:4}}>
            Lightroom 等可读取
          </div>

          <h3 style={{marginTop:20}}>
            快捷键
            <button onClick={() => setHandMode(m => m === 'left' ? 'right' : 'left')}
              style={{marginLeft:8, fontSize:10, padding:'1px 6px'}}
              title="切换提示:左手键 / 左撇子右手键(两套始终都能用)">
              {handMode === 'right' ? '右手' : '左手'} ⇄
            </button>
          </h3>
          <div style={{fontSize:11, color:'var(--muted)', lineHeight:1.7}}>
            单击 选 · 双击/Space 放大<br/>
            全选 {HK.all} · 删除 {HK.del} · 对比 {HK.compare}<br/>
            全选删除 {HK.delAll} · 标签 {HK.tag}<br/>
            选非最佳 {HK.best} · Finder {HK.finder}<br/>
            清空 {HK.clear} · 堆栈 {HK.stack} · 撤销 Z<br/>
            选片 Y · 等级 1/2/3/4 (A/B/C/D) · 未选中 X
          </div>
        </aside>

        <main className="main">
          {tab === 'similar' ? (
            folder
              ? <SimilarView folder={folder} selected={selected} setSelected={setSelected} onOpen={openDetail} refreshTick={similarTick} />
              : <div className="empty">请先选一个目录</div>
          ) : shots.length === 0 ? (
            <div className="empty">
              {busy
                ? '正在扫描…  熄屏没关系,但请不要合上电脑盖子'
                : folder ? '没有照片。点击扫描开始。' : '请输入照片目录路径并扫描。'}
            </div>
          ) : tab === 'grid' ? (
            <Grid shots={shots} selected={selected} setSelected={setSelected} onOpen={openDetail} focusIds={gridFocusIds} />
          ) : tab === 'pick' ? (
            pickShots.length === 0
              ? <div className="empty">在网格里多选照片后按 Y(或点「选片」)进入选片</div>
              : <PickView shots={pickShots} selected={selected} setSelected={setSelected} onOpen={openDetail} onGrade={onGrade}
                  rejectedIds={pickRejected} onReject={onRejectPick}
                  onScored={() => refreshShotsRef.current()} />
          ) : (
            <Clusters shots={shots} selected={selected} setSelected={setSelected} onOpen={openDetail} />
          )}
        </main>
        <div className="right-stack">
          <ExifPanel
            expanded={exifPanelExpanded}
            setExpanded={setExifPanelExpanded}
            focusedShot={detail ? detail.list[detail.index] : null}
            selectedShots={shots.filter(s => selected.has(s.primary_id))}
          />
          <TagFilterPanel
            expanded={tagPanelExpanded}
            setExpanded={setTagPanelExpanded}
            allTags={allTags}
            tagFilter={tagFilter}
            setTagFilter={setTagFilter}
            filterMode={tagFilterMode}
            setFilterMode={setTagFilterMode}
            negate={tagFilterNegate}
            setNegate={setTagFilterNegate}
            onTagsChanged={() => setTagsTick(t => t + 1)}
            countsByTag={countsByTag}
            folderTagIds={folderTagIds}
            viewCount={shots.length}
            onSelectAllInView={() => setSelected(new Set(shots.map(s => s.primary_id)))}
            statusFilter={statusFilter}
            setStatusFilter={setStatusFilter}
            statusCounts={statusCounts}
            selectedCount={selected.size}
            onQuickAddToSelection={onQuickAddTagToSelected}
          />
        </div>
        </>)}
      </div>

      <div className="footer">
        <div>共 {total} shot{shots.length !== total ? `,筛后 ${shots.length}` : ''}</div>
        <div>已选 {selected.size}</div>
        <div className="spacer" />
        <button onClick={() => setHandMode(m => m === 'left' ? 'right' : 'left')}
          title="切换快捷键提示:左手键 / 左撇子右手键(两套始终都能用,只切换按钮上显示哪一套)">
          {handMode === 'right' ? '⌨ 右手键' : '⌨ 左手键'}
        </button>
        <button onClick={openCompare} disabled={selected.size < 1}>{`对比 (${HK.compare})`}</button>
        <button onClick={() => setStackDialogOpen(true)} disabled={selected.size < 2}>{`堆栈 (${HK.stack})`}</button>
        <button onClick={() => setTagDialogIds(new Set(selected))} disabled={selected.size === 0}>{`+ 标签 (${HK.tag})`}</button>
        <button
          className={allSelectedRefined ? 'success' : 'success-outline'}
          onClick={() => onToggleTag(REFINE_TAG, allSelectedRefined)}
          disabled={selected.size === 0}
          title={allSelectedRefined ? '取消选中照片的「精修」标签' : '给选中的照片批量加「精修」标签'}
        >
          {allSelectedRefined ? `取消精修 (${selected.size})` : `精修 (${selected.size})`}
        </button>
        <button
          className={allSelectedKept ? 'keep' : 'keep-outline'}
          onClick={() => onToggleTag(KEEP_TAG, allSelectedKept)}
          disabled={selected.size === 0}
          title={allSelectedKept ? '取消选中照片的「保留」标签' : '给选中的照片批量加「保留」标签'}
        >
          {allSelectedKept ? `取消保留 (${selected.size})` : `保留 (${selected.size})`}
        </button>
        <button onClick={() => setSelected(new Set())} disabled={selected.size === 0}>{`清空 (${HK.clear})`}</button>
        <button className="danger" disabled={selected.size === 0} onClick={() => onDelete()} title={`删除选中 (${HK.del})`}>
          {deleteMode === 'move' ? `移走 (${selected.size})` : `废纸篓 (${selected.size})`}
        </button>
        <div className="open-dropdown" style={{display:'flex', gap:4}}>
          <button onClick={() => onUndo()} title="撤销上一步移走/删除 (Z)">{`↩ 撤销 (Z)`}</button>
          <button className="open-trigger" onClick={() => { const next = !undoMenuOpen; setUndoMenuOpen(next); if (next) refreshUndoHistory() }} title="最近几步操作,可选择撤销某一步">
            <span className="caret">▾</span>
          </button>
          {undoMenuOpen && (
            <>
              <div className="open-menu-backdrop" onClick={() => setUndoMenuOpen(false)} />
              <div className="undo-menu">
                <div style={{fontSize:11, color:'var(--muted)', padding:'0 2px 4px'}}>最近操作(最多 5 步)</div>
                {undoHistory.length === 0 && (
                  <div style={{fontSize:12, color:'var(--muted)', padding:'2px'}}>暂无可撤销的操作</div>
                )}
                {undoHistory.map(b => {
                  const pending = b.n - (b.restored_n || 0)
                  const canRestore = (b.restorable_n || 0) > 0 && pending > 0
                  return (
                    <div key={b.batch_id} className="undo-menu-item">
                      <div>
                        <div>{describeUndoAction(b.action)}</div>
                        <div style={{color:'var(--muted)', fontSize:10}}>{pending}/{b.n} 张 · {timeAgo(b.at)}</div>
                      </div>
                      <button
                        disabled={!canRestore}
                        onClick={() => { onUndo(b.batch_id); setUndoMenuOpen(false) }}
                        style={{fontSize:11, padding:'2px 8px', flexShrink:0}}
                      >
                        {pending === 0 ? '已撤销' : canRestore ? '撤销' : '不可撤销'}
                      </button>
                    </div>
                  )
                })}
              </div>
            </>
          )}
        </div>
      </div>

      {detail && <DetailView shots={detail.list} startIndex={detail.index} onClose={() => setDetail(null)} onDelete={handleDetailDelete} onUndo={onUndo} onRefresh={async () => { await refreshShots(); setTagsTick(t => t + 1) }} />}
      {compare && <Compare
        shots={compare}
        onClose={() => { setCompare(null); setSelected(new Set()) }}
        onScored={() => refreshShotsRef.current()}
        onDelete={handleCompareDelete}
        onRemove={handleCompareRemove}
        onBatchDelete={handleCompareBatchDelete}
        onBatchRemove={handleCompareBatchRemove}
        onUndo={onUndo}
        allTags={allTags}
        countsByTag={countsByTag}
        onTagsApplied={async () => {
          await refreshShots()
          setTagsTick(t => t + 1)
          try {
            const r = await api.listShots({ folder, include_deleted: false })
            const byId = new Map((r.items || []).map(s => [s.primary_id, s]))
            setCompare(prev => prev?.map(c => byId.get(c.primary_id) || c) || prev)
          } catch {}
        }}
      />}
      {tagDialogIds && (
        <TagBatchDialog
          shots={compare
            ? [...compare, ...shots.filter(s => !compare.some(c => c.primary_id === s.primary_id))]
            : shots}
          selectedIds={tagDialogIds}
          onClose={() => setTagDialogIds(null)}
          onApplied={async () => { await refreshShots(); setTagsTick(t => t + 1) }}
        />
      )}
      {stackDialogOpen && (
        <StackDialog
          shots={shots}
          selectedIds={selected}
          onClose={() => setStackDialogOpen(false)}
          onCompareSources={(stackShot, sourceIds) => {
            const sourceShots = shots.filter(s => sourceIds.has(s.primary_id))
            setStackDialogOpen(false)
            setCompare([stackShot, ...sourceShots])
          }}
        />
      )}
    </div>
  )
}
