# 老张 EPG Docker 归档

上游：[supzhang/epg](https://github.com/supzhang/epg)，固定提交 `66a0fd430394258d70d3522e3427af0a0e5b7eeb`（2023-08-10）。保留原版业务代码及页面，仅新增 Docker 封装。

镜像：`zsz520/epg-console:laozhang`，支持 AMD64、ARM64。

```sh
docker compose up -d
```

- 首页：`http://服务器IP:8000/`
- 后台：`http://服务器IP:8000/admin/`，初始账号密码均为 `admin`，首次登录后修改。
- XML：`/download/e.xml`，压缩版 `/download/e.xml.gz`（沿用老张版的文件名）。
- DIYP：`/api/diyp/?ch=CCTV1&date=20261130`，日期改为所需日期。
- 网页节目：`/api/web/?ch=CCTV1&date=20261130`。
- 持久化：`./data-laozhang:/data`，首次初始化导入原库 55 个频道，不导入原账号、会话或历史节目。

若 8000 被占用，将端口映射改为 `8002:8000`。默认启动即抓取，之后每 6 小时运行一次原程序，单轮上限 3600 秒。

可选环境变量：`AUTO_CRAWL=0` 关闭自动抓取；`CRAWL_INTERVAL_SECONDS` 调整间隔秒数；`CRAWL_TIMEOUT_SECONDS` 调整单轮超时。`DJANGO_SUPERUSER_USERNAME` / `DJANGO_SUPERUSER_PASSWORD` 仅用于首次初始化账号。

手动执行：

```sh
docker compose exec web python -m docker_archive.jobs crawl
docker compose exec web python -m docker_archive.jobs catalog
docker compose exec web python -m docker_archive.jobs generate
```

自行构建：`docker build -t zsz520/epg-console:laozhang .`。

上游 README 保存为 `UPSTREAM-README.md`；`UPSTREAM-MANIFEST.json` 记录原始 Git 文件 SHA256。此版本没有移植新版控制台或旧来源修复，来源可用性取决于原接口。上游未提供 LICENSE，本归档不替其声明许可授权，原作者署名与原文件保留。
