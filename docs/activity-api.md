# 超核活动接口调查记录

- 调查日期：2026-11-02（接口重放）、2026-11-03（扫码登录）
- 活动：星痕共鸣“超核定制-福利全开”，活动编号（`actId`）31015
- 证据：活动页前端脚本 `app.784d9e7d.js`、`chunk-vendors.dfac3b41.js`，以及一名已登录队员（QQ 登录）浏览器导出的请求和用该凭证发起的只读重放
- 扫码证据：本活动实际加载的登录配置、QQ 登录页脚本，以及两个独立的单进程纯 HTTP 扫码会话；详见第 8 节
- 本文不含任何 token、openid、QQ 号或队员昵称；示例值均为占位符

---

## 1. 请求格式

所有业务操作都是同一个入口，用 `flowId` 区分：

```text
POST https://bgw.xinyue.qq.com/amp2.WPESrv/WPEIndex?flowId=<flowId>&actId=31015
Content-Type: application/json
```

鉴权只需要四个请求头，来自网页登录后写入的 cookie（`openid`、`appid`、`access_token`、`acctype`）；重放时不带 Cookie 头也能成功：

| 请求头 | 值 |
|---|---|
| `T-OPENID` | 登录账号的 openid |
| `T-APPID` | QQ 登录为 `101813972` |
| `T-ACCESS-TOKEN` | 登录得到的 access_token |
| `T-ACCOUNT-TYPE` | QQ 登录为 `qc` |

浏览器还会发送 `T-MODE: true`、`T-ACT-ENV: production`、`T-DEVICE-TYPE`、`X-Request-Source: ceiba`、`Origin`、`Referer` 等头，重放时保留了这些头，未单独验证能否省略。

请求体：

```json
{
  "biz_id": "supercore",
  "act_id": 31015,
  "flow_id": 522121,
  "role": {"partition_name": "", "partition_id": 0, "role_name": "", "role_id": "", "game_open_id": "", "game_app_id": "", "device": "", "area_id": 0, "plat_id": 0},
  "gid": "1488",
  "data": "{\"ceiba_plat_id\":\"ios\",\"gid\":\"1488\",\"c_bind_club_id\":\"\",\"user_attach\":\"{...昵称与头像...}\",\"c_frontend_context\":\"{\\\"via\\\":\\\"\\\",\\\"via_source\\\":\\\"C31015\\\"}\",\"cExtData\":{}}"
}
```

- `data` 是 JSON 字符串。`cExtData` 为空对象，没有签名或风控参数。
- 历史只读重放中的 `522109/522121/521971` 曾使用空 `role` 和 `user_attach="{}"`。当前插件只对小队信息与小队积分保留空角色；个人资格 `521971` 和每日领取 `522114` 使用下述 `522109` 本人项映射，不调用 `GetBindRole`。
- 角色字段：`game_open_id ← gameOpenid`、`game_app_id ← gameGopenid`、`area_id ← areaId`、`plat_id ← platId`、`partition_id ← partitionId`、`partition_name ← partitionName`、`role_id ← roleId`、`role_name ← roleName`；Base64 字符串原样传递。`device` 优先取本人项，缺失时 `platId=1 → android`、`platId=0 → ios`；`flag` 取本人项，缺省为 `0`。
- `521971/522114` 的 `user_attach` 使用本人项 `name` 作为 `nickName`，原始 `avatar` 同时填入 `avatar/avatarUrl`；`ceiba_plat_id` 沿用样例固定为 `ios`，与角色 `device` 分开处理。`522114` 的 `via_source=""`，其余白名单流程为 `C31015`。上述映射来自用户提供的其他签到/领取请求样例，不代表本次已做真实领取调用。

## 2. 返回格式与错误码

外层 `ret=0` 表示网关成功，`data` 是业务结果（通常有自己的 `ret`）。原始 HTTP 响应中的 `data` 可能是 JSON 字符串，活动 SDK 会先解析它；不要把 SDK 返回对象与原始响应混为一谈。522109 还需继续读取解析后业务对象的 `data.team_mates`，见第 8.4 节。

| 情况 | 返回 |
|---|---|
| 成功 | `{"ret": 0, "msg": "", "data": {...}}` |
| token 无效或过期 | `{"ret": 7001, "msg": "login status verification failed: access token is illegal", "data": {}}` |

领取类流程的成功、当天已领取、未登录游戏等返回码尚未取得，见第 5 节。

