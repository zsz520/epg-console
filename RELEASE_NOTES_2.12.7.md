# 2.12.7

- 运行环境升级为 Python 3.14，Django 保持 5.2.19。
- 镜像内置常见来源依赖：curl_cffi 0.17.0、lxml 6.2.1、PyYAML 6.0.4、aiohttp 3.14.5、httpx 0.29.0、websocket-client 1.9.2、websockets 16.1.1、Pillow 12.3.0、openpyxl 3.1.5。
- curl_cffi 已在 Python 3.14 镜像内完成 TLS 指纹模拟和真实 HTTPS 请求验证。
- 电脑和手机界面共用导航与组件；桌面侧栏、手机抽屉、账号菜单、表单和按钮样式统一。
- 清理旧主题、旧侧栏规则和重复任务入口，修复手机表单裁切与账号区横向溢出。

升级保留 `/data` 映射。镜像版本：`zsz520/epg-console:2.12.7`。
