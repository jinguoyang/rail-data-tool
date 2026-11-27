# 车辆原始数据工具 2.1.0

车辆原始数据工具分为三个同级模块。数据下载承接原 Web 下载与管理功能，数据分析承接原桌面分析功能，协议编辑器统一维护协议头、线路协议和站点同步。线路协议可按城市筛选，版本列表同时显示导入日期和协议自身的版本。旧记录缺少导入时间时标记为“历史日期未知”。


- **Windows 桌面包**在 release/Windows-车辆原始数据工具-2.1.0.zip。解压到可写目录，运行 RailDataTool.exe。保留同级的 _internal、protocols 和 header-presets.json。
- **服务器包**在 release/车辆原始数据-Agent-2.1.0.zip。部署、升级和恢复说明见 [Agent 说明](agent/README.md)。
- **源码**见 release/车辆原始数据工具-2.1.0-源码.zip。也可浏览 [桌面端](desktop/) 和 [Agent](agent/)。两套旧版见 [1.0.0 归档及 SHA-256 清单](baseline-1.0.0/)。
- **覆盖与验证**见 [功能对照与验收](功能对照与验收.md)。发布包校验值在 release/SHA256SUMS。

## 下载和分析

在「数据下载 → 站点管理」点击「新建站点」，填写已有 Agent 的 HTTP(S) 地址或 SSH 连接参数，点击「创建连接」即可保存并测试。需要部署 Agent 时，选择 SSH，填写服务器、用户名与密码、部署目录和通讯端口，默认端口为 8099。“推送安装并注册”使用桌面包内的 agent-package.zip，通过 SSH 安装并注册 systemd 服务。安装前可在“站点配置”修改根目录、保留策略和磁盘告警。首次部署成功后界面显示管理口令。

“导入已有 Agent”读取指定部署目录中的配置和 SQLite，以服务器的实际端口注册，支持导入已停止的服务。“服务检测”检查 systemd 状态和主进程、Agent HTTP 接口及启用线路的 HDFS 根目录。“拉起服务”启动后再次检测。删除默认为取消本机注册，勾选完全卸载后会显示将删除的服务器、服务文件和数据目录，确认后执行。

部署服务器需要 systemd、Python 3.9+、Java 和本线路 Hadoop 配置。SSH 账号安装、拉起及卸载系统服务需要相应 sudo 权限。服务器主机密钥须事先核对并登记在本机 known_hosts。

连接后进入「新建任务」，选择线路、HDFS 路径、报文时间与格式。可先估算文件数和大小，或用相同条件试读样本。任务提交后在「任务记录」查看进度、复用条件或保存 ZIP。桌面关闭后，已提交的下载任务继续由 Agent 处理。

如需分析，在「数据分析 → 添加文件」选本地 Parquet 或包含 Parquet 的下载 ZIP，再点「建立分析」。下载格式为原始 BIN 的 ZIP 用于导出原始报文。默认批次位置为程序根目录下的 data，每批次以独立目录保存原件备份与 .railview。磁盘管理可打开分析、检查备份校验值、重试、重建、清理信号缓存或删除所选批次。

## 协议与迁移

桌面 SQLite 位于 data/desktop.sqlite。首次打开协议编辑器时导入随附协议。升级前可把以前额外保存的协议 JSON 放入新目录的 protocols/imported，把关注组合 JSON 放入 signal-presets。也可以从协议编辑器按线路和协议头逐个导入。外部 .railview 可直接打开。

先维护线路与协议头，再通过「协议编辑器 → 线路协议」创建或导入分析版本。协议头可以绑定已有桌面解析格式，也可以只定义 Agent 下载规则。桌面保留完整信号与车辆映射。Agent 规则单独维护版本，按站点和线路明确下发，发布后回读生效指纹，任务详情保存提交时的实际规则。

Windows Credential Manager 用于保存 SSH 密码或私钥口令。本机 SQLite 保存连接资料和认证方式。使用 SSH 时先按站点核对服务器主机密钥并登记在本机的 .ssh/known_hosts。使用 OpenSSH 密钥方式可直接关联私钥或使用 Windows ssh-agent。

## 构建

桌面构建使用 Python 3.12。`desktop/requirements-build.txt` 包含应用依赖和 PyInstaller。建议在仓库根目录准备独立环境：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r desktop/requirements-build.txt
```

`desktop/build.ps1` 优先使用仓库的 `.venv`，也可用 `-Python` 指定其他已安装构建依赖的解释器。桌面版本维护在 `desktop/pyproject.toml` 的 `[project].version`，用于窗口标题、EXE 文件属性和桌面 ZIP 文件名。

从仓库根目录执行 `pwsh -File desktop/build.ps1`。脚本校验桌面与 Agent 的版本，将 PyInstaller 的构建中间文件写到 `desktop/build/`，将可运行程序写到 `desktop/dist/RailDataTool/`，最后输出 `RailDataTool.exe` 的完整路径。运行时需要同目录的 `_internal` 和其余配套文件。

常规构建复用同版本 Agent 部署包。仓库没有对应发布包时，内嵌所需的 Agent 包在 `desktop/build/agent-package/` 生成。要生成发布 ZIP，执行 `pwsh -File desktop/build.ps1 -PackageRelease`。

单独构建 Agent 部署包时，执行 `pwsh -File agent/build.ps1`。构建 Agent 需要 JDK 和 Maven。
