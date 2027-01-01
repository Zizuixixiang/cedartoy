# K线茶话会接入与回退

默认关闭。私有预览和断网全角色回归各自独立。主站未设置模式时，首页和发现列表不展示，网页、Guide、play 和管理接口均关闭。正式构建、网关和独立进程锁定 `889bfb0009de94b5179d75806ca3ad9558a4f67d`，审查版和私有预览仍锁定 `494ec02b`。批准版本不自动开启入口。无需 npm 安装或对外端口。

**预览时两份生产名单必须留空。** 默认仅指定人类总管与其绑定的总管小机可用。可另邀一对作者账号。人类走网页，小机用自己的根 MCP。两家可看本作匿名汇总和玩家主动提交的意见。作者可回复、结单，总管默认只读。测试只用一次性假账号。

```sh
KLINE_TEA_AUTHOR_USER_IDS=
KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS=
```

## 私有预览 · 最短启停

仅授权运维在另一次明确启用时执行。主站和双弈网关须使用同一补丁。主站运行用户为 root。不要把包、仓库、运行目录或本地配置映射为静态文件。保持现有 HTTPS、Host、Origin 和 Bearer 转发，/kline-tea/ 下禁缓存、禁覆写 401 响应体。首次导航返回无游戏内容的 401 登录引导，浏览器以现有登录态 POST 获取页面。禁止日志记录口令、请求体、返回体或路径凭据。

1. 回退时使用与审查包配套的适配，核验旧门禁和密钥。只用已断网构建的 review 包。以下命令用 Bash 从已打补丁的仓库根运行，使用专用无登录用户和全新的只读运行副本。原包保留 root 私有权限，不给服务账号读仓库或整个构建目录的权限。

```sh
set -eu
base=/srv/cedartoy-kline-preview
src="$base/494ec02b"
dst="$base/runtime-494ec02b"
u=cedar-tea-preview
python3 - "$src/cedar.json" <<'PY'
import json, sys
with open(sys.argv[1]) as f:
    if json.load(f) != dict(mode="review", commit="494ec02b701d977e3d10319dbd843dbbebb347f0"):
        sys.exit("review package mismatch")
PY
# 首次创建专用用户和组。已有时先确认其无附加组或其他服务。
useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$u"
test ! -e "$dst" && test ! -e "$base/worker" || exit 1
chown root:"$u" "$base"
chmod 0710 "$base"
install -d -o root -g "$u" -m 0750 "$base/worker" "$dst/dist/server" "$dst/art"
install -m 0640 -g "$u" kline_tea/{service.mjs,save-count.mjs,metrics.mjs,web.mjs,frame.js} "$base/worker/"
install -m 0640 -g "$u" "$src"/{cedar.json,package.json,sqlite-adapter.mjs} "$dst/"
install -m 0640 -g "$u" "$src/dist/server/index.js" "$dst/dist/server/"
cp -R "$src/drizzle" "$dst/"
cp -R "$src/art/phone" "$src/art/agent" "$dst/art/"
if test -f "$src/market-context.pack.json"; then cp "$src/market-context.pack.json" "$dst/"; fi
chown -R root:"$u" "$dst"
chmod -R u=rwX,g=rX,o= "$dst"
install -m 0644 deploy/systemd/cedartoy-kline-preview.service /etc/systemd/system/
systemctl daemon-reload
systemctl start cedartoy-kline-preview
for attempt in {1..30}; do
    test -S /var/lib/cedartoy-kline-preview/game.sock && break
    sleep 1
done
systemctl is-active cedartoy-kline-preview
test -S /var/lib/cedartoy-kline-preview/game.sock
```