## 3. 只读流程

以下流程用登录凭证调用不会产生领取、组队等副作用。

### 3.1 小队信息：522109

返回登录者所在小队及全部队员：

```json
{
  "exist": 1, "limit_mate": 5, "current_mate": 5,
  "team_id": 0, "team_name": "<队长昵称>", "confirm": 1, "join_time": "2026-11-02 08:36:08",
  "team_mates": [
    {
      "Member_id": 0, "leader": 1, "self": 0,
      "name": "<平台昵称>", "avatar": "<头像 URL>",
      "roleName": "<base64 的 角色名#角色ID>", "roleId": "<角色ID>",
      "uid": "<见下>", "gameOpenid": "<...>", "gameGopenid": "<...>",
      "areaId": 1001, "partitionId": 1001, "partitionName": "<base64 区服名>", "platId": 1,
      "ext": "", "created_at": "2026-11-02T07:36:15+08:00"
    }
  ]
}
```

- `leader=1` 是队长，`self=1` 是凭证所属队员。
- `uid`：QQ 登录的队员为 9–10 位数字，即该队员的 QQ 号（凭证所属队员确认其 `uid` 与本人 QQ 一致）；微信登录的队员为 28 位字符串，不是 QQ 号。
- `created_at` 是该队员入队时间，最早一条可作为小队成行时间。

### 3.2 小队积分：522121

```json
{"ret": 0, "status": 0, "maxPoint": 1, "minPoint": 0, "avgPoint": 0.4, "points": "1,0,0,1,0", "totalPoint": 2, "errCode": 0}
```

- `points` 是逗号分隔的每名队员累计积分，`totalPoint` 是小队总积分。
- `points` 的顺序与 `team_mates` 一致：样本中第 1 项（队长）和第 4 项（`self=1`）为 1，两人当天都已签到，其余三人为 0。
- 每人每天积分只来自签到（1 分）和消费满 10 元（2 分），所以某队员当天的积分增量 `Δ` 可以唯一分解：`Δ` 为奇数表示已签到，`Δ ≥ 2` 表示已领消费积分。需要每天开始时的积分快照作为基准。

### 3.3 本人领取资格：521971

页面初始化时调用，返回登录者在每个领取流程上的剩余次数：

```json
{"ret": 0, "holdList": {"522114": {"giftQualified": 1, "remain": 0, "total": 1, "...": 0}, "522115": {"remain": 1, "total": 1}}}
```

- `remain=0` 表示该流程本周期已领取。样本中 522114（每日登录积分）为 0，与当天已签到一致。
- `remain` 只反映是否已领，不反映是否满足条件：小队总积分只有 2 分时，10 分档礼包 522116 的 `remain` 仍为 1。
- 只能查询凭证所属队员本人。

### 3.4 其他

| flowId | 用途 | 样本返回 |
|---|---|---|
| 522122 | 组队规则 | `member_count=5`、`leave_mode=allow`、`confirm_mode=manual`、`max_team_count=1` 等 |
| 522010 | 页面上的一个剩余量显示 | `{"ret": 0, "value": 0}` |

## 4. 有副作用的流程（调查中除第 5 节外未调用）

| flowId | 用途 |
|---|---|
| 522114 | 每日登录游戏 · 领取积分*1 |
| 522115 | 每日消费10元及以上 · 领取积分*2 |
| 522116–522120 | 小队 10/50/100/200/300 分档礼包 |
| 522106 / 522107 / 522108 / 522112 | 创建队伍 / 加入队伍 / 确认 / 退出队伍 |
| 522111 | 获取邀请码（可能生成新邀请码，未调用） |

## 5. 领取流程 522114 的返回

2026-11-02 当天已签到后，对 522114 直接发送一次请求（页面按钮已置灰，后端仍接受请求）：

```json
{"ret": 0, "msg": "很抱歉，领取次数已用完", "data": {"ret": 40006, "msg": "很抱歉，领取次数已用完"}}
```

- 当天已领取：`data.ret = 40006`。请求前后 521971 中 522114 的 `remain` 均为 0，积分不变，没有副作用。
- 页面的错误码白名单把 40006、40004、40005、9001、300011（无角色）、42001（不在白名单）、300015、300020、-3001 视为“正常业务结果”（前端 `retCodeHandler`）。除已有证据的 40006 和 300011 外，当前实现只把其余白名单码保守归为资格类或失败，不编造具体语义。
- 当前实现对领取成功或 40006 均再查一次 `521971`，确认 `522114.remain=0` 才记为已领取。成功响应但仍待领记为未确认，复查失败记为失败；查询中 `giftQualified` 明确为假时不调用领取，暂以“未登录游戏”提示，实际语义仍需真实接口验收。

