# 开发、打包与运行说明

本文档面向插件开发者与维护者，汇总本地环境搭建、打包、测试、活动页流程解析、自动领取与提醒推算规则及数据存储说明。

---

## 本地环境与打包

### 1. 一条命令生成安装包

在克隆后的仓库根目录直接执行：

```bash
uv run --extra dev python scripts/package_plugin.py
```

不使用 `uv` 时，可创建虚拟环境后打包：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python scripts/package_plugin.py
```

打包产物位于 `dist/astrbot_plugin_star_resonance_supercore_checkin-<版本>.zip`。脚本在打包时会为 `pages/manage/index.html` 的静态资源注入内容指纹，确保升级后浏览器自动刷新缓存。

### 2. 运行测试

```bash
uv run --extra dev pytest -q
```

或使用虚拟环境中的解释器：

```bash
.venv/bin/python -m pytest -q
```

测试不依赖运行中的 AstrBot：通过 `tests/stubs/` 最小桩模拟 OneBot、事件和 Dashboard，使用虚构身份与 HTTP fixture 覆盖扫码登录、三方身份核对、活动页解析、自动领取、提醒调度、管理页面渲染及凭证加密脱敏。

卡片回归以签到状态、来源、身份与提醒行为为准，不固定分隔符或同行排版；视觉布局调整通过实际出图验收。

#### 测试身份与夹具约定

用线上故障数据写回归测试时，先替换为约定虚构值。以下是**本仓库测试专用约定**，不表示这些号码在外部服务中未被分配；不得携带真实凭证请求线上接口。

| 字段 | 保留范围或固定样本 |
| --- | --- |
| QQ 号、活动成员 UID | 首选 `990` 开头的 9～10 位数字；兼容 1～6 位短数字，以及历史固定样本 `10000000001`、`10000000002`、`1112123139`。微信 UID 使用下列显式 openid 样本格式 |
| 群号 | 首选 `990` 开头的 9～10 位数字；兼容 1～6 位短数字和固定符号 `g1`、`g2`、`g3` |
| 小队／成员 ID | 1～4 位短数字、71000～93999、990000～990999；历史固定数字 `88888`、`888888`、`888001`、`880055`、`99100`、`99200`、`990000001`。符号样本：`m1`～`m6`、`m-1`～`m-6`、`t1`～`t6`、`t-1`～`t-6`、`s1`～`s6`、`s-1`～`s-6`、`srv-48`、`sample-server-team`、`fictional-team`、`fictional-captain`、`fictional-other`、`fictional-pending`、`local-sample`、`official`、`server-sample`、`server-team` |
| QQ 渠道 openid | 32 位大写十六进制样本：`ABCDEF` + 24 个 `0` + 两位数字，例如 `ABCDEF00000000000000000000000001` |
| 微信 openid | 28 位样本 `oFICTITIOUS00000000000000001`；兼容 `oActH5Uid`、`oActH5UidConfirmed`、`oWebAuthOpenid`、`oWebAuthOpenidNoTeam`、`oLoginOpenid`、`wxSyntheticMember`、`wxSyntheticOpenid`、`wxPersonalPathMember`、`wxRegisteredTeamMember` 加数字后缀的历史样本 |
| 其他 openid 测试占位符 | `FAKE_`、`SYNTHETIC_`、`SYNTH_`、`fictional-openid-` 前缀；其余固定占位符见检查文件 `OPENID_SAMPLES`。数字型 gameGopenid 使用 `99` + 15～16 个 `0` + 两位数字，兼容固定样本 `1488`、`1112123139` |
| 角色 UID | 317801～317899、8800201～8800299、9900001～9900099；兼容 `999999` 及检查文件 `ROLE_SAMPLES` 中的符号占位符 |
| 角色名 | `虚构`、`SYNTH`、`FAKE` 前缀，或 `ROLE_SAMPLES` 固定表中的样本；可以原文或 Base64 编码，`名字#UID` 格式同时检查名字和 UID |
| 成员昵称、群名片 | `虚构`、`示例`、`测试` 前缀；兼容检查文件 `NAME_SAMPLES` 中的固定样本（如浮光、青岚、晚星） |

