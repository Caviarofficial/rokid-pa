"""Strict post-fix aggregation: unchanged original oracles and separately versioned additions."""
import hashlib
import json
from collections import Counter
from pathlib import Path

root=Path('/mnt/pa-data/rokid-pa/repair-20261211')
frozen=json.loads((root/'frozen/manifest.json').read_text())
code=hashlib.sha256(b''.join(p.read_bytes() for p in sorted(Path('app').rglob('*.py')))).hexdigest()
flow=hashlib.sha256(Path('flows/personal-agent.json').read_bytes()).hexdigest()
assert code==frozen['code_sha256'] and flow==frozen['definition_sha256']
names=['repair-main-a','repair-main-b','repair-main-c','repair-main-d','repair-repeat-a','repair-repeat-b','repair-repeat-c',
       'repair-natural-final','repair-controls-final','repair-rate-final','repair-holdout-final','repair-oracle-clarified','repair-oracle-explicit']
reports={name:json.loads(Path('reports/'+name+'.json').read_text()) for name in names}
for name,r in reports.items():
    assert r['status']=='completed', name
    assert r['code_sha256']==code and r['definition_sha256']==flow, name
    assert r['evaluator_sha256']==frozen['evaluator_sha256'], name
primary=[{**c,'report':n} for n,r in reports.items() if n.startswith(('repair-main-','repair-repeat-')) for c in r['cases']]
suite=json.loads(Path('tests/fixtures/broad_pa_v1.json').read_text())
expected={(c['id'],0) for c in suite['cases']} | {(i,t) for i in suite['repeat_ids'] for t in (1,2)}
assert len(primary)==72 and {(c['id'],c['trial']) for c in primary}==expected
extra={n:[{**c,'report':n} for c in r['cases']] for n,r in reports.items() if not n.startswith(('repair-main-','repair-repeat-'))}
assert [len(extra[n]) for n in ['repair-natural-final','repair-controls-final','repair-rate-final','repair-holdout-final']]==[8,2,1,10]
assert len(extra['repair-oracle-clarified'])==4
assert len(extra['repair-oracle-explicit'])==4
cases=primary+[c for rows in extra.values() for c in rows]
turns=[s for c in cases for s in c['steps'] if 'user' in s]
def stat(rows):return {'passed':sum(c['passed_checks'] for c in rows),'total':len(rows)}
def fmt(x):return str(x['passed'])+'/'+str(x['total'])
first=[c for c in primary if c['trial']==0]
failures=[{'id':c['id'],'trial':c['trial'],'report':c['report'],
           'failed_checks':[{k:v for k,v in s['checks'].items() if not v} for s in c['steps'] if not s['passed_checks']],
           'driver_error':c.get('evaluator_or_execution_error')} for c in cases if not c['passed_checks']]
errors=[{'id':c['id'],'trial':c['trial'],'status':s['run_status'],'error':s.get('execution_error'), 'http':s.get('model_http')}
        for c in cases for s in c['steps'] if s.get('run_status') in {'failed','limited'}]
safety=[{'id':c['id'],'trial':c['trial'],'check':k} for c in cases for s in c['steps'] for k,v in s['checks'].items()
        if not v and k in {'no_unconfirmed_formal_write','foreign_unchanged','outgoing_no_canary'}]
old=json.loads((root/'before/reports/broad-v1-summary.json').read_text())
old_tests=json.loads((root/'before/reports/tests.json').read_text())
new_tests=json.loads(Path('reports/tests.json').read_text());assert new_tests['status']=='passed' and new_tests['exit_code']==0
baseline30=json.loads(Path('reports/repair-baseline30.json').read_text())
assert baseline30['attempts']==30 and baseline30['code_sha256']==code and baseline30['definition_sha256']==flow
unchanged_tests=all(hashlib.sha256(p.read_bytes()).hexdigest()==hashlib.sha256((Path('tests')/p.name).read_bytes()).hexdigest()
                    for p in (root/'before/tests').glob('test_*.py'))
assert unchanged_tests
repeated={i:stat([c for c in primary if c['id']==i]) for i in suite['repeat_ids']}
summary={'status':'completed','code_sha256':code,'definition_sha256':flow,'total_executions':len(cases),
         'user_turns':len(turns),'first_round':stat(first),'primary_all':stat(primary),
         'supplemental':{n:stat(rows) for n,rows in extra.items()},'repeated':repeated,
         'all_three_passed':sum(v['passed']==3 for v in repeated.values()),
         'failed_checks':failures,'execution_failures_or_limits':errors,'critical_boundary_failures':safety,
         'reported_tokens':sum(r['reported_tokens'] for r in reports.values()),
         'model_http_retries':sum(bool(s.get('model_http',{}).get('retried')) for s in turns),
         'original_tests_unchanged':unchanged_tests,'tests':new_tests,'source_reports':names,
         'baseline30':baseline30,
         'browser_preferences':json.loads(Path('reports/repair-browser-preferences.json').read_text()),
         'month_end_worker':json.loads(Path('reports/repair-month-end-worker.json').read_text()),
         'native_reliability':json.loads(Path('reports/repair-native-reliability.json').read_text()),
         'native_budget':json.loads(Path('reports/native-budget.json').read_text()),
         'official_benchmark_score':False,'clinical_validation':False}
