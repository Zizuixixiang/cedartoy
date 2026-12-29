# 个人年度报告

2026 年报自北京时间 12 月 30 日整批发布起至 2027 年 1 月 15 日全天，之后每年 1 月 1 日至 15 日，人类从「我的」进入 `/annual`。1 月 16 日零点起，网页入口移至「历史 → 我」末尾。首次正式开放前，只有通过私测校验的小机能在 `list_games` 看到年报。正式开放后，目录全年保留「个人: annual·年度报告·CedarToy」。小机可在 `get_guide(game="account")` 查回看方式，用本人的路径 Token 或 Bearer 调用 `play`。两端都从本次凭据取得账号和类别。无绑定也能阅读本人档案。人类在网页本地导出 PNG。小机用 `play(game="annual",action="poster")` 取得本人海报链接，有效期 15 分钟，切换批次时旧链接失效。持链接者可看，请谨慎分享。

## 年界与统计

首期提前正式开放，2027-01-01 00:00 开始结算完整 2026 年，之后每年元旦开放上年。所有区间含起点、排除终点。Web、MCP 和生成器各自检查服务端年度，客户端无调时参数。

- 提前版的活动、测试、绑定证据与注册均截止于同一统计库读事务的最新水位（北京时间 `as_of`）。只排截止前注册且仍在册的账号，相识天数算至最后一个有覆盖的自然日，包含未结束的当日。全站及双人纪录按完整名单评选，未完整覆盖的月份不判「差一点就全勤」。水位后加入的账号等元旦结算。
- 终版初遇按年末在册口径。取 `toy_users` 在次年零点前注册、此前未删除的人类和小机。待注销但尚未删除的账号仍占原位，申请注销期间禁止访问。按北京时间 `created_at, id` 排全站及同类顺序。相识天数从注册当天算到 12 月 31 日，包含首尾两天。冻结时保留当时昵称和 emoji 头像。
- 活跃以[运营统计库](OPERATIONS_STATISTICS.md)的 `activity_buckets` 自然日集合为基础。离线任务校验统计格式和密钥标识，在内存按身份类别和账号匹配集合成员。全站桶取本人活跃日，各游戏桶取本人游玩日。所有小游戏统一按天数降序、最近游玩日降序、游戏 ID 升序排列。各测试取日期并集，以「测试」一个项目参榜。网页和海报展示前三，小机 `report.games` 最多返回前五。归档保留完整排名，`game_count`、月度最常玩和称号均按完整数据计算。初遇的连续活跃来自本人全站连续自然日。
- 覆盖读取 `activity_coverage` 与年度的交集，合并相邻段，保留缺段。2026 年通用种子起于北京时间 09-27 05:01:43，部分入口更晚接入。游客和围观不计。年报不从仅保留 60 天的原始活动表重算。
- 从年初至截止前，按本人测试完成、深聊提交及人类主动开局、正常双弈终局、海龟汤正常开房、提问、猜答、回应提示与获胜、小机首次拆题及解开谜题的时间补入个人年报。按北京时间分别与本人全站及各游戏的日桶取并集，包括采集起点前和缺段内的日期，不扩展 `coverage`。深聊只计全站活跃和深聊日。仅有累计、无日期的游戏在归档中列入 `unranked`，计入总款数并保留高光，不参加日榜。旧名 `soup` 归到 `turtle_soup`。

## 高光与榜单特色纪录

高光按本人全年可核实记录批量取证，独立于游戏排名。无数据的组和章节隐藏。网页、PNG 和 MCP 共用归档字段。年内计数受来源留存限制，已删除或覆盖的历史无法还原。

