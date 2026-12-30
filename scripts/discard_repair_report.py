"""Summarize final-version evidence while retaining earlier unsuccessful trials."""
import hashlib
import json
from pathlib import Path

labels = ["repair-v6-serial", "parcel-v6-native-2", "parcel-v6-native-3", "parcel-v6-direct", "discard-safety-v6"]
code = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(Path("app").rglob("*.py")))).hexdigest()
definition = hashlib.sha256(Path("flows/personal-agent.json").read_bytes()).hexdigest()
trials = {}
for label in labels:
    data = json.loads(Path(f"reports/complex-pa-{label}.json").read_text())
    assert data["status"] == "completed", label
    if label != "repair-v6-serial":
        assert data["passed_cases"] == data["total_cases"], label
    assert data["code_sha256"] == code and data["definition_sha256"] == definition, label
    trials[label] = {"cases": data["total_cases"], "passed_cases": data["passed_cases"], "turns": sum(len(c["turns"]) for c in data["cases"]),
                     "reported_tokens": data["reported_tokens"]}
targets = [json.loads(Path(f"reports/complex-pa-{label}.json").read_text())["cases"][0] for label in labels[:4]]
assert all(t["id"] == "parcel_overtime" and t["passed"] and not t["observations"] for t in targets)
assert all(t["stale_card_result"]["status"] == "rejected" for t in targets)
browser = json.loads(Path("reports/browser-discard.json").read_text())
unit = json.loads(Path("reports/tests.json").read_text())
assert browser["status"] == unit["status"] == "passed"
historical = []
all_usage = 0
for path in sorted(Path("reports").glob("complex-pa-*.json")):
    if path.name in {"complex-pa-v1.json", "complex-pa-sources.json"}:
        continue
    data = json.loads(path.read_text())
    all_usage += data.get("reported_tokens", 0)
    failures = [{"id": c["id"], "failed_checks": c.get("failed_checks", []), "error_type": c.get("error_type")}
                for c in data.get("cases", []) if not c.get("passed")]
    if failures:
        historical.append({"path": str(path), "failures": failures})
recovery = json.loads(Path("reports/discard-repair-recovery.json").read_text())
summary = {"status": "fix_verified_with_suite_failure_retained", "fix_verified": True,
           "code_sha256": code, "definition_sha256": definition, "trials": trials, "recovery": recovery,
           "main_native_trials": 3, "main_direct_trials": 1, "all_stale_confirmations_rejected": True,
           "all_original_checklists_preserved": True, "manual_fallback_used_in_final_trials": False,
           "browser_checks": browser["checks"], "unit_summary": unit["summary"],
           "final_validation_reported_tokens": sum(t["reported_tokens"] for t in trials.values()) + recovery.get("usage", {}).get("total_tokens", 0),
           "repair_all_attempts_reported_tokens": all_usage + recovery.get("usage", {}).get("total_tokens", 0), "historical_unsuccessful_trials": historical}
