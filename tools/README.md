# WMF 2.0 维护工具

## 本机磁盘验收

使用 Windows x64、Python 3.12、项目私有 Pillow 和现有 FFmpeg、ffprobe。下列两项工具仅供维护者在隔离环境操作。历史演练用临时目录和合成输入，项目目录与系统临时目录分属不同卷时可验证跨卷。三方比对按发送前原件、微信另存件和归档副本顺序输入三个独立文件，类型为 image、video 或 file。只使用明确获准的受控样本。

```powershell
python.exe -I -B -X utf8 tools/rehearse_local_history.py
python.exe -I -B -X utf8 tools/compare_local_samples.py image <原件> <微信另存> <归档副本>
```

历史演练用 20,017 条合成消息验证 2,000、20,000 和单群本机全部历史三种扫描范围。6 份样本分别位于首条、两个上限及其下一条、末条。检查每轮双向核对数、累计写盘 2/4/6 份、全历史重跑零新增、文件锁恢复、拒绝覆盖和删除保留。合成数据无法证明真实微信已同步全部历史。

同一工具还用两份合成分片核对 100,003 条消息。验证第 63 份素材后停止、补齐、目标写入中断和重复运行。用已核对的清单构造整片缺失和旧序号新增，检查历史基线在中断或有缺口时保持不变。

仅产品单群全历史补扫使用配置归档目录下的 `history-*.wmf`。文件按规则、账号和群隔离，保存本地观察序号上界、计数、消息元数据摘要、分片摘要及整份校验值。每条消息 32 字节。没有正文和原始消息编号。只随成功的核对和目标发布更新。文件损坏时保留现场，记录缺失时无法作跨次比较。此文件不能证明首次读取已包含全部分片，不能直接当作增量查询起点。随归档目录一同保护，不加入诊断附件或源码包。

比对退出码 0 仅代表微信另存与归档字节相同，1 表示两者不同，2 表示输入或验证条件不足。另查 original_matches_archive 和 capture_present。独立核实同一消息身份及发送方式，不能仅凭文件相同判定原始品质。验收工具产生的 runtime_files 完整清单是装配新载荷的必需输入，旧摘要不可混用。

以下命令供维护者在 Windows x64 的独立开发目录使用。使用已核验的 Python 3.12 x64 解释器。当前产品基线为 R4-E4-D 集中验收候选，正式发行状态为 `RELEASE_BLOCKED`。

## 复核预编译候选与导出源码

```powershell
python.exe -I -B -X utf8 src/verify_r4e4.py --verify-candidate '<候选 ZIP>'
python.exe -I -B -X utf8 tools/export_development.py --output '<独立输出目录>/WMF2_development.zip'
python.exe -I -B -X utf8 tools/export_development.py --verify '<独立输出目录>/WMF2_development.zip'
```

候选的 ZIP 和同目录 `.sha256` 用于核对交付完整性。源码导出以当前源码清单、配套候选入口和 `tools/development-files.txt` 为输入，附带逐项清单及外部 SHA-256。预编译制品、运行数据、交接档案和证据应由各自的交付流程管理。源码包仅供开发和待审查的仓库初始化。

在一次性开发副本中准备锁定的私有 Pillow 和本地 NuGet 缓存后，使用 `python.exe -I -B -X utf8 src/verify_r4e4.py` 核对源码、回归和 Windows 发布。用 `--candidate` 才生成预编译候选。命令在副本的 `.r4-product/verify-e4d/` 创建独立证据子目录。首次部署和正式面板的证据需要实际 Windows 和 Quicker 验收。

## 核对上游候选的离线依赖

```powershell
python.exe -I -B -X utf8 tools/audit_upstream_wheelhouse.py --lock '<候选依赖锁 JSON>' --wheelhouse '<该锁对应的 wheel 目录>'
```

工具只读取给定依赖锁与 wheels。它在系统临时目录逐项核对锁定哈希，用 pip 离线预演依赖解析，复用现有静态接口检查，并输出许可证元数据清单。返回码 0 表示依赖闭包与静态接口检查通过，返回码 2 表示检查阻塞。许可、来源、真实行为和激活分别依照原有发行与验收流程处理。

