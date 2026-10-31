import importlib
import sys
import threading
from types import SimpleNamespace

import pytest

from flowpilot.apps import AppCatalog, InstalledApp
from flowpilot.models import Action, AutomationError, Cancelled, Observation


def goal_module():
    assert importlib.util.find_spec("flowpilot.goals"), "Dynamic OS goal candidates are missing"
    return importlib.import_module("flowpilot.goals")


def app(name, app_id=None, aliases=()):
    return InstalledApp(
        app_id or name, name, "appsfolder", app_id or name, aliases=aliases, signature="fixture"
    )


class BindingBackend:
    candidate_inputs_read_only = True

    def __init__(self, *apps):
        self.apps = AppCatalog(discover=lambda: apps)
        self.requested = []
        self.native = SimpleNamespace(target=0, focus=self.forbidden_focus)

    @staticmethod
    def forbidden_focus(*args):
        pytest.fail("Generating alternatives must not change the foreground window")

    def candidates(self, intent, observation):
        self.requested.append((intent, observation))
        args = dict(intent.args)
        if intent.kind == "open_app":
            return [
                Action("a0", "open_app", {**args, "_app_id": entry.id}, f"Open {entry.name}")
                for entry in self.apps.search(args["app"])
            ]
        if intent.kind in ("focus_window", "minimize_window", "maximize_window", "close_window"):
            return [
                Action("a0", intent.kind, args, window["title"], window["hwnd"])
                for window in observation.windows
                if args["target"] in window["title"].casefold()
            ]
        if intent.kind in ("click", "fill_field"):
            matching = [c for c in observation.controls if c["name"] == args["label"]]
            if intent.kind == "fill_field":
                matching = [c for c in matching if c["type"] == "Edit"]
                if args["label"] == "Password":
                    raise AutomationError("Password input is excluded")
            return [
                Action(
                    "a0",
                    "type_text" if intent.kind == "fill_field" else "click",
                    {**args, "_editor": dict(control)}
                    if intent.kind == "fill_field"
                    else {**args, **control},
                    "Binding " + repr(args),
                    observation.foreground,
                )
                for control in matching
            ]
        hwnd = (
            observation.foreground if intent.kind in ("type_text", "keys", "scroll", "save_document") else 0
        )
        if intent.kind == "type_text":
            editors = [control for control in observation.controls if control["type"] == "Edit"]
            if editors:
                args["_editor"] = dict(editors[0])
        return [Action("a0", intent.kind, args, "Binding " + repr(args), hwnd)]


def observation():
    return Observation(
        foreground=11,
        title="Draft - Acme Editor",
        windows=[
            {"hwnd": 11, "title": "Draft - Acme Editor", "process": "acme.exe"},
            {"hwnd": 22, "title": "Draft", "process": "notes.exe"},
        ],
        controls=[
            {"name": "Apply", "type": "Button", "runtime_id": [1, 2], "rect": [1, 2, 3, 4]},
            {"name": "Search", "type": "Edit", "runtime_id": [3, 4], "rect": [4, 5, 6, 7]},
        ],
    )


def test_flexible_goal_offers_this_pc_and_exact_path_for_navigation_or_a_field():
    module = goal_module()
    context = module.GoalContext.from_text('Could you show This PC and then take me to "D:\\Academic 2"?')
    actions = module.GoalCandidates(BindingBackend()).generate(context, observation())
    assert any(a.kind == "open_location" and a.args["location"] == "this pc" for a in actions)
    assert any(a.kind == "open_path" and a.args["path"] == "D:\\Academic 2" for a in actions)
    assert all(a.args["text"] == context.payloads[0] for a in actions if a.kind == "type_text")


@pytest.mark.parametrize("value", ["", "   ", "x" * 4001, None])
def test_goal_context_rejects_empty_oversized_and_nontext_requests(value):
    with pytest.raises(AutomationError, match="1.*4000|between"):
        goal_module().GoalContext.from_text(value)


def test_context_keeps_literal_payloads_local_and_redacts_balanced_curly_quotes():
    module = goal_module()
    raw = 'Put “my private message” into Notepad, then find "invoice 7788".'
    context = module.GoalContext.from_text(raw)
    assert context.command == raw
    assert context.payloads == ("my private message", "invoice 7788")
    assert context.public_goal == "Put [quoted text 1] into Notepad, then find [quoted text 2]."


