# 云端运行指南

把 WeLearn 工具搬到服务器上跑，用浏览器（含手机）操作账号密码、选课程章节、看实时日志。

## 为什么能这样拆

`core/` 四��文件（`api.py` / `crypto.py` / `account_manager.py` / `batch_manager.py`）**完全不 import PyQt5**，实测：

```bash
python -c "import sys; sys.path.insert(0,'.'); from core.api import WeLearnClient; print('PyQt5' in sys.modules)"
# False
```

所以云端不需要搬桌面环境，只需要把 `ui/workers.py` 里的 QThread 换成普通函数：

| 桌面版 | 云端版 |
|---|---|
| `LoginThread` | `cloud/runner.py: login()` |
| `CourseThread` | `list_courses()` |
| `UnitsThread` | `list_units()` |
| `StudyThread` | `run_homework()` |
| `TimeStudyThread` | `run_time()` |

界面换成 FastAPI + 单页 HTML，账号落到 `~/.auto-welearn/accounts.json`（0600）。

## 本地先跑通

```bash
cd Auto_WeLearn-Mod
python -m pip install -r cloud/requirements-cloud.txt   # 或用 uv sync --extra cloud

# 自检：不需要真实账号，用假客户端验证执行器与任务状态机
python -m cloud.selftest

# 起服务
AUTOWL_PORT=8848 python -m cloud.server
# 打开 http://127.0.0.1:8848
```

自检应输出 14 个 `PASS`、0 个 `FAIL`，最后一行 `全部通过`。

## 部署到 Linux 云主机

### 0. 先确认服务器能访问平台

这是整件事的前置条件，先测再装：

```bash
curl -sS -o /dev/null -w 'welearn %{http_code} %{time_total}s\n' https://welearn.sflep.com/
curl -sS -o /dev/null -w 'sso     %{http_code} %{time_total}s\n' https://sso.sflep.com/
```

- `welearn` 要 200；`sso` 根路径 404 是正常的（它是接口域名）。
- 延迟 > 1s 或连接超时，说明这台机器到国内教育网链路不好，换机房（优先国内节点）。
- **注意**：机房 IP 段可能被平台风控。**先拿一个测试账号单独跑一节**，确认能登录、能提交，再上批量。这一步跳过，后面所有排查都会变成瞎猜。

### 1. 建用户与目录

```bash
sudo useradd -r -m -d /opt/auto-welearn -s /usr/sbin/nologin welearn
sudo -u welearn git clone https://github.com/DawnTau/Auto_WeLearn-Mod.git /opt/auto-welearn
cd /opt/auto-welearn
sudo -u welearn python3 -m venv .venv
sudo -u welearn .venv/bin/pip install -r cloud/requirements-cloud.txt
```

### 2. systemd

```bash
sudo mkdir -p /var/lib/auto-welearn
sudo chown welearn:welearn /var/lib/auto-welearn
sudo chmod 700 /var/lib/auto-welearn

sudo cp cloud/deploy/auto-welearn.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now auto-welearn
systemctl status auto-welearn --no-pager
journalctl -u auto-welearn -n 20 --no-pager
```

看到 `Uvicorn running on http://127.0.0.1:8848` 即成功。

### 3. 对外访问（二选一）

**A. Nginx + HTTPS + Basic Auth**（公网可用）

```bash
sudo apt install nginx apache2-utils
sudo htpasswd -c /etc/nginx/.htpasswd 你的用户名     # 交互输入密码
sudo cp cloud/deploy/nginx.conf /etc/nginx/sites-available/auto-welearn
sudo ln -s /etc/nginx/sites-available/auto-welearn /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d welearn.example.com
```

**B. Tailscale**（不暴露公网，最省事）

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
# 手机装 Tailscale 登录同账号，直接访问 http://<tailscale-ip>:8848
```

方案 B 不需要证书、不需要开 443，适合只有自己用。此时把 service 里的 `AUTOWL_HOST` 改成 `0.0.0.0`（仅监听 tailscale 网卡更安全，可用 `AUTOWL_HOST=<tailscale-ip>`）。

## 三种输入账号的方式

| 方式 | 场景 | 操作 |
|---|---|---|
| 单条表单 | 临时加一个 | 顶部三个输入框 + 添加 |
| 批量粘贴 | 一次十几个 | 展开「批量导入」，直接粘 `用户名,密码,昵称` 多行 |
| 已有 txt/csv | 从桌面版导出过 | 把文件内容全选粘贴进批量框（重复用户名自动跳过） |

账号存在服务器 `~/.auto-welearn/accounts.json`，**明文密码**——WeLearn 登录需要原文做时间戳加密，存不了哈希。所以：

- 文件权限 0600、目录 0700，systemd 已用 `StateDirectoryMode=0700` 兜住
- 不要把 `accounts.json` 提交进仓库（`.gitignore` 已排除）
- 别把控制台裸奔在公网：至少 Basic Auth 或 Tailscale
- 想再加一层，设 `AUTOWL_TOKEN=随机口令`，页面会提示输入

## 常用操作

```bash
# 看实时日志
journalctl -u auto-welearn -f

# 改配置后重启
sudo systemctl restart auto-welearn

# 备份账号表
sudo cp /var/lib/auto-welearn/accounts.json ~/accounts-$(date +%F).json
```

## 已知限制

1. **一个账号同一时间只能一个任务**。接口会返回 409；如果本地桌面版也在跑同一账号，会互相挤掉 session。
2. **进程重启会丢登录态**。账号表还在，但要重新登录（接口会自动登录，无感）。
3. **任务日志只存内存**，上限 6000 行，进程重启即清空。要长期留档就重定向 journald 或用 `journalctl`。
4. **没有多用户/权限体系**。这是单用户控制台，多人用请各自部署或加反向代理层鉴权。
5. **刷时长仍受平台 1800 秒上限约束**，和桌面版一致。

## 自动更新（Windows 服务器）

服务器上挂着计划任务 `WeLearnUpdate`，每 5 分钟跑一次 `C:\auto-welearn\update.ps1`：

1. 查 GitHub 上 `main` 的最新 commit SHA
2. 和本地 `.deployed-sha` 比对，没变化直接退出（幂等）
3. **有任务在跑就跳过本轮**，不打断用户
4. 下载 zip 覆盖代码，保留 `run.bat` / `.venv` / 数据目录
5. 重启服务并做健康检查

日志在 `C:\auto-welearn-data\update.log`。

服务器上没有装 git —— 用 `codeload` 的 zip 加 `robocopy` 覆盖，省一套工具链。

手动触发一次：

```powershell
schtasks /run /tn WeLearnUpdate
```

停用：

```powershell
schtasks /delete /tn WeLearnUpdate /f
```

**前提：改动必须先推到 GitHub。** 本地改了不推，服务器拉不到。