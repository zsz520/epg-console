# EPG 控制台

支持频道管理、多来源节目抓取、XMLTV 导入导出、定时任务、访问日志、来源健康状态和备份恢复。每条 XMLTV 来源可单独设更新时间，也可跟随全局计划。

XMLTV 来源编辑页可开启 GitHub 加速重试：填写多个加速地址或 GitHub Raw 加速前缀，原地址失败后按顺序切换，全部失败保留已有数据。

## 部署

使用 [compose.yaml](compose.yaml) 启动，支持 Linux amd64、arm64、arm/v7、386、ppc64le、riscv64、s390x。

```sh
docker compose pull
docker compose up -d
```

- 首页：`http://设备IP:8000/`
- 后台：`http://设备IP:8000/admin/`
- 新部署账号/密码：`admin` / `admin`，登录后请修改。
- 数据保存在本地 `./data`，升级保留原目录映射。
- 抓取计划及其他功能在后台设置中心配置。
- 后台“环境变量”可分别设置来源代理和环境变量，保存后下次调用生效，支持代理测试、顺序回退和立即抓取；配置随完整备份保存。
- 台标可上传或转存到 `data/logo/`，按频道名保存；侧栏“LOGO 管理”支持预览、批量下载及未使用文件清理。

镜像：`zsz520/epg-console:latest`。
IPv6 来源沿用宿主机已有的 IPv6 路由和 NAT 配置。

## 节目单地址

- XML：`/epg/all.xml`；总表文件名可在设置中心修改，首页展示当前地址，原地址保留兼容。
- XML.GZ：同名 XML 地址加 `.gz`，默认 `/epg/all.xml.gz`。
- DIYP：`/api/diyp/`，默认频道可在设置中心修改；支持 `?ch=频道名&date=YYYYMMDD`。

DIYP、Web API 可分别关闭；后台预览不受这两个开关影响。右上角支持浅色、暗黑与跟随系统切换。

外置来源放入 `data/sources/`，写法见 [新增来源模板说明](新增来源模板说明.md)。

## 升级

备份 `data` 后执行上面的两条部署命令，浏览器强制刷新即可。已有账号、设置和来源文件保留。

## 自动构建

仓库需配置 Secret `DOCKERHUB_TOKEN`（Docker Hub 读写 Access Token）。未配置时只构建，不推送；PR 也只构建。