@pytest.mark.parametrize("command", ['write "unclosed', "write “unclosed", "write ‘unclosed"])
def test_context_rejects_unbalanced_literal_quotes(command):
    with pytest.raises(AutomationError, match="quote"):
        goal_module().GoalContext.from_text(command)


def test_curly_single_quotes_and_ordinary_apostrophes_are_unambiguous():
    context = goal_module().GoalContext.from_text("Don't change anything except type ‘it's ready’.")
    assert context.payloads == ("it's ready",)
    assert context.public_goal == "Don't change anything except type [quoted text 1]."


def test_named_app_is_offered_without_unrelated_catalog_launches():
    module = goal_module()
    backend = BindingBackend(
        *(app(f"Alpha App {i}", f"alpha{i}") for i in range(75)),
        app("Zed Workbench", "zed", aliases=("workbench",)),
    )
    context = module.GoalContext.from_text("I need to work in workbench today")
    candidates = module.GoalCandidates(backend).generate(context, Observation())
    assert candidates[0].args["_app_id"] == "zed"
    assert [a.args['_app_id'] for a in candidates] == ['zed']


def test_same_app_names_bind_each_actual_id_once_without_wrong_lookup():
    module = goal_module()
    backend = BindingBackend(app("Editor", "editorA"), app("Editor", "editorB"))
    candidates = module.GoalCandidates(backend).generate(
        module.GoalContext.from_text("Open Editor"), Observation()
    )
    assert {a.args["_app_id"] for a in candidates} == {"editorA", "editorB"}
    assert len(candidates) == 2


def test_flexible_catalog_enumeration_uses_one_snapshot_and_binds_duplicate_names_once(monkeypatch):
    module = goal_module()
    backend = BindingBackend(
        *(app(f"Alpha App {i}", f"alpha{i}") for i in range(80)),
        app("Editor", "editorA"),
        app("Editor", "editorB"),
    )
    calls = []
    entries = tuple(backend.apps._load())

    def snapshot():
        calls.append(True)
        return entries

    monkeypatch.setattr(backend.apps, "snapshot", snapshot, raising=False)
    monkeypatch.setattr(backend.apps, "names", lambda: pytest.fail("Full catalog name scans are redundant"))
    candidates = module.GoalCandidates(backend).generate(
        module.GoalContext.from_text("I need to work in Editor today"), Observation()
    )
    assert len(calls) == 1
    assert [a.args["_app_id"] for a in candidates[:2]] == ["editorA", "editorB"]
    assert len(candidates) == 2
    opens = [intent.args["app"] for intent, _ in backend.requested if intent.kind == "open_app"]
    assert opens.count("Editor") == 1
    assert len(opens) == len(set(opens))


def test_newly_opened_picker_is_scoped_before_background_controls_and_can_expand():
    module = goal_module()
    backend = BindingBackend(app('Acme Editor', 'acme'), app('Unrelated App', 'unrelated'))
    old = {'name': 'New File', 'type': 'Button', 'runtime_id': [1], 'rect': [1, 1, 10, 10]}
    choice = {'name': 'Text File', 'type': 'ListItem', 'runtime_id': [2], 'rect': [3, 3, 9, 9]}
    state = Observation(11, 'Acme Editor', controls=[old, choice])
    history = [{'kind': 'click', 'verified': True, 'target_hwnd': 11,
                '_control_ids_before': [[1]], '_foreground_before': 11}]
    source = module.GoalCandidates(backend)
    context = module.GoalContext.from_text('In Acme Editor create a new file')
    actions = source.generate(context, state, history)
    assert [a.args['name'] for a in actions if a.kind == 'click'] == ['Text File']
    assert [a.args['_app_id'] for a in actions if a.kind == 'open_app'] == ['acme']
    source.expand_controls = True
    expanded = source.generate(context, state, history)
    assert {a.args['name'] for a in expanded if a.kind == 'click'} == {'New File', 'Text File'}


def test_in_app_goal_does_not_offer_unrelated_launches_when_client_controls_exist():
    module = goal_module()
    actions = module.GoalCandidates(BindingBackend(app('Unrelated', 'u'))).generate(
        module.GoalContext.from_text('Choose the Settings tab'), observation())
    assert not any(a.kind == 'open_app' for a in actions)


