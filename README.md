# EPG 原版 Docker 归档

上游：mxdabc/epg，固定提交 `28f18b5cd7337623a0b2b26a26ec8aef78f3bd6b`。原版代码及页面保留，只新增 Docker 运行封装，不包含新版控制台功能。

镜像：`zsz520/epg-console:original`，支持 `linux/amd64`、`linux/arm64`。

```sh
docker compose up -d
```

- 首页：`http://服务器IP:8000/`
- 后台：`http://服务器IP:8000/admin/`
- 初始账号、密码：`admin` / `admin`，首次登录后修改。
- 数据目录：`./data-original:/data`，首次启动导入原版 55 个频道。
- XML：`/download/all.xml`，压缩版 `/download/all.xml.gz`。
- 默认启动后抓取一次，之后每 6 小时执行原版抓取程序。

若 8000 端口已被使用，把 `compose.yaml` 中的映射改为 `8002:8000`。

更多命令和环境变量见 [Docker 运行说明](DOCKER-ARCHIVE.md)。上游原说明保存在 [UPSTREAM-README.md](UPSTREAM-README.md)，原版来源未移植后续接口修复。

[UPSTREAM-MANIFEST.json](UPSTREAM-MANIFEST.json) 记录上游文件 SHA256，原 `README.md` 仅移至 `UPSTREAM-README.md`。许可证保留为 [BSD-3-Clause](LICENSE)。

本快照仅用于现有仓库的原版 Release 归档，不替代 `main` 分支。