### 5.1 领取请求必须携带角色

2026-11-03 与 2026-11-04 各经授权对本人账号发送一次 522114，结果如下（只记录返回码与读回，不保存原始响应、角色 ID 或凭证）：

| 请求 | 返回 | 读回 |
|---|---|---|
| 不带角色信息，未设置 `carryRoleFlag` | 外层 `50003`，业务层 `-1` | 521971 剩余次数仍为 1，积分不变 |
| 带已绑定角色（`roleId`、`partitionId`、`gameOpenid`），`carryRoleFlag:true`，`gameId=1488` | 外层与业务层均为 `0` | 同日 521971 剩余次数 1→0，本人积分 +1，小队积分 +1 |

- 历史活动页曾依次调用 `bgw.xinyue.qq.com/amp2.RoleSrv/` 下的 `PullGameInfo`、`GetRecentRoleList`、`GetAreaChannelList`、`BindRole`；522110 是邀请信息查询，不是角色绑定。当前实现不调用 `GetBindRole`，按用户确认的 `522109` 唯一本人项映射完整角色。
- 成功请求在已登录的浏览器中通过活动 SDK 直接发出，没有点击领取按钮，也没有重新绑定角色。用插件保存的凭证脱离浏览器发送、角色信息从哪个接口取得，均未验证。插件当前角色映射和完整参数仅通过虚构 HTTP 响应测试，未宣称上述历史浏览器实测已覆盖当前实现。
- `50003` 的含义只由这一组对照推断为“缺少角色”，未独立确认。

## 6. 凭证类型

`T-ACCESS-TOKEN` 是 QQ 互联为应用 `101813972` 签发的 OAuth access_token：用它调用 `https://graph.qq.com/oauth2.0/me?fmt=json` 返回 `client_id=101813972`，`openid` 与 `T-OPENID` 相同。QQ 互联文档写明 access_token 默认有效期 60 天（<https://wiki.connect.qq.com/使用authorization_code获取access_token>）。

## 7. 已确认与未确认事项

已确认：

- QQ 登录队员的 `uid` 是 QQ 号。
- `points` 顺序与 `team_mates` 一致。
- 每人累计积分由 522121 一次给出；当天是否已签到需要用本人凭证查询 521971 的剩余次数。
- 522114 当天已领取返回 `40006`；不带角色返回 `50003`；带已绑定角色且 `carryRoleFlag:true` 时成功，返回 `0`（见 5.1）。

未确认：

- 522114 的“当天未登录游戏”“无活动资格”两种返回：需要账号处于对应状态，无法主动构造，留待自然出现时记录。
- 用插件保存的凭证脱离浏览器发送 522114 是否可行，以及角色信息的取得方式（#4）。
- 本活动平台是否在 QQ 互联 60 天之外另有会话有效期。已观察事实：用户扫码后在手机登录活动页，插件凭证随即返回 `7001`（同一 QQ 在其他设备或浏览器登录活动页会让插件凭证失效）；未做受控复现。
- 微信登录队员的凭证格式。

## 8. 扫码登录

### 8.1 结论与取证边界

**结论：有条件可行。** 2026-11-03 用本人 QQ 完成两次独立的纯 HTTP 扫码登录，均换到应用 `101813972` 的活动凭证，并成功调用 522109、522121；第二次同时确认唯一的 `self=1` 队员 `uid` 等于扫码账号。

条件是使用本活动登记的 OAuth 回调地址、保持每次扫码独立的内存会话，并能通过 QQ 登录及授权检查。登录前端使用非公开协议，不能保证其他账号、其他活动或后续版本仍可直接复用。协议失效时保留管理面板粘贴凭证作为替代，不绕过验证码、设备验证或风控。

取证与实测分开：

- 活动页及其脚本在普通 HTTP 客户端中返回 EdgeOne HTTP 567。经授权，仅连接真实 Edge 中已经打开的活动页，从已加载脚本取得公开配置；未导出浏览器 Cookie、存储或 HAR。
- 两次探测均从空 CookieJar 开始，不使用 Edge 或本机 QQ 的已有登录态。二维码获取、手机确认后的跳转、OAuth 兑换及活动查询均在各自同一个 Python 进程内完成。
- 本节探测只调用登录相关接口、522109、522121，没有调用领取、组队、退队、地址类流程，包括 522114；第 5 节是前一日的独立调查记录。
- 临时 Cookie、授权码、token、openid 只在内存中处理；二维码 PNG 临时保存。两次进程结束时均清空 CookieJar 并删除 PNG。

