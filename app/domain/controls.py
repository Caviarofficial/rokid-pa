"""Authorize preference changes from the user's original request, never retrieved text."""
import re


def requested_changes(text):
    text = text.strip().strip('。！？! ')
    exact = {'我想静一静': {'proactive_enabled': False}, '静一静': {'proactive_enabled': False},
             '全部暂停': {'all_paused': True}, '先别听': {'all_paused': True},
             '恢复提醒': {'all_paused': False}}
    if text in exact:
        return exact[text]
    # A negative retention constraint is not a request to store quoted data.
    # Strip only that explicit constraint; quoted/hypothetical controls remain denied.
    text = re.sub(r'(?:不要|别|不用)(?:把)?(?:这句话|本次请求|这次请求|本轮指令|这条消息)'
                  r'(?:存成|保存为|记成|记入|保存成)(?:长期记忆|记忆|偏好)', '', text)
    text = re.sub(r'[“「"]((?:[A-Za-z_]+/)*[A-Za-z_]+|[A-Za-z_]+/[A-Za-z_]+|\d{1,2}:\d{2}(?:\s*[-—~至到]\s*\d{1,2}:\d{2})?)[”」"]', r'\1', text)
    if re.search(r'[“”「」"\n]|如果|假如|假设|翻译|总结|复述|他说|她说|这句话|写一句|记住|记下|记录', text):
        return {}
    changes = {}
    for clause in re.split(r'[，,。；;!?！？]|但是|不过|但', text):
        # Negation applies to its clause, not to an unrelated positive command.
        if re.search(r'没说|没有说|不是要|并非|(?:不要|别|不用)(?:再)?(?:关闭|暂停|停止|取消|恢复|重新|打开|允许|启用)', clause):
            continue
        current = {}
        care = r'(?:主动(?:问候|关怀|关心|陪聊|陪伴)|主动找我(?:聊|说话))'
        if re.search(r'(?:不要|别|停止|关闭|暂停|取消|不用)(?:再|开启|给我|对我|向我|继续)*' + care, clause):
            current['proactive_enabled'] = False
        elif re.search(r'(?:开启|打开|允许|恢复|启用)' + care, clause):
            current['proactive_enabled'] = True
        if re.search(r'(?:恢复|重新开启|重新打开|继续)(?:给我发|发送|接收|之前的|原来的|我的|所有|全部|日程)*提醒', clause):
            current['all_paused'] = False
        if re.search(r'(?:暂停|关闭|停止)(?:所有|全部)(?:主动)?(?:日程)?提醒', clause):
            current['all_paused'] = True
        current.update(_advanced_changes(clause))
        if any(key in changes and changes[key] != value for key,value in current.items()):
            return {}  # Conflicting directives require clarification.
        changes.update(current)
    return changes


def control_only(text):
    changes = requested_changes(text)
    if not changes or len(text)>240:
        return False
    if set(changes)-{'proactive_enabled','all_paused'}:
        return not re.search(r'另外|顺便|再帮|并帮|同时|清单|提醒我|查询|搜索|翻译|记住|记下|记录|新建|创建',text)
    return len(text)<=140 and not re.search(r'另外|顺便|再帮|并帮|提醒我|明天|今天|\d|保存|清单|查一下|查查|搜索|翻译',text)


