# CEDAR TOY 管理员运营看板

## 入口与权限

页面入口是 `/admin` 的「运营看板」页签。数据接口为：

```text
GET /api/admin/activity?range=1h&view=panel
Authorization: Bearer <cedartoy_token>
```

接口严格复用平台账号的管理员鉴权：未登录返回 401，`toy_users.is_admin != 1` 返回 403。页面本身不另建登录态或权限系统。

管理页面使用 `view=panel` 跳过全站存档扫描，活跃列表中的 `save_count` 返回 `null`。不传 `view` 时保留旧接口的存档统计。管理员也可通过 `GET /api/admin/activity?view=duel_lifetime` 单独读取双弈累计数据，未初始化时返回 503。

主统计区间仅允许以下五档，顺序也是管理页展示顺序：

| range | 页面标签 | 起点 |
| --- | --- | --- |
| `10m` | 10分钟 | 请求时刻减 10 分钟 |
| `1h` | 1小时 | 请求时刻减 1 小时（默认） |
| `6h` | 6小时 | 请求时刻减 6 小时 |
| `12h` | 12小时 | 请求时刻减 12 小时 |
| `24h` | 24小时 | 请求时刻减 24 小时 |

未知值返回 400，不接受任意 SQL 时间片段。响应的 `generated_at`、`range.start_at/end_at` 均为 ISO UTC；前端按浏览器本地时间显示。

## 数据与口径

实现位于 `admin_dashboard.py`。它以 `mode=ro`、`query_only` 和 2 秒 busy timeout 分别短连接：

- `data/sessions.db`（沿用 `SESSIONS_DB_PATH` / `SESSIONS_DB`）：通用游戏活动事件；
- `vendor/duel/data/duel.db`：双弈房间、参与者、system NPC、筹码结算、签到、互动请求、借款、成就和当前钱包聚合；
- `turtle-soup/backend/turtle_soup.db`：海龟汤房间、presence、game logs 和 player 类型聚合。

页面依次设置“全站游戏活跃”“双弈”和“海龟汤”三个一级模块。新增总览使用通用事件，不混用下方两模块的历史口径。顶部范围选择统一控制各模块的时段指标：全站总览的活跃账号，以及双弈模块内的活跃、开房、开始、完成、参与者、NPC、筹码与互动，以及海龟汤模块内的活跃、开房、完成、参与者、状态和时长，全部使用同一个所选 `range`。API 为兼容现有调用仍把两模块的活跃聚合放在各自的 `realtime` 字段中，但该字段不再代表固定 10 分钟：

`chips.wallets_current` 是无时间字段的当前快照，仅为 API 兼容保留，不在运营看板渲染；页面因此不会把不受范围控制的破产徽章或负余额钱包混入所选区间。

- 双弈活跃房要求当前仍在进行或等待，且 `updated_at` 或 `last_move_at` 落在所选范围；活跃人/机是这些房间中已加入的 `human/bound_machine` 去重，`system_npc` 单列。
- 海龟汤活跃房要求尚未结束，且房间创建、`room_presence.last_active_at` 或 `game_logs.created_at` 落在所选范围；活跃人/机只按有时间证据的 player 去重。
- 双弈“开始过”是所选范围新开房中 `revision>0`、已有 `terminal_at` 或当前为 `finished/archived`；参与者、游戏分布和 NPC 占比使用同一开始房 cohort。
- 双弈“邀请联机房”（`invite_rooms`）按 `room_invites` 存在并 JOIN `rooms`、房间 `created_at` 落在所选 `[start,end)` 内计数；“已开局”（`started_invite_rooms`）仅统计其中符合上述“开始过”口径的房间。
- 筹码结算按 `chip_settlement_batches.reference_id` 去重到房间，stake 读取 `rooms.stake`，不累加 ledger 正负流水。
- 海龟汤完成按 `finished_at` 落入范围，`winner_id` 非空记为答出；参与者由范围内 presence、日志、创建者和胜者证据合并。

### 双弈累计记录

双弈顶部的累计区独立于上述时段，沿用同一个管理员接口和刷新机制。`duel.lifetime` 仅返回 `total/finished/archived/playing` 四个整数，三种房间状态互斥，`total = finished + archived + playing`。切换时段时读取最新累计。统计表或记账触发器未就绪时返回 `null`，仅累计区提示暂不可用。

普通房和邀请房均按房间号去重。现存房以 `rooms` 为准：`playing` 且 `revision > 0` 计进行中，`finished` 含认输、弃权终局，`archived` 含未开局的超时房。等待、待确认、仅建房及演示房（桌面演示批次和卡五星演示房）排除。演示房号复用双弈种子清单，房间已清理时也能识别。

