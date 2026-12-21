# 运营统计库

运营看板通过现有管理员鉴权读取 `data/statistics.db`。库、密钥和历史种子均为私有运维数据。HTTP/CSV 只读取聚合值。界面和接口见 [管理员看板](ADMIN_DASHBOARD.md)，游戏记账、技术采样的来源与回退分别见 [三款游戏](GAME_OPERATIONS_METRICS.md) 和 [技术监控](OPERATIONS_TELEMETRY.md)。

## 2026-12-21 活跃种子

正式交付物在主仓的 `backups/operations-seed-20261221/activity.db`，配套去重密钥单独存于 `backups/operations-keys-20261221/activity.key`。目录 0700，文件 0600，均不入 Git。种子只含汇总桶、集合摘要、留存、来源边界和核验证书，无原始事件、账号 ID、消息、存档、请求正文或账号清单。

| 来源 | 北京时间（起点含、终点不含） |
| --- | --- |
| R2 的 `data_20261122.tar.gz` 中的 `data/sessions.db` | 2026-09-27 05:01:43 至 2026-11-22 00:00:00 |
| 线上 `data/sessions.db` 的 SQLite 一致性副本 | 2026-11-22 00:00:00 至 2026-12-21 23:30:00 |

跨 86 个自然日。两份快照用互斥时间谓词做独立 SQL 核验：有效游戏操作 1,657,209，人类 2,575，小机 3,903。首尾两日仅覆盖表列时间。该证书仅核验通用事件。尚未开始采集的业务或技术指标用各自来源的起算时间。

可只读检查 `SELECT * FROM seed_verified` 和 `SELECT start,end,source,version FROM activity_coverage ORDER BY start`。重新制作种子时在仓库根执行以下命令。按现场核实 `SESSIONS_DB`，选用同时存在于两份快照的交界和可验证的截止时间。快照均已轮转、无法覆盖原交界时使用已核验种子。

```bash
set -eu -o pipefail
umask 077
: "${SESSIONS_DB:?设置为已核实的线上会话库绝对路径}"
tmp_stats=$(mktemp -d)
trap 'rm -rf -- "$tmp_stats"' EXIT
/snap/bin/rclone cat cloudflare_r2:cedarclio-backup/cedartoy-backups/data_20261122.tar.gz |
  tar -xzO data/sessions.db > "$tmp_stats/archive.db"
sqlite3 -readonly "$SESSIONS_DB" ".timeout 5000" ".backup '$tmp_stats/live.db'"
# 使用新的空目录或同一计划的中断目录，保留正式交付种子。
mkdir -m 700 -p backups/statistics-rehearsal
python3 -m scripts.operations_statistics seed \
  --db backups/statistics-rehearsal/seed.db --key-file backups/statistics-rehearsal/rehearsal.key \
  --archive-db "$tmp_stats/archive.db" --archive-name data_20261122.tar.gz \
  --live-db "$tmp_stats/live.db" --cutover '2026-11-22 00:00' --until '2026-12-21 23:30'
```

完整归档不落盘，提取器只输出指定成员；已完成的种子不依赖原始副本。若中途中断，保留同一密钥并重跑 `seed`，变更起止或来源计划会被拒绝。请为演练选独立目录，并在完成后清理演练库与演练密钥。

## 数据口径与进度

- 所有源以只读 SQLite 事务获取同一库内一致的读视图。分库不保证同一瞬间。范围为北京时间半开区间，原始事件的 60 天保留策略沿用原 recorder。每五分钟收集一次截至更早两分钟的完整分钟，给在途事务留裕量。看板前台每 30 秒刷新，时间以最近已核实的水位为准。
- 只采 `game_activity_events` 中已认证的 `human/ai` 有效操作，每行按源语义计一次。跨游戏、日、月、所选范围通过实际集合并集去重。相同数字 ID 的人类与小机属于两个身份。游客、系统 NPC、围观和未接入入口不计；旧 DeepTalk 记录保留原标签，海龟汤人类端从新业务钩子上线后覆盖。其他历史限制见看板文档。
- 集合中只存按身份类型分域的 HMAC-SHA256，不保留反查映射；密钥须随系统长期保管。保留集合用于自定义范围及回访交集。每游戏及全站保存小时、北京时间自然日、自然月汇总；短窗使用近三天的分钟桶，老分钟桶在 cron 中清理。正常请求优先选用整月、整日、整小时，仅在边界读取更细桶。日/月趋势以所选范围与各自然日/月的交集计算。统计查询无需关联账号表，注销后仍保留已汇总活动。
- 次日/7 日留存以所选区间内的完整活跃日为队列，分别计算当天与第 1/7 个后续自然日的活跃交集，分母为当天活跃账号数。仅纳入两日均有完整采集覆盖的队列。跨日汇总用回访人次之和除以可观察队列人次之和；同一账号可属于不同日期的队列。零分母展示暂无数据。最新日活、月活、近 30 个自然日及历史最高日活另列，带采集日期。
- 注册可核实下限为 `toy_users` 物理行数加已完成的 `account_deletion_jobs` 数。正常彻底注销在同一事务内删除账号、完成唯一作业并将作业的 user_id 清零。现存账号排除 `deleted_at`，待注销且未删除仍算现存。绑定只统计两端现存且类型匹配的关系，并分别去重。每日新增按北京时间 `created_at` 统计，首次按可查账号回填，之后按账号自增 ID 高水位增量，落盘仅分钟及日计数和高水位。已经彻底删除且从未采样的账号只能进入可核实注册下限，原注册日期及类型无法还原。接入游戏数按平台目录计，含测评、独立 DeepTalk 题套，排除站外属性测试与旧 DeepTalk 统计别名。账号及绑定是采样时快照。
- `statistics_format` 标识格式版本与密钥标识。每一批事务提交汇总和 `activity_coverage` 一起生效，重复执行跳过已覆盖区间。超过源保留期的断档显式保留，页面列出缺失的内部区间。用相应原始**一致性快照**执行 `python3 -m scripts.operations_statistics repair --db … --key-file … --source-db … --source-name … --start … --until …` 只补空缺，随后校准相关日期的留存。无法重取的空缺不外推。恢复来源的业务库时核对水位和来源版本，避免把不同历史分支混入同一库。
- 每轮分别记录通用活动、账号、游戏、技术的同步健康状态。费用以现有费用账本为准。工具调用和挂等峰值、系统负载、生态生命周期与海龟汤最终判题从各自新采集开始。没有历史指标来源时不会用游戏操作数或当前存档估算。