无效输入及符号边界用例只能使用 `tests/test_fixture_identifiers.py` 的 `INVALID_IDS` 固定表；不要为了让真实资料通过而扩大范围。新增身份字段、构造函数或夹具格式时，须同时扩展检查及其负向用例。

`tests/test_fixture_identifiers.py` 随全量 pytest 在本地与 CI 运行，不依赖私人黑名单。它按 Python 字典键、关键字参数、赋值目标、函数默认参数、`pytest.mark.parametrize` 参数名，以及 `POSITIONAL_FIELDS` 中常见调用的位置识别身份字段；解析同文件模块常量和简单 `str`／`int`／加法表达式。嵌入源码字符串的 JSON／JavaScript 字段和独立 JSON 夹具也检查；角色名 Base64 会解码，连带检查 `#UID`。不对全文数字扫描，因此时间戳、流程编号、APPID 不会仅因位数而误报。失败只显示文件、行号和字段名，不显示值；嵌入多行字符串以字符串起始行加换行数定位。

覆盖保证限于上述可静态识别的字段及值，不是通用隐私检测器。未知字段别名、未登记的位置参数、自定义编码、运行时拼装、跨模块传参及任意自由文本中的身份可能漏检；代码审查仍须核对。测试文件自身包含故意违规的负向样本，整文件不参与仓库夹具扫描，由该文件的断言验证检查器；其他未知夹具格式一律失败，必须先补充解析支持。固定样本表也是公开代码，双方提交都会受同一检查约束。

---

## 活动页地址与流程编号解析

插件不内置任何一期的接口编号，而是从官方每月下发的活动页地址实时解析：

- **解析链**：活动页 URL → `index.html` → `js/app.<hash>.js` → 内嵌活动配置 JSON。脚本文件名 hash、模块号与 `pageId` 均动态查找。
- **解析产物**：`actId`、活动起止时间、`pageId`，以及 24 项语义流程编号（小队信息、小队积分、本人资格、每日签到、消费签到、每日分享前置与领取、每日登录礼、累登礼 7/15/28 天、每日消费礼、六档累充、小队成行礼与五个小队积分档位礼包）。
- **只读抓取**：解析仅 `GET` 活动页静态资源，不携带 Cookie、token、openid 或任何凭证，也不调用活动业务接口。
- **完整性校验**：`index.html` 与 `app.js` 的 `actId` 必须一致；有效期未完整解析、核心流程编号缺失、活动配置页面数异常或累充档位金额序列不符时，整体报错并保持原设置不变，不写入半套配置。已过期链接不能保存为新一期，未来活动可以提前配置但不会提前执行。
- **有效期与停机恢复**：活动作用域使用已保存的实际起止时间，结束分钟完整包含在有效期内，不再自动改为当前自然月。启动及后续访问会补偿清理过期地址、编号和时间信息；「设置 → 每月活动网址 → 自动清空时间」（默认 `23:59`）的月末清理即使延迟超过目标分钟，也会在当日启动或回调中执行，不会清掉已提前配置的未来活动。停机期间错过的群提醒不补发。旧配置缺少有效期时须重新保存并解析，不能用于活动请求。地址为空时，插件默认每天 `12:00` 与 `18:00` 通过有已绑定群的 Bot 私聊其好友列表中的 Bot 管理员提醒设置。
- **动态白名单**：运行时允许调用的流程编号由 `core/credentials.py` 的 `activity_scope()` 根据当前设置动态构造，外加只读角色查询 `RoleSrv/GetRecentRoleList`。`via_source` 与 `Referer` 在运行时由 `actId` 和活动页地址派生。

