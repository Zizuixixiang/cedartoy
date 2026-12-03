# 四款测评的来源与接入

核验日期为 2026-12-03。三个 Git 仓库均从默认分支 HEAD 解析出完整提交号，按该提交读取许可证、数据、计分实现和实际入口。下载的仓库文件按 Git blob SHA 核对。平台已有 MBTI、ECR 依恋类型、爱之语及单项 IPIP 特质测评；四套目标题库均有独立题目和计分键。Kuma 的四字母仅作本测试的熊类型索引。

## 接入接口

包内只依赖 Python 标准库和仓库的 ScaleTestEngine。导入包不会建表或注册游戏。

- `GAMES` 提供四个 ID。测试简介和署名取 `get_intro(game)`。
- `get_questions(game)` 返回带原题 ID 的公开题面和选项，按返回的 `value` 作答。FWTI 首次只返回前置题，`get_questions('fwti', meta_answer=3)` 返回纯单身路径，含前置题。固定卷和各分支都沿用上游文件顺序。所有人均可按自身或人设作答。
- `score_answers(game, answers)` 接收整卷，返回含 `result_value` 的可序列化结果。FWTI 首项是关系状态；离线重放可传实际观察到的 `retreat_count`。报告由 `format_result(game, result)` 渲染。
- `build_engine(game, db_path, account_db_path=None)` 接受宿主的路径或路径回调，沿用 `test_sessions`、`test_results` 和玩家身份规则。返回的引擎提供 `start`、`answer`、`answer_batch`、`get_result` 和 `handle_mcp`；三款有配对的游戏提供 `compare_data` 和 `compare`。公开题库和纯计分入口均不需要数据库。业务层传入鉴权后确定的身份。
- 逐题模式用 `full`，批量用 `full_fast`。FWTI 快速模式分两次提交：先交含一项的状态数组，再交该路径的 32 项。逐题用 `answer` 的可选 `question_id` 改答；其值是题面上的原题 ID。改变前置状态会清空后续作答，保留已发生的普通题改答次数。复读同一选项不计改答。进度、改答次数和结果在同一 SQLite 事务中更新。
- 接入 FWTI 的宿主应走包内分支接口。旧固定卷网页的整卷提交函数只按 `get_questions(mode)` 取题，与 FWTI 的两步提交协议不同。处于活动状态的 FWTI 行由专属引擎读写，作答后其 `answers` JSON 含顺序答案和改答次数。主助手接入时可直接由前置题取公开路径；结果存储与其余三款使用相同表和字段。
- 针对性验证命令为 `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests_toy.test_open_personality_tests`。测试只在临时目录建库。

## LBTI 恋爱脑分型