### 8.2 请求与关键参数

#### A. OAuth 授权入口：取得真实登录组件配置

```text
GET https://graph.qq.com/oauth2.0/authorize
```

| 参数 | 本活动取值或规则 |
|---|---|
| `response_type` | `code` |
| `client_id` | `101813972` |
| `redirect_uri` | 下述本活动回调地址及查询参数，作为一个整体 URL 编码 |
| `state` | 每次会话独立随机值，收到授权回调后必须校验 |

活动 `SUPERCORE` 配置中的 `QC_REDIRECT_URI` 是：

```text
https://supercore.qq.com/comm-htdocs/login/qc_redirect.html
```

授权页使用的完整回调还带有：

```text
parent_domain=https://act.supercore.qq.com
isMiloSDK=1
isPc=1
```

响应先重定向到 `/oauth2.0/show`，随后返回授权页 HTML，显示应用“腾讯游戏超核玩家”。HTML 的 `Q.ptlogin2` 构造 `xlogin` 地址；本次由实际返回内容提取参数，而不是将活动 appid 当作登录组件 appid。

实现解析时须保留变量的作用域和赋值顺序：页面可先把登录跳转地址放入变量，再用该变量组装 `xlogin` URL 并赋回原变量；这不是配置冲突。应用参数还可能通过 `Q.getParameter("client_id")` 从本次 `/show` 响应 URL 读取，再以 `+=` 追加。只解释这些已识别的数据表达式，不执行页面 JavaScript；来源缺失、重复或应用 ID 不符时拒绝继续。

#### B. 登录组件初始化

```text
GET https://xui.ptlogin2.qq.com/cgi-bin/xlogin
```

| 参数 | 本次取值 |
|---|---|
| `appid` | `716027609`，登录组件 ID，不是活动应用 ID |
| `daid` | `383` |
| `pt_3rd_aid` | `101813972` |
| `s_url` | `https://graph.qq.com/oauth2.0/login_jump` |
| `style` | 授权页请求为 `33`，本次 `xlogin` 返回配置为 `40`；轮询使用返回值 |
| `target` | 请求为 `self`，返回配置的跳转目标为 `0` |
| 其他展示参数 | `login_text=登录`、`hide_title_bar=1`、`hide_border=1`、`theme=2`、空 `verify_theme`、页面生成的 `pt_feedback_link` |

请求使用桌面浏览器 User-Agent，`Referer` 为授权页；后续登录请求共用内存 CookieJar。响应 HTML 提供 `appid`、`daid`、`pt_3rd_aid`、`lang`、`style`、`s_url` 和 `ptui_version`。`login_sig` 为空时，登录脚本从 `pt_login_sig` Cookie 读取它。

本次版本快照为 `ptui_version=26100915`、登录 JS 构建版本 `3ea7b82c`。这些版本值和签名应随登录页重新获取，不作为长期固定常量。

登录 JS 可能由内联加载器拼接“带构建版本的 `/ptlogin/js/` 目录 + `c_login_2.js`”，不一定直接出现在 `<script src>` 中。构建版本须从本次响应中的受限 CDN 路径提取；多个不同版本或路径无法识别时停止，不能退回历史版本。

#### C. 获取二维码

```text
GET https://xui.ptlogin2.qq.com/ssl/ptqrshow
```

参数为 `appid`、`daid`、`pt_3rd_aid`、`u1`，以及 `e=2`、`l=M`、`s=3`、`d=72`、`v=4`、变化的 `t`；`u1` 使用上一步的 `s_url`，`Referer` 使用 `xlogin` 地址。

返回 PNG，同时设置 `qrsig` Cookie。本次 PNG 为 111×111；保存图片不等于保存 Cookie，不能把 `qrsig` 写进文件名、日志或消息。

当前登录 JS 在 `qq.com` 域下使用 `xlogin` 同主机的 `/ssl/ptqrshow`、`/ssl/ptqrlogin` 代理路径。本次实测的是这些路径，不将旧示例中的 `ssl.ptlogin2.qq.com/ptqrshow` 或 `ptlogin2.qq.com/ptqrlogin` 记作已验证入口。

