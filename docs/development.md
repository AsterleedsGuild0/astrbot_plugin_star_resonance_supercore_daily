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

---

## 活动页地址与流程编号解析

插件不内置任何一期的接口编号，而是从官方每月下发的活动页地址实时解析：

- **解析链**：活动页 URL → `index.html` → `js/app.<hash>.js` → 内嵌活动配置 JSON。脚本文件名 hash、模块号与 `pageId` 均动态查找。
- **解析产物**：`actId`、活动起止时间、`pageId`，以及 24 项语义流程编号（小队信息、小队积分、本人资格、每日签到、消费签到、每日分享前置与领取、每日登录礼、累登礼 7/15/28 天、每日消费礼、六档累充、小队成行礼与五个小队积分档位礼包）。
- **只读抓取**：解析仅 `GET` 活动页静态资源，不携带 Cookie、token、openid 或任何凭证，也不调用活动业务接口。
- **完整性校验**：`index.html` 与 `app.js` 的 `actId` 必须一致；核心流程编号缺失、活动配置页面数异常或累充档位金额序列不符时，整体报错并保持原设置不变，不写入半套配置。
- **未配置即拒绝**：每月最后一天到达「失效与解散时间」（默认 `23:59`）时，插件自动解散本期小队并清空活动页地址、`actId` 与全部流程编号。地址为空时，所有活动请求均直接拒绝并提示先设置地址；插件默认每天 `12:00` 与 `18:00` 检查一次地址，为空时通过有已绑定群的 Bot 私聊其好友列表中的 Bot 管理员提醒设置。
- **动态白名单**：运行时允许调用的流程编号由 `core/credentials.py` 的 `activity_scope()` 根据当前设置动态构造，外加只读角色查询 `RoleSrv/GetRecentRoleList`。`via_source` 与 `Referer` 在运行时由 `actId` 和活动页地址派生。

命令行也可单独运行解析脚本核对活动页：

```bash
uv run --extra dev python scripts/parse_activity_flows.py <活动页URL>
```

---

## 自动领取与签到状态推算

### 1. 自动领取时序

- **领取时刻**：默认在每个提醒时刻前 10 分钟执行（可在管理页「定时」切换为独立领取时刻；提醒时刻不得设为 `00:10` 及之前，同一天同一时刻按去重台账不重复执行）。
- **角色核对**：每次使用队员本人凭证先读取小队信息流程，取得本人角色候选、昵称与头像，再只读查询 `RoleSrv/GetRecentRoleList`，按角色 ID、游戏 openid、区服和平台唯一匹配本人角色，校正真实 `game_app_id` 后加密保存，再以完整角色与 `user_attach` 查询本人资格流程。小队字段中的 `gameGopenid` 不直接作为游戏 app ID 使用；角色缺失或不唯一时停止该成员本次领取。
- **每日签到与复查**：资格查询显示剩余次数为 `0` 时跳过；`giftQualified` 为不满足时记为「未登录游戏」且不调用领取；确认待领后才调用每日签到流程，返回成功或已领取后再查一次本人资格，确认剩余次数归零才更新为已签。
- **已登记小队的其他自动领取**：同一领取时刻对已登记小队还会尝试消费签到积分；在管理页「设置 → 自动领取范围」开启「小队成行礼与积分档位奖励」（默认开启）时，还会尝试小队成行礼（每月 8 日开放后才发写请求）与小队总积分已达成的档位礼包（10 / 50 / 100 / 200 / 300 分，成行礼在前、档位从低到高，写请求间隔至少 1 秒）。若在「定时」页配置了执行时刻，还会按时刻为已登记小队自动尝试每日任务分享领取、每日登录礼、累登礼、每日消费礼与消费累充礼。
- **按人自动领取（不建队）**：未登记游戏小队的合格凭证通过 `claim_one_owner` 执行 `AUTOMATIC_CLAIM_TASKS`：每日签到、消费签到、成行礼及已达成档位；关闭 `auto_team_rewards` 时个人路径仅每日签到。与小队路径共用资格预检与复查，积分以本人凭证的 522121 为准，同次调度同一游戏小队共用读数。`claims[day][owner][slot]` 保存任务及奖励结果；面板领取复用所有者锁和领取时刻占位。个人不发状态卡片或签到催促；成功奖励回执仅在失败提醒开启且处于个人提醒时段时投递。

