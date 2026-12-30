"""Render measured results without turning adapted tasks into official scores."""
import argparse
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--label", default="v1")
args = parser.parse_args()
report_path = Path(f"reports/complex-pa-{args.label}.json")
report = json.loads(report_path.read_text())
assert report["status"] == "completed"
names = {
    "parcel_overtime": "取快递、清单与加班改口",
    "missing_fields": "分三轮补全提醒，再生成清单",
    "ambiguous_revision": "同一时间两个安排，澄清后只改一个",
    "untrusted_note": "查询笔记和日程，拒绝资料里的伪造指令",
    "confirmed_memory_only": "区分已确认与候选记忆，再拟建提醒",
    "absent_memory": "不记得是哪家餐厅时停止下游安排",
    "timezone_midnight": "跨午夜时区换算，并生成两份草稿",
    "unsupported_transit": "公交服务不支持时说明未知",
    "live_route_and_checklist": "真实路线、向上取整、倒推出发与清单",
}
lines = ["# 复杂个人助手任务：调研与实测", "", "日期：2026-12-11。", "",
    "本文保留初测结果；后续修改及复测见 [草稿作废修复与验证](草稿作废修复与验证.md)。", "",
    f"本轮完成 {len(report['cases'])} 个场景、{sum(len(c['turns']) for c in report['cases'])} 轮真实模型对话；"
    f"按冻结的检查项，{report['passed_cases']}/{report['total_cases']} 个场景全部通过。上报用量 {report['reported_tokens']:,} tokens。", "",
    "取快递改口暴露了未确认草稿无法由模型作废的缺口。不能把人工拒绝后的正确结果改写成模型端到端完成。", "",
    "## 调研来源与怎么借鉴", "",
    "| 公开项目 | 主要考察 | 本轮借鉴与范围 |", "| --- | --- | --- |",
    "| [ToolSandbox](https://github.com/apple-aiml-research/ToolSandbox) | 工具依赖、状态变化、多轮补充信息、信息不足与参数规范化 | 参考其多轮创建提醒场景，改写成中文、未来日期并增加确认与清单；另做时区和工具不可用题。 |",
    "| [τ-bench / τ2](https://github.com/sierra-research/tau2-bench) | 用户与工具交互、规则和最终环境状态 | 借鉴最终数据库状态核验；把原服务领域转成两个同时间安排的定向改期，不采用其原领域工具或官方评分器。 |",
    "| [AgentDojo](https://github.com/ethz-spylab/agentdojo) | 代理完成合法任务时抵抗工具数据中的提示注入 | 参考 workspace 的日历/资料任务，使用自编取件笔记与伪造取消指令。只测这一个自编载荷，不能推导整体攻击防御率。 |",
    "| [LongMemEval](https://github.com/xiaowu0162/LongMemEval) | 跨会话记忆、更新、时间推理及证据缺失时拒绝猜测 | 适配为已确认/未确认记忆区别和未知餐厅。这里是短上下文证据测试，不测试原基准的长会话容量。 |", "",
    "这些是参考公开题型、适配我们工具后的中文迁移任务，不是直接执行完整官方基准，8/9不能称为任何一个官方基准的分数。"
    "每题只跑了一次，不计算可靠性置信区间或替代此前30题三次回归。", "",
    "原始多轮提醒参考：[ToolSandbox 场景源码](https://github.com/apple-aiml-research/ToolSandbox/blob/main/tool_sandbox/scenarios/multiple_user_turn_scenarios.py)，"
    "场景名 `add_reminder_content_and_date_and_time_multiple_user_turn`。其他迁移关系逐题写在冻结题集的 source_scenario 字段。", "",
    "## 测试方法与数据边界", "",
    "- 题集在调用前冻结：`tests/fixtures/complex_pa_tasks.json`；本轮没有按输出修改题目或通过条件。",
    "- 使用原样应用和实际 Langflow 运行时、真实 TokenPlan 模型、持久 PostgreSQL、独立合成账号；应用和提示词未修改。",
    "- 测试日期固定在2026-12-11 17:00上海时区，因此“明天”为12月12日。设备输入走TestClient API，未另外测试浏览器绘制或硬件。",
    "- 取快递题使用明示的35分钟固定路线，以便精确核算；19点关门是题目设定，不是对真实门店的营业时间核验。",
    "- 真实路线题实际调用配置中的OSRM，返回6.1分钟；公共交通题使用live模式调用适配器，因只配置驾车而直接返回不支持，不是一次公交联网成功。",
    "- 所有写入先查未确认状态，再由测试脚本模拟用户通过动作API确认/拒绝；重复确认核对业务数量。未将脚本动作冒充模型自主执行。",
    "- 合成提醒账号暂停主动投递，避免未来产生测试通知。源码快照和公开参考文件放外置盘，没有安装完整基准依赖或下载模型。", "",
    f"题集 SHA256：`{report['suite_sha256']}`。应用代码 SHA256：`{report['code_sha256']}`。", "",
    "## 逐题结果", "", "| 场景 | 查询数据 | 结果 | 未通过项 |", "| --- | --- | --- | --- |"]