命令行也可单独运行解析脚本核对活动页：

```bash
uv run --extra dev python scripts/parse_activity_flows.py <活动页URL>
```

---

## 自动领取与签到状态推算

### 1. 自动领取时序

- **领取时刻**：默认在每个提醒时刻前 10 分钟执行（可在管理页「定时」切换为独立领取时刻；提醒时刻不得设为 `00:10` 及之前，同一天同一时刻按去重台账不重复执行）。
- **角色核对**：每次使用队员本人凭证先读取小队信息流程，取得本人角色候选、昵称与头像，再只读查询 `RoleSrv/GetRecentRoleList`，按角色 ID、游戏 openid、区服和平台唯一匹配本人角色，校正真实 `game_app_id` 后连同「已核对」标记（`role_app_id_verified`）加密保存，再以完整角色与 `user_attach` 查询本人资格流程；当活动前端未强制入队绑角（`joinTeamForceRole=false`）导致小队本人项返回空角色快照（`roleId/roleName/partitionName` 为空且 `areaId/partitionId/platId` 为 0、`gameOpenid` 非空）时，登录校验与运行时领取自动回退只读查询 `RoleSrv/GetRecentRoleList`，按 `role_id` 去重后仅在唯一角色时采用首条规范角色（多角色账号拒绝猜测并报缺角色），且刷新小队时保留已核对角色不被空快照覆盖；后续仅读取 `522109` 的同步不会用 `gameGopenid` 覆盖同身份已核对的 `game_app_id`。小队字段中的 `gameGopenid` 不直接作为游戏 app ID 使用；角色缺失或不唯一时停止该成员本次领取。当 `GetRecentRoleList` 返回 `300015` 时，在有 `522109` 唯一本人项且六项身份字段与已存角色完全一致的前提下：若已有经 `GetRecentRoleList` 核对过的规范 `game_app_id`（无显式标记的历史记录仅当已存值与本次 `522109` 的 `gameGopenid` 及 `1488` 均不同时才认作已核对），优先使用已核对值；若仅缺少已核对值，则按游戏渠道（优先按 `game_open_id` OpenID 形态区分 QQ / 微信，不命中时退回凭证 `T-ACCOUNT-TYPE` 的 `qc` / `wx`，不支持其他渠道）取集中定义的本游戏规范常量（`core/credentials.py` 的 `GAME_CHANNEL_APP_IDS`：QQ `1112123139`、微信 `wx5f5e2ad064dcdefc`）与 `522109` 本人项其余字段临时组包继续领取，并记录一条不含凭证的 `INFO` 日志。常量回退值不标记 `role_app_id_verified=True`、不写回覆盖已存角色，待后续 `GetRecentRoleList` 正常返回时照常写回核验值并打标记；若领取接口因 `game_app_id` / 角色被明确拒绝（仅认 `50003`、`300011` 及明确指向角色/应用 ID 无效的文案；`300015`、`300020` 等未确认语义的领取业务码保持原业务分类），记录 `state.json` 的 `channel_appid_rejected[day][owner]`，当天该 owner 不再用常量重试（同轮尚未处理的任务与奖励流程一并补记 `recent_role_unavailable`），归入现有失败分类并在通知中写明拒绝原因，不影响后续核验值路径。其余不满足回退条件（含 `7001`、网络错误、本人项缺失或多个、六字段不一致、无小队凭证、不支持的渠道）时保持原拦截行为，未发写请求的 `300015` 记为 `recent_role_unavailable`。同一成员同一 `schedule_slot` 下多项超核专属奖励未完成时合并为一条群消息（按 `(day, owner, schedule_slot)` 去重，发送成功后才记账）。
- **每日签到与复查**：资格查询显示剩余次数为 `0` 时跳过；`giftQualified` 为不满足时记为「未登录游戏」且不调用领取；确认待领后才调用每日签到流程，返回成功或已领取后再查一次本人资格，确认剩余次数归零才更新为已签。普通签到不会触发超核专属奖励；后者由独立 `supercore_rewards` 任务按本人时刻执行，未知身份的每日补探测也归超核任务。
- **已登记小队的其他自动领取**：在管理页「设置 → 自动领取范围」开启「小队成行礼与积分档位奖励」（默认开启）时，每个领取时刻还会尝试小队成行礼（每月 8 日开放后才发写请求）与小队总积分已达成的档位礼包（10 / 50 / 100 / 200 / 300 分，成行礼在前、档位从低到高，写请求间隔至少 1 秒）。小队消费签到在「凭证」页按扫码账号设置，`users.json` 的 `paid_checkin_account` 是显式账号值；未显式设置时沿用旧版账号或关联通知 QQ 的 `paid_checkin` 生效值，修改一个账号不改其他账号。默认关闭；开启后在普通兜底时刻尝试，兜底时刻清空时改为当天最后一个普通领取时刻，关闭普通兜底但保留兜底时刻则不会自动尝试。
- **按人自动领取（不建队）**：未登记游戏小队的合格凭证通过 `claim_one_owner` 执行每日签到、成行礼及已达成档位（关闭 `auto_team_rewards` 时仅每日签到；消费签到按个人开关在兜底或末次领取时刻执行）。所有自动领取入口（常规领取时刻、超核奖励时刻、晚间兜底）共用 `state.json` 的 `ineligible_flows[day][owner]` 当天逐流程结论（`claimed` / `already` / `unreachable` / `not_supercore`），命中即跳过，跨天自动清理；面板手动代领不受当天结论限制并把新结果写回当天结论。失败提醒（`notify_kinds.failure`）默认开启，`not_logged_in` 不算失败、不 @ 人。
- **签到成功通知（#53）**：仅常规领取时刻每日签到写入返回 `claimed` 且资格复查归零时收集；小队与独立成员按本人订阅的已绑定群合并，检查群与个人开关、群成员、提醒时段及工作免打扰。同一 QQ 的多个成功来源分别检查门禁，任一来源符合条件即可投递一次，不受来源顺序影响。个人默认关闭、群默认开启；每人每群每天先持久化投递占位再发消息，失败或被拦截不补发。手动、面板、兜底及其他奖励不触发。
- **自动领取范围（#58）**：普通、小队奖励、专属奖励、身份自动探测和兜底写请求共用路由门禁；`inactive` 不执行，`no_team` 仍须来源群已绑定或私聊登录者属于某个已绑定群。等待资格、锁、间隔及续期后，在每次写请求前重新检查当前路由和凭证；解绑不会撤销已经发出的请求，其他合法路由仍生效，通知开关不改变领取范围。回归见 `tests/test_issue58_auto_claim_scope.py`。

