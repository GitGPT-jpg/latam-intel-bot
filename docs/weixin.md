# 用个人微信读拉美日报

已有 Linux 服务器在运行日报时，建议先按[原服务器独立部署](weixin-server.md)试用。下方“管理员首次开通”用于把微信接入主服务。两种运行方式选一种，避免重复接收。

适合邀请少量朋友使用。每人扫码绑定自己微信里的 ClawBot，可以私聊查日报、看出处、定制关注范围和退订。朋友不用安装 OpenClaw、注册企业微信或提供模型密钥。

本项目按腾讯公开的 [ClawBot 3.x 协议](https://github.com/Tencent/openclaw-weixin/blob/main/docs/protocol_zh_CN.md) 实现 Python 文本客户端。程序从服务器向微信发起 HTTPS 长轮询，无需公网回调。腾讯的[他人绑定流程](https://github.com/Tencent/openclaw-weixin/blob/main/docs/release-notes-bot-realname-auth_zh_CN.md)仍属预发布能力。可用性取决于微信客户端、账号资格、网络和平台当前规则。这里没有接管普通个人微信号、自动加好友或群聊功能。

## 先看效果

在仓库根目录用 Python 3.12 运行。已有虚拟环境可跳过第一行。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m weixin demo
.venv/bin/python -m weixin demo '给我来一份拉美日报' '第2条' '关注 巴西' '日报'
```

演示使用临时数据库和虚构资料，不联系微信或模型。退出后自动清理。以下连通性检查仅访问两个微信域名的根地址，不发送账号信息或申请二维码。

```bash
.venv/bin/python -m weixin check --network
```

运行主机需能直接通过 HTTPS 访问 weixin110.qq.com、ilinkai.weixin.qq.com 和微信返回的区域服务地址。若看到代理拒绝、403 或超时，请先检查运行主机的网络。域名可达仍需扫码验证账号权限。

## 管理员首次开通

1. 在可信主机上准备项目的 .env 文件。保留已有配置。新安装可运行 `cp -n .env.example .env`，用 `chmod 600 .env` 保护它。
2. 首次试用建议先关闭定时任务，避免同时触发现有 WhatsApp 推送。绑定和收发需要显式启用微信，并关闭全局演练模式。这个全局开关也会放开其他已配置渠道的真实调用。在共享生产实例上请沿用原有调度配置或使用独立试用实例。

```dotenv
WEIXIN_ENABLED=true
WEIXIN_STATE_DIR=./data/weixin
WEIXIN_AI_DAILY_LIMIT=10
DRY_RUN=false
SCHEDULER_ENABLED=false
```

3. 运行服务。CLI 和服务使用同一系统用户、工作目录和持久化数据卷。每个账号只运行一个接收进程。已有生产服务时请重启原服务，避免开第二个进程。阅读页及其 API 仍无读者鉴权，默认只监听本机。

```bash
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 3000 --workers 1
```

4. 在另一个可信终端中，每位朋友使用一个代号。终端会依次显示两个码。

```bash
.venv/bin/python -m weixin bind friend01 --live
```

   - **管理员码**仅限运营者用已完成微信支付实名的本人微信扫码，不能转发。授权成功后才会申请下一个码。
   - **读者绑定码**只给本次受邀朋友。命令会显示临时 reader.png 的路径，适合单独分享给对方。请勿分享整个终端截图。命令结束时会清理本机临时文件。谁完成扫码谁就获得查看已存日报的权限，请先核实收件人。
   - 若微信要求 PIN，请扫码者本人在可信终端输入本次绑定 PIN。无需交出微信密码或短信验证码。无法安全输入时取消操作。二维码失效、拒绝授权或返回异常都会停止绑定。
   - 若朋友已经连接其他 ClawBot 服务，请先确认允许更换。只绑定管理员本人时使用 `bind me --self --live`。请勿用本人模式代替他人授权流程。

5. 请朋友在微信 ClawBot 发送「帮助」，再发「日报」。服务会自动识别新绑定。新库还没有日报时会如实提示。更新配置并重启服务后，设置 `SCHEDULER_ENABLED=true` 可恢复自动采集和出报。默认北京时间 08:00 开始补采，生成后分发，完成时间受网络和模型影响。手动触发日报也会向符合条件的已订阅读者推送。

## 给朋友的简短说明

> 绑定后在微信 ClawBot 给我发「日报」，发「第2条」展开内容，发「来源 2」查原文。发「关注 巴西 墨西哥」只看相关消息，发「全部」临时看完整目录。想要早报就发「订阅」，随时可发「退订」。消息窗口过期后，发「日报」即可再查。

| 发给助手 | 会发生什么 |
| --- | --- |
| 你好、帮助 | 查看用法和 AI 数据说明 |
| 日报、最新 | 查看最近一期，标题标注真实日期 |
| 今天、昨天、2026-01-15 | 查看指定日期，缺报时不会拿旧报代替 |
| 详情 2、来源 2 | 沿用最近一次展示的日报日期，查看原始编号对应的内容 |
| 关注 巴西 汽车、我的关注、取消关注 | 保存、查看或清空筛选。最多五个关键词，匹配其中一个即可 |
| 订阅、退订 | 选择是否接收定时日报。绑定默认不推送 |
| 开启AI、关闭AI、清空对话 | 单独选择是否启用模型，可随时清空上一轮问答 |

### 使用边界

- 提问仅查询已保存的资料。模型仅接收当期入选来源的标题、有限摘要、问题和本读者同一期上一轮问答，不能使用系统工具。答案只允许引用已登记的来源编号，程序补上链接。编号有效不代表事实已核实。资料不足时会提示或回退到本地检索。
- 模型问答沿用现有 DEEPSEEK_API_KEY、DEEPSEEK_BASE_URL 和 LLM_MODEL。没有密钥可用资料摘录和本地命令。每天每人默认最多 10 次模型请求，失败请求也计入。设为 0 可全局关闭微信 AI。请事先告知朋友模型提供商和数据用途。
- 定时推送需要主动订阅、有效会话和本期可用素材。参考 [PushPlus](https://www.pushplus.plus/doc/channel/clawbot.html) 和 [WxPusher](https://wxpusher.zjiecode.com/docs/) 的渠道说明，本项目保守采用最近 24 小时有互动、每次激活最多 10 条的本地限制。此处不依赖这两家服务，实际限制由微信决定。超过窗口会跳过，不能保证连续多日自动触达。
- 同一读者每天最多尝试一次主动日报。同一条入站消息按账号和消息 ID 去重。发送超时或进程意外退出时保留不确定状态，避免自动重复发送。需要补看时主动发「日报」。周报继续使用原 WhatsApp 渠道。

## 管理与退出

```bash
.venv/bin/python -m weixin list
.venv/bin/python -m weixin revoke friend01 --confirm
```

列表只展示本地代号、互动和订阅状态、最近日报处理结果。accepted 表示接口受理，rejected 表示拒绝，uncertain 表示未确认。没有读者已读回执。撤销会删除本地凭证、偏好、问答和事件记录。请朋友同时在微信侧解绑，已发出的请求无法撤回。切换 `WEIXIN_ENABLED=false` 并重启可停用整个微信入口，不影响 WhatsApp。

微信状态独立保存于 WEIXIN_STATE_DIR 下的 friends.db。专属目录权限 0700，数据库权限 0600。库内含明文令牌、微信标识、上下文、可选的上一轮问答、订阅和去重记录。不要放在静态文件目录或公共共享盘。建议使用加密磁盘，限制备份权限。去重记录在新消息到来时清理超过 30 天的条目。用户主动关闭 AI 或清空对话后不会再保留上一轮问答。

## 验收

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
PYTHON_DOTENV_DISABLED=1 DRY_RUN=true SCHEDULER_ENABLED=false .venv/bin/python -m pytest -q
.venv/bin/ruff check .
```

自动化测试使用模拟上游和临时数据库。上线前用两个同意参与的账号分别订阅和退订，确认两个读者的筛选结果、上一轮问答和用量互不影响。验证只有已订阅且仍处于窗口内的账号收到一条当日日报，撤销后不能继续查询。避免在无人值守日志中记录绑定二维码、PIN 或令牌。