#### D. 轮询扫码状态

```text
GET https://xui.ptlogin2.qq.com/ssl/ptqrlogin
```

保持同一个 CookieJar，带 `qrsig`，`Referer` 为 `xlogin`。关键参数：

- `u1`、`aid`、`daid`、`pt_3rd_aid`、`ptlang`、`pt_uistyle`：来自登录配置。
- `ptqrtoken`：对 `qrsig` 做 Hash33，初值为 0，逐字符执行 `h = 33 * h + 字符码`，结果为 `h & 0x7fffffff`。这是哈希，不是加密。
- `login_sig`：登录配置或 `pt_login_sig` Cookie 中的值。
- `ptredirect=0`、`h=1`、`t=1`、`g=1`、`from_ui=1`、`js_type=1`。
- `action=0-0-<当前毫秒时间>`、`js_ver=<ptui_version>`、`pt_js_version=<登录 JS 构建版本>`；本次 `o1vId` 为空。

响应是 `ptuiCB(...)`，前六项依次为状态码、扩展码、成功跳转 URL、跳转方式、状态文字、昵称。第 8.9 节所列官方登录 JS 将处理函数定义为七个参数，可另接收一个扩展参数；六项不能被误当作严格的总参数个数。插件接受六个或七个字符串字面量，仅使用前六项，丢弃第七项，不将其作为登录或身份凭据。缺项、多于七项、表达式参数及尾随脚本均拒绝。只解析，不执行返回的 JavaScript；不记录完整回调、昵称或成功跳转查询串。七参数分支依据官方处理函数及虚构 fixture 验证，不代表已捕获或保存真实用户的成功回调。

#### E. 成功跳转与 QQ 登录态

成功回调中的 URL 指向：

```text
GET https://ssl.ptlogin2.graph.qq.com/check_sig
  -> https://graph.qq.com/oauth2.0/login_jump
```

跳转 URL 含 `uin=<QQ>`、`ptsigx=<LOGIN_TICKET>` 和登录上下文参数，必须沿用服务端返回地址，不自行拼装票据。逐跳处理 `Set-Cookie`，保留 Cookie 的 domain/path/secure 约束，限制跳转主机和路径。

本次从成功 URL 的 `uin` 取得扫码账号，只在内存中使用；归一化身份 Cookie 的 `o` 前缀及前导零后，与该账号比对为真。

#### F. QQ 互联授权码与活动凭证兑换

```text
POST https://graph.qq.com/oauth2.0/authorize
Content-Type: application/x-www-form-urlencoded
```

表单沿用 A 中的 `response_type`、`client_id`、完整 `redirect_uri`、`state`，另带空 `scope`、空 `switch`、`from_ptlogin=1`、`src=1`、`update_auth=1`、`openapi=1010`、当前毫秒 `auth_time` 和会话随机 `ui`。

`g_tk` 对 `graph.qq.com` 登录态中的 `p_skey` 做 Hash33，**初值为 5381**，不要与 `ptqrtoken` 的初值混淆。此处携带登录 Cookie，`Origin` 为 `https://graph.qq.com`，`Referer` 为授权页。

本次响应为 302，`Location` 指向本活动登记的回调并携带 `code`、`state`。验证回调主机、路径及 `state` 后直接提取授权码，不必重新加载活动页面。随后调用：

```text
GET https://ams.game.qq.com/ams/userLoginSvr
```

| 参数 | 取值或规则 |
|---|---|
| `a` | `qcCodeToOpenId` |
| `qc_code` | `<AUTHORIZATION_CODE>` |
| `appid` | `101813972` |
| `redirect_uri` | 活动配置中的基础回调地址，不带 A 中追加的三个参数；这是本活动 SDK 的实际调用方式 |
| `callback` | 本次指定的 JSONP 回调名 |
| `_` | 当前毫秒时间 |

`Referer` 使用活动页。响应为 JSONP，字段包括 `iRet`、`sSerialNum`、`sMsg`、`openid`、`access_token`、`expires_in`；本次 `iRet` 是字符串 `"0"`，不能只接受整数 0。

