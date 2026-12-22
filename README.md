# 日和 Hiyori

*常駐型のタブレット情報ダッシュボード — 天気・ニュース・地震速報。*
（「日和」= 好天/好日子）

平板上显示：**天气预报（上）** + **AI/科技新闻・日本新闻（下）**，地震发生时**全屏切换到地震布局并保持 120 秒**。

地震布局：**全屏日本地图**,按气象厅「地震情報／細分区域」(全国 191 块,震度速报用的就是这套区域)上色,震度直接写在区域上。
系统弹出时地图自动放大到摇晃的地方,画出震源 ✕、P 波(灰线)和 S 波(红圈)的推进、本机所选城市的位置,浮层里给出**S 波还有几秒到本市**、**本市的(预想)震度**、最大震度、震源地、规模、深度、发生时刻、津波,以及按震度分级的各地震度;同一次地震的后续报就地更新,不会一报一闪。保持 120 秒,右上角 **✕** 可随时关闭(关闭后同一次地震不再自动弹出,除非升级为警报、震度变大或新出津波警報;关掉的若是预警,随后的地震情報仍会弹一次)。预警被取消时先显示「取消」10 秒再关。
点右上角 🗾 随时可看最近几次地震:先是全国图(冲绳在左下角小图里),点列表里的某次、或点一下地图就放大到震中周围,再点恢复。
平板没有 GPU 也要跑得动:底图只在内容变化时重画,会动的只有波前(每 0.4 秒一步)和震中的脉冲,都在单独的图层上;不依赖任何第三方站点。

- 后端跑在 Linux 内网机器，聚合数据并推送地震警报。
- 平板（Windows）只需用浏览器全屏打开一个网址，**零框架、无额外性能开销**。
- 数据源全部免费、无需 API key：
  - 天气：気象庁 (JMA) 今日/週間预报 + met.no (yr.no) 逐小时(气温曲线 + 雨量柱)。今日卡片的大字是 AMeDAS 观测站的**当前实测气温**,旁边是湿度,下面是接下来 4 段(每段 6 小时)降水概率;
    今日最低取 AMeDAS 当天实测(9 点前与预报取较低者),今日最高取预报与实测较大者 — 点左上角地区名可切换城市(内置 12 个日本主要城市,默认東京)
  - 気象警報・注意報：気象庁,按所选城市**所在的市区町村**判定,显示在城市名旁边(注意報 黄框、警報 红、危険警報 紫、特別警報 深紫);
    危険警報(警戒レベル4)以上同时占用页面顶部横幅。后端 3 分钟条件轮询一次,变化即推送;取不到时明说"取得できません",不会显示成"没有警报"。不含氾濫警報(按河川发布,不按城市)
  - 一小时内的雨：気象庁 高解像度降水ナウキャスト 在该城市所在点的雨量,城市名旁显示「約20分後に雨」「雨 あと約30分」,点它打开雨云雷达
  - 地震：P2P地震情報 (WebSocket) — 地震情報(551) + 緊急地震速報 EEW(556,P2P 只转「警報」);
    **緊急地震速報另接 Wolfx (WebSocket)**:补上 P2P 没有的「予報」,震度 3〜4 的地震也能在震度速报(约 90 秒)之前占屏;
    「警報」两边哪边先到用哪边,且优先于「予報」(予報 不会盖住 警報);系统自动弹出的地震画面(预警和地震情报)都带一圈黄黑警戒线边框,手动 🗾 浏览不带;
    Wolfx 挂了就退回只有 P2P 的状态;
    **P2P 断线超过 5 分钟自动切到気象庁 XML 备用源**(仅地震情報;EEW 只剩 Wolfx),右上角 🗾 会亮琥珀色小点提示;
    **津波予報(552)**:発表中的最高等级(津波注意報 / 津波警報 / 大津波警報)显示在地震画面和顶部横幅,解除即撤;启动、重连和发表期间每 5 分钟用 REST 核对一次,漏掉的解除报也会补上
  - 主要ニュース：Google ニュース トップ(按跨媒体报道量排序 → 重大事件优先),置顶 **NERV 严重灾害警报**(特別警報/津波/緊急地震速報/噴火警報・噴火速報/Jアラート,緊急地震速報 只置顶「警報」帖,最多 3 条,红色高亮,平时不显示;每 60 秒轮询、变化即推送到平板;其中 津波警報/特別警報/Jアラート 还会在**页面顶部拉出一条红色横幅**,3 小时内有效)。
    点任意一条新闻弹出完整标题和**二维码**,用手机扫码看原文(平板是 kiosk,不在上面开网页),再点一下或 1 分钟后关闭
  - AI・テック：每台设备可在设置里切换 **中文**(量子位 + Solidot)/ **日本語**(ITmedia AI+)/ **Global**(Hacker News)
  - 汇率：open.er-api.com(底部小卡片,双向显示,保留小数;结果整数部分不足 1 时基数 ×10,如 `100円=4.201元`)
  - 新番：AniList,挂了自动切 Jikan (MyAnimeList)(底部小卡片,广播日 00:00→次日 06:00 的 TV 放送,时间序,3×3 网格,只列还没播和开播 30 分钟内的,正在播的高亮)
  - 节日：holidays-jp(底部独立"节日"栏,"N 天后 <假日名·红>",天数在前、窄屏只截假日名,天数客户端实时算)
  - 雨云雷达：気象庁 高解像度降水ナウキャスト(过去 1 小时实况 + 未来 1 小时预测,30 分钟一帧)接 降水短時間予報(之后逐小时,到 6 小时),
    底图为地理院タイル 淡色地図(反色成暗色)。点天气面板里的当天天气卡片打开全屏动画(一周、逐时预报不响应,防误触),以本机所选城市为中心循环播放,5 分钟后自动关闭回到面板;
    瓦片由后端取回并拼成整张图(Pillow,在工作线程里做):底图一张(后端反色成暗色的 JPEG)+每帧一张雨量图(透明度已烘焙进 PNG),尺寸=平板视口向上取整到 64 px;
    平板每帧只解码一张图,不再铺几百个瓦片、也不再用 CSS 滤镜/半透明(前端 CSP 只允许同源),只取日本范围内的瓦片;右下角的时间条可以拖动,停在某一刻看
  - 地震画面叠雨:手动点 🗾 浏览地震时(系统自动弹出的预警/地震情报画面不叠),主图和冲绳小图上循环播放未来 12 小时的 降水短時間予報(每小时一帧,后端把 z6 瓦片重投影成与地图同为经纬度网格的整张图,气象厅原色,半透明,压在震度色块之上、震源标记之下);画面下方居中(竖屏在上方)的小标签显示「雨 +3h 02:20」这样的预报时刻;拿不到雨量数据时地震画面照常显示

