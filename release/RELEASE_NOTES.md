# KimiRC 1.0.3

本版支持用自己的 DeepSeek API Key 朗读单条会话消息，或用 CardputerZero 的内置麦克风听写草稿。

- 在首页打开「7 设置 → DeepSeek 语音」。手机和设备连接同一 Wi-Fi，手机扫第一个码创建并复制 Key。在 Cardputer 上按 Enter 显示第二个码，用手机扫码粘贴 Key，点「验证并绑定」。已有 Key 可直接扫第二个码。[绑定详情](https://github.com/mengxiyou/KimiRC/blob/v1.0.3/docs/USER_GUIDE.md#deepseek-朗读和听写)
- 在会话中选中一条消息，按 0 朗读，再按 0 或 ESC 停止。应用只把选中的正文发给 DeepSeek。
- 在消息输入页按住空格说话，松开转写到草稿光标处。短按空格可输入空格或确认拼音候选。录音最长 120 秒，ESC 可取消，识别后的文字可编辑并按原有按键发送。
- 消息和目录输入页用 Ctrl+空格切换中英文。数字 0 可输入数字，有拼音候选时选本页第十项。设置菜单的最后一项是「关于」。

语音调用使用自己的 DeepSeek 账户，按开放平台规则计费。[语音合成](https://api-docs.deepseek.com/zh-cn/guides/tts/) · [语音识别](https://api-docs.deepseek.com/zh-cn/guides/asr/)

安装 ARM64 包后，在电脑上运行 `kimi rc` 并保持联网。设备上的安装命令为 `sudo apt install ./kimi-remote_1.0.3-1_arm64.deb`。

作者为梦西游啊游 / mengxiyou，联系邮箱为 gzp16@163.com。KimiRC 是按 MIT 许可证发布的社区独立客户端。