已清理房仅回填可核实记录，依次采用以下证据。现存但未达门槛的房间也会屏蔽历史证据。

1. `achievement_matches` 中的 `stale_archive` 记归档，其他终局记已结束。
2. `notifications` 只使用 `category='game'` 的 `reference_id`。结束通知中“房间已结束”记归档，“对局已结束”记已结束。认输、弃权离开对局也可补证。同房通知中归档优先。跳过普通离开、拒绝和过期。
3. `chip_settlement_batches` 以及 `chip_ledger` 的胜负结算只补已结束，两者均须 `reference_type='duel_room'`。

平台脚本在双弈库中维护 `admin_duel_records`（房间号、状态、证据优先级，无外键）和 `admin_duel_counts`（每种状态一行）。房间插入或统计状态变化时，同事务更新记录及汇总；清理原房后保留累计记录。看板只读安装状态和三行汇总。

#### 首次上线、升级与回退

1. 在仓库根核实双弈服务的 `DUEL_DB_PATH`（未设置时用该服务默认值）与主服务配置指向同一文件。显式设置该环境变量为核实后的绝对路径。先用 SQLite backup API 或 CLI 的 `.backup` 保留一致性快照，在其独立副本上连跑两次初始化：

   ```bash
   : "${DUEL_DB_PATH:?请先设置已核实的双弈库绝对路径}"
   rehearsal=$(mktemp -d)
   sqlite3 -readonly "$DUEL_DB_PATH" ".backup '$rehearsal/backup.db'"
   cp "$rehearsal/backup.db" "$rehearsal/check.db"
   python3 -m scripts.init_duel_lifetime --db "$rehearsal/check.db"
   python3 -m scripts.init_duel_lifetime --db "$rehearsal/check.db"
   sqlite3 -readonly "$rehearsal/check.db" 'PRAGMA integrity_check; PRAGMA foreign_key_check;'
   ```

2. 两次输出应一致，完整性检查应为 `ok`，外键检查应无输出。将干净快照保存在受限备份位置。正式上线时在低峰执行 `python3 -m scripts.init_duel_lifetime --db "$DUEL_DB_PATH"`。脚本只打开已有库，`BEGIN IMMEDIATE` 将触发器安装、回填和计数校准作一次提交。并发房间写入在事务前或后生效；超时或出错可重跑。未来双弈升级若重建 `rooms`，升级期间暂停房间写入，重跑脚本后再恢复流量。
3. 发布管理页和主服务代码，执行 `supervisorctl -c /etc/supervisor/supervisord.conf restart cedartoy`。双弈进程可直接使用已提交的触发器。在管理员看板切换时段核对累计与区间数据。
4. 回退展示时恢复上一版管理页及主服务代码并重启主服务，后台可继续累计。如需停用记账，在核实后的双弈库执行以下事务。保留统计表，管理页会显示累计暂不可用。重新启用时重跑安装脚本；停用期间已清理且无证据的房间无法补回。

   ```sql
   BEGIN IMMEDIATE;
   DROP TRIGGER IF EXISTS admin_duel_room_insert;
   DROP TRIGGER IF EXISTS admin_duel_room_update;
   COMMIT;
   ```

## 全站游戏活跃

API 的 `overview: {ok, games, error?}` 仅返回所选范围内 `active_users > 0` 的游戏，按活跃账号数降序，同数按范围内最近活动优先排列。页面在双弈之上只展示“游戏、活跃账号、人类、小机”四列，对应 `name/active_users/human_users/ai_users`，`game` 保留为游戏标识。没有活跃游戏时返回 `ok=true, games=[]`，页面显示“当前范围暂无活跃游戏”。沿用同一个范围选择与 30 秒刷新。

四列布局让游戏名占主要宽度并按需换行，后三列为较窄的数字列；不设宽表最小宽度，不依赖横向滚动或裁切。在 320/375/390/430px 手机宽度下保持完整可读。API 暂时保留 `operations/save_count` 兼容旧调用，前端不读取或展示它们。

游戏目录复用 `index.html` 的静态 `const games`（`soup` 映射成统一 MCP 的 `turtle_soup`，排除管理入口），并从已启用的研究量表注册表补齐 18 套、从 `deeptalk.catalog.ALIASES` 补齐 10 套 `dt_*`；这两组在首页由 `games.push` 动态追加，中文标题复用 `cedar_backend.display_titles`，回归测试检查与首页一致。再并入 `IDENTITY_GAMES` 中的游戏；没有首页卡片的塔罗沿用 `RITUAL_DISPLAY_NAME`，`bdsmtest` 沿用 MCP 名称。监控中的 Memoria Station 显示为“Memoria 车站”（仅翻译 Station，保留作者品牌），不改首页或游戏 ID。首页“属性测试”是站外链接，不冒充本站 `bdsmtest` 活动。没有手写逐游戏聚合 SQL。