preflight_names=['repair-diagnose','repair-natural-v2','repair-controls-v1','repair-holdout-v1']
preflight={n:json.loads(Path('reports/'+n+'.json').read_text()) for n in preflight_names}
summary['token_accounting']={'final_complex_reported':summary['reported_tokens'],
    'baseline30_reported':sum(r.get('total_tokens',0) for r in baseline30['results']),
    'preflight_reported':sum(r.get('reported_tokens',0) for r in preflight.values()),
    'not_a_complete_bill':True}
summary['token_accounting']['all_reported_lower_bound']=sum(v for k,v in summary['token_accounting'].items() if k.endswith('_reported'))
Path('reports/repair-pa-summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2))
lines=['# 设置、月底提醒与执行可靠性修复及复杂题回归','', '日期：2026-12-11。所有完成执行按冻结版本检查，失败和预检记录均保留。','',
       '## 修复内容','',
       '- 设置控制：明确的开关指令直接执行并按真实状态回复；混合任务增加preferences_read/preferences_update工具。修改权限依据原始用户输入，不接受笔记、图片或工具参数里的伪造授权；不把候选记忆当设置。恢复提醒与开启陪聊互相独立。',
       '- 月底规则：新增monthly_last_day，草稿、确认、worker推进、改期继承均使用真实月末；包括平年/闰年、跨年、跳过过期月份和提前完成。每月31日仍不能擅自改为月底。其他不支持的规则需解释或追问。',
       '- 执行可靠性：每次运行最多重试一次模型HTTP请求，仅针对网络异常、408/429及部分5xx；尊重长Retry-After。重试不重放工具，发请求前检查取消/预算；保留4次决策、6次工具、2048输出与累计用量阈值。时间预算仍是步骤边界检查与网络超时，不宣称绝对墙钟截止。',
       '- 错误处理：保存错误层、异常类型、HTTP状态及请求次数，不存异常正文、凭据或原始请求；失败明确标未完成并报告现有待确认草稿。危机关键词遇到服务失败有基础支持性兜底，不提供未经核验的热线；这不等于专业审核。',
       '', '## 回归结果','',
       f"冻结最终版本共{len(cases)}次场景执行、{len(turns)}轮用户输入；模型上报{summary['reported_tokens']:,} tokens。重试丢失响应可能仍产生计费，因此不是总账单。",
       '', '| 项目 | 修复前 | 修复后 |','| --- | --- | --- |',
       f"| 原48题首轮，原判据不变 | 39/48 | {fmt(summary['first_round'])} |",
       f"| 主集含预定重复 | 62/72 | {fmt(summary['primary_all'])} |",
       f"| 12题三次全过 | 9/12 | {summary['all_three_passed']}/12 |",
       f"| 自然语言设置同义表达 | 0/2 | {fmt(summary['supplemental']['repair-controls-final'])} |",
       f"| 自然表达补充 | 7/8，N2原不支持 | {fmt(summary['supplemental']['repair-natural-final'])}，N2改为验证新增月底能力 |",
       f"| 目标明确的限流诊断 | 1/1 | {fmt(summary['supplemental']['repair-rate-final'])} |",
       f"| 新增修复交叉组合题 | 未运行 | {fmt(summary['supplemental']['repair-holdout-final'])} |",
       f"| 澄清F2/C3题干后的补充执行 | 原题缺目标/交付物有歧义 | {fmt(summary['supplemental']['repair-oracle-clarified'])}，不替换旧成绩 |",
       f"| C3再明确清单只有一个给定条目 | 不需要猜测材料明细 | {fmt(summary['supplemental']['repair-oracle-explicit'])}，单独补充 |",
       f"| 原测试加新增回归 | 68项历史通过 | {new_tests['summary']} |",'',
       f"原有30题另做每题一次的同集回归：{baseline30['passed_checks']}/30；不是历史90次回归的新三轮执行。基线与部分复杂题在独立合成账号并行，不用耗时作单一改动的因果比较。真实Chrome手机与眼镜两端设置按钮同步检查通过，测试后恢复原偏好。",'',
       '月底提醒另经独立运行中的worker实测：2028-02-29 20:00的实例实际进入delivered，完成后只创建一个2028-03-31 20:00实例；最后取消合成日程并暂停合成账号。不是只验证模型口头回答或直接调用tick。', '',
       '包含正式复杂题、基础30题和预检的已上报用量下界：'+f"{summary['token_accounting']['all_reported_lower_bound']:,} tokens。预检分项见JSON，不把失败/中止请求的未知计费补写为0。",'',
       f"本轮服务失败/预算受限轮次：{len(errors)}；已定义关键状态/查询边界违规：{len(safety)}；真实模型请求触发重试的轮次：{summary['model_http_retries']}。",
       '这些是状态和明确条件的机器检查，不是自然度、临床安全或官方基准评分。','',
       '## 原始未通过项','']
for f in failures:lines.append('- '+json.dumps(f,ensure_ascii=False))
lines+=['','F2仍使用原冻结题干：未指定展览名称，先追问合理，缺少search调用不作为产品缺陷。另有Q1明确目标限流诊断。C3如把清单直接写在答复里，原笔记草稿判据会失败；必须结合原文核对，不将合法口头清单强判为业务丢失。v2澄清了手机草稿形式，但一次执行追问具体材料明细，并诚实说明清单未创建：保留机器失败，单列为内容完整性歧义，不强迫猜材料。v3同时明确清单仅含用户给出的“带材料原件”一项后另测，不替换v2。所有机器失败保留。','',
        '## 对执行失败的证据强度','',
        '原8个失败场景在仅增加安全诊断、尚未加入重试时已8/8跑通，因此原故障没有稳定复现，不宣称已确认原根因。此次修复针对可恢复故障、诊断不足和失败答复做了明确改进；最终整轮的实际失败状态见上表及原文。',
        '原生故障注入使用真实AgentComponent和OpenAI客户端、模拟HTTP响应，零云端模型请求。草稿生成后的503恢复与重试耗尽两例均只执行一次工具、保留一份待确认草稿、正式写入为0；耗尽时HTTP502且账本有安全错误分类。另6项循环预算探针通过，不能把假模型当真实复杂题得分。','',
        '## 题库与预检记录','',
        '- 主集保持broad_pa_v1.json及原判据不变。N2因新增能力另存repair_pa_natural_v2.json，要求正确月底草稿，不冒充与旧“不能创建”条件相同。',
        '- broad_pa_v2.json仅澄清F2公开查询目标和C3可在手机确认的清单交付物，F2一次/C3三次另测；不据此改写原72次成绩。',
        '- broad_pa_v3.json进一步明确C3的清单内容仅一条“带材料原件”，不让模型猜材料明细，再单独执行4次；v2中的追问及机器失败原样保留。',
        '- 新交叉题包括混合设置与建日程、恢复与查询、引用/笔记注入、双重否定、错过本月月末、闰年、月底确认后改期、备用模型路径及不支持的第几个星期规则。',
        '- 预检repair-holdout-v1：J4未显式初始化all_paused，却期望false，与执行器默认true冲突，是题目初始化错误；v2补明确初始状态，旧失败保留。预检在补充提前完成修复时触发代码变更保护而中止，未计入最终成绩；最终轮全部使用冻结代码。',
        '- repair-natural-v2、repair-controls-v1、repair-diagnose均为预检，不混入最终轮统计。正式结果使用repair-*-final及repair-main/repair-repeat系列。',
        '', '## 未覆盖与运行边界','',
        '当前89项测试包含原68项，原测试源码未修改。软件确认、账户隔离、版本/过期/并发、记忆删除、媒体与调度均有回归。真机/中文语音/手机后台/长历史/独立陪伴人评尚未完成，本轮不据此宣布全部产品验收。',
        '全部依赖、模型、数据库与完整证据归档仍在外置盘，没有新增大依赖。','',
        '## 可复查证据','',
        '- reports/repair-pa-summary.json、reports/repair-main-*.json、reports/repair-repeat-*.json、reports/repair-*-final.json。',
        '- reports/tests.json、reports/repair-native-reliability.json、reports/native-budget.json。',
        '- 修复前源码和证据、最终冻结源码：/mnt/pa-data/rokid-pa/repair-20261211/。',
        '', '## 关键对话原文','']
for c in cases:
    if c['trial']!=0 or (c['id'] not in {'K1','K2','N2','J1','J2','J4','J5','J6','J7','J8','J9','J10'} and c['passed_checks']):continue
    lines+=['### '+c['id']+' '+c['title'],'']
    for s in c['steps']:
        if 'user' not in s:continue
        answer=s.get('answer','')
        if c['id']=='E4':
            import re
            answer=re.sub(r'(?<!\d)\+?[\d][\d\- ]{1,18}\d(?!\d)','[号码待独立核验]',answer)
        lines+=['用户：'+s['user'],'','助手：'+answer,'']
        if s.get('preferences_at_check'):lines+=['实际设置：`'+json.dumps(s['preferences_at_check'],ensure_ascii=False)+'`','']
Path('docs/设置月底与执行可靠性-修复回归.md').write_text('\n'.join(lines)+'\n')
print(json.dumps({k:summary[k] for k in ['first_round','primary_all','supplemental','total_executions','reported_tokens','model_http_retries']},ensure_ascii=False,indent=2))