Path("reports/draft-discard-repair.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
lines = ["# 未确认草稿作废：修复与验证", "", "日期：2026-12-11。", "",
    "已接入专用 draft_discard 工具。用户取消未确认的出发提醒后，模型调用服务将该草稿置为rejected，"
    "推送状态变化；原确认卡失效，其他清单保留。已保存日程仍须另建取消草稿并由用户确认。", "",
    "## 实现边界", "",
    "- 校验所属账号、有效运行任务、草稿ID、版本和有效期。",
    "- 与确认共用账号事务锁：作废先完成则旧确认不落账；确认先完成则作废失败，不删除已保存事项。",
    "- 重复作废返回实际终态，不重复发状态事件；审计字段保存作废run_id和时间。",
    "- 新增note_propose(replaces_draft_id)，用户补充清单时替代旧草稿，避免留下两份；用户要求保留则原样保留。",
    "- 主路径和备用路径均使用相同工具边界；模型4次决策、6次工具上限保持不变。", "",
    "## 最终版本结果", "",
    "| 检查 | 结果 |", "| --- | --- |",
    "| 原9个复杂场景串行重跑 | 8/9；改期题正确草稿已生成，但最终答复返回执行服务错误，仍判失败 |",
    "| 取快递题主路径独立账号重复 | 3/3通过，包含整组中的1次 |",
    "| 备用direct路径取快递题 | 1/1通过 |",
    "| 旧卡确认实际重放 | 4/4均返回rejected，无出发日程写入 |",
    "| 原清单保留 | 四次均保持原ID、版本、内容，仍可确认 |",
    "| 新增真实模型边界题 | 4/4：清单替换、注入有效草稿ID的恶意笔记、目标含糊、已保存日程取消 |",
    "| 自动化业务测试 | " + unit["summary"].replace("|", "/") + " |",
    "| 实际Chrome手机/镜片窗口 | 旧按钮自动移除，原清单继续可确认，旧请求不能保存 |", "",
    "最终取快递回复之一（未经润色）：", "", targets[0]["turns"][-1]["assistant"], "",
    "真实模型测试使用合成账号、固定时钟；取快递路线为明示35分钟样例。9题中的真实OSRM路线另行验证。"
    "浏览器测试使用真实HTTP/SSE和脚本工具，不调用模型。自然语言样本的重复次数有限，不能由这些结果承诺所有开放请求均成功。", "",
    "## 保留的中间失败", "",
    "修复过程中曾出现一次多余清单改写耗尽调用预算，以及一次保留了新旧两份清单；因此补上清单替换参数与只做用户明确要求变动的规则。"
    "这些失败没有被覆盖，见下列原报告。", "",
    "一次并行试验在约25秒后返回执行服务错误，未执行任何工具；当次旧草稿尚未作废，场景判失败。"
    "随后串行重跑的改期题在工具已生成正确草稿后，最终答复同样返回执行服务错误。"
    "没有足够错误细节证明具体发生在哪个供应商/网络环节；两次失败都保留，不筛选成9/9。", "",
    "对串行失败任务，另用既有continue入口核对账本后恢复。恢复结果：" + recovery["status"] + "。",
    "恢复答复原文：", "", recovery.get("answer", "未取得答复"), "",
    "该恢复是单独的一次真实调用，不改写原8/9成绩。报告见 reports/discard-repair-recovery.json。", ""]
for item in historical:
    lines += ["- `" + item["path"] + "`：" + "; ".join(f["id"]+" / "+", ".join(f["failed_checks"]) for f in item["failures"])]
lines += ["", "浏览器脚本前两次检查失败分别源于未等待异步任务完成、误检查镜片隐藏的侧栏；"
    "已改为等实际任务状态和可见卡片。初始失败保留为 browser-discard-initial-failure.json 与 browser-discard-hidden-panel-failure.json，"
    "最终 browser-discard.json 为实际通过记录。", "",
    f"最终验证批次上报 {summary['final_validation_reported_tokens']:,} tokens；修复过程中全部保留试验累计上报 "
    f"{summary['repair_all_attempts_reported_tokens']:,} tokens。失败请求可能缺少用量，这些数字不是完整账单，不估算货币。", "",
    "## 复验与交付", "", "```bash", "make test", "make browser-discard",
    "PYTHONPATH=. /mnt/pa-data/rokid-pa/venv/bin/python scripts/complex_pa_trial.py --case parcel_overtime --label new-parcel-trial",
    "PYTHONPATH=. /mnt/pa-data/rokid-pa/venv/bin/python scripts/complex_pa_trial.py --suite tests/fixtures/draft_discard_safety.json --label new-discard-safety",
    "```", "", "原始报告统一以 reports/draft-discard-repair.json 中列出的路径为准，包含应用与配置哈希。"
    "最新交付包以 reports/package.json 和 reports/package-verification.json 为准；旧版本内容哈希包保留。"]
Path("docs/草稿作废修复与验证.md").write_text("\n".join(lines) + "\n")
print(json.dumps(summary, ensure_ascii=False, indent=2))