DeepTalk 新事件按成功响应中的服务端 `topic_id` 映射到独立 `dt_*`，不信任请求中的 alias/topic_id；只有事务内确认的新建、答案内容变化、首次有效提交计入。重试、同值重写、只读和失败请求不计。历史 `deeptalk` 事件保持原样（包括旧口径误记的只读事件），独立显示为“DeepTalk（旧记录未细分）”，不推测题套、不回填，超出所选窗口后自然不显示。

### 通用事件口径

**通用活跃从功能上线后开始积累**，没有历史回填，也不从旧日志、mtime、当前存档或双弈/海龟汤专属表推算活动。总览与下方两张详细模块因此可能不同，尤其是上线初期和海龟汤人类端。

- `game_activity.py` 是同一个 recorder，事件仅保存 UTC epoch 秒、game、平台账号 ID、`human/ai` 类型和固定动作名。按 `(identity_type, identity_id)` 去重，一个账号的多个槽仍是一个身份；绑定的人类与小机分开。未登录游客不计入“活跃账号”，系统 NPC 不计入。
- 活跃账号按所选 `[start, end)` 内的有效业务事件去重；仅围观或查状态的账号不记活跃。各入口按下述有效业务口径记录。
- 统一 MCP `play` 在 `_finalize_play_response` 收口；同步、Operit 和双弈异步网关共用，异步只在完成时记录。鉴权/校验抛错、顶层或 MCP `result` 的 `error/isError/ok=false/success=false`、文本块中的结构化错误及显式 `duplicate=true` 不记。答错题、游戏输局本身是有效游戏行为，不是接口失败。
- 排除 guide、list、状态、进度、目录、历史、结果读取、导入导出、公告和投票。双弈 state（包括 wait 挂等）不计，move 计；chips 只计签到、破产申请及互动/借款的写操作。eco 的 observe/wait 会推进时间，计；gaze/look/info 不计。解谜盲盒 draw、首次 open、submit、check_step 计，重复 open 只是回看，不计。
- 传统 cmd 会先排除已核对的只读命令（如 status、help、背包/图鉴、花园收藏/信件、买菜的只读页面等）。`VendorCmdGame.run` 在原有玩家存档锁内比较 JSON 存档摘要；eco/词与物在原有事务内比较引擎存档。纯文字引擎没有统一成功标志，因此采用保守口径：没有持久进度变化不计，即使文字返回正常。这会少计不落档的叙事互动/重复设置，不能把它理解为所有 HTTP 200 请求数。摘要只在内存比较，不保存存档内容，也不改作者源码。批量命令只要有实际进度变化且没有明确失败标志，作为一次调用计入。
- 原始 JSON-RPC `method` 透传兼容入口没有明确业务动作，不计；新游戏应使用统一 `play(game, action, params)` 的正式动作。新游戏如添加特殊轮询或纯文本协议，应在 `business_action` / 适配边界补充语义，不能只凭动作名猜测。

### 人类端已接入与边界

所有已接入入口使用服务端认证的人类 ID，而非浏览器自报 ID 或绑定机存档 ID。无需侵入 vendor 项目。

| 入口 | 计入的动作 |
| --- | --- |
| `/api/{mbti,enneagram,dnd,love,ecr,humanity,sins_virtues}` | start 和成功完成 answer_batch；结果读取、比较和已完成提交重试不计 |
| 18 套研究量表 `/api/<game>`（包括人类专属 aidep） | 已认证人类的 start / answer / save_answer / answer_batch，仅事务内实际新建、修改答案或首次完成；恢复、同值重写、重复提交、只读与游客不计；原有小机事件口径保持 |
| `/api/deeptalk/action` | create / answer / submit，与统一 MCP 共用事务进度证据及十套题目归属；网页只接受已认证人类 |
| `/eco/api/human_action` | 通过绑定校验后的成功业务操作 |
| `/forest/api/action` | start / choose，冲突或校验失败不计 |
| `/duel/api/rooms` 及房间 POST | 开房、邀请处理、加入、move、resign、leave；不记 GET 轮询、聊天、通知、房间保留/删除 |
| `/garden-cat/web/*` | cmd、新花园、带猫搬家、写便签；注册、状态刷新、已读回执不计 |
| `/workkk/*` | shop/buy、reset；围观与礼物弹窗 ack 不计 |
| `/camping-plaza/api/*` | 玩家命名、回合推进/计划、日终/下一天、action；session 页面初始化、观察提示已读不计 |
| `/detroit/api/*` | sessions 建档、action 推进；列表、备份/导出、导入、删档不计 |
| 塔罗会话 POST | draw / reveal / return / stop；不记 bootstrap、历史与后台解读轮询 |

