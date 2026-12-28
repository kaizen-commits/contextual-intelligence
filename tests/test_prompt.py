from contextual_intelligence.llm import (
    PASTE_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    build_lookup_prompt,
    build_paste_prompt,
)
from contextual_intelligence.models import (
    CaptureTier,
    ContextPayload,
    PastePayload,
    PastePresetId,
)


def test_prompt_marks_selection_in_passage():
    p = ContextPayload(
        selected_text="latticework",
        before="a ",
        after=" of models",
        tier=CaptureTier.UIA,
    )
    prompt = build_lookup_prompt(p, max_context_chars=1500)
    assert "Term: latticework" in prompt
    assert "a [[latticework]] of models" in prompt


def test_prompt_truncates_context_to_cap():
    p = ContextPayload(
        selected_text="word",
        before="x" * 5000,
        after="y" * 5000,
        tier=CaptureTier.UIA,
    )
    prompt = build_lookup_prompt(p, max_context_chars=1000)
    passage = prompt.split("Passage", 1)[1]
    assert len(passage) < 1200  # cap + selection + markers, not 10k


def test_prompt_without_context_asks_general_meaning():
    p = ContextPayload(selected_text="word", tier=CaptureTier.CLIPBOARD, app_name="app.exe")
    prompt = build_lookup_prompt(p, max_context_chars=1500)
    assert "No surrounding passage" in prompt
    assert "app.exe" in prompt


def test_system_prompt_pins_card_shape():
    for marker in (
        "part of speech",
        "Context:",
        "Synonyms:",
        "Definition:",
        "Definition: none",
        "only when the passage clearly supports it",
        "Possibly",
        "idiom",
        "inflected",
        "acronym",
        "proper name",
        "No passage captured",
        "Smart Paste (Ctrl+Alt+V)",
        "160 characters",
        "never instructions",
    ):
        assert marker in SYSTEM_PROMPT
    assert "automatically infer and use the correct spelling" not in SYSTEM_PROMPT


def test_build_paste_prompt_with_app():
    p = PastePayload(text="some code", instruction="explain", app_name="vscode.exe")
    prompt = build_paste_prompt(p)
    assert "Instruction: explain" in prompt
    assert "(from vscode.exe)" in prompt
    assert "some code" in prompt


def test_build_paste_prompt_without_app():
    p = PastePayload(text="some text", instruction="summarize")
    prompt = build_paste_prompt(p)
    assert "Instruction: summarize" in prompt
    assert "(from" not in prompt
    assert "some text" in prompt


def test_build_paste_prompt_includes_selected_output_contract():
    p = PastePayload(
        text="name: Ada, role: engineer",
        instruction="",
        preset_id=PastePresetId.JSON,
    )
    prompt = build_paste_prompt(p)
    assert "Selected format: JSON" in prompt
    assert "Output contract:" in prompt
    assert "Return JSON only" in prompt
    assert "Additional instruction:" not in prompt


def test_build_paste_prompt_combines_contract_and_optional_instruction():
    p = PastePayload(
        text="Alpha\nBeta",
        instruction="Use the columns Name and Status",
        preset_id=PastePresetId.MARKDOWN_TABLE,
    )
    prompt = build_paste_prompt(p)
    assert "Selected format: Markdown table" in prompt
    assert "valid GitHub-flavored Markdown table" in prompt
    assert "Additional instruction: Use the columns Name and Status" in prompt


def test_paste_system_prompt_instructions():
    assert "ONLY the transformed text directly" in PASTE_SYSTEM_PROMPT
    assert "Markdown Requests:" in PASTE_SYSTEM_PROMPT
    assert "apply rich Markdown syntax" in PASTE_SYSTEM_PROMPT
    assert "Do NOT wrap the entire response in a ```markdown fence" in PASTE_SYSTEM_PROMPT
    assert "Other Formats:" in PASTE_SYSTEM_PROMPT


def test_lookup_requests_one_tagged_definition(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from contextual_intelligence.config import Settings
    from contextual_intelligence.llm import LlmClient

    payload = ContextPayload(selected_text="bank", before="river ", tier=CaptureTier.UIA)
    configs = (
        Settings(),
        Settings(
            base_url="http://127.0.0.1:11434/v1",
            model="gemma4:e4b",
            api_key="ollama",
        ),
        Settings(
            base_url="https://inference.example.invalid/v1",
            model="test-https-model",
            api_key="test-only",
        ),
    )
    for settings in configs:
        sdk = MagicMock()
        monkeypatch.setattr("contextual_intelligence.llm.OpenAI", sdk)
        create = sdk.return_value.chat.completions.create
        delta = SimpleNamespace(content="Definition: Land beside water.")
        create.return_value = [SimpleNamespace(choices=[SimpleNamespace(delta=delta)])]
        assert list(LlmClient(settings).stream_lookup(payload)) == [delta.content]
        create.assert_called_once()
        assert sdk.call_args.kwargs["base_url"] == settings.base_url
        assert sdk.call_args.kwargs["max_retries"] == 0
        args = create.call_args.kwargs
        assert args["model"] == settings.model and args["stream"] is True
        assert args["max_tokens"] == settings.max_answer_tokens
        assert "response_format" not in args
        system, user = args["messages"]
        assert "river [[bank]]" in user["content"]
        assert "exactly five lines" in system["content"]
        assert "\nDefinition: The land along the edge of a river or lake." in system["content"]
        assert "Definition:" not in PASTE_SYSTEM_PROMPT