def test_flexible_candidates_use_refreshed_catalog_and_preserve_ambiguous_alias_rank():
    module = goal_module()
    records = [app("Alpha", "a", aliases=("workbench",)), app("Zed", "z", aliases=("workbench",))]
    backend = BindingBackend()
    backend.apps = AppCatalog(discover=lambda: records)
    source = module.GoalCandidates(backend)
    context = module.GoalContext.from_text("Open workbench")
    before = source.generate(context, Observation())
    assert [a.args["_app_id"] for a in before] == ["a", "z"]
    records[:] = [app("Beta", "b", aliases=("workbench",))]
    backend.apps.refresh()
    after = source.generate(context, Observation())
    assert [a.args["_app_id"] for a in after] == ["b"]


def test_cancellation_during_catalog_snapshot_stops_before_binding(monkeypatch):
    module = goal_module()
    backend = BindingBackend(app("Editor", "editor"))
    source = module.GoalCandidates(backend)
    source.cancel = threading.Event()

    def snapshot():
        source.cancel.set()
        return tuple(backend.apps._load())

    monkeypatch.setattr(backend.apps, "snapshot", snapshot, raising=False)
    with pytest.raises(Cancelled):
        source.generate(module.GoalContext.from_text("Open Editor"), Observation())
    assert not backend.requested


def test_visible_edit_fields_fill_exact_payloads_and_never_click_edits():
    module = goal_module()
    context = module.GoalContext.from_text('Find "invoice 7788" in this app')
    backend = BindingBackend()
    candidates = module.GoalCandidates(backend).generate(context, observation())
    fills = [a for a in candidates if a.kind == "type_text" and a.args.get("label") == "Search"]
    assert len(fills) == 1
    assert fills[0].args["text"] == "invoice 7788"
    assert fills[0].args["_editor"]["runtime_id"] == [3, 4]
    assert len([a for a in candidates if a.kind == "type_text"]) == 1
    assert all("invoice 7788" not in a.description for a in candidates)
    assert not any(a.kind == "click" and a.args.get("type") == "Edit" for a in candidates)
    assert any(a.kind == "click" and a.args["runtime_id"] == [1, 2] for a in candidates)


def test_unquoted_prose_is_never_invented_as_text_input():
    module = goal_module()
    context = module.GoalContext.from_text("Please write a nice message for me")
    candidates = module.GoalCandidates(BindingBackend()).generate(context, observation())
    assert not any(a.kind == "type_text" for a in candidates)


def test_explicit_literal_text_with_slashes_is_preserved_for_input():
    module = goal_module()
    context = module.GoalContext.from_text('Write "yes/no" into this editor')
    candidates = module.GoalCandidates(BindingBackend()).generate(context, observation())
    assert any(a.kind == "type_text" and a.args["text"] == "yes/no" for a in candidates)


def test_ascii_quotes_inside_curly_payloads_cannot_become_independent_parameter_actions():
    module = goal_module()
    context = module.GoalContext.from_text('Type “Hello" and set volume 81 and type "ok”')
    candidates = module.GoalCandidates(BindingBackend()).generate(context, observation())
    assert not any(a.kind == "volume" for a in candidates)
    assert any(
        a.kind == "type_text" and a.args["text"] == 'Hello" and set volume 81 and type "ok'
        for a in candidates
    )


def test_opaque_payload_parsing_preserves_real_adjacent_file_parameters():
    module = goal_module()
    context = module.GoalContext.from_text(
        'Type “Hello" and set volume 81 and type "ok” and copy "D:\\Local\\one.txt" to "D:\\Local\\two.txt"'
    )
    candidates = module.GoalCandidates(BindingBackend()).generate(context, observation())
    assert not any(a.kind == "volume" for a in candidates)
    copies = [a for a in candidates if a.kind == "copy"]
    assert {(a.args["source"], a.args["destination"]) for a in copies} == {
        (context.payloads[1], context.payloads[2]), (context.payloads[2], context.payloads[1])}
    assert {a.args["text"] for a in candidates if a.kind == "type_text"} == set(context.payloads)


def test_every_action_carries_original_payloads_only_in_private_local_metadata():
    module = goal_module()
    context = module.GoalContext.from_text('Open Acme Editor and type "private literal"')
    candidates = module.GoalCandidates(BindingBackend(app("Acme Editor", "acme"))).generate(
        context, observation()
    )
    assert candidates
    assert all(a.args.get("_goal_payloads") == context.payloads for a in candidates)
    assert all("private literal" not in a.description for a in candidates)


def test_quoted_app_and_control_labels_are_parameters_instead_of_text():
    module = goal_module()
    backend = BindingBackend(app("Acme Editor", "acme"))
    context = module.GoalContext.from_text('Open "Acme Editor" and click "Apply"')
    candidates = module.GoalCandidates(backend).generate(context, observation())
    assert candidates[0].args["_app_id"] == "acme"
    assert not any(a.kind == "type_text" for a in candidates)


