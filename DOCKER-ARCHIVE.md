# mxdabc/epg 原版 Docker 归档

固定原始提交：28f18b5cd7337623a0b2b26a26ec8aef78f3bd6b（2026-04-01）。归档日期：2026-11-30。
镜像：zsz520/epg-console:original。原独立仓库的 28f18b5 和 2026-11-30 标签也保留，内容相同。

在 compose.yaml 所在目录执行：

```sh
docker compose up -d
```

- 首页：http://服务器IP:8000/
- 后台：http://服务器IP:8000/admin/，初始账号 admin，密码 admin。首次登录后修改密码。
- XML：http://服务器IP:8000/download/all.xml，压缩版为 all.xml.gz。
- DIYP：http://服务器IP:8000/api/diyp/?ch=CCTV1&date=20261130（date 改为需要的日期）。
- 网页节目：http://服务器IP:8000/api/web/?ch=CCTV1&date=20261130。
- 数据目录：./data-original 映射 /data，包含 original.sqlite3、secret-key、download/。使用独立目录保存归档版的数据。

原业务源码逐文件保留，UPSTREAM-MANIFEST.json 记录原始 SHA256。新增 docker_archive/、Dockerfile 和 compose.yaml 提供单容器启动、SQLite、静态文件、管理员初始化及定时任务。导入原库的 55 个频道，不导入原作者账号、会话或历史节目数据。原有 LICENSE 保留。

默认启动即执行原版抓取，然后每 21600 秒（6 小时）再执行一次；单轮最多 3600 秒。可在 Compose environment 设置 AUTO_CRAWL=0 关闭自动抓取，或设置 CRAWL_INTERVAL_SECONDS / CRAWL_TIMEOUT_SECONDS。可通过 DJANGO_SUPERUSER_USERNAME / DJANGO_SUPERUSER_PASSWORD 指定首次初始化账号；后续重启不会重置密码。

手动命令：

```sh
docker compose exec web python -m docker_archive.jobs crawl
docker compose exec web python -m docker_archive.jobs catalog
docker compose exec web python -m docker_archive.jobs generate
```

容器保留原版来源及匹配逻辑，未移植新版控制台功能或后续来源修复。来源能否抓到节目仍取决于原接口当前状态。

自行构建：docker build -t zsz520/epg-console:original .