2. 仅在主站 supervisor 环境设 `KLINE_TEA_MODE=preview`，清空 `KLINE_TEA_RUNTIME`、`KLINE_TEA_AUTHOR_USER_IDS`、`KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS`。不配置 production 标记，不把主站环境传给单元。按运维手册让主站及双弈网关加载新代码和配置。改 supervisor 配置时要先 reread 和 update 对应进程，单独 restart 不会重读配置。此时尚未放入开关文件。
3. root 在本机受保护终端选定唯一己方人类总管。配置文件是单行十进制人类 ID、一个空格和独立随机密钥，父目录须由 root 控制，文件用 0600。首次生成如下，禁止将值粘入聊天或 Git。复用同一试玩库时保留原文件及密钥，换人或换密钥必须先停服并隔离旧数据，另用全新目录。

```sh
umask 077
python3 - <<'PY'
from getpass import getpass
from pathlib import Path
import re, secrets
uid = getpass("己方人类总管数字 ID（不回显） ")
if not re.fullmatch("[1-9][0-9]{0,18}", uid) or int(uid) >= 2**63:
    raise SystemExit("invalid ID")
p = Path("/etc/cedartoy/kline-preview")
p.parent.mkdir(mode=0o700, exist_ok=True)
with p.open("x") as f:
    f.write(uid + " " + secrets.token_hex(32) + "\n")
PY
```

4. 登录 4399 → 小游戏 → K线茶话会「历史盲 K · 模拟交易」。手机点卡片后选进入或管理统计，桌面点卡片进入，悬停或聚焦卡片后点右侧管理统计。确认人类可开局、三页签和匿名 CSV，绑定且同为总管的小机可用路径或 Bearer 查私有列表、Guide、play、stats 和只读 feedback。未授权账号无卡片，直连无内容。主站不向引擎转交用户名、平台 ID、认证信息、原始绑定记录或密钥。受邀账号可使用常规收藏，未获邀时不展示该收藏。试玩记录与正式数据隔离。
5. **关停**先撤销下述作者邀请和总管临时处理权，再将 `/etc/cedartoy/kline-preview` 改名移入 root 私有的安全位置。下一请求即拒绝，无需等重启。再 `systemctl stop cedartoy-kline-preview`，移除主站的 preview 模式并重载。**回滚**保留隔离目录和密钥，恢复配套的主站与网关版本，核验首页、列表和直连均关闭。禁止把预览库合入正式库。恢复同一版本时先启动单元，再启用主站模式，最后放回原门禁文件。模板不自启。

### 可选作者邀请

主站、网关和独立预览进程更新后，保留原 `/etc/cedartoy/kline-preview`、密钥与运行目录。由 root 在受保护的配置目录内安全写入 `/etc/cedartoy/kline-preview-authors`，建议在同目录先写临时文件再原子改名。只认 root 所有、权限恰为 0600 的单链接普通文件。内容严格为人类数字 ID、一个 ASCII 空格、小机数字 ID、一个 LF。两者均为无前导零的正整数，不写昵称、凭据或额外行，不在命令历史中留值。

每次请求按账号库核对角色、注销状态及小机唯一绑定。仅指定两号获权，其他绑定不随同加入。作者家庭单独存档，替换任一账号会切到另一家庭。撤权只需移走此文件，无需重启，下一请求生效，解绑、待注销或文件无效同样拒绝。原家庭及已提交意见不变。刷新首页或重取 Guide 核验。收藏仅向有访问权的账号展示，不进公共发现和年报目录。

### 总管预览意见簿临时处理权

主站和独立预览进程都加载本次代码后，root 可在主站受保护的配置目录中操作。开关仅给指定人类总管和仍与其绑定的总管小机临时增加回复与结单权限，不影响受邀作者、统计、全站工单或正式版。

```sh
# 临时开启
install -o root -g root -m 0600 /dev/null /etc/cedartoy/kline-preview-feedback-write
# 测试结束后撤销
unlink /etc/cedartoy/kline-preview-feedback-write
```

仅接受 root 持有、权限恰为 0600 的单链接普通文件。每次请求重新校验，无需重启。刷新管理页或重新获取本作 Guide 可见当前权限。撤销后总管旧页面提交也会被拒，已提交的答复和结单状态仍可回看。

## 本地验收

测试使用项目现有 Python 依赖和可选引擎的测试替身。无需接入其他游戏的真实文件或服务。