接口还会将 JSONP 包在 `try { <callback>(<JSON>); } catch (<标识符>) {}` 中。该外层已用明确无效的虚构授权码对真实接口验证，HTTP 200 不代表兑换成功。解析器必须完整匹配本次回调名，只接受裸 JSONP 或这个空 `catch` 包装；`try` 中的额外语句、非空 `catch`、尾随脚本和重复 JSON 键均拒绝，不执行 JavaScript。去除语法包装后仍须校验 `iRet` 和凭证字段，不能将“包装可解析”当作业务成功。

`userLoginSvr` 同时承载其他登录动作，页面的 `checkLogin` 调用本身并不证明正在兑换凭证。本活动实际需要先取得 OAuth 授权码，再执行 `qcCodeToOpenId`。

取得结果后立即清空 QQ CookieJar，丢弃中间授权材料；四个活动请求头分别取 `openid`、配置的 `101813972`、`access_token`、配置的 `qc`。本次响应没有 `refresh_token`，未验证自动续期。

### 8.3 完整走通的脱敏证据

下表为第二次会话的实际结果。URL 去掉了查询参数值；状态、字段名和布尔值之外不保留账号数据。

| 请求 | HTTP | 返回结构或检查结果 |
|---|---|---|
| GET `https://graph.qq.com/oauth2.0/authorize` | 302 | 重定向至授权展示页 |
| GET `https://graph.qq.com/oauth2.0/show` | 200 | HTML；应用名称、权限项、登录组件构造代码 |
| GET `https://xui.ptlogin2.qq.com/cgi-bin/xlogin` | 200 | HTML；登录配置、版本、初始化 Cookie |
| GET `https://xui.ptlogin2.qq.com/ssl/ptqrshow` | 200 | PNG；`qrsig` |
| GET `https://xui.ptlogin2.qq.com/ssl/ptqrlogin` | 200 | `ptuiCB`；依次观察到 `66`、`67`、`0` |
| GET `https://ssl.ptlogin2.graph.qq.com/check_sig` | 302 | 登录 Cookie、下一跳；身份 Cookie 与扫码账号比对为 `true` |
| GET `https://graph.qq.com/oauth2.0/login_jump` | 200 | 登录跳转页 |
| POST `https://graph.qq.com/oauth2.0/authorize` | 302 | 回调 URL 含 `code`、`state`；状态绑定校验通过 |
| GET `https://ams.game.qq.com/ams/userLoginSvr` | 200 | `iRet="0"`；`sSerialNum`、`sMsg`、`openid`、`access_token`、`expires_in` |
| GET `https://graph.qq.com/oauth2.0/me` | 200 | `client_id`、`openid`；应用匹配及 openid 一致性均为 `true` |
| POST `https://bgw.xinyue.qq.com/amp2.WPESrv/WPEIndex`，522109 | 200 | 外层 `ret=0`，业务 `ret=0,status=0`；唯一本人项及 `uid` 比对均为 `true` |
| POST 同一入口，522121 | 200 | 外层 `ret=0`，业务 `ret=0,status=0,errCode=0`；积分字段结构符合第 3.2 节 |

`/oauth2.0/me` 使用 `access_token=<ACCESS_TOKEN>&fmt=json`。核对的目标是 `client_id=101813972`，不是登录组件的 appid；返回的 openid 还必须与兑换结果一致。

活动查询采用第 1 节请求格式，保留 `T-MODE: true`、`T-ACT-ENV: production`、`T-DEVICE-TYPE: pc`、`X-Request-Source: ceiba`、`Origin` 和 `Referer`。本次 `role={}`、`user_attach="{}"`、`cExtData={}`；未使用昵称或头像补齐查询请求，也未逐项试删其他请求头。

### 8.4 响应层级与账号核对

原始响应字段为 `ret`、`msg`、`data`、`serialId`，其中 `data` 为 JSON 字符串。设 `business = JSON.parse(response.data)`：

- 522109：`business` 含 `ret`、`msg`、`status`、`data` 及部分小队概要字段；完整成员列表在 **`business.data.team_mates`**，不是 `business.team_mates`。
- 小队对象含 `exist`、`limit_mate`、`current_mate`、`team_mates`、`team_name`、`confirm`、`team_id`、`join_time`。
- 成员字段包括 `Member_id`、`leader`、`name`、`avatar`、`self`、`roleName`、`uid`、`gameOpenid`、`gameGopenid`、区服和角色字段、`created_at`。
- 522121：积分字段直接位于 `business`，包括 `maxPoint`、`minPoint`、`avgPoint`、`points`、`totalPoint`、`errCode`。

