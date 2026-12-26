# WMF 2.0 第三方依赖与设计引用

2026-12-15。此页记录项目来源和复用边界。发行包仍需按实际包含的组件附带许可证、版权声明及适用的源码材料。以下版本来自开发环境，不能据此推断每个发行包都包含这些文件。

## 已用组件

| 项目 | 用途 | 核对依据 |
|---|---|---|
| [fanyuantaier/wechatauto-replica](https://github.com/fanyuantaier/wechatauto-replica) | 微信读取与窗口接口，验收基线 1.3.0.4 | [Apache-2.0](https://github.com/fanyuantaier/wechatauto-replica/blob/main/LICENSE)。[PR 37](https://github.com/fanyuantaier/wechatauto-replica/pull/37) 合并提交 5d29e29 是窗口绑定测试的依据。测试调用已安装组件，未复制 PR 代码。 |
| [AntdUI](https://github.com/AntdUI/AntdUI) | Windows 界面，工程引用 2.4.19 | [Apache-2.0](https://github.com/AntdUI/AntdUI/blob/main/LICENSE)，打包时核对实际 NuGet 包。 |
| [FFmpeg](https://ffmpeg.org/legal.html) | 探测和验证媒体 | 许可取决于实际构建参数。系统可执行文件和 Python 包附带的二进制需分别检查。 |
| [PyAutoGUI](https://pypi.org/project/PyAutoGUI/0.9.54/) 与 [MouseInfo](https://pypi.org/project/MouseInfo/0.1.3/) | 上游自动化环境中的依赖 | 本机 PyAutoGUI 0.9.54 声明依赖 MouseInfo 0.1.3，后者声明 GPLv3+。仅看顶层包无法判断整个依赖集的分发条件。 |

## 设计参考与社区案例

以下条目仅用于技术评估和测试设计。本轮没有将这些项目的源码、图标或二进制并入 WMF。

- [上游问题 42](https://github.com/fanyuantaier/wechatauto-replica/issues/42) 与 [问题 43](https://github.com/fanyuantaier/wechatauto-replica/issues/43) 分别记录窗口、账号库错绑。窗口归属和账号目录需要分别验证。
- [Moect](https://github.com/mofan6/Moect) 的离线合并转发、资源快照与缺失状态展示可供对照。[GPL-3.0](https://github.com/mofan6/Moect/blob/main/LICENSE)。
- [WeFlow 问题 201](https://github.com/hicccc77/WeFlow/issues/201) 和 [问题 257](https://github.com/hicccc77/WeFlow/issues/257) 提供缩略图与导出资源缺失的反例。
- [SQLite 行值分页](https://www.sqlite.org/rowvalue.html#scrolling_window_queries)、[Huey 中断语义](https://huey.readthedocs.io/en/latest/consumer.html)、[Microsoft 高 DPI 指南](https://learn.microsoft.com/en-us/windows/win32/hidpi/high-dpi-desktop-application-development-on-windows) 用于历史扫描、恢复与多屏验收设计。

## 2026-12-15 跨群卡片和中断恢复

- 参考 mofan6 的 [Moect](https://github.com/mofan6/Moect) README 中的合并转发展开和媒体资源组织。WMF 在 `full_media.py` 保留嵌套位置，在 `scan_cli.py` 限定授权群和消息编号，再按原消息验证原件。未采用视频转码，也未引入其源文件或依赖。
- 参考 peter-wangxu 的 [persist-queue SQLiteAckQueue](https://github.com/peter-wangxu/persist-queue/blob/master/README.rst) 对未确认任务的持久化与重试。WMF 在 `scan_recovery.py` 和 `retry_schedule.py` 复用现有 SQLite 待办和发布回执，独立实现。未引入该包或其序列化格式。

## 后续复用记录

每次引入外部实现，记录原作者、仓库和文件链接、固定提交或包版本、许可证及版权、WMF 落点、修改范围、随包材料和验证证据。对 [Apache-2.0 第 4 节](https://www.apache.org/licenses/LICENSE-2.0#redistribution) 要求保留的声明和修改标记逐项核对。涉及 [GPL-3.0 第 5、6 节](https://opensource.org/license/gpl-3-0) 时，先确定分发边界及对应源码的提供方式。WMF 自有代码的 MIT 许可不改变第三方许可条件。

## 项目许可和图标

WMF 自有代码使用 MIT 许可证，见 LICENSE。第三方组件及其素材沿用原有许可证。WMF 与微信官方无隶属关系。当前应用图标由 AI 辅助构思，以文件夹、单个聊天气泡和照片为主题重新绘制，源文件位于 src/ProductUI/WMF.svg。旧版图库图标不包含在本次源码发行包内。