界面默认日语，点左上角地区名打开设置，可切换 城市 / AI ソース / 语言(日本語・中文・English) / **地震全屏最小震度**(3+/4+/5弱+) / **夜间减光**(23〜6 时把面板调暗,地震占屏不受影响) / 全屏开关（均每台设备各自记忆）。低于阈值的小地震不抢屏，只进 🗾 列表——**但引发津波警報/大津波警報的那次地震(以及等级升高时)不看阈值,一律占屏**(正好有别处更强的緊急地震速報警報在屏时,等它结束再占);警报期间的余震仍按阈值。设置面板 60 秒无操作自动关闭,点空白处也能关,且永远压不住地震占屏。

---

## 1. 后端部署（Linux 内网机器）

**一键部署**（Debian/Ubuntu，root；装 uv+Python+依赖、注册 systemd 服务并启动）：

```bash
bash install.sh    # 幂等，升级重跑即可（会先自动 git pull）；会询问端口(回车=12345)，PORT=xxxx 预设可跳过询问
```

| 操作 | 命令 |
|---|---|
| 升级 | `bash install.sh`（先 `git pull --ff-only`，拉到新代码就用新版脚本重来；本地改过代码时停下提示） |
| 用现有代码重装、不拉更新 | `bash install.sh --no-pull` |
| 卸载服务（保留 `backend/.venv`） | `bash install.sh --uninstall` |
| 卸载并删除 `backend/.venv` | `bash install.sh --uninstall --purge` |

或手动：

```bash
cd hiyori/backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
./run.sh                    # 默认 12345；换端口：PORT=8000 ./run.sh
```