### 晚间兜底领取（#46）

- `fallback_claim_time` 默认 `23:30`（北京时间），在管理页「定时」的独立「兜底领取」卡片修改并即时重排；空字符串关闭。该卡片单独说明领取范围（比常规自动签到多出已确认超核成员的专属奖励），不与「自动签到」共用说明。沿用 `parse_hhmm` 规范化，拒绝晚于 `23:45`，以及不早于已启用的 `month_end_reset_time` 的值；反向修改月末时刻同样校验。老实例若已把解散设到 `23:30` 及以前，首次升级默认关闭兜底，不改原解散安排，也不阻止插件启动。
- 独立 `fallback_claim` 调度器沿用凭证路由：只处理已绑定群的小队或合格独立成员，每人每天用固定 `claims[day][owner][fallback]` 占位一次，改时间、重载及并发不会重放。白天领取逻辑不变；兜底均包含每日签到与消费签到，成行礼与档位受 `auto_team_rewards` 控制；缺流程编号只跳过缺项，不影响其他任务。
- 统一复用 `claim_one_owner` 的本人角色核对、资格预检、写请求分类、1 秒间隔及剩余次数复查；小队还写回官方签到观察。已领流程按本人资格跳过，已明确无资格的业务结果以 `ineligible_flows[day][owner]` 按流程缓存供兜底跳过，次日失效。累登/累充等组合任务可能部分成功，不能凭汇总 `claimed` 跳过整类，必须逐档预检。
- 专属奖励只对 `supercore` 且本人已开启、当日已到点的任务补领；不探测未知身份，不绕过本人关闭项。兜底不调用通知入口、不生成小队代领回执，个人兜底结果不在提醒时刻补发；凭证失效仍记账，留待下个常规领取时刻按原规则提醒。
- 每次领取写请求前（包括间隔等待后）检查日期与月末重置边界，避免跨日或解散后继续领取。`last_fallback_claims()` 独立返回本期最近兜底结果：管理页可展开各项明细，个人状态文字和小队状态卡片注释均带日期，次日不覆盖今日结果；跨月随本期台账清空。
- 自动回归见 `tests/test_fallback_claims.py`；线上部署与配置读写测试不代替真实成员 21:00 后登录、次日确认补领的跨夜验收。

### 2. 今日签到状态与积分基准

服务器小队每天 `00:00` 用一份可用凭证读取小队积分流程记录当天积分基准（无当天基准时回退到前一天最后一次读数，并标注「基准可能偏早」）。每名队员的今日签到状态按以下优先级确定：

1. **官方记录**：有本人可用凭证且当日本人资格查询成功时，按每日签到积分剩余次数判定（`0` 为已签，正数为未签），标注 `官方记录`。
2. **本人或管理员确认**：无本人可用凭证（或当日本人查询未成功）时，队员当天发送 `超核 已签`、回复提醒消息 `已签`，或管理员在管理页点击「今日已签」，记为当天已签（标注 `本人确认` 或 `管理员确认`，可撤销，次日失效，不改变积分、不计入月度已核实签到天数）。
3. **积分推算**：按当日最新个人积分相对基准的增量 `Δ` 推算（接受 `0`、`1`、`2`、`3`：`1` 或 `3` 为已签，`0` 或 `2` 为未签，其中 `Δ=2` 表示当天只领到消费签到而未领每日签到），标注 `积分推算`。
4. **未知**：无法判定时显示 `未知` 并附原因（`查询失败` / `凭证失效` / `今日未同步` / `今日无基准` / `积分异常`，其中 `Δ` 为负数、大于 `3` 或同日积分回落均判为 `积分异常`）。

### 3. 提醒与免打扰规则