## 诊断解释器和核对环境回执

在开发机执行 `dotnet publish src/Launcher/WMF.Launcher.csproj -c Release -r win-x64 --self-contained true -o .r4-product/launcher`。维护者可调用已获准运行的 `WMF.Launcher.exe inspect-python` 查看本机可用解释器，或加 `--path <python.exe>` 验证固定路径。`--environment-result <receipt.json>` 接受同一次 `qem.environment.v1` 检查回执，再实测解释器。回执缺路径、目标失败或获取超时有独立状态。报告含本机绝对路径，仅在本机保留。

`WMF.Launcher.exe ensure-python --approved-version <已审核的 3.12.x 版本>` 先检查现有环境。缺少可用解释器时，它要求在终端明确确认，再由已配置的 WinGet 对 `Python.Python.3.12` 执行当前用户、x64、精确版本的交互安装。保留 WinGet 的哈希校验和安装界面，安装进程结束后重新检查。该命令现已验证已有解释器复用，缺失环境的实际安装仍待隔离验收。 [WinGet 安装选项](https://learn.microsoft.com/windows/package-manager/winget/install)

`tools/build_qem_manager_candidate.py --manager-export <本机正式导出> --output <独立目录>/qem-candidate.v2.json` 从已核验的导出生成独立动作 ID。只在 Python 检查回执增加运行时字段，保留其他目标和既有操作合同。候选用于隔离装入、Quicker 编译和运行验收。安装分支仍需设备管理方批准合规方案。

## 准备本机隔离验收

使用 `python.exe -I -B -X utf8 tools/prepare_acceptance.py`。工具每次新建 `.r4-product/acceptance/wmf-*`，内含运行根、任务库、专用本地素材目录和报告。准备结果包含两份新库的基线备份和复制恢复校验。真实群聊与 UNC/NAS 测试起始状态均为 `NOT_RUN`。通过获批的候选启动链向 WinForms 传入 `home --acceptance <会话目录>` 可指定这个运行根。窗口标题显示「本机隔离验收」，不同范围的请求会拒绝接管。

恢复演练在新 `restore-check` 子目录读取基线，采用 SQLite backup API。真实试验期间可保留整个会话目录作为本地证据。需要重跑时关闭隔离窗口并另建会话，原测试素材、数据库和日志可供复核。

## 版本制品暂存和回退

```powershell
python.exe -I -B -X utf8 tools/stage_candidate.py --store .r4-product/candidate-store stage --sha256 '<独立取得的完整 SHA-256>' '<候选 ZIP>'
python.exe -I -B -X utf8 tools/stage_candidate.py --store .r4-product/candidate-store prepare --sha256 '<同一 SHA-256>'
python.exe -I -B -X utf8 tools/stage_candidate.py --store .r4-product/candidate-store select --sha256 '<同一 SHA-256>'
python.exe -I -B -X utf8 tools/stage_candidate.py --store .r4-product/candidate-store rollback
```

工具复用候选 ZIP 校验，在专用目录完整解包并逐文件核对摘要，使用 SQLite 事务保存当前和上一制品的摘要。选择、重复选择及回退时均复验 ZIP 和解压后的完整目录。缺少整个目录可从已核验的包重建，目录内缺件或内容变化则中止，保留原有选择。受信发行签名和正式启动仍由发行链负责。

## 受信原生发行组件

`WMF.Launcher.exe` 的发布入口为 `release-verify <ZIP>`、`release-install <ZIP>`、`release-start <入口>` 和 `release-rollback`。安装、启动和回退可加 `--environment-result <JSON 回执路径>`，其解释器路径会再次实测。正常热启动优先把请求交给同版、同用户窗口。冷启动校验版本清单、已签名的产品 EXE、私有 Pillow 和解释器，然后等待 WinForms 对本次请求的回执。

发行交付需要渠道的已审核签名材料和应用准入。用 `-p:PublishSingleFile=true -p:WmfReleasePublisherKeySha256=<公钥摘要>` 发布自包含 Win-x64 启动器。摘要取自发行方的 DER `SubjectPublicKeyInfo` 公钥，公钥随启动器保存为 `WMF.Release.PublicKey.der`。启动器 PE 和产品 PE 都需要经过受信的 Authenticode 签名。未配置公钥摘要的日常开发构建拒绝进入发行流程。Windows 验签使用设备已有信任和缓存，热启动复用本机版本，无须主动联网。 [Windows Authenticode 验签](https://learn.microsoft.com/en-us/windows/win32/seccrypto/using-signtool-to-verify-a-file-signature) · [本机缓存验签选项](https://learn.microsoft.com/en-us/windows/win32/api/wintrust/ns-wintrust-wintrust_data)

### 离线装包与验收

1. 在 Windows x64 工程根目录执行 `py -3.12 -I -B -X utf8 tools/build_release_payload.py exercise`。它使用本机 .NET 10 SDK 和 NuGet 缓存编译同源验收工具，用一次性测试密钥和合成文件演练分离签名校验及版本记录恢复。通过只代表演练成功，不安装程序或写入受信证书。
2. 保留验收摘要对应的完整未改动发布目录。外部签名服务只对副本 `WMF.Product.exe` 进行 Authenticode 签名，独立确认签后 SHA-256。私钥留在签名端。下例的摘要参数均为经审核的 64 位小写十六进制值。
3. 执行 `tools/build_release_payload.py prepare <新目录> --product <未改动发布目录> --pillow <私有 Pillow 目录> --verification <同源 summary.json> --signed-product <签后副本绝对路径> --signed-sha256 <已批准的签后摘要>`。工具核对原始 EXE、DLL、运行文件、签后副本的摘要和 Windows 信任。PE32+ 签名仅允许校验和、证书目录、对齐填充及追加证书变化。省略两项签后参数可生成未签名内部样本，不能用作正式发行。
4. 由发行方在独立环境对新目录中 `release.json` 的原始字节生成 RSA PKCS#1 SHA-256 分离签名。执行 `tools/build_release_payload.py pack <新目录> --signature <分离签名> --public-key <公钥 DER> --publisher-key-sha256 <与启动器一致的独立公钥摘要> --output <目录外的新 ZIP>`。在临时目录验签、复核所有成员并检查产品的 Windows 信任，均通过才输出。仍须由受信启动器执行 `release-verify <ZIP 绝对路径>`，随后按审批范围完成实机验收。

若启动报告 RELEASE_SELECTION_INVALID 或 RELEASE_SELECTION_MISSING，关闭产品后明确执行 `release-rollback`。独立恢复记录仅在主记录无法读取且属于上述两种错误时参与回退。成功返回 RELEASE_SELECTION_RECOVERED。两份记录均不可用时保留现场，勿手改指针或重置业务数据。旧版首次升级前可能尚无恢复记录。

安装会在当前用户的 WMF 发行制品目录按版本摘要暂存和核验，只有通过产品与私有依赖检查后才切换当前和上一版本。回退复验上一版本再切换制品指针，历史配置、任务和业务库继续使用原有运行目录。损坏或中断的暂存内容保留在 `.stage-*` 目录，供维护者独立检查。正式动作接入、可信托管渠道和干净 Windows 实机仍是发布门禁。

## 从源码复建 Windows 内部候选

在 Windows x64 开发副本中使用 Python 3.12、项目私有 Pillow、FFmpeg/ffprobe、global.json 对应 SDK 及已核对的本地 NuGet 缓存。在项目根运行 tools\VerifyClosureBuild.cmd。命令仅在当前进程树内关闭 MSBuild 自动附加外层 Git 提交号，避免同一源码解压到其他仓库下产生不同版本。源码与产物身份仍由清单 SHA-256 记录。保存源码提交、SDK 版本、回归结果、候选清单及 ZIP SHA-256；对比两次独立构建，任何差异必须查清。此入口不安装、不启动微信、不授权或发布。

离线核查已审查的读取组件时运行 py -3.12 -B tools/audit_upstream_wheelhouse.py --lock <锁文件> --wheelhouse <对应目录>。仅解析本地依赖，报告不代表运行、授权或再分发权通过。