打开 `http://<linux机器IP>:12345` 就能看到界面。记下这个 IP。

### 开机自启（systemd，可选）

`/etc/systemd/system/hiyori.service`：

```ini
[Unit]
Description=Hiyori Dashboard
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=/path/to/hiyori/backend
ExecStart=/path/to/hiyori/backend/.venv/bin/uvicorn main:app --host 0.0.0.0 --port 12345
Restart=always
RestartSec=5
User=youruser

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now hiyori
```

> 上面是最小可用的单元。`install.sh` 生成的那份**以 root 运行**（没有 `User=`），但带了
> `ProtectHome=read-only`、清空 capabilities、限制地址族等加固；要非 root 就按这里手写，
> 仓库别放在 `/root` 下。

---

## 2. 平板显示（Windows，浏览器 kiosk 全屏）

用 Chrome 或 Edge 全屏打开后端地址即可。新建一个快捷方式，目标填：

```
chrome.exe --kiosk --app=http://<linux机器IP>:12345 --user-data-dir=C:\hiyori-kiosk --noerrdialogs --disable-pinch --overscroll-history-navigation=0
```

（Edge 把 `chrome.exe` 换成 `msedge.exe`，其余相同。）

> **别加 `--incognito`。** 每台设备的设置（城市 / AI 源 / 语言 / **地震全屏最小震度** / 夜间减光）
> 都存在浏览器的 localStorage 里；无痕模式在窗口关闭（也就是每次平板重启）时全部丢弃，
> 你设好的 5弱+ 第二天就悄悄变回服务器默认值。`--user-data-dir` 给它一个独立、持久的配置目录。

把该快捷方式放进「启动」文件夹（`Win+R` → `shell:startup`）即可开机自动全屏显示。
关闭平板的休眠/锁屏（设置 → 电源和睡眠 → 屏幕/睡眠：从不）。

> 平板端只是一个浏览器页面，所有抓取/解析都在 Linux 后端完成，平板负担极小。

---

## 3. 预览地震界面（不用等真地震）

**默认关闭**。想预览时在 `backend/config_local.py` 里写一行 `ENABLE_DEMO = True` 并重启后端，浏览器访问：

- `http://<IP>:12345/api/demo/quake` → 模拟一次「地震情報」全屏
- `http://<IP>:12345/api/demo/eew`   → 模拟一次「緊急地震速報」全屏（红色脉冲）

120 秒后自动消失。**看完记得删掉这一行再重启。**

> ⚠️ 为什么默认关：这两个接口**无鉴权**,而且是 `GET`——任何能访问该端口的人,
> 以及任何链接预取 / 浏览器推测导航 / 爬虫碰到这个 URL,都能让所有平板弹出一次假地震全屏。
> 假警报会训练人忽略真警报,而地震警报是这个仪表盘里唯一真正要紧的功能。
> 开着的时候后端每次启动都会在 `journalctl -u hiyori` 里打一条 WARNING 提醒。

---

## 4. 自定义

所有可调参数都列在 `backend/config.py`。**改动写进 `backend/config_local.py`**（自己新建，不进 git，
里面写 `变量名 = 值`，会覆盖 `config.py` 的同名项），改完重启后端：

```python
# backend/config_local.py
DEFAULT_CITY = "osaka"
CUSTOM_LINK = "http://10.0.0.5:8123/"
```

> 直接改 `config.py` 也能生效，但仓库里的文件一改过，`bash install.sh` 升级时 `git pull` 就会停下来要你处理。

