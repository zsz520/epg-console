# 接口与载荷映射

`GET /api/ai/` 的 `debug_endpoints` 和 `management_endpoints` 是最新机器可读索引。所有管理请求都是 `POST`，使用 `Content-Type: application/json` 和写密钥。以下字段是常用子集，未列出的可选字段应结合索引、GET 结果和实际校验错误确定。

## 只读入口

- `GET /api/ai/version/`：程序版本、提交号、构建时间、Python/Django 版本。
- `GET /api/ai/status/`：数据库、worker、任务数量、来源和覆盖概况。
- `GET /api/ai/sources/?q=&limit=&offset=`：来源列表；`/api/ai/sources/{source_id}/` 是单来源详情。
- `GET /api/ai/channels/?q=&source=&enabled=&limit=&offset=`：频道列表；`/api/ai/channels/{id}/` 是配置、映射、覆盖与失败详情。
- `GET /api/ai/channels/{id}/programmes/?date=YYYY-MM-DD&limit=&offset=`：单频道某日节目。
- `GET /api/ai/logo-mappings/?q=&limit=&offset=`：频道名到台标的映射。
- `GET /api/ai/xmltv/`：XMLTV 来源状态、优先级和自动更新计划。
- `GET /api/ai/tasks/?status=&kind=&source=&q=&limit=&offset=`：任务列表；`/api/ai/tasks/{id}/` 和 `/log/` 查看详情、日志尾部。
- `GET /api/ai/failures/`、`inspections/`、`changes/`、`catalog-changes/`、`notifications/`：失败、体检、修改、目录变更与通知。
- `GET /api/ai/logs/crawl/`、`logs/access/`：脱敏日志。
- `GET /api/ai/logs/public/?date=YYYY-MM-DD&limit=`：公开 DIYP / 台标接口的聚合统计，只包含频道 ID、查询日期、命中、状态码、请求数和耗时，不返回原始频道名或查询串。
- `GET /api/ai/config/`：非敏感设置、运行时和调度摘要。
- `GET /api/ai/files/?path=&q=&recursive=&extensions=&older_than_days=&sort=&order=&limit=&offset=`：列出 `data` 根目录或指定目录中的文件和目录，受保护项会带 `protected/editable` 标记。

## 频道与别名

`POST /api/ai/manage/channels/`：

- `{"action":"create","name":"频道名","tvg_name":"...","mapping":"<source:channel>","sort":["分组"],"logo_url":"https://..."}`。`mapping` 必须是已识别来源格式；新频道默认启用。
- `{"action":"update","id":123,"name":"...","mapping":"...","enabled":true}`。只传要改的字段。
- `{"action":"enable"|"disable","ids":[123,124]}`，批量启用或停用。
- `{"action":"reorder","ids":[...]}`，`ids` 必须包含全部频道且顺序唯一。
- `{"action":"delete","id":123,"confirm":true}`。

`POST /api/ai/manage/channel-aliases/`：

```json
{"items":[{"channel_id":123,"pattern":"^CCTV1(高清)?$"}]}
```

空字符串表示清空本频道正则；整批校验失败时不会部分写入。

## 台标

- `POST /api/ai/manage/logos/`：`{"items":[{"channel_id":123,"logo_url":"https://..."}]}`，`logo_url` 与 `logo_base64` 二选一；最多 100 项。
- `POST /api/ai/manage/logo-mappings/`：`action` 为 `create`、`update`、`delete`；字段为 `channel_name` 和 `logo_url`/`logo_base64`。删除时使用 `id` 和 `confirm: true`。
- `POST /api/ai/manage/default-logo/`：传 `logo_url`、`logo_base64` 或 `{"clear":true}`；是否返回默认台标由设置 `diyp_default_logo_enabled` 决定。
- `POST /api/ai/manage/logo-transfer/`：`scope` 为 `all`、`channels`、`mappings` 或 `default`，可附 `channel_ids`、`mapping_ids`、`include_default`；异步返回任务。
- `POST /api/ai/manage/logo-cleanup/`：`action: "preview"` 或 `action: "delete", confirm: true`。

## XMLTV

`POST /api/ai/manage/xmltv/`：

- `{"action":"create","name":"来源名","url":"https://...","priority":100,"diyp_fallback_enabled":true}`
- `{"action":"update","id":12,"priority":20}`，未提交字段保持原值。
- `{"action":"refresh","id":12}` 或 `feed_ids`，返回异步任务。
- `{"action":"delete","id":12,"confirm":true}`

`priority` 越小越先兜底，范围 0–9999；相同值按创建顺序。

## 任务与来源环境

`POST /api/ai/manage/tasks/` 的 `action`：

- `preview`：对覆盖重抓参数做无写入预览。
- `create`：`kind` 可为 `epg`、`catalog`、`xml`、`xmltv`、`epg_override`、`logo`、`backup`、`cleanup`、`retry`、`purge`、`push`。
- `cancel`：`task_id`。
- `retry_failed`：仅重试 `epg_override` 任务中的失败频道。

固定日期覆盖重抓使用 `kind: "epg_override"` 并提供 `date`、`scope` 等覆盖参数。永久删除节目使用 `kind: "purge"`、`scope: "dates"|"all"` 和 `confirm: true`。

`POST /api/ai/manage/source-environments/`：

- `{"source_id":"cctv","workers":2,"proxies":["socks5h://..."],"extra_env":{"KEY":"value"}}`
- 可加 `action`：`save`、`test`、`crawl` 或 `override`。响应只显示脱敏代理，不回显额外环境值。

## 体检、维护、目录变更和通知

- `POST /api/ai/manage/inspections/`：`action: "run", scope: "enabled"|"all"`；或 `action: "crawl", report_id, channel_ids, override`。
- `POST /api/ai/manage/maintenance/`：`action` 为 `backup`、`retry`、`cleanup_preview`、`cleanup`；执行清理要传 `confirm: true`。
- `POST /api/ai/manage/files/`：支持 `list`、`read`、`write`、`mkdir`、`rename`、`upload`、`delete`、`prune`。写入和删除/清理传 `confirm: true`；删除非空目录另传 `recursive: true`；清理可用 `dry_run: true` 预览。数据库、密钥、`staticfiles`、PostgreSQL/Redis 数据和恢复状态为受保护只读项。
- `POST /api/ai/manage/catalog-changes/`：`action` 为 `replace_ids`、`sync_names`、`disable_removed`、`add_channels`、`dismiss`，附 `ids`。传 `dry_run: true` 只看计划；实际应用另传 `confirm: true`。
- `POST /api/ai/manage/changes/{change_id}/undo/`：`{"confirm":true}`。
- `POST /api/ai/manage/notifications/test/`：`{}`，提交测试通知。

## 设置

`POST /api/ai/manage/settings/` 接受部分设置键，校验规则与后台设置中心相同。常用示例：

```json
{
  "epg_prefix": "epg",
  "web_prefix": "web",
  "admin_prefix": "admin",
  "public_show_logos": true,
  "public_page_size": 100,
  "diyp_fuzzy_enabled": true,
  "xmltv_retain_days": 7
}
```

- 布尔、整数、时间和列表使用对应 JSON 类型。
- Webhook、Token 等写后不回显的密钥用字符串更新，用 `null` 清空。
- `diyp_default_logo` 也可在此设置，但已有专用 `default-logo` 接口时优先使用专用接口。
- 旧 Web API 键 `web_api_enabled`、`web_rate_limit_enabled`、`web_rate_limit_per_minute`、`web_key_required` 已删除，不再接受。