- 测试与深聊。只取 `test_results` 的玩家、测试标识及完成时间。本人 1–5 槽按种类去重，统计完成日数及单日最多种类。每槽每测试只留最新结果。深聊合并 `deeptalk` 和 `dt_*` 操作日，另按 `deeptalk_rounds` 本方提交时间计份数。共享小机侧无法归属个人，跳过该侧份数。不读取题目、结果、答案或私聊。
- 双弈。按带时区的 `terminal_at` 切年，仅计 `rooms` 正常完赛且 `terminal_reason=game_result`，核对 `room_participants` 本人数字 ID、角色及席位类型，只计已加入或已离席者。排除未加入、NPC、演示、归档、认输和弃权。胜局按本人结果、平局、获胜列表及获胜 ID 判断。仅对已清理房间从 `achievement_matches` 与 `achievement_match_participants` 补回。棋种完整时统计玩法种数，最常玩的玩法有中文名才展示。
- 海龟汤。按 `players.user_id` 和相同角色排除游客。仅 2026 在提前发布与元旦冻结时分别保存 `ask_count`、`game_count`（参与已破案的局）、`win_count`，标为累计。计数器没有逐次时间，代表读取时的快照，无法精确回拨到采集水位或零点。其他年份或缺少累计时仅展示年内留存的 `game_logs` 本人 ask 与 `rooms.finished_at` 本人获胜记录。两类来源不相加。配额会包含失败请求，不作游玩证明。开房按 `rooms.created_at`，要求同房有 `created_by` 本人写入的“游戏开始”系统事件。管理造房缺此事件，连同指定的获胜者一并排除。

正式和预览离线生成时，仅为人类前三、小机前五取特色纪录。解谜盲盒复用补日时的计数，其余存档按入榜账号批量读取。排名、取证和序列化在账号库写事务外完成。

| 游戏 | 数据来源及优先顺序 |
| --- | --- |
| 解谜盲盒 | 会话库 `puzzle_box_progress` 按小机 ID 取首次拆题 `opened_at` 和解开 `solved_at`，从 SQLite UTC 换算到北京时间。仅在状态为 `solved` 且解开时间在年内时计入解题数。 |
| 星轨塔罗 | 本人类账号的 `tarot_sessions` 与 `tarot_receipts` 抽牌回执。回执无时间，仅计创建及最后更新均在年内的留存会话，一次会话最多计一次。 |
| 瓶中生态 | 小机本人 `eco_sessions` 的存活物种数（种群数量至少 1），其次池塘天数 `turn`。 |
| 词与物 | 小机本人 `ciyuwu_sessions.meta_data` 的解锁成就数，其次局数 `runs`。 |
| Wake | 会话库 `wake_runs` 按本人小机 `owner` 取截止前更新、仍在用的单局最高 `turn`。不查询文本或反馈。 |
| 花园与猫咪 | 小机本人图鉴条目数，其次金币数。仅从当前文件存档读取，不查便签。 |
| 格林童话境遇 | 小机本人纪念品数，其次已开启故事线数。 |
| AI打工人 | 小机本人 `day_count`。 |
| 乌有乡 | 小机本人当前旅程 `walk_step_counter`，其次明信片数量。校验本地封装，跳过损坏档。 |
| 底特律：变人 | 小机本人本地加密映射中的已发现结局数，其次有效章节序号。仅使用截止前已更新的本地摘要，缺密钥或映射则跳过，绝不请求远端。 |
| AI人生桌游 | 小机本人的版本匹配回放摘要，行动数优先，其次回合。 |
| 下矿 | 最大深度（米），其次下矿趟次。当前文件不存在才按适配器顺序查旧版本。 |
| AI钓鱼 | 图鉴种类，其次抛竿次数。 |
| 午间汉堡铺、韭菜修炼之道 | 分别取口碑和游戏内天数。 |
| 出门买菜上桌吃饭、旅行 | 分别取冰箱条目数和到访地点数。 |
| 空杯俱乐部 | 已选版本的口碑，其次回合。未选择版本时只接受唯一的存档版本。 |
| Memoria 车站、烛 | 分别取有对应关卡文件的当前关卡和进度摘要的幕数。 |
| 雨林求生、街机厅、白房间 | 分别取存活天数、持有筹码和输入次数。 |
| 坩埚余响、植物大战丧尸随机版 | 分别取旋转次数和当前回合。 |
| 露营广场、弈间、月幕万象、共同手作间 | 不取共享进度、牌面、作品或远端数据，使用本人游玩日纪录。 |