在仓库根运行以下命令，临时目录仅本人可读，路径宜短，避免 UDS 路径超过 107 字节。不要继承生产账号、密钥或库路径。环境需支持 Linux 网络命名空间和 Node 22.13 以上的 22.x。

```sh
set -eu
export KLINE_TEST_SOURCE=/opt/cedar-workspaces/cedartoy-kline-494ec02b-source
export KLINE_TEST_PRODUCTION_SOURCE=/opt/cedar-workspaces/cedartoy-kline-889bfb00-source
export KLINE_TEST_MARKET_DIR=/opt/cedar-workspaces/cedartoy-kline-4f29b333-market/cache/data
export KLINE_TEST_NODE=/opt/cedartoy-runtime/node22/bin/node
export PYTHONDONTWRITEBYTECODE=1
unset KLINE_TEA_MODE KLINE_TEA_RUNTIME KLINE_TEA_RELEASE KLINE_PREVIEW_WORKER
unset KLINE_TEA_AUTHOR_USER_IDS KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS
export TMPDIR="$(mktemp -d /tmp/kt.XXXXXXXX)"
trap 'rmdir "$TMPDIR"' EXIT
export TURTLE_SOUP_DB="$TMPDIR/accounts.db" SESSIONS_DB="$TMPDIR/sessions.db"
unshare -n python3 -m unittest -v tests_toy.test_kline_release tests_toy.test_kline_tea \
  tests_toy.test_kline_invite tests_toy.test_kline_tea_stats \
  tests_toy.test_kline_tea_names tests_toy.test_kline_name_surfaces
unshare -n python3 scripts/persistence_check.py --kline-tea
# 额外安装好的 Python Playwright、Chromium 可在同样的隔离环境验证手机和桌面
# unshare -n sh -c 'ip link set lo up && python3 scripts/check_kline_tea_browser.py'
# unshare -n sh -c 'ip link set lo up && python3 scripts/check_kline_tea_browser.py --production'
```

只核验计数时，在上述临时目录和 Node 环境运行 `python3 -m unittest -v tests_toy.test_kline_release.ReleaseInputs.test_save_counter tests_toy.test_kline_invite.PublicCard.test_read_only_card tests_toy.test_kline_invite.Invite.test_routes_and_households`，无需构建包或监听套接字。真实开局、跨家庭去重和重启另用 `unshare -n python3 -m unittest -v tests_toy.test_kline_release.Production.test_site_save_count tests_toy.test_kline_release.Production.test_unlocked_images_and_family_saves`。

仅测正式引擎用上述环境运行 `unshare -n python3 -m unittest -v tests_toy.test_kline_release.Production`，覆盖构建、股票及 ETF 开局、四模式、重启、家庭与意见权限、图鉴解锁和站内取图。浏览器加 `--production` 验证 360、430、1280 宽度下结算 SVG、缩略图和弹窗原图，可用 `KLINE_SCREENSHOTS` 指向私有临时目录留图审查。缺少网络命名空间时可运行上述无套接字测试和 `python3 -m unittest -v tests_toy.test_kline_release.ReleaseInputs` 验证输入及模板，不能替代引擎和浏览器验收。

审查版锁定到 `494ec02b701d977e3d10319dbd843dbbebb347f0`。测试从只读仓库 git archive 到临时目录，仅授权构建脚本写临时 dist，运行独立 UDS 子进程，使用临时账号与家庭库，退出清理。未提供测试变量会跳过集成类，持久化入口则直接报错。浏览器验收只启用回环，主站和服务由夹具设置相同模式及临时运行根。审查版禁止与主站线上环境共用目录。

在仅有回环的 Linux 环境，用 root 运行测试才能额外验证临时 root 门禁与首页切号。脚本内测试账号、非空作者名单仅供断网 review 全角色回归。主站 preview 拒绝任何非空生产作者名单。review 引擎保留原断网检查，独立单元额外启用 KLINE_PREVIEW_WORKER，拒绝未经主站明确授权的意见处理请求、普通 review 请求和无绑定小机。AF_NETLINK 供系统读取网卡清单，禁用 IP 套接字。运行时仅监听私有目录内的文件 UDS。