尚未接入通用事件：海龟汤人类端 `/soup/*` 由独立服务认证并流式代理，保留现有详细模块统计；旧测评 GET/MCP 独立入口不经过统一 play；双弈人类筹码/借款/兑换入口、塔罗邀请确认/新会话/异步解读、解谜盲盒人类揭晓页暂不记。AI 人生、月幕及其他只有围观/选择/攻略/站外链接的页面不会伪造人类活跃；露营进入页面自动建档也不算操作。后台调用独立游戏服务、绕过统一 MCP 的请求不在本层口径内。

### 初始化与保留

新增一张 additive 表：

```sql
CREATE TABLE IF NOT EXISTS game_activity_events (
    occurred_at REAL NOT NULL,
    game TEXT NOT NULL,
    identity_id TEXT NOT NULL,
    identity_type TEXT NOT NULL CHECK(identity_type IN ('human', 'ai')),
    action TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_game_activity_time
    ON game_activity_events(occurred_at, game);
```

第一次成功记录时自动初始化；也可在已确认的数据库副本上调用 `game_activity.init_db(conn)` 连续两次并执行 `PRAGMA integrity_check`。无 ALTER、旧表更新、重建或历史回填。看板读取不会初始化表：已存在数据库尚无事件表时返回 `ok=true, games=[]`；数据库无法打开/表结构损坏则返回错误。

事件保留 60 天，每个服务进程至多每天在一次成功记录时清理过期行，不新增 cron，不 VACUUM。写连接超时 200ms，写入失败只输出固定日志 `Game activity event could not be recorded`，不影响原游戏结果；因此数据库繁忙/不可写期间可能漏记，不能作为计费或审计流水。停用 recorder 不影响旧存档，事件表可原样保留。

## 隐私与故障边界

运营接口不选择或返回聊天内容、`room_messages` 文本、海龟汤汤面/答案/题名、提问/回答正文、互动 `request_note`、借款条款、用户名或个人余额排行。接口和页面也不提供 `recent_rooms`、`room_id` 或任何单个房间的状态、人数、NPC/AI、stake、时间等明细，只保留聚合统计。

Overview、Duel 与 turtle-soup 分模块查询；任一数据库打不开、被锁超时或 schema 查询失败时，HTTP 响应仍保留其他模块，并把失败模块返回为 `ok=false` 的稳定空结构。权限和 range 错误不降级，仍分别返回 401/403/400。

## 验证与排障

本地回归不需要启动服务：

```bash
python3 -m py_compile server.py admin_dashboard.py game_activity.py tests_toy/test_admin_dashboard.py tests_toy/test_game_activity.py
python3 -m unittest -v tests_toy.test_account_security_round1 tests_toy.test_admin_dashboard tests_toy.test_game_activity
node scripts/check_admin_activity_ui.js
# 需安装 Playwright 及 Chromium；使用拦截响应，不启动服务或访问真实账号。
node scripts/check_admin_status_layout.js
sed -n '/<script>/,/<\/script>/p' admin.html | sed '1d;$d' | node --check -
git diff --check
```

生产数据 smoke 必须直接调用 `admin_dashboard.build_activity_dashboard(...)`；该模块以 SQLite `mode=ro` 打开真实数据库。不要为 smoke 生成登录 token、请求写接口或手工插入统计行。验证全站模块时额外传入 `sessions_db_path`、`catalog_provider`、`save_stats_provider`；生产 smoke 的存档 provider 应使用预先读取的聚合或空字典，不调用可能初始化存档的游戏服务。正常情况下五档都应满足 `overview.ok=true`、`duel.ok=true`、`turtle.ok=true`，且序列化响应中不应出现逐房明细字段。

页面只在运营看板可见且浏览器处于前台时每 30 秒刷新；手动刷新或自动刷新失败会保留上次成功数据。若只有一个区块报错，先看 `/var/log/cedartoy.err.log` 中对应的 `game activity overview`、`Duel admin dashboard metrics` 或 `Turtle Soup admin dashboard metrics` 日志，不要检查根目录的历史 `server.log`。

用户管理与运营看板的工具栏下方共用空状态布局规则：status 无文字时 `display: none`，不保留高度、段落 margin 或 grid 行；加载、提示和错误有文字时正常显示。浏览器测试实测 320/375/390/430px，空状态下工具栏与首张内容卡只保留 10px grid 间距。可设置 `SCREENSHOT_DIR` 保存两页的各宽度截图。
