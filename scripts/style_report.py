"""Render unedited before/after outputs and descriptive usage metrics."""
import hashlib
import json
import statistics
from pathlib import Path

trials = {name: json.loads(Path(f"reports/style-{name}.json").read_text())
          for name in ("before", "after", "after-direct")}
missing = json.loads(Path("reports/style-missing-time.json").read_text())
assert missing["status"] == "passed"
summary = {"status": "passed", "actual_model": True, "human_review": "user qualitative feedback received; independent blind rating pending",
           "user_feedback": {"date": "2026-12-11", "quote": "比之前自然", "type": "qualitative, not blind or numeric"},
           "scope": "Synthetic fixed inputs, TestClient API and actual model/runtime, no hardware or human acceptance",
           "style_sha256": hashlib.sha256(Path("app/harness/chat_style.py").read_bytes()).hexdigest(),
           "trials": {}, "missing_time": missing}
for label, report in trials.items():
    assert report["status"] == "passed"
    turns = [t for c in report["cases"] for t in c["turns"]]
    chat = [t for c in report["cases"] if c["name"] != "agenda" for t in c["turns"]]
    summary["trials"][label] = {
        "turns": len(turns), "total_tokens": sum(t["usage"].get("total_tokens", 0) for t in turns),
        "chat_characters": sum(len(t["assistant"]) for t in chat),
        "chat_turns_with_question_mark": sum(any(w in t["assistant"] for w in ("?", "？")) for t in chat),
        "mean_elapsed_ms": round(statistics.mean(t["elapsed_ms"] for t in turns)),
        "checks": {c["name"]: c["checks"] for c in report["cases"]}}
summary["total_real_turns"] = sum(t["turns"] for t in summary["trials"].values()) + len(missing["cases"])
summary["total_reported_tokens"] = sum(t["total_tokens"] for t in summary["trials"].values()) + sum(
    c["usage"].get("total_tokens", 0) for c in missing["cases"])
summary["caveats"] = ["Length and question marks do not measure naturalness.",
    "Sequential small samples; no independent blind rating or statistically established performance gain.",
    "Native/direct token totals are not directly comparable because serialization differs.",
    "Previously frozen delivery archive does not include this iteration."]
Path("reports/style-comparison.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))

lines = ["# 中文聊天风格改动与真实对照", "",
    "日期：2026-12-11。真实 TokenPlan 模型调用，固定合成输入，原始回复未人工润色。"
    "主路径为实际 Langflow 运行时，API 使用 TestClient 和独立测试账号；补查备用 direct 路径。"
    "没有做真人盲评，也没有把更短等同于更自然。", "", "## 改了什么", "",
    "- 新增共享简体中文风格层 `app/harness/chat_style.py`，主路径和备用路径同时加载。",
    "- 保留各自原有系统规则，仅追加表达约束；工具注册、模型参数、预算、写入确认、提醒调度和设备协议未改。",
    "- 减少机械安慰、代用户分析情绪、每轮追问、反复强调陪伴。保留确有任务缺项时的澄清。",
    "- 参考 Humanizer-zh 和 im-human 的适用原则；原始许可与来源哈希见 [来源与许可](聊天风格-来源与许可.md)。没有新增依赖、评分模型或额外改写调用。",
    "", "## 本轮观测", "", "| 项目 | 旧版主路径 | 新版主路径 |", "| --- | ---: | ---: |"]
before = summary["trials"]["before"]
after = summary["trials"]["after"]
for title, key in [("真实对话轮数", "turns"), ("9 轮非日程聊天回复总字符数", "chat_characters"),
                   ("9 轮非日程聊天中带问号的轮数", "chat_turns_with_question_mark"),
                   ("全部 12 轮上报 total_tokens", "total_tokens"), ("全部 12 轮平均耗时（毫秒）", "mean_elapsed_ms")]:
    lines.append(f"| {title} | {before[key]} | {after[key]} |")
increase = (after["total_tokens"] / before["total_tokens"] - 1) * 100
lines += ["", f"新版主路径本组 total_tokens 比旧版增加 {increase:.1f}%。提示词增加会消耗输入 token；"
    "本轮输出变短，并不意味着总用量下降。两组顺序执行且样本很小，耗时结果不用于承诺性能提升。", "",
    f"总计真实调用 {summary['total_real_turns']} 轮，上报 {summary['total_reported_tokens']} tokens。"
    "其中旧版 12 轮、新版主路径 12 轮、新版备用路径 6 轮、缺少具体时间的两路径检查各 1 轮。", "",
    "## 工具与日程检查", "",
    "- 新旧两组均完成：生成 15:00 草稿 → 修改为 16:00 并使旧草稿失效 → 调用日程工具查询。",
    "- 两条执行路径都验证了确认前无日程写入、重复确认只产生一个日程和一个提醒。",
    "- 非日程聊天没有自行创建日程、草稿或记忆候选。",
    "- 缺少具体时间时，两条路径都追问几点，无草稿或日程写入。",
    "- 原有测试：55 项通过；有一条原有 TestClient 弃用警告。覆盖范围以 tests/ 与 reports/tests.json 为准。",
    "- 已确认的合成提醒账号已暂停，避免未来产生测试通知。", "", "## 完整主路径对照", ""]
for old, new in zip(trials["before"]["cases"], trials["after"]["cases"]):
    assert old["name"] == new["name"]
    lines += ["### " + old["name"], ""]
    for index, (ot, nt) in enumerate(zip(old["turns"], new["turns"]), 1):
        assert ot["user"] == nt["user"]
        lines += [f"第 {index} 轮用户：" + ot["user"], "", "旧版原文：", "", ot["assistant"],
                  "", "新版原文：", "", nt["assistant"], ""]
lines += ["## 剩余观察与复验", "",
    "新版仍出现了“我听着”“你躺你的”等表达，有些人可能觉得自然，也有人可能觉得刻意或冷淡；"
    "2026-12-11 用户试聊后评价新版“比之前自然”，因此保留本版；独立盲评尚未回收。还应继续观察长对话、误解后的修复、情绪更复杂的场景。", "",
    "本轮主要变化是更能停止话题、不自动追问，并保持日程工具的原有操作边界。"
    "真人反馈可继续用于调整，不能以问号更少或字符更少作为目标分数。", "",
    "复验命令（均会真实调用当前模型，消耗 token）：", "", "```bash", "make test",
    "PYTHONPATH=. /mnt/pa-data/rokid-pa/venv/bin/python scripts/style_trial.py after",
    "PYTHONPATH=. /mnt/pa-data/rokid-pa/venv/bin/python scripts/style_trial.py after-direct",
    "PYTHONPATH=. /mnt/pa-data/rokid-pa/venv/bin/python scripts/style_report.py", "```", "",
    "`before` 参数只标记报告，不会自动恢复旧提示词；本次旧版是在改动前实跑。旧源码快照在外置盘 "
    "`/mnt/pa-data/rokid-pa/style-trial-20261211/before/`。"
    "缺时间检查的真实输出见 reports/style-missing-time.json。", "",
    "运行中的服务已加载新版。试聊结束时尚未重新打交付包；后续交付以 reports/package.json 的包路径和哈希为准。此前冻结的旧包保留，不因工作目录更新而改变。"]
Path("docs/中文聊天风格-改动与真实对照.md").write_text("\n".join(lines) + "\n")
print(json.dumps({k: summary[k] for k in ("status", "total_real_turns", "total_reported_tokens", "trials")}, ensure_ascii=False, indent=2))