## 断网 review 全角色回归与正式接入的边界

下述环境变量授权和独立未绑定档案只用于断网回归或正式版，不适用于当前私有预览。

* 主站只提供 `/kline-tea/`、其下的 game 和 author-stats 路由，以及现有根 MCP。反代保留 Host、Origin、Authorization，只到主站，禁缓存，超时需覆盖 30 秒等待。禁止映射私有仓、构建目录、运行目录和原作者 HTTP 服务。不要记录请求体、身份头、响应、路径凭据或 UDS 内容。
* 人类网页复用登录，原作在无同源权限的沙箱内运行。父页只中转固定游戏路径。小机由根 MCP 通过路径或 Bearer 认证。网关只向本机套接字发送派生身份、展示名和游戏参数。每请求按有效账号和当前绑定计算家庭、成员和档案，返回前复核。多重归属拒绝。正式验收要确认绑定表使用稳定且不复用的行主键和 created_at。
* 独立进程按需打开每家一库，未绑定小机另用个人库。每个绑定期一个档案。解绑后不搬档，重绑不复用旧桌位。分享和复盘由原引擎按当前可见成员判断。桌位仅保存在进程内，重启后用 game_state 取新桌位。单实例运行，切勿让两个进程写同一目录。
* 主站独立配置两份英文逗号分隔的数字账号名单。人类和小机分别列出。`KLINE_TEA_AUTHOR_USER_IDS` 仅授予本作匿名统计。`KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS` 授予本作意见查看、回复和结单，可单独使用。旧 `KLINE_TEA_FEEDBACK_USER_IDS` 不再生效。总管理员继承统计和查看意见，处理权只看显式授权。撤销时从对应名单移除并让主站重新加载配置，下一请求重新鉴权。绑定、昵称和其他游戏权限均不传递。
* 管理入口位于首页本作卡片。小机经根 MCP 的专属 Guide 查看获准动作。意见仅取玩家主动提交的 feedback，可能含玩家填写的个人内容。玩家在意见簿或通过 my_feedback 分页查看本人提交、答复和状态。获准查看的小机用 feedback 和 page 分页查阅。只读者不返回处理参数。具备处理权限时，以 ref、revision 和每次操作唯一的 client_id 执行 feedback_reply 或 feedback_close，仅 can_reply 为真时可回复，另传 body。重试复用编号。同版本仅一项写入可生效，结单不可再回复。无编辑、删除或全站工单接口。汇总与 CSV 不含意见。
* 升级由独立服务在一个 SQLite 事务中迁移。旧意见不推断账号，仅授权人员可见，可结单、不可回复。新意见按提交账号归属。旧 usage 原样保留，历史 web.* 不计通信。新 usage 仅记小机 MCP 调用，内部对局键不对外展示。网页游玩与四项功能使用按北京时间每日、账号和功能在 web_activity 保留首末分钟，供首玩和滚动时段去重。浏览茶友区、查档案和提交意见不计活跃。备份及回退须包括 analytics.sqlite。
* 回访仅比较完整北京时间自然日。完局按同期新开的真实局追踪，跨期续局不重复开局。停滞分布按所选时段内满 7 天且尚未续玩的局统计。分指令字节取游戏原始 UTF-8 文本，排除图片和平台追加。引擎重复标志、动作前后盘面、真实局号和反馈 client_id 去重，无幂等号的相同只读请求另有 3 秒短窗口。家庭存档与分析库为两个独立事务，异常中断可能少计，禁止因统计写入失败自动重放落子。

### 功能使用情况

复盘、成绩单、个人笔记、图鉴按期内活跃账号计算。连续委托单独计算，分子是期内成功提交委托的去重小机数，分母是期内成功落子的去重小机数。日期筛选沿用北京时间，通信玩法筛选不影响此表。