## 首次上线与例行运行

以下步骤供正式上线时使用。先确认主服务、海龟汤、双弈、网关和 cron 所使用的路径、解释器、服务账号及备份位置；默认统计文件在主仓 `data/` 下。非默认路径须传同一组环境变量或 CLI 路径参数。

1. 先备份相关库（SQLite backup API 或 `.backup`）。在一致性副本上装种子并连续运行两次游戏源安装与采集，核对证书、`PRAGMA integrity_check`、汇总、来源状态和查询时间。
2. 在目标仓库根按以下顺序安装。密钥已存在时必须核对相同，保留正在使用的文件。种子安装采用临时 SQLite 快照和无覆盖原子发布；再次对同一已安装目标运行可安全返回。

   ```bash
   set -eu
   umask 077
   test ! -e data/.statistics-key || cmp -s backups/operations-keys-20261221/activity.key data/.statistics-key
   test -e data/.statistics-key || install -m 600 backups/operations-keys-20261221/activity.key data/.statistics-key
   python3 -m scripts.operations_statistics install --seed backups/operations-seed-20261221/activity.db
   # 使用已核实路径；若双弈之前未安装累计账本，先运行 scripts.init_duel_lifetime。
   python3 -m scripts.init_game_statistics --sessions "$SESSIONS_DB" --soup "$TURTLE_SOUP_DB" --duel "$DUEL_DB_PATH"
   python3 -m scripts.operations_statistics update
   ```

   全新、不导入此历史种子的环境可使用 `python3 -m scripts.operations_statistics init` 创建独立密钥和空库，再按上述步骤安装源并采集。对于已有、不同谱系的统计库应先在独立副本合并验证；安装工具会拒绝覆盖。

3. 按两份专题文档发布对应的代码和进程。管理页与管理 API 同批发布，主服务和外部请求入口须运行支持同一转发标记的版本。核对服务的 `STATISTICS_DB` 指向同一文件，确认各生产者有权限打开已准备好的统计库，定时任务能读取去重密钥。部署 cron 模板 `deploy/cron.d/cedartoy-statistics` 到 `/etc/cron.d/`（0644），默认每五分钟 `flock -n` 防并发。错过的活动时间片会自动补至最近完整水位。核对下一次运行、日志 `/var/log/cedartoy-statistics.log`、五个短时段和跨月 CSV。
4. 原备份脚本会递归找出 `data/*.db` 做一致性快照，普通文件归档同时覆盖 `data/.statistics-key`，每周恢复检查会逐库做完整性校验。默认路径无需新增备份任务。已用独立临时根目录实际执行备份和恢复，核对了统计库完整性、密钥一致及恢复后打开校验。种子和配套密钥在 `backups/` 下，属于独立交付，正式安装后须保管好首份包含统计库和密钥的受限备份。恢复时暂停采集及统计写入，从同一归档恢复这两个文件、核对格式与密钥，按来源水位对照游戏库和费用账本后再恢复 cron。跨库若存在不同回档分支，应先在副本修复，不用旧业务库回滚统计展示。

## 回退

先停统计 cron，回退本次管理页、API 和各采集入口到同一版本，再按部署清单重启受影响进程。统计库、源汇总和密钥可以保留，以后接续。若需彻底停止各游戏的增量写入，按游戏专题在对应库的同一事务解除本次新增触发器；保留此前已上线的双弈累计账本。不要覆盖期间的业务库，不删除种子。停采期间的请求延迟、CPU 峰值和已清理且无其他证据的业务无法追补。
