# longtask

**让 Codex 跨会话继续编码，逐项核对交付结果。**

[![CI](https://github.com/J-ChenX/longtask/actions/workflows/ci.yml/badge.svg)](https://github.com/J-ChenX/longtask/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.14+](https://img.shields.io/badge/Python-3.14%2B-3776AB.svg)](https://www.python.org/downloads/)
[![Agent Skills](https://img.shields.io/badge/Agent%20Skills-compatible-475569.svg)](https://agentskills.io/specification)

longtask 是面向个人 Codex 用户的插件，需要 **Python 3.14+**。当编码任务需要跨天继续、分工实施或独立验收时，在对话中用 `$longtask` 说清目标和限制。只看局部改动通常无需启用。即使只读一次，核验已有检查点或跨包证据仍用审查模式。

[快速开始](#快速开始) · [安装](#安装完整插件) · [5.0.0 更新](#500-更新) · [进度与恢复](#进度与恢复) · [会话接续](#会话接续) · [多对话协作](#多对话协作系统) · [文档导航](#文档导航)

> [!IMPORTANT]
> **从 4.x 升级前，请先检查每个工作区的未完成任务。** 5.x 无法恢复 4.x 检查点。请用原版本完成旧任务，或在明确决定放弃后按原版本支持的方式退役。旧任务还在运行时，可在隔离工作区试用 5.1.0。详见[升级与回退](#兼容性与验证边界)。

## 快速开始

### 在 Codex 中开始任务

安装后，在项目中打开 Codex，直接描述要交付的结果和必须满足的条件。

> 用 `$longtask` 优化订单导出。10 万行数据要在 5 秒内生成可下载的文件，行数和金额必须与原始数据一致。可以试试缓存，能快 10 倍更好。今天做不完就保存断点，明天继续。

| 你可以接着说 | Codex 要核对的内容 |
|---|---|
| “只看进度，先别改代码。” | 当前版本通过了哪些检查，哪些还没测、失败了或被阻塞 |
| “导出还要保留原始排序。” | 把排序加入验收条件，重新检查受影响的结果 |
| “继续昨天的导出任务。” | 检查目标、未提交修改和验证记录，从仍未完成的步骤继续 |

这里的 5 秒是验收门槛，提速 10 倍是探索目标，缓存只是可选方案。即使导出只用了 3 秒，金额对不上也不能交付。

### 先在临时项目里试用

准备好 Git 和 Python 3.14+，在终端运行以下命令。演示无需安装插件，会自行创建并清理临时项目。

```bash
git clone https://github.com/J-ChenX/longtask.git
cd longtask
python3 scripts/demo_workflow.py --scenario single
```

看到 `"passed": true` 和 `"checkpoint_cleared": true`，说明示例完成了单项验证并清除了临时检查点。演示使用模拟审查者。还可以试试[中断恢复、架构变更和分工演示](references/操作示例.md#隔离演示)。

### 安装完整插件

1. 从 [GitHub Releases](https://github.com/J-ChenX/longtask/releases) 获取对应版本的 ZIP 和校验文件，按[归档验证与提取步骤](references/发布与恢复.md#发布闭包)核对可信 SHA-256。也可以在刚才克隆的仓库根目录自行构建并验证。

   ```bash
   python3 scripts/build_release.py build --root . --output dist/longtask-5.1.0.zip
   python3 scripts/build_release.py verify --root . --archive dist/longtask-5.1.0.zip
   ```

2. 按[安装指南](references/发布与恢复.md#个人-codex-安装)把验证并提取后的完整目录放到 `~/plugins/longtask`，再将 [longtask 条目](references/personal-marketplace.json) 合入个人插件市场。首次安装执行以下命令，升级时按指南清理旧缓存。

   ```bash
   codex plugin add longtask@personal
   ```

3. 启动新会话，确认只有一个 `$longtask` 入口。需要压缩提示时，按[解释器绑定说明](references/发布与恢复.md#定位和写入-python-绑定)核对 Python 路径，并在 `/hooks` 审阅实际命令。可选的全局接续需要单独配置。

## 5.0.0 更新

5.0.0 将三个决定分开。是否保存断点取决于恢复需要，是否分工取决于交付物和依赖，如何验收取决于风险与项目要求。一个人明天要接着做的工作，可以从[单项断点](references/操作示例.md#单项断点)开始。

| 能力 | 何时使用 | 实际行为 |
|---|---|---|
| 只读进度 | 想知道还差什么 | `context --view progress` 列出已验证、待验证、失败和阻塞项，提示下一步 |
| 目标覆盖检查 | 有明确的验收目标和限制 | 将每项硬性要求和约束对应到实际检查。已登记的要求缺少对应检查时，任务无法获批或完成 |
| 单项验证 | 方案已定，责任人和改动范围明确 | 用 `verify-item` 提交当前版本的验证结果，默认进入独立审查 |
| 低风险单项自验 | 用户或仓库明确允许，且符合[全部自验条件](references/状态协议.md#单项执行与自验) | 创建时用 `--allow-self-check` 启用，验证时用 `--self-check` 确认。交付时注明“自验通过，未独立审查” |

验收条件变更、交接或验证失败等情况会使自验资格失效。高风险工作、要求独立审查的任务和正式发布不能走自验流程。各版本差异见[版本说明](版本说明.md#503)。

## 进度与恢复

在 Codex 中直接问“哪些验收还没通过”即可。如果按上面的默认目录安装，也可以在**要查看的项目根目录**运行下面的命令。示例使用 Bash。

```bash
python3 "$HOME/plugins/longtask/scripts/longtask_state.py" context --root "$PWD" --view progress
```

- `verified`、`pending`、`failed` 和 `blocked` 分别列出已验证、待验证、失败和阻塞项。结果较多时，按 `next_page` 中的 `offset` 和 `limit` 继续查看。
- `coverage` 为 `mapped` 表示已登记的要求都有对应检查。是否通过要看检查结果，还要确认原始需求有没有漏记。
- `verification` 为 `stale` 表示工作区或版本已变化。先核对差异，再决定哪些结果需要重验。

进度查询只读，不会创建任务或恢复写入。要继续工作，请在项目中告诉 Codex“用 `$longtask` 恢复当前任务，核对最新要求后继续”。手动操作见[实际项目的最小路径](references/操作示例.md#实际项目的最小路径)。

### 记忆系统

| 需要找回的内容 | 保存位置 | 恢复时如何使用 |
|---|---|---|
| 项目目标、架构与取舍 | 项目总览、模块与决策文档 | 查找当前规则和理由，按需核对源码 |
| 未完成的工作 | 每个工作区唯一的 `.longtask/state.json` | 核对任务身份、工作范围、依赖与下一步 |
| 测试、审查与批准 | 绑定到具体版本的证据 | 检查结论是否仍适用于当前改动 |
| 讨论和纠正 | 可访问的原对话 | 定向回查用户原话，确认最新有效决定 |

需要日后继续、重要进展难以重建或准备交接时，才按需保存检查点。Git 项目应忽略 `/.longtask/`。托管任务满足完成条件后会自动清理临时状态，保留代码和项目知识。明确放弃的任务可以[退役](references/状态协议.md#收尾与临时数据生命周期)，结果记为未完成。

## 会话接续

| 你希望如何继续 | 需要开启的能力 | 边界 |
|---|---|---|
| 压缩后自动提示已有任务的检查点位置 | 插件随附的[压缩信号桥](references/平台适配器.md#内置压缩信号桥)需启用并受信 | 压缩后提供只读检查点定位，不读取聊天历史或创建新窗口 |
| 压缩后留在同一聊天并核对用户原话 | 单独配置[同窗压缩与关注恢复](references/全局接续.md#同窗压缩与关注恢复) | 压缩准备时列出重点保留、可以丢弃和待核实的内容，压缩后回查同一聊天并说明依据。与禁压缩换窗互斥 |
| 希望压缩前把工作交给新窗口 | 显式选择[禁压缩与换窗](references/全局接续.md#禁压缩与换窗)，核对授权与宿主能力 | 预警只提示准备交接，创建窗口后还需确认接管 |

### 压缩前窗口传递

选择换窗时，原对话先保存目标、未提交成果、剩余验收和必要授权的来源，并停止相关写入。新对话核对基线、状态与权限，开始下一步后才算接管。已有任务沿用原检查点，普通对话可以轻量交接。

缺少可信预警、创建工具或接管确认时，应保留恢复信息并说明缺口。提前提示、同步禁压缩和 POSIX 备用派发的适用范围见[全局接续](references/全局接续.md)。单独安装的钩子需要分别更新并重新审阅。

## 多对话协作系统

订单导出服务和下载界面可以独立开发。允许 Codex 分工时，先约定接口，再明确谁负责集成和最终验收。

> 用 `$longtask` 把导出服务和下载界面分开做。允许在这项任务内创建独立对话并传递必要信息。请你负责集成，测量从点击导出到文件可下载的总耗时，并核对行数和金额。

```mermaid
flowchart LR
    Goal("约定接口与验收条件") --> A("导出服务")
    Goal --> B("下载界面")
    A --> C("集成同一版本")
    B --> C
    C --> D("端到端验证与独立审查")
```

多对话协作需要相应的创建和消息权限，以及可用的宿主工具。并行写入使用隔离工作树，共享文件指定唯一负责人。各部分通过后，还要用集成版本核对总目标。详见[平行任务协作](references/平行任务协作.md)。

## 模式与场景

只需使用一个入口 [`$longtask`](SKILL.md)。直接说明目标以及是否只读、只规划或只审查，Codex 会按任务选择模式。

| 模式 | 适用场景 | 示例 |
|---|---|---|
| [setup](references/新建项目.md) | 新建项目 | “规划一个报销系统，先不实施。” |
| [retrofit](references/既有项目接入.md) | 接手缺少可靠说明的项目 | “先查清旧系统的审批规则和设计依据。” |
| [continue](references/任务续接.md) | 沿现有约定实施或恢复工作 | “按已确定的接口完成附件上传。” |
| [modify](references/架构变更.md) | 改变既有规则、接口或职责 | “单级审批改为按金额分级审批。” |
| [review](references/任务审查.md) | 核对指定成果与证据 | “只读审查审批权限和验收结果。” |

## 兼容性与验证边界

- **5.x 只恢复同一大版本创建的有效检查点。** 跨大版本不提供迁移，不能复制旧状态、改写版本号或继承旧批准。回退前也要先处理当前版本的活动任务。详见[兼容性策略](references/发布与恢复.md#兼容性策略)。
- **候选预发布**由 GitHub 在 `main` 收到新版本后按需创建。工作流会核对源码、测试、两次构建的摘要和提取后的安装包。真实 Codex 宿主上的恢复效果、钩子送达和正式发布资格需要[另行验证](references/发布与恢复.md#单宿主发布门)。

在插件仓库根目录运行以下检查，验证源码、单元测试、调用语料和确定性工作流。

```bash
python3 scripts/validate_longtask.py
python3 -m unittest discover -s tests -v
python3 scripts/run_skill_evals.py
python3 scripts/run_forward_evals.py --run
```

这些检查无需历史运行结果。验证本地评测证据用 `--with-evaluation-results`，提取后自检用 `--installed`，正式发布需通过 `--require-release-pass`。各选项均由 `scripts/validate_longtask.py` 提供，详见[自动检查与证据](docs/仓库维护.md#自动检查与证据)。

## 文档导航

| 你想了解 | 相关文档 |
|---|---|
| 安装、更新与版本差异 | [发布与恢复](references/发布与恢复.md) · [版本说明](版本说明.md) |
| 单项任务、进度与故障恢复 | [操作示例](references/操作示例.md) · [状态协议](references/状态协议.md) |
| 同窗恢复、换窗和平台限制 | [全局接续](references/全局接续.md) · [平台适配器](references/平台适配器.md) |
| 任务分工、交接与集成 | [任务推进](references/任务推进.md) · [平行任务协作](references/平行任务协作.md) |
| 项目知识、架构与模块职责 | [文档架构](文档架构.md) · [架构入口](docs/ARCHITECTURE.md) |
| 审查与验证依据 | [专家审查协议](专家审查协议.md) · [评测协议](references/评测协议.md) |
| 插件开发和仓库维护 | [仓库维护](docs/仓库维护.md) · [源码与产物架构规范](AGENTS.md#源码与产物架构规范) |

## 参与贡献

请先阅读[贡献指南](https://github.com/J-ChenX/longtask/blob/main/.github/CONTRIBUTING.md)，再提交可复现的 [Issue](https://github.com/J-ChenX/longtask/issues/new/choose) 或聚焦的 Pull Request。安全问题按[安全政策](https://github.com/J-ChenX/longtask/blob/main/.github/SECURITY.md)私下报告。

项目采用 [MIT 许可证](LICENSE)。格式遵循 [Agent Skills 规范](https://agentskills.io/specification)，发现与分发参照 [Codex 官方文档](https://developers.openai.com/codex/skills)。
