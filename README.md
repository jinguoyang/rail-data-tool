# 车辆原始数据工具 2.1.30

车辆原始数据工具分为三个同级模块。数据下载承接原 Web 下载与管理功能，数据分析承接原桌面分析功能，协议编辑器统一维护协议头、线路协议和站点同步。线路协议可按城市筛选，版本列表同时显示导入日期和协议自身的版本。旧记录缺少导入时间时标记为“历史日期未知”。


- **Windows 桌面端**构建后运行 desktop/dist/RailDataTool/RailDataTool.exe，保留同级的 _internal、protocols 和 header-presets.json。发布 ZIP 可按需生成。
- **服务器包**可按需构建至 release/车辆原始数据-Agent-<版本>.zip。部署、升级和恢复说明见 [Agent 说明](agent/README.md)。
- **源码**见本仓库。可浏览 [桌面端](desktop/) 和 [Agent](agent/)。两套旧版见 [1.0.0 归档及 SHA-256 清单](baseline-1.0.0/)。
- **覆盖与验证**见 [功能对照与验收](功能对照与验收.md)。发布包校验值在 release/SHA256SUMS。

## 下载和分析

在「数据下载 → 站点管理」点击左侧站点栏的「+」，填写服务器地址、SSH 用户名与密码、部署目录和通讯端口。Agent 通讯端口默认 8099。点击「创建连接」后，已有完整部署会自动导入并读取实际端口，空目录或尚未创建的目录会通过 SSH 推送安装并注册 systemd 服务。重复登记同一个 Agent 会提示已有站点。安装前可以在「站点配置」填写根目录和保留策略。首次安装成功后界面会显示管理口令。

「测试连接」在弹窗中显示 SSH、systemd、HTTP 和 HDFS 检测结果。已有 Agent 目录而服务未运行时，弹窗提供「启动服务」。下载页的「连接 / 刷新」对已登记的 SSH 站点执行同样的检测。点「卸载」可解除本机注册，选择完全卸载后需确认远程删除范围。

新站点的 Agent 部署目录默认为 /data/tools/raw-data-agent，结果目录默认为 /data/tools/raw-data-agent/jobs。站点配置里的「预检查」会显示目标磁盘可用空间、安全余量和已有任务需要迁移的空间。已有站点继续读取远端配置。


部署服务器需要 systemd、Java 8+ 和本线路 Hadoop 配置。SSH 账号检测、安装、启动及卸载系统服务需要相应 sudo 权限。服务器主机密钥须事先核对并登记在本机 known_hosts。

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

从仓库根目录执行 `pwsh -File desktop/build.ps1`。脚本分别读取桌面、Agent 和管理 JAR 版本，将 PyInstaller 的构建中间文件写到 `desktop/build/`，先生成完整的程序，再更新 `desktop/dist/RailDataTool/`，保留该目录下的本机运行数据，最后输出 `RailDataTool.exe` 的完整路径。运行时需要同目录的 `_internal` 和其余配套文件。

常规构建按 Agent 自身版本复用部署包；管理 JAR 按 desktop/manager.toml 的独立版本复用缓存。仓库没有对应发布包时，内嵌所需的 Agent 包在 `desktop/build/agent-package/` 生成。要生成发布 ZIP，执行 `pwsh -File desktop/build.ps1 -PackageRelease`。

单独构建 Agent 部署包时，执行 `pwsh -File agent/build.ps1`。构建 Agent 需要 JDK 和 Maven。


站点通过 Java 8 辅助 JAR 执行远程管理。管理 JAR 缓存在 SSH 用户主目录的 .rail-data-tool/agent-manager.jar，按 SHA-256 复用并原子更新，只保留当前文件。临时 Agent 安装 ZIP 在操作后清理。新建站点标识自动生成，名称重名时追加（1）、（2）等后缀。选择站点会加载其配置。修改结果目录后须通过当前参数的预检查才能保存。保存后检查在途任务和结果下载，空闲时迁移所需数据并重启服务，忙碌时提示稍后重启。

Java 管理器卸载时按安装文件清单校验并删除程序文件，结果目录和其他现场文件列入保留清单。旧部署的程序文件缺少该清单时会保留供现场核对。

Agent 管理中新增信息点击“保存”，自动检测部署目录并完成部署或导入；已登记 Agent 的普通信息修改仅保存本机，修改通讯端口才更新服务端并重启。桌面升级不触发已安装 Agent 升级。

## 数据下载页面（2.1.29）

新建任务采用左右两栏：左侧选择 HDFS 文件或目录，列表支持横向和垂直滚动；右侧设置输出格式和查询条件，报文开始、结束时间统一放入查询条件。底部始终显示估算、试读和提交按钮。

选择完整源 Parquet 时禁用查询条件和样本试读，直接下载所选文件或目录下全部已完成的 Parquet 文件，不解析报文、不筛选或改写文件。此行为需要 Agent 2.1.21，桌面会检查服务端能力；旧 Agent 仍可使用 BIN 与命中记录 Parquet。随桌面附带新版 Agent，已部署服务器需单独升级。

## 主窗口内导航（2.1.30）

首页提供数据下载、数据分析和协议编辑器三个入口。点击后直接在主窗口内展示对应页面，左上角“主页”返回首页。页面切换保留下载条件、后台任务、分析结果与协议编辑状态。打开已有分析文件也会自动进入数据分析页。已移除页面内的大标题；HDFS 选择、保存文件、协议详情编辑等辅助操作继续使用弹窗。