def test_window_candidates_bind_actual_full_titles_and_hwnds_without_focusing():
    module = goal_module()
    backend = BindingBackend()
    candidates = module.GoalCandidates(backend).generate(
        module.GoalContext.from_text("Arrange these windows"), observation()
    )
    windows = [a for a in candidates if a.kind.endswith("_window")]
    assert {(a.kind, a.target_hwnd) for a in windows} == {
        (kind, hwnd)
        for kind in ("focus_window", "minimize_window", "maximize_window", "close_window")
        for hwnd in (11, 22)
    }
    assert next(a for a in windows if a.target_hwnd == 22).args["target"] == "draft"
    assert all(len(obs.windows) == 1 for intent, obs in backend.requested if intent.kind.endswith("_window"))


def test_observed_keys_are_bound_only_when_backend_guarantees_readonly_generation():
    module = goal_module()
    context = module.GoalContext.from_text('Type "hello" into this editor')
    backend = BindingBackend()
    state = observation()
    state.controls[0]["accelerator"] = "Ctrl+Shift+F9"
    backend.candidate_inputs_read_only = False
    candidates = module.GoalCandidates(backend).generate(context, state)
    assert not any(a.kind == "keys" for a in candidates)
    assert not any(intent.kind == "type_text" for intent, _ in backend.requested)
    backend.candidate_inputs_read_only = True
    candidates = module.GoalCandidates(backend).generate(context, state)
    keys = {tuple(a.args["keys"]) for a in candidates if a.kind == "keys"}
    assert keys == {("ctrl", "shift", "f9")}


def test_quoted_path_is_available_to_generic_dialogs_and_exact_url_to_navigation():
    module = goal_module()
    context = module.GoalContext.from_text(
        'Save as "D:\\Local\\note.txt" and browse https://example.test/info'
    )
    candidates = module.GoalCandidates(BindingBackend()).generate(context, observation())
    assert any(a.kind == "type_text" and a.args["text"] == "D:\\Local\\note.txt" for a in candidates)
    assert any(a.kind == "browse" and a.args["url"] == "https://example.test/info" for a in candidates)
    assert not any(a.kind == "save_document" for a in candidates)  # No per-editor Save As recipe.
    assert all("D:\\Local\\note.txt" not in a.description for a in candidates)


def test_file_arguments_use_exact_source_spans_and_do_not_construct_a_fixed_plan():
    module = goal_module()
    backend = BindingBackend()
    context = module.GoalContext.from_text('Copy "D:\\Local\\one.txt" to "D:\\Local\\two.txt"')
    candidates = module.GoalCandidates(backend).generate(context, Observation())
    copies = [a for a in candidates if a.kind == "copy"]
    assert {(a.args["source"], a.args["destination"]) for a in copies} == {
        (context.payloads[0], context.payloads[1]), (context.payloads[1], context.payloads[0])}
    assert {a.kind for a in candidates} >= {"copy", "move", "rename", "mkdir"}
    for action in copies:
        assert all(context.command[slice(*span)] == action.args[key]
                   for key, span in action.args["_argument_sources"].items())
    context = module.GoalContext.from_text("Copy D:\\Local\\one.txt to D:\\Local\\two.txt")
    assert module.GoalCandidates(backend).generate(context, Observation()) == []


def test_goal_numbers_settings_and_known_folders_produce_only_requested_parameters():
    module = goal_module()
    context = module.GoalContext.from_text(
        "Please make the volume 42 percent and show Downloads and Bluetooth settings"
    )
    candidates = module.GoalCandidates(BindingBackend()).generate(context, Observation())
    assert any(a.kind == "volume" and a.args["level"] == 42 for a in candidates)
    assert any(a.kind == "settings" and a.args["page"] == "bluetooth" for a in candidates)
    assert any(a.kind == "open_path" and a.args["path"] == "downloads" for a in candidates)
    assert not any(
        a.kind in ("type_text", "keys", "copy", "move", "delete", "rename", "mkdir") for a in candidates
    )


def test_individual_binding_errors_do_not_hide_other_available_actions():
    module = goal_module()
    obs = observation()
    obs.controls.append({"name": "Password", "type": "Edit", "runtime_id": [99], "rect": [1, 1, 2, 2]})
    provider = module.GoalCandidates(BindingBackend(app("Acme Editor", "acme")))
    candidates = provider.generate(module.GoalContext.from_text('Enter "invoice" into the Search field'), obs)
    assert any(a.kind == "type_text" and a.args.get("label") == "Search" for a in candidates)
    assert not any(a.args.get("label") == "Password" for a in candidates)
    assert provider.errors