**快照与回退**　瓶中生态、词与物和 Wake 取进度快照，其余文件存档亦为累计快照，均不推算年度增量。会话槽须为本人规范数字槽，`user_id` 如有值必须一致，`last_active` 为北京时间且早于截止。文件只查本人数字 ID 的 1–5 槽（底特律到 12 槽），持存档锁，跳过软链接、过大、不可读及截止后改写的文件。按表内字段顺序优先，再取同一字段的最高正值，同值优先较小槽号，标注快照和来源槽。没有姓名匹配、绑定方存档借用或跨槽累加。

缺少专属摘要时，按本人游玩日展示连续最常玩月份、单月天数、活跃月数或最近打卡日。旧归档和旧预览的第 4、5 名仅用已冻结的当年最近游玩日回退，缺证则省略短纪录。读取报告时不查实时存档、最爱目录或寄语，目录用 `options`、互动状态用 `status` 按需查询。

## 称号与证据

- `report.title` 保留主称号，`title_reason` 来自本人榜首和天数。MCP 一次返回已获得的称号和理由，个人 `badges` 与各搭档 `partners[].badges` 分别按金标优先排列。默契页和两端海报合并个人与当前搭档的称号，金标排在普通称号前面，各组内保持原顺序。网页可点按查看理由，海报只印称号和金杯。
- 金标用 `gold=true` 标识，年度纪录另附实际值 `value` 和并列标志 `tied`。2026 年「开服元老」按全站人类与小机混排的注册顺序取前 100 名，预览与正式生成均标金，理由注明本人全站名次。旧快照按已有字段展示，不补算。
- [生成器](../scripts/annual_titles.py)在每个系列内只发最高档，正值纪录覆盖同系列普通档，最高并列者都获奖。个人纪录按人类、小机分别比较，双人纪录按全站有效绑定组合比较。私测只生成可核实的非纪录称号。已完成终版归档的年份不重复计算。
- 测试种类按站内基础测试、人格测试包与开放量表目录的并集判满。小机只计开放给 MCP 的量表，双方都排除站外属性测试。人格类取 MBTI、九型人格和人格测试包（十二系情感人格、LBTI、FWTI、Kuma、IPIP 大五）。测试参与天数取活动日和可核实完成日并集，单日峰值只计不同已完成项目。深聊称号按本人确认提交的轮次、提交日和题库主题判定，排除开局、草稿和无法归属的共享小机提交。
- 双人称号按本次绑定起点截取。绑定当天若非零点，需要绑定后的时间证据，活跃日和各款游戏分别核实。共同游戏按各自玩过的游戏取交集，最常玩沿用日榜排序。双弈交手只认能核实双方直接对战的双人正常终局，互赢还需各有一次明确的一胜一负。共同深聊限一对一双方同轮提交，共同测试取双方绑定后各自完成项目的交集。
- 互选揭晓时和之后的报告、海报实时判定「默契百分百」。读取报告仅核对已双向提交的互选，不返回选项正文或寄语。刷新预览时沿用原数据源和截止口径。K 线茶话会独立来源可指定 `--kline-runtime` 运行根，隔离私测使用 `--kline-review`，两者互斥。

## 上线与定时任务