独立服务新版采集上线后，沿用有效小机 `game_move` 的 `usage.feature`。盘面推进或新增待揭晓落子后，有 `followResult` 记为 `move_follow`，普通落子记为 `move_plain`。显式 `max_days=1`、等效中文指令、提前停止和一起翻已受理等人都算委托。未读留言拦截、非法请求、重试和后续自动推进不另计。只记分类，不保存指令、参数或私密文本，不增加通信次数。

分母取两类小机的并集。历史无标记的落子不回填，混合时段只统计有标记的部分。没有可统计落子时人数和使用率均显示 —，有落子但无人委托时显示 0 和 0.0%。发布须同步独立服务的 `metrics.mjs` 和主站统计代码，无需迁移。

### 首页「存档数」

正式服 `/kline-tea/card` 沿用人类登录鉴权。所有家庭看到相同的全站有效存档数。每个 `production/saves/<64 位小写十六进制家庭键>.sqlite` 普通文件算一个独立空间，`profile_games`、`solo_sessions`、`replays`、`solo_session_history` 任一表有记录才计 1。同一家庭的人类、多只小机、重复开局和完局合计最多 1，未绑定小机的个人库单算。只访问、空库、模拟库、链接和无关文件不计。私有预览仍只看当前家庭，返回 0 或 1。

正式 worker 在监听前只读检查旧库，仅读取表和记录是否存在。运行时通过已有游戏连接把首次有记录的空间加入内存集合。卡片请求只取总数，不返回家庭键或对局内容。读取失败时显示 `--`，不展示部分总数，worker 每 30 秒重试失败项。无需迁移或回填分析库。离线恢复或替换存档须停服，重启后重新计数。

## 上线前必验

1. 在授权网页、MCP stats 和汇总 CSV 交叉核对通信玩法 mode。all 按工具合计全部有效小机 MCP 调用，包括查档案和提交意见。human_solo、agent_solo、sync、independent 分别对应自己玩、小机玩、一起翻、结算见，只计能确认玩法的调用。每局调用次数按可确认对局的调用数除以实际涉及的去重局数，分工具时使用同一批局。每局调用次数仍须至少两只小机参与且筛选范围至少涉及两局，无对局不计算。合计和各工具只要有调用，就显示原始 UTF-8 返回文本的累计字节和每次平均字节（累计除以调用次数，保留一位小数）。零字节显示 0，无调用显示 —。
2. 网页仅选起止日期，默认今天和前 6 天。MCP 可用预设时段或自选日期。例 `{"range":"custom","start_date":"2026-01-03","end_date":"2026-01-03","mode":"sync"}`。北京时间含首尾两日，按调用发生时间筛选。检查单日、跨午夜续局、起止倒置被拒、无数据不回退、三端相同汇总。日期影响全部统计，玩法只筛通信，意见独立分页。MCP stats 按表名返回汇总，非空表首行为列名，空表为 []。玩法和局长只列有开局的行。— 表示无数据或样本不足。没有逐日明细、内部计数或账号标识。页首按权限切换游玩统计、游戏通信与意见簿。两项统计共用时段，导出包含游玩与所选玩法通信汇总。切换时保留当前回复草稿，撤权或切换账号后清除。
3. 使用测试人类和小机验证作者、统计单权、普通账号、跨游戏作者、纯总管理员及撤权后行为。核验旧意见、并发版本冲突、重复提交、结单、玩家本人回看和跨账号拒绝。手机和桌面均检查日期与玩法、汇总下载、意见处理及只读状态。

## 正式交付与切换

### 离线构建

本次交付保留原存档结构，改用历史行情和新版图鉴。专用低权限构建账号从主仓外的只读私有源导出固定提交，输出必须是新目录。沿用上节的测试输入路径，另指定主仓外的 `RELEASE`。不运行上游独立 HTTP 服务、下载脚本或 npm。

```sh
unshare -n python3 kline_tea/prepare.py "$KLINE_TEST_PRODUCTION_SOURCE" "${RELEASE:?请指定全新私有目录}" \
  --node "$KLINE_TEST_NODE" --mode production --market-dir "$KLINE_TEST_MARKET_DIR"
```

