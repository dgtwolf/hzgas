# hzgas — 杭州燃气集团 Home Assistant 集成

Home Assistant 自定义集成：按燃气户号查询杭州市燃气集团下属 6 家区域公司的燃气表读数、账单、欠费、余额、气价与每日用气量。所有接口均免登录，仅凭户号和表号查询。

## 支持的燃气公司

| key | 公司 | 域名 | orgId |
| --- | --- | --- | --- |
| `ht` | 杭天 | `https://ht-service.hzgas.cn` | 9901 |
| `qj` | 钱江 | `https://qj-service.hzgas.cn` | 9902 |
| `xg` | 星港 | `https://xg-service.hzgas.cn` | 9903 |
| `tl` | 桐庐 | `https://tl-service.hzgas.cn` | 9904 |
| `ca` | 淳安 | `https://ca-service.hzgas.cn` | 9905 |
| `hl` | 临安 | `https://hl.hzgas.cn` | 9906 |

各公司共用同一套后端，仅子域名与 `orgId` 不同。

## 安装

1. 将本目录复制为 Home Assistant 配置目录下的 `custom_components/hzgas/`（该目录内应直接看到 `manifest.json`）。
2. 重启 Home Assistant。
3. 进入「设置 → 设备与服务 → 添加集成」，搜索「杭州燃气集团」。

## 配置

添加集成时需要填写：

- **燃气公司**：6 家区域公司任选其一，`orgId` 自动带出；
- **燃气户号**：账单或官网可查，注意不是表具号；
- **更新间隔**：1–168 小时，默认 24 小时。

添加后会立即按所选公司校验户号。之后可在集成「选项」里切换公司或调整间隔，保存后自动重载并按新公司重新拉取。数据按固定间隔轮询（间隔以上次刷新为起点，非固定钟点）。

## 实体

一个户号对应一个设备（燃气表），下挂 7 个只读传感器：

| 实体 | 说明 | 单位 |
| --- | --- | --- |
| 燃气表读数 | 最新已缴账单的本次读数，无账单时回退到表具当前读数 | m³ |
| 本期用气量 | 最新已缴账单的用气量 `billingQty` | m³ |
| 本期账单金额 | 最新已缴账单的应缴金额 `payableAmt` | 元 |
| 欠费金额 | 未缴状态（11/41）账单的金额与滞纳金合计 | 元 |
| 账户余额 | 用户信息中的 `balance` | 元 |
| 当前气价 | 按阶梯余量判定当前档位，取最新账单对应 `unitPriceN` | 元/m³ |
| 每日用气量 | 最近一日用气量，属性包含近 30 天逐日明细 | m³ |

说明：

- 账单只取当前在用表（按 `meterNo` 过滤），避免换表后读数跨表跳变。
- 每日用气只保留能解析出日期的记录，按日期倒序去重；逐日记录含 `date` / `usage` / `reading` / `meterNo` / `status`，`status` 取值 `ok`、`zero_usage`、`no_reading`、`invalid`。
- 每日用气优先查询智能表（跳过 `meterType=11` 的非智能表）。
- 账单或每日用气请求失败时保留上一轮数据，不会清空已有历史；用户信息失败则整轮刷新失败。

## 服务：`hzgas.query_daily_usage`

按指定日期或日期区间查询每日用气明细，结果通过服务响应返回。

```yaml
service: hzgas.query_daily_usage
target:
  entity_id: sensor.<你的每日用气量实体>
data:
  start_date: "2026-12-01"
  end_date: "2026-12-05"
```

单日查询用 `date`：

```yaml
service: hzgas.query_daily_usage
target:
  entity_id: sensor.<你的每日用气量实体>
data:
  date: "2026-12-19"
```

参数规则：`date` 与 `start_date`/`end_date` 互斥；只给区间的一端时另一端自动补齐；开始日期不能晚于结束日期；单次区间上限 366 天；非法参数在本地拦截并返回明确提示。

返回内容（按实体 ID 分组）：

| 字段 | 说明 |
| --- | --- |
| `userNo` / `company` / `meterNo` | 户号、公司、查询所用表号 |
| `startDate` / `endDate` / `days` | 查询区间与天数 |
| `status` | 整体状态：`ok` / `partial`（区间内有缺日）/ `empty` |
| `count` / `rawCount` | 规整后的记录数 / 接口原始条数 |
| `totalUsage` / `averageUsage` / `maxUsage` / `maxUsageDate` | 合计、日均、峰值及其日期 |
| `missingDates` | 区间内没有记录的日期（当天读数通常次日才出，缺最后一天属正常） |
| `dailyUsage` | 逐日记录数组，每项含 `date` / `usage` / `reading` / `meterNo` / `status` |

## 数据来源

接口均位于各公司域名的 `/OnlineService/transferSystem` 下，返回 `{"status": "200", "message": "...", "data": ...}`：

| 用途 | 接口 | 参数 |
| --- | --- | --- |
| 用户与表具信息 | `userBaseInfo` | `userNo`、`orgId` |
| 账单 | `queryUserBill` | `userno`、`state`（11/41 未缴、12 已缴）、`limit` |
| 每日用气 | `queryMeterDate` | `meterNo`、`startTime`、`endTime`（`YYYY-MM-DD`）、`limit`（每页条数，默认仅 10 条） |

## 免责声明

本项目为个人自用集成，与杭州市燃气集团有限公司及其下属公司无任何隶属或授权关系；接口基于其公开页面行为整理，可能随官方服务调整而变化。仅用于个人家庭能源监控，请勿用于商业用途。

## 留言与反馈

仓库已开启讨论区，欢迎在下方留言（使用问题、适配需求、使用体验等均可）：

- 💬 [Discussions 留言板](https://github.com/dgtwolf/hzgas/discussions)（Q&A 提问 / Ideas 建议 / General 闲聊）
- 🐛 [Issues](https://github.com/dgtwolf/hzgas/issues)：提交 bug 或接口变更报告（请附区域公司、报错日志，勿贴户号和表号）
- ⭐ 如果对你有帮助，欢迎点个 Star
