# WMF 2.0 R4-E4-D 集中验收候选

此包供隔离 Windows 测试环境使用，正式发行结论为 `RELEASE_BLOCKED`。先核对 ZIP 的配套 SHA-256，再在没有旧 WMF 动作和正式运行数据的测试环境中解压。候选包含 Win-x64 自带 .NET 运行时的预编译产品，试验机不需要 .NET SDK。

## 上机验收

1. 使用专用 Windows 11 x64 测试机或 VM 快照。把包解压到 `C:\Jzh.software\WMF-2.0-E4D-Candidate`。ZIP 顶层应可见此文件、`StartProductR4.ps1` 和 `.r4-product`。运行数据使用测试机自己的 `C:\Jzh.software\WMF-2.0`。
2. 先确认设备策略允许执行获准的项目脚本，并装好 Quicker V2 和 Python 3.12 x64。固定解释器可通过该测试环境的 `WMF_PYTHON_EXE` 配置。Pillow 使用项目私有目录，缺失时引导按锁定版本确认。有关上游的安装与选择须使用已审核的试运行候选。
3. 在独立 Quicker 环境导入 `quicker/WMF_2.0_S4_R4D_DEV4.v2.json`。动作 ID 与原 WMF 入口相同。首次验证先从右键「环境维护」开始，确认初始化、取消和恢复的反馈。随后验证左键收集及四个右键入口，测试权限只覆盖经许可的测试群和专用目录。
4. 用同一候选记录冷启动、热启动、重复收集、任务定位、授权与取消。测试横屏、超宽、竖屏和 175% 缩放。真实任务记录抽样对照发布文件、品质和待办。Windows 策略拒绝时记录当时策略、错误和阶段。

## 维护者验证与重新装配

在纯净开发工程的 Windows 隔离副本运行 `VerifyR4D.cmd --candidate`。它只使用现有的项目私有 Pillow 和本地 NuGet 缓存，测试、构建全部通过后在 `.r4-product/verify-e4d` 生成独立的 `summary.json`、预编译 ZIP 和 `.sha256`。带空格的固定解释器可作为第二个参数传入。仅验证和发布构建时使用 `VerifyR4D.cmd`。

用 `python.exe -B src/verify_r4e4.py --verify-candidate <ZIP>` 核对外部 SHA-256、完整文件清单、源码清单和启动缓存。SHA-256 用于核对接收的文件完整性，正式发行的制品身份由发行渠道及信任方案确认。