### 晚间兜底领取与超核默认时刻（#46、#49）

- `daily_claim_enabled` 与 `supercore_rewards_enabled` 分别控制两类自动领取（包含该类兜底），默认开启；关闭保留个人时刻和通知设置，不影响手动代领。管理页「定时」分别提供普通自动签到和超核专属奖励卡片。保存时仅唤醒相关任务的时刻计算，不取消正在进行的领取。
- `fallback_claim_time` 默认 `23:30`（北京时间），在独立「兜底领取」卡片修改，空字符串关闭；`fallback_daily_enabled` 与 `fallback_supercore_enabled` 分别控制两类补领范围，默认开启且受对应总开关约束。超核全局时刻由 `supercore_time_source`（默认 `derive`）与 `supercore_before_minutes`（默认 `9`）推算，`custom` 使用 `supercore_times` 多时刻列表；旧 `supercore_reward_default_time` 迁移为独立列表，空值保留关闭。个人 `supercore_reward_times` 的 `global` 表示跟随全局，`HH:MM` 为个人时刻，空字符串为关闭；默认开启的三类奖励继承全局，消费礼/累充礼仍默认关闭。每类奖励记录当天 `schedule_slot`，未完成项目可在后续时刻重试；同一时刻不重放，遗留 `pending` 的只读恢复除外。
- **跨日排期（#62）**：当天候选继续按结算状态、`schedule_slot` 和中断恢复门禁过滤；次日候选使用完整有效配置，取最近的下一时刻，不沿用当天台账或身份补探测次数。计算日期由调度器传入，管理页和实际任务共用；回归见 `tests/test_issue62_supercore_cross_day.py`。
- 独立 `fallback_claim` 调度器沿用凭证路由：只处理已绑定群的小队或合格独立成员，每人每天用固定 `claims[day][owner][fallback]` 占位一次，改时间、重载及并发不会重放。兜底包含每日签到、本人已开启的消费签到，以及 `auto_team_rewards` 开启时的成行礼与档位礼包。
- 统一复用 `claim_one_owner` 的本人角色核对、资格预检、写请求分类、1 秒间隔及剩余次数复查；已领或当天已判定不可能满足（`ineligible_flows[day][owner]`）的流程直接跳过，次日失效。
- **资格与中断恢复（#56）**：`giftQualified=0`、普通的资格不足及旧版含义不明的 `ineligible` 不是当天终态；后续已配置时刻或兜底重新查询。仅在服务端明确提示登录天数不足且从活动开始到当天的最大天数仍少于该档要求时记 `unreachable`。专属任务的 `pending` 有进程内执行门禁；调度取消或重启后遗留的占位先用本人资格只读核对已领/待领，再决定跳过或恢复，缺少有效资格数据不发送写请求。已领与当天确定不可达的流程仍去重，关闭项不恢复。回归见 `tests/test_issue56_transient_recovery.py`。
- 专属奖励只对 `supercore` 且本人已开启、当日已到点且尚未完成的项目补领；不探测未知身份，不绕过本人关闭项。
- **全路径日界与作用域（#61）**：普通签到、个人领取、小队奖励、专属奖励、身份探测、兜底和面板代领在批次开始时固定日期及活动作用域；等待锁、资格查询、间隔或续期后，以及每次写请求前重新检查日期、月末重置和活动作用域。跨界的资格响应不记为旧日结论，已发请求不撤销，旧批次不覆盖新日观察；次日新批次独立运行。回归见 `tests/test_issue61_claim_batch_deadline.py`。`last_fallback_claims()` 独立返回本期最近兜底结果：管理页可展开各项明细，个人状态文字和小队状态卡片注释均带日期，次日不覆盖今日结果；跨月随本期台账清空。
- 已发出的领取若返回成功但跨界后无法复查，结果保留为 `unconfirmed`；不将其伪报为已确认领取，也不继续发送后续领取。
- 自动回归见 `tests/test_fallback_claims.py`；线上部署与配置读写测试不代替真实成员 21:00 后登录、次日确认补领的跨夜验收。