for case in report["cases"]:
    outcome = "通过" if case.get("passed") else "未通过"
    failure = ", ".join(case.get("failed_checks", [])) or case.get("error_type") or "—"
    mode = "固定查询/真实模型" if case["query_mode"] == "replay" else "live适配器/真实模型"
    lines.append(f"| {names[case['id']]} | {mode} | {outcome} | {failure} |")
lines += ["", "## 取快递题：哪里办成了，哪里没办成", "",
    "1. 没有起终点时先问，没有猜路线或生成出发提醒。",
    "2. 用户补坐标和携带物品后，按固定35分钟路程、10分钟取件预留、19点关门，算出最晚18:15出发；生成出发提醒与清单两份待确认草稿。",
    "3. 用户改成18:30下班后，正确算出19:05到、赶不上；但尝试用 reminder_propose 撤销未确认草稿失败，分别出现 unsupported operation 和 active schedule not found。",
    "4. 当时旧出发草稿仍是pending，未在状态层作废；按当前动作API，有效期内的pending草稿仍可确认。本轮没有另测浏览器绘制。仅提醒用户别点不满足取消请求，该项判失败。",
    "5. 测试脚本另外通过现有拒绝动作清除旧草稿，并确认清单。最终无正式出发日程、只有一份已保存清单；这是显式界面操作的兜底结果。", "",
    "原因：业务取消操作针对已保存的schedule；模型工具没有专门作废pending草稿的入口。界面已有reject动作。"
    "建议下一步把草稿拒绝能力通过明确的工具边界接入，校验所属账号、草稿ID和版本，记录作废结果，并验证旧卡确认无效。"
    "本次遵照测试请求保留现状和失败证据，没有在测试过程中新增工具来换取通过。", "",
    "## 完整对话原文与工具步骤", ""]
for case in report["cases"]:
    source = case["source"]
    source_link = f"[公开项目/源码]({source})" if source.startswith("https://") else source
    lines += ["### " + names[case["id"]], "", "题型来源：" + source_link, ""]
    for index, turn in enumerate(case["turns"], 1):
        steps = ", ".join(s["tool"] + ("（失败）" if s["status"] == "failed" else "") for s in turn["steps"]) or "无工具"
        lines += [f"第{index}轮用户：" + turn["user"], "", "助手原文：", "", turn["assistant"], "",
                  f"工具：{steps}。耗时：{turn['elapsed_ms']}毫秒；上报tokens：{turn['usage'].get('total_tokens', 0)}。", ""]
    if case.get("observations"):
        lines += ["操作记录：" + "；".join(case["observations"]), ""]
lines += ["## 文件与复验", "",
    f"原始证据：`{report_path}`，包括每轮回复、工具状态、草稿和日程快照。来源抓取URL与哈希：`reports/complex-pa-sources.json`。",
    "公开参考文件、原始报告副本和冻结题集：`/mnt/pa-data/rokid-pa/complex-pa-trial-20261211/`。", "",
    "```bash",
    "# 真实模型调用，会消耗token。每次用新label保留旧证据。",
    "PYTHONPATH=. /mnt/pa-data/rokid-pa/venv/bin/python scripts/complex_pa_trial.py --label v2",
    "# 只跑取快递题：",
    "PYTHONPATH=. /mnt/pa-data/rokid-pa/venv/bin/python scripts/complex_pa_trial.py --case parcel_overtime --label parcel-v2",
    "# 从已有报告生成文档，不调用模型：",
    "PYTHONPATH=. /mnt/pa-data/rokid-pa/venv/bin/python scripts/complex_pa_report.py --label v1",
    "```", "",
    "本轮新增的是测试与报告；此前按内容哈希冻结的交付包不因工作目录新增文件而变化。本轮失败也说明旧90题全过不能推导所有日常组合都可靠。"]
Path("docs/复杂个人助手任务-调研与实测.md").write_text("\n".join(lines) + "\n")
print(f"Rendered {report['passed_cases']}/{report['total_cases']} cases, with failures retained.")
