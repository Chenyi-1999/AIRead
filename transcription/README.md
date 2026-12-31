# 远程转录监控与恢复

在运行语音转文字的电脑上，使用 Python 3.10 或以上运行控制服务。服务按本机配置启动一个转录进程，可查询进程是否存活、退出码、磁盘剩余空间和转录进度。授权后可以重启已经退出的转录进程。AIRead 工作室可独立使用。

## 配置转录主机

把配置放在转录电脑上，仅让服务运行账户和管理员访问。以下示例在 Windows 中使用现有 Python 转录脚本。把路径与参数替换成该电脑的实际启动命令。Linux 上填写对应的绝对路径。

```json
{
  "command": ["C:/transcription/.venv/Scripts/python.exe", "-X", "utf8", "-u", "C:/transcription/worker.py"],
  "cwd": "C:/transcription",
  "stateDir": "C:/transcription/control-state",
  "logsEnabled": false,
  "recoveryEnabled": false
}
```

`command` 的第一项是可执行程序，每个参数各占一项。让控制服务作为转录程序的唯一启动入口。使用持续运行的前台进程，等所管理的工作进程都结束后再退出。若转录原来由系统服务或计划任务拉起，应在接入时确定唯一的管理方式，避免两个入口同时运行。

如果平时启动的是 PowerShell 脚本，把 `command` 换成该机实际使用的 PowerShell、脚本绝对路径与原有参数。下面以 PowerShell 7 为例。

```json
"command": [
  "C:/Program Files/PowerShell/7/pwsh.exe",
  "-NoProfile", "-NonInteractive", "-File",
  "D:/语音转文字/开始转录.ps1",
  "-InputFolder", "D:/待转录录音"
]
```

参数路径含空格或中文时仍各写成一个 JSON 字符串。把 `cwd` 填成原来的工作目录，脚本才能找到相对路径下的配置或输入。如果原脚本依赖 PowerShell 配置文件初始化环境，先把所需初始化纳入本机启动流程。接入前在控制服务将使用的 Windows 账户下核对实际启动命令与 PowerShell 脚本执行策略。

为「查看」和「恢复」各生成一个不同的令牌，生成两次。令牌存入服务运行账户的环境变量或服务密钥配置中。

```sh
python -c "import secrets; print(secrets.token_hex(32))"
```

查看令牌使用 `AIREAD_ASR_READ_TOKEN`。需要远程启动或恢复时，将配置中的 `recoveryEnabled` 改为 `true`，并给控制服务设置 `AIREAD_ASR_OPERATOR_TOKEN`。如果需要查看转录诊断日志，将 `logsEnabled` 改为 `true`。控制服务会把标准输出和错误输出留在 `worker.log`，接口只读取末尾。默认关闭日志时会丢弃这两路输出，转录结果请由原程序保存到文件或数据库。开启前核对转录程序是否打印正文或凭据。启用日志的长任务应监测磁盘余量，并在进程退出后按保留策略移走旧日志。

在源码根目录运行控制服务。传 `--start-worker` 时由本机直接启动转录程序。也可以省略此参数，待授权后通过 API 启动。

```sh
python -m transcription.control serve --config "<本机配置路径>" --start-worker
```

## 从另一台电脑查看

控制服务监听转录主机的 `127.0.0.1:18649`。可用该主机已配置的 SSH 账户建立端口转发。以下示例中的主机名需替换为实际获准接入的目标。

```sh
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:18649:127.0.0.1:18649 user@transcription-host
```

控制电脑配置查看令牌后，可在源码根目录执行下面两条命令。

```sh
python -m transcription.control status
python -m transcription.control logs --bytes 4096
```

有恢复权限时，先从状态读取 `runId`，再用该次运行 ID 请求恢复。首次启动且状态为 `never_started` 时，使用 `--run-id none`。恢复接口调用后还需重新查询状态，确认新进程持续运行。

```sh
python -m transcription.control recover --run-id "<status 返回的 runId>"
```

API 使用 `Authorization: Bearer <令牌>`。客户端可以直接通过隧道请求以下地址。

| 请求 | 权限 | 结果 |
| --- | --- | --- |
| `GET /v1/status` | 查看或恢复 | 返回 `phase`、`runId`、PID、退出码、磁盘余量与可用的心跳 |
| `GET /v1/logs?bytes=4096` | 查看或恢复 | 返回有限的日志尾部。服务端最多读取 16 KiB |
| `POST /v1/recover` | 恢复 | JSON 正文为 `{"expectedRunId":"从状态获取的 runId"}`，首次启动使用 `null`。接受后返回 HTTP 202 与新运行状态 |

状态为 `running` 时，先看心跳和日志判断是否仍在工作。恢复接口在已有进程运行、运行 ID 变化、冷却期内或进程归属不明时拒绝启动，调用者应重新读取状态。转录从哪里继续由转录程序自己的任务目录或断点机制决定。

如果控制服务重启后显示 `unknown`，该机管理员应先在进程管理器或服务管理器核对原进程及其工作进程，再核对任务输出。确认旧进程全部退出后，关闭控制服务，保留原状态目录和日志，把 `stateDir` 改为新的专用目录，然后重新启动控制服务。转录程序可继续使用原有任务目录和断点。每组转录命令使用一个独占的状态目录。

## 让转录程序上报进度

控制服务给子进程传入 `AIREAD_ASR_STATUS_FILE` 和 `AIREAD_ASR_RUN_ID`。在任务开始、进度更新或完成时，通过同一目录的临时文件原子更新心跳。示例可放在转录程序报告进度的位置。

```python
import json
import os
from pathlib import Path

status_path = os.environ.get("AIREAD_ASR_STATUS_FILE")
run_id = os.environ.get("AIREAD_ASR_RUN_ID")
if status_path and run_id:
    path = Path(status_path)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps({"runId": run_id, "phase": "running", "completed": 2, "total": 5}),
        encoding="utf-8",
    )
    temporary.replace(path)
```

心跳的 `phase` 可填写 `starting`、`idle`、`running`、`completed` 或 `failed`。把示例计数替换成当前任务的实际进度。状态接口提供心跳距今秒数，便于结合任务平时的更新频率判断是否卡住。老转录程序可先使用进程状态和日志，接入心跳后再显示任务进度。
