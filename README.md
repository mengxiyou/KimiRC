# KimiRC

**Kimi Code Remote Control 的 CardputerZero 原生客户端。** 使用 320×170 Rust 原生界面和实体键盘，通过官方设备码授权、REST 和 WebSocket 连接运行 `kimi rc` 的电脑。

作者：梦西游啊游 / mengxiyou · gzp16@163.com · [GitHub](https://github.com/mengxiyou/KimiRC)

这是独立开发的客户端，并非 Moonshot 官方应用。本源码版本为 **1.1.0**。已公开的安装包见 [Releases](https://github.com/mengxiyou/KimiRC/releases)。

## 功能

- 官方账号授权、电脑及会话列表；远端目录选择、创建和删除会话。
- 历史与实时回复合并阅读；默认折叠、手动展开、更多历史和回到最新，超长单条正文按需读取。
- 模型、思考强度、权限与精简/详细显示在同页用左右或 Z/C 切换，Enter 创建或保存；明确确认的审批和任务中断。
- 中英文界面、白色/深灰主题、本地拼音候选分页；可切换 Enter / Ctrl+Enter 发送。
- 启动器直接运行 ARM64 程序。内屏首帧可进入设置，设备认证和刷新在后台进行。内置键盘可短按 ESC 返回或长按退出。

需联网、同一 Kimi 账号，以及持续运行 `kimi rc` 的电脑。附件和复杂交互提问请在电脑端处理。兼容依据和限制见 [协议说明](docs/PROTOCOL.md)。

使用语音时，在「7 设置 → DeepSeek 语音」用手机扫码创建或复制自己的 API Key，再按 Enter 显示第二个码，用同一 Wi-Fi 下的手机扫码粘贴并绑定。会话里按 **0** 朗读选中的消息，再按一次停止。输入消息时**按住空格**开始录音，**松开**后将识别文字插入草稿，可编辑后再发送。消息和目录输入页用 **Ctrl+空格** 切换中英文。[语音使用说明](docs/USER_GUIDE.md#deepseek-朗读和听写)

以下是 1.1.0 使用演示会话和本地拼音输入时的界面。

![会话界面](release/screenshots/thread.png)
![中文输入](release/screenshots/pinyin.png)
![设置 DeepSeek 语音](release/screenshots/voice.png)
![会话配置](release/screenshots/configuration.png)

## 安装与使用

可在 CardputerZero 商店搜索 KimiRC（分享码 `KIRC`），也可下载 1.1.0 的 ARM64 包后在设备上执行以下命令。[正式版下载](https://github.com/mengxiyou/KimiRC/releases/tag/v1.1.0)

```bash
sudo apt install ./kimi-remote_1.1.0-1_arm64.deb
```

电脑端启动 `kimi rc`，再从 Cardputer 启动器打开 KimiRC，首次按 6 登录并用手机完成授权。后续启动自动恢复登录。首页 `7 设置 → 关于` 显示版本和联系信息。

完整操作见 [使用说明](docs/USER_GUIDE.md)。

## 从源码构建

支持 Ubuntu 24.04 / WSL Ubuntu 24.04；设备是 ARM64 Linux，并非 ESP32 固件。

```bash
git clone https://github.com/mengxiyou/KimiRC.git
cd KimiRC
bash scripts/dev.sh setup
bash scripts/dev.sh test
bash scripts/dev.sh smoke
bash scripts/dev.sh package
```

请先安装 rustup。项目固定 Rust 1.96.0 及 Linux ARM64 目标。`setup` 安装本机构建和测试依赖，`test` 检查协议与真实安装包，`smoke` 检查 320×170 内屏模拟与 SDL 窗口。打包输出在 `dist/`。桌面可通过 `bash scripts/dev.sh demo` 启动离线演示。

Rust 界面、协议、输入和设备代码位于 `rust/`，中文界面的英文翻译位于 `src/en.json`，旧版 Python 实现供回归对照。Rust 依赖和系统字体的许可随安装包提供。

认证与设置存放在用户 XDG 目录。请勿在 Issue、截图或提交中包含令牌、账号 Cookie 或私人会话正文；问题反馈请注明公开版本和远端 Kimi Code 版本。

MIT License。依赖与参考实现见 [协议说明](docs/PROTOCOL.md)。
