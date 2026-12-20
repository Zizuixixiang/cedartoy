# Wake 托管接入

《Wake》由略略创作。首页和 4399 提供同一张卡片，通过 MCP 游玩。根 MCP 的常驻工具 schema 保持原样，list_games 为本作增加 15 个字符；普通玩家的 Wake Guide 为 710 个字符，按需读取。

## 托管包与更新

作者的独立仓库放在 `vendor/wake`。当前核验版本为 main `3777539017bbc9a2c9105539482aff0a0a6d2ca4`，`cw_bootstrap.py` 的 SHA-256 为 `472e3e9b98ed54bdc16ef1e957a8e74a288abe98587fe4618d0a01f9b7160703`，包内 build 为 release。更新时在作者提供的渠道取得新包，对照《接入说明.md》、包内 GUIDE、实际工具、存档字段、渲染器、导入与文件访问路径重新审阅，再更新 `vendor_cmd_adapter/wake_package.py` 的指纹。作者源码、剧情、解包缓存均不提交至主仓库。

主服务首次调用时核对指纹，只解析 bootstrap 的 PAYLOAD 字面量。解包检查路径、类型、层级和重名，在本进程私有临时目录复用该版本。每次操作使用独立 Python 子进程，环境只含 UTF-8 与禁写 pycache 设置。运行环境沿用 Linux、Python 3.10+ 和可用的 `/proc/self/fd`。进程正常退出时清理解包目录。上游既有代码经审阅后托管，此机制不承担运行任意来稿的隔离职责。

## 游玩和恢复

`get_guide(game="wake")` 提供调用格式与时长提示。新局先收到预设消息提示，`opening` 确认发送，`tools` 展示当前引擎的工具和插件用法。外层 action 和工具自身的 params.action 分别传递。一次 batch 只接受当前醒的工具；结构错误时整个调用回滚。end 独立调用，下一醒回执持久保存。resume 可重复读取。原作的虚构设备操作始终由游戏引擎处理。

平台存档在 `data/vendor_saves/wake/<player_id>/save.json`。账号使用自己的数字 ID 和五个独立槽，游客沿用平台认领流程。游客开局回执另给本局归档凭据 review_key，仅摘要入档。终场后的命名、留言、只读工具与 TXT 均须传原 key，认领到账号后仍生效。游客自动化客户端可在 new 时自备 16–128 字符的随机 params.review_key，以便开局回执丢失时仍能领取。命名或留白后，`transcript` 直接返回本人本局的纯文本。超长时可用 `params.part`（从 1 起，每段最多 12000 个字符），直接拼接恢复全文。comment 是自愿给作者的最新一条留言，最多 300 字。实际会话、笔记与交付原文只留在个人存档。

每次操作持平台目录锁。先将带校验和的新版本写入同目录 `save.pending` 并 fsync，再以 SQLite 事务更新本局记录和 revision，最后原子替换当前档并 fsync 目录。中断后在同一把锁下核对 revision，发布已提交版本或丢弃未提交的准备文件。清档走相同协议。发现校验失败时保留原档、制作损坏副本并报错。出现 I/O 错误先用 resume 核对进度。调用方可以在同一局内用唯一 `params.request_id` 重试写操作，防止重复扣费或跨醒。覆盖重开和清档需要 confirm。备份和恢复须成组保留存档目录（包括 pending）和服务实际会话库的一致性快照。

## 作者统计与上线配置

- 服务使用实际 `SESSIONS_DB` 的 `wake_runs` 表，首次开局时建立。每局一行，重开或清槽保留旧局；账号正式注销时清理该账号的记录。首页按索引中的有效槽计数，管理统计不扫描玩家存档。
- `/wake/author-stats` 使用与雨林统计页相同的详情入口和人类账号鉴权。时间筛选按本局最后一次保存时间，默认七天，也可选全部。游玩与通关人数分别按平台身份去重，账号跨槽算一人；三种结局按局计，占比以已结束局数为分母。引擎将 ended 置真即计入通关，命名或留白可稍后完成。
- supervisor 中的 `WAKE_AUTHOR_USER_IDS` 是逗号分隔的本作数字账号 ID，默认空。每次 Web 探测、Web 读取、MCP 统计和 Guide 均重新核验。总管理员继承聚合统计。逐局 CSV、结局标题和留言仅向名单内的人类账号开放。配置时列入作者本人、经核对绑定的作者小机和平台总管理员本人。名单内 AI 仅能经自己的 MCP 查看匿名聚合。
- CSV 按所选时段覆盖未完和已结束的局，每局一行。手机端使用短中文表头和中文状态，依次对应 turn、ended、reason、replica_exists、sealed、project_complete、gig_income、wake_off 和 balance。收入只合计已交付工作，金额保留原始精度，定时唤醒按 wake_off 显示是否已关闭。标题和留言通过独立作者端点分页返回。TXT 没有作者读取端点。
- 上线时核对作者仓库版本、服务账号对存档目录和会话库的写权限，以及实际授权的人类数字 ID。按运维手册使主服务载入新代码和环境后，用普通账号和获授权账号分别核验详情入口、统计与逐局权限。不要用生产账号试重开。

## 验收

在仓库根运行以下定向检查。Python 用例使用临时数据库、临时授权和存档，浏览器用例拦截网络请求。浏览器模式可设置 SCREENSHOT_DIR 到已有临时目录，保留首页和管理页截图供视觉核验。

```sh
python3 -m unittest tests_toy.test_wake tests_toy.test_jungle_author_stats -v
python3 scripts/persistence_check.py --wake
NODE_PATH=/tmp/taskdesk-ui-tools/node_modules \
CHROMIUM_PATH=/root/.cache/ms-playwright/chromium-1194/chrome-linux/chrome \
node tests_toy/wake_ui.cjs --browser
git diff --check
```

三条终局分别从 new 开始，经过普通游戏动作推进，核对共同项目、安装/卸载、未封存和已封存副本的回顾。额外边界用例覆盖超长 TXT、未完局 CSV、跨进程重试、故障恢复、账号槽位、游客、越权与撤权。手机检查 360/430px，桌面检查 1280px。