首轮遗漏 522109 的内层 `data`，没有取得可用于身份比对的本人项；这不是账号不匹配的证据。修正后重新扫码，确认成员列表唯一、`self=1` 项唯一，且其 `uid` 与成功跳转取得的扫码账号相等。

用于 #6 的绑定校验还应把该 `uid` 与发起绑定的 QQ 比较。扫码账号与凭证本人一致，不等于发起人就是扫码人。无小队、找不到本人项、多本人项、字段类型异常或身份不符时，不应静默完成绑定。上述异常账号场景本次未实测。

### 8.5 二维码、轮询及 token 有效期

- 当前官方登录 JS 每 3 秒轮询一次，本次也使用 3 秒间隔。实现时使用串行请求，避免慢请求导致重叠。
- 一张未扫描的二维码在生成后约 **123 秒**收到 `65`，因此本次样本可按约 2 分钟估计；3 秒采样不能确定精确过期时刻，仍以服务器状态为准。
- JS 中 `qrlogin_timeout_time=600000` 是前端等待上限，**不是二维码有效期 10 分钟的证据**。二维码过期应清理旧会话并重新生成，不能继续轮询旧 `qrsig`。
- 两次成功会话均返回 `expires_in="5184000"`，即声明的有效期为 60 天，与 QQ 互联文档一致。
- **token 实际有效期未确认，已记录签发响应的观测时间供后续复测**：首次换取成功为 `2026-11-03T05:53:24Z`，补验为 `2026-11-03T05:59:02Z`。接口未返回精确签发时间；这些是客户端取得响应的时间，不是独立验证过的 `iat`。
- 本次仅验证换取后立即可用，未观察数日后的失效、撤销授权或活动平台额外会话期限。凭证未持久保存，后续有效期观察需另行安排获授权的持续会话，不能声称本次已保留可复测 token。

### 8.6 Cookie 名称、依赖及丢弃边界

下面是本次纯 HTTP 会话实际出现的完整名称清单，动态账号部分用占位符表示。所有这些 Cookie 在凭证兑换完成后均应丢弃，不进入插件凭证存储。

| Cookie 名称 | 本次作用及必要性证据 |
|---|---|
| `qrsig` | 二维码会话；轮询 Cookie 及 `ptqrtoken` 的输入，登录脚本直接依赖 |
| `pt_login_sig` | 用于补全 `login_sig`，登录脚本直接依赖 |
| `p_skey` | OAuth 授权 `g_tk` 的输入，授权脚本直接依赖；应按域选择，不能混用其他站点同名 Cookie |
| `p_uin` | 用于内存身份交叉核对；是否为授权请求本身必需，未单独验证 |
| `ETK`、`RK`、`airkey`、`p_skey_forbid`、`pt2gguin`、`pt4_token`、`pt_clientip`、`pt_guid_sig`、`pt_local_token`、`pt_login_type`、`pt_oauth_token`、`pt_recent_uins`、`pt_serverip`、`pt_user_id`、`ptcz`、`ptnick_<QQ>`、`ptui_identifier`、`superkey`、`supertoken`、`superuin`、`tgw_l7_route`、`uikey` | 标准 CookieJar 随跳转接收和按域发送；逐项是否必需未确认，不因名称像元数据就认定无敏感性 |

本次没有观察到名为 `skey` 的 Cookie，不将常见示例清单混入实测清单。上表“直接依赖”来自代码和成功请求，不代表做过逐项删除对照；没有执行扩大登录次数的 Cookie 消融实验。

除 Cookie 外，`login_sig`、`ptqrtoken`、`g_tk`、成功 URL 中的 `ptsigx`、OAuth `code`、原始回调、扫码账号及昵称也只应短暂留在内存。兑换后只保留业务所需的四项活动凭证和经校验的所有者关系，不保存整份 QQ 登录态。

### 8.7 失败特征与六个问题的回答

