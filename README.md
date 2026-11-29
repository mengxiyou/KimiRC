# KimiRC

**Kimi Code Remote Control 的 CardputerZero 原生客户端。** 使用 320×170 GTK 界面和实体键盘，通过官方设备码授权、REST 和 WebSocket 连接运行 `kimi rc` 的电脑。

作者：梦西游啊游 / mengxiyou · gzp16@163.com · [GitHub](https://github.com/mengxiyou/KimiRC)

这是独立开发的客户端，并非 Moonshot 官方应用。本源码版本为 **1.0.3**。已公开的安装包见 [Releases](https://github.com/mengxiyou/KimiRC/releases)。

## 功能

- 官方账号授权、电脑及会话列表；远端目录选择、创建和删除会话。
- 历史与实时回复合并阅读；默认折叠、手动展开、更多历史和回到最新，超长单条正文按需读取。
- 模型、思考强度、权限与精简/详细显示在同页用左右或 Z/C 切换，Enter 创建或保存；明确确认的审批和任务中断。
- 中英文界面、白色/深灰主题、本地拼音候选分页；可切换 Enter / Ctrl+Enter 发送。
- 从 Launcher 打开时，支持的内屏显示一次 KimiRC 标志和当前语言的加载提示。应用在等待内屏时加载界面依赖和显示宿主，交接时使用黑色背景，首页就绪后显示设备列表或登录提示。应用隐藏鼠标，支持键盘导航，短 ESC 返回，长 ESC 退出并交还启动器。

需联网、同一 Kimi 账号，以及持续运行 `kimi rc` 的电脑。附件和复杂交互提问请在电脑端处理。兼容依据和限制见 [协议说明](docs/PROTOCOL.md)。

使用语音时，在「7 设置 → DeepSeek 语音」用手机扫码创建或复制自己的 API Key，再按 Enter 显示第二个码，用同一 Wi-Fi 下的手机扫码粘贴并绑定。会话里按 **0** 朗读选中的消息，再按一次停止。输入消息时**按住空格**开始录音，**松开**后将识别文字插入草稿，可编辑后再发送。消息和目录输入页用 **Ctrl+空格** 切换中英文。[语音使用说明](docs/USER_GUIDE.md#deepseek-朗读和听写)

![会话界面](release/screenshots/thread.png)
![中文输入](release/screenshots/pinyin.png)
![按住空格听写](release/screenshots/dictation.png)
![会话配置](release/screenshots/configuration.png)

## 安装与使用

取得或从源码构建 1.0.3 的 ARM64 包后，在设备上执行以下命令。

```bash
sudo apt install ./kimi-remote_1.0.3-1_arm64.deb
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

`setup` 安装 GTK/Python 依赖及 ARM64 编译器；`test` 执行模型、协议与真实 Debian 包检查；`smoke` 在 Xvfb 中检查原生界面、键盘和 320×170 截图。安装包输出在 `dist/`。

`bash scripts/dev.sh demo` 启动离线合成预览，`bash scripts/dev.sh run` 启动真实账号流程。Windows 可使用 `scripts/dev.ps1` 的同名动作。演示和自动测试使用隔离资料。

## 结构

- `src/`：原生界面、官方协议适配、历史模型、拼音和认证存储。
- `native/`、`compositor/`：应用内屏宿主及输入席位适配。
- `xkb/`：App 范围的 Cardputer 键盘布局。
- `scripts/`：开发、打包和设备验证；`tests/`：自动检查。
- `app-builder.json`：公开版本与商店资料；`upstream.lock.json`：协议参考提交。

认证与设置存放在用户 XDG 目录。请勿在 Issue、截图或提交中包含令牌、账号 Cookie 或私人会话正文；问题反馈请注明公开版本和远端 Kimi Code 版本。

MIT License。第三方库通过系统包安装，依赖与参考实现见 [协议说明](docs/PROTOCOL.md)。
