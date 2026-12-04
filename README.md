# OpenDCAI 课题组工作台

## Vue + FastAPI（8888 测试环境）

新前端在 `frontend/`，由 Vue 3 + Vite 构建；`api.py` 是 FastAPI ASGI 入口，提供同源 `/api` JSON 接口并托管前端构建。SQLite 数据、已有密码和登录会话不需转换。原后台仍可使用 Flask 版本。

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-api.txt
(cd frontend && npm ci && npm run build)
OPENDCAI_DEMO=1 .venv/bin/python -m uvicorn api:create_app --factory --host 127.0.0.1 --port 18654
```

本地联调可在 `frontend/` 运行 `npm run dev`，Vite 将 `/api` 转发到本机 `18654`。运行 API 测试前需构建前端，并安装 `httpx==0.28.1`；执行 `.venv/bin/python -m unittest discover -s tests -p test_api.py -v`。

部署保持原 Caddy 入口和测试数据库：将构建和独立虚拟环境放入 `http-test/api-release`，使用 `opendcai-http-test-app-vue-fastapi.conf` 作为原测试应用服务的 systemd drop-in。不切换原后台，不把真实资料移入 HTTP 测试库。

## 原版工作台

## API 经费审批

- 登录后从「API 经费」进入。职级映射：`senior` 是 leader，`admin` 是老师，`minor` 是普通学生，`intern` 是仅可访问本人负责或参与项目的实习生。所属 leader 与原导师关系分别管理。
- 老师在 `/funding/settings` 填写小额上限、中额上限与总预算，并给普通学生和实习生指定所属 leader。配置后即可提交，之前可保存草稿。评审 7 天、补充 14 天，项目累计窗口 30 天，由代码定义。分档按本次和项目累计金额计算。
- 经费申请填写金额和起止日期，参与人及备注选填。详情页支持为草稿上传 PDF/JPEG/PNG，也保留历史申请材料。申请者及其所属 leader 强制回避。
- 预占、批准和人工登记在数据库中使用整数最小货币单位。登记整笔发放时自动使用待发金额。审批结果、发放和消耗分别记录。
- 经费使用新增的 `funding_*` 表；FastAPI 启动时幂等初始化，不变更原账号。测试机系统 SQLite 3.45.1 使用回滚日志模式；部署方确认 SQLite 已修复 WAL-reset 问题后，可用 `OPENDCAI_SQLITE_JOURNAL=WAL` 恢复 WAL。切换日志模式前停止该库其他连接并备份。
- 服务器版单独启用 `opendcai-funding-worker.timer`（每分钟截止结算和提醒）与 `opendcai-funding-backup.timer`（每天北京时间 03:30，保留 14 天）。备份包含数据库内附件；配置和会话密钥需经授权单独备份。异地备份目标尚未配置。
- SMTP 默认关闭。维护者可按 `funding.env.example` 填写私有配置（文件权限 `0600`），API 与 worker 使用相同环境。测试站仅用测试邮箱；邮件发送不处于审批事务内，不发送评审内容。
- 可选容器部署：预先创建服务 UID/GID 可写的 `instance/`，运行 `docker compose -f compose.funding.yaml build web`，然后 `docker compose -f compose.funding.yaml run --rm web flask --app app init-db`、`docker compose -f compose.funding.yaml run --rm web flask --app app provision-admin`，最后 `docker compose -f compose.funding.yaml up -d`。公网正式使用时为本机反代配置可信 HTTPS。
- 恢复：停 API 和 worker，先保存现库快照，把通过完整性检查的备份恢复到新的隔离目录演练。核对账号、审批和发放平台记录后再替换数据库；不要重放已经完成的发放和邮件任务。
- 当前不包括二期的自动额度/消费同步，也未实现预算周期、个人临时额度例外、项目合并核算或个人筛选收藏。

这是一个组内成员名录。学生可直接提交注册申请，无须邀请码。审批通过且登录后，可查看其他在册成员，并编辑自己的学校、学院、实习地点、个人主页、论文发表、Mentor 和运维标签。成员名录和详情只显示中文姓名，登录 ID 不对组员展示。职能标签不授予管理权限。`zhangwentao` 可审批注册申请、查看成员资料，以及停用和恢复学生账号。

成员职级为 `admin`、`senior`、`minor`、`intern`。`admin` 保留给 `zhangwentao`；注册时填写申请职级、导师登录 ID 和导师职级。导师须为启用且已通过审批的账号：`intern` 的导师是 `senior` 或 `minor`，`minor` 的导师是 `admin` 或 `senior`，`senior` 的导师只能是 `admin`。只有管理员可以调整职级和导师。原账号不必重新注册。

在 `/approvals`，管理员或任一有资格的 `senior` 通过一次即完成入组审批。若 `intern` 的导师是 `minor`，`senior` 审批权仅属于该导师上一级的 `senior`，管理员亦可审批。没有这条审批链时，管理员须先补齐上级或调整申请导师。成员移出通过后停用账号、撤销会话并保留资料；`senior` 只处理自己指导链里的 `minor` 或 `intern`，且不能审批自己提交的移出申请。经费审批暂未启用。

## 访问与管理员登录

系统常驻运行在服务器上，应用只绑定回环地址，不直接对公网开放。在有权限的客户端运行以下命令，保持 SSH 会话打开，然后访问 `http://127.0.0.1:18643/`：