- **签到与领奖提醒**：每次提醒只 @ 本群内已对应、未退出提醒、订阅了本群且状态为未签的队员。全员已签时发送一次完成样式的状态卡片，当天后续时刻不再提醒（新出现的凭证失效除外）。小队每跨过一个积分档位发送一张恭喜卡片；达到小队奖励目标（默认 100 分）后停止签到提醒，但仍有可领未领的小队奖励或代领回执时照常发送领奖提示。
- **个人提醒时段与工作时间免打扰**：队员可通过 `超核 提醒时段`、`超核 工作时间免打扰` 或由管理员在管理页「通知 → 按成员」设置可被 @ 的范围（保存在 `users.json`，跨月保留）。工作日基于随包内置的 `core/holidays/`（[NateScarlet/holiday-cn](https://github.com/NateScarlet/holiday-cn)，MIT）判定，工作时间固定为 `08:00–18:00`。时段外不 @ 签到提醒、未登录提醒、领奖提示与个人失败提醒（未 @ 出去的领奖提示与个人失败提醒在进入可提醒时段后补发），状态卡片照常发送；凭证失效（`7001`）始终 @ 一次，不受时段限制。时段按「平台 + QQ」保存一份，对所有订阅群共用——**没有**按群独立的时段；按群能控制的是「在哪些群 @ 他」（`notify_groups`）。
- **队员自选通知群（#25）**：订阅按「平台 + QQ」存在 `users.json` 的 `notify_groups`（`null` = 从未设置、按默认值计算；`[]` = 显式不订阅任何群）与 `notify_card`。默认值是「仍在登记群提醒队列里 → 只订阅登记群，否则一个都不订阅」。登记群发完整提醒但只 @ 订阅者；其他已绑定群按「群 + 小队 + 时刻」合并成一条文字提醒，订阅者有人开启通知卡片时附卡片。领奖提示与代领回执共用 `reward_notices_sent`／`auto_claimed_sent` 台账，同一条提示对同一个人一天只 @ 一次。订阅群发送失败只跳过并写日志，不改发别处。实现在 `core/notify.py`（纯函数）与 `main.py` 的 `_send_subscription_reminders`。
- **通知开关（#40）**：`settings.json` 的 `notify_all_done` 与 `notify_rewards`（默认均为 `true`）只影响投递，不影响领取与去重台账——被关掉的提示不记账，重新打开后当天仍可补发。`_send_team_reminder` 与 `_send_subscription_reminders` 在入口读取这两个键，登记群与副群语义一致。管理页「通知」页签通过 `GET panel/notifications` 读取「按群」与「按成员」两种视图的数据；个人开关的分类元数据在 `core/notify.py` 的 `NOTIFY_PERSON_GROUPS`。`POST panel/notification-queue` 一个接口覆盖两种写入：`target=team` 改提醒队列（`state.json` 的 `members` / `opted_out`），`target=group` 改通知群订阅（`users.json` 的 `notify_groups`），后者未显式设置时先按 `default_groups` 展开再增删。个人提醒设置（时段、免打扰、通知群、失败提醒）只在「通知」页签维护：队员卡片与凭证页都不再提供入口，写入统一走 `POST panel/user-settings`；原 `POST teams/<team_id>/member-settings` 已删除，避免出现第二个写入口。
- **群级签到提醒开关（#41）**：`settings.json` 的 `muted_checkin_groups`（每项 `{platform_id, group_id}`，默认 `[]` = 全部开启，只记录被关闭的群，老数据无需迁移）。`validate_settings` 会丢掉已解绑群的条目，所以 `unbind_group` 之后不会留脏数据，也不需要额外清理。`_send_team_reminder`（登记群）与 `_send_subscription_reminders`（副群）在入口调用 `store.checkin_muted()`：命中时只停 @ 未签队员、状态卡片与档位恭喜，领奖催促、代领回执、凭证失效提示照常发送，因此**不能**直接 `return`——要按「还剩什么可发」重算 `send_group_a` / `include_card`。自动领取与提醒时刻推算完全不读这个键。写入走独立的 `POST panel/group-checkin`（`{platform_id, group_id, muted}`），不复用 `notification-queue`：那里必须先有 `qq`，而群级开关与人无关。`GET panel/notifications` 每群返回 `checkin_muted`，顶层 `muted_checkin_groups` 带群名，供定时页红字提示复用（前端经 `state.checkinMutedGroups` 传递，`renderCheckinMutedNote` 只负责渲染）。
- **群投递模式标签（#41）**：`full_delivery` 只表示「本群有没有小队登记」，不等于「会不会发」——副群还要有人订阅才有投递，所以界面上不再用它当状态文案。群卡片右上角只渲染绿色「完整模式」或橙色「简易模式」两个标签（`deliveryBadge`，元数据在 `NOTIFY_MODE_META`），细节放进问号按钮的悬浮框。悬浮框靠 CSS 的 `:hover` / `:focus-visible` 展开（`.notify-mode-tip` 绝对定位 + `z-index: 60`），**不要**在 `document` 上加 click/keydown 监听：`test_claim_task_picker_*` 按 `document.addEventListener("click", async` 这类文本切分 `app.js`，新增同名监听会截走它的切片起点。祖先链（`.notify-mode` / `.notify-group-flags` / `.notify-group-head` / `.notify-block`）都不能设 `overflow: hidden`，否则悬浮框会被裁掉。
- **按群视图的成员校验（#43）**：`panel_notifications` 先用 `_group_member_ids()` 为每个已绑定群读一次 `get_group_member_list`，群视图只列「同一 `platform_id` + 该群真实成员」的人。以前只跳过 `settings-only`，于是 A 群的人会出现在 B 群的列表里并显示「会被 @」，还能把这条订阅存下来——投递侧本来就会按真实名单过滤，所以不会乱 @ 人，但面板显示与 `users.json` 都和事实不符。名单读不到时**不能**当成空群也不能当成「谁都在」：该群 `members_known=false`、成员列表留空，页面显示「群成员名单读取失败」。写入侧由 `_group_membership_error()` 兜底，但只拦**新增**的订阅：`_toggle_notify_group` 仅在 `join` 时校验（`leave` 必须放行，否则人退群后那条订阅永远清不掉），`_apply_panel_user_settings` 只校验不在 `existing` 里的群（否则残留的旧订阅会让整份设置连同时段、免打扰一起改不动）。名单读不到时放行并记 `panel_notify_group_membership_unknown` 日志——拒绝会让 OneBot 故障期间完全没法调整设置。老数据里的失效订阅不改写，由 `stale_subscribers` 交给页面提示。

---

## 数据文件与目录结构

插件运行时数据保存在 `data/plugin_data/astrbot_plugin_star_resonance_supercore_checkin/`：

| 文件 | 用途 | 跨月行为 |
| --- | --- | --- |
| `settings.json` | 群绑定列表、活动页地址与解析出的流程编号、提醒与领取时刻、扫码开关、主题设置、通知开关（`notify_all_done` / `notify_rewards`） | 绑定与常规设置保留；月末定时清空活动地址与流程编号 |
| `state.json` | 小队登记记录、每日签到状态、积分基准、领取台账与通知去重记录 | 跨月自动清空 |
| `users.json` | 按「平台 + QQ」划分的个人设置（`failure_notify`、`reminder_windows`、`workday_dnd`、`notify_groups`、`notify_card`） | 跨月保留 |
| `credentials.enc` / `credentials.key` | Fernet 加密的凭证记录（含本人角色、昵称、头像）与独立密钥，POSIX 权限 `0600` | 跨月保留 |

静态资源与图标：

- 仓库根目录 `logo.png`（256×256）、管理页 `pages/manage/logo.png`（96×96）与 `pages/manage/favicon.png`（32×32）随安装包分发；矢量与高分辨率源文件保存在 `docs/logo.svg` 与 `docs/logo-source.png`（不打入安装包）。
- 官方奖品缩略图保存在 `pages/manage/rewards/`，来源摘要与裁切坐标记录在 `core/rewards.py`。