| 情况 | 本次证据与处理边界 |
|---|---|
| 活动静态资源被拦截 | 实际遇到 HTTP 567，页面为 EdgeOne 安全策略拦截；这是取源失败，不是 token 过期或扫码失败 |
| OAuth 回调错误 | 将通用 Milo 回调或活动页本身作为候选时，授权页 HTTP 200 但正文为 `redirect uri is illegal`、错误码 `100010`；必须使用本活动登记地址 |
| 未扫 / 已扫待确认 / 成功 | 实际观察到 `66` / `67` / `0`；HTTP 200 本身不代表登录成功 |
| 二维码过期 | 实际观察到 `65`，重新生成后可继续 |
| 用户拒绝、未知状态或异常回调格式 | 本次未遇到；社区实现将 `68` 作为拒绝。未知码、缺少成功 URL 或无法解析 `ptuiCB` 应停止，不执行返回脚本或推定成功 |
| 验证码、设备锁、登录风控拦截 | 本次 QQ 登录流程未遇到，具体返回特征未确认；静态页面的 EdgeOne 拦截不能替代这些场景的验证 |
| 凭证失效 | 本轮新凭证未遇到；原有调查已记录活动网关 `7001`，不能与 HTTP 状态码混为一谈 |

对应 Issue #5：

| 问题 | 答案 |
|---|---|
| 1. 能否纯 HTTP 完成全部阶段，参数及 Cookie 是什么？ | 能，本次两次完成；实际链路含 OAuth 授权码步骤，参数见 8.2，Cookie 依赖边界见 8.6 |
| 2. 是否为同类活动 token，两个查询是否成功？ | 是，`/me` 核对目标应用和 openid 均通过，两个流程均成功，见 8.3 |
| 3. 能否核对扫码人？ | 本次可以，补验的唯一 `self=1` 队员 `uid` 等于扫码账号；解析层级及绑定发起人校验见 8.4 |
| 4. 二维码寿命、轮询和 token 寿命？ | 约 2 分钟样本、3 秒轮询；token 声明 60 天，实际长期有效期未确认，观测时间见 8.5 |
| 5. 哪些属于中间登录态、哪些必须丢弃？ | 本次完整名称及已知依赖见 8.6；兑换后全部丢弃，未确认的 Cookie 必要性不作猜测 |
| 6. 有哪些失败情况？ | 已观察到静态取源拦截、非法回调及二维码过期；验证码、设备锁、登录风控和异常回调本次未遇到，不保证其他账号不会遇到 |

### 8.8 对 #6 实现的影响及取证限制

- 使用“等待扫码 → 已扫待确认 → 登录跳转 → 授权码兑换 → 应用核对 → 所有者核对”的状态区分；扫码回调 `0` 不能直接当作凭证绑定成功。
- 活动 appid、回调地址和登录组件 appid 是不同配置项。动态版本、签名、二维码会话不得跨用户共享；成功跳转和 OAuth 回调均应限制目标，并校验 `state`。
- 本次示例保留了常规请求头和完整 CookieJar，未证明最小请求头或最小登录 Cookie 集合。失败时区分网络/HTTP、扫码状态、授权、兑换、活动业务和身份错误，不用一次重试掩盖所有失败。
- 二维码只用于短期授权，不作为截图或长期调试附件留存；日志只允许状态、固定字段名和布尔核对结果，不能记录完整 URL 查询串、异常中的请求头、原始响应或 HAR。
- QQ 号用于程序对应群成员，同群成员之间不视为保密信息；需要保密的是 token、openid、Cookie 值和授权码等中间值。
- 两次探测服务均正常退出，二维码随退出删除；临时脚本仅用于本次调查，不作为插件实现交付。浏览器仅用于经授权的源码取证，已释放连接，没有关闭或修改已有活动标签页的登录态。

### 8.9 来源

- [本活动前端配置与登录实现](https://act.supercore.qq.com/supercore/act/ab0922188bc984de4a956f78c6bcd7ce4/js/chunk-vendors.dfac3b41.js)：从真实活动页已加载脚本取证，普通 HTTP 客户端当前被拦截。
- [QQ 登录组件当前构建](https://qq-web.cdn-go.cn/monorepo/3ea7b82c/ptlogin/js/c_login_2.js)：二维码地址、Hash33、轮询参数、3 秒间隔及前端等待上限。
- [QQ 授权页脚本](https://imgcache.qq.com/c/=/open/connect/widget/pc/login/pt_adapt.js,qlogin_v2.js)：`p_skey`、`g_tk` 和授权表单。
- [QQ 互联授权码与 token 文档](https://wiki.connect.qq.com/使用authorization_code获取access_token)、[OpenID 文档](https://wiki.connect.qq.com/获取用户openid_oauth2-0)：官方接口语义，不代替本活动实测。
- [三角洲社区实现](https://github.com/XiuYanX/astrbot_plugin_deltaforce_loot_broadcast/blob/main/api/game_api.py)：提供链路检索线索，应用及回调不同，没有直接复用其参数或执行其代码。