YOU-k / LBTI contributors，固定提交 `6624cbf06c08b7857621487b82138137313c06aa`。根许可证明确写明题目、维度、类型、描述和创意文案为 LBTI 原创，计分引擎和数据结构改编自 pingfanfan/SBTI。原始 SBTI 概念署名为 B 站用户「蛆肉儿串儿」。随包保留原许可证和 SBTI 的版权声明。[LBTI 许可证](https://github.com/YOU-k/lbti/blob/6624cbf06c08b7857621487b82138137313c06aa/LICENSE) · [SBTI 许可证](https://github.com/pingfanfan/SBTI/blob/21c945b3fe121ad3fc9c64ed256a90e8510c624d/LICENSE)

实际配置有 20 道四选一、10 维、16 个标准型和 1 个兜底型。`src/quiz.js` 直接沿用 main 的顺序，没有额外 emo 触发题。每维 2 题求和，2～4 为 L、5 为 M、6～8 为 H。保留曼哈顿距离、精确命中数、文件顺序破同分、相似度低于 60 的兜底、同相似度双型提示、前三个辨识维度、前五名和有方向的天菜／毒药名单。删去 6 段描述的无来源人口比例开场句；基于答案计算的原型相似度保留。上游纯 Python 原型模拟脚本实跑 16/16，移植回归另测兜底和 60 分边界。[题库与配置](https://github.com/YOU-k/lbti/tree/6624cbf06c08b7857621487b82138137313c06aa/data) · [计分及报告](https://github.com/YOU-k/lbti/tree/6624cbf06c08b7857621487b82138137313c06aa/src) · [上游测试向量](https://github.com/YOU-k/lbti/blob/6624cbf06c08b7857621487b82138137313c06aa/scripts/e2e-test.js)

## FWTI 恋爱废物人格

Innei，固定提交 `c9bd961758b6adae0442c6f102e5b6398353f55d`。根 MIT 许可证涵盖仓库软件和随附文档。采用 v3 源码内的题面、状态替换文案、人格卡、称号及配对理由。已与实际答题页面的 import 核对。仓库历史分享编码的 v1/v2 题库不参与新开局。[许可证](https://github.com/Innei/FWTI/blob/c9bd961758b6adae0442c6f102e5b6398353f55d/LICENSE) · [正式答题入口](https://github.com/Innei/FWTI/blob/c9bd961758b6adae0442c6f102e5b6398353f55d/pages/quiz/%2BPage.tsx) · [v3 题库与结果文案](https://github.com/Innei/FWTI/tree/c9bd961758b6adae0442c6f102e5b6398353f55d/src/copy/v3)

全库为 1 道前置题和 37 道计分题。每次 1＋32，每维恰好 8 题。状态依次为恋爱、暧昧、单身但心有所属、纯单身。前三支使用 ID 1～32 的各自措辞；纯单身去掉 13、21、26、27、30，按原顺序追加 33～37。每项按原选项下标 0 起计，取选项分值除以 2，再求各维均值。普通结果按绝对值主导维度和 ±0.33 分档；平手依次取 C、R、A、S。隐藏结果按 VOID、MAD、RAT、ALL 顺序覆盖。保留 12 主型、4 隐藏型、10 个叠加称号谓词、答案举例、四维近似解读、最佳及最糟搭子、原型配对分与理由。该分值可以大于 100 或小于零。[分支与分类](https://github.com/Innei/FWTI/tree/c9bd961758b6adae0442c6f102e5b6398353f55d/src/logic/v3) · [配对原算法](https://github.com/Innei/FWTI/blob/c9bd961758b6adae0442c6f102e5b6398353f55d/src/logic/compatibility.ts)

固定版本只给 Q19 的一个选项标注 void；「母单纪念碑」要求至少两个 void，因此原题库最多可解锁 9 个称号。VOID 隐藏人格只需一个 void 及相应分数，能正常触发。此仓库未找到 v3 可执行的上游测试向量文件；本地用正式谓词、阈值和实际题目构造可达向量覆盖 16 型与 9 个称号。

## Kuma 恋爱人格

Kuma Type Shindan Data contributors，固定提交 `33c131f1db123ab66bf6ea5b59c218d0ca49ae78`。该项目是独立诊断／参考网站公开的数据包。其 MIT 文本明确授权计分代码和整理的公开数据，同时排除第三方商标、标识、角色画、产品图和截图。随包保留了含该边界的许可证和原始 NOTICE。交付只采用公开题库、类型文本字段与评分资料；插画、截图、字体、品牌标识和图像路径均未移植。[许可证全文](https://github.com/kumatype-shindan/kuma-type-data/blob/33c131f1db123ab66bf6ea5b59c218d0ca49ae78/LICENSE) · [公开数据与独立性说明](https://github.com/kumatype-shindan/kuma-type-data/tree/33c131f1db123ab66bf6ea5b59c218d0ca49ae78)

20 道五档题、4 轴、16 种熊类型。题目、名字、说明、恋爱风格、特征、口头语和配对解读由本项目译为简中。数值锚点 -2 到 2 依公开计分说明加中文按钮标签。并列取 I、N、F、P。保留原推荐次序、单向／双向推荐、同组加分、跨组亲和矩阵、96 分封顶及三档建议。上游全中立 INFP、指定向量 ESTJ、INTJ／INFJ 得 96 分均在 Python 回归中核对。[计分和配对](https://github.com/kumatype-shindan/kuma-type-data/blob/33c131f1db123ab66bf6ea5b59c218d0ca49ae78/src/scoring.mjs) · [上游测试向量](https://github.com/kumatype-shindan/kuma-type-data/blob/33c131f1db123ab66bf6ea5b59c218d0ca49ae78/tests/scoring.test.mjs)

## IPIP 大五人格 50 项

International Personality Item Pool，采用 Goldberg (1992) 五因素标记的 50 项 IPIP 表征。IPIP 官方授权公共领域题项自由复制、翻译和修改。官方网页没有 Git 提交号。固定 2026-12-03 核验的 50 项示例问卷，按题序每行一个英文原句、行间 LF、末行无换行，UTF-8 SHA-256 为 `f866672c2161fb1de5d0e911aa271a2af7283dcf3f4570124c3739d08c83aa34`。数据文件另含各题维度、正反向及中文译文。[公共领域与使用许可](https://ipip.ori.org/newPermission.htm) · [施测与翻译许可](https://ipip.ori.org/new_ipip-50-item-scale.htm) · [50 项题序及逐题计分键](https://ipip.ori.org/New_IPIP-50-item-scale.htm) · [按维度核对的评分键](https://ipip.ori.org/newBigFive5broadKey.htm)

官网收录 Sih-Ci Jhu 提供的繁中 50 项，翻译目录记载了回译、审阅和台湾样本验证。译文页面署名译者，未列出该译文字句单独的再分发或改编授权。本包中文从公共领域英文重新翻译，保留五档「描述自己的准确程度」和原题含义；该中文译本未做样本验证。五维分别为外向性、宜人性、尽责性、情绪稳定性、智力／想象力，各 10 题。反向题用 6 减作答值，各维求和得到 10～50 分。报告显示原始分及方向解释，无类型、常模百分位或配对。[官网收录的繁中译文](https://ipip.ori.org/ChineseAB5CFactorMarkers.htm) · [翻译项目记录](https://ipip.ori.org/newItemTranslations.htm) · [官方计分方法](https://ipip.ori.org/newScoringInstructions.htm)
