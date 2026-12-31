# tailorbird

本地运行的网页端鸟摄照片筛选工具。Sony A7R5 优化(ARW + HIF 双格式),也支持 NEF / CR2 / CR3 / RAF / ORF / RW2 / DNG / HEIF / JPEG。

**全部处理在本地,不上传任何照片。** macOS Apple Silicon · Python 3.11 · React + Vite

---

## 目录

- [项目目标](#项目目标)
- [核心功能](#核心功能)
- [三种视图](#三种视图)
- [多帧堆栈降噪](#多帧堆栈降噪)
- [拍摄参数 + EXIF 面板](#拍摄参数--exif-面板)
- [0-3 星评分算法](#0-3-星评分算法)
- [删除与整理](#删除与整理)
- [快捷键](#快捷键)
- [快速开始](#快速开始)
- [AI 模型](#ai-模型)
- [性能](#性能)
- [项目结构](#项目结构)
- [REST API 参考](#rest-api-参考)
- [数据库 Schema](#数据库-schema)
- [3 档预设的阈值](#3-档预设的阈值)
- [开发与调试](#开发与调试)
- [故障排查](#故障排查)
- [仍未做 / Roadmap](#仍未做--roadmap)
- [与 SuperPicky.APP 的关系](#与-superpickyapp-的关系)
- [平台与依赖](#平台与依赖)
- [许可](#许可)

---

## 项目目标

Sony A7R5 一次连拍下来动辄上千张 ARW + HIF。后期最耗时的不是修图,而是**从一千张里挑出眼睛锐的那几张**。tailorbird 把这件事自动化:

1. **抽预览不解 RAW** — 直接读 ARW 内嵌的全分辨率 JPEG,处理速度跟 JPEG 一样快;
2. **多模型协同打分** — YOLO 找鸟、关键点找眼、TOPIQ 算美学、SuperFlier 识飞鸟、直方图判过/欠曝;
3. **连拍组聚类** — 时间窗 + pHash 把同一波连拍归为一组,每组只保留最佳;
4. **0-3 星 + Pick 标记** — 一键选中所有低星和组内非最佳,移到 `ToReview/` 或废纸篓;
5. **EXIF 写回** — 星级和 Label 写进 XMP,Lightroom / Capture One 直接读。

一句话流程:目录拖进来 → AI 自动评 0-3 星 → 一键选所有低星和组内非最佳 → 移到 `ToReview/` → 高星片写星级到 EXIF,在 Lightroom 里继续后期。

---

## 核心功能

### 智能筛选(对齐 SuperPicky.APP 的核心能力)

| 维度 | 实现 |
|---|---|
| 鸟检测 | YOLO11l-seg(Ultralytics),只在 bbox 内打分,背景虚化不误判 |
| 眼睛关键点 | CUB-200 训练的 ResNet50,定位左眼/右眼/喙,可见度 0-1 |
| 眼部锐度 | 眼周 64×64 窗口的 Laplacian + Tenengrad |
| 美学评分 | TOPIQ (CFANet + ResNet50, AVA 数据集),输出 0-10 |
| 飞鸟检测 | SuperFlier EfficientNet-B3 二分类 |
| 过 / 欠曝 | bird bbox 内直方图,>10% 像素 ≥235 = 过曝 |
| 相机 AF 点 | 解析 Sony / Nikon / Canon / Fuji / Olympus / Panasonic MakerNote |
| 焦点距眼距离 | 1.1(头部)/ 1.0(SEG 内)/ 0.7(BBox 内)/ 0.5(框外) 权重 |
| 0-3 星 + Pick | 综合锐度 + 美学 + 焦点权重 + 眼可见度 + 曝光; Pick = 3 星中 top 25% |
| 3 档预设 | 新手 / 初级 / 大师,不同阈值组合 |

### 连拍处理

- 时间窗 (2 秒) + pHash (汉明 ≤ 8) 聚类
- 每组按眼部锐度排序,自动标推荐保留
- ARW + HIF 同 stem 视为一个 shot,不重复计数

### 快速分类标签

侧栏一键过滤:**无鸟 / 0★ / 脱焦 / 精焦 / 过曝 / 欠曝 / 飞鸟**。配合「最低星级」和「只看 Pick」两个开关,可以快速定位想看的子集。

### 自定义标签面板 + 状态虚拟筛选

右侧标签面板上下两段:

**EXIF 拍摄信息(上半)**:选中 1 张显示 ISO / 快门 / 光圈 / 焦距 / 镜头 / 机型 / 锐度 / 美学 / 鸟检置信。多选时显示星级分布 + 状态计数(精修 / 飞版 / 过曝 / 欠曝 等张数)。

**标签树(下半)** 三段虚实结合:

- **星级 + 状态(虚拟筛选,不写 DB)**:★★★/★★/★/☆/无鸟 + 精修 P / 精焦 / 脱焦 / 飞版 / 过曝 / 欠曝。每行带实时计数,点击切换,OR 组合
- **拍摄参数(扫描时自动建标签)**:
  - `拍摄参数 / ISO / ISO 100` … `ISO 12800`(每个出现过的 ISO 值一个标签)
  - `拍摄参数 / 镜头 / FE 200-600mm F5.6-6.3 G OSS`(每只用过的镜头一个)
  - `拍摄参数 / 焦距 / 200mm 300mm 400mm 500mm 600mm`(round 到最近 100mm)
  - `拍摄参数 / 光圈 / f/5.6 f/6.3 f/8`(round 到标准 1/3-stop)
- **用户标签**:手动建的标签树(常用/全部分组、颜色、收藏)

过滤模式三选一(对用户标签段):
- **任一** — 视图显示带任一已选标签的 shot
- **全部** — 视图显示同时带全部已选标签的 shot
- **排除**(开关,会变红高亮)— 视图反过来,只显示**不含**已选标签的 shot

状态 + 拍摄参数 + 用户标签三个维度可同时叠加(AND)。典型用法:`状态:精焦` + `ISO 12800` + 用户标签 `鸟类/林鸟` → 一键看所有高感拍的精焦林鸟。

面板底部「全选 (N)」一键选中当前筛后视图的所有 shot,配合「+ 标签 (T)」批量加标签。

### 排序

侧栏「排序」段提供 12 个键 + 升降序切换:
- 拍摄时间(默认)、星级、ISO、光圈、焦距、全图锐度(旧)、鸟眼锐度、美学、鸟检置信、清晰度总分、眼睛清晰度、身体清晰度(后三项要先算过清晰度,跨组只供参考)
- 选择记到 localStorage,下次启动还在
- 后端按 SHOT 维度聚合(MAX over ARW+HIF members),NULL 永远排末尾

---

## 四种视图

| 视图 | 用途 |
|---|---|
| **网格视图** | 按连拍组分块显示,组内最佳绿框高亮(整组算过清晰度后按总分选),组首带「全选本组 / 清除选择」两个快捷按钮 |
| **选片视图(Y)** | 只看网格里选中的这一批,大格子看姿态 / 构图,打 A/B/C/D 等级;每格显示「总 / 眼 / 身」三项清晰度,没算过的自动补算(格子小于 260px 只显示总分);可按拍摄时间 / 总分 / 眼睛 / 身体排序,再点一次换正序倒序;等级按钮默认收起,点「等级 显示」打开 |
| **连拍组视图** | 紧凑横排显示每组,适合一组一组快速判断 |
| **相似图片视图** | 跨整个目录用 pHash 找视觉上相似的照片(忽略时间),适合清理在不同时段重复拍同一个角度的情况 |

**详情视图(双击 / Space 进入)**:
- 滚轮缩放 / 拖动平移 / 双击切换 100% / J / K / ← / → 翻图
- 红框 = 相机记录的 AF 焦点
- 绿框 = YOLO 检测的鸟主体
- 黄点 = AI 推测的鸟眼位置
- 头部「手动标注」按钮:进入标注模式 → 拖动画鸟框 → 点击鸟眼位置 → 保存。后端立刻重算 `subject_sharpness` / `eye_sharpness` / `focus_weight` / `rating`,并同步到 ARW+HIF 同组所有文件。用于挽救 AI 漏检的鸟。

**多图对比(C 键)**:选 2–9 张:
- 标题栏显示「总 / 眼 / 身」三项清晰度分,按正在对比的这几张算,没算过的自动补算;先出小图再换高清
- 「看差异」(V):把同一处羽毛对齐了比,明显更清楚(细节多约 20% 以上)的地方圈在那张照片上;点标题栏「更清楚 N 处」逐处放大。越靠近头和身体中间、差得越多,线越亮、越先跳到,边缘较淡。只比身体不比眼睛,不影响分数;鸟的姿势差太多会提示「姿势不同,没法对比」
- 默认**全部联动** — 所有图共享 500% 缩放和平移,锚点优先级: 鸟眼 > 鸟框中心 > 图心
- 拖任意一张所有图同步移动;滚轮缩放所有图同步缩放,每张围绕自己的锚点
- 源像素 6400px,在 Retina 屏 500% 下接近 1:1 像素
- **S** 一次切换联动 / 独立 · **0** 重置到初始 · **Esc** 关闭 · 单元格里的「删」按钮可即时丢弃

---

## 多帧堆栈降噪

选 2 张以上 → **S 键 / 「堆栈」按钮** → 设参数 → 开始。后端 ORB 特征对齐到锚帧 + sigma-clipped mean(astro 标准),输出**真·RAW 格式的 Linear DNG**,Lightroom 当成 raw 文件处理(白平衡、曝光、高光全部可调)。

| 参数 | 选项 | 备注 |
|---|---|---|
| 锚帧 | 选定中默认评分最高那张 | 其它帧 ORB 对齐到它,鸟位置不偏 |
| 合成方式 | sigma-clip(推荐)/ 中值 / 均值 | sigma-clip 自动剔除背景树叶动态噪声 |
| 解码源 | 内嵌 JPEG(快)/ 完整 RAW(质量高) | RAW 模式默认 half-size 防 OOM,可勾"完整传感器尺寸"出 60MP |
| 自动对齐 | ORB 特征(默认开) | 关掉=直接平均(适合三脚架定机位) |

**输出文件** 保存在源照片旁的 `Stacks/` 子目录:
- JPEG 模式 → `stack_*.jpg`(q95,~20-40MB)
- RAW 模式 → `stack_*.dng`(16-bit Linear DNG,~90-200MB,带源 ARW 的色彩矩阵 + AsShotNeutral)
- 总是同时输出 `_preview.jpg` 给浏览器对比 + `_thumb.jpg` 给缩略图

完成后对话框可:**在 Finder 中显示** / **打开文件夹** / **对比所有原图** —— 最后一个会把堆栈结果作为一格连同所有原帧一起拉进 Compare 视图,联动 500% 缩放看降噪效果(堆栈格继承锚帧的 eye_xy,鸟眼定位与原图一致)。

> Linear DNG 的颜色管理:用 `pidng` 写,`PhotometricInterpretation=LinearRaw`,`ColorMatrix1` 用 libraw `rgb_xyz_matrix` 转列向量形式,`AsShotNeutral` 用相机的 `camera_whitebalance` 反算。决定不做拜耳层堆栈:亚像素错位会破坏拜耳排列,对鸟摄过度设计。

---

## 拍摄参数 + EXIF 面板

扫描时每张照片的 EXIF 拿出来存进 DB:`iso / f_number / exposure_time / focal_length / lens_model / camera_model`。然后:

1. **右上 EXIF 面板**:点 1 张照片实时显示 ISO / 快门 / 光圈 / 焦距 / 镜头 / 机型 + 锐度 / 美学 / 鸟检置信。多选显示星级 + 状态汇总
2. **自动标签**:扫完后跑 `_apply_auto_tags`,在 `拍摄参数/` 下按 EXIF 值聚类成可点击的标签(详见上面"自定义标签面板")
3. **已扫照片回填**:`POST /api/backfill-exif` 重新读 EXIF 不重做 AI / 缩略图,适合升级版本后补这些列

```bash
# 仅补缺(默认):跳过已有 iso 的行
curl -X POST http://127.0.0.1:7891/api/backfill-exif \
  -H "Content-Type: application/json" -d '{"only_missing": true}'

# 强制全量(覆盖已有):用于修改了 EXIF 解析逻辑
curl -X POST http://127.0.0.1:7891/api/backfill-exif \
  -H "Content-Type: application/json" -d '{"only_missing": false}'
```

新扫描的目录会自动走这套流程,**不需要手动 backfill**。

---

## 0-3 星评分算法

简化版逻辑(详见 `backend/app/core/rating.py`):

```
最终分 = sharpness * focus_weight + aesthetic_bonus + flying_bonus
        - over_penalty - under_penalty

if rating == -1: 没检测到鸟
if rating == 0:  有鸟但锐度/美学/焦点都不达标
if rating == 1:  达到当前预设的最低阈值
if rating == 2:  达到当前预设的目标阈值
if rating == 3:  锐度 + 美学 + 焦点 + 眼可见度全 OK

pick = 1 ⇔ rating == 3 且分数在所有 3 星中位于 top 25%
```

锐度尺度是 tailorbird 自己的混合度量:`sqrt(Laplacian) * 0.6 + sqrt(Tenengrad) * 1.2`,典型鸟片范围 5–80。这个度量对鸟眼这种细节高频区域更敏感,胜过单一 Laplacian。

`focus_weight` 反映相机 AF 点离鸟眼的远近 —— 是 tailorbird 跟 SuperPicky 评分逻辑的核心一致点,也是「相机说对焦在眼上 vs 实际拍出来眼模糊」的判别依据。

---

## 删除与整理

- **EXIF 写回**:把 0-3 星、Pick、飞鸟 Label 写入 XMP,Lightroom / Capture One / Bridge / Finder 都能读;清除按钮可一键擦掉星级 XMP。
- **删除两种模式** (UI 切换):
  - **移到子文件夹**(默认,推荐):在每张照片**所在目录**建 `ToReview/`(例如 `<scan>/100MSDCF/ToReview/`),可在 Finder 直接拖回。
  - **送系统废纸篓**:走 macOS Trash,符合系统习惯。
- 「在 Finder 中打开」按钮通过 `/api/find-move-target` 递归查找扫描根下所有同名子目录,**优先打开非空那个**,确保不会被误开到一个空目录。
- **成对删除**:默认 ARW + HIF 同 stem 一起处理(可关)。
- **撤销**:网格 / 对比 / 详情三个界面底部或右上角都有「↩ 撤销」按钮,快捷键 `Z`。不传具体批次时默认撤销"最近一次还没撤销过的批次",可以连续按 `Z` 一步步往回撤(历史没有条数上限,底栏 ▾ 面板只展示最近 5 步,可以点具体某一步单独撤销)。原理是把文件从 `ToReview/` 等子文件夹移回原路径,并把 `deleted_at` 清空——**只对"移到子文件夹"模式有效**;送系统废纸篓的文件走的是 macOS Trash,这里没法撤销,历史面板会标注「不可撤销」,请去系统废纸篓手动还原。

---

## 快捷键

两套并行,方便左撇子(左手鼠标 + 右手键盘):**左手键**沿用习惯,**右手键**集中在键盘右侧 Home 行。两套始终都生效;底栏 / 侧栏的 `⌨ 左手键 ⇄ 右手键` 按钮只切换界面上提示哪一套(记忆在 localStorage)。

| 动作 | 左手键 | 右手键 |
|---|---|---|
| 选中 / 取消选中 | 单击 | 单击 |
| 打开详情视图 | 双击 / Space | 双击 / Space |
| 全选当前视图 | A | O |
| 清空选择 / 关闭弹窗 | Esc / M | Esc / M |
| 选中所有「非组内最佳」 | B | N |
| 对比选中的(2–9 张) | C | L |
| 删除选中 | D | J |
| **全选删除**(删当前全部可见,有二次确认) | — | P |
| 堆栈选中的 / 对比视图切换联动 | S | S / K(联动) |
| 对比视图看差异 | V | V |
| 给选中的批量加 / 删标签 | T | ; |
| 在 Finder 中显示第一张选中 | R | U |
| 撤销上一步移走/删除(网格 / 对比 / 详情都可用) | Z | Z |
| 详情页下一张 | → | ; |
| 详情页上一张 | ← / K | L |

> 详情页里 `J` = 删除(与网格一致),所以翻页用 `;`(下)/`L`(上),方向键 `←/→` 仍可用。`Z` 不分左右手,固定一个键。

---

## 快速开始

三种启动方式,日常用 `.app` 双击最省事:

```bash
# 1. 双击 .app(日常使用)
#    第一次:把 tailorbird.app 拖到 /Applications,然后 Launchpad / Spotlight 搜 "tailorbird"
#    内部起的是打包好的后端二进制(detach 到后台)+ 在 Chrome 里全屏开浏览器 ——
#    不会自动 build,改了源码要重新打包才生效,见下面「怎么打包」
open /Applications/tailorbird.app

# 退出后端
./scripts/quit_prod.sh                # 或者 lsof -ti :7891 | xargs kill

# 2. 生产模式(命令行版,等价于 .app 内部跑的)
#    单端口 7891,前端由 FastAPI 静态托管,改前端要重新 build(脚本会自动判断)
./scripts/start_prod.sh

# 3. 开发模式(前端热重载)
#    后端 7891 + 前端 5173 两个进程,改前端 vite 实时刷新
./scripts/start.sh

# 想完全手动也行
conda activate tailorbird
cd backend && PYTHONPATH=. uvicorn app.main:app --port 7891   # 终端 1
cd frontend && npm run dev                                     # 终端 2
```

浏览器会自动打开:
- `.app` / `start_prod.sh` → http://127.0.0.1:7891(单端口)
- `start.sh` → http://localhost:5173(被占用会落到 5174),后端在 7891

**首次扫描会下载 ~470 MB 模型权重**(走 Hugging Face),需稳定网络。后续启动只读本地。

**扫描在后台跑,不影响你切到别的已扫描目录挑片、删除、打标签**——只有正在看"正在被扫描的那个目录"时网格才会清空只显示进度。同一时间后端只支持跑一个扫描任务,扫别的目录之前得等当前这个扫完。

**三种扫描方式**——首页「扫描方式」和工作区顶栏都可以选:

| 方式 | 做什么 |
|---|---|
| 极速扫描 | 缩略图、拍摄参数(含自动标签)、对焦点;连拍组只按时间分。不算清晰度、相似度、星级,也不标「组内最佳」 |
| 快速扫描 | 再加清晰度、相似度、基础星级 |
| 扫描+AI | 再加鸟类识别、眼部关键点、美学评分、飞鸟判断 |

**清晰度三项分(总分 / 眼睛 / 身体)**——先找到鸟和鸟眼,再在半尺寸原图上量:眼睛 = 眼睛和紧贴眼周的羽毛;身体 = 鸟轮廓内整个身体的细羽纹理(不含背景树枝,扣掉噪点,不受明暗和翅膀粗条纹影响);界面显示相对分:眼睛、身体以这一组里最清楚的为 100,总分 = 眼睛 75% + 身体 25%(两项都 100 才是 100),最高的标绿;对比界面按当前对比的几张算,网格按连拍组算。看不到眼睛显示「眼 —」,没认出鸟时改看对焦点附近,标「焦」。打开对比会自动算那几张;选片页(Y)也会自动边看边算,每格显示三项分,按选进来的同一组连拍比较;对比时还会把放大位置对准鸟眼(已经拖动过就不跳,按 0 重新对准);整个目录点「算清晰度」(约 4 张/秒),「扫描+AI」「重跑 AI」也会一起算。一组连拍全部算过后,「组内最佳」(绿框、「只看每组最佳」、B/N 选非最佳)按总分选一张,同分取原始分高的;没算完的组仍按原来的锐度。星级的锐度门槛没变。同组里光线、角度差别大时分数会受影响。

先用低一档扫过也没关系:再点「快速扫描」会补上极速扫描缺的清晰度和相似度,点「重跑 AI」会把缺的全部补齐。极速扫描不会清掉已有的评分。Sony ARW 直接读文件自带的 1616×1080 小预览;HIF 没有可用的小预览,仍要完整解码,提速有限。

**扫描完成后显示当前目录的照片**——从首页新建文件夹或文件扫描任务时,完成后加载刚选的目录;若扫描期间切到另一个已扫描目录,完成时保留当前浏览位置。切换目录后,旧目录的慢请求不会覆盖当前网格。

**目录批量管理**——首页「最近的挑片任务」和工作区左侧「已扫描目录」右边均有「多选」按钮。进入后可逐项勾选或全选,批量「标记已完成」「改为待捡图」或「删除目录信息」。删除前会确认目录名单;仅移除数据库中的目录、照片记录、标签关联、撤销历史及缩略图缓存,原始照片和 XMP 文件保留。部分操作失败时,失败项保持选中,可再次重试。扫描期间暂停目录批量管理,仍可正常切换目录浏览照片。

### tailorbird.app 是怎么打包的

不是 Tauri/Electron,是 PyInstaller 冻结后端 + 手写的 macOS bundle 壳:

- `Contents/MacOS/tailorbird` = `packaging/launcher.sh`,几行 shell:先探测 7891 是否已在跑(在跑就直接拉浏览器、退出),否则把 `Contents/Resources/backend/tailorbird-backend`(PyInstaller onedir 冻结的 FastAPI 后端,内含 torch/opencv 等全部依赖)`nohup … & disown` 到后台,轮询 `/api/health` 就绪后 `open` 浏览器,自己立即退出——这样 macOS 不会把 bundle 锁成"运行中",反复点图标都能可靠地把浏览器拉到前台。代价是 Dock → Quit 失效,退出后端跑 `scripts/quit_prod.sh`。
- 前端是**预先构建**好塞进 `Contents/Resources/frontend_dist` 的静态文件,不是运行时现 build。
- 模型权重在 `Contents/Resources/models`,用户数据(SQLite / 缩略图 / 日志)写到 bundle 外的 `~/Library/Application Support/tailorbird`(`TAILORBIRD_DATA_DIR` 可覆盖),因为 bundle 本身只读。
- `Contents/Resources/AppIcon.icns` 由 `assets/AppIcon.svg` 走 `scripts/build_icon.sh` 生成(遵循 macOS Big Sur+ icon grid:tile 824×824 居中,rx=185)。

**改了 `backend/` 或 `frontend/` 源码之后,`/Applications/tailorbird.app` 不会自动更新** —— 没有 CI、没有 watcher,重新打包安装是纯手动四步:

```bash
cd frontend && npm run build && cd ..                                          # 前端
conda run -n tailorbird pyinstaller packaging/tailorbird.spec \
  --distpath dist --workpath build -y                                          # 后端(重依赖,几分钟)
./packaging/build_app.sh                                                       # 组装 dist/tailorbird.app + ad-hoc 签名
./packaging/update_local.sh                                                    # 原地覆盖 /Applications/tailorbird.app
```

日常改代码调试**不要**走这个流程——太慢。用 `scripts/start.sh`(前后端分离热更新)或 `scripts/start_prod.sh`(单端口跑源码,前端有变化会自动重 build,但后端不会冻结打包)。只有正式要更新 Dock 里那个 `.app` 时才跑上面四步。

**部署约定**:「小部署」包含以上四步、启动本地 App 验证、更新文档/TODO/memory,以及 Git commit + push。「大部署」在此基础上再制作新版 DMG、发布 GitHub Release、更新安装说明,并同步 birdfoilo 网站的下载链接、版本和功能说明。

---

## AI 模型

启动时**按需懒加载**,空载时后端只占 ~70 MB。第一次 AI 推理会一次性加载所有模型(峰值 ~3 GB RAM,主要是 TOPIQ + YOLO11l-seg)。

| 文件 | 大小 | 用途 | 来源 |
|---|---|---|---|
| `yolo11l-seg.pt` | 53 MB | 鸟检测 + 分割 | Ultralytics 官方 |
| `cub200_keypoint_resnet50_slim.pth` | 95 MB | 鸟眼关键点 | HF `jamesphotography/SuperPicky-models` |
| `cfanet_iaa_ava_res50-3cd62bb3.pth` | 280 MB | TOPIQ 美学 | HF `chaofengc/IQA-PyTorch-Weights` |
| `superFlier_efficientnet.pth` | 41 MB | 飞鸟分类 | HF `jamesphotography/SuperPicky-models` |

第一次启动自动下载到 `data/models/`,后续走本地。

---

## 性能

测试机:M 系列 Apple Silicon,MPS 加速。

| 阶段 | 速度 |
|---|---|
| 扫描 + 抽预览 + 清晰度 + pHash | ~4 张 / 秒(多线程) |
| AI 全流程(单张 shot) | ~1.5 秒(YOLO 0.3s + 眼 0.02s + TOPIQ 0.65s + 飞 0.3s + 曝光 0.05s) |
| 详情视图打开 | ~50 ms(ARW 实时抽 JPEG 预览,无磁盘缓存) |
| 对比视图打开(9 张 6400px) | 小图先出,全部高清约 2.5 秒 |
| 二次扫描同目录 | 秒开(SQLite 缓存) |

**1000 张 ARW 全流程预估**:扫描 2–3 分钟 + AI 25 分钟,后续筛选 / 删除均为秒级。

---

## 项目结构

```
tailorbird/
├── backend/                         Python 3.11 + FastAPI
│   ├── app/
│   │   ├── main.py                  REST API (扫描 / 列表 / 删除 / EXIF 写)
│   │   ├── config.py                预设、目录、端口
│   │   ├── core/
│   │   │   ├── decode.py            ARW 内嵌 JPEG 抽取 + HIF 解码
│   │   │   ├── exif.py              exiftool 包装 + 多厂商 AF 点解析
│   │   │   ├── exif_writer.py       XMP rating / label 写回
│   │   │   ├── sharpness.py         Laplacian + Tenengrad 混合锐度
│   │   │   ├── hashing.py           pHash + 汉明距离
│   │   │   ├── exposure.py          过 / 欠曝直方图判定
│   │   │   ├── scanner.py           多线程扫描 + 聚类
│   │   │   ├── rating.py            0-3 星评分引擎
│   │   │   ├── ai_yolo.py           YOLO11 鸟检测
│   │   │   ├── ai_keypoint.py       CUB-200 鸟眼关键点
│   │   │   ├── ai_topiq.py          TOPIQ 美学
│   │   │   ├── ai_flying.py         SuperFlier 飞鸟分类
│   │   │   ├── ai_pipeline.py       AI 全流程编排(shot 级)
│   │   │   ├── similar.py           全目录 pHash 相似图片分组
│   │   │   ├── stacker.py           多帧堆栈: ORB 对齐 + sigma-clip + Linear DNG 输出
│   │   │   ├── deleter.py           送废纸篓
│   │   │   └── file_mover.py        移到子文件夹
│   │   └── db/schema.py             SQLite 表 + 自动迁移
│   └── scripts/
│       └── backfill_focus.py        一次性 EXIF 回填脚本
├── frontend/                        React + Vite
│   └── src/
│       ├── App.jsx                  主框架 + 状态管理 + 侧栏 + 排序
│       ├── Grid.jsx                 网格(按 cluster 分块)
│       ├── Clusters.jsx             连拍组横排视图
│       ├── SimilarView.jsx          相似图片分组视图
│       ├── Tile.jsx                 单张卡片(星级 / 徽章)
│       ├── PanZoom.jsx              可缩放可拖动的图片视口(支持叠加层)
│       ├── DetailView.jsx           详情页 + AF / 鸟框 / 眼位叠加
│       ├── Compare.jsx              多图同步缩放对比(支持堆栈结果一并比对)
│       ├── StackDialog.jsx          多帧堆栈对话框 + 进度 + 结果对比入口
│       ├── ExifPanel.jsx            右上 EXIF / 拍摄参数面板
│       ├── TagFilterPanel.jsx       右下标签树 + 状态虚拟筛选
│       ├── tagTree.js               标签树构建 + natural-sort
│       └── api.js                   REST 客户端
├── data/                            运行时数据(不入 git)
│   ├── tailorbird.db                SQLite
│   ├── thumbs/                      320px 缩略图 (~30 KB / 张)
│   └── models/                      AI 模型权重 (~470 MB,首次启动从 HF 自动下载)
├── assets/                          品牌资源
│   ├── BIRDFOLIO_LOGO.svg           原始 logo(来自 birdfolio 项目)
│   └── AppIcon.svg                  1024×1024 圆角图标源 (重新生成 .icns 用)
├── tailorbird.app/                  macOS 双击启动器
│   └── Contents/
│       ├── Info.plist               bundle metadata + CFBundleIconFile
│       ├── MacOS/tailorbird         一行 exec 调 start_prod.sh 的壳脚本
│       └── Resources/AppIcon.icns   多尺寸图标 (16~1024 + @2x)
└── scripts/
    ├── start.sh                     开发模式: 后端 + 前端两个端口
    ├── start_prod.sh                生产模式: 单端口,前端 build 后由 FastAPI 托管,uvicorn detach
    ├── quit_prod.sh                 停 prod 后端 (kill 占 7891 的进程)
    ├── open_browser.sh              在 Chrome 里打开 + 拉到屏幕可用区域 (避开菜单栏/Dock)
    └── build_icon.sh                从 AppIcon.svg 重新生成 .icns 并装回两份 .app + 清 icon cache
```

---

## REST API 参考

后端默认监听 `http://127.0.0.1:7891`。

| 方法 | 路径 | 用途 |
|---|---|---|
| `POST` | `/api/scan` | 启动一次扫描(body: `{folder, run_ai}`) |
| `GET` | `/api/scan/status` | 当前扫描阶段 + 进度 |
| `GET` | `/api/health` | 健康检查 |
| `GET` | `/api/folders` | 扫描过的目录列表 |
| `GET` | `/api/photos` | 单张照片列表(可按 folder / cluster / sharpness 过滤) |
| `GET` | `/api/shots` | shot 级列表(ARW + HIF 合并成一项,前端主用) |
| `GET` | `/api/clusters` | 连拍组列表 |
| `POST` | `/api/clarity` | 给几张照片算总分/眼睛/身体清晰度(只算缺的) |
| `POST` | `/api/clarity/folder` | 给整个目录补算清晰度(后台,进度同扫描) |
| `POST` | `/api/clarity/diff` | 对比视图「看差异」:2–9 张里每张明显更清楚的区域轮廓 |
| `GET` | `/api/similar-groups` | 跨时间相似图片分组(pHash 阈值可调) |
| `GET` | `/api/photo/{id}/detail` | 详情数据(EXIF / AF / 评分细节) |
| `GET` | `/api/thumb/{id}` | 320px 缩略图(image/jpeg) |
| `GET` | `/api/full/{id}?max_side=N` | 高分辨率预览 |
| `POST` | `/api/delete` | 删除(body: `{photo_ids, pair_with_sidecar, mode, subfolder_name}`) |
| `POST` | `/api/undo` | 撤销一批移走/删除(body: `{batch_id?}`,不传则撤销最近一次还没撤销过的批次) |
| `POST` | `/api/exif/write` | 把星级 / Pick / Label 写入 XMP |
| `POST` | `/api/exif/clear` | 清除星级 XMP |
| `POST` | `/api/backfill-exif` | 重读 EXIF + 重跑自动标签;`{folder?, only_missing}` |
| `POST` | `/api/annotate` | 用户手动覆盖鸟框 / 眼位,重新计算 |
| `GET` | `/api/presets` | 预设列表 |
| `POST` | `/api/presets/apply` | 应用预设(只重算评分,不重跑 AI) |
| `POST` | `/api/recompute` | 重新聚类 + 评分(`run_ai=true` 也重跑 AI) |
| `GET` | `/api/history?limit=N` | 最近 N 批移走/删除(默认 20),每条带 `action`(如 `move:ToReview`)、`n`(张数)、`restored_n`、`restorable_n` |
| `POST` | `/api/open-folder` | 在 Finder 打开本机路径(限于扫描过的目录子路径) |
| `POST` | `/api/reveal-path` | 在 Finder 高亮任意文件(目录则打开);限于扫描根内 |
| `POST` | `/api/reveal` | 按 photo_id 在 Finder 高亮文件 |
| `GET` | `/api/find-move-target?folder=&name=` | 递归找扫描根下叫 `name` 的子目录,带文件数和 mtime |
| `POST` | `/api/stack` | 启动多帧堆栈;`{photo_ids, anchor_id, source, mode, align, full_size}` → `{task_id}` |
| `GET` | `/api/stack/status?task_id=` | 堆栈进度 + 阶段 + 结果路径 |
| `GET` | `/api/stack/result/{task_id}?kind=preview\|full\|thumb` | 堆栈输出文件(preview=JPEG, full=主输出, TIFF/JPEG/DNG 各自的 media-type) |
| `GET` | `/api/stacks` | 历史堆栈列表(`data/stacks/` 下旧版兼容) |
| `GET` | `/api/shots?sort_by=&sort_order=` | 加 9 个排序键:`shot_at/rating/iso/focal_length/f_number/subject_sharpness/eye_sharpness/aesthetic_score/bird_confidence` |
| `GET` | `/api/shots?ratings=&pick=&is_flying=&is_over=&is_under=&focus_state=` | 状态虚拟过滤(post-aggregation) |

所有改写操作都先写 SQLite 再返回,失败 rollback。删除走 `send2trash` 或 `shutil.move`,**不直接 `os.remove`**。

---

## 数据库 Schema

SQLite,WAL 模式,启动时通过 `ALTER TABLE` 自动迁移新列。

**folders**

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | INTEGER PK | |
| `path` | TEXT UNIQUE | 扫描根的绝对路径 |
| `last_scanned_at` | REAL | unix timestamp |

**photos**(核心表)

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | INTEGER PK | |
| `folder_id` | INTEGER FK | 所属扫描根 |
| `path` | TEXT UNIQUE | 文件绝对路径 |
| `stem`, `ext` | TEXT | 用于 ARW+HIF 配对 |
| `size`, `mtime`, `shot_at` | INTEGER / REAL | 文件元数据 + 拍摄时间 |
| `width`, `height` | INTEGER | 像素尺寸 |
| `thumb_path` | TEXT | 缩略图缓存路径 |
| `subject_sharpness`, `eye_sharpness` | REAL | 鸟体 / 眼部锐度 |
| `sharpness_pct` | REAL | 同目录百分位排名 |
| `aesthetic_score` | REAL | TOPIQ 0–10 |
| `bird_confidence` | REAL | YOLO conf |
| `bird_bbox`, `eye_xy` | TEXT (json) | 归一化 [x,y,w,h] / [x,y] |
| `eye_visibility` | REAL | 0–1 |
| `focus_point` | TEXT (json) | EXIF MakerNote 解析出的 AF 框 |
| `focus_weight` | REAL | 1.1 头部 / 1.0 SEG / 0.7 BBox / 0.5 外 |
| `is_flying`, `flying_confidence` | INTEGER / REAL | SuperFlier 输出 |
| `is_over`, `is_under`, `over_ratio`, `under_ratio` | INTEGER / REAL | 过/欠曝判定 |
| `rating` | INTEGER | -1 无鸟 / 0–3 星 |
| `pick` | INTEGER | top 25% of 3-star |
| `phash`, `cluster_id`, `is_cluster_best` | TEXT / INTEGER | 连拍聚类 |
| `user_mark` | TEXT | 用户手动标记 |
| `iso` | INTEGER | EXIF ISO |
| `f_number` | REAL | EXIF FNumber (光圈) |
| `exposure_time` | REAL | EXIF ExposureTime,秒 |
| `focal_length` | REAL | EXIF FocalLength,mm |
| `lens_model` | TEXT | EXIF LensModel |
| `camera_model` | TEXT | EXIF Model |
| `medium_path` | TEXT | 中等分辨率预览缓存(`data/medium/`),没有则走实时解码 |
| `deleted_at` | REAL | 软删标记(走 trash 或 move 后置位) |
| `error` | TEXT | 处理异常信息 |
| `analyzed_at` | REAL | AI 完成时间 |

**deletion_history**:每次移走/删除记一批(`batch_id`),每行 `original_path`(原路径)+ `new_path`(移到哪了,`trash` 模式为 NULL)+ `action`(如 `move:ToReview` / `trash`)+ `restored`(是否已撤销)。`/api/undo` 靠 `new_path` 把文件移回 `original_path`;`trash` 模式因为文件进了系统废纸篓,`new_path` 是 NULL,查不到就不撤销。

---

## 3 档预设的阈值

可在 `backend/app/config.py` 里调整。

| 预设 | 锐度达标 | 美学达标 | 最低锐度 | 最低美学 |
|---|---|---|---|---|
| 新手 (宽松) | 22 | 4.5 | 8 | 3.5 |
| 初级 (平衡) | 30 | 4.8 | 12 | 4.0 |
| 大师 (严格) | 42 | 5.5 | 18 | 4.5 |

切换预设**只重算评分**(秒级),不重跑 AI。如果改了评分公式想全量重算:

```bash
curl -X POST http://127.0.0.1:7891/api/recompute \
  -H "Content-Type: application/json" \
  -d '{"run_ai": false, "preset": "intermediate"}'
```

加 `"run_ai": true` 会重跑 AI(慢),只想换预设阈值就保持 false(秒级)。

---

## 开发与调试

```bash
# 后端(自动 reload)
cd backend
PYTHONPATH=. uvicorn app.main:app --port 7891 --reload

# 前端(HMR)
cd frontend
npm run dev

# 看后端日志
tail -f data/backend.log

# 直接查 SQLite
sqlite3 data/tailorbird.db "SELECT rating, COUNT(*) FROM photos WHERE deleted_at IS NULL GROUP BY rating;"
```

**数据库迁移**:`schema.py` 的 `init_db()` 在启动时自动 `ALTER TABLE` 加新列。旧数据库兼容,无需手动迁移。

**目录流程回归测试**:先启动 Vite,然后运行 `node scripts/test_folder_workflow.mjs`。测试使用 Puppeteer 和模拟 API,不连接真实照片库;默认测试地址为 `http://127.0.0.1:5186`,可通过 `TEST_URL` 指定。需要可用的 Puppeteer 安装(通过 `PUPPETEER_MODULE` 指定模块路径)及浏览器(可通过 `CHROME_PATH` 指定)。覆盖扫描后的目录一致性、后台浏览、旧请求晚到,以及首页/侧栏的批量完成、取消删除、部分失败重试和清空目录记录。

**清除 AI 结果重算**:删 `data/tailorbird.db` 重新扫描即可。缩略图缓存 `data/thumbs/` 可保留(scanner 会自动跳过已存在的)。

---

## 故障排查

| 现象 | 原因 / 处理 |
|---|---|
| 启动报「找不到 tailorbird conda 环境」 | 先 `conda create -n tailorbird python=3.11`,然后 `pip install -r backend/requirements.txt` |
| 「在 Finder 中打开」提示「还没有移动过文件」 | 当前扫描根下没有任何 `ToReview/` 子目录;先做一次移动操作就有了 |
| AI 阶段卡住 | 看 `data/backend.log`,通常是首次从 HF 下载模型,网络慢 |
| 同一张照片显示两遍 | 检查 ARW + HIF 是否同 stem,不同 stem 会被当作两张独立 shot |
| 详情视图打不开 | 看后端有没有报「rawpy can't extract thumb」;有些第三方 RAW 没有内嵌全分辨率预览 |
| 对比视图无鸟图黑屏 | 老版本 bug,已修复:无鸟图现在以图心为锚点参与联动;若仍黑,Cmd+Shift+R 强刷 |
| HF 模型下载失败,SSL 错误 | 装 `socksio`:`pip install socksio`,然后再试一次 `python scripts/download_models.py` |
| 点 .app 没反应 / Chrome 不开 | 检查端口:`lsof -i :7891`。后端还在就跑 `scripts/quit_prod.sh` 再点 .app;日志在 `~/Library/Application Support/tailorbird/tailorbird.log` |
| 改了 `backend/` 或 `frontend/` 源码,双击 .app 还是旧行为 | `.app` 里的后端是 PyInstaller 冻结的二进制、前端是预 build 的静态文件,都**不会**跟着源码自动更新。改完要重新打包安装,见「tailorbird.app 是怎么打包的」那四步 |
| 改了 SVG 重生成图标后 /Applications 里还是旧的 | macOS 系统级 icon cache 没刷,跑 `sudo rm -rf /Library/Caches/com.apple.iconservices.store && sudo killall iconservicesd Dock Finder`;注意 `/Applications/tailorbird.app` 是独立拷贝,`build_icon.sh` 会同步两份 |

---

## 仍未做 / Roadmap

本轮完成(2026-11-16):

- [x] 修复新目录扫描完成后加载旧目录照片,并防止晚到请求覆盖当前目录
- [x] 首页/已扫描目录支持多选,批量完成、恢复待捡图和删除目录信息

本轮完成(2026-12-30):

- [x] 极速扫描;连拍组「清除选择」
- [x] 对比视图「看差异」:圈出每张明显更清楚的羽毛
- [x] 清晰度三项分(总分 / 眼睛 / 身体),对比、选片、网格、详情都显示;对比自动对准鸟眼,大图加载提速
- [x] 总分改由眼睛 75% + 身体 25% 合成;「组内最佳」改按总分
- [x] 身体分改量细羽纹理;鸟识别改用 960,避免只认出半只;头埋住时不再硬给眼睛分(旧分数更新后自动作废重算)
- [x] 选片页按总分 / 眼睛 / 身体 / 拍摄时间正倒序排序;ABCD 等级默认收起

后续待办:

- [ ] 根据试用反馈调清晰度权重;星级要不要也换成新分,待定
- [ ] 手动标注后重算清晰度三项分(目前只重算旧锐度和星级)
- [ ] 鸟种识别(11000+ 种):SuperPicky 模型加密用不了,需另寻方案
- [ ] 自动按星级整理到 `0star / 1star / 2star / 3star` 子文件夹
- [ ] 送系统废纸篓的撤销:目前「撤销」只对"移到子文件夹"模式有效,`trash` 模式的文件进了 macOS Trash,还查不到、也就撤不回来
- [ ] Windows / Linux 适配(目前只测过 macOS Apple Silicon)
- [ ] 相似分组结果的客户端防抖,大目录拖滑块时不抖
- [ ] 堆栈 RAW 模式 full_size 用流式 Welford 在线均值,避免 60MP × N 帧的 8GB+ 内存峰值
- [ ] 拍摄参数自动标签加快门档(目前只做了 ISO/镜头/焦距/光圈,快门变化大没做)
- [ ] 状态过滤改成 backend post-aggregation 真正生效(目前虚拟过滤还在前端做)

---

## 与 SuperPicky.APP 的关系

tailorbird 在功能设计和模型选型上**借鉴**了开源项目 [SuperPicky.APP (GPL-3.0)](https://github.com/jamesphotography/SuperPicky),包括:

- 0-3 星评分公式骨架
- YOLO11 + CUB-200 keypoint + TOPIQ + SuperFlier 的模型组合
- Sony / Nikon / Canon / Fuji / Olympus / Panasonic 的 AF 点 EXIF 字段名

tailorbird 的所有 Python / JS 代码均独立编写,**不复制 SuperPicky 源码**,只在权重文件层面复用 HF 上的开源 checkpoint。模型权重各自遵循原始发布方协议。

---

## 平台与依赖

- macOS Apple Silicon(M1 / M2 / M3 / M4),走 PyTorch MPS 加速
- Python 3.11(conda env `tailorbird`)
- Node.js 18+
- `brew install exiftool`
- 主要 Python 依赖:`torch` / `torchvision` / `ultralytics` / `pyiqa` / `rawpy` / `pillow-heif` / `opencv-python` / `imagehash` / `fastapi` / `uvicorn` / `send2trash` / `pyexiftool` / `huggingface_hub` / `timm`

---

## 许可

本项目代码以 **GPL-3.0** 发布,与所参照的 SuperPicky.APP 保持一致。

模型权重不在本仓库内,各自遵循其原始来源的协议:Ultralytics YOLO11 (AGPL-3.0) / SuperPicky 上传至 HF 的 keypoint / flier 权重 / TOPIQ 权重。