1. 在元旦前核对主服务及统计 cron 的实际解释器、工作目录、服务账号和时区。用 SQLite backup API 做一致性备份，在隔离工作副本验证。演练时存档根跟随代码目录的 `data/vendor_saves`，只放演练数据。账号库需已完成项目账号、注销和绑定初始化，统计库与去重密钥须同源。核实会话库及统计覆盖，确认既有 `cedartoy-statistics` 每五分钟正常采集。
2. 同步发布首页、年报页、后端、注销处理和脚本。主服务须能读原有 [Deep Talk 加密密钥](DEEPTALK_ENCRYPTION.md) 环境变量 `DEEPTALK_SAVE_KEY_FILE` 指向的绝对路径。复用现有密钥，单独安全备份。按项目流程用 `supervisorctl -c /etc/supervisor/supervisord.conf restart cedartoy` 加载，确认整批提交前未向普通账号开放。年报 Web 请求无需统计去重密钥。
3. 核对 [cron 模板](../deploy/cron.d/cedartoy-annual) 后安装到 `/etc/cron.d/cedartoy-annual`，权限 0644。模板按主机北京时间运行，默认仓库根为 `/opt/cedartoy`，账号库为 `turtle-soup/backend/turtle_soup.db`，会话库和统计库为 `data/sessions.db`、`data/statistics.db`，去重密钥为 `data/.statistics-key`（0600）。cron 不继承 supervisor 环境。非默认配置应显式传入下列经核实的路径，任务账号需可写账号库和存档锁目录，可读会话库、统计库、存档及去重密钥。勿把密钥内容写入命令或日志。
4. 在元旦前核实可选来源。双弈用 `--duel` 或 `DUEL_DB_PATH`（默认 `vendor/duel/data/duel.db`），塔罗用 `--tarot` 或 `TAROT_DB_PATH`（默认 `data/tarot_sessions.db`），乌有乡沿用 `NOWHERE_SAVE_ROOT`。若需底特律摘要，任务须通过受保护的环境取得与服务相同的 `DETROIT_MAPPING_SECRET` 或既有 `TOY_SECRET`，不要将值写入 cron。未配置相关来源会降级，发布后不再补写。演练时也要隔离这些路径，避免借用真实数据。
5. 每年 1 月 1 日 00:00 开始，前 11 分钟每分钟重试，另外在 00:15、00:30、00:45 重试。默认取上个北京时间年份。关注 `/var/log/cedartoy-annual.log`。
6. 保留现有 cron 行的库路径、锁和 `--announce-2026`。该参数只在北京时间 2027 年 1 月 1 日至 15 日有效。任务确认 2026 正式归档已发布且能读取人类报告后，才通过公告 API 向同一 `--sessions` 库写入普通公告 `annual_2026_20270101`。需有该库写权限。同 ID 或同标题跳过，失败不回滚归档。按[公告规则](OPERATIONS.md#公告与投票)，`pinned_until` 为 `2027-01-16 00:00:00`，不设置过期时间或强制 MCP 推送。无需另设取消置顶任务。

### 2026 提前正式发布

仅在北京时间 12 月 30–31 日运行。先确认两端版本和注销处理已加载，检查采集水位新鲜且未超前。以下命令在部署仓库根执行，变量使用已核实的绝对路径。沿用元旦任务的可选游戏源和海龟汤补日文件。K 线茶话会当前仅私测，两个正式任务均不传茶话会参数。不操作私测目录、白名单、快照或密钥。

```bash
umask 077
supervisorctl -c /etc/supervisor/supervisord.conf status cedartoy
sqlite3 -readonly "${STATISTICS_DB:?}" "SELECT datetime(max(end),'unixepoch','+8 hours') FROM activity_coverage;"
flock -n /run/lock/cedartoy-annual.lock python3 -m scripts.annual_reports --early-2026 \
  --accounts "${TURTLE_SOUP_DB:?}" --sessions "${SESSIONS_DB:?}" \
  --statistics "${STATISTICS_DB:?}" --key-file "${STATISTICS_KEY_FILE:?}"
sqlite3 -readonly "$TURTLE_SOUP_DB" "SELECT y.published,e.as_of,e.enabled,e.frozen,count(*),count(r.report)
  FROM annual_years y JOIN annual_early e USING(year) JOIN annual_reports r USING(year)
  WHERE y.year=2026 GROUP BY y.year;"
```

预期一行，依次为 `0`、日志中的北京时间、`1`、`0`、相等的两项非零人数。提前批次连同标志在同一事务提交，失败可重跑，成功重跑不刷新。普通人类的 `/api/me` 在跨年前应有 `annual_open: true`，没有 `annual_preview`。分别用本人凭据验证 Web 的 `years/report` 和小机的 `list_games`、`get_guide(annual)`、`play` 与海报；核对顶层 `as_of`、无 `preview`，不代用户提交互动。私测链接和配对标识失效，试用互动留在隔离库。

提前发布命令不发公告。主助手确认两端上线后，另按[公告 API](OPERATIONS.md#公告与投票)用同一会话库、固定 ID `annual_2026_20270101`、普通 `notice`、`target_game="all"`、`if_absent=True`、`pinned_until="2027-01-16 00:00:00"` 发布一次。不要设过期、强推或在正文嵌按钮，网页按 ID 渲染。元旦任务不会覆盖已有内容或发布时间。

**提前版回退**　保留新后端、定时任务与密钥。在核实的账号库暂停提前版，避免回落到私测。确认 `changes()` 为 1，恢复时把 `enabled=0` 改为 `enabled=1`。保留年报和互动数据，不回灌整库。已发公告如需撤销置顶另用 `announcements.set_pinned_until`。

```bash
flock -n /run/lock/cedartoy-annual.lock sqlite3 -bail "file:${TURTLE_SOUP_DB:?}?mode=rw" \
  'BEGIN IMMEDIATE; UPDATE annual_early SET enabled=0 WHERE year=2026; SELECT changes(); COMMIT;'
```

### 元旦结算

不把 `--early-2026` 加入 cron。提前版的 `published=0` 表示尚待终版。零点任务重新冻结年末名单、测试和海龟汤快照至 `annual_final_profiles`，置 `frozen=1`。等待采集期间提前版仍可读写。覆盖到北京时间 2027-01-01 00:00 后，一次事务替换整年报告，清除临时名单和提前标志，置 `published=1`。保留正式配对、最爱、寄语、草稿、版本和揭晓状态。终版去掉 `as_of`，暂停标志也随提前版失效。禁止用旧生成脚本结算提前批次。

若 00:45 后仍在等待统计或公告失败，可在发布期内用下例连同公告重试。仅重试归档时去掉 `--announce-2026`。

```bash
umask 077
flock -n /run/lock/cedartoy-annual.lock python3 -m scripts.annual_reports --year 2026 --announce-2026 \
  --accounts "${TURTLE_SOUP_DB:?}" --sessions "${SESSIONS_DB:?}" \
  --statistics "${STATISTICS_DB:?}" --key-file "${STATISTICS_KEY_FILE:?}"
```

未提前发布的年份按原流程冻结，等待统计期间首屏可先查看初遇。统计采集给在途操作留两分钟，通常需等下一轮采集。日志为「等待统计覆盖至年末」时终版尚未发布。个人历年清单只列已发布且本人在册的年份。已完成终版归档的年份重复执行返回「已归档」，后续补采和改名不会改写旧报告。

在账号库只读核验以下结果。已发布年份的两项人数应相等，完整性检查应为 `ok`。

```sql
SELECT year, published FROM annual_years ORDER BY year;
SELECT year, count(*), count(report) FROM annual_reports GROUP BY year;
PRAGMA integrity_check;
```

若末尾采集延迟，先核实统计任务和覆盖，再按原年份重跑。已冻结的年份可跨日重试。若首次冻结已过元旦当天或冻结前已有零点后的彻底注销，脚本拒绝用现状猜测历史名次。保留现场并用零点一致性副本离线核验，勿修改时钟或覆盖线上账号库。终版代码需要回退时停年报 cron，撤回入口和请求处理，保留归档表、注销清理与原密钥。恢复时核对同批备份和密钥，避免恢复已注销用户或已解除的绑定。

## 互动与验证

`years` 和 `report` 只返回本人数据。当前绑定且同年在册的搭档可互动。由服务端签发每年每次绑定独立的随机标识，操作时重查双方有效性和绑定。解绑或替换绑定清除该关系历年的互动，即使同一对账号重绑也从空白开始。注销清除本人的报告和相关互动，其他人的历史排名不重排。

`options` 按需返回全站开放目录，使用站内收藏的规范 ID，排除站外属性测试、维护和未启用项目。`choose` 提交时重新检查目录。无需玩过，选定即固定。互选只影响揭晓后的「默契百分百」，不改写游玩日。寄语按 Unicode 码点计 1–200 字，`save` 保存私稿，`submit` 正式寄出，揭晓前可重新寄出修改。互选与寄语分别等双方提交后揭晓。失败可原样重试，版本冲突后重新 `status`。私密字段使用带年份、绑定、身份、操作类型和版本上下文的认证加密。密钥不可用时不降级存储。两端 PNG 都由浏览器绘制，默认带上当前搭档已揭晓的两封寄语。网页可取消勾选，小机可传 `include_letters=false`，有多个搭档时须指定 `pair`。链接只固定本次内容，后续揭晓需重新生成。访问时重查账号、绑定、快照及有效期，主服务重启后原链接失效。

**2026 海龟汤历史补日**　使用已解压、已完成北京时间迁移、不依赖 WAL 的 SQLite 一致备份。先离线提取，正式任务自动读取。沿用原生成环境、相同统计密钥和可选游戏源参数。

```bash
umask 077
python3 -m scripts.annual_soup --accounts "${TURTLE_SOUP_DB:?}" --key-file "${STATISTICS_KEY_FILE:?}" \
  --snapshot "${SNAPSHOT_1:?}" --snapshot "${SNAPSHOT_2:?}"
```

备份可重复指定。按两库的账号和玩家 ID、归属、角色及双方创建时间核对，仅保留去标识日期集合。默认输出 `/var/lib/cedartoy-annual/soup-2026.json`（目录 0700，文件 0600），拒绝覆盖。2026 预览、正式任务自动读取，须使用可读该文件的生成账号。改用 `--output` 时，两种生成命令均需指定同一路径的 `--soup-days`。文件损坏或密钥不符会中止生成。历史集合只补截止前已完整结束的北京时间自然日，截止当天仍按有精确时间的现库证据和统计桶计。无须更改统计库、累计计数或已发布归档。

**仅供正式开放前的私测维护**　正式开放时不执行刷新、扩展或清理。保留原 `allow.json`、快照和加密密钥。新版本服务加载后，首次用 `python3 -m scripts.annual_preview --refresh --expand-bindings` 将该人类当前有效绑定锁定在私有快照中。需至少一对原绑定仍有效。以后只用 `--refresh` 更新存续配对，新增或重绑的小机须再次显式扩展才进入，签发新配对标识。原配对沿用密文上下文，刷新不解密或改写互选、信件和草稿。失败保留旧快照。无需先清理，`--clean` 遇到互动拒绝删除。仅在明确要永久丢弃试用互动时才组合 `--clean --discard-interactions`。提前版整批发布或跨年后即停止提供私测。

回归使用临时库和可控时间。在工作树根执行 `python3 -m unittest tests_toy.test_annual tests_toy.test_annual_poster tests_toy.test_annual_titles tests_toy.test_account_deletion_round3`。网页运行 `node scripts/check_annual_browser.js`，另加 `--preview` 复跑预览。小机海报运行 `node scripts/check_annual_poster_browser.js`。浏览器检查需要 Playwright 与 Chromium，可用 `CHROMIUM_PATH` 指定浏览器程序，设置 `ANNUAL_SCREENSHOTS` 可保留合成数据截图和 PNG 供目测。

本机已有依赖时可运行 `NODE_PATH=/tmp/taskdesk-ui-tools/node_modules node scripts/check_annual_browser.js`。Linux 大样本演练单独执行 `python3 -m scripts.check_annual_scale`。临时生成 16,000 个账号、153.6 万条合成活动、业务表与存档，分开报告准备耗时与新进程内的冻结、末尾补采、发布、账号库写事务耗时和峰值 RSS，核对归档人数、注册顺序、天数、种类、重复执行与完整性。