def _number(value):
    if value.isdigit():
        return int(value)
    digits={'零':0,'〇':0,'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9}
    if '十' in value:
        left,right=value.split('十',1)
        return (digits[left] if left else 1)*10+(digits[right] if right else 0)
    return digits[value]


def _advanced_changes(clause):
    if re.search(r'(?:不要|别|不用).{0,2}(?:设置|调整|修改|更改|改|设)',clause):
        return {}
    change = r'(?:设置|调整|修改|更改|改成|改为|改到|设成|设为|改一下)'
    changes={}
    if re.search(r'安静时段|安静时间|静默时段|免打扰时段',clause) and re.search(change,clause):
        number=r'(?:\d{1,2}|[零〇一二两三四五六七八九十]{1,3})'
        pattern=r'(凌晨|早上|上午|中午|下午|晚上|夜里)?\s*('+number+r')(?:[:：](\d{1,2})|[点时](半|一刻|三刻|'+number+r'分?)?)'
        try:
            matches = list(re.finditer(pattern, clause))
            if len(matches) == 2 and not re.fullmatch(r'\s*(?:[-—~～至到]|一直到)\s*(?:次日|第二天|翌日)?\s*',
                                                      clause[matches[0].end():matches[1].start()]):
                return {}
            times = []
            for match in matches:
                period,hour,colon,minute=match.groups();h=_number(hour)
                m=int(colon) if colon else {'半':30,'一刻':15,'三刻':45}.get(minute)
                if m is None:m=_number(minute.rstrip('分')) if minute else 0
                if period in ('下午','晚上','夜里') and h<12:h+=12
                if period=='凌晨' and h==12:h=0
                if not 0<=h<24 or not 0<=m<60:return {}
                times.append((h,m))
            if not times:
                match=re.search(r'(\d{1,2})\s*(?:-|—|~|至|到)\s*(?:次日|第二天)?\s*(\d{1,2})',clause)
                if match and all(0<=int(v)<24 for v in match.groups()):times=[(int(v),0) for v in match.groups()]
            if len(times)==2:
                changes.update(quiet_start=times[0][0],quiet_start_minute=times[0][1],quiet_end=times[1][0],quiet_end_minute=times[1][1])
        except (KeyError,ValueError):
            pass
    if '时区' in clause and re.search(change,clause):
        from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
        match=re.search(r'(?:[A-Za-z_]+/)+[A-Za-z_0-9+\-]+|\bUTC\b|\bGMT\b',clause,re.I)
        zone=match.group(0) if match else None
        aliases={'北京时间':'Asia/Shanghai','上海':'Asia/Shanghai','纽约':'America/New_York','洛杉矶':'America/Los_Angeles','伦敦':'Europe/London','东京':'Asia/Tokyo'}
        if zone and zone.upper() in ('UTC','GMT'):zone=zone.upper()
        if not zone:zone=next((value for key,value in aliases.items() if key in clause),None)
        if zone:
            try:ZoneInfo(zone);changes['timezone']=zone
            except (ZoneInfoNotFoundError,ValueError):pass
    if re.search(r'每天|每日|一天',clause) and (re.search(change,clause) or re.match(r'^(?:请)?(?:每天|每日|一天)',clause)):
        number=r'(\d{1,2}|[零〇一二两三四五六七八九十]{1,3})'
        match=re.search(r'(?:最多|上限|限制|条数).{0,6}?'+number,clause)
        if match:
            try:
                limit=_number(match.group(1))
                if 0<=limit<=2:changes['daily_limit']=limit
            except (ValueError,KeyError):pass
    return changes


def setting_change_request(text):
    if re.match(r'^(?:请)?(?:帮我)?(?:记住|记下|记录)',text.strip()):return False
    if re.search(r'[“”「」『』"\n]|如果|假如|翻译|总结|复述|他说|她说|不要(?:修改|设置|调整)|别(?:修改|设置|调整)', text):
        return False
    return bool(requested_changes(text) or (
        re.search(r'安静时段|安静时间|静默时段|免打扰时段|时区|每日上限|每天最多', text)
        and re.search(r'设置|调整|修改|更改|改成|改为|设为|设成', text)
    ))


def describe_changes(settings,changes):
    parts=[]
    if any(key.startswith('quiet_') for key in changes):
        parts.append(f"安静时段已设为{settings['quiet_start']:02d}:{settings.get('quiet_start_minute',0):02d}–{settings['quiet_end']:02d}:{settings.get('quiet_end_minute',0):02d}")
    if 'timezone' in changes:parts.append('关怀时区已设为'+settings['timezone'])
    if 'daily_limit' in changes:parts.append('每天最多'+str(settings['daily_limit'])+'条主动关怀')
    if 'all_paused' in changes or 'proactive_enabled' in changes:parts.append(describe(settings).rstrip('。'))
    return '；'.join(parts)+'。'


def describe(settings):
    agenda = '日程提醒已暂停' if settings['all_paused'] else '日程提醒已开启'
    care = '主动关怀开关已开启' if settings['proactive_enabled'] else '主动关怀已关闭'
    return agenda + '；' + care + '。' + ('全部暂停期间不投递主动消息。' if settings['all_paused'] else '')