| 想改的东西 | 改哪里 |
|---|---|
| 切换城市 / AI 源 | 平板上点左上角地区名进设置选(每台设备各自记忆);默认值改 `DEFAULT_CITY` / `DEFAULT_AI_SOURCE` |
| 增删城市 | `CITIES` 列表(加一行:id / 名称 / JMA `area_code` `class10_code` / `city_code` / 经纬度,码见 [JMA area.json](https://www.jma.go.jp/bosai/common/const/area.json);`city_code` 是其中 class20s 的市区町村码,用来查警報・注意報,不填则按 class10 整个地区算) |
| 顶栏自定义链接的默认值 | `CUSTOM_LINK`(每台设备也可在设置里各自填写) |
| 增删 AI 源分组 | 改 `AI_SOURCES`(加一组:id / 显示名 / mode / feeds);主要ニュース源改 `NEWS_JAPAN` |
| 严重灾害警报关键词 | `ALERT_KEYWORDS`(想收台风/暴风就加 `"台風"` `"暴風"`);`ALERT_ONLY_IF` 限定某类只置顶带指定字样的帖(如 緊急地震速報 须含「強い揺れに警戒」);`ALERT_MAX` 置顶条数(默认 3);`ALERT_MAX_AGE` 单条最长置顶时间(默认 12 小时);`ALERT_FEED` 为 NERV 源;`ALERT_REFRESH` 为轮询间隔(默认 60 秒,条件请求,变化即推送) |
| 地震全屏保持时长 | `EARTHQUAKE_HOLD_SECONDS`（默认 120 秒） |
| 全屏最小震度(默认值) | `EARTHQUAKE_MIN_SCALE`（默认 30=震度3；每台设备可在设置里改。10=1 40=4 45=5弱…） |
| 汇率货币对 | `FX_BASE` / `FX_QUOTE`（币种代码,如 CNY/JPY）+ `FX_BASE_LABEL` / `FX_QUOTE_LABEL`（显示名,如 元/円） |
| 是否显示 EEW 训练报 | `EARTHQUAKE_SHOW_TEST` |
| 雨云雷达 | `RADAR_ZOOM`(雷达画面的地图缩放,默认 8;JMA 雨量瓦片只有 6–10)/ `RADAR_PAST_MIN`(回看多少分钟实况,默认 60)/ `RADAR_STEP_MIN`(前 1 小时的帧间隔,默认 30,须为 5 的倍数)/ `RADAR_HOURS`(预测到几小时后,默认 6;JMA 10 分钟一更的那套预报只到 +6 小时,调大不会多出帧)/ `RADAR_QUAKE_HOURS`(地震画面叠加的雨量预报小时数,默认 12;第 7–12 小时为 5 km 数值预报,比 1–6 小时粗、准确度低)/ `RADAR_QUAKE_ZOOM`(地震画面叠雨用的瓦片缩放,默认 6;JMA 雨量瓦片 z≤5 为空白) |
| 关掉 Wolfx 预警源 | `WOLFX_EEW_WS_URL = ""`（关掉后只剩 P2P 的「警報」,没有「予報」） |
| 默认语言 | `DEFAULT_LANGUAGE`（`ja`/`zh`/`en`） |
| 加新语言 | 在 `frontend/i18n.js` 复制一个语言块翻译即可 |

---

## 5. API 接口与文档

后端是 FastAPI,自带**交互式接口文档**(数据源全免费无 key,接口也无鉴权):

- **Swagger UI** → `http://<IP>:12345/docs` （可直接点 “Try it out” 调用）
- **ReDoc** → `http://<IP>:12345/redoc`
- **OpenAPI JSON** → `http://<IP>:12345/openapi.json`

> 这几个页面供**运维/开发**在有网的机器上查看;平板前端本身零外部依赖(严格 CSP),不受影响。

> 接口无鉴权,只应暴露在内网。后端对所有响应附带 `X-Content-Type-Options: nosniff`、
> `Referrer-Policy: no-referrer`、`Content-Security-Policy: frame-ancestors 'none'`
> (`frame-ancestors` 在 `<meta>` 里按规范无效,只能走响应头,故与页面内的 CSP 分开下发)。

### HTTP 接口一览

| 方法 · 路径 | 说明 |
|---|---|
| `GET /api/health` | **各上游存活状态**(每路数据源的成功/失败/陈旧秒数、`stale` 标记 + 地震长连接状态)。见下 |
| `GET /api/config` | 前端启动默认值:语言 / 城市 / AI 源 / 地震全屏阈值 / 🗾 列表条数 / 自定义链接 / `build`(前端文件指纹,见下) |
| `GET /api/cities` | 可选城市列表 `[{id,name,lat,lon}]` |
| `GET /api/ai-sources` | 可选 AI 源分组 `[{id,name,lang}]` |
| `GET /api/weather?city=` | 今日+周间预报(JMA)。`today.now` 为 AMeDAS 当前实测 `{temp,humidity,wind,time}`(取不到为 `null`),`today.pops` 为接下来几段 6 小时降水概率;省略 `city` 用默认城市。`icon` 不是 emoji 而是图形说明(`sun`、`sun+cloud`=時々/一時、`sun>rain`=後),由 `frontend/icons.js` 画 |
| `GET /api/weather/hourly?city=` | 逐时预报条(met.no),每次请求按当前时刻切片;两小时一格时雨量为两小时合计 |
| `GET /api/weather/warnings?city=` | 正在发布的気象警報・注意報 `{known, items:[{code,name,level,leveled}]}`,重的在前。`known:false` = 一小时内没取到过,**不等于没有警报** |
| `GET /api/weather/rain?city=` | 该城市所在点一小时内的雨量 `[{ts,mm}]`(最新实况,然后每 10 分钟到 +60 分);没有当前实况时 `[]` |
| `GET /api/news?ai=` | `{ai, aiPending, japan}`:AI 栏(按 `ai=` 选源)+ 主要新闻(Google News,NERV 警报置顶 `alert:true`);`aiPending` = 这个 AI 源第一次用、还在抓,几秒后再问 |
| `GET /api/news/qr.svg?u=` | 某条新闻链接的二维码;`u` 必须是 `/api/news` 最近约 6 小时内发出过的新闻的 `link`,否则 404 |
| `GET /api/fx` | 汇率 `{base,quote,rate,updated,baseLabel,quoteLabel}` |
| `GET /api/anime` | 今日新番 `[{time,title}]`(次日凌晨用 24:00–29:59) |
| `GET /api/holiday` | 未来日本节日 `[{date,name}]` |
| `GET /api/earthquake/current` | 当前占屏中的地震事件(否则 `{}`);预警带 `wave`(走时表与各城市的到达秒数) |
| `GET /api/earthquake/recent` | 最近 N 次地震(新→旧,供 🗾 浏览) |
| `GET /api/earthquake/latest` | 最新一次地震 |
| `GET /api/radar/frames?city=` | 雨云雷达帧列表 `{city,now,frames:[{time,kind,layer}]}`:旧→新,`time` 为 JST,`kind` 为 `obs`(实况)/`fcst`(预测),`now`=最新实况帧下标。帧列表全国共用一份,缓存约 60 秒 |
| `GET /api/radar/quake` | 地震画面叠加用的逐小时雨量预报 `{box,frames:[{time,image,coarse}]}`:旧→新,下一小时到 `RADAR_QUAKE_HOURS`,`coarse`=+7 小时起的 5 km 数值预报;每张 `image` 覆盖 `box`=[西经度,南纬度,东经度,北纬度] 的经纬度网格。与 `/api/radar/frames` 共用缓存,失败或数据过旧时 `frames: []` |
| `GET /api/radar/view/{city}/{W}x{H}/base.jpg` · `GET /api/radar/view/{city}/{W}x{H}/{layer}.png` · `GET /api/radar/outlook/{member}/{basetime}/{validtime}.png` | 拼好的整图:城市雷达的暗色底图 / 某帧雨量(城市居中,`W`、`H` 为 64 的倍数、≤2048),地震画面某小时雨量。未知城市/尺寸/图层直接 404、不访问上游;只取日本范围内的瓦片(瓦片 LRU 32 MB、整图 LRU 48 MB,按总字节封顶,同一瓦片/整图并发只做一次);底图瓦片 404 按空白海面处理;雨量瓦片少量 404(≤1/4)时该处留空、图只缓存 1 分钟,更多则说明该帧还没发全,与任一瓦片失败/超时一样→502 且不缓存 |
| `GET /api/demo/quake` · `GET /api/demo/eew` | 注入样例事件预览地震屏(仅 `ENABLE_DEMO=True` 时挂载) |

所有数据接口在上游抓取失败时保留上一份好数据(`last-good`),永不返回空白栏。

### 上游存活状态 `/api/health`

正因为**所有失败路径都降级成"保留上一份好数据"**,上游挂掉时屏幕上什么都不会变——
"一切正常"和"这栏已经三小时没更新了"从外面看一模一样。这个接口是唯一能区分两者的地方:

```jsonc
{
  "status": "ok",              // 任一数据源失败或地震长连接断开 → "degraded"
  "degraded": [],              // 具体是哪几路
  "uptime": 3600, "clients": 2,
  "quake": { "connected": true, "offlineFor": 0, "reconnects": 0,
             "fallbackActive": false },   // fallbackActive=已切到気象庁备用源
  "feeds": { "weather": { "ok": true, "lastOkAge": 42, "consecutiveFails": 0,
                          "lastError": "", "staleAfter": 1800, "stale": false }, /* … */ }
}
```

`stale` = 这路数据上一次成功距今已超过 `staleAfter` 秒(三个刷新周期)。平板据此把对应面板
**调暗并打上「更新停止」角标**——数据还是最后一份好的(设计如此),但看的人能分清
「今天没新闻」和「这一栏三小时前就停了」。从未成功过的数据源不算 stale,面板上是它自己的占位文案。

数据源失败/恢复时后端会往 `journalctl -u hiyori` 打一条 WARNING(**只在状态变化时打**,
长时间故障不会刷屏)。平板上则表现为右上角 🗾 出现小圆点:琥珀=正在用備用地震源、红=完全收不到地震信息。

响应里还有 `build`:前端文件的指纹。平板的页面一开就是几个月,升级后端后旧页面会一直留在屏幕上;
平板每 2 分钟比较一次,变了就自己刷新——正显示地震、雷达、链接页或设置时不刷,等关掉之后再说。

### WebSocket 实时地震推送

```
ws://<IP>:12345/ws
```

连接后:若当前有仍在保持期内的地震,立即补推一次;之后每来一次地震/EEW 推送一条:

```json
{ "type": "earthquake", "event": { "kind": "eew|quake", "maxScale": 50,
  "hypocenter": {"name":"…","depth":…,"magnitude":…}, "regions": […],
  "expiresAt": 1780000000, "cancelled": false, "…": "…" } }
```

`kind` 为 `eew`(緊急地震速報,红色脉冲)或 `quake`(地震情報)。前端据此切换全屏地震布局;`maxScale` 低于本机阈值则只进 🗾 列表(`maxScale=-1` 未知强度时:EEW 按“宁可误报”仍全屏,551 则遵守阈值)。

`bulletin` = 同一次地震的**第几报**——551 用报文类型(`ScalePrompt`→`DetailScale`…),556 用序号(第1報/第2報)。写法不同但作用一样,只用于相等比较("这条我是不是已经显示过了")。
`source` = `p2p`、`wolfx` 或 `jma`(备用源)。`areas` = 按細分区域的震度(上色用),`regions` = 按都道府县的震度(列表用);`eewId` = 这份地震情報对应哪次预警;`tsunamiGrade` = 発表中的津波予報等级,`tsunamiAlarm` = 要不要为它占屏。完整字段见 `backend/earthquake.py` 的 `normalize_quake` / `normalize_eew`。
连接时补推的事件 `holdFor` 是**剩余**秒数(与 `/api/earthquake/current` 一致),不是整段保持时长。

同一条连接上还有三种消息:

```json
{ "type": "alerts", "items": [ { "title": "【津波警報】…", "source": "NERV", "alert": true } ] }
{ "type": "warnings" }
{ "type": "ping" }
```

- `alerts`:置顶警报集合**发生变化**时推送:気象庁 正在生效的津波予報(P2P 552,一变即推;`link` 为空、`ts` 为 0)
  在最前,其后是 NERV 严重灾害警报(津波/特別警報/Jアラート…)。
  NERV 由后端每 `ALERT_REFRESH`(60 秒)条件轮询一次,不再跟着 5 分钟的新闻循环走——
  以前一条海啸警报要等新闻循环 + 平板 5 分钟轮询,最坏约 10 分钟才上墙,现在约 1 分钟。
  平板收到后立刻重取 `/api/news`(警报置顶在主要ニュース栏,`/api/news` 在请求时合成,不等新闻刷新)。
- `warnings`:某个正在使用的城市的気象警報・注意報变了;平板收到后重取自己城市的 `/api/weather/warnings`。
- `ping`:每 10 秒一次的心跳。浏览器自己发现不了半开的 WebSocket(Wi-Fi 闪断后 readyState 仍是 OPEN、
  却什么都收不到,包括下一条緊急地震速報);平板连续 3 次没收到心跳就主动重连,服务端连接时会补推仍在保持期内的事件。

---

## 结构

```
hiyori/
├── backend/
│   ├── main.py             FastAPI：API + WebSocket + 托管前端 + 缓存/健康
│   ├── config.py           所有可调参数
│   ├── weather.py          JMA 天气抓取与解析(+AMeDAS 实测、met.no 逐时)
│   ├── warning.py          気象警報・注意報(气象厅 r8 格式,按市区町村)
│   ├── travel.py           地震波走时(气象厅走时表),给预警倒计时用
│   ├── news.py             RSS 标题聚合
│   ├── fx.py               汇率抓取 (open.er-api)
│   ├── anime.py            今日新番放送 (AniList,备用 Jikan/MAL)
│   ├── holiday.py          日本祝日倒计时 (holidays-jp)
│   ├── earthquake.py       P2P地震情報 WebSocket 客户端(地震情報・EEW・津波予報)+ Wolfx 解析
│   ├── earthquake_jma.py   気象庁 XML 备用地震源（P2P 挂掉时接管）
│   ├── stations.json       震度観測点 → 細分区域（tools/build_map.py 生成）
│   ├── radar.py            雨云雷达：帧列表（JMA）+ 瓦片取回、缓存与拼图（Pillow）
│   ├── requirements.txt
│   └── run.sh
├── frontend/               零依赖零构建；classic script，加载顺序即契约
│   ├── index.html
│   ├── style.css           暗色主题，vh/vw 自适应
│   ├── core.js             共享状态 / t() / JST 日期助手 / 时钟
│   ├── icons.js            天气图标与界面图标(SVG,不用系统 emoji)
│   ├── weather.js          警报/降雨标签 + 今日卡片 + 周间 + 逐时
│   ├── news.js             两栏新闻 + 裁切适配 + 顶部横幅 + 详情弹窗(二维码)
│   ├── widgets.js          汇率 / 祝日 / 新番
│   ├── quake.js            地震占屏 + WebSocket + 🗾 列表 + 数据源健康角标
│   ├── radar.js            雨云雷达全屏动画(点当天天气进入)
│   ├── app.js             设置面板 + 事件绑定 + init（**必须最后加载**）
│   ├── map.js              自绘日本地图（SVG：震度上色与标注、震源、P/S 波、雨图层）
│   ├── i18n.js             多语言文案
│   └── japan.map.json      全国 191 个細分区域的边界（已生成，~80KB，传输时 gzip 到 ~27KB）
├── tests/                  见 tests/README.md（离线单测 + `-m live` 契约测试）
└── tools/
    └── build_map.py        从气象厅 GIS 数据生成 japan.map.json 和 stations.json（一般无需再跑）
```

> 前端拆成多个 `<script>` 但**没有引入任何构建步骤或模块加载器**——它们共享一个全局作用域，
> 所以 `index.html` 里的**加载顺序就是唯一的契约**：`i18n.js`、`core.js` 最先（文案与共享状态），
> `app.js` 最后（唯一有顶层执行代码的文件）。改动时别打乱顺序。

> 地图数据来自气象厅的「地震情報／細分区域」GIS 数据,相邻区域共用同一条边界(化简后不会出现缝隙),小于约 3 km 的小岛略去。
> 只有气象厅重划区域或增设观测点时才需要重新生成,步骤写在 `tools/build_map.py` 开头。

---

## License

本项目采用 **GNU General Public License v3.0**，全文见 [LICENSE](LICENSE)。

```
Copyright (C) 2026 <gosoki>

日和 Hiyori is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License v3.0 as published by the Free
Software Foundation. It is distributed WITHOUT ANY WARRANTY. See the LICENSE
file for details.
```

第三方素材/数据(各自版权方所有,非本项目 GPL 覆盖):
- 地图边界、震度観測点:出典：気象庁(予報区等GISデータ、震度観測点一覧),加工して作成
- 数据源:気象庁 (JMA) / P2P地震情報 / Wolfx / NHK・Yahoo!・Hacker News・ITmedia (RSS)
- 雨云雷达:出典：気象庁(ナウキャスト・降水短時間予報)・国土地理院(地理院タイル 淡色地図)
