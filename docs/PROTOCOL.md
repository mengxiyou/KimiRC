# 协议、依赖与验证范围

KimiRC 1.1.0 的 Rust 主线程绘制界面，Tokio 后台线程处理合并后的会话状态。请求队列、正文、历史、帧和音频均有容量上限。退出时取消本次连接任务。

## 官方接口

- 授权：`auth.kimi.com` 的设备码 OAuth，在手机/电脑上由用户确认；不要求模型 API Key。
- 公网远控：`code-rc.kimi.com`，账号交换 Cookie 后读取设备、会话和远端目录。
- 会话：官方 REST 与 WebSocket，支持历史读取、流式回复、创建/删除、模型与权限配置、中断及单次审批。

续聊使用当前会话的 `POST /sessions/<id>/prompts`。客户端核对回执中的 `prompt_id` 和 `status`。收到 `running`、`queued` 或 `blocked` 时显示对应提示，返回最新消息并接收原订阅上的后续回复。`failed`、未知状态或标识不符会保留草稿。每次主动发送只提交一次。[2.4.1 回执定义](https://github.com/MoonshotAI/kimi-code/blob/2c73f3f50af4fa7f2540ca0d2e33b07a1408e3a7/packages/kap-server/src/protocol/rest-prompt.ts) · [2.5.2 回执定义](https://github.com/MoonshotAI/kimi-code/blob/eb2035f3cad57cc12d4d5082ec626f7f0ea5f651/packages/kap-server/src/protocol/rest-prompt.ts)

参考 [MoonshotAI/kimi-code](https://github.com/MoonshotAI/kimi-code) 的固定提交，完整文件列表见 `upstream.lock.json`。Kimi Code 2.4.1 使用 transcript reset/ops，2.5.2 使用 turns/item 增量；两者都称 protocol 2。部分 2.5 服务端的 `server_hello` 只有通用 capabilities，未带旧的 transcript 标志，但仍要求 `subscribe_v2.payload.transcript`；另有较早服务端不发送 `server_hello`，直接接受扁平 `subscribe` 并返回 `response`。客户端按握手结果选择路径，收到明确 `invalid subscribe_v2 payload` 后在同一连接回退一次；malformed ping 不得被当作本地格式异常。未知结构和未同步状态禁止业务写入。

Kimi Code 2.7.2 接受扁平订阅。订阅确认后，服务端约每 10 秒发一次 `{"type":"ping"}`，客户端直接回 `{"type":"pong"}`。带 `payload.nonce` 的协议仍要求原样回传 nonce。较早服务通过 `GET /sessions/{id}/status` 返回 `busy`；2.7.2 在 `GET /sessions/{id}` 返回会话标识与 `activity`。客户端核对标识后，将 `turn`、`background` 视为工作中，`idle` 视为已停止。[2.7.2 心跳实现](https://github.com/MoonshotAI/kimi-code/blob/56145f849caa305d42acd09b67fb65d11146f887/packages/kap-server/src/protocol/ws-control.ts) · [2.7.2 会话路由](https://github.com/MoonshotAI/kimi-code/blob/56145f849caa305d42acd09b67fb65d11146f887/packages/kap-server/src/routes/sessions.ts)

已打开的会话在发送后、运行事件转静或任务结束时，可以重新读取最近两轮，将遗漏的回复合并到原列表。较晚返回的历史页保留请求期间收到的新流式正文。读取失败会退避重试，向前翻页仍使用原来的游标。历史 REST 仅提供阅读内容，审批与可写状态来自实时订阅。写请求由用户操作触发，每次只提交一次。已有会话配置只提交实际变化，并读回检查。

这些接口属于官方产品内部协议。1.x 的真实账号只读验证覆盖 transcript 会话和历史。对 2.7.2 的续聊验证使用官方服务程序、隔离会话与合成模型，覆盖正常回复、跨心跳等待、遗漏增量和结束事件的情形。

## 依赖

Cargo.lock 固定网络、TLS、QR、字体和编解码依赖。设备使用 glibc、系统 CA、Noto CJK、libpinyin ABI 15，以及 libpulse-simple 或 ALSA 音频设备。桌面入口按需载入 SDL2。ARM64 包在构建时核对 ELF 实际引用的 glibc 版本，并随包提供第三方许可。Python 与 Pillow 用于构建字模、打包和离线测试。

## 检查

`bash scripts/dev.sh test` 执行 Rust 双协议、读写保护、参考回归和安装包检查。`bash scripts/dev.sh smoke` 检查内屏文件、物理格式按键事件及 SDL 窗口。Linux 上可给 `tests/smoke_rust.py` 加 `--isolated` 验证网络一直未返回时的交互。真实内屏的隔离演示入口是 `scripts/device_smoke.py`。