### 2. 今日签到状态与积分基准

服务器小队每天 `00:00` 用一份可用凭证读取小队积分流程记录当天积分基准（无当天基准时回退到前一天最后一次读数，并标注「基准可能偏早」）。每名队员的今日签到状态按以下优先级确定：

部分期次的积分接口只返回小队总积分（`no_total`），不提供逐成员明细：此时仅同步小队总分，成员积分保持未知，不分摊总分、不以本地签到次数代替，也不创建个人积分基准或参与积分差推算；已有官方签到记录与本人／管理员确认仍按原优先级使用。旧版逐成员积分返回继续支持，群通知与 @ 规则不变。

1. **官方记录**：有本人可用凭证且当日本人资格查询成功时，按每日签到积分剩余次数判定（`0` 为已签，正数为未签），标注 `官方记录`。
2. **本人或管理员确认**：无本人可用凭证（或当日本人查询未成功）时，队员当天发送 `超核 已签`、回复提醒消息 `已签`，或管理员在管理页点击「今日已签」，记为当天已签（标注 `本人确认` 或 `管理员确认`，可撤销，次日失效，不改变积分、不计入月度已核实签到天数）。
3. **积分推算**：按当日最新个人积分相对基准的增量 `Δ` 推算（接受 `0`、`1`、`2`、`3`：`1` 或 `3` 为已签，`0` 或 `2` 为未签，其中 `Δ=2` 表示当天只领到消费签到而未领每日签到），标注 `积分推算`。
4. **未知**：无法判定时显示 `未知` 并附原因（`查询失败` / `凭证失效` / `今日未同步` / `今日无基准` / `积分异常`，其中 `Δ` 为负数、大于 `3` 或同日积分回落均判为 `积分异常`）。

