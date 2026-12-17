# AgentInfraOptSkill

**在有限的时间和算力下，让推理服务更适合真实业务。** 这个 Skill 给 Agent 一套可以调整的工程判断方法。适用于交互生成、办公与编程 Agent、离线批处理、向量化、重排和多模态任务，跨模型、硬件与框架使用。

## 使用

将 [inference-tuning](skills/inference-tuning/SKILL.md) 整个目录安装到本机的技能目录。若希望修改仓库后同步生效，可在仓库根目录执行下列命令。已有同名目录时先检查，保留现有安装。

```bash
mkdir -p "$HOME/.agents/skills"
ln -s "$PWD/skills/inference-tuning" "$HOME/.agents/skills/inference-tuning"
```

在能发现该 Skill 的会话中，可以直接给出问题、预算和边界。

> $inference-tuning 现在有两小时调优窗口，长文混入后短对话首字变慢。先读已有记录，判断最值得做哪组实验。暂时不要动线上服务。

> $inference-tuning 在这套已经隔离的测试环境里优化离线清洗。允许调整测试实例，目标是每小时交付更多合格记录。保留基线和失败样本，结束后恢复原配置。

## 设计

业务目标决定验收标准。开放式调优默认先排查通用浪费，再主动探索模型与硬件的优化空间，最后针对业务特征调参。已有证据或任务边界支持跳层时，说明暂缓依据和回查条件。

```mermaid
flowchart TD
  A[明确业务目标和预算，保留可比基线] --> B[第一层 · 排查通用性能浪费]
  B --> C[第二层 · 探索模型与硬件协同]
  C --> D[第三层 · 结合业务特征优化]
  D --> E[分别验证基础性能和业务达标容量]
  E -->|收益依赖场景或触发回查条件| B
  E -->|达到交付条件| F[交付结果与未验证项]
```

[工程决策](skills/inference-tuning/references/decisions.md) · [跨平台研究](skills/inference-tuning/references/research.md) · [公平评测](skills/inference-tuning/references/evaluation.md) · [经验案例](skills/inference-tuning/references/cases.md) · [交接模板](skills/inference-tuning/assets/ledger.md)

各层可以复用已有证据，按问题选择验证成本。低风险探索可以联合调参，正式比较要对齐目标和条件。框架与设备细节在使用时按版本核实。

## 配套工具与验证

[离线度量工具](skills/inference-tuning/references/measurement.md) 复用已有逐请求 JSONL 或 eval_ab 风格的结果包。只用 Python 标准库，不连接模型。发压、硬件采样和质量判定沿用各项目的现有工具。输入和产物保留在项目中，避免提交业务数据。

```bash
python3 -B skills/inference-tuning/scripts/measure.py --help
python3 -B -m unittest discover -s tests -v
```

[行为验收场景](tests/scenarios.md) 用于检查新版本是否能更快找到有价值的方向、避免不公平比较和无意义消融。
