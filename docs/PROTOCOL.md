# 协议、依赖与验证范围

KimiRC 使用 GTK3/PyGObject 原生控件，不包含浏览器。网络在独立 asyncio 线程，GTK 在主线程处理合并后的状态。队列、历史、帧、正文及请求均有容量上限；退出取消后台任务。

## 官方接口

- 授权：`auth.kimi.com` 的设备码 OAuth，在手机/电脑上由用户确认；不要求模型 API Key。
- 公网远控：`code-rc.kimi.com`，账号交换 Cookie 后读取设备、会话和远端目录。
- 会话：官方 REST 与 WebSocket，支持历史读取、流式回复、创建/删除、模型与权限配置、中断及单次审批。

参考 [MoonshotAI/kimi-code](https://github.com/MoonshotAI/kimi-code) 的固定提交，完整文件列表见 `upstream.lock.json`。Kimi Code 2.4.1 使用 transcript reset/ops，2.5.2 使用 turns/item 增量；两者都称 protocol 2。部分 2.5 服务端的 `server_hello` 只有通用 capabilities，未带旧的 transcript 标志，但仍要求 `subscribe_v2.payload.transcript`；另有较早服务端不发送 `server_hello`，直接接受扁平 `subscribe` 并返回 `response`。客户端按握手结果选择路径，收到明确 `invalid subscribe_v2 payload` 后在同一连接回退一次；malformed ping 不得被当作本地格式异常。未知结构和未同步状态禁止业务写入。

历史 REST 仅提供阅读内容，不恢复旧审批或建立虚假的可写状态。系统事件从阅读界面过滤；按稳定条目标识合并历史与增量。写请求必须由用户操作触发，失败不自动重发。已有会话配置只提交实际变化，并读回检查。

这些接口并非稳定的第三方 SDK 合同。真实账号只读验证覆盖 transcript 会话和历史；另一代协议主要由合成 HTTP/WebSocket 测试覆盖。自动测试不会向真实会话发送消息、删除会话或批准操作。

## 依赖

Python 3.11+、GTK3/PyGObject、aiohttp、qrcode、Noto CJK、libpinyin ABI 15、labwc、udev 和 libc。通过 Debian/Ubuntu 系统包安装，不在本仓库复制第三方库或词库；第三方组件遵循各自许可证。

设备宿主以普通用户运行，使用应用范围的 compositor 和透明鼠标主题，不修改全局 udev 或远程桌面。`native/input_seat.c` 使该 compositor 接入已分配给内置键盘的席位。包以 ARM64 为目标，Windows/WSL 构建使用交叉编译器。

## 检查

`bash scripts/dev.sh test` 执行单元、模拟协议和包检查；`bash scripts/dev.sh smoke` 检查原生 GTK、键盘、两语言两主题及 320×170 布局。`scripts/device_smoke.py` 在设备上使用隔离合成资料，检查内屏、evdev 通路和退出后启动器恢复；自动注入不能替代用户手按体验。
