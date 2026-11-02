# 超核活动接口调查记录

- 调查日期：2026-11-02
- 活动：星痕共鸣“超核定制-福利全开”，活动编号（`actId`）31015
- 证据：活动页前端脚本 `app.784d9e7d.js`、`chunk-vendors.dfac3b41.js`，以及一名已登录队员（QQ 登录）浏览器导出的请求和用该凭证发起的只读重放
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
- 查询类流程的 `role` 为空对象即可。

## 2. 返回格式与错误码

外层 `ret=0` 表示网关成功，`data` 是业务结果（通常有自己的 `ret`）。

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
- 页面的错误码白名单把 40006、40004、40005、9001、300011（无角色）、42001（不在白名单）、300015、300020、-3001 视为“正常业务结果”（前端 `retCodeHandler`），领取成功与“未登录游戏”大概率落在其中，待实测。

## 6. 凭证类型

`T-ACCESS-TOKEN` 是 QQ 互联为应用 `101813972` 签发的 OAuth access_token：用它调用 `https://graph.qq.com/oauth2.0/me?fmt=json` 返回 `client_id=101813972`，`openid` 与 `T-OPENID` 相同。QQ 互联文档写明 access_token 默认有效期 60 天（<https://wiki.connect.qq.com/使用authorization_code获取access_token>）。

## 7. 已确认与未确认事项

已确认：

- QQ 登录队员的 `uid` 是 QQ 号。
- `points` 顺序与 `team_mates` 一致。
- 不需要逐人查询领取资格：522121 已给出每人积分。
- 522114 当天已领取返回 `40006`。

未确认：

- 522114 的领取成功、当天未登录游戏、无活动资格三种返回。
- 本活动平台是否在 QQ 互联 60 天之外另有会话有效期；微信登录队员的凭证格式。