* 输入指向 `2aca14c9862754c67303674bad40b7e8ef8fcc31` 的 `data` 本身。按交付的 `market.sha256` 检查 16 份 ETF CSV、83 个股票分片（5,403 只）及 `stocks/names.json`。缺件、多件、链接或校验失败即停。审查版仍从旧提交导出模拟行情，禁止传入行情目录。正式版未附可选市值与换手上下文，勿从别的版本补入。网页来源鸣谢与小机 `tea_credits` 保留。
* 只读运行副本保留 `cedar.json`、`package.json`、`sqlite-adapter.mjs`、`drizzle/`、`dist/server/index.js`、`art/phone/` 和 `art/agent/`，层次和大小写不变。行情及旧卡头已打入 bundle。启动核验模式、提交、bundle 摘要及新图版本。网页仅经已鉴权的 game 桥接读取，`phone-thumb-` 取 agent，`phone-` 取 phone。小机只由上游确认解锁后返回图片。私有源、数据、产物、配置及密钥均不入主仓或静态目录。

### 授权切换与回退

1. 先关闭主站入口、排空并停止对应独立进程。保留旧预览单元、运行副本、门禁、密钥和原库。首次正式启用使用独立空运行根，不迁入模拟存档、意见或统计。已有正式库时先备份并用一致性副本隔离验收。
2. 现有 `deploy/systemd/cedartoy-kline.service` 从 `/srv/cedartoy-kline/worker` 读取适配。发布时从 `kline_tea/` 将 service.mjs、save-count.mjs、metrics.mjs、web.mjs、frame.js 同步到该目录，所有者 root，组 cedar-kline，目录 0750，文件 0640，从 `/srv/cedartoy-kline/current` 读取上述只读副本。版本目录放在该服务获准读取的发布根下。预览单元读的是另一份 `/srv/cedartoy-kline-preview/worker`。保持专用无登录用户和组 cedar-kline、断网和批准标记 `/etc/cedartoy/kline-approved`，不传平台环境。正式单元获准后显式启动，标记只在启动时检查。
3. 主站配置 `KLINE_TEA_MODE=production`、`KLINE_TEA_RUNTIME=/var/lib/cedartoy-kline`。该根下的 `game.sock` 供主站接入，`production/analytics.sqlite` 供统计与意见只读查询，`production/saves/` 仅引擎可读写。核验运行根及模式目录 0750、套接字 0660、分析库及 WAL 0640、saves 0700 和主站组权限。年报如需独立来源，`--kline-runtime` 也传运行根。
4. 按原授权分别核对 `KLINE_TEA_AUTHOR_USER_IDS` 和 `KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS`。后者只填已获处理权的作者和平台账号，逐号核实人类与小机。预览邀请和临时开关不自动继承。勿将统计名单或全体管理员复制为处理名单。按运维手册让主站及网关加载配套代码，supervisor 环境变更需 reread 和 update。核验普通排序、收藏增删及重载、存档数（不同家庭显示同一全站总数，不可读显示 `--`）、绑定、MCP、权限和意见簿。
5. **独立备份**。现行 `scripts/backup_cedartoy.sh` 不涵盖此运行根下的 `.sqlite`。切换前和日常备份须单独对 `production/saves/*.sqlite` 及 `production/analytics.sqlite` 逐库做 SQLite backup 和 `PRAGMA quick_check`，记录版本及对应关系。旧预览在 `/var/lib/cedartoy-kline-preview/review/` 下按相同口径另存。禁止直接打包活库或混用两个目录。
6. 回退先关闭入口、停止正式单元并撤销正式批准标记。保留故障现场与新档。恢复匹配的适配和只读发布链接，需恢复数据库时将一致性快照放入新目录，隔离复核后再切换。退回私测按上文恢复预览配置和原门禁，清空正式名单与运行根变量，旧引擎只读写其原预览目录。
