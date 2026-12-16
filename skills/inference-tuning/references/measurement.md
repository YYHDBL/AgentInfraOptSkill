# 离线度量与配对核对

[measure.py](../scripts/measure.py) 只读文件、向标准输出写 JSON，使用 Python 3 标准库。命令从 Skill 目录执行。生产流量生成、负载冻结、运行时取证和质量评分沿用目标工程的执行器。处理前确认数据来源和原工具对成功、首字、退出及重试的定义。

## 只有逐请求记录

```bash
python3 -B scripts/measure.py requests.jsonl --seconds 60 --slo-ms 1500
```

文件一行一个请求，至少有 status，成功写 ok，失败或未发保留原分类。默认 phase 为 measure，预热用 warmup。sent 或 http_send_ns 可证明是否已发。可选 ttft_ms、service_ttft_ms、tpot_ms、e2e_ms，单位毫秒。prompt_tokens、completion_tokens 和 cached_tokens 也接受带 _actual 的字段。sub_stream 可按业务切片，finish_reason 统计截断。不要把原始文本填入标签。

```jsonl
{"status":"ok","sent":true,"sub_stream":"chat","prompt_tokens":480,"completion_tokens":31,"cached_tokens":0,"ttft_ms":200,"e2e_ms":800,"quality_ok":true,"finish_reason":"stop"}
{"status":"timeout","sent":true,"sub_stream":"long"}
```

上例以 60 秒为含排空时长。计入两条请求，一条成功，TPOT 为 20 毫秒，达标吞吐为 1/60 请求每秒。没有真实时长就省略 --seconds，吞吐留空。--slo-ms 按端到端时限与布尔值 quality_ok 共同判定。成功项缺少质量或总时长时不报达标数字。非生成任务可省去 token 字段，使用成功任务/秒和达标任务/秒。

## 已有同源结果包

```bash
python3 -B scripts/measure.py baseline/pack candidate/pack
```

每个目录包含 requests.jsonl、windows.jsonl、workload.json。兼容按 R1、R2 等段编号的 eval_ab 输出。请求带 segment_id、sample_id、phase、logical_payload_sha256、business_arrival_ns 和 end_ns。实际发送的请求有 payload_sha256 及 http_send_ns。每段一条窗口，含 segment_id、total_with_drain 的起止纳秒。按时间回放还需要 origin_ns 和 measure 的起止纳秒。同一时钟域内换算。

workload.json 的 rounds 对象以 1、2 等字符串为键，值为该段的计划请求数组，各项包含 sample_id、phase、logical_payload_sha256。按时间回放还记录 arrival_ns。两边计划文件须逐字节一致才自动计算相对变化。内容相同但序列化不同也会保守地标为不可自动对照。多段先各自算分位数，再取各段中位数。分位数使用线性插值，n 为该项有效观测数。

- output_tok_s 计入正式发起且成功完成的输出，包括排空。window_output_tok_s 使用固定窗口内完成者，可能含预热期发出的请求。仅结果包带 measure 时提供后者。
- change_pct 为候选相对基线的变化百分比。耗时下降是负值。正式样本有失败或未发、计划不一致、配对证据缺失时，查看 comparison_blockers。此时跳过相对变化，仍提供两组摘要。无计划的普通 JSONL 只作描述性对照。输入结构错误会非零退出。
- 先看 failed_or_unsent、finish、各指标样本量和业务切片，再看提升。脚本对齐计划、摘要和记录，不校验原始提示词、不推断硬件相同或质量达标。需要完整性证明时再调用原工具的校验器。
- 不把分块间隔当作逐 token 延迟。脚本只有请求级统计，无法从汇总恢复每个流式事件。若原引擎同时有分块时间和新增 token 数，按[评测方法](evaluation.md)另算。

用 `python3 -B scripts/measure.py --help` 查完整参数。运行后将结果、环境和解释放回目标项目，避免给 Skill 仓库混入业务请求。