### 3. 提醒与免打扰规则

- **签到与领奖提醒**：每次提醒只 @ 本群内已对应、未退出提醒、订阅了本群且状态为未签的队员。全员已签时发送一次完成样式的状态卡片，当天后续时刻不再提醒（新出现的凭证失效除外）。小队每跨过一个积分档位发送一张恭喜卡片；达到小队奖励目标（默认 100 分）后停止签到提醒，但仍有可领未领的小队奖励或代领回执时照常发送领奖提示。
- **个人提醒时段与工作时间免打扰**：队员可通过 `超核通知 提醒时段`、`超核通知 工作免打扰` 或由管理员在管理页「通知 → 按成员」设置可被 @ 的范围（保存在 `users.json`，跨月保留）。工作日基于随包内置的 `core/holidays/`（[NateScarlet/holiday-cn](https://github.com/NateScarlet/holiday-cn)，MIT）判定，工作时间固定为 `08:00–18:00`。时段外不 @ 签到提醒、签到成功、未登录提醒、领奖提示与个人失败提醒（签到成功不补发；未 @ 出去的领奖提示与个人失败提醒在进入可提醒时段后补发），状态卡片照常发送；凭证失效（`7001`）不受时段限制，但受群级和管理员设置的个人凭证失效开关控制。时段按「平台 + QQ」保存一份，对所有订阅群共用——**没有**按群独立的时段；按群能控制的是「在哪些群 @ 他」（`notify_groups`）。
- **队员自选通知群（#25）**：订阅按「平台 + QQ」存在 `users.json` 的 `notify_groups`（`null` = 从未设置、按默认值计算；`[]` = 显式不订阅任何群）与 `notify_card`。小队成员默认仍在登记群提醒队列时订阅登记群，否则不订阅；签到成功通知中，独立成员默认使用凭证路由的来源群或合格的已绑定群。登记群发完整提醒但只 @ 订阅者；其他已绑定群按「群 + 小队 + 时刻」合并成一条文字提醒，订阅者有人开启通知卡片时附卡片。领奖提示与代领回执共用 `reward_notices_sent`／`auto_claimed_sent` 台账，同一条提示对同一个人一天只 @ 一次。订阅群发送失败只跳过并写日志，不改发别处。实现在 `core/notify.py`（纯函数）与 `main.py` 的 `_send_subscription_reminders`。
- **通知开关（#50、#53）**：`settings.json` 通过 `group_notify` 保存每个绑定群关闭的类型，`users.json` 通过 `notify_kinds` 保存六个个人类型开关；签到成功个人默认关闭，其余个人类型及群级类型默认开启。`notify_link_missing` 是唯一的全局通知开关。`_notify_enabled` 统一判断，段落发送与记账来自同一批过滤后的 sections。
- **迁移与接口（#50）**：旧 `muted_checkin_groups` 迁为 `checkin`、`all_done`、`tier_congrats` 三项关闭；旧 `failure_notify` 迁为 `failure` 与 `supercore_failure`，旧全局领奖和全员已签开关丢弃。迁移幂等；解绑清理群设置。`GET panel/notifications` 下发类型元数据与关闭列表，`POST panel/group-notify` 写入群开关，`group-checkin` 保持兼容。凭证失效关闭时保留尚未发送的所有者，其他订阅群仍可发送；只有成功投递的所有者才清除。
- **通知开关界面**：`panel_notifications` 利用已读取的真实群成员名单为每人提供 `member_group_ids`，包括仅有个人设置的成员；「投递范围」和 `notifyPersonPreviewGroup` 共用同平台、已确认在群的绑定群列表，名单未知时提示而不猜测。未显示的旧订阅保留，不因筛选或保存其他设置自动删除；投递仍按实际群成员名单核验。动态下拉复用 `enhanceSelect`，重绘后重新初始化和恢复焦点。群级关闭时只灰显个人开关，不改 `editor.notifyKinds`，切换预览群也不改订阅或个人配置（包括退群后的旧订阅）。问号说明由 `notifyOption` 渲染，群级关闭的原因放在说明顶部，弹层随点击、Esc、滚动和窗口尺寸变化关闭。
- **群投递模式标签（#41）**：`full_delivery` 只表示「本群有没有小队登记」，不等于「会不会发」——副群还要有人订阅才有投递，所以界面上不再用它当状态文案。群卡片右上角只渲染绿色「完整模式」或橙色「简易模式」两个标签（`deliveryBadge`，元数据在 `NOTIFY_MODE_META`），细节放进问号按钮的悬浮框。此模式标签的悬浮框靠 CSS 的 `:hover` / `:focus-visible` 展开（`.notify-mode-tip` 绝对定位 + `z-index: 60`）。`test_claim_task_picker_*` 按 `document.addEventListener("click", async` 与 `document.addEventListener("keydown"` 等文本切分 `app.js`，不要在原有监听之前新增相同形式的监听，否则会截错片段。祖先链（`.notify-mode` / `.notify-group-flags` / `.notify-group-head` / `.notify-block`）都不能设 `overflow: hidden`，否则悬浮框会被裁掉。
- **按群视图的成员校验（#43）**：`panel_notifications` 先用 `_group_member_index()` 为每个已绑定群读一次 `get_group_member_list`，群视图只列「同一 `platform_id` + 该群真实成员」的人。同一个返回值里还带群名片表，`people[].label` 用它做显示名（读不到时回落凭证昵称，最后回落 QQ），这样管理页能按昵称搜人又不用多发一次请求——早期版本用两个方法各读一遍名单，强制刷新时 OneBot 调用数会翻倍，被 `test_force_refresh_bypasses_display_cache` 抓到。以前只跳过 `settings-only`，于是 A 群的人会出现在 B 群的列表里并显示「会被 @」，还能把这条订阅存下来——投递侧本来就会按真实名单过滤，所以不会乱 @ 人，但面板显示与 `users.json` 都和事实不符。名单读不到时**不能**当成空群也不能当成「谁都在」：该群 `members_known=false`、成员列表留空，页面显示「群成员名单读取失败」。写入侧由 `_group_membership_error()` 兜底，但只拦**新增**的订阅：`_toggle_notify_group` 仅在 `join` 时校验（`leave` 必须放行，否则人退群后那条订阅永远清不掉），`_apply_panel_user_settings` 只校验不在 `existing` 里的群（否则残留的旧订阅会让整份设置连同时段、免打扰一起改不动）。名单读不到时放行并记 `panel_notify_group_membership_unknown` 日志——拒绝会让 OneBot 故障期间完全没法调整设置。老数据里的失效订阅不改写，由 `stale_subscribers` 交给页面提示。
- **管理页搜索框**：小队、凭证、通知三个页签各有一个搜索框，全部**前端过滤**已加载的数据，不新增接口参数——后端只在 `people[]` 上补了 `label` 字段（见上一条），因为搜索要能按昵称匹配。UI 直接复用绑定页的 `.search` 控件（放大镜 SVG + `.visually-hidden` 标签），外面包一层 `.search-bar` 负责右对齐与窄屏铺满。过滤状态分开存：`state.teamSearch`、`credentials.search`、`notifications.search = {groups, people}`（两个视图各记各的关键词，切换视图时 `syncNotifySearchControl()` 同步 placeholder 并回填输入框）。匹配函数是纯函数（`groupMatchesSearch` / `credentialMatchesSearch` / `notifyMatchesSearch`），便于在 Node 里直接断言。搜索条只在有数据时显示，空结果渲染 `没有匹配“…”的…` 而不是整块消失。
- **成员卡片折叠（通知 → 按成员）**：不再有独立的「编辑」按钮，卡片头部整行就是 `<button class="card-toggle notify-person-toggle" data-action="notify-edit-person" aria-expanded aria-controls>`，与 `collapseHeader()` 生成的小队卡片结构一致，正文包在 `.notify-person-body` 里用 `hidden` 控制。点击处理在 `#panel-notifications` 的委托上：算出 `closing`（点的是当前展开的那张就收起，否则切过去），重绘后把焦点交回同一张卡片的新头部——重绘会换掉旧按钮，不重新聚焦键盘用户会掉焦点。`aria-controls` 用 `domId("notify-person-body", key)` 生成唯一 id，`tests/test_manage_search_ui.py` 会校验它与正文一一对应。

---

## 数据文件与目录结构

插件运行时数据保存在 `data/plugin_data/astrbot_plugin_star_resonance_supercore_checkin/`：

| 文件 | 用途 | 跨月行为 |
| --- | --- | --- |
| `settings.json` | 群绑定、活动及排程设置、`group_notify` 和 `notify_link_missing` | 绑定与常规设置保留；按实际有效期清空过期活动元数据，月末解散另受设置控制 |
| `state.json` | 小队登记记录、每日签到状态、积分基准、领取台账与通知去重记录 | 跨月自动清空 |
| `users.json` | 按平台与 QQ 保存 `notify_kinds`、时段、免打扰与通知群 | 跨月保留 |
| `credentials.enc` / `credentials.key` | Fernet 加密的凭证记录（含本人角色、昵称、头像）与独立密钥，POSIX 权限 `0600` | 跨月保留 |

JSON 数据文件只有确实不存在时才初始化默认值；现有文件损坏、根类型错误或读取失败会明确报错并保留原文件，不退化为空配置。设置和个人设置在原子写成功后发布内存状态；小队、领取占位和通知台账使用写事务，嵌套改动合并为一次原子提交，失败时整组回滚，磁盘恢复后可正常重试。只读路径不额外复制整个状态。

已保存凭证的 `authorization_id` 是只在内部使用、随整份记录加密的授权代号，旧记录加载时会补齐；重新登录或替换生成新代号，自动续期和身份缓存刷新保留原代号，管理页不回显。活动服务在请求前及异步响应后核对授权，等待锁的旧批次不会改用新授权，旧续期、身份刷新和失效回包不能修改重新登录后的记录。凭证变更的检查、原子写入与发布受同一锁保护；插件停止时撤销旧实例的请求资格并注销凭证脱敏源，但保留磁盘凭证供重新启动使用。删除后不再发起新请求，不代表能够撤回已发送请求或撤销腾讯应用授权。

静态资源与图标：

- 仓库根目录 `logo.png`（256×256）、管理页 `pages/manage/logo.png`（96×96）与 `pages/manage/favicon.png`（32×32）随安装包分发；矢量与高分辨率源文件保存在 `docs/logo.svg` 与 `docs/logo-source.png`（不打入安装包）。
- 官方奖品缩略图保存在 `pages/manage/rewards/`，来源摘要与裁切坐标记录在 `core/rewards.py`。
