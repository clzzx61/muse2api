# Muse2Api (muse.ai 批量自动注册、账号池与接口服务)

基于 [`duwqijlk/muse-protocol`](https://github.com/duwqijlk/muse-protocol) 纯 HTTP 协议链路实现，集成独立管理控制台（WebUI）、粘性代理调度、多接码源与邀请码裂变池，专用于 **`muse.ai`** 的批量注册、会话激活、邀请码兑换与自有码自动回收；注册成功的账号进入账号池，通过 OpenAI 兼容的接口供其他项目使用。

> [!IMPORTANT]
> **节点地区建议**：请优先使用 **日本 (JP) 代理节点**（免绑卡直接通过引导）；非开放地区引导后会进入 `waitlist` 候补状态。

---

## 一、核心功能

1. **纯 HTTP 浏览器对齐协议栈 (`musepy/` + `auth_flow.py`)**
   - `GET /`：按真实 Chrome 跨站重定向规则跟随 `aymh` 跳转链路，获取 `datr` / `ig_did` 等基础 Cookie，并校验客户端态标识。
   - `POST /api/auth/native/restart`：生成全程共用的 `X-Hatch-Waterfall-Id` 并获取 `csrf_token`。
   - `POST /api/auth/native/send-otp` + 幂等 OTP 轮询（`mail_providers/`）：支持本地 `4173` iCloud 中转工作台、`[{"otp","time"}]` 标准化 JSON 源、第三方中转链接、Cloudflare Temp Mail 及 Outlook IMAP/Graph。
   - `POST /api/auth/native/confirm-otp`：自动提取服务端动态 `tos.content_version`。
   - `POST /api/auth/native/register-completion`：自动生成成年日本用户档案，成功后**立即早落盘**核心凭证（`frl_account_id`、`frl_access_token`、`hatch_sess`）。
   - `POST auth.meta.com/hatch/session/bootstrap/`：手动跟随受信 3xx 跳转，离线解析 Next Flight 动态披露（`disclosureText` / `disclosureVersion`）与地区状态门。
   - `POST /api/hatch/accept-tos` + `vm/wake` + `stateful-sharing`：激活 Hatch 会话并唤醒云端 VM。
   - `POST /api/hatch/invite-code/redeem` + `POST /api/hatch/invite`：兑换池内邀请码并取回本账号专属 `own_code`，支持**自动入池裂变（1 裂变 30）**。

2. **Sticky 代理调度与停批保护 (`webui/auto_loop.py`)**
   - Worker 独占认领代理节点，兼容 `host:port:user:pass`、`http://`、`socks5://`（自动转远端 DNS `socks5h://`）。
   - 支持 `max_per_ip` 成号计数轮换；发码前传输层失败自动黑名单并同邮箱换代理重试（最多 3 次）。
   - 遇 `region_waitlist`、服务端拒绝或邀请码耗尽自动暂停并推送告警横幅，防止烧号。

3. **Vue 3 + Element Plus 管理后台 (`webui/`)**
   - 仪表盘、邮箱导入与同步、邀请码池管理、单次注册实时日志流、全自动批量调度、已注册账号存货检测与补兑/导出、代理池测试与管理。
   - 账号池、API 密钥、任务记录、媒体库（见第四节）。

4. **账号池服务与 OpenAI 兼容接口 (`museapi/` + `musepy/gateway/`)**：见第四节。

---

## 二、快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

如需重新构建前端静态资源：

```bash
cd webui/frontend
npm install
npm run build
```

### 2. 启动控制台

```bash
python start_webui.py --port 8766
```

启动后访问：`http://127.0.0.1:8766`

（Windows 环境也可直接使用根目录下的 `启动服务.bat` / `停止服务.bat`。）

### 3. 本地 iCloud 邮箱同步（可选）

如果同级目录运行了本地 iCloud 隐藏邮箱服务（默认 `../icloud/data/workbench.db`，可通过环境变量 `ICLOUD_DB_PATH` 覆盖）：

```bash
python import_icloud.py --limit 10
```

脚本仅领取尚未分配取件密钥的新邮箱（`token_hash IS NULL`），不会覆盖其他系统已使用的密钥。

---

## 三、离线测试

全部测试只连接本机模拟服务，不访问 Muse，也不会发起注册：

```bash
python tests/run_all.py
```

| 测试文件 | 内容 |
| --- | --- |
| `test_onboarding_smoke.py`、`test_runner_smoke.py`、`test_webui_smoke.py` | 原有注册流程的冒烟测试 |
| `tests/test_pool_session.py` | 账号表、账号池调度、续期与唤醒、定时续期、密钥、任务、媒体 |
| `tests/test_gateway.py` | 数据编解码、加密握手、通道客户端与本机模拟网关的端到端流程 |
| `tests/test_api.py` | 消息转换、任务队列、对外接口与管理接口 |

---

## 四、账号池服务与对外接口

注册成功的账号会直接进入账号池，通过 OpenAI 兼容的接口提供给其他项目使用。
整个服务只有一个进程、一个数据库、一个管理界面。

### 结构

| 路径 | 作用 |
| --- | --- |
| `musepy/gateway/` | Muse 直连通道（不依赖浏览器）。`upstream.py` 集中了全部 Muse 相关常量，Muse 变动接口时只改这个文件 |
| `museapi/session.py`、`keepalive.py` | 账号续期与唤醒、后台定时续期 |
| `museapi/pool.py` | 账号池调度：租用、归还、冷却、失效 |
| `museapi/drivers/` | 对接层：直连实现与离线模拟实现 |
| `museapi/jobs.py` | 任务队列与结果文件 |
| `museapi/routes_v1.py` | 对外接口（`/v1`） |
| `museapi/routes_admin.py` | 管理界面接口（`/api/pool`、`/api/keys`、`/api/jobs`、`/api/media`） |

### 账号池

- 注册成功时保存所用代理、浏览器指纹和完整 Cookie，后续续期与对话都沿用，保证出口一致。
- Muse 会轮换下发新的 Cookie，服务默认每 6 小时自动续期一次并把新 Cookie 写回。
- 账号状态：可用、冷却中、会话失效、已停用、无会话。冷却时间过后自动恢复可用；会话失效的账号续期成功后恢复。
- 管理界面的「服务 / 账号池」页可以手动续期、停用、调整单账号并发上限和续期间隔。

### 接入其他项目

1. 在「服务 / API 密钥」页新建密钥，明文只显示一次。
2. 其他项目按 OpenAI 格式调用，地址是 `http://127.0.0.1:8766/v1`，请求头带 `Authorization: Bearer <密钥>`。

```bash
# 对话（支持 stream: true）
curl http://127.0.0.1:8766/v1/chat/completions \
  -H "Authorization: Bearer msk_你的密钥" -H "Content-Type: application/json" \
  -d '{"model":"muse-chat","messages":[{"role":"user","content":"你好"}]}'

# 生图
curl http://127.0.0.1:8766/v1/images/generations \
  -H "Authorization: Bearer msk_你的密钥" -H "Content-Type: application/json" \
  -d '{"prompt":"一只坐在沙发上的猫","size":"1792x1024"}'

# 生视频（异步）：先创建任务，再用返回的 status_url 查询
curl http://127.0.0.1:8766/v1/videos \
  -H "Authorization: Bearer msk_你的密钥" -H "Content-Type: application/json" \
  -d '{"prompt":"海边的日落","seconds":6}'
```

| 用途 | 路径 |
| --- | --- |
| 模型列表 | `GET /v1/models`（`muse-chat`、`muse-image`、`muse-video`；`gpt-4o`、`dall-e-3` 等常用模型名会自动映射） |
| 对话 | `POST /v1/chat/completions`，响应里的 `muse_conversation_id` 可用于续聊 |
| 生图 | `POST /v1/images/generations`，支持 `url` 与 `b64_json` 两种返回 |
| 生视频 | `POST /v1/videos` 创建，`GET /v1/videos/{任务编号}` 查询 |
| 结果文件 | `GET /v1/media/{文件名}`，请求头带密钥，或用 `?key=<密钥>` |

- 防重复提交：请求头 `X-Request-Id` 或请求体 `request_id`，同一密钥的相同编号只执行一次。
- 并发：后台任务线程数默认 2，可在「账号池」页的设置里调整，重启服务后生效。

### 风控处理

遇到 Muse 返回的信号时按下面的方式处理，不做自动重试：

| 信号 | 处理 |
| --- | --- |
| 要求重新登录（连续两次认证失败） | 账号标记为会话失效，续期成功后恢复 |
| 额度用尽 | 冷却 1 小时 |
| 要求额外验证 | 冷却 30 分钟 |
| 判定异常行为 | 冷却 6 小时 |

### 尚未验证的部分

直连通道的协议来自公开实现，**尚未用真实账号验证**。首次使用前请先确认：
会话有效、能取到连接令牌、加密连接能建立、能发出一条消息并收到回复。
如果 Muse 已改变协议，需要按真实响应修正，改动集中在 `musepy/gateway/upstream.py`
和对应模块。若握手被要求额外验证，直连方式可能走不通。

没有真实账号时，可以设置环境变量 `MUSEAPI_DRIVER=mock` 后启动服务，
用离线模拟实现体验完整的接口流程（不会连接任何外部服务）。

第三方组件与许可声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

### 更多文档

| 文档 | 内容 |
| --- | --- |
| [docs/接口说明.md](docs/接口说明.md) | 对外接口的请求与响应格式、错误码、限制，以及管理界面接口一览 |
| [docs/开发说明.md](docs/开发说明.md) | 目录结构、调用过程、账号池状态、数据存储、离线测试、Muse 变化时的处理 |
| [CHANGELOG.md](CHANGELOG.md) | 各版本的变更记录 |
| [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) | 移植代码的来源与许可声明 |

---

## 五、免责声明

本项目仅供个人学习与协议研究使用，请严格遵守目标站点的服务条款及相关法律法规。
