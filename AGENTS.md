# AIRead 项目归档

用户的统一归档库为 `D:\A_GPT\GPT-BackUp\GPT-AIRead\YYYY-MM\`。工作区和 `dist` 用于开发与交付，D 盘的独立 ZIP 用于版本恢复。

- 正常的 Windows 打包入口 `desktop/build.ps1` 会在生成安装程序后归档源码和安装包。手工封包或复制到 `dist` 的版本也须调用 `desktop/archive_release.py` 登记实际交付文件。
- 台本、录音、离线制作包等独立交付和需要保存的修改前状态，通过同一工具的 `--plan` 入口按实际范围归档。计划列明来源、包含项和排除项。日期使用本次归档的北京时间。
- 交付前核对归档路径、校验结果和索引，在项目 CHANGELOG 中登记。清理原件须按用户明确授权的清单执行。
