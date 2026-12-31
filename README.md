<div align="center">
  <img src="./static/console/epg-icon.svg" alt="EPG Console" width="96" height="96">

  <h1>EPG Console</h1>

  <p>管理 IPTV 频道、聚合多来源节目单，并统一提供 XMLTV、DIYP 和本地台标。</p>

  <p>
    <a href="https://github.com/zsz520/epg-console/releases/latest"><img src="https://img.shields.io/github/v/release/zsz520/epg-console?label=Release" alt="GitHub Release"></a>
    <a href="https://hub.docker.com/r/zsz520/epg-console"><img src="https://img.shields.io/docker/pulls/zsz520/epg-console?label=Docker%20Pulls" alt="Docker Pulls"></a>
  </p>
</div>

<details>
<summary>目录</summary>

- [功能](#功能)
- [快速部署](#快速部署)
- [访问入口](#访问入口)
- [台标与节目匹配](#台标与节目匹配)
- [数据与来源](#数据与来源)
- [AI 管理接口](#ai-管理接口)
- [升级与备份](#升级与备份)
- [文档](#文档)

</details>

## 功能

| 模块 | 能力 |
|:--|:--|
| 频道管理 | 多分类、来源映射、频道排序、本频道正则、批量编辑与频道体检 |
| 节目单 | 脚本来源、XMLTV 来源、定时抓取、失败补抓、日期覆盖重抓与完整性保护 |
| 台标管理 | 上传、转存、频道名映射、默认台标、搜索筛选、批量下载与未使用文件清理 |
| 输出接口 | XMLTV、XML.GZ、DIYP 节目单与独立台标匹配 |
| 数据存储 | Compose 默认使用 PostgreSQL 17 与 Redis 8.2；也可连接外部 PostgreSQL / Redis，未配置时继续使用 SQLite 与数据库缓存 |
| 自动化 | 定时任务、Git 仓库推送、异常通知、来源健康记录与访问日志 |
| 维护 | 修改记录与撤销、来源目录变更处理、完整备份与恢复 |
| 文件管理 | 浏览根目录与全部子目录，下载、编辑、上传、新建、重命名、删除，以及按条件预览清理 |
| AI 管理 | 独立只读诊断接口与写入 API，提供频道、台标、来源、任务、设置和文件清理管理 |

## 快速部署

已安装 Docker 和 Docker Compose 时：

```sh
git clone https://github.com/zsz520/epg-console.git
cd epg-console
export EPG_DB_PASSWORD='请换成自己的数据库密码'
docker compose pull
docker compose up -d
```

Compose 会同时启动 PostgreSQL 17、Redis 8.2 和 EPG Console。部署前请设置 `EPG_DB_PASSWORD`；PowerShell 使用 `$env:EPG_DB_PASSWORD = '密码'`。也可以直接运行镜像：

```sh
docker run -d \
  --name epg-console \
  --restart unless-stopped \
  -p 8000:8000 \
  -v "${PWD}/data:/data" \
  zsz520/epg-console:latest
```

默认账号为 `admin`。首次启动未设置 `DJANGO_SUPERUSER_PASSWORD` 时会生成随机密码并写入 `data/admin-password.txt`，登录后台后请立即修改。镜像支持 Linux `amd64` 和 `arm64`，`latest` 为当前主分支最新构建，也可改用 [Release](https://github.com/zsz520/epg-console/releases/latest) 中给出的具体版本标签。

镜像同时发布到 Docker Hub 和 GitHub Container Registry：`zsz520/epg-console:latest`、`ghcr.io/zsz520/epg-console:latest`。GHCR 首次创建后若为私有包，请在仓库的 Packages 设置中改为 Public。

> [!NOTE]
> Compose 使用仓库中的 [compose.yaml](./compose.yaml)，PostgreSQL 数据保存在 `./data/postgres`，Redis 数据保存在 `./data/redis`，与来源文件、台标、XMLTV 快照和导出文件一起放在 `./data` 目录中。直接运行镜像且未设置数据库或 Redis 连接环境变量时，继续使用 SQLite、数据库会话和数据库限流。
>
> Docker 镜像内置 nginx.org 官方 Nginx：对外只监听 `8000`，同时接受 IPv4 和 IPv6 连接，`/logo/` 和 `/static/` 由 Nginx 直接返回。Compose 保留 IPv6 网络配置，实际外网访问还需宿主机与路由器允许 IPv6。Gunicorn worker 默认按 `CPU 核心数 × 2 + 1` 自动计算（最高 32），每个 worker 默认 4 线程；可用 `EPG_WEB_WORKERS`、`EPG_WEB_THREADS` 手动覆盖。

> [!IMPORTANT]
> 面向公网时建议通过 HTTPS 反向代理访问，并启用 `EPG_SECURE_COOKIES=1`。只有上游代理会可信地覆盖 `X-Forwarded-Proto` 时，才启用 `EPG_TRUST_PROXY_SSL=1` 与 `EPG_HTTPS_ONLY=1`；需要 HSTS 时再设置 `EPG_HSTS_SECONDS`。
>
> 远程 XMLTV、台标、Webhook 和代码更新默认拒绝本机、内网、链路本地地址及云元数据地址。确需访问局域网服务时，用 `EPG_ALLOW_PRIVATE_FETCH_HOSTS` 显式填写主机名、IP 或 CIDR；后台登录每 IP 每分钟最多 10 次尝试。

## 访问入口

| 入口 | 默认地址 | 说明 |
|:--|:--|:--|
| 前台频道目录 | `http://设备IP:8000/web/` | 搜索、分类、日期切换和频道节目详情 |
| 管理后台 | `http://设备IP:8000/admin/` | 频道、台标、来源、任务、日志和设置 |
| DIYP | `http://设备IP:8000/epg/?ch=频道名&date=YYYYMMDD` | 缺省日期时返回北京时间当天 |
| 独立台标 | `http://设备IP:8000/epg/?type=icon&ch=频道名` | 只返回频道名称与台标地址，不需要节目单 |
| XMLTV | `http://设备IP:8000/epg/all.xml` | 文件名可在设置中心修改 |
| XML.GZ | `http://设备IP:8000/epg/all.xml.gz` | 与 XML 同步生成 |
| AI API | `http://设备IP:8000/api/ai/` | 返回版本、状态和可用接口索引 |

`/epg`、`/web`、`/admin` 可在设置中心分别修改，保存后立即切换。根路径保持空白，不暴露频道内容。

## 台标与节目匹配

DIYP 的节目单和台标独立匹配：

- **节目单**优先读取本地已启用频道的真实节目；未命中时，按 XMLTV 兜底优先级依次查询来源。
- **台标**优先使用频道名映射，其次使用频道台标、XMLTV 台标目录和可选的默认台标。
- `/epg/?type=icon&ch=频道名` 复用同一套台标解析顺序，可直接供播放器查询；它不会读取节目单或要求提供日期。
- 4K、独立频道和特殊名称可以单独映射，不必共用普通频道的节目或台标。
- 本地台标保存在 `data/logo/`，按频道名命名；新文件通过静态路径直接返回，支持浏览器缓存和条件请求。

设置中心可分别控制模糊匹配、XMLTV 节目与台标兜底、默认台标及 DIYP 访问限制。

## 数据与来源

数据目录结构：

```text
data/
├── postgres/         # PostgreSQL 数据目录（Compose 模式）
├── redis/            # Redis AOF 数据目录（Compose 模式）
├── epg.sqlite3       # SQLite 数据库；切换到 PostgreSQL 后保留作迁移前备份
├── logo/             # 本地台标
├── sources/          # 外置脚本来源
├── download/         # 生成的 XML / XML.GZ
└── 其他运行数据
```

PostgreSQL 支持分项环境变量 `EPG_DB_HOST`、`EPG_DB_PORT`、`EPG_DB_NAME`、`EPG_DB_USER`、`EPG_DB_PASSWORD`，也支持 `EPG_DATABASE_URL`（或兼容变量 `DATABASE_URL`）。Compose 使用分项变量，密码可包含 `@`、`:`、`/`、`#` 等字符。连接池保存时间由 `EPG_DB_CONN_MAX_AGE` 调整，默认 60 秒。

Redis 可通过 `EPG_REDIS_URL`（或兼容变量 `REDIS_URL`）连接，也支持 `EPG_REDIS_HOST`、`EPG_REDIS_PORT`、`EPG_REDIS_DB`、`EPG_REDIS_USERNAME`、`EPG_REDIS_PASSWORD` 分项配置。Compose 默认启用 Redis 缓存、后台会话、DIYP/AI API 限流和访问日志批量缓冲；设置 `EPG_REDIS_SESSIONS=0` 或 `EPG_REDIS_RATE_LIMIT=0` 可分别关闭。Redis 连接失败时限流与访问日志自动回退数据库，缓存异常会被忽略，应用继续运行；如需保持数据库会话可关闭 `EPG_REDIS_SESSIONS`。

访问日志页同时汇总公开接口访问：只记录访问日、接口类型、频道 ID、查询日期、命中结果、状态码和耗时，不保存原始 `ch`、频道名称或完整查询串。聚合统计跟随“记录访问日志”开关，并按日志保留天数清理。

脚本来源的基础结构和返回值见 [新增来源模板说明](./新增来源模板说明.md)。XMLTV 来源可在后台直接维护地址、优先级、加速地址、User-Agent 和独立更新时间。

电视猫节目简介默认关闭，可在设置中心“抓取与历史”按需开启；开启后会按详情页缓存并限制补查数量。

任务中心负责提交和查看后台任务，并按抓取、目录、XMLTV、导出、维护、台标和通知通道并行执行；节目抓取保持串行，XMLTV 来源按来源并发设置并行更新，恢复备份和清空节目仍独占执行。自动补抓只处理当天重新确认的失败项，遇到定时、滚动或手动抓取时主动让路。异常占位或全部同名的节目单不会在同一任务内反复请求，未来日期尚未发布也不会污染来源健康。设置中心统一管理抓取计划、并发、通知、Git 推送、访问限制和站点外观。

“文件管理”页面可浏览 `data` 根目录及全部子目录，支持下载、UTF-8 文本编辑、上传、新建目录、新建文本文件、重命名、批量删除和按条件预览清理。数据库、密钥、静态资源、PostgreSQL/Redis 数据和恢复状态会显示为受保护只读项，不能下载、编辑或删除；相关任务运行期间会自动跳过占用文件。

## AI 管理接口

在后台“接口访问密钥”中创建密钥，并分别授权：

- `allow_debug`：只读状态、频道、节目、来源、任务、日志和文件目录
- `allow_write`：修改频道、台标、XMLTV、设置、提交维护任务及管理文件

请求使用 `X-API-Key` 或 `Authorization: Bearer` 请求头，不使用 URL 参数传递密钥。接口会脱敏 Token、密码、代理、Webhook 和原始日志；删除、覆盖、清理及撤销需要显式传入 `"confirm": true`。

仓库内置 AI 管理技能 [`.agents/skills/epg-console-admin/SKILL.md`](./.agents/skills/epg-console-admin/SKILL.md)，包含完整操作流程、接口载荷和台标制作规范。

## 升级与备份

升级前先备份 `data`，然后更新镜像并重新创建容器：

```sh
docker compose pull
docker compose up -d --remove-orphans
```

后台“维护中心”从 r172 起提供“程序代码升级”：直接下载 GitHub 主分支代码并重启容器，日常代码更新不需要重新构建或拉取镜像。升级前会校验源码、备份程序文件、收集静态资源，并在有数据库迁移时先备份数据库；如果更新修改了 `Dockerfile` 或依赖清单，会拒绝纯代码升级，请改用 Docker 镜像升级。首次使用该功能需要先更新到包含升级入口的镜像。GitHub 加速地址只接受 HTTPS，默认仅直连官方 GitHub；使用 `ghfast.top` 等可信加速主机时，先通过 `EPG_CODE_UPDATE_ACCELERATOR_HOSTS` 加入允许列表。自动镜像构建仍会继续发布到 Docker Hub 和 GHCR。

从旧版命名卷 `postgres-data` 升级时，首次启动新版前先把旧卷复制到 `./data/postgres`，否则 Compose 会在新目录初始化空库。用 `docker volume ls` 查看实际卷名（通常为 `<项目名>_postgres-data`），停止服务后执行：

```sh
docker compose down
export OLD_VOLUME='你的旧卷名'
mkdir -p data/postgres
docker run --rm -v "$OLD_VOLUME:/from:ro" -v "$PWD/data/postgres:/to" alpine sh -c 'cp -a /from/. /to/'
docker compose up -d
```

确认数据正常后再自行删除旧卷。

已有 SQLite 数据切换到 PostgreSQL 时，Compose 启动后会在空数据库中自动执行结构迁移并导入 `./data/epg.sqlite3`，原 SQLite 文件不会删除。自动迁移可由 `EPG_AUTO_MIGRATE_SQLITE=0` 关闭；也可以停止服务后手动运行：

```sh
docker compose run --rm epg-console python manage.py migrate_sqlite_to_postgres /data/epg.sqlite3
```

已有账号、设置、频道、来源、台标和 XMLTV 快照会继续保留。后台“维护中心”在 PostgreSQL 模式下生成 `pg_dump` 完整备份，并与 SQLite 模式的备份分开校验，恢复后会取消备份中的旧排队任务。PostgreSQL 数据也已放入 `./data/postgres`；运行中请使用维护中心的完整备份，或先停止服务再整体复制 `./data`，避免直接复制活动数据库文件。

XMLTV 下载会沿用设置中心的单来源重试次数和等待时间，在单一下载路径失败或返回无效 XML 时重试；配置了多个加速地址或代理时优先切换路径，避免重复放大请求。下载仍会校验 TLS、压缩包完整性和 XMLTV 结构。

## 文档

- [新增来源模板说明](./新增来源模板说明.md)
- [更新日志](./CHANGELOG.md)
- [AI 管理技能与台标规范](./.agents/skills/epg-console-admin/SKILL.md)
- [提交问题](https://github.com/zsz520/epg-console/issues)

## 致谢

- [老张的 EPG（laozhang）](https://github.com/supzhang/epg)
- [iptv-tool](https://github.com/taksssss/iptv-tool)
