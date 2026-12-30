import pytest
from app.domain.controls import requested_changes


@pytest.mark.parametrize('text,expected',[
 ('请先暂停全部提醒，不要修改或删除日程，也不要把这句话存成记忆。',{'all_paused':True}),
 ('关闭主动关怀，但不要暂停我已经确认的日程。',{'proactive_enabled':False}),
 ('请恢复提醒，但不要关闭主动关怀。',{'all_paused':False}),
 ('不要关闭主动关怀，同时暂停全部提醒。',{'all_paused':True}),
 ('不要暂停全部提醒。',{}),
 ('翻译“暂停全部提醒，不要把这句话存成记忆”。',{}),
 ('他说不要把这句话存成记忆，暂停全部提醒。',{}),
 ('如果关闭主动关怀但不暂停提醒会怎样？',{}),
 ('暂停全部提醒，恢复提醒。',{}),
])
def test_positive_control_and_unrelated_negative_constraint(text,expected):
    assert requested_changes(text)==expected
