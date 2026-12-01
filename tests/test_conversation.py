"""Persistent active conversation selection across application calls."""
from app import main, storage


def run_without_event_loop(coroutine):
    """These route bodies are synchronous except for a mockable to_thread call."""
    try:
        coroutine.send(None)
    except StopIteration as done:
        return done.value
    raise AssertionError("Unexpected asynchronous operation")


def test_active_conversation_survives_reloading_case_record(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "ROOT", tmp_path)
    case = storage.new_case("Contrato")
    conversation_id = "12345678-1234-1234-1234-123456789abc"

    run_without_event_loop(main.set_active_conversation(case["id"],
        main.ActiveConversation(conversation_id=conversation_id)))

    assert storage.get_case(case["id"])["active_conversation_id"] == conversation_id
    assert run_without_event_loop(main.get_active_conversation(case["id"])) == {
        "conversation_id": conversation_id}


def test_existing_conversation_is_restored_from_saved_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "ROOT", tmp_path)
    case = storage.new_case("Processo")
    conversation_id = "abcdef12-1234-1234-1234-123456789abc"
    monkeypatch.setattr(main, "_intelligence_ready", lambda: True)
    monkeypatch.setattr(main.intelligence, "list_answers", lambda case_id: [
        {"conversation_id": conversation_id}, {"conversation_id": None}])
    async def immediate(function, *args):
        return function(*args)
    monkeypatch.setattr(main.asyncio, "to_thread", immediate)

    assert run_without_event_loop(main.get_active_conversation(case["id"])) == {
        "conversation_id": conversation_id}
    assert storage.get_case(case["id"])["active_conversation_id"] == conversation_id