```sh
ssh -N -L 127.0.0.1:18643:127.0.0.1:18643 -p 22 ubuntu@119.45.54.221
```

1. `zhangwentao` 由部署程序预置。管理员在 `/login` 用该 ID 和初始密码直接登录，会自动进入 `/admin`，不需要注册或激活。
2. 授权维护者从服务器的 `/data/workspace/Mengzimo/instance/zhangwentao-initial-password.txt` 读取初始密码，通过私密渠道交给管理员。文件权限为 `0600`。管理员在后台点击「修改密码」后，原密码和旧会话失效，初始密码文件会自动清除。
3. 学生在 `/register` 填写中文姓名、设置密码，可选填学校和学院供核对。提交后记下系统生成的拼音登录 ID；同拼音自动加数字，多音字可手填正确拼音。原账号不用重新申请；旧 ID 尚未转成拼音的学生，仍可用旧 ID 和密码登录一次并补填中文姓名。
4. 管理员在 `/admin#applications` 核对申请人的身份，再点击「通过」或「拒绝」。通过后学生可用注册时设置的密码登录；未通过的申请人不能进入系统，也不会出现在名录。
5. 不要分发服务器的 SSH 凭据。多人访问请使用课题组私网/VPN，或在网络侧放通授权范围并配置受信任的 HTTPS 入口。

如需找回管理账号，维护者在 SSH 终端运行 `.venv/bin/flask --app app reset-admin-password`；旧会话随即撤销。

## 正式 HTTPS 入口

项目附带独立的 Caddy 反向代理和 Gunicorn 服务。两条入口使用同一份 `instance/workspace.sqlite3`，无需复制账号、审批或资料。原回环服务可保留作为维护入口。

正式切换前先轮换已经披露过的管理员密码，并为公网 IP 或域名配置浏览器信任的证书。将证书链和私钥放在服务账户可读的私有目录，确保自动续期；续期完成后重启 `opendcai-https.service` 以重新加载证书。不要把测试用的自签证书作为正式证书。

创建仅维护者可读的 `instance/https.env`，设置 `OPENDCAI_HOSTS` 为证书对应的单个 IP 或域名，`OPENDCAI_TLS_CERT` 和 `OPENDCAI_TLS_KEY` 为证书链和私钥的绝对路径。Caddy 默认仅监听回环地址；可设置 `OPENDCAI_EDGE_PORT=18651` 在服务器本机验收。验收后停止占用 8888 的静态预览，设置 `OPENDCAI_EDGE_BIND=0.0.0.0` 和 `OPENDCAI_EDGE_PORT=8888`，再启用正式入口：

```sh
systemctl --user link "$PWD/opendcai-https-app.service"
systemctl --user enable --now "$PWD/opendcai-https.service"
```

部署后从外网验证 `https://实际主机:8888/login`，确认浏览器认可证书且未登录不能访问后台或成员页。若证书尚未就绪，请保留原回环服务，不要把真实应用直接挂在明文 HTTP 端口。

## 安装及服务维护

在 `/data/workspace/Mengzimo` 下执行：

```sh
umask 077
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/flask --app app init-db
.venv/bin/flask --app app provision-admin
.venv/bin/python -m unittest discover -s tests -v
systemctl --user enable --now "$PWD/opendcai-workspace.service"
```

- 状态：`systemctl --user status opendcai-workspace.service`
- 日志：`journalctl --user -u opendcai-workspace.service -n 50`
- 更新代码后：安装 `requirements.txt` 中的依赖并执行 `.venv/bin/flask --app app init-db`，再重启服务。旧邀请码会失效，已有账号和资料保留。重复执行 `provision-admin` 不会修改已有管理员密码。
- 数据与会话密钥位于 `instance/`。请使用 SQLite 的在线备份机制（例如 `.backup`），或停服务后备份；不要在运行时只复制数据库主文件。把备份当作组内个人资料处理。
- 如接入 HTTPS 反向代理，保留应用端的回环绑定，在服务环境设置 `OPENDCAI_HTTPS=1` 和 `OPENDCAI_HOSTS=实际域名或 IP`。仅在一个可信代理会覆盖 `X-Forwarded-For`、`X-Forwarded-Proto` 且 Flask 不能被外部绕过直连时设置 `OPENDCAI_TRUST_PROXY=1`。当前模式下未配置组员网络入口。