def test_unexpected_backend_failures_are_reported_instead_of_silently_suppressed():
    module = goal_module()

    class FailedBackend(BindingBackend):
        def candidates(self, intent, obs):
            raise ValueError("Broken backend state")

    with pytest.raises(ValueError, match="Broken backend"):
        module.GoalCandidates(FailedBackend(app("Acme Editor", "acme"))).generate(
            module.GoalContext.from_text("Open Acme Editor"), Observation()
        )


def test_candidate_count_is_bounded_and_every_identity_is_unique():
    module = goal_module()
    obs = observation()
    obs.controls = [
        {"name": f"Button {i}", "type": "Button", "runtime_id": [i], "rect": [1, 2, 3, 4]} for i in range(250)
    ]
    backend = BindingBackend(*(app(f"App {i}", f"app{i}") for i in range(100)))
    candidates = module.GoalCandidates(backend).generate(module.GoalContext.from_text("Help me work"), obs)
    assert len(candidates) <= 200
    assert len({a.id for a in candidates}) == len(candidates)
    assert all(a.id == f"g{i}" for i, a in enumerate(candidates))


def test_no_target_no_payload_and_no_installations_can_return_no_available_action():
    module = goal_module()
    assert (
        module.GoalCandidates(BindingBackend()).generate(
            module.GoalContext.from_text("Help me work"), Observation()
        )
        == []
    )


def test_cancelled_candidate_generation_stops_before_binding_any_action():
    module = goal_module()
    backend = BindingBackend(app("Acme Editor", "acme"))
    source = module.GoalCandidates(backend)
    source.cancel = threading.Event()
    source.cancel.set()
    with pytest.raises(Cancelled):
        source.generate(module.GoalContext.from_text("Open Acme Editor"), observation())
    assert not backend.requested


def test_cancellation_during_binding_stops_before_the_next_candidate():
    module = goal_module()
    event = threading.Event()

    class CancellingBackend(BindingBackend):
        def candidates(self, intent, obs):
            actions = super().candidates(intent, obs)
            event.set()
            return actions

    backend = CancellingBackend(app("Acme Editor", "acme"))
    source = module.GoalCandidates(backend)
    source.cancel = event
    with pytest.raises(Cancelled):
        source.generate(module.GoalContext.from_text("Open Acme Editor"), observation())
    assert len(backend.requested) == 1


def test_real_backend_adapter_binds_editor_metadata_and_keys_without_changing_focus(monkeypatch):
    from flowpilot.backend import WindowsBackend

    module = goal_module()
    obs = observation()
    editor = dict(obs.controls[1])
    password_checks = []
    monkeypatch.setitem(
        sys.modules, "win32process", SimpleNamespace(GetWindowThreadProcessId=lambda hwnd: (1, 404))
    )
    backend = object.__new__(WindowsBackend)
    backend.apps = AppCatalog(discover=lambda: ())
    backend._browser_binding = lambda state: ("managed", None, 0)
    backend.native = SimpleNamespace(
        target=0,
        focus=BindingBackend.forbidden_focus,
        gui=SimpleNamespace(
            GetWindowText=lambda hwnd: next(w["title"] for w in obs.windows if w["hwnd"] == hwnd)
        ),
        ensure_safe=lambda hwnd: None,
        control=lambda control, hwnd: dict(control),
        editor=lambda hwnd: editor,
        focused_control=lambda hwnd: editor,
        editor_metadata=lambda control: dict(control),
        check_password=lambda control: password_checks.append(control["runtime_id"]),
        safe_empty_input=lambda hwnd, control, text: False,
        clean_close_state=lambda hwnd: None,
        navigation_selection=lambda control: False,
    )
    candidates = module.GoalCandidates(backend).generate(
        module.GoalContext.from_text('Type "local message"'), obs
    )
    inputs = [a for a in candidates if a.kind == "type_text"]
    assert len(inputs) == 1
    assert inputs[0].args["label"] == "Search"
    assert inputs[0].args["_editor"]["runtime_id"] == editor["runtime_id"]
    assert inputs[0].args["_pid"] == 404
    assert password_checks
    assert not any(a.kind == "keys" for a in candidates)  # No shortcut was observed or supplied.
