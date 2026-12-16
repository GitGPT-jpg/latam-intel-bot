# 在原日报服务器单独运行微信

适用于已有 Linux 主机和 SQLite 日报库的情况。微信进程只读现有日报，不需要改原项目的配置、切换原项目的分支、重启 WhatsApp 或放行入站端口。它不运行采集、出报、管理网页或 AI 问答。若原服务已经停报，读者只能查到历史日报。

## 1. 在目标主机上检查

在云控制台核对实例和地域，通过该实例的远程连接进入主机。使用能读日报库的普通用户，后续各步保持同一用户。不要在通用云命令行或自己的电脑上部署。需要 Git、Python 3.10 以上、venv 和 pip。以下检查不读取 .env。

```bash
systemctl show latam-bot -p ActiveState -p WorkingDirectory
python3 -V
```

若服务名称不同，可直接使用已确认的日报库路径。Docker 部署时要在原机上定位对应的持久卷，切勿复制一份正在写入的数据库当作长期来源。

## 2. 准备隔离目录

```bash
umask 077
git clone --depth 1 --branch codex/weixin-clawbot https://github.com/GitGPT-jpg/latam-intel-bot.git "$HOME/latam-weixin" &&
cd "$HOME/latam-weixin" &&
python3 deploy/weixin_server.py prepare
```

脚本只在新目录安装微信所需的 Python 依赖。首先检查 latam-bot.service 的工作目录、/opt/latam-intel-bot 和 ~/latam-intel-bot 下的 data/latam_intel.db。找不到唯一数据库时会停止。数据库在其他路径时，在新目录改用以下命令并替换路径。

```bash
python3 deploy/weixin_server.py prepare --db /完整路径/latam_intel.db
```

检查输出中的最新日期是否符合预期。旧版库支持文字摘要，新版分条日报支持国家筛选和来源查询。脚本不创建或迁移原库的表，使用 SQLite 只读模式，读取已提交的 WAL 更新。原库启用 WAL 时，读者进程需要能读取对应的共享内存和日志文件。请勿将原库或凭证目录改成公共可读写。

准备命令还会检查微信两个域名。出现 403 或超时可用 `python3 deploy/weixin_server.py check` 复查。域名可达不能证明账号具备绑定资格。准备阶段不申请二维码、不绑定读者，也不安装后台服务。

### 原库没有读取权限或提示 WAL/SHM 错误

如果原服务支持 `GET /api/briefings/latest`，可以在首次准备时通过本机接口读取已发布的日报。之前的数据库检查未通过时也可直接使用下面的命令。将 8000 替换为原日报服务实际使用的端口。

```bash
cd "$HOME/latam-weixin"
python3 deploy/weixin_server.py prepare --local-api 8000
```

微信进程仅对 127.0.0.1 发起健康检查和日报查询，不跟随跳转，不访问管理接口，不需要读取原库或 .env。原服务应保持运行。看到「本机日报接口可读」后核对日期。若提示没有分条日报 API，旧版服务可能只支持数据库方式。请不要把数据库目录设为公开可写，或在服务写入期间将 SQLite 库标为不可变。

首次检查成功后，脚本会记住所选来源，不会在后台切换来源。如果日报来源检查失败，仍可独立测试微信连通性。

```bash
PYTHON_DOTENV_DISABLED=1 data/weixin-server/venv/bin/python -m weixin check --network
```

## 3. 绑定并验证

使用可信且不记录二维码和 PIN 的交互终端。在远程连接有录屏或会话审计时，应先确认记录的可见范围。不要通过无人值守的云助手命令、CI、公共日志或聊天消息收集二维码与验证码。

```bash
cd "$HOME/latam-weixin"
python3 deploy/weixin_server.py bind friend01
```

第一张是管理员实名授权码，只能由管理员本人扫码。第二张读者码只给对应的朋友。若只测试管理员本人，可用 `python3 deploy/weixin_server.py bind me --self`。已绑定其他 ClawBot 时，请先确认允许切换。详细授权流程、额度、数据存储和退订规则见[个人微信指南](weixin.md)。

绑定完成后可先在前台试运行。

```bash
python3 deploy/weixin_server.py run
```

在微信 ClawBot 依次发送「帮助」「日报」，核对最新日期、链接及要闻图卡。分条日报再发「来源 1」「图片 1」。在终端按 Ctrl+C 结束试运行。默认没有订阅，读者主动发送「订阅」后才有机会收到后续新报。发「退订」随时关闭。

## 4. 长期运行和停用

先结束前台试运行，再开启独立的 latam-weixin.service。不要在原服务同时为同一账号开启微信。

```bash
python3 deploy/weixin_server.py enable
python3 deploy/weixin_server.py list
```

普通账号使用 systemd 用户服务，可用 `systemctl --user is-active latam-weixin` 查看状态。用户退出后持续运行需要主机允许该用户的 lingering，可用 `loginctl show-user "$USER" -p Linger` 核对。脚本不修改登录策略。若用 root 运行则安装系统服务，状态检查使用 `systemctl is-active latam-weixin`。脚本不会覆盖内容不同的同名服务。

每 30 秒查看一次最新日报。启动时已有的日报不会补推。新出报只向主动订阅、仍有有效互动窗口的读者尝试投递，每人每天至多一次。停机期间错过的日报可以私聊查询。微信绑定、偏好及投递记录保存在新目录的 data/weixin-server/readers 中，需要严格保护，不要提交到 Git。

停用整个微信进程并取消自启动时执行以下命令。它保留本地绑定，不影响原日报服务。

```bash
python3 deploy/weixin_server.py disable
```

只撤销某一位朋友时运行 `python3 deploy/weixin_server.py revoke friend01 --confirm`。这会删除该朋友的本地授权和偏好，请对方也在微信侧解绑。

## 5. 升级已有的微信用户服务

使用原来的普通账号和安装目录。下例升级到微信分支最新版。若已核对具体版本，可将 FETCH_HEAD 替换成对应的提交号。

```bash
cd "$HOME/latam-weixin" &&
git fetch -q origin codex/weixin-clawbot &&
git checkout -q --detach FETCH_HEAD &&
python3 deploy/weixin_server.py prepare &&
systemctl --user restart latam-weixin &&
systemctl --user is-active latam-weixin &&
python3 deploy/weixin_server.py list
```

准备命令沿用已保存的日报来源，安装图片依赖。只重启微信服务，保留原来的绑定、关注和订阅，无需重新扫码。若准备失败，后续重启会自动跳过。不要删除 data/weixin-server。

看到 active 后在微信发「日报」。若文字正常但没收到图片，发「图片 1」，再运行 `python3 deploy/weixin_server.py list` 查看最近图卡状态。仅检查微信域名连通性无法验证上传权限。详细命令和状态含义见[个人微信指南](weixin.md)。
