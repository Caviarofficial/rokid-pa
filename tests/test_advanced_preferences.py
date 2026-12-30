import pytest

from app.domain import controls, store, preferences
from app.domain.private_data import seal
from app.harness import tools, runner


@pytest.mark.parametrize("text, expected", [
    ("把安静时段改成每天23点到次日7点，别动提醒总开关。",
     {"quiet_start": 23, "quiet_start_minute": 0, "quiet_end": 7, "quiet_end_minute": 0}),
    ("把安静时段设为晚上十一点半到早上七点一刻。",
     {"quiet_start": 23, "quiet_start_minute": 30, "quiet_end": 7, "quiet_end_minute": 15}),
    ("请调整关怀时区到上海。", {"timezone": "Asia/Shanghai"}),
    ("把每日上限设为1。", {"daily_limit": 1}),
    ("安静时段现在是什么？", {}),
    ("翻译“把安静时段改成23点到7点”。", {}),
    ("如果修改时区会怎样？", {}),
    ("不要调整安静时段。", {}),
    ("把每日上限设为3。", {}),
    ("把每日上限设为1，再把每日上限设为2。", {}),
])
def test_explicit_setting_values_only(text, expected):
    assert controls.requested_changes(text) == expected


def test_advanced_setting_is_saved_without_model_or_memory(monkeypatch):
    store.initialize()
    owner = "setting-boundary-" + store.uid()
    source = "把安静时段改成每天23:40到次日7:15，别动提醒总开关。"
    with store.transaction(owner) as connection:
        run_id = store.put(connection, owner, "run", {"status": "running", "source_encrypted": seal(source)})
    monkeypatch.setattr(runner, "provider", lambda *args, **kwargs: pytest.fail("setting called model"))
    runner.execute_run(owner, run_id, source)
    with store.engine.connect() as connection:
        result = preferences.read(connection, owner)
        assert (result["quiet_start"], result["quiet_start_minute"]) == (23, 40)
        assert (result["quiet_end"], result["quiet_end_minute"]) == (7, 15)
        assert result["all_paused"] is False
        assert not store.listing(connection, owner, "memory")
        outputs = connection.execute(store.outbox.select().where(store.outbox.c.owner == owner)).mappings()
        assert any("23:40–07:15" in "".join(row["body"]["payload"].get("lines", [])) for row in outputs)


def test_tools_cannot_use_memory_or_change_unspecified_fields():
    store.initialize()
    owner = "setting-memory-" + store.uid()
    with store.transaction(owner) as connection:
        run_id = store.put(connection, owner, "run", {
            "status": "running", "source_encrypted": seal("请把安静时段设置为23:30到7:15。顺便帮我查天气。"),
        })
    with pytest.raises(ValueError, match="preferences_update"):
        tools.execute(owner, run_id, "memory_propose", {"text": "安静时段23点到7点"})
    with pytest.raises(ValueError, match="explicit original"):
        tools.execute(owner, run_id, "preferences_update", {"quiet_start": 23, "daily_limit": 1})
    result = tools.execute(owner, run_id, "preferences_update", {"quiet_start": 23})["settings"]
    assert [result[key] for key in ("quiet_start", "quiet_start_minute", "quiet_end", "quiet_end_minute")] == [23, 30, 7, 15]


@pytest.mark.parametrize("time,quiet", [
    ("23:29", False), ("23:30", True), ("00:00", True), ("07:14", True), ("07:15", False),
])
def test_quiet_boundaries_with_minutes(time, quiet):
    from datetime import datetime
    settings = {**preferences.DEFAULT, "quiet_start": 23, "quiet_start_minute": 30,
                "quiet_end": 7, "quiet_end_minute": 15, "timezone": "Asia/Tokyo"}
    now = datetime.fromisoformat(f"2030-01-01T{time}:00+09:00")
    assert preferences.is_quiet(settings, now) is quiet
